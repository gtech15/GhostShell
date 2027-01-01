"""Findings + evidence store (Decepticon-inspired, for any kind of review).

The agent records findings through the record_finding tool; each finding
carries severity, evidence (file:line references, command output), and
status. /findings lists them, /report exports a full markdown report.

Storage: <workspace>/.ghostshell/findings.json
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .config import Settings

SEVERITIES = ("info", "low", "medium", "high", "critical")
SEVERITY_ORDER = {s: i for i, s in enumerate(SEVERITIES)}


def findings_path(settings: Settings) -> Path:
    path = settings.workspace_root() / ".ghostshell" / "findings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_findings(settings: Settings) -> list[dict]:
    path = findings_path(settings)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def save_findings(settings: Settings, findings: list[dict]) -> None:
    path = findings_path(settings)
    path.write_text(json.dumps(findings, indent=2), encoding="utf-8")


def record_finding(settings: Settings, title: str, severity: str = "info",
                   evidence: str = "", notes: str = "") -> dict:
    """Append one finding; returns it with its assigned id."""
    severity = severity if severity.lower() in SEVERITIES else "info"
    findings = load_findings(settings)
    finding = {
        "id": len(findings) + 1,
        "title": title[:200],
        "severity": severity.lower(),
        "evidence": evidence[:4000],
        "notes": notes[:2000],
        "status": "open",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    findings.append(finding)
    save_findings(settings, findings)
    return finding


def resolve_finding(settings: Settings, finding_id: int, status: str = "resolved") -> bool:
    findings = load_findings(settings)
    for finding in findings:
        if finding.get("id") == finding_id:
            finding["status"] = status
            save_findings(settings, findings)
            return True
    return False


def clear_findings(settings: Settings) -> int:
    count = len(load_findings(settings))
    save_findings(settings, [])
    return count


def export_report(settings: Settings, workspace_notes: str = "") -> str:
    """Render every finding as a markdown report string."""
    findings = load_findings(settings)
    lines = ["# GhostShell findings report",
             f"_{time.strftime('%Y-%m-%d %H:%M')} - {len(findings)} findings_", ""]
    if workspace_notes:
        lines += [workspace_notes, ""]
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.get("severity", "info")] = counts.get(finding.get("severity", "info"), 0) + 1
    if counts:
        summary = ", ".join(f"{sev}: {counts[sev]}" for sev in SEVERITIES if sev in counts)
        lines += [f"**By severity:** {summary}", ""]
    if not findings:
        lines.append("No findings recorded.")
    for finding in sorted(findings, key=lambda f: -SEVERITY_ORDER.get(f.get("severity", "info"), 0)):
        lines.append(f"## [{finding.get('severity', 'info').upper()}] {finding.get('title', '')}")
        lines.append(f"_id {finding.get('id')} - {finding.get('created_at', '')} - "
                     f"status: {finding.get('status', 'open')}_")
        lines.append("")
        if finding.get("evidence"):
            lines += ["**Evidence**", "", "```", finding["evidence"], "```", ""]
        if finding.get("notes"):
            lines += ["**Notes**", "", finding["notes"], ""]
    return "\n".join(lines)
