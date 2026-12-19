"""Local plugin loader.

Drop a .py file defining TOOL_SCHEMAS + DISPATCH into
~/.ghostshell/plugins/ or <workspace>/.ghostshell/plugins/ and its tools
appear in the agent. Same shape as the built-in tool tables in tools.py.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from .config import Settings

_loaded_plugins: list[dict] = []


def load_plugins(settings: Settings) -> tuple[list[dict], list[dict]]:
    """Load every plugin module found in the configured plugin dirs.

    Returns (schemas, dispatch_entries) to merge into the tool tables.
    Each loaded plugin is recorded in _loaded_plugins for /plugins.
    """
    schemas: list[dict] = []
    dispatch: dict[str, object] = {}
    seen_modules: set[Path] = set()

    for plugin_dir in settings.plugins_dirs():
        if not plugin_dir.is_dir():
            continue
        for path in sorted(plugin_dir.glob("*.py")):
            if path in seen_modules:
                continue
            seen_modules.add(path)
            try:
                module = _import_module(path, f"ghostshell_plugin_{path.stem}")
                plugin_schemas = getattr(module, "TOOL_SCHEMAS", [])
                plugin_dispatch = getattr(module, "DISPATCH", {})
                schemas.extend(plugin_schemas)
                dispatch.update(plugin_dispatch)
                _loaded_plugins.append({
                    "name": path.stem,
                    "path": str(path),
                    "tools": [s.get("function", {}).get("name", "?") for s in plugin_schemas],
                })
            except Exception as exc:  # noqa: BLE001 - a bad plugin must not kill the app
                _loaded_plugins.append({
                    "name": path.stem,
                    "path": str(path),
                    "error": str(exc),
                })

    return schemas, dispatch


def _import_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def list_plugins() -> list[dict]:
    return list(_loaded_plugins)
