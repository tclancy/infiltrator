"""Unit tests for emulator-choice orchestration in `infiltrator.choices`."""

import pytest
from conftest import chips_for, fbneo_chips_for, label_bytes, make_zip

from infiltrator.catalogue import connect
from infiltrator.catalogue.emulators import choose_emulator
from infiltrator.choices import (
    awaited_bios,
    awaited_bios_notes,
    bios_note,
    build_choices,
    emulator_refusal,
    family_held_for,
    follow_choice,
    not_yet_note,
    sieve_choices,
    sync_library,
)
from infiltrator.config import Settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO
from infiltrator.dats import load_dats
from infiltrator.lookup import on_emulator
from infiltrator.safety import DropFolderBusy


@pytest.fixture
def env(tmp_path, synthetic_dat, disagreeing_fbneo_dat, fbneo_optional_json):
    drop, library, meta = tmp_path / "drop", tmp_path / "library", tmp_path / "meta"
    drop.mkdir()
    meta.mkdir()
    (meta / "languages.ini").write_text("[English]\nalpha\nalphab\ndelta\nbeta\n")
    settings = Settings(
        drop_dir=drop,
        library_dir=library,
        db_path=tmp_path / "c.db",
        dat_path=synthetic_dat,
        metadata_dir=meta,
        fbneo_dat_path=disagreeing_fbneo_dat,
        fbneo_optional_path=fbneo_optional_json,
    )
    conn = connect(settings.db_path)
    return settings, conn


def test_emulator_refusal(env):
    settings, _conn = env
    assert emulator_refusal(settings, DEFAULT_EMULATOR) is None
    assert emulator_refusal(settings, FBNEO) is None
    assert "No emulator called snes9x" in emulator_refusal(settings, "snes9x")

    no_fbneo = Settings(
        drop_dir=settings.drop_dir,
        library_dir=settings.library_dir,
        db_path=settings.db_path,
        dat_path=settings.dat_path,
        metadata_dir=settings.metadata_dir,
    )
    assert emulator_refusal(no_fbneo, FBNEO) == "FBNeo isn't set up here."


def test_family_held_for(env):
    settings, _conn = env
    assert family_held_for(settings, "Alpha Blaster", None) is None
    assert family_held_for(settings, "Alpha Blaster", DEFAULT_EMULATOR) is None
    assert family_held_for(settings, "alpha blaster", FBNEO) == "alpha"
    assert family_held_for(settings, "Delta", FBNEO) is None


def test_awaited_bios_notes_and_not_yet_note(env):
    settings, conn = env
    dats = load_dats(settings)
    assert awaited_bios(settings, dats, "beta", FBNEO) == ["biosx"]
    assert awaited_bios(settings, dats, "beta", DEFAULT_EMULATOR) == []
    assert (
        bios_note(FBNEO, ["biosx"]) == "needs a BIOS for fbneo: put biosx.zip in the drop folder."
    )

    choose_emulator(conn, "beta", FBNEO)
    assert awaited_bios_notes(settings, conn, "Beta Force") == [
        "Beta Force needs a BIOS for fbneo: put biosx.zip in the drop folder."
    ]
    assert not_yet_note(settings, "beta", FBNEO, dats=dats) == (
        "Not on fbneo yet: it needs a BIOS for fbneo: put biosx.zip in the drop folder."
    )
    assert not_yet_note(settings, "delta", FBNEO, dats=dats) == (
        "Not on fbneo yet: the next sieve builds it once its chips are in."
    )


def test_build_choices_rebuilds_from_library_without_touching_drop(env):
    settings, conn = env
    make_zip(settings.library_dir / DEFAULT_EMULATOR / "alpha.zip", chips_for("alpha"))
    untouched = make_zip(settings.drop_dir / "delta.zip", chips_for("delta"))
    sync_library(settings, load_dats(settings), conn)

    choose_emulator(conn, "alpha", FBNEO)
    build_choices(settings, conn)

    assert on_emulator(conn, "alpha", FBNEO) is True
    assert untouched.exists()


def test_sieve_choices_propagates_drop_folder_busy(env):
    settings, conn = env
    held = make_zip(settings.drop_dir / "world.zip", fbneo_chips_for("alpha"))
    (settings.drop_dir / "other.zip.!qB").write_bytes(b"downloading")
    choose_emulator(conn, "alpha", FBNEO)

    with pytest.raises(DropFolderBusy, match="other.zip.!qB"):
        sieve_choices(settings, conn, settle_seconds=0)

    assert held.exists()
    assert on_emulator(conn, "alpha", FBNEO) is False


def test_follow_choice_builds_from_library_even_when_drop_is_busy(env):
    settings, conn = env
    make_zip(settings.library_dir / DEFAULT_EMULATOR / "alpha.zip", chips_for("alpha"))
    (settings.drop_dir / "other.zip.!qB").write_bytes(b"downloading")
    sync_library(settings, load_dats(settings), conn)

    choose_emulator(conn, "alpha", FBNEO)
    assert follow_choice(settings, conn, "alpha", FBNEO, settle_seconds=0) is None
    assert on_emulator(conn, "alpha", FBNEO) is True


def test_follow_choice_sieves_held_game_and_does_not_swallow_drop_folder_busy(env):
    settings, conn = env
    held = make_zip(settings.drop_dir / "world.zip", fbneo_chips_for("alpha"))
    busy = settings.drop_dir / "other.zip.!qB"
    busy.write_bytes(b"downloading")
    choose_emulator(conn, "alpha", FBNEO)

    with pytest.raises(DropFolderBusy, match="other.zip.!qB"):
        follow_choice(settings, conn, "alpha", FBNEO, settle_seconds=0)
    assert held.exists()

    busy.unlink()
    assert follow_choice(settings, conn, "alpha", FBNEO, settle_seconds=0) is None
    assert on_emulator(conn, "alpha", FBNEO) is True
    assert not held.exists()


def test_follow_choice_returns_not_yet_note_when_bios_is_missing(env):
    settings, conn = env
    make_zip(settings.drop_dir / "beta-fb.zip", {"fb-b1.bin": label_bytes("b1")})
    choose_emulator(conn, "beta", FBNEO)

    note = follow_choice(settings, conn, "beta", FBNEO, settle_seconds=0)
    assert note == "Not on fbneo yet: it needs a BIOS for fbneo: put biosx.zip in the drop folder."
