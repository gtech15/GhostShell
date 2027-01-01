"""GhostShell core configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

NVIDIA_BASE_URL = os.environ.get("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")
NVIDIA_API_KEY_ENV = "NVIDIA_API_KEY"

FALLBACK_MODELS = [
    "meta/llama-3.3-70b-instruct",
    "nvidia/llama-3.1-nemotron-70b-instruct",
    "qwen/qwen2.5-coder-32b-instruct",
]

HARD_BLOCKED_PATTERNS = [
    "rm -rf /",
    "rm -rf /*",
    "mkfs",
    ":(){ :|:& };:",
    "fork bomb",
    "dd if=/dev/zero of=/dev/",
    "chmod -R 777 /",
    "> /dev/sda",
]

AUDIT_LOG_NAME = ".ghostshell.log"
SESSIONS_DIR_NAME = ".ghostshell/sessions"
PLUGINS_DIR_NAME = ".ghostshell/plugins"
MEMORY_FILE_NAME = "GHOSTSHELL.md"
REPORT_FILE_NAME = "REPORT.md"

MAX_HISTORY_MESSAGES = 80
COMPACT_AFTER_MESSAGES = 60
COMPACT_KEEP_RECENT = 12
AUTO_COMPACT_TOKENS = 90_000   # ~360k chars of history triggers auto-compaction
RETRY_ATTEMPTS = 3             # API call retries with backoff

GHOSTSHELL_DIR_NAME = ".ghostshell"
COMMANDS_DIR_NAME = ".ghostshell/commands"
AGENTS_DIR_NAME = ".ghostshell/agents"
SKILLS_DIR_NAME = ".ghostshell/skills"
FINDINGS_FILE_NAME = ".ghostshell/findings.json"


@dataclass
class Settings:
    """Runtime settings shared by the CLI and the web server."""

    workspace: Path = field(default_factory=lambda: Path.cwd().resolve())
    model: str = ""
    api_key: str = ""
    base_url: str = NVIDIA_BASE_URL
    auto_approve: bool = False
    display_name: str = ""
    thinking: bool = False

    def resolve_workspace(self, path: str | None = None) -> Path:
        """Return the (resolved) workspace root, optionally switching to a new one."""
        if path:
            new = Path(path).expanduser().resolve()
            new.mkdir(parents=True, exist_ok=True)
            self.workspace = new
        return self.workspace

    def workspace_root(self) -> Path:
        return self.workspace

    def audit_log_path(self) -> Path:
        return self.workspace / AUDIT_LOG_NAME

    def sessions_dir(self) -> Path:
        path = self.workspace / SESSIONS_DIR_NAME
        path.mkdir(parents=True, exist_ok=True)
        return path

    def plugins_dirs(self) -> list[Path]:
        home_dir = Path.home() / ".ghostshell" / "plugins"
        ws_dir = self.workspace / PLUGINS_DIR_NAME
        return [home_dir, ws_dir]

    def custom_commands_dirs(self) -> list[Path]:
        return [
            Path.home() / ".ghostshell" / "commands",
            self.workspace / COMMANDS_DIR_NAME,
        ]

    def memory_path(self) -> Path:
        return self.workspace / MEMORY_FILE_NAME
