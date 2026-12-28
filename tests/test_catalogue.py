from infiltrator.catalogue import connect
from infiltrator.catalogue.issues import (
    issues_for,
    list_issues,
    log_issue,
    open_issue_keys,
    resolve_issue,
)
from infiltrator.dat import DEFAULT_EMULATOR

TABLES = {
    "games",
    "personas",
    "must_haves",
    "shelf",
    "shelf_history",
    "shelf_drops",
    "shelf_rotations",
    "a11y_tags",
    "issues",
    "control_tuning",
    "tv",
    "arrivals",
    "game_emulators",
}


def _tables(conn) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {r["name"] for r in rows}


def test_fresh_db_migrates_to_latest(tmp_path):
    conn = connect(tmp_path / "c.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
    assert _tables(conn) == TABLES


def test_connect_twice_is_idempotent(tmp_path):
    connect(tmp_path / "c.db").close()
    conn = connect(tmp_path / "c.db")
    assert _tables(conn) == TABLES


def test_issue_survives_game_row_deletion(tmp_path):
    conn = connect(tmp_path / "c.db")
    with conn:
        conn.execute(
            "INSERT INTO games (set_name, family, is_bios, path, synced_at) "
            "VALUES ('x', 'x', 0, 'x.zip', 'now')"
        )
    log_issue(conn, DEFAULT_EMULATOR, "x", "sabrina", "froze on stage 2")
    with conn:
        conn.execute("DELETE FROM games WHERE set_name = 'x'")
    assert [r["note"] for r in issues_for(conn, DEFAULT_EMULATOR, "x")] == ["froze on stage 2"]


def test_timestamps_are_utc(tmp_path):
    conn = connect(tmp_path / "c.db")
    log_issue(conn, DEFAULT_EMULATOR, "x", "sabrina", "n")
    assert list_issues(conn)[0]["at"].endswith("+00:00")


def test_resolve_issue_and_filters(tmp_path):
    conn = connect(tmp_path / "c.db")
    first = log_issue(conn, DEFAULT_EMULATOR, "alpha", "sabrina", "froze")
    second = log_issue(conn, DEFAULT_EMULATOR, "delta", "deck", "quiet")
    assert open_issue_keys(conn) == {(DEFAULT_EMULATOR, "alpha"), (DEFAULT_EMULATOR, "delta")}
    assert resolve_issue(conn, first) is True
    assert resolve_issue(conn, first) is False
    assert resolve_issue(conn, 999) is False
    assert [r["id"] for r in list_issues(conn)] == [second]
    assert [r["id"] for r in list_issues(conn, include_resolved=True)] == [first, second]
    assert [r["id"] for r in list_issues(conn, device="sabrina", include_resolved=True)] == [first]
    assert [
        r["id"] for r in list_issues(conn, key=(DEFAULT_EMULATOR, "alpha"), include_resolved=True)
    ] == [first]
    assert open_issue_keys(conn) == {(DEFAULT_EMULATOR, "delta")}
