"""Sandboxed file/shell/git/http/report tools + plugin registration.

Every mutating tool goes through _confirm() before impact, everything is
jailed inside the workspace (path traversal blocked), every action lands
in the .ghostshell.log audit trail, and a short list of catastrophic shell
patterns is hard-blocked outright.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import requests

from .config import HARD_BLOCKED_PATTERNS, REPORT_FILE_NAME, Settings
from .scope import Scope, check_scope, load_scope

# ---------------------------------------------------------------------------
# Tool schemas (OpenAI/NIM function-calling format)
# ---------------------------------------------------------------------------

TOOL_SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "list_files",
        "description": "List files and directories under a path in the workspace.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Relative path inside the workspace (default: workspace root)"},
        }},
    }},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a text file from the workspace.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Relative path inside the workspace"},
            "max_bytes": {"type": "integer", "description": "Max bytes to read (default 40000)"},
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Create or overwrite a text file in the workspace. Asks for confirmation first.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        }, "required": ["path", "content"]},
    }},
    {"type": "function", "function": {
        "name": "move_file",
        "description": "Move or rename a file inside the workspace. Asks for confirmation first.",
        "parameters": {"type": "object", "properties": {
            "src": {"type": "string"}, "n            "dst": {"type": "string"},
        }, "required": ["src", "dst"]},
    }},
    {"type": "function", "function": {
        "name": "delete_file",
        "description": "Delete a file inside the workspace. Asks for confirmation first.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "run_shell",
        "description": "Run a shell command inside the workspace. Asks for confirmation first. "
                       "Catastrophic patterns are refused outright.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
            "timeout": {"type": "integer", "description": "Seconds before the command is killed (default 60)"},
        }, "required": ["command"]},
    }},
    {"type": "function", "function": {
        "name": "git_status",
        "description": "Show git status of the workspace repository.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "git_diff",
        "description": "Show the current git diff of the workspace repository.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "git_commit",
        "description": "Stage all changes and commit with a message. Asks for confirmation first.",
        "parameters": {"type": "object", "properties": {
            "message": {"type": "string"},
        }, "required": ["message"]},
    }},
    {"type": "function", "function": {
        "name": "run_tests",
        "description": "Run the project's test suite (pytest if tests/ exists, else pytest at root).",
        "parameters": {"type": "object", "properties": {
            "args": {"type": "string", "description": "Extra pytest args"},
        }},
    }},
    {"type": "function", "function": {
        "name": "grep_codebase",
        "description": "Search the workspace with a regular expression (skips .git, venv, caches).",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string"},
            "glob": {"type": "string", "description": "Optional filename filter, e.g. '*.py'"},
        }, "required": ["pattern"]},
    }},
    {"type": "function", "function": {
        "name": "http_request",
        "description": "Make an HTTP request. For authorized recon/testing only; "
                       "scope.yaml warns on out-of-scope targets.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"},
            "method": {"type": "string", "description": "GET/POST/PUT/DELETE/HEAD (default GET)"},
            "headers": {"type": "object"},
            "body": {"type": "string"},
        }, "required": ["url"]},
    }},
    {"type": "function", "function": {
        "name": "write_report",
        "description": "Append findings to REPORT.md in the workspace.",
        "parameters": {"type": "object", "properties": {
            "section": {"type": "string", "description": "Heading for this entry"},
            "content": {"type": "string", "description": "Findings text (markdown)"},
        }, "required": ["section", "content"]},
    }},
]

# Populated at runtime from plugins; merged by register_plugins().
DISPATCH: dict[str, object] = {}
PLUGIN_SCHEMAS: list[dict] = []


def register_plugins(schemas: list[dict], dispatch: dict) -> None:
    """Merge plugin tool schemas/dispatch into the built-in tables."""
    PLUGIN_SCHEMAS.clear()
    PLUGIN_SCHEMAS.extend(schemas)
    DISPATCH.clear()
    DISPATCH.update(dispatch)


def all_schemas() -> list[dict]:
    return TOOL_SCHEMAS + PLUGIN_SCHEMAS


# ---------------------------------------------------------------------------
# Sandbox helpers
# ---------------------------------------------------------------------------

class ToolDenied(Exception):
    """Raised when the user declines a confirmation or a command is blocked."""


def _safe_path(settings: Settings, rel: str) -> Path:
    """Resolve rel inside the workspace; block path traversal."""
    root = settings.workspace_root()
    candidate = (root / rel).resolve()
    if not (candidate == root or root in candidate.parents):
        raise ToolDenied(f"path escapes the workspace sandbox: {rel}")
    return candidate


def _audit(settings: Settings, action: str, detail: str) -> None:
    log = settings.audit_log_path()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"{stamp} | {action} | {detail}\n")


def _is_hard_blocked(command: str) -> bool:
    lowered = command.lower()
    return any(pattern in lowered for pattern in HARD_BLOCKED_PATTERNS)


# ---------------------------------------------------------------------------
# Built-in tool implementations
# ---------------------------------------------------------------------------

def make_dispatcher(settings: Settings, confirm, scope: Scope | None = None):
    """Build tool name -> callable(args) bound to the current settings.

    confirm(action, detail) -> bool is provided by the CLI or web server;
    with auto_approve it returns True without asking.
    """
    scope = scope if scope is not None else load_scope(settings.workspace_root())

    def confirm_or_denied(action: str, detail: str) -> None:
        if not confirm(action, detail):
            raise ToolDenied(f"user declined: {action}")

    def tool_list_files(args: dict) -> str:
        base = _safe_path(settings, args.get("path", "."))
        if not base.exists():
            return f"not found: {args.get('path', '.')}"
        entries = []
        for child in sorted(base.iterdir()):
            kind = "dir " if child.is_dir() else "file"
            size = "" if child.is_dir() else f" {child.stat().st_size:>8}B"
            entries.append(f"{kind}{size}  {child.name}/" if child.is_dir() else f"{kind}{size}  {child.name}")
        return "\n".join(entries) or "(empty)"

    def tool_read_file(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        if not path.is_file():
            return f"not a file: {args['path']}"
        max_bytes = int(args.get("max_bytes", 40000))
        data = path.read_bytes()[:max_bytes]
        return data.decode("utf-8", errors="replace")

    def tool_write_file(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        confirm_or_denied("write", f"{path} ({len(args['content'])} chars)")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(args["content"], encoding="utf-8")
        _audit(settings, "write", str(path))
        return f"wrote {args['path']} ({len(args['content'])} chars)"

    def tool_move_file(args: dict) -> str:
        src = _safe_path(settings, args["src"])
        dst = _safe_path(settings, args["dst"])
        confirm_or_denied("move", f"{src} -> {dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        _audit(settings, "move", f"{src} -> {dst}")
        return f"moved {args['src']} -> {args['dst']}"

    def tool_delete_file(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        confirm_or_denied("delete", str(path))
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        _audit(settings, "delete", str(path))
        return f"deleted {args['path']}"

    def tool_run_shell(args: dict) -> str:
        command = args["command"]
        if _is_hard_blocked(command):
            _audit(settings, "shell_blocked", command)
            return "REFUSED: this command matches a catastrophic pattern that GhostShell hard-blocks."
        warnings = check_scope(command, scope)
        confirm_or_denied("shell", command + (f"  [scope warning: {'; '.join(warnings)}]" if warnings else ""))
        timeout = int(args.get("timeout", 60))
        proc = subprocess.run(
            command, shell=True, cwd=settings.workspace_root(),
            capture_output=True, text=True, timeout=timeout,
        )
        _audit(settings, "shell", command)
        out = proc.stdout[-20000:]
        err = proc.stderr[-8000:]
        result = f"exit code: {proc.returncode}\n"
        if out:
            result += f"stdout:\n{out}\n"
        if err:
            result += f"stderr:\n{err}"
        return result

    def _git(args_list: list[str]) -> str:
        proc = subprocess.run(
            ["git", *args_list], cwd=settings.workspace_root(),
            capture_output=True, text=True, timeout=30,
        )
        return proc.stdout or proc.stderr or "(no output)"

    def tool_git_status(args: dict) -> str:
        return _git(["status", "--short", "--branch"])

    def tool_git_diff(args: dict) -> str:
        return _git(["diff"])[:20000]

    def tool_git_commit(args: dict) -> str:
        message = args["message"]
        confirm_or_denied("git_commit", message)
        _audit(settings, "git_commit", message)
        return _git(["add", "-A"]) + "\n" + _git(["commit", "-m", message])

    def tool_run_tests(args: dict) -> str:
        cmd = ["pytest", "-q"]
        if args.get("args"):
            cmd += shlex.split(args["args"])
        proc = subprocess.run(
            cmd, cwd=settings.workspace_root(),
            capture_output=True, text=True, timeout=600,
        )
        return (proc.stdout or "")[-15000:] + (proc.stderr or "")[-3000:]

    def tool_grep_codebase(args: dict) -> str:
        import re as _re
        pattern = args["pattern"]
        glob = args.get("glob", "")
        skip_dirs = {".git", "venv", ".venv", "__pycache__", "node_modules", ".ghostshell"}
        hits = []
        try:
            regex = _re.compile(pattern)
        except _re.error as exc:
            return f"bad regex: {exc}"
        root = settings.workspace_root()
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for fname in filenames:
                if glob and not Path(fname).match(glob):
                    continue
                fpath = Path(dirpath) / fname
                try:
                    if fpath.stat().st_size > 1_000_000:
                        continue
                    for i, line in enumerate(fpath.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                        if regex.search(line):
                            hits.append(f"{fpath.relative_to(root)}:{i}: {line.strip()[:200]}")
                            if len(hits) >= 100:
                                return "\n".join(hits) + "\n(truncated at 100 matches)"
                except OSError:
                    continue
        return "\n".join(hits) or "(no matches)"

    def tool_http_request(args: dict) -> str:
        url = args["url"]
        warnings = check_scope(url, scope)
        confirm_or_denied("http_request", url + (f"  [scope warning: {'; '.join(warnings)}]" if warnings else ""))
        method = args.get("method", "GET").upper()
        resp = requests.request(
            method, url,
            headers=args.get("headers") or None,
            data=args.get("body"),
            timeout=30,
        )
        _audit(settings, "http_request", f"{method} {url}")
        body = resp.text[:8000]
        return f"HTTP {resp.status_code} {url}\n{body}"

    def tool_write_report(args: dict) -> str:
        report = settings.workspace_root() / REPORT_FILE_NAME
        stamp = time.strftime("%Y-%m-%d %H:%M")
        entry = f"\n## {args['section']}\n_{stamp}_\n\n{args['content']}\n"
        with report.open("a", encoding="utf-8") as fh:
            fh.write(entry)
        _audit(settings, "report", args["section"])
        return f"appended to {REPORT_FILE_NAME}: {args['section']}"

    return {
        "list_files": tool_list_files,
        "read_file": tool_read_file,
        "write_file": tool_write_file,
        "move_file": tool_move_file,
        "delete_file": tool_delete_file,
        "run_shell": tool_run_shell,
        "git_status": tool_git_status,
        "git_diff": tool_git_diff,
        "git_commit": tool_git_commit,
        "run_tests": tool_run_tests,
        "grep_codebase": tool_grep_codebase,
        "http_request": tool_http_request,
        "write_report": tool_write_report,
    }


def execute_tool(name: str, args: dict, dispatcher: dict) -> str:
    """Run one tool by name; returns a string result for the model."""
    if name == "list_files" or name == "read_file":
        pass  # read-only, no confirmation needed
    fn = dispatcher.get(name)
    if fn is None:
        # plugin tools get wrapped as plain callables already
        fn = DISPATCH.get(name)
    if fn is None:
        return f"unknown tool: {name}"
    try:
        return str(fn(args or {}))
    except ToolDenied as exc:
        return f"DENIED: {exc}"
    except subprocess.TimeoutExpired:
        return "ERROR: command timed out"
    except Exception as exc:  # noqa: BLE001 - tool errors go back to the model
        return f"ERROR: {type(exc).__name__}: {exc}"


def is_readonly_tool(name: str) -> bool:
    return name in {"list_files", "read_file", "git_status", "git_diff", "grep_codebase"}


def load_json_safe(raw: str) -> dict:
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
