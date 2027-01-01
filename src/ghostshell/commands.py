"""Slash-command handlers, shared by the CLI (and mirrored in the web UI).

Claude Code-style additions in v0.5.0: /plan, /todos, /memory, /compact,
/cost, /review, /think.
"""

from __future__ import annotations

import subprocess

from . import ui
from .agent import Agent
from .config import Settings
from .model_tiers import apply_tiers, set_tier
from .models import fetch_live_models
from .plugins import list_plugins
from .scope import load_scope
from .session import list_sessions, load_session, save_session

HELP_ENTRIES: list[tuple[str, str]] = [
    ("/plan <goal>", "draft a numbered task plan the agent works through"),
    ("/todos", "show the current task plan"),
    ("/done <n>", "mark plan item n as complete"),
    ("/memory", "show GHOSTSHELL.md (project memory)"),
    ("/memory edit", "open GHOSTSHELL.md in $EDITOR"),
    ("/compact", "manually compact the conversation context"),
    ("/cost", "token + estimated cost accounting for this session"),
    ("/review", "review uncommitted changes (git diff) with the model"),
    ("/think", "toggle extended thinking (step-by-step reasoning)"),
    ("/models", "list the live catalog, grouped by your free/paid tags"),
    ("/model", "pick a model interactively (or /model <id>)"),
    ("/tier <id> free|paid", "tag a model as free or paid (your own note)"),
    ("/auto on|off", "toggle auto-approve for writes & shell commands"),
    ("/workspace <path>", "change the sandboxed working directory"),
    ("/save [name]", "save the current conversation"),
    ("/load [name]", "load a saved conversation"),
    ("/sessions", "list saved conversations"),
    ("/plugins", "list loaded plugins"),
    ("/whoami", "show your saved display name"),
    ("/scope", "show the authorized-target scope, if any"),
    ("/clear", "clear conversation history"),
    ("/help", "show commands"),
    ("/exit", "quit"),
]

COMMANDS = [cmd.split(" ")[0] for cmd, _ in HELP_ENTRIES]


def handle_command(agent: Agent, raw: str) -> bool:
    """Execute one slash command. Returns False when the app should exit."""
    settings = agent.settings
    parts = raw.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/exit", "/quit"):
        return False
    if cmd == "/help":
        ui.print_help_table(HELP_ENTRIES)
    elif cmd == "/clear":
        agent.clear_history()
        ui.status_line("conversation cleared")
    elif cmd == "/whoami":
        ui.status_line(f"display name: {settings.display_name or '(not set)'}")
    elif cmd == "/auto":
        settings.auto_approve = (arg.lower() == "on") if arg else not settings.auto_approve
        ui.status_line(f"auto-approve {'ON -- be careful' if settings.auto_approve else 'OFF'}")
    elif cmd == "/workspace":
        path = settings.resolve_workspace(arg or None)
        agent._dispatcher = None  # rebind tools to the new workspace
        ui.status_line(f"workspace: {path}")
    elif cmd == "/scope":
        scope = load_scope(settings.workspace_root())
        if scope.active:
            for t in scope.targets:
                ui.console.print(f"  - {t}")
        else:
            ui.status_line("no scope.yaml in this workspace (advisory scope disabled)")
    elif cmd == "/plugins":
        plugins = list_plugins()
        if not plugins:
            ui.status_line("no plugins loaded (drop .py files in ~/.ghostshell/plugins/)")
        else:
            for p in plugins:
                if "error" in p:
                    ui.warn_line(f"{p['name']}: failed to load ({p['error']})")
                else:
                    ui.status_line(f"{p['name']}: tools {', '.join(p['tools'])}")
    elif cmd == "/models":
        _show_models(agent)
    elif cmd == "/model":
        _pick_model(agent, arg)
    elif cmd == "/tier":
        _set_tier(agent, arg)
    elif cmd == "/save":
        path = save_session(settings, agent.history, arg)
        ui.status_line(f"saved -> {path.name}")
    elif cmd == "/load":
        history = load_session(settings, arg)
        if history is None:
            ui.warn_line(f"no saved session matching '{arg}' (try /sessions)")
        else:
            agent.history = history
            ui.status_line(f"loaded '{arg}' ({len(history)} messages)")
    elif cmd == "/sessions":
        sessions = list_sessions(settings)
        if not sessions:
            ui.status_line("no saved sessions yet")
        for s in sessions:
            ui.console.print(f"  {s['name']}  [dim]{s['saved_at']} · {s['messages']} msgs[/dim]")
    elif cmd == "/plan":
        _make_plan(agent, arg)
    elif cmd == "/todos":
        _show_todos(agent)
    elif cmd == "/done":
        _mark_done(agent, arg)
    elif cmd == "/memory":
        _memory(settings, arg)
    elif cmd == "/compact":
        if agent.maybe_compact(force=True):
            ui.status_line(f"context compacted ({agent.estimate_history_messages()} messages kept)")
        else:
            ui.status_line("nothing to compact")
    elif cmd == "/cost":
        _cost(agent)
    elif cmd == "/review":
        _review(agent, arg)
    elif cmd == "/think":
        settings.thinking = not settings.thinking
        ui.status_line(f"extended thinking {'ON' if settings.thinking else 'OFF'}")
    else:
        ui.warn_line(f"unknown command '{cmd}' -- /help lists everything")
    return True


def is_command(text: str) -> bool:
    return text.strip().startswith("/")


# -- implementations ---------------------------------------------------------

def _show_models(agent: Agent) -> None:
    ids, live = fetch_live_models(base_url=agent.settings.base_url, api_key=agent.settings.api_key)
    groups = apply_tiers({"untagged": ids})
    source = "live NVIDIA catalog" if live else "offline fallback"
    ui.status_line(f"models ({source}):")
    for tier, tier_ids in groups.items():
        ui.console.print(f"  [{ui.FAINT}]{tier}:[/]")
        for mid in tier_ids:
            mark = f" [{ui.CLAY}]●[/]" if mid == agent.model else ""
            ui.console.print(f"    {mid}{mark}")


def _pick_model(agent: Agent, arg: str) -> None:
    if arg:
        agent.model = arg
        ui.status_line(f"model -> {arg}")
        return
    try:
        import questionary
        ids, live = fetch_live_models(base_url=agent.settings.base_url, api_key=agent.settings.api_key)
        choice = questionary.select("Pick a model", choices=ids).ask()
        if choice:
            agent.model = choice
            ui.status_line(f"model -> {choice}")
    except ImportError:
        ui.warn_line("install questionary for the interactive picker, or use /model <id>")


def _set_tier(agent: Agent, arg: str) -> None:
    try:
        model_id, tier = arg.rsplit(maxsplit=1)
    except ValueError:
        ui.warn_line("usage: /tier <model-id> free|paid")
        return
    try:
        applied = set_tier(model_id, tier)
        ui.status_line(f"{model_id} tagged {applied}")
    except ValueError as exc:
        ui.warn_line(str(exc))


def _make_plan(agent: Agent, goal: str) -> None:
    if not goal:
        ui.warn_line("usage: /plan <what you want done>")
        return
    ui.status_line("drafting task plan...")
    text = agent.run_turn(
        f"Create a short, concrete task plan (max 8 steps) for this goal. "
        f"Reply ONLY with the plan as numbered lines, no commentary.\nGoal: {goal}",
        None,
    )
    items = [line.lstrip(" 0123456789.-) ") for line in text.splitlines() if line.strip()]
    items = [i for i in items if len(i) > 2][:8]
    agent.set_todos(items)
    ui.print_todos([t.text for t in agent.todos], [t.done for t in agent.todos])
    ui.status_line("plan set -- now say 'go' (or just describe the work) and I'll execute it step by step")


def _show_todos(agent: Agent) -> None:
    if not agent.todos:
        ui.status_line("no task plan (use /plan <goal>)")
        return
    ui.print_todos([t.text for t in agent.todos], [t.done for t in agent.todos])


def _mark_done(agent: Agent, arg: str) -> None:
    try:
        index = int(arg)
    except ValueError:
        ui.warn_line("usage: /done <item number>")
        return
    if agent.mark_todo(index, True):
        ui.status_line(f"item {index} done")
        remaining = sum(1 for t in agent.todos if not t.done)
        if remaining == 0:
            ui.status_line("all plan items complete")
    else:
        ui.warn_line(f"no item {index}")


def _memory(settings: Settings, arg: str) -> None:
    path = settings.memory_path()
    if arg.lower() == "edit":
        editor = __import__("os").environ.get("EDITOR", "nano")
        subprocess.run([editor, str(path)])
        return
    if not path.exists():
        ui.status_line("no GHOSTSHELL.md yet -- create one with /memory edit, or ask me to write it")
        return
    ui.console.print(f"[bold]{path}[/bold]")
    ui.console.print(path.read_text(encoding="utf-8"))


def _cost(agent: Agent) -> None:
    u = agent.usage
    rate_in = 0.30 / 1_000_000   # rough NIM hosted pricing, input per token
    rate_out = 0.60 / 1_000_000  # rough NIM hosted pricing, output per token
    est = u.input_tokens * rate_in + u.output_tokens * rate_out
    ui.console.print(
        f"  input: {u.input_tokens:,} tokens   output: {u.output_tokens:,} tokens"
        f"   est. cost: [bold]{est:.4f} USD[/bold]  [dim](rough NIM estimate)[/dim]"
    )


def _review(agent: Agent, arg: str) -> None:
    try:
        diff = subprocess.run(
            ["git", "diff"], cwd=agent.settings.workspace_root(),
            capture_output=True, text=True, timeout=30,
        ).stdout
    except (subprocess.SubprocessError, FileNotFoundError):
        diff = ""
    if not diff.strip():
        ui.status_line("no uncommitted changes to review")
        return
    ui.status_line("reviewing uncommitted changes...")
    agent.run_turn(
        "Review this git diff like a careful senior engineer. List real issues "
        "(bugs, security, style breaks) with file:line, then one overall verdict. "
        "Be concise.\n\n" + diff[:14000],
        None,
    )
