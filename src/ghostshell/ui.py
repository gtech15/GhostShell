"""CLI presentation layer -- Claude-inspired warm palette, streaming output."""

from __future__ import annotations

import sys
from importlib import resources

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

console = Console()

# Claude-inspired warm palette
CLAY = "#d97757"       # terracotta accent
CLAY_DIM = "#b76a50"
CREAM = "#faf9f5"
INK = "#3d3929"        # warm dark text
FAINT = "#91908e"
SAGE = "#6a8b74"       # success green, muted
RUST = "#c15f3c"       # warnings / denied
SKY = "#7fa9c9"        # info

_TOOL_VERBS = {
    "read_file": "Read",
    "write_file": "Write",
    "edit_file": "Edit",
    "list_files": "List",
    "glob_files": "Glob",
    "move_file": "Move",
    "delete_file": "Delete",
    "run_shell": "Bash",
    "task_status": "Task status",
    "task_output": "Task output",
    "task_stop": "Task stop",
    "git_status": "Git status",
    "git_diff": "Git diff",
    "git_commit": "Git commit",
    "run_tests": "Tests",
    "grep_codebase": "Search",
    "repo_map": "Repo map",
    "web_fetch": "Web fetch",
    "web_search": "Web search",
    "http_request": "HTTP",
    "read_image": "Image",
    "record_finding": "Finding",
    "write_report": "Report",
    "read_skill": "Skill",
    "task": "Sub-agent",
}


def verb_for_tool(name: str) -> str:
    return _TOOL_VERBS.get(name, name.replace("_", " ").title())


def short_detail(args: dict) -> str:
    """One-line, tool-specific detail for the '● Read src/main.py' line."""
    for key in ("path", "src", "command", "url", "pattern", "section", "message"):
        if key in args:
            value = str(args[key]).replace("\n", " ")
            return value[:100]
    return ""


def load_logo() -> str:
    try:
        return resources.files("ghostshell").joinpath("assets/logo.txt").read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):  # pragma: no cover
        return "[>_] GhostShell"


def print_banner(model: str, workspace: str, display_name: str, thinking: bool) -> None:
    logo = load_logo()
    art = Text(logo, style=f"bold {CLAY}")
    tagline = Text.assemble(
        ("GhostShell", f"bold {INK}"),
        ("  ·  ", FAINT),
        (model or "no model", SKY),
        ("  ·  ", FAINT),
        (workspace, FAINT),
        ("  ·  authorized use only", FAINT),
    )
    if thinking:
        tagline.append("  ·  ✳ extended thinking", style=CLAY)
    console.print()
    console.print(art)
    console.print(tagline)
    console.print(f"[{FAINT}]Type /help for commands, /plan for multi-step work. Ctrl+C twice to exit.[/{FAINT}]")
    console.print()


def prompt_line(name: str) -> Text:
    label = f"{name} ›" if name else "›"
    t = Text(label + " ", style=f"bold {CLAY}")
    return t


class StreamingPrinter:
    """Renders streamed text live as Markdown, then freezes the final render."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._live: Live | None = None

    def start(self) -> None:
        self._live = Live(console=console, refresh_per_second=12, vertical_overflow="ellipsis")
        self._live.start()

    def chunk(self, text: str) -> None:
        self._parts.append(text)
        if self._live:
            self._live.update(Markdown("".join(self._parts)))

    def thinking(self, text: str) -> None:
        # Show reasoning faintly while streaming; it's folded into the final answer.
        pass

    def finish(self) -> str:
        full = "".join(self._parts)
        if self._live:
            self._live.stop()
            self._live = None
        return full

    def abort(self) -> str:
        return self.finish()

    def reset(self) -> None:
        self._parts = []


def tool_line(name: str, args: dict) -> None:
    detail = short_detail(args)
    line = Text()
    line.append("● ", style=f"bold {CLAY}")
    line.append(verb_for_tool(name), style=f"bold {INK}")
    if detail:
        line.append(f"({detail})", style=FAINT)
    console.print(line)


def tool_result_line(name: str, result: str) -> None:
    if result.startswith(("DENIED", "REFUSED")):
        console.print(f"  [dim]{result.splitlines()[0][:120]}[/dim]", style=RUST)
        return
    first = result.splitlines()[0][:120] if result else "(empty)"
    ok = not result.startswith("ERROR")
    mark = "✓" if ok else "✗"
    style = SAGE if ok else RUST
    console.print(f"  [{style}]{mark}[/{style}] [dim]{first}[/dim]")


def status_line(text: str) -> None:
    console.print(f"[{CLAY}]✳[/] [dim]{text}[/dim]")


def warn_line(text: str) -> None:
    console.print(f"[bold {RUST}]![/] {text}")


def print_help_table(commands: list[tuple[str, str]]) -> None:
    from rich.table import Table
    table = Table(show_header=True, header_style=f"bold {INK}", box=None, padding=(0, 2))
    table.add_column("Command", style=f"bold {CLAY}")
    table.add_column("What it does")
    for cmd, desc in commands:
        table.add_row(cmd, desc)
    console.print(table)


def print_todos(todos: list[str], done: list[bool]) -> None:
    console.print(Panel.fit(Text("Task plan", style=f"bold {INK}"), border_style=CLAY_DIM))
    for i, (text, is_done) in enumerate(zip(todos, done)):
        mark = f"[{SAGE}]✓[/{SAGE}]" if is_done else f"[{CLAY}]○[/{CLAY}]"
        style = "dim strike" if is_done else ""
        console.print(f"  {mark} [{style}]{text}[/{style}]  [dim]({i})[/dim]")


def print_mission(mission) -> None:
    """Render a mission/OPPLAN: goal, objectives, constraints, timeline."""
    console.print(Panel.fit(Text(f"Mission [{mission.status}]", style=f"bold {INK}"),
                            border_style=CLAY_DIM))
    console.print(f"  goal: [bold]{mission.goal}[/bold]")
    for i, objective in enumerate(mission.objectives):
        mark = f"[{SAGE}]✓[/{SAGE}]" if i in mission.completed else f"[{CLAY}]○[/{CLAY}]"
        console.print(f"  {mark} {objective}")
    if mission.constraints:
        console.print(f"  constraints: {', '.join(mission.constraints)}")
    if mission.error:
        console.print(f"  [{RUST}]error: {mission.error}[/]")
    for entry in mission.timeline[-12:]:
        kind_color = {"done": SAGE, "error": RUST, "warn": CLAY, "abort": RUST}.get(entry["kind"], FAINT)
        console.print(f"  [{FAINT}]{entry['ts']}[/] [{kind_color}]{entry['kind']}[/] {entry['text']}")


def eprint(text: str) -> None:
    print(text, file=sys.stderr)
