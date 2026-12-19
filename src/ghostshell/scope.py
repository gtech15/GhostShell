"""Optional scope.yaml enforcement -- advisory warnings, not hard blocks.

When a scope.yaml exists in the workspace, run_shell and http_request warn
when the command/URL mentions a target outside the authorized list.
There's no reliable way to parse every shell command for its real target,
so this makes risky commands *visible* before approval; it does not
replace reading what you're about to run.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml

SCOPE_FILE_NAME = "scope.yaml"


@dataclass
class Scope:
    workspace: Path
    targets: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.targets)


def load_scope(workspace: Path) -> Scope:
    path = workspace / SCOPE_FILE_NAME
    if not path.exists():
        return Scope(workspace=workspace)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        targets = [str(t) for t in data.get("authorized_targets", []) if t]
    except (yaml.YAMLError, OSError):
        return Scope(workspace=workspace)
    return Scope(workspace=workspace, targets=targets)


def _in_scope(target: str, authorized: list[str]) -> bool:
    """Check one hostname/IP against the authorized list (supports CIDR)."""
    lowered = target.lower().strip()
    if lowered in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        return True
    for entry in authorized:
        entry = entry.strip().lower()
        if entry == lowered:
            return True
        try:
            if ipaddress.ip_address(lowered) in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def extract_targets(command: str) -> list[str]:
    """Pull plausible network targets out of a shell command or URL."""
    targets: list[str] = []
    for match in re.findall(
        r"(?:https?://)?([a-zA-Z0-9._-]+\.[a-zA-Z]{2,}|(?:\d{1,3}\.){3}\d{1,3})",
        command,
    ):
        host = match
        if host.startswith("http"):
            host = urlparse(match).hostname or match
        if host and host not in targets:
            targets.append(host)
    return targets


def check_scope(command: str, scope: Scope) -> list[str]:
    """Return a list of warning strings for out-of-scope targets."""
    if not scope.active:
        return []
    warnings = []
    for target in extract_targets(command):
        if not _in_scope(target, scope.targets):
            warnings.append(
                f"'{target}' is not in your authorized scope "
                f"({', '.join(scope.targets[:6])}{'...' if len(scope.targets) > 6 else ''})"
            )
    return warnings
