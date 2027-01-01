"""Tool permission engine (Claude Code-style).

Modes:
  default      - ask before anything mutating (unless a rule says otherwise)
  acceptEdits  - auto-allow file edits (write/edit/move/delete), ask for shell
  plan         - deny every mutation (read-only planning mode)
  yolo         - allow everything (same as auto-approve; be careful)

Per-tool rules ("allow" | "deny" | "ask") are stored in settings files:
  ~/.ghostshell/settings.json        (user-level)
  <workspace>/.ghostshell/settings.json  (project-level, wins)
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import Settings

MODES = ("default", "acceptEdits", "plan", "yolo")
RULE_VALUES = ("allow", "deny", "ask")

# Tools that mutate the workspace / run things / reach outside. Everything
# else is read-only. record_finding only writes .ghostshell/findings.json and
# run_tests only runs the project's own pytest, so both stay un-gated.
MUTATING_TOOLS = {
    "write_file", "edit_file", "move_file", "delete_file",
    "run_shell", "git_commit", "http_request", "write_report", "task",
}
EDIT_TOOLS = {"write_file", "edit_file", "move_file", "delete_file"}


def _settings_files(settings: Settings) -> list[Path]:
    return [
        Path.home() / ".ghostshell" / "settings.json",
        settings.workspace_root() / ".ghostshell" / "settings.json",
    ]


def load_rules(settings: Settings) -> dict[str, str]:
    """Merged tool rules; project settings override user settings."""
    merged: dict[str, str] = {}
    for path in _settings_files(settings):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        rules = data.get("permissions", {})
        if isinstance(rules, dict):
            merged.update({str(k): str(v) for k, v in rules.items() if v in RULE_VALUES})
    return merged


def load_mode(settings: Settings) -> str:
    for path in reversed(_settings_files(settings)):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        mode = data.get("permission_mode", "")
        if mode in MODES:
            return mode
    return "default"


def set_mode(settings: Settings, mode: str) -> None:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    path = settings.workspace_root() / ".ghostshell" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
    data["permission_mode"] = mode
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def set_rule(settings: Settings, tool: str, value: str) -> None:
    if value not in RULE_VALUES:
        raise ValueError(f"rule must be one of {RULE_VALUES}")
    path = settings.workspace_root() / ".ghostshell" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
    permissions = data.setdefault("permissions", {})
    permissions[tool] = value
    data["permissions"] = permissions
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def check_tool(settings: Settings, tool: str, mode: str | None = None,
               rules: dict[str, str] | None = None) -> str:
    """Decide for one tool: 'allow', 'deny' or 'ask'.

    Pure function - the host (CLI/web) turns 'ask' into a prompt.
    """
    mode = mode or load_mode(settings)
    rules = rules if rules is not None else load_rules(settings)

    if tool in rules:                      # explicit rule always wins
        return rules[tool]
    if mode == "yolo":
        return "allow"
    if mode == "plan":
        return "deny" if tool in MUTATING_TOOLS else "allow"
    if mode == "acceptEdits" and tool in EDIT_TOOLS:
        return "allow"
    # default: ask for mutating tools, allow read-only
    return "ask" if tool in MUTATING_TOOLS else "allow"
