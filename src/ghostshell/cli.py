"""GhostShell terminal app: loop, args, first-run wizard, streaming render."""

from __future__ import annotations

import argparse
import sys

from . import ui
from .agent import Agent, TurnCallbacks
from .commands import all_commands, handle_command, is_command
from .config import Settings
from .hooks import run_event
from .models import fetch_live_models
from .plugins import load_plugins
from .profile import load_profile, resolve_api_key, run_setup_wizard
from .tools import register_plugins


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ghostshell", description="GhostShell AI agent (CLI)")
    parser.add_argument("--workspace", help="sandboxed working directory (default: cwd)")
    parser.add_argument("--model", help="model id to start with")
    parser.add_argument("--list-models", action="store_true", help="print the live catalog and exit")
    parser.add_argument("--auto-approve", action="store_true", help="skip confirmation prompts (careful!)")
    parser.add_argument("--setup", action="store_true", help="re-run the first-run setup wizard")
    return parser.parse_args(argv)


def build_agent(settings: Settings, model: str = "") -> Agent:
    profile = load_profile()
    settings.display_name = profile.get("display_name", "")
    settings.api_key = resolve_api_key()
    if not settings.model:
        settings.model = model or profile.get("default_model") or ""

    agent = Agent(settings=settings)
    agent.model = settings.model

    schemas, dispatch = load_plugins(settings)
    register_plugins(schemas, dispatch)

    def confirm(action: str, detail: str) -> bool:
        if settings.auto_approve:
            return True
        ui.console.print(f"[bold {ui.INK}]● {action}:[/] {detail[:400]}")
        try:
            import questionary
            return bool(questionary.confirm("Proceed?", default=False).ask())
        except ImportError:
            answer = input("Proceed? [y/N] ").strip().lower()
            return answer in ("y", "yes")
        except Exception:
            return False

    agent.set_confirm(confirm)

    def on_status(status: str) -> None:
        ui.status_line(status)

    agent.on_status = on_status  # type: ignore[method-assign]
    return agent


def make_callbacks() -> tuple[TurnCallbacks, ui.StreamingPrinter]:
    printer = ui.StreamingPrinter()
    cbs = TurnCallbacks(
        on_text_chunk=printer.chunk,
        on_tool_call=lambda name, args: ui.tool_line(name, args),
        on_tool_result=lambda name, result: ui.tool_result_line(name, result),
        on_status=lambda status: ui.status_line(status),
        on_thinking=lambda text: printer.thinking(text),
    )
    return cbs, printer


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings()

    if args.workspace:
        settings.resolve_workspace(args.workspace)

    profile = load_profile()
    if args.setup or not profile.get("api_key"):
        if not profile.get("api_key") and not resolve_api_key():
            run_setup_wizard()
            profile = load_profile()

    if args.list_models:
        ids, live = fetch_live_models(api_key=resolve_api_key())
        source = "live NVIDIA catalog" if live else "offline fallback"
        print(f"models ({source}):")
        for mid in ids:
            print(f"  {mid}")
        return 0

    settings.auto_approve = args.auto_approve
    agent = build_agent(settings, model=args.model)

    if not agent.model:
        ids, _ = fetch_live_models(api_key=settings.api_key)
        agent.model = ids[0] if ids else "meta/llama-3.3-70b-instruct"

    ui.print_banner(agent.model, str(settings.workspace_root()), settings.display_name, settings.thinking)
    console = ui.console

    # Interactive input with slash-command completion when prompt_toolkit exists.
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import WordCompleter

        session = PromptSession(completer=WordCompleter(all_commands(settings), sentence=True))

        def ask(label):
            return session.prompt(label)
    except ImportError:
        def ask(label):
            return input(label)

    run_event(settings, "session_start", {"workspace": str(settings.workspace_root())})

    interrupt_count = 0
    while True:
        try:
            label = ui.prompt_line(settings.display_name).plain
            raw = ask(label).strip()
        except KeyboardInterrupt:
            interrupt_count += 1
            if interrupt_count >= 2:
                run_event(settings, "session_end", {"workspace": str(settings.workspace_root())})
                ui.status_line("bye")
                return 0
            ui.warn_line("press Ctrl+C again to exit")
            continue
        except EOFError:
            run_event(settings, "session_end", {"workspace": str(settings.workspace_root())})
            ui.status_line("bye")
            return 0

        interrupt_count = 0
        if not raw:
            continue

        if is_command(raw):
            try:
                if not handle_command(agent, raw):
                    ui.status_line("bye")
                    return 0
            except Exception as exc:  # noqa: BLE001
                ui.warn_line(f"command failed: {exc}")
            continue

        cbs, printer = make_callbacks()
        try:
            printer.start()
            final = agent.run_turn(raw, cbs)
            printer.finish()
            if not final and agent.history and agent.history[-1].get("role") == "assistant":
                pass  # streaming already showed everything
        except KeyboardInterrupt:
            printer.abort()
            ui.warn_line("interrupted -- turn cut short (Ctrl+C again exits)")
        except Exception as exc:  # noqa: BLE001
            printer.abort()
            ui.warn_line(f"error: {exc}")
        finally:
            try:
                printer.abort()
            except Exception:
                pass
        console.print()

    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
