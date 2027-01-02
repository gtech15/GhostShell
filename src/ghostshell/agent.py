"""Streaming tool-calling agent loop against NVIDIA NIM (OpenAI-compatible).

One Agent instance owns: the OpenAI client, the current model, the message
history, token/cost accounting, and the memory file (GHOSTSHELL.md) and
plan (todos) context. run_turn() streams and reports progress via
callbacks so the CLI and web server share a single implementation.

v0.6.0: API retries with backoff, token-threshold auto-compaction, image
attachments for vision models, a thread-safe event queue for the web UI,
and the mission/OPPLAN slot used by mission.py.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from openai import OpenAI

from .config import (
    AUTO_COMPACT_TOKENS,
    COMPACT_AFTER_MESSAGES,
    COMPACT_KEEP_RECENT,
    MAX_HISTORY_MESSAGES,
    RETRY_ATTEMPTS,
    Settings,
)
from .profile import resolve_api_key
from .system_prompt import build_system_prompt
from .tools import (
    TOOL_SCHEMAS,  # noqa: F401 - re-exported for tests
    all_schemas,
    execute_tool,
    load_json_safe,
)


@dataclass
class Todo:
    text: str
    done: bool = False

    def render(self) -> str:
        mark = "x" if self.done else " "
        return f"[{mark}] {self.text}"


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens

    def estimated_cost_usd(self) -> float:
        """Rough NIM hosted pricing estimate."""
        return (self.input_tokens * 0.30 + self.output_tokens * 0.60) / 1_000_000


@dataclass
class TurnCallbacks:
    on_text_chunk: Callable[[str], None] = lambda chunk: None
    on_tool_call: Callable[[str, dict], None] = lambda name, args: None
    on_tool_result: Callable[[str, str], None] = lambda name, result: None
    on_status: Callable[[str], None] = lambda status: None
    on_thinking: Callable[[str], None] = lambda text: None


@dataclass
class Agent:
    settings: Settings
    model: str = ""
    history: list[dict] = field(default_factory=list)
    todos: list[Todo] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    mission: Any = None                 # mission.Mission (typed loosely: import cycle)
    _client: OpenAI | None = None
    _dispatcher: dict | None = None
    _mcp_manager: Any = None
    _mcp_registered: bool = False
    _subagent_depth: int = 0
    _pending_images: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    _events_lock: threading.Lock = field(default_factory=threading.Lock)

    # -- setup -------------------------------------------------------------

    def client(self) -> OpenAI:
        if self._client is None:
            key = self.settings.api_key or resolve_api_key()
            self._client = OpenAI(
                base_url=self.settings.base_url,
                api_key=key or "nvapi-missing",
            )
        return self._client

    def ensure_dispatcher(self):
        if self._dispatcher is None:
            from .tools import make_dispatcher, register_mcp
            extra: dict = {}
            if not self._mcp_registered:
                from .mcp import MCPManager
                self._mcp_manager = MCPManager(self.settings)
                try:
                    mcp_schemas = self._mcp_manager.schemas()
                    if mcp_schemas:
                        register_mcp(mcp_schemas, self._mcp_manager.dispatch())
                except Exception:  # noqa: BLE001 - MCP problems must not kill the agent
                    pass
                self._mcp_registered = True
            if self._mcp_manager is not None:
                extra = self._mcp_manager.dispatch()
            self._dispatcher = make_dispatcher(self.settings, self._confirm, agent=self,
                                               extra_dispatch=extra)
        return self._dispatcher

    def _confirm(self, action: str, detail: str) -> bool:
        # Replaced by the host (CLI/web) at runtime via set_confirm().
        return self.settings.auto_approve

    def set_confirm(self, confirm_fn: Callable[[str, str], bool]) -> None:
        self._confirm = confirm_fn  # type: ignore[method-assign]

    # -- event queue (drained by the web UI) --------------------------------

    def emit_event(self, kind: str, data) -> None:
        with self._events_lock:
            self.events.append({"kind": kind, "data": data})

    def drain_events(self) -> list[dict]:
        with self._events_lock:
            drained = self.events
            self.events = []
        return drained

    # -- memory (GHOSTSHELL.md, the CLAUDE.md equivalent) -------------------

    def read_memory(self) -> str:
        path = self.settings.memory_path()
        if path.exists():
            try:
                return path.read_text(encoding="utf-8")[:8000]
            except OSError:
                return ""
        return ""

    # -- plan / todos -------------------------------------------------------

    def render_todos(self) -> str:
        if not self.todos:
            return ""
        lines = ["Current task plan (todos):"]
        lines += [f"- {t.render()}" for t in self.todos]
        return "\n".join(lines)

    def set_todos(self, items: list[str]) -> None:
        self.todos = [Todo(text=t) for t in items]

    def mark_todo(self, index: int, done: bool = True) -> bool:
        if 0 <= index < len(self.todos):
            self.todos[index].done = done
            return True
        return False

    # -- system prompt ------------------------------------------------------

    def system_message(self) -> dict:
        from .skills import load_skills, render_skill_index
        from .subagents import load_agents, render_agent_index
        skills = load_skills(self.settings)
        agents = load_agents(self.settings)
        return {"role": "system", "content": build_system_prompt(
            display_name=self.settings.display_name,
            workspace=str(self.settings.workspace_root()),
            memory=self.read_memory(),
            todos=self.render_todos(),
            thinking=self.settings.thinking,
            skills=render_skill_index(skills),
            agents=render_agent_index(agents),
        )}

    # -- context compaction -------------------------------------------------

    def estimate_history_messages(self) -> int:
        return len([m for m in self.history if m.get("role") != "system"])

    def maybe_compact(self, force: bool = False) -> bool:
        """Summarize older history when the conversation grows long.

        Keeps COMPACT_KEEP_RECENT recent messages; everything before that
        is replaced by one assistant-authored summary. Returns True when
        compaction happened.
        """
        if not force and self.estimate_history_messages() < COMPACT_AFTER_MESSAGES:
            return False
        keep = COMPACT_KEEP_RECENT
        old = self.history[:-keep]
        recent = self.history[-keep:]
        if not old:
            return False
        self.on_status("compacting context...")
        summary_prompt = [
            {"role": "system", "content":
                "Summarize this conversation for an AI agent's working memory. "
                "Keep: user goals, decisions made, files changed, commands run, "
                "open problems. Be terse. Output only the summary."},
            *old,
        ]
        try:
            resp = self.client().chat.completions.create(
                model=self.model,
                messages=summary_prompt,
                max_tokens=700,
                temperature=0.2,
            )
            summary = resp.choices[0].message.content or "(empty summary)"
        except Exception:
            summary = "(compaction failed; older context was trimmed)"
        self.history = [
            {"role": "system", "content": f"[Earlier conversation, summarized]\n{summary}"},
            *recent,
        ]
        # Trim hard if still over max (rare; e.g. huge tool results)
        if len(self.history) > MAX_HISTORY_MESSAGES:
            self.history = [self.history[0], *self.history[-(MAX_HISTORY_MESSAGES - 1):]]
        return True

    def clear_history(self) -> None:
        self.history = []
        self.todos = []

    # -- status hook (used by web UI for 'thinking'/'compacting' labels) ----

    def on_status(self, status: str) -> None:
        pass

    # -- the turn -----------------------------------------------------------

    def _stream_create(self, messages: list[dict]):
        """create() with retry + backoff so a flaky API doesn't kill a turn."""
        last_error: Exception | None = None
        for attempt in range(RETRY_ATTEMPTS):
            try:
                return self.client().chat.completions.create(
                    model=self.model,
                    messages=messages,
                    tools=all_schemas(),
                    stream=True,
                    stream_options={"include_usage": True},
                    temperature=0.4,
                    max_tokens=4096,
                )
            except Exception as exc:  # noqa: BLE001 - retry any transport/API error
                last_error = exc
                if attempt + 1 < RETRY_ATTEMPTS:
                    self.on_status(f"API error ({type(exc).__name__}), retrying "
                                   f"{attempt + 1}/{RETRY_ATTEMPTS - 1}...")
                    time.sleep(1.5 * (attempt + 1))
        raise last_error  # type: ignore[misc]

    def _request_messages(self) -> list[dict]:
        """[system, *history] with pending images folded into the last user turn."""
        messages = [self.system_message(), *self.history]
        if self._pending_images and messages and messages[-1].get("role") == "user":
            last = messages[-1]
            content = last.get("content") or ""
            messages[-1] = {
                "role": "user",
                "content": [{"type": "text", "text": content}, *self._pending_images],
            }
            self._pending_images = []
        return messages

    def run_turn(self, user_input: str, callbacks: TurnCallbacks | None = None) -> str:
        """Run one user turn (possibly many model<->tool round trips).

        Returns the final assistant text. Streams via callbacks.
        """
        cbs = callbacks or TurnCallbacks()
        dispatcher = self.ensure_dispatcher()

        self.history.append({"role": "user", "content": user_input})
        final_text = ""

        for _round in range(12):  # safety valve against infinite tool loops
            # token-based auto-compaction before the request gets huge
            if estimate_tokens(str(self.history)) > AUTO_COMPACT_TOKENS:
                self.maybe_compact(force=True)
            messages = self._request_messages()
            stream = self._stream_create(messages)

            content_parts: list[str] = []
            thinking_parts: list[str] = []
            tool_calls_acc: dict[int, dict] = {}
            usage = None

            for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage = chunk.usage
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                if reasoning:
                    thinking_parts.append(reasoning)
                    cbs.on_thinking(reasoning)
                if delta.content:
                    content_parts.append(delta.content)
                    cbs.on_text_chunk(delta.content)
                for tc in delta.tool_calls or []:
                    slot = tool_calls_acc.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            slot["name"] += tc.function.name
                        if tc.function.arguments:
                            slot["args"] += tc.function.arguments

            if usage:
                self.usage.input_tokens += getattr(usage, "prompt_tokens", 0) or 0
                self.usage.output_tokens += getattr(usage, "completion_tokens", 0) or 0
                self.emit_event("usage_update", {"input": self.usage.input_tokens,
                                                 "output": self.usage.output_tokens,
                                                 "cost_usd": round(self.usage.estimated_cost_usd(), 6)})

            text = "".join(content_parts)
            calls = [
                {"id": slot["id"] or f"call_{i}", "name": slot["name"], "args": slot["args"]}
                for i, slot in sorted(tool_calls_acc.items())
            ]

            if calls:
                self.history.append({
                    "role": "assistant",
                    "content": text or None,
                    "tool_calls": [
                        {"id": c["id"], "type": "function",
                         "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
                        for c in calls
                    ],
                })
                for call in calls:
                    try:
                        args = load_json_safe(call["args"])
                    except Exception:
                        args = {}
                    cbs.on_tool_call(call["name"], args)
                    result = execute_tool(call["name"], args, dispatcher)
                    cbs.on_tool_result(call["name"], result)
                    self.history.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": result[:20000],
                    })
                continue  # next round: let the model react to tool results

            final_text = text
            self.history.append({"role": "assistant", "content": text})
            break

        self.maybe_compact()
        return final_text


def estimate_tokens(text: str) -> int:
    """Very rough token estimate (~4 chars/token). Good enough for a footer."""
    return max(1, len(text) // 4)
