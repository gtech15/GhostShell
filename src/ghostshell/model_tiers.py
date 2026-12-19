"""Local free/paid model tagging.

NVIDIA's API doesn't expose a free-vs-paid flag (billing is a shared
credit pool, not a model property), so tags are notes *you* set locally.
Stored in ~/.ghostshell/model_tiers.json.
"""

from __future__ import annotations

import json
from pathlib import Path

TIERS_FILE = Path.home() / ".ghostshell" / "model_tiers.json"
VALID_TIERS = ("free", "paid")


def _load() -> dict[str, str]:
    if TIERS_FILE.exists():
        try:
            data = json.loads(TIERS_FILE.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items() if v in VALID_TIERS}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save(tiers: dict[str, str]) -> None:
    TIERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TIERS_FILE.write_text(json.dumps(tiers, indent=2, sort_keys=True), encoding="utf-8")


def set_tier(model_id: str, tier: str) -> str:
    """Tag a model as free/paid. Returns the applied tier."""
    tier = tier.strip().lower()
    if tier not in VALID_TIERS:
        raise ValueError(f"tier must be one of {VALID_TIERS}")
    tiers = _load()
    tiers[model_id] = tier
    _save(tiers)
    return tier


def get_tier(model_id: str) -> str:
    return _load().get(model_id, "untagged")


def clear_tier(model_id: str) -> bool:
    tiers = _load()
    if model_id in tiers:
        del tiers[model_id]
        _save(tiers)
        return True
    return False


def apply_tiers(groups: dict[str, list[str]]) -> dict[str, list[str]]:
    """Re-group a {'untagged': [...]} catalog into free/paid/untagged."""
    tiers = _load()
    out: dict[str, list[str]] = {"free": [], "paid": [], "untagged": []}
    for model_id in groups.get("untagged", []):
        out.get(tiers.get(model_id, "untagged"), "untagged").append(model_id)
    return {k: v for k, v in out.items() if v}
