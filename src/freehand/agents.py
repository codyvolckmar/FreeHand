"""Local delegation with independent sessions and a durable team mailbox."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Iterator

from freehand import hooks, session
from freehand.runtime import auth
from freehand.runtime.agent import Agent, Cancelled

ROOT = "main"
SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    name TEXT PRIMARY KEY, parent TEXT, session TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'idle', stop TEXT NOT NULL DEFAULT '',
    task INTEGER, last_task INTEGER NOT NULL DEFAULT 0, pid INTEGER
);
CREATE TABLE IF NOT EXISTS mail (
    id INTEGER PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL,
    kind TEXT NOT NULL, text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mail_inbox ON mail(recipient, id);
"""


class Team:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        identity = self.directory / ".state" / "team-member.json"
        try:
            member = json.loads(identity.read_text(encoding="utf-8"))
        except FileNotFoundError:
            member = {"name": ROOT, "root": self.directory.name}
        self.name = member["name"]
        self.root = (session.sessions_dir() / member["root"]).resolve()
        self.path = self.root / ".state" / "team.sqlite3"

    @contextlib.contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with contextlib.closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO members(name, session) VALUES (?, ?)", (ROOT, self.root.name))

    def target(self, db: sqlite3.Connection, name: str) -> sqlite3.Row:
        if name == "parent":
            row = db.execute("SELECT parent FROM members WHERE name = ?", (self.name,)).fetchone()
            name = row["parent"] if row else None
        row = db.execute("SELECT * FROM members WHERE name = ?", (name,)).fetchone()
        if row is None:
            row = db.execute("SELECT * FROM members WHERE name = ?", (f"{self.name}.{name}",)).fetchone()
        if row is None:
            raise ValueError(f"No agent named {name!r}. Use freehand agents list for team names.")
        return row

    @staticmethod
    def post(db: sqlite3.Connection, sender: str, recipient: str, kind: str, text: str) -> int:
        return db.execute("INSERT INTO mail(sender, recipient, kind, text) VALUES (?, ?, ?, ?)",
                          (sender, recipient, kind, text)).lastrowid

    def spawn(self, name: str, task: str, model: str | None = None, effort: str | None = None) -> dict:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}", name) or name in (ROOT, "parent"):
            raise ValueError("Choose a short agent name using letters, numbers, hyphens or underscores.")
        task = checked_text(task)
        self.initialize()
        name = f"{self.name}.{name}"
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM members WHERE name = ?", (name,)).fetchone():
                raise ValueError(f"{name} already exists. Use assign to give it another task.")
            cfg = json.loads((self.directory / "config.json").read_text(encoding="utf-8"))
            cwd = Path(cfg["workdir"])
            if model and model != cfg.get("model"):
                cfg.update(model=model, **session.model_changes(cfg, model))
            if effort:
                cfg["reasoning_effort"] = effort
            child = session.create(cwd, interactive=False, overrides=cfg)
            session._atomic_write_json(child / ".state" / "team-member.json", {"name": name, "root": self.root.name})
            db.execute("INSERT INTO members(name, parent, session, status) VALUES (?, ?, ?, 'starting')",
                       (name, self.name, child.name))
            message = self.post(db, self.name, name, "task", task)
        self.launch(child, name)
        return {"agent": name, "session": child.name, "task": message}

    def launch(self, directory: Path, name: str) -> None:
        try:
            log_path = directory / ".state" / "worker.log"
            env = {**os.environ, "FREEHAND_HOME": str(auth.home().resolve())}
            prefix = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "freehand"]
            with log_path.open("ab") as log:
                process = subprocess.Popen(
                    [*prefix, "agents", "--session", directory.name, "_worker"],
                    cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            with self.connect(write=True) as db:
                db.execute("UPDATE members SET pid = ? WHERE name = ? AND status = 'starting'", (process.pid, name))
        except OSError as exc:
            with self.connect(write=True) as db:
                db.execute("UPDATE members SET status = 'failed' WHERE name = ? AND status = 'starting'", (name,))
            raise ValueError(f"Could not start {name}: {exc}") from exc

    def send(self, to: str, text: str, *, task: bool = False) -> dict:
        if not self.path.is_file():
            raise ValueError("Start a team with freehand agents spawn.")
        with self.connect(write=True) as db:
            target = self.target(db, to)
            name = target["name"]
            if target["status"] == "closed" or target["stop"] == "close":
                raise ValueError(f"{name} is closed.")
            if task and (name == ROOT or name == self.name):
                raise ValueError("Use send to communicate with the lead or assign work to another worker.")
            message = self.post(db, self.name, name, "task" if task else "message", checked_text(text))
        if task:
            directory = session.sessions_dir() / target["session"]
            if not worker_running(directory):
                self.launch(directory, name)
        return {"to": name, "message": message}

    def stop(self, who: str, action: str) -> dict:
        if not self.path.is_file():
            raise ValueError("Start a team with freehand agents spawn.")
        with self.connect(write=True) as db:
            target = self.target(db, who)
            name = target["name"]
            if name == ROOT or name == self.name:
                raise ValueError("Choose another worker.")
            if self.name not in (ROOT, target["parent"]):
                raise ValueError("The lead or the worker's parent can stop it.")
            running = worker_running(session.sessions_dir() / target["session"])
            if action == "close" and not running:
                db.execute("UPDATE members SET status = 'closed', stop = 'close' WHERE name = ?", (name,))
            elif target["status"] != "closed" and (action == "close" or target["task"] is not None):
                db.execute("UPDATE members SET stop = ? WHERE name = ? AND stop != 'close'", (action, name))
        return {"agent": name, "requested": action}

    def members(self) -> list[dict]:
        if not self.path.is_file():
            return []
        with self.connect() as db:
            rows = db.execute("SELECT * FROM members ORDER BY name").fetchall()
        members = []
        for row in rows:
            info = dict(row)
            if info["status"] == "running" and not worker_running(session.sessions_dir() / info["session"]):
                info["status"] = "interrupted"
            if info["status"] == "starting" and info["pid"]:
                try:
                    os.kill(info["pid"], 0)
                except ProcessLookupError:
                    info["status"] = "failed"
            members.append({key: info[key] for key in ("name", "parent", "session", "status", "task")})
        return members

    def inbox(self, after: int = 0, limit: int = 12) -> list[dict]:
        if not self.path.is_file():
            return []
        with self.connect() as db:
            rows = db.execute("SELECT id, sender, kind, text FROM mail "
                              "WHERE recipient = ? AND id > ? AND kind != 'task' ORDER BY id LIMIT ?",
                              (self.name, after, limit)).fetchall()
        return [dict(row) for row in rows]

    def wait(self, after: int, seconds: float) -> list[dict]:
        until = time.monotonic() + seconds
        while True:
            rows = self.inbox(after)
            remaining = until - time.monotonic()
            if rows or remaining <= 0:
                return rows
            time.sleep(min(0.25, remaining))

    def claim(self) -> sqlite3.Row | None:
        with self.connect() as db:
            member = self.target(db, self.name)
            pending = db.execute("SELECT 1 FROM mail WHERE recipient = ? AND id > ? AND kind = 'task'",
                                 (self.name, member["last_task"])).fetchone()
            if member["status"] == "idle" and not member["stop"] and not pending:
                return None
        with self.connect(write=True) as db:
            member = self.target(db, self.name)
            if member["stop"] == "close":
                db.execute("UPDATE members SET status = 'closed' WHERE name = ?", (self.name,))
                return None
            if member["task"] is not None:
                stale = db.execute("SELECT sender FROM mail WHERE id = ?", (member["task"],)).fetchone()
                self.post(db, self.name, stale["sender"], "error",
                          f"Task #{member['task']} was interrupted. Inspect its session before reassigning it.")
            task = db.execute("SELECT * FROM mail WHERE recipient = ? AND id > ? AND kind = 'task' ORDER BY id LIMIT 1",
                              (self.name, member["last_task"])).fetchone()
            db.execute("UPDATE members SET task = ?, last_task = ?, status = ?, stop = '', pid = ? WHERE name = ?",
                       (task["id"] if task else None, task["id"] if task else member["last_task"],
                        "running" if task else "idle", os.getpid(), self.name))
            return task

    def stopped(self) -> str:
        with self.connect() as db:
            return self.target(db, self.name)["stop"]

    def finish(self, task: sqlite3.Row, kind: str, text: str) -> None:
        with self.connect(write=True) as db:
            member = self.target(db, self.name)
            closed = member["stop"] == "close"
            self.post(db, self.name, task["sender"], kind, text)
            db.execute("UPDATE members SET status = ?, task = NULL, stop = ? WHERE name = ?",
                       ("closed" if closed else "idle", "close" if closed else "", self.name))


@contextlib.contextmanager
def worker_lock(directory: Path) -> Iterator[bool]:
    path = directory / ".state" / "team-worker.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def worker_running(directory: Path) -> bool:
    if not (directory / ".state" / "team-worker.lock").is_file():
        return False
    try:
        with worker_lock(directory) as acquired:
            return not acquired
    except FileNotFoundError:
        return False


def checked_text(text: str) -> str:
    if not text.strip() or len(text) > 16000:
        raise ValueError("Provide task or message text of 1 to 16,000 characters.")
    return text


def bind(agent: Agent, directory: Path) -> None:
    """The existing loop checks the inbox at normal model-call boundaries."""
    reported = False

    def inbox(after: int) -> list[dict]:
        nonlocal reported
        try:
            messages = Team(directory).inbox(after, limit=5)
        except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
            if not reported:
                agent.log(f"Could not read agent inbox: {exc}")
            reported = True
            return []
        reported = False
        for message in messages:
            if len(message["text"]) > 1200:
                message["text"] = message["text"][:1200]
                message["truncated"] = True
        return messages

    agent.team_inbox = inbox


def run_worker(team: Team) -> int:
    if team.name == ROOT:
        raise ValueError("The lead is a normal Freehand session.")
    with worker_lock(team.directory) as acquired:
        if not acquired:
            return 0
        agent = Agent(team.directory)
        agent.log_to_stderr = False
        bind(agent, team.directory)
        agent.start()
        hooks.attach(agent, team.directory, Path(agent.cfg["workdir"]))
        while True:
            task = team.claim()
            if task is None:
                if team.stopped() == "close":
                    return 0
                time.sleep(0.25)
                continue
            supervise_task(team, agent, task)


def supervise_task(team: Team, agent: Agent, task: sqlite3.Row) -> None:
    finished = threading.Event()
    started = time.monotonic()
    cwd = Path(agent.cfg["workdir"])

    def watch() -> None:
        while not finished.wait(0.15):
            if team.stopped():
                agent.cancel()
                return

    agent.reset_cancel()
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        text = f"Task #{task['id']} from {task['sender']}:\n{task['text']}"
        if not agent.items:
            rules = session.context_block(cwd, project=agent.cfg.get("project_instructions", False))
            text = (rules + f"You are {team.name}, a local Freehand worker. Your parent is {task['sender']}. "
                    f"Use `{session.own_command()} agents send` to exchange messages. "
                    "Your final reply goes to the task sender.\n\n" + text)
        status, summary = agent.submit(text, clear_cancel=False)
        kind = "result" if status == "replied" else "error"
        summary = summary or status
    except Cancelled:
        agent.interrupted()
        status = "interrupted"
        kind, summary = "error", "Interrupted. Saved tool results are in the session."
    except Exception as exc:  # one failed task must leave the worker available for follow-up
        agent.log(f"worker task failed: {type(exc).__name__}: {exc}")
        status = "error"
        kind, summary = "error", f"{type(exc).__name__}: {exc}"
    finally:
        finished.set()
        watcher.join()
    team.finish(task, kind, f"Task #{task['id']}: {summary}"[:8000])
    hooks.run_event("post_turn", {"session": team.directory.name, "cwd": str(cwd), "status": status,
                                  "elapsed_s": round(time.monotonic() - started, 1)}, cwd=cwd)
