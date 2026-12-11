"""SQLite (WAL mode) append-only trace, snapshot, and fork lineage store."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


def hash_payload(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()[:16]


@dataclass
class StepRecord:
    run_id: str
    seq: int
    span_id: str
    kind: str  # "llm" | "tool" | "state"
    name: str
    input_data: Any
    output_data: Any
    state_after: dict[str, Any]
    input_hash: str
    status: str  # "ok" | "error"
    error: str
    replayed: bool
    overridden: bool
    duration_ms: int
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "seq": self.seq,
            "span_id": self.span_id,
            "kind": self.kind,
            "name": self.name,
            "input": self.input_data,
            "output": self.output_data,
            "state_after": self.state_after,
            "input_hash": self.input_hash,
            "status": self.status,
            "error": self.error,
            "replayed": self.replayed,
            "overridden": self.overridden,
            "duration_ms": self.duration_ms,
            "created_at": self.created_at,
        }


@dataclass
class RunRecord:
    run_id: str
    workflow_name: str
    trace_id: str
    parent_run_id: str | None
    fork_step: int | None
    status: str  # "running" | "success" | "failed"
    error: str
    created_at: str
    finished_at: str | None
    step_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "workflow_name": self.workflow_name,
            "trace_id": self.trace_id,
            "parent_run_id": self.parent_run_id,
            "fork_step": self.fork_step,
            "status": self.status,
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "step_count": self.step_count,
        }


class RewindStore:
    """Thread-safe SQLite WAL store for agent runs, steps, and fork trees."""

    def __init__(self, db_path: str | Path = "agent_rewind.db"):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    workflow_name TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    parent_run_id TEXT,
                    fork_step INTEGER,
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS steps (
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    span_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    input_json TEXT NOT NULL,
                    output_json TEXT NOT NULL,
                    state_after_json TEXT NOT NULL,
                    input_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    replayed INTEGER NOT NULL DEFAULT 0,
                    overridden INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq),
                    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_runs_parent ON runs(parent_run_id);
                """
            )

    def create_run(
        self,
        workflow_name: str,
        *,
        parent_run_id: str | None = None,
        fork_step: int | None = None,
        trace_id: str | None = None,
    ) -> RunRecord:
        run_id = uuid.uuid4().hex[:10]
        tid = trace_id or uuid.uuid4().hex
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (run_id, workflow_name, trace_id, parent_run_id, fork_step, status, error, created_at)
                VALUES (?, ?, ?, ?, ?, 'running', '', ?)
                """,
                (run_id, workflow_name, tid, parent_run_id, fork_step, now),
            )
        return RunRecord(
            run_id=run_id,
            workflow_name=workflow_name,
            trace_id=tid,
            parent_run_id=parent_run_id,
            fork_step=fork_step,
            status="running",
            error="",
            created_at=now,
            finished_at=None,
            step_count=0,
        )

    def finish_run(self, run_id: str, status: str, error: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, error = ?, finished_at = ? WHERE run_id = ?",
                (status, error, utc_now_iso(), run_id),
            )

    def append_step(
        self,
        *,
        run_id: str,
        seq: int,
        kind: str,
        name: str,
        input_data: Any,
        output_data: Any,
        state_after: dict[str, Any],
        status: str = "ok",
        error: str = "",
        replayed: bool = False,
        overridden: bool = False,
        duration_ms: int = 0,
    ) -> StepRecord:
        span_id = uuid.uuid4().hex[:16]
        in_json = canonical_json(input_data)
        out_json = canonical_json(output_data)
        st_json = canonical_json(state_after)
        in_hash = hash_payload(input_data)
        now = utc_now_iso()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO steps (
                    run_id, seq, span_id, kind, name, input_json, output_json,
                    state_after_json, input_hash, status, error, replayed, overridden,
                    duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    seq,
                    span_id,
                    kind,
                    name,
                    in_json,
                    out_json,
                    st_json,
                    in_hash,
                    status,
                    error,
                    int(replayed),
                    int(overridden),
                    duration_ms,
                    now,
                ),
            )

        return StepRecord(
            run_id=run_id,
            seq=seq,
            span_id=span_id,
            kind=kind,
            name=name,
            input_data=input_data,
            output_data=output_data,
            state_after=state_after,
            input_hash=in_hash,
            status=status,
            error=error,
            replayed=replayed,
            overridden=overridden,
            duration_ms=duration_ms,
            created_at=now,
        )

    def list_runs(self, limit: int = 50) -> list[RunRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT r.*, (SELECT COUNT(*) FROM steps s WHERE s.run_id = r.run_id) AS step_count
                FROM runs r
                ORDER BY r.rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            RunRecord(
                run_id=r["run_id"],
                workflow_name=r["workflow_name"],
                trace_id=r["trace_id"],
                parent_run_id=r["parent_run_id"],
                fork_step=r["fork_step"],
                status=r["status"],
                error=r["error"],
                created_at=r["created_at"],
                finished_at=r["finished_at"],
                step_count=r["step_count"],
            )
            for r in rows
        ]

    def get_run(self, run_id: str) -> RunRecord:
        with self._connect() as conn:
            r = conn.execute(
                """
                SELECT r.*, (SELECT COUNT(*) FROM steps s WHERE s.run_id = r.run_id) AS step_count
                FROM runs r WHERE r.run_id = ?
                """,
                (run_id,),
            ).fetchone()
        if not r:
            raise KeyError(f"Run '{run_id}' not found.")
        return RunRecord(
            run_id=r["run_id"],
            workflow_name=r["workflow_name"],
            trace_id=r["trace_id"],
            parent_run_id=r["parent_run_id"],
            fork_step=r["fork_step"],
            status=r["status"],
            error=r["error"],
            created_at=r["created_at"],
            finished_at=r["finished_at"],
            step_count=r["step_count"],
        )

    def get_steps(self, run_id: str) -> list[StepRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM steps WHERE run_id = ? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
        return [
            StepRecord(
                run_id=r["run_id"],
                seq=r["seq"],
                span_id=r["span_id"],
                kind=r["kind"],
                name=r["name"],
                input_data=json.loads(r["input_json"]),
                output_data=json.loads(r["output_json"]),
                state_after=json.loads(r["state_after_json"]),
                input_hash=r["input_hash"],
                status=r["status"],
                error=r["error"],
                replayed=bool(r["replayed"]),
                overridden=bool(r["overridden"]),
                duration_ms=r["duration_ms"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
