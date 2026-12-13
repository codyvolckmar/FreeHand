"""Persistent objectives for interactive sessions."""
from __future__ import annotations

import fcntl
import json
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TextIO

from freehand.session import _atomic_write_json, own_command

DEFAULT_BUDGET = 32
STATES = {"active", "paused", "complete", "blocked", "budget-limited"}


@dataclass(frozen=True)
class Goal:
    objective: str
    id: str
    status: str = "active"
    turns: int = 0
    budget: int = DEFAULT_BUDGET
    in_flight: bool = False
    detail: str = ""

    @classmethod
    def start(cls, objective: str) -> Goal:
        return cls(objective, uuid.uuid4().hex)

    def prompt(self) -> str:
        return (
            f"Work toward this active goal:\n\n{self.objective}\n\n"
            f"For requested delegation, use local workers via `{own_command()} agents --help`. "
            "Use the conversation and current workspace to decide what to do next. Check the actual evidence "
            "for every part of the objective before you conclude it is complete. If it is verified, end your "
            "reply with one line `GOAL COMPLETE: <specific evidence>`. If you need user input or cannot make "
            "further progress, end with `GOAL BLOCKED: <what is needed>`. Otherwise, do the next useful work "
            "and report the result. Freehand can continue when this session is idle."
        )

    def finish(self, reply: str, *, used_tools: bool, succeeded: bool) -> Goal:
        current = replace(self, in_flight=False)
        if current.status != "active":
            return current
        if not succeeded:
            return replace(current, status="paused", detail="The last turn did not finish. Review it before resuming.")
        last = reply.strip().split("\n")[-1].strip()
        for label, status in (("GOAL COMPLETE:", "complete"), ("GOAL BLOCKED:", "blocked")):
            if last.startswith(label) and (detail := last[len(label):].strip()):
                return replace(current, status=status, detail=detail)
        if current.turns >= current.budget:
            return replace(current, status="budget-limited", detail="The goal turn budget was reached.")
        if not used_tools:
            return replace(current, status="paused", detail="The last turn used no tools. Steer the goal or resume it.")
        return current


class GoalFile:
    """The terminal holds an advisory lock while it has authority to continue this session's goal."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / ".state" / "goal.json"
        self.lock: TextIO | None = None

    def load(self) -> Goal | None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        try:
            goal = Goal(**raw)
            if (goal.status in STATES and isinstance(goal.objective, str) and goal.objective.strip()
                    and isinstance(goal.id, str) and type(goal.turns) is int and goal.turns >= 0
                    and type(goal.budget) is int and goal.budget > 0
                    and type(goal.in_flight) is bool and isinstance(goal.detail, str)):
                return goal
        except (TypeError, AttributeError):
            pass
        raise ValueError("The saved goal is invalid.")

    def acquire(self) -> bool:
        if self.lock is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_suffix(".lock").open("a+", encoding="utf-8")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return False
        except OSError:
            lock.close()
            raise
        self.lock = lock
        return True

    def save(self, goal: Goal | None) -> None:
        assert self.lock is not None
        if goal is None:
            self.path.unlink(missing_ok=True)
        else:
            _atomic_write_json(self.path, asdict(goal))

    def close(self) -> None:
        if self.lock is not None:
            self.lock.close()
            self.lock = None
