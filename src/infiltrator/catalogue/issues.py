"""Hand-logged problems: "this game crashed on this device"."""

import sqlite3

from infiltrator.catalogue import utcnow
from infiltrator.names import Key


def log_issue(
    conn: sqlite3.Connection, emulator: str, set_name: str, device: str, note: str
) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO issues (emulator, set_name, device, note, at) VALUES (?, ?, ?, ?, ?)",
            (emulator, set_name, device, note, utcnow()),
        )
    return cur.lastrowid


def resolve_issue(conn: sqlite3.Connection, issue_id: int) -> bool:
    """Mark an open issue resolved; returns True when it was open and updated."""
    with conn:
        cur = conn.execute(
            "UPDATE issues SET resolved_at = ? WHERE id = ? AND resolved_at IS NULL",
            (utcnow(), issue_id),
        )
    return cur.rowcount > 0


def open_issue_keys(conn: sqlite3.Connection) -> set[Key]:
    """Every (emulator, set_name) that currently has at least one unresolved issue."""
    rows = conn.execute("SELECT DISTINCT emulator, set_name FROM issues WHERE resolved_at IS NULL")
    return {(r["emulator"], r["set_name"]) for r in rows}


def list_issues(
    conn: sqlite3.Connection,
    *,
    include_resolved: bool = False,
    device: str | None = None,
    key: Key | None = None,
) -> list[sqlite3.Row]:
    clauses: list[str] = []
    params: list[str] = []
    if not include_resolved:
        clauses.append("resolved_at IS NULL")
    if device is not None:
        clauses.append("device = ?")
        params.append(device)
    if key is not None:
        clauses.append("emulator = ? AND set_name = ?")
        params.extend(key)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return conn.execute(f"SELECT * FROM issues{where} ORDER BY at, id", params).fetchall()


def issues_for(conn: sqlite3.Connection, emulator: str, set_name: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM issues WHERE emulator = ? AND set_name = ? ORDER BY at, id",
        (emulator, set_name),
    ).fetchall()
