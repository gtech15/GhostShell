"""Lifecycle hooks (Claude Code-style command hooks).

Hooks live in the settings files (user + project), same as permissions:

    {"hooks": {
        "pre_tool":  [{"matcher": "write_file|run_shell", "type": "command",
                       "command": "./ci/lint-changed.sh"}],
        "post_tool": [{"matcher": "*", "type": "command", "command": "notify-send done"}],
        "session_start": [{"type": "command", "command": "echo hi"}],
        "session_end":   [{"type": "command", "command": "echo bye"}]
    }}

A hook command receives a JSON payload on stdin:
    {"event": "pre_tool", "tool": "write_file", "args": {...}, "workspace": "..."}

Exit codes: 0 = ok (stdout shown for pre_tool as a warning), 2 = BLOCK the
tool call (stdout goes back to the model), anything else = ignored failure.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .config import Settings

EVENTS = ("session_start", "pre_tool", "post_tool", "session_end")


def _settings_files(settings: Settings) -> list[Path]:
    return [
        Path.home() / ".ghostshell" / "settings.json",
        settings.workspace_root() / ".ghostshell" / "settings.json",
    ]


def load_hooks(settings: Settings) -> dict[str, list[dict]]:
    """Merged hook config: {event: [{matcher, type, command}, ...]}."""
    merged: dict[str, list[dict]] = {event: [] for event in EVENTS}
    seen: set[tuple[str, str]] = set()
    for path in _settings_files(settings):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict):
            continue
        for event, entries in hooks.items():
            if event not in EVENTS or not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("type") != "command":
                    continue
                command = str(entry.get("command", "")).strip()
                if not command:
                    continue
                key = (event, command)
                if key in seen:
                    continue
                seen.add(key)
                merged[event].append({
                    "matcher": str(entry.get("matcher", "*")),
                    "command": command,
                })
    return merged


def _matches(matcher: str, tool: str) -> bool:
    if matcher in ("*", ""):
        return True
    import re
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return matcher == tool


def run_hook(command: str, payload: dict, timeout: int = 30) -> tuple[int, str]:
    """Run one hook command. Returns (exit_code, stdout+stderr).

    Hook failures are reported, never raised: a broken hook must not
    kill the agent, matching Claude Code's behaviour.
    """
    try:
        proc = subprocess.run(
            [command], shell=True, capture_output=True, text=True,
            timeout=timeout, input=json.dumps(payload),
        )
        return proc.returncode, (proc.stdout + proc.stderr).strip()[:4000]
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 1, f"hook error: {exc}"


def run_event(settings: Settings, event: str, payload: dict) -> list[tuple[str, int, str]]:
    """Fire every hook registered for one event.

    Returns [(command, exit_code, output)] - the caller decides what to do
    with exit code 2 on pre_tool (block the tool call).
    """
    results: list[tuple[str, int, str]] = []
    hooks = load_hooks(settings)
    for hook in hooks.get(event, []):
        tool = str(payload.get("tool", ""))
        if event in ("pre_tool", "post_tool") and not _matches(hook["matcher"], tool):
            continue
        code, output = run_hook(hook["command"], {"event": event, **payload})
        results.append((hook["command"], code, output))
    return results


def blocked_by(results: list[tuple[str, int, str]]) -> str | None:
    """Return the blocking reason if any pre_tool hook exited with code 2."""
    for _command, code, output in results:
        if code == 2:
            return output or "blocked by hook"
    return None
