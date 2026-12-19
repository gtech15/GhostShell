"""Global profile: ~/.ghostshell/config.json and the first-run setup wizard."""

from __future__ import annotations

import json
from pathlib import Path

from .config import FALLBACK_MODELS, NVIDIA_API_KEY_ENV, NVIDIA_BASE_URL

PROFILE_DIR = Path.home() / ".ghostshell"
PROFILE_FILE = PROFILE_DIR / "config.json"


def load_profile() -> dict:
    """Load the saved global profile (display name, API key, default model)."""
    if PROFILE_FILE.exists():
        try:
            return json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_profile(data: dict) -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def resolve_api_key() -> str:
    """API key precedence: env var > saved profile > empty string."""
    env_key = os_getenv(NVIDIA_API_KEY_ENV, "")
    if env_key:
        return env_key
    profile = load_profile()
    return profile.get("api_key", "")


def os_getenv(key: str, default: str = "") -> str:  # pragma: no cover - trivial wrapper
    import os

    return os.getenv(key, default)


def run_setup_wizard(input_fn=input, print_fn=print) -> dict:
    """Interactive first-run wizard: display name, API key, default model.

    Returns the saved profile dict. Kept free of any UI dependency so both
    the CLI and the web server can reuse it.
    """
    profile = load_profile()
    print_fn("Welcome to GhostShell -- first-time setup")
    print_fn("(Get a free NVIDIA API key at https://build.nvidia.com)")

    name = input_fn(f"Your display name [{profile.get('display_name', '')}]: ").strip()
    if name:
        profile["display_name"] = name

    default_key = profile.get("api_key", "")
    masked = (default_key[:6] + "..." + default_key[-4:]) if len(default_key) > 10 else ""
    key = input_fn(f"NVIDIA API key [{masked or 'none saved'}]: ").strip()
    if key:
        profile["api_key"] = key

    default_model = profile.get("default_model") or FALLBACK_MODELS[0]
    model = input_fn(f"Default model id [{default_model}]: ").strip()
    profile["default_model"] = model or default_model
    profile.setdefault("base_url", NVIDIA_BASE_URL)

    save_profile(profile)
    print_fn(f"Saved to {PROFILE_FILE}")
    return profile
