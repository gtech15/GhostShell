"""Live model discovery against the NVIDIA NIM catalog (/v1/models)."""

from __future__ import annotations

import requests

from .config import FALLBACK_MODELS, NVIDIA_BASE_URL
from .profile import resolve_api_key

CATALOG_TIMEOUT_SECONDS = 15


def fetch_live_models(base_url: str = NVIDIA_BASE_URL, api_key: str | None = None,
                      timeout: int = CATALOG_TIMEOUT_SECONDS) -> tuple[list[str], bool]:
    """Return (model_ids, live). Falls back to FALLBACK_MODELS when the
    catalog can't be reached (offline, bad key, wrong base URL)."""
    key = api_key if api_key is not None else resolve_api_key()
    try:
        resp = requests.get(
            f"{base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {key}"},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
        ids = sorted({m["id"] for m in data if m.get("id")})
        if ids:
            return ids, True
    except (requests.RequestException, ValueError, KeyError):
        pass
    return list(FALLBACK_MODELS), False


def list_models(api_key: str | None = None) -> dict:
    """Grouped model catalog: {groups: {untagged: [...]}, live: bool}.

    Grouping by user tags is applied by model_tiers.apply_tiers(); this
    function just returns the raw catalog grouped under 'untagged'.
    """
    ids, live = fetch_live_models(api_key=api_key)
    return {"groups": {"untagged": ids}, "live": live}
