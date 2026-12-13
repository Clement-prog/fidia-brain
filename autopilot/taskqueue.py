"""File de tâches persistante (SQLite) + état des moteurs et journal d'événements."""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  title TEXT NOT NULL,
  prompt TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  priority INTEGER NOT NULL DEFAULT 100,
  attempts INTEGER NOT NULL DEFAULT 0,
  verify_cmd TEXT,
  engine_used TEXT,
  last_error TEXT,
  created_at REAL,
  updated_at REAL
);
CREATE INDEX IF NOT EXISTS tasks_pick ON tasks(status, priority, id);
CREATE TABLE IF NOT EXISTS engine_limits(
  engine TEXT PRIMARY KEY, resume_at REAL, reason TEXT, strikes INTEGER NOT NULL DEFAULT 0, updated_at REAL
);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, project_id TEXT, task_id INTEGER, kind TEXT, message TEXT
);
"""

# Colonnes ajoutées après coup (bases existantes migrées à l'ouverture, sans perte).
MIGRATIONS = (("duration_est", "TEXT"), ("duration_why", "TEXT"), ("long_task", "INTEGER NOT NULL DEFAULT 0"))

STATUSES = ("pending", "running", "done", "blocked", "cancelled", "review")  # review = compétition à valider


@dataclass
class Task:
    id: int
    project_id: str
    title: str
    prompt: str
    status: str
    priority: int
    attempts: int
    verify_cmd: str | None
    engine_used: str | None
    last_error: str | None
    created_at: float
    updated_at: float
    # brain-voice-diag-1.0 (12/12/2026) : durée estimée, justification, mode « ⏳ Tâche longue »
    duration_est: str | None = None
    duration_why: str | None = None
    long_task: int = 0


@dataclass
class EngineLimit:
    engine: str
    resume_at: float
    reason: str
    strikes: int


class Queue:
    def __init__(self, db_path, clock=time.time):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        with self._conn() as c:
            c.executescript(SCHEMA)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(tasks)")}
            for name, decl in MIGRATIONS:
                if name not in cols:
                    c.execute(f"ALTER TABLE tasks ADD COLUMN {name} {decl}")

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    # ---------- tâches ----------
    def add(self, project_id, title, prompt=None, priority=100, verify_cmd=None,
            duration_est=None, duration_why=None, long_task=False) -> int:
        now = self.clock()
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO tasks(project_id,title,prompt,priority,verify_cmd,created_at,updated_at,"
                "duration_est,duration_why,long_task) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (project_id, title, prompt or title, priority, verify_cmd, now, now,
                 duration_est, duration_why, 1 if long_task else 0),
            )
            tid = cur.lastrowid
        self.event("task_added", f"tâche ajoutée : {title}", project_id, tid)
        return tid

    def get(self, task_id) -> Task | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return Task(**dict(row)) if row else None

    def next(self, project_ids) -> Task | None:
        ids = list(project_ids)
        if not ids:
            return None
        marks = ",".join("?" * len(ids))
        with self._conn() as c:
            row = c.execute(
                f"SELECT * FROM tasks WHERE status='pending' AND project_id IN ({marks})"
                " ORDER BY priority, id LIMIT 1", ids,
            ).fetchone()
        return Task(**dict(row)) if row else None

    def claim(self, task_id, engine) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE tasks SET status='running', attempts=attempts+1, engine_used=?, updated_at=? WHERE id=?",
                (engine, self.clock(), task_id),
            )

    def finish(self, task_id, status, error=None) -> None:
        assert status in STATUSES
        with self._conn() as c:
            c.execute("UPDATE tasks SET status=?, last_error=COALESCE(?, last_error), updated_at=? WHERE id=?",
                      (status, error, self.clock(), task_id))

    def requeue(self, task_id, count_attempt=False, error=None) -> None:
        """Remet une tâche en attente ; sans compter la tentative (quota, créneau sacré, arrêt)."""
        delta = 0 if count_attempt else 1
        with self._conn() as c:
            c.execute(
                "UPDATE tasks SET status='pending', attempts=MAX(attempts-?,0),"
                " last_error=COALESCE(?, last_error), updated_at=? WHERE id=?",
                (delta, error, self.clock(), task_id),
            )

    EDITABLE = ("title", "prompt", "priority", "duration_est", "duration_why", "long_task")

    def update(self, task_id, **fields) -> None:
        """Édition d'une mission (titre, consigne, priorité, durée estimée, tâche longue)."""
        sets = {k: v for k, v in fields.items() if k in self.EDITABLE}
        if not sets:
            return
        if "long_task" in sets:
            sets["long_task"] = 1 if sets["long_task"] else 0
        cols = ", ".join(f"{k}=?" for k in sets)
        with self._conn() as c:
            c.execute(f"UPDATE tasks SET {cols}, updated_at=? WHERE id=?", (*sets.values(), self.clock(), task_id))

    def set_status(self, task_id, status) -> None:
        assert status in STATUSES
        with self._conn() as c:
            c.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?", (status, self.clock(), task_id))

    def reset_attempts(self, task_id) -> None:
        with self._conn() as c:
            c.execute("UPDATE tasks SET attempts=0, status='pending', updated_at=? WHERE id=?",
                      (self.clock(), task_id))

    def list(self, project_id=None, status=None, limit=200) -> list[Task]:
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
        if project_id:
            sql += " AND project_id=?"
            args.append(project_id)
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY id LIMIT ?"
        args.append(limit)
        with self._conn() as c:
            return [Task(**dict(r)) for r in c.execute(sql, args).fetchall()]

    def counts(self, project_id=None) -> dict:
        sql, args = "SELECT status, COUNT(*) n FROM tasks", []
        if project_id:
            sql += " WHERE project_id=?"
            args.append(project_id)
        sql += " GROUP BY status"
        with self._conn() as c:
            return {r["status"]: r["n"] for r in c.execute(sql, args)}

    def recover_running(self) -> int:
        """Après un arrêt brutal : les tâches restées « running » repassent en attente (sans pénalité)."""
        with self._conn() as c:
            cur = c.execute("UPDATE tasks SET status='pending', attempts=MAX(attempts-1,0), updated_at=?"
                            " WHERE status='running'", (self.clock(),))
            return cur.rowcount

    # ---------- moteurs (quotas) ----------
    def engine_limit(self, engine) -> EngineLimit | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM engine_limits WHERE engine=?", (engine,)).fetchone()
        if not r:
            return None
        return EngineLimit(r["engine"], r["resume_at"] or 0, r["reason"] or "", r["strikes"])

    def set_engine_limit(self, engine, resume_at, reason, strikes) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO engine_limits(engine,resume_at,reason,strikes,updated_at) VALUES(?,?,?,?,?)"
                " ON CONFLICT(engine) DO UPDATE SET resume_at=excluded.resume_at, reason=excluded.reason,"
                " strikes=excluded.strikes, updated_at=excluded.updated_at",
                (engine, resume_at, reason, strikes, self.clock()),
            )

    def clear_engine_limit(self, engine) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM engine_limits WHERE engine=?", (engine,))

    def engine_limits(self) -> list[EngineLimit]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM engine_limits").fetchall()
        return [EngineLimit(r["engine"], r["resume_at"] or 0, r["reason"] or "", r["strikes"]) for r in rows]

    # ---------- état clé/valeur + journal ----------
    def kv_get(self, key, default=None):
        with self._conn() as c:
            r = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def kv_set(self, key, value) -> None:
        with self._conn() as c:
            if value is None:
                c.execute("DELETE FROM kv WHERE key=?", (key,))
            else:
                c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, str(value)))

    def event(self, kind, message, project_id=None, task_id=None) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO events(at,project_id,task_id,kind,message) VALUES(?,?,?,?,?)",
                      (self.clock(), project_id, task_id, kind, message))

    def events(self, limit=20, kind=None) -> list[dict]:
        sql, args = "SELECT * FROM events", []
        if kind:
            sql += " WHERE kind=?"
            args.append(kind)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._conn() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]
