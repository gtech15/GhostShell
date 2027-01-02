"""Sandboxed file/shell/git/web/report tools + permission gate + hooks.

Every mutating tool goes through the gate: pre_tool hooks (exit code 2
blocks), then the permission engine (allow / deny / ask), then the
host's confirm() for "ask". Everything is jailed inside the workspace
(path traversal blocked), file changes are checkpointed first, every
action lands in the .ghostshell.log audit trail, and a short list of
catastrophic shell patterns is hard-blocked outright.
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
        "name": "glob_files",
        "description": "Find files matching a glob pattern, e.g. 'src/**/*.py'.",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "Glob pattern relative to the workspace"},
        }, "required": ["pattern"]},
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
        "description": "Create or overwrite a text file in the workspace. Checkpointed; may ask for confirmation.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        }, "required": ["path", "content"]},
    }},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "Replace an exact string inside an existing file (token-efficient edit). "
                       "old_string must appear exactly once unless replace_all is true. Checkpointed.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
            "replace_all": {"type": "boolean", "description": "Replace every occurrence (default false)"},
        }, "required": ["path", "old_string", "new_string"]},
    }},
    {"type": "function", "function": {
        "name": "move_file",
        "description": "Move or rename a file inside the workspace. Checkpointed; may ask first.",
        "parameters": {"type": "object", "properties": {
            "src": {"type": "string"}, "dst": {"type": "string"},
        }, "required": ["src", "dst"]},
    }},
    {"type": "function", "function": {
        "name": "delete_file",
        "description": "Delete a file inside the workspace. Checkpointed; may ask first.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "run_shell",
        "description": "Run a shell command inside the workspace. Catastrophic patterns are refused "
                       "outright. Set background=true for long jobs, then poll with task_output.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
            "timeout": {"type": "integer", "description": "Seconds before the command is killed (default 60)"},
            "background": {"type": "boolean", "description": "Run as a background task; returns a task id"},
        }, "required": ["command"]},
    }},
    {"type": "function", "function": {
        "name": "task_status",
        "description": "Check whether a background task is still running.",
        "parameters": {"type": "object", "properties": {
            "task_id": {"type": "string"},
        }, "required": ["task_id"]},
    }},
    {"type": "function", "function": {
        "name": "task_output",
        "description": "Read the output of a background task so far.",
        "parameters": {"type": "object", "properties": {
            "task_id": {"type": "string"},
            "tail": {"type": "integer", "description": "Last N characters to return (default 4000)"},
        }, "required": ["task_id"]},
    }},
    {"type": "function", "function": {
        "name": "task_stop",
        "description": "Stop a background task.",
        "parameters": {"type": "object", "properties": {
            "task_id": {"type": "string"},
        }, "required": ["task_id"]},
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
        "description": "Stage all changes and commit with a message. May ask for confirmation.",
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
        "name": "repo_map",
        "description": "A compact map of the repository: tree, file sizes, and top-level "
                       "def/class signatures. Great for orientation in unfamiliar code.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "web_fetch",
        "description": "Fetch a web page or API and return readable text. For docs and references.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"},
        }, "required": ["url"]},
    }},
    {"type": "function", "function": {
        "name": "web_search",
        "description": "Search the web (DuckDuckGo) and return titles, URLs and snippets.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "http_request",
        "description": "Make a raw HTTP request. For authorized testing only; scope.yaml "
                       "warnings apply and it may ask for confirmation.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"},
            "method": {"type": "string", "description": "GET/POST/PUT/DELETE/HEAD (default GET)"},
            "headers": {"type": "object"},
            "body": {"type": "string"},
        }, "required": ["url"]},
    }},
    {"type": "function", "function": {
        "name": "read_image",
        "description": "Attach an image file (png/jpg/gif/webp) from the workspace so the "
                       "model can see it with the next message (needs a vision model).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "record_finding",
        "description": "Record a finding (bug, security issue, observation) with severity and "
                       "evidence. Powers /findings and /report.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"},
            "severity": {"type": "string", "enum": ["info", "low", "medium", "high", "critical"]},
            "evidence": {"type": "string", "description": "file:line refs, command output, why it matters"},
            "notes": {"type": "string", "description": "Fix suggestion or extra context"},
        }, "required": ["title"]},
    }},
    {"type": "function", "function": {
        "name": "write_report",
        "description": "Append findings to REPORT.md in the workspace.",
        "parameters": {"type": "object", "properties": {
            "section": {"type": "string", "description": "Heading for this entry"},
            "content": {"type": "string", "description": "Findings text (markdown)"},
        }, "required": ["section", "content"]},
    }},
    {"type": "function", "function": {
        "name": "read_skill",
        "description": "Load the full instructions of a skill by name (see the skill list "
                       "in your system prompt).",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
        }, "required": ["name"]},
    }},
    {"type": "function", "function": {
        "name": "task",
        "description": "Spawn a specialist sub-agent for a self-contained subtask. It runs "
                       "with its own context and tools, then returns a final report.",
        "parameters": {"type": "object", "properties": {
            "description": {"type": "string", "description": "Short, imperative task description"},
            "prompt": {"type": "string", "description": "Full instructions for the sub-agent"},
            "agent": {"type": "string", "description": "Specialist name (default general-purpose)"},
        }, "required": ["description", "prompt"]},
    }},
]

# Populated at runtime from plugins + MCP; merged by register_plugins()/register_mcp().
DISPATCH: dict[str, object] = {}
PLUGIN_SCHEMAS: list[dict] = []


def register_plugins(schemas: list[dict], dispatch: dict) -> None:
    """Merge plugin tool schemas/dispatch into the built-in tables."""
    PLUGIN_SCHEMAS.clear()
    PLUGIN_SCHEMAS.extend(schemas)
    DISPATCH.clear()
    DISPATCH.update(dispatch)


def register_mcp(schemas: list[dict], dispatch: dict) -> None:
    """Merge MCP server tools in (plugins first, then MCP, MCP wins on clash)."""
    PLUGIN_SCHEMAS.extend(schemas)
    DISPATCH.update(dispatch)


def all_schemas() -> list[dict]:
    return TOOL_SCHEMAS + PLUGIN_SCHEMAS


# ---------------------------------------------------------------------------
# Sandbox helpers
# ---------------------------------------------------------------------------

class ToolDenied(Exception):
    """Raised when a tool call is blocked (declined, denied mode, or hook)."""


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
# Dispatcher
# ---------------------------------------------------------------------------

def make_dispatcher(settings: Settings, confirm, scope: Scope | None = None,
                    agent=None, extra_dispatch: dict | None = None):
    """Build tool name -> callable(args) bound to the current settings.

    confirm(action, detail) -> bool is the host's "ask" channel (CLI prompt
    or web dialog); it is only called when the permission engine says "ask"
    and auto_approve is off.
    """
    from . import checkpoint, findings, repomap, webutils
    from . import subagents as subagents_mod
    from . import tasks as tasks_mod
    from . import hooks as hooks_mod
    from . import permissions as perms_mod
    from . import skills as skills_mod

    scope = scope if scope is not None else load_scope(settings.workspace_root())
    task_manager = tasks_mod.BackgroundTaskManager()
    root = settings.workspace_root()

    # -- the gate: hooks -> permission -> ask ------------------------------

    def gate(tool: str, args: dict, action: str, detail: str) -> None:
        results = hooks_mod.run_event(settings, "pre_tool",
                                      {"tool": tool, "args": args, "workspace": str(root)})
        block = hooks_mod.blocked_by(results)
        if block:
            _audit(settings, "hook_block", f"{tool}: {block[:200]}")
            raise ToolDenied(f"blocked by hook: {block}")
        decision = perms_mod.check_tool(settings, tool)
        if decision == "deny":
            raise ToolDenied(f"permission mode '{perms_mod.load_mode(settings)}' denies '{tool}'")
        if decision == "ask" and not settings.auto_approve:
            if not confirm(action, detail):
                raise ToolDenied(f"user declined: {action}")

    def after(tool: str, args: dict, result: str) -> None:
        hooks_mod.run_event(settings, "post_tool",
                            {"tool": tool, "args": args, "workspace": str(root),
                             "result_head": result[:500]})

    # -- built-in tools -----------------------------------------------------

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

    def tool_glob_files(args: dict) -> str:
        pattern = args["pattern"].lstrip("/")
        matches = sorted(root.glob(pattern))
        if not matches:
            return "(no matches)"
        lines = [str(m.relative_to(root)) for m in matches[:200]]
        return "\n".join(lines) + ("" if len(matches) <= 200 else f"\n(truncated, {len(matches)} total)")

    def tool_read_file(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        if not path.is_file():
            return f"not a file: {args['path']}"
        max_bytes = int(args.get("max_bytes", 40000))
        data = path.read_bytes()[:max_bytes]
        return data.decode("utf-8", errors="replace")

    def _write(path: Path, content: str, tool: str, args: dict, label: str) -> str:
        rel = path.relative_to(root)
        _checkpoint_safe(settings, str(rel), label)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _audit(settings, "write", str(path))
        after(tool, args, f"ok {rel}")
        return f"wrote {rel} ({len(content)} chars)"

    def _checkpoint_safe(settings_: Settings, rel: str, label: str) -> None:
        """Best-effort snapshot: a checkpoint failure must never block an edit."""
        try:
            checkpoint.snapshot(settings_, rel, label)
        except OSError:
            pass

    def tool_write_file(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        gate("write_file", args, "write", f"{path} ({len(args['content'])} chars)")
        return _write(path, args["content"], "write_file", args, "write")

    def tool_edit_file(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        if not path.is_file():
            return f"not a file: {args['path']}"
        text = path.read_text(encoding="utf-8")
        old = args["old_string"]
        new = args["new_string"]
        count = text.count(old)
        if count == 0:
            return f"ERROR: old_string not found in {args['path']}"
        if count > 1 and not args.get("replace_all"):
            return f"ERROR: old_string appears {count} times in {args['path']}; make it unique or pass replace_all=true"
        gate("edit_file", args, "edit", f"{path} ({count} occurrence(s))")
        if args.get("replace_all"):
            updated = text.replace(old, new)
        else:
            updated = text.replace(old, new, 1)
        _write(path, updated, "edit_file", args, "edit")
        return f"edited {args['path']} ({count} replacement(s))"

    def tool_move_file(args: dict) -> str:
        src = _safe_path(settings, args["src"])
        dst = _safe_path(settings, args["dst"])
        gate("move_file", args, "move", f"{src} -> {dst}")
        _checkpoint_safe(settings, args["src"], "move-src")
        _checkpoint_safe(settings, args["dst"], "move-dst")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        _audit(settings, "move", f"{src} -> {dst}")
        after("move_file", args, "ok")
        return f"moved {args['src']} -> {args['dst']}"

    def tool_delete_file(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        gate("delete_file", args, "delete", str(path))
        _checkpoint_safe(settings, args["path"], "delete")
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        _audit(settings, "delete", str(path))
        after("delete_file", args, "ok")
        return f"deleted {args['path']}"

    def tool_run_shell(args: dict) -> str:
        command = args["command"]
        if _is_hard_blocked(command):
            _audit(settings, "shell_blocked", command)
            return "REFUSED: this command matches a catastrophic pattern that GhostShell hard-blocks."
        warnings = check_scope(command, scope)
        gate("run_shell", args, "shell",
             command + (f"  [scope warning: {'; '.join(warnings)}]" if warnings else ""))
        if args.get("background"):
            task_id = task_manager.start(command, root, timeout=int(args.get("timeout", 600)))
            _audit(settings, "shell_bg", f"{task_id}: {command}")
            return f"background task started: {task_id} (poll with task_output)"
        timeout = int(args.get("timeout", 60))
        proc = subprocess.run(
            command, shell=True, cwd=root,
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
        after("run_shell", args, result[:300])
        return result

    def tool_task_status(args: dict) -> str:
        status = task_manager.status(args["task_id"])
        return json.dumps(status, indent=2) if status else f"no such task: {args['task_id']}"

    def tool_task_output(args: dict) -> str:
        return task_manager.output(args["task_id"], tail=int(args.get("tail", 4000))) or "(no output yet)"

    def tool_task_stop(args: dict) -> str:
        return task_manager.stop(args["task_id"])

    def _git(args_list: list[str]) -> str:
        proc = subprocess.run(
            ["git", *args_list], cwd=root,
            capture_output=True, text=True, timeout=30,
        )
        return proc.stdout or proc.stderr or "(no output)"

    def tool_git_status(args: dict) -> str:
        return _git(["status", "--short", "--branch"])

    def tool_git_diff(args: dict) -> str:
        return _git(["diff"])[:20000]

    def tool_git_commit(args: dict) -> str:
        message = args["message"]
        gate("git_commit", args, "git_commit", message)
        _audit(settings, "git_commit", message)
        result = _git(["add", "-A"]) + "\n" + _git(["commit", "-m", message])
        after("git_commit", args, result[:300])
        return result

    def tool_run_tests(args: dict) -> str:
        cmd = ["pytest", "-q"]
        if args.get("args"):
            cmd += shlex.split(args["args"])
        proc = subprocess.run(
            cmd, cwd=root,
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

    def tool_repo_map(args: dict) -> str:
        return repomap.build_repo_map(root)

    def tool_web_fetch(args: dict) -> str:
        return webutils.web_fetch(args["url"])

    def tool_web_search(args: dict) -> str:
        return webutils.web_search(args["query"])

    def tool_http_request(args: dict) -> str:
        url = args["url"]
        warnings = check_scope(url, scope)
        gate("http_request", args, "http_request",
             url + (f"  [scope warning: {'; '.join(warnings)}]" if warnings else ""))
        method = args.get("method", "GET").upper()
        resp = requests.request(
            method, url,
            headers=args.get("headers") or None,
            data=args.get("body"),
            timeout=30,
        )
        _audit(settings, "http_request", f"{method} {url}")
        body = resp.text[:8000]
        after("http_request", args, f"HTTP {resp.status_code}")
        return f"HTTP {resp.status_code} {url}\n{body}"

    def tool_read_image(args: dict) -> str:
        path = _safe_path(settings, args["path"])
        if not path.is_file():
            return f"not a file: {args['path']}"
        ext = path.suffix.lower().lstrip(".")
        mimes = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                 "gif": "image/gif", "webp": "image/webp"}
        if ext not in mimes:
            return f"unsupported image type: {ext} (use png/jpg/jpeg/gif/webp)"
        size = path.stat().st_size
        if size > 5 * 1024 * 1024:
            return "image too large (>5MB)"
        if agent is None:
            return f"image ok: {args['path']} ({size} bytes) - vision not wired in this host"
        import base64
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        agent._pending_images.append(
            {"type": "image_url", "image_url": {"url": f"data:{mimes[ext]};base64,{data}"}},
        )
        return f"image attached: {args['path']} ({size} bytes). It will be sent with the model's next request."

    def tool_record_finding(args: dict) -> str:
        finding = findings.record_finding(
            settings, args["title"], args.get("severity", "info"),
            args.get("evidence", ""), args.get("notes", ""))
        if agent is not None:
            agent.emit_event("finding_recorded", finding)
        _audit(settings, "finding", f"{finding['severity']}: {finding['title']}")
        return (f"recorded finding #{finding['id']} [{finding['severity']}] {finding['title']} "
                f"(see /findings, /report)")

    def tool_write_report(args: dict) -> str:
        gate("write_report", args, "report", args["section"])
        report = root / REPORT_FILE_NAME
        stamp = time.strftime("%Y-%m-%d %H:%M")
        entry = f"\n## {args['section']}\n_{stamp}_\n\n{args['content']}\n"
        with report.open("a", encoding="utf-8") as fh:
            fh.write(entry)
        _audit(settings, "report", args["section"])
        after("write_report", args, "ok")
        return f"appended to {REPORT_FILE_NAME}: {args['section']}"

    def tool_read_skill(args: dict) -> str:
        skills = skills_mod.load_skills(settings)
        skill = skills.get(args["name"])
        if skill is None:
            known = ", ".join(sorted(skills)) or "(none installed)"
            return f"no skill named '{args['name']}'. Known skills: {known}"
        return f"# skill: {skill.name}\n\n{skill.body}"

    def tool_task(args: dict) -> str:
        gate("task", args, "sub-agent", args.get("description", "")[:200])
        if agent is None:
            return "ERROR: sub-agents need a live agent (not available in this host)"
        name = args.get("agent") or "general-purpose"
        return subagents_mod.run_subagent(agent, name, args["description"], args["prompt"])

    dispatcher = {
        "list_files": tool_list_files,
        "glob_files": tool_glob_files,
        "read_file": tool_read_file,
        "write_file": tool_write_file,
        "edit_file": tool_edit_file,
        "move_file": tool_move_file,
        "delete_file": tool_delete_file,
        "run_shell": tool_run_shell,
        "task_status": tool_task_status,
        "task_output": tool_task_output,
        "task_stop": tool_task_stop,
        "git_status": tool_git_status,
        "git_diff": tool_git_diff,
        "git_commit": tool_git_commit,
        "run_tests": tool_run_tests,
        "grep_codebase": tool_grep_codebase,
        "repo_map": tool_repo_map,
        "web_fetch": tool_web_fetch,
        "web_search": tool_web_search,
        "http_request": tool_http_request,
        "read_image": tool_read_image,
        "record_finding": tool_record_finding,
        "write_report": tool_write_report,
        "read_skill": tool_read_skill,
        "task": tool_task,
    }
    if extra_dispatch:
        dispatcher.update(extra_dispatch)
    return dispatcher


def execute_tool(name: str, args: dict, dispatcher: dict) -> str:
    """Run one tool by name; returns a string result for the model."""
    fn = dispatcher.get(name)
    if fn is None:
        fn = DISPATCH.get(name)  # plugin + MCP tools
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
    return name in {
        "list_files", "glob_files", "read_file", "git_status", "git_diff",
        "grep_codebase", "repo_map", "web_fetch", "web_search", "read_skill",
        "task_status", "task_output",
    }


def load_json_safe(raw: str) -> dict:
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
