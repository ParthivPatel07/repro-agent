"""Thin Postgres access with psycopg3. Every write here is small and explicit;
no ORM. The engine is the sole writer of runs/actions/evidence/tests."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Iterator, Optional

import psycopg


@contextmanager
def connect(database_url: str) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(database_url, autocommit=True)
    try:
        yield conn
    finally:
        conn.close()


def create_bug(conn: psycopg.Connection, target_url: str, title: str, description: str) -> int:
    row = conn.execute(
        "insert into bugs (target_url, title, description) values (%s, %s, %s) returning id",
        (target_url, title, description),
    ).fetchone()
    return int(row[0])


def start_run(conn: psycopg.Connection, bug_id: int, model_version: str) -> int:
    row = conn.execute(
        "insert into runs (bug_id, model_version) values (%s, %s) returning id",
        (bug_id, model_version),
    ).fetchone()
    return int(row[0])


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    status: str,
    reproduced: Optional[bool],
    attempts: int,
    summary: Optional[str],
    error: Optional[str] = None,
) -> None:
    conn.execute(
        """update runs set finished_at = now(), status = %s, reproduced = %s,
                  attempts = %s, summary = %s, error = %s where id = %s""",
        (status, reproduced, attempts, summary, error, run_id),
    )
    # reproduced is None when the run errored out. That is not evidence the bug
    # does not exist, so the bug keeps its current status rather than being
    # recorded as not_reproduced.
    if reproduced is not None:
        conn.execute("update bugs set status = %s where id = ("
                     "select bug_id from runs where id = %s)",
                     ("reproduced" if reproduced else "not_reproduced", run_id))


def record_action(
    conn: psycopg.Connection, run_id: int, seq: int, tool: str, args: dict, result: Any
) -> None:
    conn.execute(
        "insert into actions (run_id, seq, tool, args, result) values (%s, %s, %s, %s, %s)",
        (run_id, seq, tool, json.dumps(args), json.dumps(result)),
    )


def record_evidence(
    conn: psycopg.Connection, run_id: int, kind: str, path: Optional[str], detail: Any
) -> None:
    conn.execute(
        "insert into evidence (run_id, kind, path, detail) values (%s, %s, %s, %s)",
        (run_id, kind, path, json.dumps(detail) if detail is not None else None),
    )


def save_test(
    conn: psycopg.Connection, run_id: int, framework: str, path: str, source: str
) -> int:
    row = conn.execute(
        "insert into tests (run_id, framework, path, source) values (%s, %s, %s, %s) returning id",
        (run_id, framework, path, source),
    ).fetchone()
    return int(row[0])


def record_execution(
    conn: psycopg.Connection, test_id: int, passed: bool, output: str
) -> None:
    conn.execute(
        "insert into executions (test_id, passed, output) values (%s, %s, %s)",
        (test_id, passed, output),
    )
