"""Background shell tasks (Claude Code-style BackgroundTask).

run_shell accepts {"background": true} and returns a task id; the agent
then polls with task_status / task_output and can task_stop. Output is
collected on a reader thread so the model can check progress without
blocking the conversation loop.
"""

from __future__ import annotations

import subprocess
import threading
import uuid
from pathlib import Path


class BackgroundTask:
    def __init__(self, task_id: str, command: str, cwd: Path):
        self.id = task_id
        self.command = command
        self.cwd = cwd
        self.started = False
        self.returncode: int | None = None
        self._output: list[str] = []
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._threads: list[threading.Thread] = []

    # -- lifecycle ----------------------------------------------------------

    def start(self, timeout: int = 600) -> None:
        self._proc = subprocess.Popen(
            self.command, shell=True, cwd=self.cwd,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace",
        )
        self.started = True

        def pump():
            try:
                for line in self._proc.stdout:  # type: ignore[union-attr]
                    with self._lock:
                        self._output.append(line)
            except (OSError, ValueError):
                pass

        def reaper():
            try:
                self.returncode = self._proc.wait(timeout=timeout)  # type: ignore[union-attr]
            except subprocess.TimeoutExpired:
                self.stop()

        reader = threading.Thread(target=pump, daemon=True)
        reaper = threading.Thread(target=reaper, daemon=True)
        reader.start()
        reaper.start()
        self._threads = [reader, reaper]

    @property
    def running(self) -> bool:
        return self.started and self.returncode is None

    def output(self, tail: int = 4000) -> str:
        with self._lock:
            text = "".join(self._output)
        return text[-tail:]

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.kill()
            self.returncode = self._proc.poll() or -1

    def status(self) -> dict:
        return {
            "id": self.id,
            "command": self.command,
            "running": self.running,
            "returncode": self.returncode,
            "output_bytes": len(self.output(tail=10**9)),
        }


class BackgroundTaskManager:
    """One manager per dispatcher; owns every background task."""

    def __init__(self) -> None:
        self._tasks: dict[str, BackgroundTask] = {}
        self._lock = threading.Lock()

    def start(self, command: str, cwd: Path, timeout: int = 600) -> str:
        task_id = uuid.uuid4().hex[:8]
        task = BackgroundTask(task_id, command, cwd)
        with self._lock:
            self._tasks[task_id] = task
        task.start(timeout=timeout)
        return task_id

    def get(self, task_id: str) -> BackgroundTask | None:
        return self._tasks.get(task_id)

    def status(self, task_id: str) -> dict | None:
        task = self._tasks.get(task_id)
        return task.status() if task else None

    def output(self, task_id: str, tail: int = 4000) -> str:
        task = self._tasks.get(task_id)
        return task.output(tail) if task else f"no such task: {task_id}"

    def stop(self, task_id: str) -> str:
        task = self._tasks.get(task_id)
        if not task:
            return f"no such task: {task_id}"
        task.stop()
        return f"stopped {task_id}"

    def summary(self) -> list[dict]:
        return [task.status() for task in self._tasks.values()]
