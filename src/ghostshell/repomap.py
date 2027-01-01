"""Repo map: a compact, LLM-friendly sketch of the workspace.

Tree + file sizes + top-level Python definitions (def/class). This is
what /init and the repo_map tool use to give the model fast orientation
in an unfamiliar codebase (the Devin 'context anchor' idea).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

SKIP_DIRS = {".git", "venv", ".venv", "__pycache__", "node_modules",
             ".ghostshell", ".pytest_cache", ".ruff_cache", "dist", "build", ".tox"}
MAX_FILES = 250
MAX_DEPTH = 4

_DEF_RE = re.compile(r"^\s*(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")


def _python_signatures(path: Path, limit: int = 6) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    sigs: list[str] = []
    for line in text.splitlines():
        match = _DEF_RE.match(line)
        if match:
            sigs.append(match.group(1))
            if len(sigs) >= limit:
                break
    return sigs


def build_repo_map(root: Path, max_files: int = MAX_FILES,
                   max_depth: int = MAX_DEPTH) -> str:
    """Render the repo map as text."""
    lines: list[str] = [f"# repo map: {root.name}", ""]
    shown = 0

    def walk(directory: Path, prefix: str, depth: int) -> None:
        nonlocal shown
        if shown >= max_files or depth > max_depth:
            return
        try:
            children = sorted(directory.iterdir(),
                              key=lambda p: (p.is_file(), p.name.lower()))
        except OSError:
            return
        for child in children:
            if shown >= max_files:
                lines.append(f"{prefix}... (map truncated at {max_files} files)")
                return
            if child.name in SKIP_DIRS or child.name.startswith(".egg-info"):
                continue
            if child.is_dir():
                lines.append(f"{prefix}{child.name}/")
                walk(child, prefix + "  ", depth + 1)
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                sigs = ""
                if child.suffix == ".py":
                    names = _python_signatures(child)
                    if names:
                        sigs = "  # " + ", ".join(names)
                lines.append(f"{prefix}{child.name}  ({size}B){sigs}")
                shown += 1

    walk(root, "", 1)
    lines.append("")
    lines.append(f"({shown} files shown)")
    return "\n".join(lines)


def gitignore_skipped(root: Path) -> bool:
    """True when a .gitignore exists (we still skip binary/venv dirs above)."""
    return (root / ".gitignore").exists()


def init_memory_skeleton(workspace: Path, repo_map: str, extra: str = "") -> str:
    """Starter GHOSTSHELL.md for /init (model refines it afterwards)."""
    py_files = 0
    for _dirpath, _dirnames, filenames in os.walk(workspace):
        if Path(_dirpath).name in SKIP_DIRS:
            continue
        py_files += sum(1 for f in filenames if f.endswith(".py"))
    return "\n".join([
        "# GHOSTSHELL.md - project memory",
        "",
        "Notes the GhostShell agent reads at the start of every session.",
        "Keep it short and durable: conventions, key paths, commands.",
        "",
        "## Project structure",
        "",
        "```",
        repo_map,
        "```",
        "",
        "## Commands",
        "",
        "- (fill in: how to install / run / test this project)",
        "",
        "## Conventions",
        "",
        "- (fill in: style rules, naming, where new code goes)",
        "",
        extra,
    ]).rstrip() + "\n"
