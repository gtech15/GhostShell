"""Sub-agents (Claude Code Task tool + Decepticon specialist pattern).

The `task` tool spawns a fresh agent with its own context window, a
tighter system prompt and a restricted tool set, then returns its final
answer to the parent. Custom specialist agents live in

    ~/.ghostshell/agents/<name>.md
    <workspace>/.ghostshell/agents/<name>.md

with frontmatter:

    ---
    description: Use for exploration questions about the repo layout
    tools: read_file, list_files, grep_codebase, repo_map
    ---

    You are the repo exploration specialist. ... (system prompt body)

Built-in specialists: general-purpose, code-reviewer, security-reviewer
(finds vulnerabilities in the user's OWN code - the defensive mirror of
Decepticon's findings workflow, wired into findings.py).
"""

from __future__ import annotations

from pathlib import Path

from .config import Settings
from .skills import _parse_frontmatter  # same '--- key: value ---' format

MAX_DEPTH = 1  # subagents cannot nest further subagents

BUILTIN_AGENTS: dict[str, dict] = {
    "general-purpose": {
        "description": "Thorough multi-step research or coding work in a fresh context. "
                       "Give it a crisp description of what to find or do.",
        "tools": "*",
        "prompt": "",
    },
    "code-reviewer": {
        "description": "Reviews code for bugs, style breaks and design issues.",
        "tools": "read_file, list_files, grep_codebase, repo_map, git_diff, git_status",
        "prompt": "You are a senior code reviewer. Inspect the given code with your "
                  "read-only tools, then list concrete issues with file:line references "
                  "and a verdict. Do not modify files.",
    },
    "security-reviewer": {
        "description": "Defensive security review of the user's own code: injection, "
                       "path traversal, secrets, unsafe deserialization, bad crypto. "
                       "Record what it finds via record_finding.",
        "tools": "read_file, list_files, grep_codebase, repo_map, git_diff, record_finding",
        "prompt": "You are a defensive security reviewer. You review the user's OWN "
                  "code to find weaknesses before attackers do: injection flaws, path "
                  "traversal, hardcoded secrets, unsafe deserialization, weak crypto, "
                  "missing authorization. For every real issue call record_finding with "
                  "a clear title, severity (info/low/medium/high/critical), and evidence "
                  "(file:line + why it matters). Do not modify files. Do not test any "
                  "system other than the workspace. Finish with a short summary.",
    },
}


def agent_dirs(settings: Settings) -> list[Path]:
    return [
        Path.home() / ".ghostshell" / "agents",
        settings.workspace_root() / ".ghostshell" / "agents",
    ]


def load_agents(settings: Settings) -> dict[str, dict]:
    """Built-ins + custom .md agents; later dirs override by name."""
    agents: dict[str, dict] = {name: dict(spec) for name, spec in BUILTIN_AGENTS.items()}
    for directory in agent_dirs(settings):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            try:
                meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            name = path.stem
            agents[name] = {
                "description": meta.get("description", ""),
                "tools": meta.get("tools", "*"),
                "prompt": body,
            }
    return agents


def render_agent_index(agents: dict[str, dict]) -> str:
    """System-prompt block describing available specialists."""
    lines = ["", "=== Specialist sub-agents (task tool) ===",
             "For self-contained subtasks, spawn a specialist with "
             "task(description=..., prompt=..., agent=name). It runs in its own "
             "context and returns a final report. Use for: big searches, reviews, "
             "anything that would flood this conversation.", ""]
    for name in sorted(agents):
        lines.append(f"- {name}: {agents[name]['description'] or '(no description)'}")
    return "\n".join(lines)


class SubagentDepthError(RuntimeError):
    pass


def run_subagent(parent, agent_name: str, description: str, prompt: str) -> str:
    """Spawn a child agent and return its final text.

    `parent` is the main Agent instance (shares settings + model).
    """
    if getattr(parent, "_subagent_depth", 0) >= MAX_DEPTH:
        return "ERROR: sub-agents cannot spawn further sub-agents (depth limit)."

    agents = load_agents(parent.settings)
    spec = agents.get(agent_name) or agents["general-purpose"]
    allowed = {t.strip() for t in str(spec.get("tools", "*")).split(",") if t.strip()}

    from .agent import Agent, TurnCallbacks  # local import: avoids a cycle
    child = Agent(settings=parent.settings, model=parent.model)
    child._client = parent.client()
    child._subagent_depth = getattr(parent, "_subagent_depth", 0) + 1
    child.settings = parent.settings
    child._dispatcher = _filtered_dispatcher(parent, allowed)

    system = spec.get("prompt") or (
        "You are a focused GhostShell sub-agent. Complete the task with your "
        "tools, verify claims, and reply with a concise final report.")
    system += f"\n\nSub-task: {description[:400]}"
    child.history = [{"role": "system", "content": system}]

    parent.on_status(f"sub-agent {agent_name}: {description[:60]}")
    parent.emit_event("subagent_status", {"agent": agent_name, "phase": "running",
                                          "description": description[:200]})
    try:
        final = child.run_turn(prompt, TurnCallbacks(
            on_tool_call=lambda name, args: parent.emit_event(
                "subagent_tool", {"agent": agent_name, "tool": name}),
        ))
    except Exception as exc:  # noqa: BLE001 - report, don't crash the parent
        final = f"ERROR: sub-agent failed: {exc}"
    parent.emit_event("subagent_status", {"agent": agent_name, "phase": "done",
                                          "description": description[:200]})
    parent.on_status(f"sub-agent {agent_name} finished")
    return final or "(sub-agent returned no text)"


def _filtered_dispatcher(parent, allowed: set[str]) -> dict:
    """Parent's dispatcher restricted to the specialist's tool list ('*' = all)."""
    dispatcher = parent.ensure_dispatcher()
    if "*" in allowed:
        return dispatcher
    return {name: fn for name, fn in dispatcher.items()
            if name in allowed or name.startswith("mcp__")}
