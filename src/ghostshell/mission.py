"""Mission mode: an OPPLAN the agent executes autonomously.

Pattern borrowed from autonomous agents (Devin's task loop, Decepticon's
OPPLAN): you state a goal, the agent drafts a structured mission
(objectives + constraints + scope), you approve it, then the agent runs
plan -> execute -> verify per objective without asking permission for
every step - checkpoints, retries and a live timeline keep it safe and
observable. Abort at any time (/mission abort, Esc in the web UI).

    /mission <goal>          draft the mission
    /mission show            display it
    /mission approve         start the autonomous run
    /mission abort           stop the run
    /autonomous <goal>       draft + auto-approve + run in one shot
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field

from .agent import Agent

MAX_OBJECTIVES = 10
DEFAULT_MAX_STEPS = 25


@dataclass
class Mission:
    goal: str = ""
    objectives: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    status: str = "drafting"   # drafting|awaiting_approval|running|done|failed|aborted
    completed: list[int] = field(default_factory=list)  # objective indexes
    timeline: list[dict] = field(default_factory=list)
    started_at: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "goal": self.goal, "objectives": self.objectives,
            "constraints": self.constraints, "status": self.status,
            "completed": self.completed, "timeline": self.timeline,
            "started_at": self.started_at, "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Mission":
        return cls(
            goal=data.get("goal", ""), objectives=list(data.get("objectives", [])),
            constraints=list(data.get("constraints", [])),
            status=data.get("status", "drafting"), completed=list(data.get("completed", [])),
            timeline=list(data.get("timeline", [])),
            started_at=data.get("started_at", ""), error=data.get("error", ""),
        )

    def log(self, text: str, kind: str = "info") -> None:
        self.timeline.append({"ts": time.strftime("%H:%M:%S"), "text": text[:300], "kind": kind})


def parse_mission_json(text: str) -> tuple[list[str], list[str]]:
    """Extract {"objectives": [...], "constraints": [...]} from a model reply."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            objectives = [str(o).strip() for o in data.get("objectives", []) if str(o).strip()]
            constraints = [str(c).strip() for c in data.get("constraints", []) if str(c).strip()]
            if objectives:
                return objectives[:MAX_OBJECTIVES], constraints
        except json.JSONDecodeError:
            pass
    # fallback: treat numbered/bulleted lines as objectives
    lines = []
    for line in text.splitlines():
        stripped = line.strip().lstrip("0123456789.-) ")
        if len(stripped) > 3 and len(lines) < MAX_OBJECTIVES:
            lines.append(stripped)
    return lines, []


def draft_mission(agent: Agent, goal: str) -> Mission:
    """Ask the model to turn a goal into a structured mission."""
    mission = Mission(goal=goal, status="awaiting_approval")
    mission.log("mission drafted from goal", "draft")
    if not goal.strip():
        mission.error = "empty goal"
        return mission
    prompt = (
        "Draft an autonomous mission plan for this goal as JSON with keys "
        '"objectives" (3-8 short, verifiable steps, in execution order) and '
        '"constraints" (safety rules, e.g. "do not run destructive commands"). '
        "Reply with ONLY the JSON object.\n"
        f"Goal: {goal}"
    )
    reply = agent.run_turn(prompt, None)
    objectives, constraints = parse_mission_json(reply)
    if not objectives:
        objectives = [goal.strip()[:120]]
    mission.objectives = objectives
    mission.constraints = constraints
    agent.mission = mission
    agent.emit_event("mission_update", mission.to_dict())
    return mission


class AbortFlag:
    """Thread-safe stop signal shared with the web server (Esc button)."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def set(self) -> None:
        self._event.set()

    @property
    def triggered(self) -> bool:
        return self._event.is_set()


def run_mission(agent: Agent, mission: Mission, abort: AbortFlag | None = None,
                max_steps: int = DEFAULT_MAX_STEPS) -> Mission:
    """Execute an approved mission autonomously.

    For each objective: checkpoint, one agent turn, verify the turn didn't
    end in tool errors (retry once when it did), mark complete, log the
    timeline. Stops on: all done, max_steps, abort flag, fatal error.
    """
    mission.status = "running"
    mission.started_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    mission.log("autonomous run started", "start")
    agent.emit_event("mission_update", mission.to_dict())
    steps = 0

    for index, objective in enumerate(mission.objectives):
        if index in mission.completed:
            continue
        if abort and abort.triggered:
            mission.status = "aborted"
            mission.log("aborted by operator", "abort")
            break
        if steps >= max_steps:
            mission.status = "failed"
            mission.error = f"hit max_steps={max_steps} before finishing"
            mission.log(mission.error, "error")
            break
        steps += 1
        mission.log(f"objective {index + 1}: {objective}", "objective")
        agent.emit_event("mission_update", mission.to_dict())
        agent.on_status(f"mission step {index + 1}/{len(mission.objectives)}: {objective[:60]}")

        prompt = (
            f"You are running autonomously inside an approved mission.\n"
            f"Objective {index + 1} of {len(mission.objectives)}: {objective}\n"
            + (f"Constraints: {'; '.join(mission.constraints)}\n" if mission.constraints else "")
            + "Use your tools to complete this objective, verify your work "
              "(run tests or re-read the file), then reply with a short result report."
        )
        try:
            agent.run_turn(prompt, None)
        except Exception as exc:  # noqa: BLE001 - log and keep going if possible
            mission.log(f"objective {index + 1} failed: {exc}", "error")
            continue

        failed = [m for m in agent.history[-6:]
                  if m.get("role") == "tool" and str(m.get("content", "")).startswith("ERROR")]
        if failed:
            mission.log(f"objective {index + 1} had tool errors; retrying once", "warn")
            try:
                agent.run_turn(
                    f"Your last attempt at '{objective}' produced tool errors "
                    f"({len(failed)}). Read the errors, fix the cause, and try a "
                    "different approach. Verify before reporting.", None)
            except Exception as exc:  # noqa: BLE001
                mission.log(f"retry failed: {exc}", "error")

        mission.completed.append(index)
        mission.log(f"objective {index + 1} complete", "done")
        agent.emit_event("mission_update", mission.to_dict())

    else:
        mission.status = "done"
        mission.log("all objectives complete", "done")

    if mission.status not in ("aborted", "failed") and len(mission.completed) < len(mission.objectives):
        mission.status = "failed"
        mission.error = "not every objective completed"
    agent.emit_event("mission_update", mission.to_dict())
    return mission
