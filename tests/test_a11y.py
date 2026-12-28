"""Curated accessibility tags, DAT derivation, persona filtering, and CLI commands."""

import pytest
from conftest import chips_for, make_zip
from test_personas import add_game
from typer.testing import CliRunner

from infiltrator import cli
from infiltrator.catalogue import connect
from infiltrator.catalogue.a11y import (
    A11Y_TAGS,
    a11y_overrides,
    dat_a11y_tags,
    delete_a11y_tag,
    effective_a11y_tags,
    list_a11y_tags,
    normalize_tag,
    set_a11y_tag,
)
from infiltrator.config import load_settings
from infiltrator.personas import (
    GAMEPAD,
    LIGHT_GUN,
    SPINNERS,
    Persona,
    eligible,
    load_persona,
    save_persona,
)

runner = CliRunner()


def run(*args, input=None):
    return runner.invoke(cli.app, list(args), input=input)


def names(rows):
    return sorted(r["set_name"] for r in rows)


# --- Catalogue & derivation unit tests ---


def test_normalize_tag_accepts_hyphens_and_rejects_unknown():
    assert normalize_tag("one-handed") == "one_handed"
    assert normalize_tag("  Stick_Only ") == "stick_only"
    with pytest.raises(ValueError, match="Unknown accessibility tag"):
        normalize_tag("telepathy")


def test_dat_and_curated_overrides_compose(tmp_path):
    conn = connect(tmp_path / "c.db")
    add_game(conn, "maze", control="joy4way", buttons=0, a11y_one_button=1, a11y_stick_only=1)
    add_game(conn, "quiz", control="only_buttons", buttons=4, a11y_one_button=0, a11y_stick_only=0)
    add_game(conn, "masher", control="joy8way", buttons=1, a11y_one_button=1, a11y_stick_only=0)

    rows = {r["set_name"]: r for r in conn.execute("SELECT * FROM games").fetchall()}
    assert dat_a11y_tags(rows["maze"]) == frozenset({"one_handed", "stick_only"})
    assert dat_a11y_tags(rows["quiz"]) == frozenset({"button_only"})
    assert dat_a11y_tags(rows["masher"]) == frozenset({"one_handed"})

    # Curator adds no_rapid_input + one_handed to quiz, and denies one_handed on masher.
    set_a11y_tag(conn, "quiz", "one_handed", allowed=True, note="turn-based quiz")
    set_a11y_tag(conn, "quiz", "no_rapid_input", allowed=True)
    set_a11y_tag(conn, "masher", "one_handed", allowed=False, note="requires frantic mashing")

    overrides = a11y_overrides(conn)
    assert effective_a11y_tags(rows["quiz"], overrides) == frozenset(
        {"button_only", "one_handed", "no_rapid_input"}
    )
    assert effective_a11y_tags(rows["masher"], overrides) == frozenset()


def test_persona_filters_on_curated_tags_and_overrides(tmp_path):
    conn = connect(tmp_path / "c.db")
    add_game(
        conn,
        "pacman",
        title="Pac-Man",
        control="joy4way",
        buttons=0,
        a11y_one_button=1,
        a11y_stick_only=1,
    )
    add_game(
        conn,
        "masher",
        title="Button Masher",
        control="joy8way",
        buttons=1,
        a11y_one_button=1,
        a11y_stick_only=0,
    )
    add_game(
        conn,
        "quiz",
        title="Trivia",
        control="only_buttons",
        buttons=4,
        a11y_one_button=0,
        a11y_stick_only=0,
    )

    # Before curation: one_handed gets pacman+masher; stick_only gets pacman; button_only gets quiz.
    assert names(eligible(conn, Persona("p", one_handed=True))) == ["masher", "pacman"]
    assert names(eligible(conn, Persona("p", a11y_tags=frozenset({"stick_only"})))) == ["pacman"]
    assert names(eligible(conn, Persona("p", a11y_tags=frozenset({"button_only"})))) == ["quiz"]

    # Curate: deny one_handed on masher, grant one_handed + no_rapid_input on quiz and pacman
    set_a11y_tag(conn, "masher", "one_handed", allowed=False)
    set_a11y_tag(conn, "quiz", "one_handed", allowed=True)
    set_a11y_tag(conn, "quiz", "no_rapid_input", allowed=True)
    set_a11y_tag(conn, "pacman", "no_rapid_input", allowed=True)

    assert names(eligible(conn, Persona("p", one_handed=True))) == ["pacman", "quiz"]
    # Must-haves never override accessibility tags
    assert names(
        eligible(
            conn,
            Persona(
                "p",
                one_handed=True,
                a11y_tags=frozenset({"no_rapid_input"}),
                must_haves=("Button Masher",),
            ),
        )
    ) == ["pacman", "quiz"]
    assert names(
        eligible(conn, Persona("p", a11y_tags=frozenset({"button_only", "no_rapid_input"})))
    ) == ["quiz"]


def test_persona_a11y_tags_round_trip_and_backward_compat(tmp_path):
    conn = connect(tmp_path / "c.db")
    p = Persona("alex", a11y_tags=frozenset({"stick_only", "no_flashing"}))
    save_persona(conn, p)
    assert load_persona(conn, "alex") == p

    # Legacy persona JSON without a11y_tags still loads with empty frozenset.
    with conn:
        conn.execute(
            "INSERT INTO personas (name, data) VALUES (?, ?)",
            (
                "legacy",
                '{"language": "English", "mature_ok": false, "players": "any", '
                '"controls": ["joy4way"], "one_handed": false}',
            ),
        )
    legacy = load_persona(conn, "legacy")
    assert legacy.a11y_tags == frozenset()
    assert legacy.controls == frozenset({"joy4way"})


def test_legacy_gamepad_personas_normalize_to_include_only_buttons(tmp_path):
    import json

    conn = connect(tmp_path / "c.db")
    legacy_gamepad = sorted(GAMEPAD - {"only_buttons"})
    cases = {
        "pad": (legacy_gamepad, GAMEPAD),
        "pad_spinners": (sorted(set(legacy_gamepad) | SPINNERS), GAMEPAD | SPINNERS),
        "pad_all": (
            sorted(set(legacy_gamepad) | SPINNERS | LIGHT_GUN),
            GAMEPAD | SPINNERS | LIGHT_GUN,
        ),
        "spinners_only": (sorted(SPINNERS), SPINNERS),
    }
    with conn:
        for name, (saved_controls, _expected) in cases.items():
            conn.execute(
                "INSERT INTO personas (name, data) VALUES (?, ?)",
                (
                    name,
                    json.dumps(
                        {
                            "language": "English",
                            "mature_ok": True,
                            "players": "any",
                            "controls": saved_controls,
                            "one_handed": False,
                        }
                    ),
                ),
            )

    for name, (_saved_controls, expected) in cases.items():
        assert load_persona(conn, name).controls == expected

    add_game(conn, "quiz", control="only_buttons", buttons=4, a11y_one_button=0, a11y_stick_only=0)
    assert names(eligible(conn, load_persona(conn, "pad"))) == ["quiz"]
    assert names(eligible(conn, load_persona(conn, "spinners_only"))) == []


def test_a11y_tags_survive_game_deletion_and_can_be_deleted(tmp_path):
    conn = connect(tmp_path / "c.db")
    set_a11y_tag(conn, "alpha", "no_flashing", note="calm palette")
    set_a11y_tag(conn, "alpha", "no_audio_needed")
    assert len(list_a11y_tags(conn, family="alpha")) == 2
    assert len(list_a11y_tags(conn, tag="no_flashing")) == 1
    assert delete_a11y_tag(conn, "alpha", "no_flashing") == 1
    assert [r["tag"] for r in list_a11y_tags(conn, family="alpha")] == ["no_audio_needed"]
    assert delete_a11y_tag(conn, "alpha") == 1
    assert list_a11y_tags(conn) == []


# --- CLI tests ---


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
    (meta / "languages.ini").write_text("[English]\nalpha\ndelta\n")
    make_zip(drop / "alpha.zip", chips_for("alpha"))
    make_zip(drop / "delta.zip", chips_for("delta"))
    assert run("sieve").exit_code == 0
    return drop


def test_cli_a11y_commands_and_persona_edit(cli_home):
    # List known tags
    tags_res = run("a11y", "tags")
    assert tags_res.exit_code == 0
    for tag in A11Y_TAGS:
        assert tag in tags_res.output

    # Empty list
    assert "No curated accessibility tags." in run("a11y", "list").output

    # Set yes and no tags
    r1 = run(
        "a11y",
        "set",
        "Alpha Blaster",
        "--tag",
        "no-flashing",
        "--note",
        "steady background",
    )
    assert r1.exit_code == 0, r1.output
    r2 = run("a11y", "set", "Delta", "--tag", "one_handed", "--no", "--note", "needs two hands")
    assert r2.exit_code == 0, r2.output

    # Unknown tag fails cleanly
    bad_tag = run("a11y", "set", "Delta", "--tag", "bogus")
    assert bad_tag.exit_code == 1
    assert "Unknown accessibility tag" in bad_tag.output

    # List all, filtered by game, filtered by tag, and verbose
    listed = run("a11y", "list", "-v")
    assert listed.exit_code == 0, listed.output
    assert "Alpha Blaster [alpha]: no_flashing (yes) — steady background" in listed.output
    assert "Delta [delta]: one_handed (no) — needs two hands" in listed.output

    only_alpha = run("a11y", "list", "--game", "Alpha Blaster")
    assert "Alpha Blaster" in only_alpha.output and "Delta" not in only_alpha.output

    # Configure persona with --a11y and verify shelf build respects curated tags!
    assert run("persona", "add", "alex", input="\n\n\n\n\n\n").exit_code == 0
    edit = run("persona", "edit", "alex", "--a11y", "no-flashing,stick_only")
    assert edit.exit_code == 0, edit.output
    shown = run("persona", "show", "alex")
    assert "Accessibility: no_flashing, stick_only" in shown.output

    built = run("shelf", "build", "alex")
    assert built.exit_code == 0, built.output
    assert "Alpha Blaster" in built.output
    assert "Delta" not in built.output

    # Clearing --a11y works
    clear = run("persona", "edit", "alex", "--a11y", "none")
    assert clear.exit_code == 0, clear.output
    assert "Accessibility:" not in run("persona", "show", "alex").output
    assert load_persona(connect(load_settings().db_path), "alex").a11y_tags == frozenset()

    # Remove curated tag
    rm = run("a11y", "rm", "Delta", "--tag", "one_handed")
    assert rm.exit_code == 0, rm.output
    assert "Delta" not in run("a11y", "list").output


def test_cli_legacy_gamepad_persona_show_edit_and_button_only(cli_home):
    import json

    conn = connect(load_settings().db_path)
    legacy_gamepad = sorted(GAMEPAD - {"only_buttons"})
    with conn:
        conn.execute(
            "INSERT INTO personas (name, data) VALUES (?, ?)",
            (
                "oldtom",
                json.dumps(
                    {
                        "language": "English",
                        "mature_ok": True,
                        "players": "any",
                        "controls": legacy_gamepad,
                        "one_handed": False,
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO personas (name, data) VALUES (?, ?)",
            (
                "oldspin",
                json.dumps(
                    {
                        "language": "English",
                        "mature_ok": True,
                        "players": "any",
                        "controls": sorted(set(legacy_gamepad) | SPINNERS),
                        "one_handed": False,
                    }
                ),
            ),
        )
    add_game(
        conn,
        "quiz",
        title="Quiz Show",
        control="only_buttons",
        buttons=4,
        a11y_one_button=0,
        a11y_stick_only=0,
    )

    # persona show displays friendly names instead of raw DAT control names
    assert "Controls: gamepad\n" in run("persona", "show", "oldtom").output
    assert "Controls: gamepad, spinners\n" in run("persona", "show", "oldspin").output

    # Interactive persona edit keeping defaults upgrades saved controls in personas.data
    inter = run("persona", "edit", "oldtom", input="\n\n\n\n\n\n")
    assert inter.exit_code == 0, inter.output
    raw = json.loads(
        conn.execute("SELECT data FROM personas WHERE name = 'oldtom'").fetchone()["data"]
    )
    assert "only_buttons" in raw["controls"]

    # Enabling --a11y button_only on a pre-existing gamepad persona shelves only_buttons games
    edit = run("persona", "edit", "oldspin", "--a11y", "button_only")
    assert edit.exit_code == 0, edit.output
    built = run("shelf", "build", "oldspin")
    assert built.exit_code == 0, built.output
    assert built.output.splitlines() == ["Quiz Show"]
