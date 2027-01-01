"""Conversation save/load/list -- JSON files under <workspace>/.ghostshell/sessions/."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .config import Settings


def _safe_name(name: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("._-") or "session"
    return name[:60]


def save_session(settings: Settings, history: list[dict], name: str = "",
                  model: str = "", usage: dict | None = None) -> Path:
    """Persist the conversation. Returns the file it was written to."""
    slug = _safe_name(name or f"chat-{time.strftime('%Y%m%d-%H%M%S')}")
    path = settings.sessions_dir() / f"{slug}.json"
    payload = {
        "name": name or slug,
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model": model or (history[-1].get("model", "") if history else ""),
        "usage": usage or {},
        "history": history,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def list_sessions(settings: Settings) -> list[dict]:
    """Metadata for every saved session, newest first."""
    out = []
    for path in sorted(settings.sessions_dir().glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append({
                "file": path.name,
                "name": data.get("name", path.stem),
                "saved_at": data.get("saved_at", ""),
                "model": data.get("model", ""),
                "messages": len(data.get("history", [])),
            })
        except (json.JSONDecodeError, OSError):
            continue
    return out


def load_session(settings: Settings, name: str) -> list[dict] | None:
    """Load a saved conversation by (fuzzy) name. Returns history or None."""
    slug = _safe_name(name)
    candidates = [settings.sessions_dir() / f"{slug}.json"]
    matches = [p for p in settings.sessions_dir().glob("*.json") if slug in p.stem]
    candidates.extend(matches)
    for path in candidates:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data.get("history", [])
            except (json.JSONDecodeError, OSError):
                return None
    return None
