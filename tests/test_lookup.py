"""Unit tests for catalogue lookup helpers in `infiltrator.lookup`."""

from test_personas import add_game

from infiltrator.catalogue import connect
from infiltrator.catalogue.emulators import choose_emulator
from infiltrator.catalogue.tuning import set_tuning
from infiltrator.config import Settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO
from infiltrator.lookup import (
    TuningEntry,
    choosable_for_title,
    family_of,
    label_titles,
    on_emulator,
    set_for_title,
    set_titles,
    tuned_targets,
    tuning_entries,
)
from infiltrator.personas import Persona, save_persona


def _db(tmp_path):
    return connect(tmp_path / "c.db")


def _shelve(conn, persona, emulator, set_name):
    save_persona(conn, Persona(persona))
    with conn:
        conn.execute(
            "INSERT INTO shelf (persona, emulator, set_name, placed_at) VALUES (?, ?, ?, ?)",
            (persona, emulator, set_name, "2026-01-01T00:00:00+00:00"),
        )


def test_set_titles_and_label_titles(tmp_path):
    conn = _db(tmp_path)
    add_game(conn, "alpha", title="Alpha Blaster")
    add_game(conn, "alphaua", emulator=FBNEO, family="alpha", title="Alpha Blaster")

    assert set_titles(conn) == {
        (DEFAULT_EMULATOR, "alpha"): "Alpha Blaster",
        (FBNEO, "alphaua"): "Alpha Blaster",
    }
    assert label_titles(conn) == {
        "alpha": "Alpha Blaster",
        "fbneo/alphaua": "Alpha Blaster",
    }


def test_set_for_title_prefers_shelved_then_parent_then_name(tmp_path):
    conn = _db(tmp_path)
    add_game(conn, "alpha", family="alpha", parent=None, title="Alpha Blaster")
    add_game(conn, "alphab", family="alpha", parent="alpha", title="Alpha Blaster")
    add_game(conn, "alphac", family="alpha", parent="alpha", title="Alpha Blaster")
    add_game(conn, "fbonly", emulator=FBNEO, title="Only On FBNeo")

    assert set_for_title(conn, "alpha blaster") == "alpha"
    assert set_for_title(conn, "Only On FBNeo") is None
    assert set_for_title(conn, "No Such Game") is None

    _shelve(conn, "tom", DEFAULT_EMULATOR, "alphac")
    assert set_for_title(conn, "Alpha Blaster") == "alphac"


def test_choosable_for_title_prefers_shelved_and_finds_chosen_fbneo_only(tmp_path):
    conn = _db(tmp_path)
    add_game(conn, "alpha", family="alpha", parent=None, title="Alpha Blaster")
    add_game(conn, "alphab", family="alpha", parent="alpha", title="Alpha Blaster")
    add_game(conn, "fbonly", emulator=FBNEO, family="fbonly", title="Only On FBNeo")

    assert choosable_for_title(conn, "alpha blaster") == (DEFAULT_EMULATOR, "alpha")
    assert choosable_for_title(conn, "Only On FBNeo") is None

    choose_emulator(conn, "fbonly", FBNEO)
    assert choosable_for_title(conn, "only on fbneo") == (FBNEO, "fbonly")

    _shelve(conn, "tom", DEFAULT_EMULATOR, "alphab")
    assert choosable_for_title(conn, "Alpha Blaster") == (DEFAULT_EMULATOR, "alphab")


def test_family_of_and_on_emulator(tmp_path):
    conn = _db(tmp_path)
    add_game(conn, "alphab", family="alpha", parent="alpha", title="Alpha Blaster")
    add_game(conn, "biosx", emulator=FBNEO, family="biosx", is_bios=1)

    assert family_of(conn, "alphab") == "alpha"
    assert on_emulator(conn, "alpha", DEFAULT_EMULATOR) is True
    assert on_emulator(conn, "alpha", FBNEO) is False
    assert on_emulator(conn, "biosx", FBNEO) is False  # BIOS sets do not count


def test_tuning_entries_combines_control_tuning_and_emulator_choices(tmp_path):
    conn = _db(tmp_path)
    add_game(conn, "alphab", family="alpha", parent="alpha", title="Alpha Blaster")
    add_game(conn, "delta", family="delta", title="Delta")
    add_game(conn, "beta", family="beta", title="Beta Force")
    set_tuning(conn, DEFAULT_EMULATOR, "alphab", "sabrina", "right stick")
    set_tuning(conn, DEFAULT_EMULATOR, "alphab", "shield", "dpad")
    set_tuning(conn, DEFAULT_EMULATOR, "delta", "sabrina", "L1/R1")
    choose_emulator(conn, "alpha", FBNEO)
    choose_emulator(conn, "beta", FBNEO)

    assert tuning_entries(conn) == [
        TuningEntry("Alpha Blaster", "alphab", FBNEO, "sabrina", "right stick"),
        TuningEntry("Alpha Blaster", "alphab", FBNEO, "shield", "dpad"),
        TuningEntry("Beta Force", "beta", FBNEO, None, None),
        TuningEntry("Delta", "delta", None, "sabrina", "L1/R1"),
    ]


def test_tuned_targets_matches_catalogue_and_falls_back_to_dat(tmp_path, synthetic_dat):
    conn = _db(tmp_path)
    settings = Settings(
        drop_dir=tmp_path / "drop",
        library_dir=tmp_path / "library",
        db_path=tmp_path / "c.db",
        dat_path=synthetic_dat,
        metadata_dir=tmp_path / "meta",
    )
    add_game(conn, "alpha", family="alpha", title="Alpha Blaster")
    set_tuning(conn, DEFAULT_EMULATOR, "alpha", "sabrina", "remap")
    choose_emulator(conn, "alpha", FBNEO)
    # Uncatalogued game (e.g. waiting on a BIOS) tuned by its MAME family
    set_tuning(conn, DEFAULT_EMULATOR, "beta", "sabrina", "remap")
    choose_emulator(conn, "beta", FBNEO)

    assert tuned_targets(settings, conn, "alpha blaster") == (
        [(DEFAULT_EMULATOR, "alpha")],
        {"alpha"},
    )
    assert tuned_targets(settings, conn, "Beta Force") == (
        [(DEFAULT_EMULATOR, "beta")],
        {"beta"},
    )
    assert tuned_targets(settings, conn, "No Such Game") == ([], set())


def test_tuned_targets_does_not_collide_non_mame_set_name_with_mame_tuning(tmp_path, synthetic_dat):
    conn = _db(tmp_path)
    settings = Settings(
        drop_dir=tmp_path / "drop",
        library_dir=tmp_path / "library",
        db_path=tmp_path / "c.db",
        dat_path=synthetic_dat,
        metadata_dir=tmp_path / "meta",
    )
    add_game(conn, "delta", family="delta", title="Delta")
    add_game(conn, "delta", emulator=FBNEO, family="fbneo:delta", title="Delta Striker")
    set_tuning(conn, DEFAULT_EMULATOR, "delta", "sabrina", "mame remap")
    set_tuning(conn, DEFAULT_EMULATOR, "fbneo:delta", "sabrina", "fbneo remap")
    choose_emulator(conn, "fbneo:delta", FBNEO)

    assert tuned_targets(settings, conn, "Delta Striker") == (
        [(DEFAULT_EMULATOR, "fbneo:delta")],
        {"fbneo:delta"},
    )
    assert tuned_targets(settings, conn, "fbneo:delta") == (
        [(DEFAULT_EMULATOR, "fbneo:delta")],
        {"fbneo:delta"},
    )
    assert tuned_targets(settings, conn, "Delta") == (
        [(DEFAULT_EMULATOR, "delta")],
        set(),
    )
