"""Builds the agent system prompt from system_prompt.txt + runtime context."""

from __future__ import annotations

from importlib import resources

_MEMORY_SECTION = """

=== Project memory (GHOSTSHELL.md) ===
The user keeps persistent notes in GHOSTSHELL.md in the workspace root.
Current contents:

{memory}
"""

_TODOS_SECTION = """

=== Task plan ===
{todos}
"""

_THINKING_SECTION = """

=== Extended thinking ===
The user has enabled extended thinking. Before acting, reason carefully
and lay out your approach step by step in plain text, then act.
"""


def load_base_prompt() -> str:
    try:
        return resources.files("ghostshell").joinpath("system_prompt.txt").read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):  # pragma: no cover
        return (
            "You are GhostShell, an AI agent for authorized work and software "
            "development. Refuse unauthorized attacks. Use your tools carefully "
            "and confirm destructive actions."
        )


def build_system_prompt(
    display_name: str = "",
    workspace: str = "",
    memory: str = "",
    todos: str = "",
    thinking: bool = False,
    skills: str = "",
    agents: str = "",
) -> str:
    prompt = load_base_prompt().strip()
    context = []
    if display_name:
        context.append(f"The user's display name is {display_name}.")
    if workspace:
        context.append(f"The sandboxed workspace is: {workspace}")
    if context:
        prompt += "\n\n" + " ".join(context)
    if memory:
        prompt += _MEMORY_SECTION.format(memory=memory)
    if todos:
        prompt += _TODOS_SECTION.format(todos=todos)
    if skills:
        prompt += "\n" + skills
    if agents:
        prompt += "\n" + agents
    if thinking:
        prompt += _THINKING_SECTION
    return prompt
