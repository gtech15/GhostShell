"""Skills - SKILL.md files with progressive disclosure (Claude Code-style).

A skill is a folder with a SKILL.md file:

    ---
    name: pdf-report
    description: Use when the user wants a polished PDF report built from data
    ---

    # Instructions
    Step-by-step guidance the model only sees when the skill is relevant.

Only name + description go into the system prompt. The body is fetched
on demand through the read_skill tool, so big instructions don't eat
context on every turn.

Locations (later wins):
    ~/.ghostshell/skills/<name>/SKILL.md
    <workspace>/.ghostshell/skills/<name>/SKILL.md
    <plugin>/skills/<name>/SKILL.md   (via plugins.load_plugins)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import Settings


@dataclass
class Skill:
    name: str
    description: str
    body: str
    source: str  # file path the skill was loaded from


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """Split '--- key: value ---' frontmatter from the body."""
    meta: dict[str, str] = {}
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)", text, re.DOTALL)
    if match:
        for line in match.group(1).splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                meta[key.strip().lower()] = value.strip()
        return meta, match.group(2).strip()
    return meta, text.strip()


def _load_skill_file(path: Path) -> Skill | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    meta, body = _parse_frontmatter(text)
    name = meta.get("name") or path.parent.name
    return Skill(
        name=name,
        description=meta.get("description", ""),
        body=body,
        source=str(path),
    )


def skill_dirs(settings: Settings) -> list[Path]:
    """Where skills can live, including plugin bundles (myplugin/skills/)."""
    plugin_roots = [
        Path.home() / ".ghostshell" / "plugins",
        settings.workspace_root() / ".ghostshell" / "plugins",
    ]
    bundle_dirs: list[Path] = []
    for root in plugin_roots:
        if root.is_dir():
            bundle_dirs += [p / "skills" for p in root.iterdir() if (p / "skills").is_dir()]
    return [
        Path.home() / ".ghostshell" / "skills",
        settings.workspace_root() / ".ghostshell" / "skills",
        *bundle_dirs,
    ]


def load_skills(settings: Settings, extra_dirs: list[Path] | None = None) -> dict[str, Skill]:
    """All skills keyed by name (later dirs + plugin bundles override)."""
    skills: dict[str, Skill] = {}
    for directory in [*skill_dirs(settings), *(extra_dirs or [])]:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*/SKILL.md")):
            skill = _load_skill_file(path)
            if skill:
                skills[skill.name] = skill
        # also accept a flat SKILL-style file: skills/<name>.md
        for path in sorted(directory.glob("*.md")):
            skill = _load_skill_file(path)
            if skill:
                skills[skill.name] = skill
    return skills


def render_skill_index(skills: dict[str, Skill]) -> str:
    """The block injected into the system prompt: names + one-line descriptions."""
    if not skills:
        return ""
    lines = ["", "=== Available skills ===",
             "When a task matches a skill below, call read_skill(name) first",
             "and follow its instructions.", ""]
    for name in sorted(skills):
        desc = skills[name].description or "(no description)"
        lines.append(f"- {name}: {desc}")
    return "\n".join(lines)
