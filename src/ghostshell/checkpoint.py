"""File checkpoints: snapshot before every edit, /rewind to undo.

Before each mutating tool touches a file (write/edit/move/delete) the
current copy is stored under

    ~/.ghostshell/checkpoints/<workspace-hash>/<nnn>-<timestamp>/<relpath>

restore(n=1) copies the files from the n-th most recent checkpoint back
into the workspace. /rewind in the CLI and web UI calls restore().
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path

from .config import Settings

MAX_CHECKPOINTS = 50
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024  # don't snapshot huge files


def checkpoints_root(settings: Settings) -> Path:
    digest = hashlib.sha256(str(settings.workspace_root()).encode()).hexdigest()[:16]
    root = Path.home() / ".ghostshell" / "checkpoints" / digest
    root.mkdir(parents=True, exist_ok=True)
    return root


def _next_index(root: Path) -> int:
    highest = 0
    if root.is_dir():
        for path in root.iterdir():
            match = re.match(r"^(\d+)-", path.name)
            if match:
                highest = max(highest, int(match.group(1)))
    return highest + 1


def snapshot(settings: Settings, rel_path: str, label: str = "edit") -> str | None:
    """Copy one file into a fresh checkpoint dir. Returns the checkpoint name.

    Missing files are recorded too (so a delete can restore 'file did not
    exist'), as a zero-byte tombstone entry in manifest.json.
    """
    workspace = settings.workspace_root()
    source = (workspace / rel_path)
    if source.is_file() and source.stat().st_size > MAX_SNAPSHOT_BYTES:
        return None
    root = checkpoints_root(settings)
    name = f"{_next_index(root):04d}-{time.strftime('%Y%m%d-%H%M%S')}-{label}"
    dest_dir = root / name
    dest_dir.mkdir(parents=True, exist_ok=False)
    entry = {"path": rel_path, "label": label, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "existed": False}
    if source.is_file():
        target = dest_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        entry["existed"] = True
    (dest_dir / "manifest.json").write_text(json.dumps(entry), encoding="utf-8")
    _prune(root)
    return name


def list_checkpoints(settings: Settings) -> list[dict]:
    """Checkpoint metadata, newest first."""
    out: list[dict] = []
    for path in sorted(checkpoints_root(settings).iterdir(), reverse=True):
        manifest = path / "manifest.json"
        if not manifest.is_file():
            continue
        try:
            entry = json.loads(manifest.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        entry["checkpoint"] = path.name
        out.append(entry)
    return out


def restore(settings: Settings, n: int = 1) -> str | None:
    """Restore the n-th most recent checkpoint (n=1 is the latest).

    Returns a human description, or None when there is nothing to restore.
    """
    checkpoints = list_checkpoints(settings)
    if len(checkpoints) < n:
        return None
    entry = checkpoints[n - 1]
    checkpoint_dir = checkpoints_root(settings) / entry["checkpoint"]
    rel_path = entry["path"]
    workspace = settings.workspace_root()
    target = workspace / rel_path
    if entry.get("existed"):
        saved = checkpoint_dir / rel_path
        if not saved.is_file():
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved, target)
        return f"restored {rel_path} from checkpoint {entry['checkpoint']}"
    # tombstone: the file did not exist before the change
    if target.is_file():
        target.unlink()
        return f"removed {rel_path} (checkpoint says it did not exist before)"
    return f"checkpoint {entry['checkpoint']} was already reflected in the workspace"


def _prune(root: Path) -> None:
    dirs = sorted((p for p in root.iterdir() if p.is_dir()), reverse=True)
    for old in dirs[MAX_CHECKPOINTS:]:
        shutil.rmtree(old, ignore_errors=True)
