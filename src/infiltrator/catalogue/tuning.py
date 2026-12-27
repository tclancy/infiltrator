"""Per-game control tuning: what it took to make a game play right on a device."""

import sqlite3

from infiltrator.catalogue import utcnow


def set_tuning(
    conn: sqlite3.Connection, emulator: str, set_name: str, device: str, settings: str
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO control_tuning (emulator, set_name, device, settings, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(emulator, set_name, device) DO UPDATE SET "
            "settings = excluded.settings, updated_at = excluded.updated_at",
            (emulator, set_name, device, settings, utcnow()),
        )


def tuned_sets(conn: sqlite3.Connection, emulator: str) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT set_name FROM control_tuning WHERE emulator = ?", (emulator,)
    )
    return {r["set_name"] for r in rows}


def list_tuning(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every saved control tuning row, ordered by set name and device."""
    return conn.execute(
        "SELECT emulator, set_name, device, settings, updated_at "
        "FROM control_tuning ORDER BY set_name, device"
    ).fetchall()


def delete_tuning(
    conn: sqlite3.Connection, emulator: str, set_name: str, device: str | None = None
) -> int:
    """Remove control tuning for a set (one device, or all); returns rows removed."""
    with conn:
        if device is not None:
            cur = conn.execute(
                "DELETE FROM control_tuning WHERE emulator = ? AND set_name = ? AND device = ?",
                (emulator, set_name, device),
            )
        else:
            cur = conn.execute(
                "DELETE FROM control_tuning WHERE emulator = ? AND set_name = ?",
                (emulator, set_name),
            )
    return cur.rowcount
