"""Scheduled shelf rotation: config, due checks, sieve auto-rotate, CLI --due, and status."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import chips_for, make_zip
from test_personas import add_game
from test_shelf import P, shelf_names, stock
from typer.testing import CliRunner

from infiltrator import cli
from infiltrator.catalogue import connect
from infiltrator.catalogue.tv import set_tv_persona, start_demo
from infiltrator.config import load_settings
from infiltrator.dat import load_dat
from infiltrator.shelf import (
    build_shelf,
    last_rotated_at,
    next_rotation_at,
    rotate,
    rotate_if_due,
    rotation_due,
)
from infiltrator.tv import top_up

runner = CliRunner()


def run(*args, input=None):
    return runner.invoke(cli.app, list(args), input=input)


def _toml(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body)
    return path


def _iso(days_ago: float = 0) -> str:
    return (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()


# --- Config ---


def test_rotate_settings_defaults_and_validation(tmp_path):
    base = (
        'drop_dir = "/d"\nlibrary_dir = "/l"\ndb_path = "/c.db"\n'
        'dat_path = "/x.xml"\nmetadata_dir = "/m"\n'
    )
    cfg = _toml(tmp_path, base)
    s = load_settings(env={}, config_file=cfg)
    assert s.rotate_days is None
    assert s.rotate_count == 1

    cfg2 = _toml(tmp_path, base + "rotate_days = 7\nrotate_count = 2\n")
    s2 = load_settings(env={}, config_file=cfg2)
    assert (s2.rotate_days, s2.rotate_count) == (7, 2)

    s3 = load_settings(
        env={"INFILTRATOR_ROTATE_DAYS": "3", "INFILTRATOR_ROTATE_COUNT": "4"},
        config_file=cfg,
    )
    assert (s3.rotate_days, s3.rotate_count) == (3, 4)

    assert load_settings(env={"INFILTRATOR_ROTATE_DAYS": ""}, config_file=cfg).rotate_days is None

    for bad in ("rotate_days = 0\n", "rotate_days = -2\n", "rotate_count = 0\n"):
        with pytest.raises(ValueError):
            load_settings(env={}, config_file=_toml(tmp_path, base + bad))


# --- Shelf due logic ---


def test_rotation_due_tracks_builds_and_rotations(tmp_path):
    conn = connect(tmp_path / "c.db")
    stock(conn, 9)
    tom = P(conn, "tom")
    t0 = "2026-10-01T12:00:00+00:00"
    t3 = "2026-10-04T12:00:00+00:00"
    t7 = "2026-10-08T12:00:00+00:00"
    t10 = "2026-10-11T12:00:00+00:00"

    assert last_rotated_at(conn, "tom") is None
    assert rotation_due(conn, "tom", 7, now=lambda: t0) is False

    build_shelf(conn, tom, 6, now=lambda: t0)
    assert last_rotated_at(conn, "tom") == t0
    assert next_rotation_at(conn, "tom", 7) == datetime(2026, 10, 8, 12, 0, tzinfo=UTC)
    assert rotation_due(conn, "tom", 7, now=lambda: t3) is False
    assert rotate_if_due(conn, tom, 6, 7, now=lambda: t3) == ([], [])

    assert rotation_due(conn, "tom", 7, now=lambda: t7) is True
    out, incoming = rotate_if_due(conn, tom, 6, 7, count=2, now=lambda: t7)
    assert len(out) == len(incoming) == 2
    assert last_rotated_at(conn, "tom") == t7
    # After rotating at t7, not due again at t10 (only 3 days later).
    assert rotation_due(conn, "tom", 7, now=lambda: t10) is False
    assert rotate_if_due(conn, tom, 6, 7, now=lambda: t10) == ([], [])


def test_pre_migration_shelf_falls_back_to_newest_placed_at(tmp_path):
    conn = connect(tmp_path / "c.db")
    stock(conn, 8)
    tom = P(conn, "tom")
    t0 = "2026-10-01T00:00:00+00:00"
    build_shelf(conn, tom, 6, now=lambda: t0)
    # Simulate a shelf built before shelf_rotations existed.
    with conn:
        conn.execute("DELETE FROM shelf_rotations")
    assert last_rotated_at(conn, "tom") == t0
    assert rotation_due(conn, "tom", 7, now=lambda: "2026-10-08T00:00:00+00:00") is True
    assert rotation_due(conn, "tom", 7, now=lambda: "2026-10-05T00:00:00+00:00") is False


def test_manual_rotate_resets_the_schedule_clock(tmp_path):
    conn = connect(tmp_path / "c.db")
    stock(conn, 8)
    tom = P(conn, "tom")
    build_shelf(conn, tom, 6, now=lambda: "2026-10-01T00:00:00+00:00")
    rotate(conn, tom, 6, count=1, now=lambda: "2026-10-06T00:00:00+00:00")
    assert rotation_due(conn, "tom", 7, now=lambda: "2026-10-08T00:00:00+00:00") is False
    assert rotation_due(conn, "tom", 7, now=lambda: "2026-10-13T00:00:00+00:00") is True


# --- TV auto-rotation (top_up) ---


def test_top_up_rotates_when_due_and_skips_during_demo(tmp_path, synthetic_dat):
    drop = tmp_path / "drop"
    drop.mkdir()
    conn = connect(tmp_path / "c.db")
    stock(conn, 8)
    tom = P(conn, "tom")
    old = _iso(days_ago=10)
    build_shelf(conn, tom, 6, now=lambda: old)
    before = shelf_names(conn, "tom")

    settings = load_settings(
        env={
            "INFILTRATOR_DROP_DIR": str(drop),
            "INFILTRATOR_LIBRARY_DIR": str(tmp_path / "lib"),
            "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
            "INFILTRATOR_DAT_PATH": str(synthetic_dat),
            "INFILTRATOR_METADATA_DIR": str(tmp_path / "meta"),
            "INFILTRATOR_SHELF_SIZE": "6",
            "INFILTRATOR_ROTATE_DAYS": "7",
            "INFILTRATOR_ROTATE_COUNT": "1",
        },
        config_file=tmp_path / "none.toml",
    )

    # Demo active: top_up must NOT rotate.
    set_tv_persona(conn, "tom")
    start_demo(conn, _iso(days_ago=1))
    top_up(settings, conn, tom)
    assert shelf_names(conn, "tom") == before

    # End demo: top_up rotates once and updates last_rotated_at so a second call is a no-op.
    set_tv_persona(conn, "tom")
    top_up(settings, conn, tom)
    after = shelf_names(conn, "tom")
    assert after != before and len(after) == 6
    top_up(settings, conn, tom)
    assert shelf_names(conn, "tom") == after


def test_top_up_without_rotate_days_never_rotates(tmp_path, synthetic_dat):
    drop = tmp_path / "drop"
    drop.mkdir()
    conn = connect(tmp_path / "c.db")
    stock(conn, 8)
    tom = P(conn, "tom")
    build_shelf(conn, tom, 6, now=lambda: _iso(days_ago=30))
    before = shelf_names(conn, "tom")

    settings = load_settings(
        env={
            "INFILTRATOR_DROP_DIR": str(drop),
            "INFILTRATOR_LIBRARY_DIR": str(tmp_path / "lib"),
            "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
            "INFILTRATOR_DAT_PATH": str(synthetic_dat),
            "INFILTRATOR_METADATA_DIR": str(tmp_path / "meta"),
            "INFILTRATOR_SHELF_SIZE": "6",
        },
        config_file=tmp_path / "none.toml",
    )
    top_up(settings, conn, tom)
    assert shelf_names(conn, "tom") == before


# --- CLI: shelf rotate [--due] [--every-days] [persona] and status ---


@pytest.fixture
def cli_home(tmp_path, synthetic_dat, monkeypatch):
    drop, library = tmp_path / "drop", tmp_path / "library"
    drop.mkdir()
    for key, value in {
        "INFILTRATOR_DROP_DIR": str(drop),
        "INFILTRATOR_LIBRARY_DIR": str(library),
        "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
        "INFILTRATOR_DAT_PATH": str(synthetic_dat),
        "INFILTRATOR_METADATA_DIR": str(tmp_path / "meta"),
        "INFILTRATOR_SHELF_SIZE": "6",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("infiltrator.config.DEFAULT_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr(cli, "SETTLE_SECONDS", 0)
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "languages.ini").write_text("[English]\nalpha\nalphab\ndelta\nbeta\n")
    return tmp_path


def test_cli_shelf_rotate_defaults_to_tv_persona_and_handles_due(cli_home, monkeypatch):
    conn = connect(cli_home / "c.db")
    stock(conn, 8)
    tom = P(conn, "tom")
    set_tv_persona(conn, "tom")
    build_shelf(conn, tom, 6, now=lambda: _iso(days_ago=1))

    # --every-days without --due is rejected
    bad = run("shelf", "rotate", "--every-days", "7")
    assert bad.exit_code != 0

    # --due without rotate_days or --every-days fails cleanly
    no_sched = run("shelf", "rotate", "--due")
    assert no_sched.exit_code == 1
    assert "No rotation schedule set" in no_sched.output

    # Not due yet (built 1 day ago, schedule is 7 days)
    monkeypatch.setenv("INFILTRATOR_ROTATE_DAYS", "7")
    not_due = run("shelf", "rotate", "--due")
    assert not_due.exit_code == 0
    assert "Not due yet." in not_due.output

    # Status shows the schedule and next UTC time
    st = run("status")
    assert st.exit_code == 0
    assert "Rotate: every 7 days (next " in st.output

    # Backdate rotation to 8 days ago -> status shows due now, and --due rotates!
    with conn:
        conn.execute(
            "UPDATE shelf_rotations SET last_rotated_at = ? WHERE persona = 'tom'",
            (_iso(days_ago=8),),
        )
    st_due = run("status")
    assert "Rotate: every 7 days (due now)" in st_due.output

    res = run("shelf", "rotate", "--due")
    assert res.exit_code == 0, res.output
    assert "Out:" in res.output and "In:" in res.output

    # Immediately running --due again is a no-op
    again = run("shelf", "rotate", "--due")
    assert again.exit_code == 0
    assert "Not due yet." in again.output


def test_cli_shelf_rotate_without_persona_errors_when_no_tv_persona(cli_home):
    res = run("shelf", "rotate")
    assert res.exit_code == 1
    assert "No one is on the TV yet" in res.output


def test_cli_shelf_rotate_due_skips_during_demo(cli_home, monkeypatch):
    conn = connect(cli_home / "c.db")
    stock(conn, 8)
    tom = P(conn, "tom")
    set_tv_persona(conn, "tom")
    build_shelf(conn, tom, 6, now=lambda: _iso(days_ago=10))
    start_demo(conn, _iso(days_ago=1))
    monkeypatch.setenv("INFILTRATOR_ROTATE_DAYS", "7")

    st = run("status")
    assert "Rotate: every 7 days (paused during demo)" in st.output

    res = run("shelf", "rotate", "--due")
    assert res.exit_code == 0
    assert "Demo mode is active" in res.output


def test_cli_sieve_triggers_scheduled_rotation(cli_home, monkeypatch):
    drop = cli_home / "drop"
    make_zip(drop / "alpha.zip", chips_for("alpha"))
    make_zip(drop / "delta.zip", chips_for("delta"))
    assert run("sieve").exit_code == 0
    # Add extra games into catalogue for a full shelf of 6 + spare candidate
    conn = connect(cli_home / "c.db")
    for i in range(6):
        add_game(conn, f"extra{i}", title=f"Extra {i}", quality_tier=5)
    tom = P(conn, "tom")
    set_tv_persona(conn, "tom")
    build_shelf(conn, tom, 6, now=lambda: _iso(days_ago=10))
    before = shelf_names(conn, "tom")
    assert len(before) == 6

    # Keep synthetic catalogue rows intact while sieve runs sync_tv.
    monkeypatch.setenv("INFILTRATOR_ROTATE_DAYS", "7")
    monkeypatch.setattr(cli, "sync_library", lambda settings, dats, c: 8)
    # Also ensure load_dat works (drop is empty so sieve runs sync_tv)
    assert load_dat(cli_home / "dat.xml") is not None
    res = run("sieve")
    assert res.exit_code == 0, res.output
    assert shelf_names(conn, "tom") != before
