"""When each set first arrived in the library, and what counts as new."""

import sqlite3
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path

from infiltrator.names import Key


def mtime_utc(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()


def record_arrivals(conn: sqlite3.Connection, emulator: str, paths: dict[str, Path]) -> None:
    """First sighting wins: a set already recorded keeps its arrival."""
    conn.executemany(
        "INSERT OR IGNORE INTO arrivals (emulator, set_name, arrived_at) VALUES (?, ?, ?)",
        [(emulator, name, mtime_utc(path)) for name, path in paths.items()],
    )


def arrived_since(conn: sqlite3.Connection, emulator: str, since: str) -> set[str]:
    """This emulator's sets that arrived at or after `since`."""
    start = datetime.fromisoformat(since)
    rows = conn.execute("SELECT set_name, arrived_at FROM arrivals WHERE emulator = ?", (emulator,))
    return {r["set_name"] for r in rows if datetime.fromisoformat(r["arrived_at"]) >= start}


def arrived_keys_since(
    conn: sqlite3.Connection, emulators: Collection[str], since: str
) -> set[Key]:
    """Sets across `emulators` that arrived at or after `since`, as (emulator, set_name)."""
    if not emulators:
        return set()
    start = datetime.fromisoformat(since)
    marks = ", ".join("?" * len(emulators))
    rows = conn.execute(
        f"SELECT emulator, set_name, arrived_at FROM arrivals WHERE emulator IN ({marks})",
        tuple(emulators),
    )
    return {
        (r["emulator"], r["set_name"])
        for r in rows
        if datetime.fromisoformat(r["arrived_at"]) >= start
    }


def window_start(days: int, now: datetime | None = None) -> str:
    """The UTC instant *days* × 24 hours before now: a rolling window, so midnight means nothing."""
    return ((now or datetime.now(UTC)) - timedelta(days=days)).astimezone(UTC).isoformat()
