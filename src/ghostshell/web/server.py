"""GhostShell web server: FastAPI + websocket backend.

One Agent per connected client. The websocket streams the same events the
CLI prints (text chunks, tool calls, results, status), so both fronts share
one agent core. REST endpoints back the sidebar, model picker, memory
editor, file upload, and settings toggles.
"""

from __future__ import annotations

import argparse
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
from ..session import list_sessions, load_session
from ..tools import register_plugins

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


class MemoryRequest(BaseModel):
    content: str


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


def confirm_web(agent: Agent):
    """The web server has no terminal: decline unless auto-approve is on."""
    def confirm(action: str, detail: str) -> bool:
        return agent.settings.auto_approve
    return confirm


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
    agent = get_agent(session_id)
    return {
        "auto_approve": agent.settings.auto_approve,
        "thinking": agent.settings.thinking,
        "model": agent.model,
        "workspace": str(agent.settings.workspace_root()),
        "display_name": agent.settings.display_name,
        "tokens": agent.usage.total,
    }


@app.post("/api/settings")
def api_update_settings(req: SettingsRequest, session_id: str = "default"):
    agent = get_agent(session_id)
    if req.auto_approve is not None:
        agent.settings.auto_approve = req.auto_approve
    if req.thinking is not None:
        agent.settings.thinking = req.thinking
    return {"ok": True, "auto_approve": agent.settings.auto_approve,
            "thinking": agent.settings.thinking}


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
        items.append({"path": str(rel), "dir": path.is_dir(),
                      "size": 0 if path.is_dir() else path.stat().st_size})
        if len(items) >= 300:
            break
    return {"root": str(root), "items": items}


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


@app.get("/api/health")
def api_health():
    return {"ok": True}


# -- WebSocket ---------------------------------------------------------------

class WSState:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.interrupted = False

    async def emit(self, type_: str, **payload) -> None:
        await self.ws.send_json({"type": type_, **payload})


def make_callbacks(state: WSState) -> TurnCallbacks:  # pragma: no cover
    """Unused placeholder kept for API symmetry."""
    return TurnCallbacks()


async def _run_turn_async(agent: Agent, text: str, state: WSState) -> str:
    """Stream a turn, emitting websocket events; interruptible via state."""
    import anyio

    state.interrupted = False
    buf: dict = {}
    done_event = threading.Event()

    async def emit(type_: str, **payload):
        if not state.interrupted:
            await state.emit(type_, **payload)

    def on_text_chunk(chunk: str) -> None:
        if state.interrupted:
            raise InterruptedError()
        buf.setdefault("chunk_queue", []).append(chunk)

    cbs = TurnCallbacks(
        on_text_chunk=on_text_chunk,
        on_tool_call=lambda name, args: buf.setdefault("tool_queue", []).append((name, args)),
        on_tool_result=lambda name, result: buf.setdefault("result_queue", []).append((name, result)),
        on_status=lambda s: buf.setdefault("status_queue", []).append(s),
        on_thinking=lambda t: buf.setdefault("think_queue", []).append(t),
    )

    # Run the (synchronous) agent turn in a worker thread; pump queued events
    # to the websocket from the event loop.
    async def pump():
        while True:
            await anyio.sleep(0.04)
            if state.interrupted:
                return
            for queue, event in (("chunk_queue", "text_chunk"), ("status_queue", "status"),
                                 ("think_queue", "thinking"),
                                 ("tool_queue", "tool_call"), ("result_queue", "tool_result")):
                items = buf.pop(queue, [])
                for item in items:
                    if event == "text_chunk":
                        await emit(event, text=item)
                    elif event == "tool_call":
                        name, args = item
                        await emit(event, name=name, args=args)
                    elif event == "tool_result":
                        name, result = item
                        await emit(event, name=name, result=result)
                    elif event == "status":
                        await emit(event, status=item)
                    else:
                        await emit(event, text=item)
            if done_event.is_set():
                return

    result_box: dict = {}

    def worker():
        try:
            result_box["text"] = agent.run_turn(text, cbs)
        except InterruptedError:
            result_box["text"] = ""
            result_box["interrupted"] = True
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = str(exc)
        finally:
            done_event.set()

    async with anyio.create_task_group() as tg:
        tg.start_soon(pump)
        await anyio.to_thread.run_sync(worker)

    if "error" in result_box:
        await emit("error", message=result_box["error"])
        return ""
    return result_box.get("text", "")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    session_id = str(uuid.uuid4())
    agent = get_agent(session_id)
    agent.set_confirm(confirm_web(agent))

    await ws.send_json({"type": "hello", "session_id": session_id,
                        "model": agent.model,
                        "auto_approve": agent.settings.auto_approve,
                        "thinking": agent.settings.thinking})

    try:
        current_state: WSState | None = None
        while True:
            data = await ws.receive_json()
            msg_type = data.get("type", "chat")

            if msg_type == "interrupt":
                if current_state is not None:
                    current_state.interrupted = True
                    await current_state.emit("interrupted")
                continue

            if msg_type == "command":
                raw = data.get("text", "").strip()
                state = WSState(ws)
                result_box: dict = {}

                def run_cmd():
                    import contextlib
                    import io
                    with contextlib.redirect_stdout(io.StringIO()):
                        result_box["value"] = handle_command(agent, raw)

                import anyio
                await state.emit("command_echo", text=raw)
                await anyio.to_thread.run_sync(run_cmd)
                await state.emit("command_done", keep_open=result_box.get("value", True))
                continue

            if msg_type == "chat":
                text = data.get("text", "").strip()
                if not text:
                    continue
                state = WSState(ws)
                current_state = state
                await state.emit("start")
                try:
                    final = await _run_turn_async(agent, text, state)
                except WebSocketDisconnect:
                    raise
                await state.emit("done", text=final,
                                 tokens=agent.usage.total,
                                 estimate=estimate_tokens(text))
    except WebSocketDisconnect:
        pass
    finally:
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
