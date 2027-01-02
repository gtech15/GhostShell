"""GhostShell web server: FastAPI + websocket backend for the Mac-style UI.

One Agent per connected client. The websocket streams the same events the
CLI prints (text chunks, tool calls, results, status, thinking) plus
v0.6.0 events (permission requests, mission updates, findings, sub-agent
status, usage). REST endpoints back the windows: files, memory, todos,
sessions, checkpoints, findings, skills, agents, MCP, usage, mission.
"""

from __future__ import annotations

import argparse
import asyncio
import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..agent import Agent, TurnCallbacks, estimate_tokens
from ..commands import handle_command
from ..config import Settings
from ..model_tiers import apply_tiers, clear_tier, set_tier
from ..models import fetch_live_models
from ..plugins import list_plugins, load_plugins
from ..profile import load_profile, resolve_api_key
from ..scope import load_scope
from ..session import list_sessions, load_session, save_session
from ..tools import ToolDenied, _safe_path, register_plugins

app = FastAPI(title="GhostShell")

_SETTINGS = Settings()
_AGENTS: dict[str, Agent] = {}

STATIC_DIR = Path(__file__).parent / "static"


class ModelRequest(BaseModel):
    model: str


class TierRequest(BaseModel):
    model: str
    tier: str


class SettingsRequest(BaseModel):
    auto_approve: bool | None = None
    thinking: bool | None = None
    permission_mode: str | None = None


class MemoryRequest(BaseModel):
    content: str


class MissionRequest(BaseModel):
    action: str                 # draft | approve | abort | show
    goal: str = ""
    max_steps: int = 25


class PermissionAnswer(BaseModel):
    request_id: str
    approved: bool


def get_agent(session_id: str) -> Agent:
    if session_id not in _AGENTS:
        profile = load_profile()
        agent_settings = Settings(
            workspace=_SETTINGS.workspace,
            model=_SETTINGS.model or profile.get("default_model", ""),
            api_key=resolve_api_key(),
            auto_approve=False,
            display_name=profile.get("display_name", ""),
        )
        agent = Agent(settings=agent_settings)
        agent.model = agent_settings.model
        schemas, dispatch = load_plugins(agent_settings)
        register_plugins(schemas, dispatch)
        _AGENTS[session_id] = agent
    return _AGENTS[session_id]


# -- REST --------------------------------------------------------------------

@app.get("/api/models")
def api_models():
    agent = next(iter(_AGENTS.values()), None)
    base_url = agent.settings.base_url if agent else _SETTINGS.base_url
    api_key = agent.settings.api_key if agent else resolve_api_key()
    ids, live = fetch_live_models(base_url=base_url, api_key=api_key)
    return {"groups": apply_tiers({"untagged": ids}), "live": live}


@app.post("/api/model")
def api_model(req: ModelRequest, session_id: str = "default"):
    agent = get_agent(session_id)
    agent.model = req.model
    agent.settings.model = req.model
    agent._client = None
    return {"ok": True, "model": agent.model}


@app.get("/api/model-tiers")
def api_tiers():
    ids, live = fetch_live_models(api_key=resolve_api_key())
    return {"groups": apply_tiers({"untagged": ids}), "live": live}


@app.post("/api/model-tiers")
def api_set_tier(req: TierRequest):
    try:
        if req.tier == "clear":
            clear_tier(req.model)
        else:
            set_tier(req.model, req.tier)
        return {"ok": True}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})


@app.get("/api/settings")
def api_settings(session_id: str = "default"):
    from .. import permissions as perms
    agent = get_agent(session_id)
    return {
        "auto_approve": agent.settings.auto_approve,
        "thinking": agent.settings.thinking,
        "permission_mode": perms.load_mode(agent.settings),
        "model": agent.model,
        "workspace": str(agent.settings.workspace_root()),
        "display_name": agent.settings.display_name,
        "tokens": agent.usage.total,
    }


@app.post("/api/settings")
def api_update_settings(req: SettingsRequest, session_id: str = "default"):
    from .. import permissions as perms
    agent = get_agent(session_id)
    if req.auto_approve is not None:
        agent.settings.auto_approve = req.auto_approve
    if req.thinking is not None:
        agent.settings.thinking = req.thinking
    if req.permission_mode is not None:
        try:
            perms.set_mode(agent.settings, req.permission_mode)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
    return {"ok": True, "auto_approve": agent.settings.auto_approve,
            "thinking": agent.settings.thinking,
            "permission_mode": perms.load_mode(agent.settings)}


@app.get("/api/sessions")
def api_sessions(session_id: str = "default"):
    agent = get_agent(session_id)
    return {"sessions": list_sessions(agent.settings)}


@app.post("/api/sessions/{name}/load")
def api_load_session(name: str, session_id: str = "default"):
    agent = get_agent(session_id)
    history = load_session(agent.settings, name)
    if history is None:
        return JSONResponse(status_code=404, content={"error": "session not found"})
    agent.history = history
    return {"ok": True, "messages": len(history)}


@app.post("/api/sessions/new")
def api_new_session(session_id: str = "default"):
    agent = get_agent(session_id)
    agent.clear_history()
    return {"ok": True}


@app.post("/api/sessions/save")
def api_save_session(name: str = "", session_id: str = "default"):
    agent = get_agent(session_id)
    path = save_session(agent.settings, agent.history, name or None,
                        model=agent.model,
                        usage={"input": agent.usage.input_tokens,
                               "output": agent.usage.output_tokens})
    return {"ok": True, "file": path.name}


@app.get("/api/plugins")
def api_plugins():
    return {"plugins": list_plugins()}


@app.get("/api/scope")
def api_scope(session_id: str = "default"):
    agent = get_agent(session_id)
    scope = load_scope(agent.settings.workspace_root())
    return {"active": scope.active, "targets": scope.targets}


@app.get("/api/tree")
def api_tree(session_id: str = "default"):
    agent = get_agent(session_id)
    root = agent.settings.workspace_root()
    skip = {".git", "venv", ".venv", "__pycache__", "node_modules", ".ghostshell"}
    items = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in skip for part in rel.parts):
            continue
        if len(rel.parts) > 4:
            continue
        try:
            size = 0 if path.is_dir() else path.stat().st_size
        except OSError:
            continue
        items.append({"path": str(rel), "dir": path.is_dir(), "size": size})
        if len(items) >= 300:
            break
    return {"root": str(root), "items": items}


@app.get("/api/file")
def api_file(path: str, session_id: str = "default"):
    agent = get_agent(session_id)
    try:
        resolved = _safe_path(agent.settings, path)
    except ToolDenied as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    if not resolved.is_file():
        return JSONResponse(status_code=404, content={"error": "not a file"})
    try:
        return {"path": path, "content": resolved.read_text(encoding="utf-8", errors="replace")[:60000]}
    except OSError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})


@app.get("/api/repomap")
def api_repomap(session_id: str = "default"):
    from ..repomap import build_repo_map
    agent = get_agent(session_id)
    return {"map": build_repo_map(agent.settings.workspace_root())}


@app.get("/api/memory")
def api_memory(session_id: str = "default"):
    agent = get_agent(session_id)
    path = agent.settings.memory_path()
    return {"exists": path.exists(),
            "content": path.read_text(encoding="utf-8") if path.exists() else ""}


@app.post("/api/memory")
def api_memory_save(req: MemoryRequest, session_id: str = "default"):
    agent = get_agent(session_id)
    path = agent.settings.memory_path()
    path.write_text(req.content, encoding="utf-8")
    return {"ok": True}


@app.post("/api/upload")
async def api_upload(file: UploadFile, session_id: str = "default"):
    agent = get_agent(session_id)
    root = agent.settings.workspace_root()
    dest = root / Path(file.filename or "upload.bin").name
    dest.write_bytes(await file.read())
    return {"ok": True, "path": str(dest.relative_to(root))}


@app.get("/api/todos")
def api_todos(session_id: str = "default"):
    agent = get_agent(session_id)
    return {"todos": [{"text": t.text, "done": t.done} for t in agent.todos]}


@app.get("/api/state")
def api_state(session_id: str = "default"):
    """One snapshot for the whole UI: todos, mission, findings, usage, mode."""
    from .. import findings as findings_mod
    from .. import permissions as perms
    agent = get_agent(session_id)
    return {
        "todos": [{"text": t.text, "done": t.done} for t in agent.todos],
        "mission": agent.mission.to_dict() if agent.mission else None,
        "findings": findings_mod.load_findings(agent.settings),
        "usage": {"input": agent.usage.input_tokens, "output": agent.usage.output_tokens,
                  "cost_usd": round(agent.usage.estimated_cost_usd(), 6)},
        "permission_mode": perms.load_mode(agent.settings),
        "model": agent.model,
        "messages": agent.estimate_history_messages(),
    }


@app.get("/api/findings")
def api_findings(session_id: str = "default"):
    from .. import findings as findings_mod
    agent = get_agent(session_id)
    return {"findings": findings_mod.load_findings(agent.settings)}


@app.post("/api/findings/clear")
def api_findings_clear(session_id: str = "default"):
    from .. import findings as findings_mod
    agent = get_agent(session_id)
    count = findings_mod.clear_findings(agent.settings)
    return {"ok": True, "cleared": count}


@app.get("/api/report")
def api_report(session_id: str = "default"):
    from .. import findings as findings_mod
    agent = get_agent(session_id)
    return {"report": findings_mod.export_report(agent.settings)}


@app.get("/api/checkpoints")
def api_checkpoints(session_id: str = "default"):
    from .. import checkpoint
    agent = get_agent(session_id)
    return {"checkpoints": checkpoint.list_checkpoints(agent.settings)}


@app.post("/api/rewind")
def api_rewind(session_id: str = "default"):
    from .. import checkpoint
    agent = get_agent(session_id)
    result = checkpoint.restore(agent.settings)
    return {"ok": bool(result), "message": result or "no checkpoints to restore"}


@app.get("/api/skills")
def api_skills(session_id: str = "default"):
    from ..skills import load_skills
    agent = get_agent(session_id)
    skills = load_skills(agent.settings)
    return {"skills": [{"name": s.name, "description": s.description}
                       for s in skills.values()]}


@app.get("/api/agents")
def api_agents(session_id: str = "default"):
    from ..subagents import load_agents
    agent = get_agent(session_id)
    return {"agents": [{"name": n, "description": a["description"]}
                       for n, a in load_agents(agent.settings).items()]}


@app.get("/api/mcp")
def api_mcp(session_id: str = "default"):
    from ..mcp import MCPManager, load_mcp_config
    agent = get_agent(session_id)
    if not load_mcp_config(agent.settings):
        return {"servers": []}
    manager = agent._mcp_manager or MCPManager(agent.settings)
    return {"servers": manager.status()}


@app.get("/api/hooks")
def api_hooks(session_id: str = "default"):
    from ..hooks import load_hooks
    agent = get_agent(session_id)
    return {"hooks": load_hooks(agent.settings)}


@app.get("/api/usage")
def api_usage(session_id: str = "default"):
    agent = get_agent(session_id)
    u = agent.usage
    return {"input": u.input_tokens, "output": u.output_tokens, "total": u.total,
            "cost_usd": round(u.estimated_cost_usd(), 6), "model": agent.model}


@app.get("/api/health")
def api_health():
    return {"ok": True}


# -- WebSocket ---------------------------------------------------------------

class WSState:
    def __init__(self, ws: WebSocket, loop: asyncio.AbstractEventLoop | None = None):
        self.ws = ws
        self.loop = loop
        self.interrupted = False
        self._pending: list[dict] = []
        self._lock = threading.Lock()

    def post(self, message: dict) -> None:
        """Thread-safe: queue a message, wake the loop to send it."""
        with self._lock:
            self._pending.append(message)
        if self.loop:
            self.loop.call_soon_threadsafe(self._noop)

    def _noop(self) -> None:
        pass

    def take_pending(self) -> list[dict]:
        with self._lock:
            out = self._pending
            self._pending = []
        return out

    async def emit(self, type_: str, **payload) -> None:
        await self.ws.send_json({"type": type_, **payload})


class PermissionBroker:
    """Turns the agent's blocking confirm() into a web dialog.

    The worker thread calls ask() -> bool; it posts a permission_request
    to the browser and blocks (max 10 min) until the browser answers
    {"type": "permission_answer", "request_id", "approved"}.
    """

    def __init__(self, state: WSState, agent: Agent):
        self.state = state
        self.agent = agent
        self._events: dict[str, threading.Event] = {}
        self._answers: dict[str, bool] = {}

    def ask(self, action: str, detail: str) -> bool:
        if self.agent.settings.auto_approve:
            return True
        request_id = uuid.uuid4().hex[:12]
        event = threading.Event()
        self._events[request_id] = event
        self.state.post({"type": "permission_request", "request_id": request_id,
                         "action": action, "detail": detail[:600]})
        event.wait(timeout=600)
        self._events.pop(request_id, None)
        return self._answers.pop(request_id, False)

    def answer(self, request_id: str, approved: bool) -> None:
        self._answers[request_id] = approved
        event = self._events.get(request_id)
        if event:
            event.set()


def make_agent_callbacks(state: WSState) -> TurnCallbacks:
    """Callbacks that post to the ws and raise InterruptedError when the
    user hits STOP (state.interrupted) so the turn actually stops."""
    def guarded(fn):
        def wrapper(*args, **kwargs):
            if state.interrupted:
                raise InterruptedError()
            fn(*args, **kwargs)
        return wrapper

    post = guarded(state.post)
    return TurnCallbacks(
        on_text_chunk=lambda chunk: post({"type": "text_chunk", "text": chunk}),
        on_tool_call=lambda name, args: post({"type": "tool_call", "name": name, "args": args}),
        on_tool_result=lambda name, result: post({"type": "tool_result", "name": name,
                                                 "result": result[:8000]}),
        on_status=lambda s: post({"type": "status", "status": s}),
        on_thinking=lambda t: post({"type": "thinking", "text": t}),
    )


def _drain_agent_events(agent: Agent, state: WSState) -> None:
    """Push queued v0.6.0 events (mission, findings, sub-agents, usage)."""
    for event in agent.drain_events():
        state.post({"type": event["kind"], "data": event["data"]})


async def _run_blocking(state: WSState, agent: Agent, fn, *args):
    """Run fn(*args) in a worker thread while pumping queued messages."""
    import anyio

    done = threading.Event()
    result_box: dict = {}

    def worker():
        try:
            result_box["value"] = fn(*args)
        except InterruptedError:
            result_box["value"] = None
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = str(exc)
        finally:
            done.set()

    async def pump():
        while not done.is_set():
            for message in state.take_pending():
                try:
                    await state.ws.send_json(message)
                except Exception:  # noqa: BLE001 - socket closing
                    return
            _drain_agent_events(agent, state)
            await anyio.sleep(0.05)
        for message in state.take_pending():
            try:
                await state.ws.send_json(message)
            except Exception:  # noqa: BLE001
                return
        _drain_agent_events(agent, state)

    async with anyio.create_task_group() as tg:
        tg.start_soon(pump)
        await anyio.to_thread.run_sync(worker)
    return result_box


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    session_id = str(uuid.uuid4())
    agent = get_agent(session_id)
    state = WSState(ws, loop=asyncio.get_running_loop())
    broker = PermissionBroker(state, agent)
    agent.set_confirm(broker.ask)
    cbs = make_agent_callbacks(state)

    from .. import permissions as perms

    await ws.send_json({"type": "hello", "session_id": session_id,
                        "model": agent.model,
                        "auto_approve": agent.settings.auto_approve,
                        "thinking": agent.settings.thinking,
                        "permission_mode": perms.load_mode(agent.settings)})

    from ..hooks import run_event
    run_event(agent.settings, "session_start",
              {"workspace": str(agent.settings.workspace_root())})

    current_state: WSState | None = None

    def run_chat(text: str):
        try:
            state.interrupted = False
            agent.run_turn(text, cbs)
        except InterruptedError:
            pass

    try:
        while True:
            data = await ws.receive_json()
            msg_type = data.get("type", "chat")

            if msg_type == "permission_answer":
                broker.answer(data.get("request_id", ""), bool(data.get("approved")))
                continue

            if msg_type == "interrupt":
                if current_state is not None:
                    current_state.interrupted = True
                    current_state.post({"type": "interrupted"})
                if agent.mission and agent.mission.status == "running":
                    agent.mission.status = "aborted"
                continue

            if msg_type == "chat":
                text = data.get("text", "").strip()
                if not text:
                    continue
                current_state = state
                state.interrupted = False
                await state.emit("start")
                box = await _run_blocking(state, agent, run_chat, text)
                _drain_agent_events(agent, state)
                if "error" in box:
                    await state.emit("error", message=box["error"])
                await state.emit("done", text="", tokens=agent.usage.total,
                                 estimate=estimate_tokens(text),
                                 todos=[{"text": t.text, "done": t.done} for t in agent.todos],
                                 mission=agent.mission.to_dict() if agent.mission else None)
                current_state = None
                continue

            if msg_type == "command":
                raw = data.get("text", "").strip()

                def run_cmd(raw=raw):
                    import contextlib
                    import io
                    with contextlib.redirect_stdout(io.StringIO()):
                        return handle_command(agent, raw)

                await state.emit("command_echo", text=raw)
                box = await _run_blocking(state, agent, run_cmd)
                _drain_agent_events(agent, state)
                if "error" in box:
                    await state.emit("error", message=box["error"])
                await state.emit("command_done", keep_open=box.get("value", True),
                                 todos=[{"text": t.text, "done": t.done} for t in agent.todos])
                continue

            if msg_type == "mission":
                from ..mission import AbortFlag, draft_mission, run_mission
                request = MissionRequest(**{k: v for k, v in data.items()
                                            if k in MissionRequest.model_fields})
                if request.action == "draft":
                    def do_draft():
                        return draft_mission(agent, request.goal).to_dict()
                    box = await _run_blocking(state, agent, do_draft)
                    await state.emit("mission_update",
                                     mission=box.get("value") or {"status": "failed"})
                elif request.action == "approve":
                    mission = agent.mission
                    if not mission or mission.status != "awaiting_approval":
                        await state.emit("mission_update",
                                         mission={"status": "error", "error": "no drafted mission"})
                        continue
                    abort = AbortFlag()
                    agent._ws_abort = abort

                    def do_run():
                        try:
                            run_mission(agent, mission, abort=abort, max_steps=request.max_steps)
                        except Exception as exc:  # noqa: BLE001
                            mission.status = "failed"
                            mission.error = str(exc)
                        return mission.to_dict()

                    box = await _run_blocking(state, agent, do_run)
                    _drain_agent_events(agent, state)
                    await state.emit("mission_update", mission=box.get("value") or
                                     mission.to_dict())
                elif request.action == "abort":
                    abort = getattr(agent, "_ws_abort", None)
                    if abort:
                        abort.set()
                    if agent.mission and agent.mission.status == "running":
                        agent.mission.status = "aborted"
                    await state.emit("mission_update",
                                     mission=agent.mission.to_dict() if agent.mission else None)
                continue

            if msg_type == "autonomous":
                from ..mission import AbortFlag, draft_mission, run_mission
                goal = data.get("goal", "").strip()
                if not goal:
                    await state.emit("error", message="empty goal")
                    continue
                abort = AbortFlag()
                agent._ws_abort = abort

                def do_autonomous():
                    mission = draft_mission(agent, goal)
                    try:
                        run_mission(agent, mission, abort=abort,
                                    max_steps=int(data.get("max_steps", 25)))
                    except Exception as exc:  # noqa: BLE001
                        mission.status = "failed"
                        mission.error = str(exc)
                    return mission.to_dict()

                box = await _run_blocking(state, agent, do_autonomous)
                _drain_agent_events(agent, state)
                await state.emit("mission_update", mission=box.get("value") or {"status": "failed"})
                continue

    except WebSocketDisconnect:
        pass
    finally:
        run_event(agent.settings, "session_end",
                  {"workspace": str(agent.settings.workspace_root())})
        _AGENTS.pop(session_id, None)


# -- static + entrypoint -----------------------------------------------------

app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


def main() -> None:
    parser = argparse.ArgumentParser(prog="ghostshell-web", description="GhostShell web UI")
    parser.add_argument("--workspace", help="sandboxed working directory (default: cwd)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if args.workspace:
        _SETTINGS.resolve_workspace(args.workspace)
    else:
        _SETTINGS.resolve_workspace(str(Path.cwd()))

    import uvicorn
    print(f"GhostShell web UI -> http://{args.host}:{args.port}  "
          f"(workspace: {_SETTINGS.workspace_root()})")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":  # pragma: no cover
    main()
