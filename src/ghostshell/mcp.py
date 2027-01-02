"""MCP (Model Context Protocol) client over stdio JSON-RPC.

Servers are configured in <workspace>/.ghostshell/mcp.json (or
~/.ghostshell/mcp.json):

    {"servers": {
        "fetcher": {"command": "python", "args": ["-m", "mcp_server_fetch"]}
    }}}

Each server is launched lazily, initialized, and its tools are converted
into OpenAI-style function schemas the agent can call directly. A broken
or missing server never crashes the agent - it just doesn't contribute
tools.
"""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from queue import Empty, Queue

from .config import Settings

PROTOCOL_VERSION = "2024-11-05"
START_TIMEOUT = 20.0
CALL_TIMEOUT = 120.0

_MCP_CONFIG_FILES = ["mcp.json"]


def _config_files(settings: Settings) -> list[Path]:
    return [
        Path.home() / ".ghostshell" / "mcp.json",
        settings.workspace_root() / ".ghostshell" / "mcp.json",
    ]


def load_mcp_config(settings: Settings) -> dict[str, dict]:
    """Merged server configs; project-level wins on name clashes."""
    servers: dict[str, dict] = {}
    for path in _config_files(settings):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for name, cfg in (data.get("servers") or {}).items():
            if isinstance(cfg, dict) and cfg.get("command"):
                servers[str(name)] = cfg
    return servers


class MCPConnection:
    """One stdio JSON-RPC server process."""

    def __init__(self, name: str, command: str, args: list[str], env: dict | None = None):
        self.name = name
        self.command = command
        self.args = list(args or [])
        self.env = env or {}
        self.proc: subprocess.Popen | None = None
        self._responses: dict[str, Queue] = {}
        self._lock = threading.Lock()
        self.tools: list[dict] = []
        self.error: str = ""

    # -- plumbing -----------------------------------------------------------

    def start(self) -> bool:
        try:
            self.proc = subprocess.Popen(
                [self.command, *self.args], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
            )
        except OSError as exc:
            self.error = f"cannot start: {exc}"
            return False
        threading.Thread(target=self._reader, daemon=True).start()
        try:
            self._request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ghostshell", "version": "0.6.1"},
            }, timeout=START_TIMEOUT)
            self._notify("notifications/initialized")
            tools_resp = self._request("tools/list", {}, timeout=START_TIMEOUT)
            self.tools = tools_resp.get("tools", []) if isinstance(tools_resp, dict) else []
            return True
        except Exception as exc:  # noqa: BLE001 - server problems must not kill the agent
            self.error = str(exc)
            self.stop()
            return False

    def _reader(self) -> None:
        if not self.proc or not self.proc.stdout:
            return
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg_id = message.get("id")
            if msg_id is not None:
                with self._lock:
                    queue = self._responses.pop(str(msg_id), None)
                if queue:
                    queue.put(message)

    def _request(self, method: str, params: dict, timeout: float = CALL_TIMEOUT) -> dict:
        if not self.proc or not self.proc.stdin:
            raise RuntimeError(f"server {self.name} not running")
        import uuid as _uuid
        msg_id = _uuid.uuid4().hex[:12]
        queue: Queue = Queue()
        with self._lock:
            self._responses[msg_id] = queue
        payload = json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
        self.proc.stdin.write(payload + "\n")
        self.proc.stdin.flush()
        try:
            message = queue.get(timeout=timeout)
        except Empty as exc:
            raise RuntimeError(f"timeout waiting for {method} from {self.name}") from exc
        if "error" in message:
            raise RuntimeError(f"{method} error: {message['error']}")
        return message.get("result", {})

    def _notify(self, method: str) -> None:
        if not self.proc or not self.proc.stdin:
            return
        payload = json.dumps({"jsonrpc": "2.0", "method": method})
        self.proc.stdin.write(payload + "\n")
        self.proc.stdin.flush()

    def call_tool(self, name: str, args: dict) -> str:
        result = self._request("tools/call", {"name": name, "arguments": args})
        parts: list[str] = []
        for item in result.get("content", []):
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        text = "\n".join(parts) or json.dumps(result)[:4000]
        if result.get("isError"):
            return f"MCP tool error: {text}"
        return text

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


class MCPManager:
    """Owns every configured connection; builds agent tool schemas."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.connections: dict[str, MCPConnection] = {}

    def ensure_started(self) -> dict[str, MCPConnection]:
        config = load_mcp_config(self.settings)
        for name, cfg in config.items():
            if name in self.connections:
                continue
            conn = MCPConnection(name, str(cfg["command"]),
                                 list(cfg.get("args", [])), cfg.get("env"))
            conn.start()
            self.connections[name] = conn
        return self.connections

    def schemas(self) -> list[dict]:
        """OpenAI-format tool schemas for every live server tool."""
        out: list[dict] = []
        for name, conn in self.ensure_started().items():
            for tool in conn.tools:
                out.append(_to_openai_schema(name, tool))
        return out

    def dispatch(self) -> dict[str, object]:
        """{'mcp__<server>__<tool>': callable(args) -> str}"""
        table: dict[str, object] = {}
        for name, conn in self.ensure_started().items():
            for tool in conn.tools:
                tool_name = str(tool.get("name", ""))
                if not tool_name:
                    continue
                table[f"mcp__{name}__{tool_name}"] = (
                    lambda args, _c=conn, _t=tool_name: _c.call_tool(_t, args or {})
                )
        return table

    def status(self) -> list[dict]:
        entries = []
        for name, cfg in load_mcp_config(self.settings).items():
            conn = self.connections.get(name)
            entries.append({
                "name": name,
                "command": f"{cfg['command']} {' '.join(cfg.get('args', []))}".strip(),
                "connected": bool(conn and conn.tools) and not conn.error,
                "tools": [t.get("name", "?") for t in (conn.tools if conn else [])],
                "error": conn.error if conn else "",
            })
        return entries

    def shutdown(self) -> None:
        for conn in self.connections.values():
            conn.stop()


def _to_openai_schema(server_name: str, tool: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": f"mcp__{server_name}__{tool.get('name', '')}",
            "description": (f"[{server_name}] " + str(tool.get("description", "")))[:900],
            "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
        },
    }
