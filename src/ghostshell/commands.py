"""Slash-command handlers, shared by the CLI (and mirrored in the web UI).

Claude Code-style command surface: /plan /todos /memory /compact /cost
/review /think /init /permissions /hooks /skills /agents /mcp /rewind
/checkpoints /findings /report /export /status /doctor /security-review.
Mission-mode (Decepticon-style OPPLAN + Devin-style autonomy):
/mission <goal|show|approve|abort> and /autonomous <goal>. Custom
commands load from .ghostshell/commands/*.md.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import ui
from .agent import Agent
from .config import Settings
from .model_tiers import apply_tiers, set_tier
from .models import fetch_live_models
from .plugins import list_plugins
from .scope import load_scope
from .session import list_sessions, load_session, save_session

HELP_ENTRIES: list[tuple[str, str]] = [
    # planning + memory
    ("/plan <goal>", "draft a numbered task plan the agent works through"),
    ("/todos", "show the current task plan"),
    ("/done <n>", "mark plan item n as complete"),
    ("/init", "scan the workspace and bootstrap GHOSTSHELL.md project memory"),
    ("/memory", "show GHOSTSHELL.md (project memory)"),
    ("/memory edit", "open GHOSTSHELL.md in $EDITOR"),
    ("/compact", "manually compact the conversation context"),
    # autonomous mission mode (OPPLAN)
    ("/mission <goal>", "draft a mission: objectives + constraints for autonomous run"),
    ("/mission show|approve|abort", "inspect / start / stop the drafted mission"),
    ("/autonomous <goal>", "one shot: draft mission + approve + run autonomously"),
    # safety + extensibility
    ("/permissions [mode|tool a|d|k]", "show or set permission mode / tool rules"),
    ("/hooks", "list configured lifecycle hooks"),
    ("/skills [name]", "list skills (or show one skill's instructions)"),
    ("/agents", "list specialist sub-agents available to the task tool"),
    ("/mcp", "show MCP server connections and their tools"),
    ("/plugins", "list loaded plugins"),
    # undo + evidence
    ("/rewind", "undo the last file change (restore newest checkpoint)"),
    ("/checkpoints", "list file checkpoints"),
    ("/findings", "list recorded findings"),
    ("/report", "export all findings to a markdown report"),
    ("/review", "review uncommitted changes (git diff) with the model"),
    ("/security-review", "defensive security review via the security-reviewer sub-agent"),
    # session + models
    ("/cost", "token + estimated cost accounting for this session"),
    ("/usage", "alias of /cost"),
    ("/status", "session status: model, workspace, context, tools, extras"),
    ("/doctor", "health check: config, API, dependencies, permissions"),
    ("/models", "list the live catalog, grouped by your free/paid tags"),
    ("/model [id]", "pick a model interactively (or /model <id>)"),
    ("/tier <id> free|paid", "tag a model as free or paid (your own note)"),
    ("/think", "toggle extended thinking (step-by-step reasoning)"),
    ("/export [path]", "export the conversation to a markdown file"),
    ("/save [name]", "save the current conversation"),
    ("/load [name]", "load a saved conversation"),
    ("/sessions", "list saved conversations"),
    # workspace + misc
    ("/auto on|off", "toggle auto-approve for writes & shell commands"),
    ("/workspace <path>", "change the sandboxed working directory"),
    ("/whoami", "show your saved display name"),
    ("/scope", "show the authorized-target scope, if any"),
    ("/clear", "clear conversation history"),
    ("/help", "show commands"),
    ("/exit", "quit"),
]

COMMANDS = [cmd.split(" ")[0] for cmd, _ in HELP_ENTRIES]


def is_command(text: str) -> bool:
    return text.strip().startswith("/")


# -- custom commands (.ghostshell/commands/*.md) ------------------------------

def load_custom_commands(settings: Settings) -> dict[str, dict]:
    """/name -> {description, template} from markdown files.

    Optional frontmatter: '--- description: ... ---'; $ARGUMENTS in the
    template is replaced with whatever the user typed after the command.
    """
    from .skills import _parse_frontmatter
    commands: dict[str, dict] = {}
    for directory in settings.custom_commands_dirs():
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            try:
                meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            commands[f"/{path.stem}"] = {
                "description": meta.get("description", ""),
                "template": body,
            }
    return commands


def all_commands(settings: Settings) -> list[str]:
    return COMMANDS + sorted(load_custom_commands(settings))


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
        _list_custom_commands(settings)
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
    elif cmd == "/init":
        _init_memory(agent)
    elif cmd == "/memory":
        _memory(settings, arg)
    elif cmd == "/compact":
        if agent.maybe_compact(force=True):
            ui.status_line(f"context compacted ({agent.estimate_history_messages()} messages kept)")
        else:
            ui.status_line("nothing to compact")
    elif cmd == "/permissions":
        _permissions(settings, arg)
    elif cmd == "/hooks":
        _hooks(settings)
    elif cmd == "/skills":
        _skills(settings, arg)
    elif cmd == "/agents":
        _agents(settings)
    elif cmd == "/mcp":
        _mcp(agent)
    elif cmd == "/rewind":
        _rewind(agent)
    elif cmd == "/checkpoints":
        _checkpoints(agent)
    elif cmd == "/findings":
        _findings(agent)
    elif cmd == "/report":
        _report(agent)
    elif cmd == "/review":
        _review(agent, arg)
    elif cmd == "/security-review":
        _security_review(agent, arg)
    elif cmd in ("/cost", "/usage"):
        _cost(agent)
    elif cmd == "/status":
        _status(agent)
    elif cmd == "/doctor":
        _doctor(agent)
    elif cmd == "/export":
        _export(agent, arg)
    elif cmd == "/think":
        settings.thinking = not settings.thinking
        ui.status_line(f"extended thinking {'ON' if settings.thinking else 'OFF'}")
    elif cmd == "/mission":
        _mission(agent, arg)
    elif cmd == "/autonomous":
        _autonomous(agent, arg)
    else:
        custom = load_custom_commands(settings).get(cmd)
        if custom:
            prompt = custom["template"].replace("$ARGUMENTS", arg)
            agent.run_turn(prompt, None)
        else:
            ui.warn_line(f"unknown command '{cmd}' -- /help lists everything")
    return True


# -- implementations ---------------------------------------------------------

def _list_custom_commands(settings: Settings) -> None:
    custom = load_custom_commands(settings)
    if custom:
        ui.console.print(f"\n[{ui.CLAY}]custom commands[/] (from .ghostshell/commands/):")
        for name, spec in custom.items():
            ui.console.print(f"  {name}  [dim]{spec['description'][:60]}[/dim]")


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
        agent.settings.model = arg
        agent._client = None
        ui.status_line(f"model -> {arg}")
        return
    try:
        import questionary
        ids, live = fetch_live_models(base_url=agent.settings.base_url, api_key=agent.settings.api_key)
        choice = questionary.select("Pick a model", choices=ids).ask()
        if choice:
            agent.model = choice
            agent.settings.model = choice
            agent._client = None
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


def _init_memory(agent: Agent) -> None:
    """Claude Code /init: scan the project, bootstrap GHOSTSHELL.md."""
    from .repomap import build_repo_map, init_memory_skeleton
    settings = agent.settings
    path = settings.memory_path()
    if path.exists():
        ui.warn_line("GHOSTSHELL.md already exists -- /init will not overwrite it")
        return
    ui.status_line("scanning workspace...")
    repo_map = build_repo_map(settings.workspace_root())
    skeleton = init_memory_skeleton(settings.workspace_root(), repo_map)
    path.write_text(skeleton, encoding="utf-8")
    ui.status_line("wrote draft GHOSTSHELL.md; asking the model to refine it...")
    agent.run_turn(
        "Read GHOSTSHELL.md in the workspace, explore the project with your "
        "read-only tools (repo_map, read_file), and rewrite GHOSTSHELL.md so the "
        "'Commands' and 'Conventions' sections describe THIS project accurately. "
        "Keep it under 80 lines. Confirm the result to the user in one line.", None)
    ui.status_line("project memory ready (/memory to view, /memory edit to tweak)")


def _memory(settings: Settings, arg: str) -> None:
    path = settings.memory_path()
    if arg.lower() == "edit":
        editor = __import__("os").environ.get("EDITOR", "nano")
        subprocess.run([editor, str(path)])
        return
    if not path.exists():
        ui.status_line("no GHOSTSHELL.md yet -- create one with /init, /memory edit, or ask me")
        return
    ui.console.print(f"[bold]{path}[/bold]")
    ui.console.print(path.read_text(encoding="utf-8"))


def _permissions(settings: Settings, arg: str) -> None:
    from . import permissions as perms
    if not arg:
        mode = perms.load_mode(settings)
        rules = perms.load_rules(settings)
        ui.status_line(f"permission mode: {mode}  (modes: {', '.join(perms.MODES)})")
        ui.status_line("auto-approve: " + ("ON" if settings.auto_approve else "OFF"))
        if rules:
            ui.console.print("  tool rules:")
            for tool, rule in sorted(rules.items()):
                ui.console.print(f"    {tool}: {rule}")
        else:
            ui.status_line("  no explicit tool rules (default policy applies)")
        return
    if arg in perms.MODES:
        perms.set_mode(settings, arg)
        ui.status_line(f"permission mode -> {arg}")
        return
    # syntax: /permissions <tool> allow|deny|ask  (a|d|k shorthand)
    try:
        tool, _, rule = arg.split()
        rule = {"a": "allow", "d": "deny", "k": "ask"}.get(rule.lower(), rule.lower())
        perms.set_rule(settings, tool, rule)
        ui.status_line(f"rule set: {tool} -> {rule}")
    except ValueError:
        ui.warn_line("usage: /permissions [mode] or /permissions <tool> allow|deny|ask")


def _hooks(settings: Settings) -> None:
    from .hooks import EVENTS, load_hooks
    hooks = load_hooks(settings)
    if not any(hooks.values()):
        ui.status_line("no hooks configured (add them to .ghostshell/settings.json)")
        return
    for event in EVENTS:
        entries = hooks.get(event, [])
        if entries:
            ui.console.print(f"  [{ui.CLAY}]{event}[/]")
            for entry in entries:
                ui.console.print(f"    matcher={entry['matcher']}  cmd={entry['command']}")


def _skills(settings: Settings, arg: str) -> None:
    from .skills import load_skills
    skills = load_skills(settings)
    if not skills:
        ui.status_line("no skills installed (drop SKILL.md folders in .ghostshell/skills/)")
        return
    if arg:
        skill = skills.get(arg)
        if not skill:
            ui.warn_line(f"no skill '{arg}' (known: {', '.join(sorted(skills))})")
            return
        ui.console.print(f"[bold]# {skill.name}[/bold]\n{skill.body}")
        return
    ui.status_line(f"{len(skills)} skill(s):")
    for name in sorted(skills):
        ui.console.print(f"  {name}  [dim]{skills[name].description[:70]}[/dim]")


def _agents(settings: Settings) -> None:
    from .subagents import load_agents
    agents = load_agents(settings)
    ui.status_line("specialist sub-agents (call via the task tool):")
    for name in sorted(agents):
        ui.console.print(f"  {name}  [dim]{agents[name]['description'][:80]}[/dim]")


def _mcp(agent: Agent) -> None:
    from .mcp import load_mcp_config
    config = load_mcp_config(agent.settings)
    if not config:
        ui.status_line("no MCP servers configured (.ghostshell/mcp.json)")
        return
    manager = agent._mcp_manager
    if manager is None:
        from .mcp import MCPManager
        manager = MCPManager(agent.settings)
    for entry in manager.status():
        state = "connected" if entry["connected"] else f"down ({entry['error'] or 'no tools'})"
        tools = ", ".join(entry["tools"]) or "-"
        ui.console.print(f"  {entry['name']}: {state}\n    tools: {tools}")


def _rewind(agent: Agent) -> None:
    from . import checkpoint
    result = checkpoint.restore(agent.settings)
    if result:
        ui.status_line(result)
    else:
        ui.warn_line("no checkpoints to restore yet")


def _checkpoints(agent: Agent) -> None:
    from . import checkpoint
    entries = checkpoint.list_checkpoints(agent.settings)
    if not entries:
        ui.status_line("no checkpoints yet (they appear when files change)")
        return
    for entry in entries[:20]:
        ui.console.print(f"  {entry['checkpoint']}  {entry['label']}  "
                         f"[dim]{entry['path']} @ {entry['ts']}[/dim]")


def _findings(agent: Agent) -> None:
    from . import findings
    items = findings.load_findings(agent.settings)
    if not items:
        ui.status_line("no findings recorded (the agent records them via record_finding)")
        return
    for f in items:
        color = {"critical": ui.RUST, "high": ui.RUST, "medium": ui.CLAY,
                 "low": ui.SKY, "info": ui.FAINT}.get(f["severity"], ui.FAINT)
        ui.console.print(f"  #{f['id']} [{color}]{f['severity'].upper()}[/] {f['title']}"
                         f"  [dim]{f['status']}[/dim]")


def _report(agent: Agent) -> None:
    from . import findings
    report = findings.export_report(agent.settings)
    dest = agent.settings.workspace_root() / "REPORT.md"
    dest.write_text(report, encoding="utf-8")
    ui.status_line(f"report written -> {dest.name} ({len(findings.load_findings(agent.settings))} findings)")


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


def _security_review(agent: Agent, arg: str) -> None:
    """Defensive review of the user's own code via the security-reviewer sub-agent."""
    from .subagents import run_subagent
    if arg:
        subject = f"Review the code at {arg} for security weaknesses."
    else:
        subject = "Review the uncommitted changes (git diff) and the most security-"
        "sensitive files for weaknesses."
    ui.status_line("running defensive security review (findings -> /findings)...")
    result = run_subagent(agent, "security-reviewer", "defensive security review", subject)
    ui.console.print(result[-3000:])
    ui.status_line("review done -- /findings lists everything it recorded")


def _cost(agent: Agent) -> None:
    u = agent.usage
    est = u.estimated_cost_usd()
    ui.console.print(
        f"  input: {u.input_tokens:,} tokens   output: {u.output_tokens:,} tokens"
        f"   est. cost: [bold]{est:.4f} USD[/bold]  [dim](rough NIM estimate)[/dim]"
    )


def _status(agent: Agent) -> None:
    from .skills import load_skills
    from .subagents import load_agents
    from . import permissions as perms
    s = agent.settings
    ui.console.print(f"  model: [bold]{agent.model}[/bold]   mode: {perms.load_mode(s)}"
                     f"   thinking: {'on' if s.thinking else 'off'}")
    ui.console.print(f"  workspace: {s.workspace_root()}")
    ui.console.print(f"  messages: {agent.estimate_history_messages()}"
                     f"   todos: {len(agent.todos)}   tokens: {agent.usage.total:,}")
    mission_state = agent.mission.status if agent.mission else "none"
    ui.console.print(f"  mission: {mission_state}   skills: {len(load_skills(s))}"
                     f"   agents: {len(load_agents(s))}   plugins: {len(list_plugins())}")


def _doctor(agent: Agent) -> None:
    from . import permissions as perms
    s = agent.settings
    checks: list[tuple[str, bool, str]] = []

    key = s.api_key or ""
    checks.append(("api key", bool(key), key[:6] + "..." if key else "set NVIDIA_API_KEY or run --setup"))

    ids, live = fetch_live_models(base_url=s.base_url, api_key=key)
    checks.append(("model catalog", live, f"{len(ids)} models" if live else "offline; using fallback list"))

    checks.append(("workspace writable", _dir_writable(s.workspace_root()), str(s.workspace_root())))

    try:
        import fastapi  # noqa: F401
        checks.append(("web extras (fastapi)", True, "installed"))
    except ImportError:
        checks.append(("web extras (fastapi)", False, "pip install 'ghostshell[web]'"))

    checks.append(("permission mode", perms.load_mode(s) in perms.MODES, perms.load_mode(s)))
    checks.append(("memory file", s.memory_path().exists(), str(s.memory_path())))

    for name, ok, detail in checks:
        mark = f"[{ui.SAGE}]ok[/]" if ok else f"[{ui.RUST}]FAIL[/]"
        ui.console.print(f"  {mark} {name}: {detail}")


def _dir_writable(path: Path) -> bool:
    try:
        probe = path / ".ghostshell-write-probe"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _export(agent: Agent, arg: str) -> None:
    lines = ["# GhostShell conversation export", ""]
    for message in agent.history:
        role = message.get("role", "?")
        content = message.get("content") or ""
        if role == "tool":
            lines.append(f"```\n[tool result] {content[:800]}\n```")
        elif role == "user":
            lines.append(f"## User\n\n{content}")
        elif role == "assistant":
            lines.append(f"## GhostShell\n\n{content}")
    dest = Path(arg) if arg else agent.settings.workspace_root() / "conversation.md"
    dest.write_text("\n".join(lines), encoding="utf-8")
    ui.status_line(f"exported {agent.estimate_history_messages()} messages -> {dest}")


def _mission(agent: Agent, arg: str) -> None:
    from .mission import draft_mission, run_mission
    if not arg or arg.lower() == "show":
        mission = agent.mission
        if not mission:
            ui.status_line("no mission drafted yet -- /mission <goal>")
            return
        ui.print_mission(mission)
        return
    if arg.lower() == "abort":
        if agent.mission:
            agent.mission.status = "aborted"
            agent.mission.log("aborted by operator", "abort")
            ui.warn_line("mission marked aborted (a running turn finishes first)")
        return
    if arg.lower() == "approve":
        mission = agent.mission
        if not mission or mission.status != "awaiting_approval":
            ui.warn_line("no drafted mission to approve -- /mission <goal> first")
            return
        ui.status_line("running mission autonomously (Ctrl+C aborts)...")
        try:
            run_mission(agent, mission)
        except KeyboardInterrupt:
            mission.status = "aborted"
            mission.log("aborted (Ctrl+C)", "abort")
            ui.warn_line("mission aborted")
        ui.print_mission(mission)
        return
    # draft a new mission
    mission = draft_mission(agent, arg)
    ui.print_mission(mission)
    ui.status_line("approve with /mission approve, redraft with /mission <goal>")


def _autonomous(agent: Agent, goal: str) -> None:
    """Devin-style one-shot: draft + approve + run."""
    from .mission import draft_mission, run_mission
    if not goal:
        ui.warn_line("usage: /autonomous <goal>")
        return
    ui.status_line("drafting mission...")
    mission = draft_mission(agent, goal)
    ui.print_mission(mission)
    ui.status_line("auto-approved; running autonomously (Ctrl+C aborts)...")
    try:
        run_mission(agent, mission)
    except KeyboardInterrupt:
        mission.status = "aborted"
        mission.log("aborted (Ctrl+C)", "abort")
        ui.warn_line("mission aborted")
    ui.print_mission(mission)
