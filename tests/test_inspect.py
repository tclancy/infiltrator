"""Tests for issue #27: status, persona show/edit/rm, shelf drops, tune list/rm."""

import pytest
from conftest import chips_for, fbneo_chips_for, label_bytes, make_zip
from test_personas import add_game
from test_romm import FakeRomm
from typer.testing import CliRunner

from infiltrator import cli
from infiltrator.catalogue import connect
from infiltrator.catalogue.emulators import (
    choose_emulator,
    emulator_choices,
    remove_emulator_choice,
)
from infiltrator.catalogue.games import library_counts
from infiltrator.catalogue.tuning import delete_tuning, list_tuning, set_tuning
from infiltrator.catalogue.tv import set_tv_persona
from infiltrator.config import load_settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO
from infiltrator.personas import (
    GAMEPAD,
    LIGHT_GUN,
    SPINNERS,
    Persona,
    PersonaOnTv,
    delete_persona,
    load_persona,
    save_persona,
)
from infiltrator.romm import RommClient
from infiltrator.shelf import add, build_shelf, drop, dropped_games
from infiltrator.sizes import MB

runner = CliRunner()
COLLECTION = "On the shelf"
MAME_PLATFORM, FBNEO_PLATFORM = 1, 2


def run(*args, input=None):
    return runner.invoke(cli.app, list(args), input=input)


def catalogue():
    return connect(load_settings().db_path)


def choices():
    rows = catalogue().execute("SELECT family, emulator FROM game_emulators ORDER BY family")
    return [tuple(r) for r in rows]


def tunings():
    rows = catalogue().execute("SELECT emulator, set_name, device, settings FROM control_tuning")
    return sorted(tuple(r) for r in rows)


def on_tv(shelf):
    return sorted(p.stem for p in shelf.iterdir())


def tv_shelf(fake, collection=COLLECTION):
    slugs = {p["id"]: p["fs_slug"] for p in fake.platforms}
    by_id = {
        r["id"]: (slugs[r["platform_id"]], r["fs_name"].removesuffix(".zip")) for r in fake.roms
    }
    return sorted(by_id[i] for i in fake.members(collection))


def stock_drop(drop_dir, *names):
    for name in names:
        make_zip(drop_dir / f"{name}.zip", chips_for(name))
    assert run("sieve").exit_code == 0


def tune(title, *extra, settings="remap"):
    return run("tune", "set", title, "--device", "sabrina", "--settings", settings, *extra)


def flat_library(drop_dir, *names):
    library = drop_dir.parent / "library"
    for name in names:
        make_zip(library / f"{name}.zip", chips_for(name))


def _measure(set_name: str, megabytes: float) -> None:
    conn = catalogue()
    with conn:
        conn.execute(
            "UPDATE games SET size_bytes = ? WHERE set_name = ?",
            (round(megabytes * MB), set_name),
        )


@pytest.fixture
def home(tmp_path, synthetic_dat, monkeypatch):
    drop_dir, library = tmp_path / "drop", tmp_path / "library"
    drop_dir.mkdir()
    for key, value in {
        "INFILTRATOR_DROP_DIR": str(drop_dir),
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
    return drop_dir


@pytest.fixture
def tv(home, tmp_path, monkeypatch):
    shelf, bios = tmp_path / "roms" / "arcade", tmp_path / "bios" / "arcade"
    shelf.mkdir(parents=True)
    bios.mkdir(parents=True)
    for key, value in {
        "SHELF_DIR": str(shelf),
        "BIOS_DIR": str(bios),
        "ROMM_URL": "http://romm:8080",
        "ROMM_TOKEN": "rmm_t",
    }.items():
        monkeypatch.setenv(f"INFILTRATOR_{key}", value)
    fake = FakeRomm(
        platforms=[{"id": MAME_PLATFORM, "fs_slug": "arcade"}],
        folders={MAME_PLATFORM: shelf},
    )

    def client(settings):
        return RommClient(settings.romm_url, settings.romm_token, request=fake, sleep=lambda s: 0)

    monkeypatch.setattr("infiltrator.tv.romm_client", client)
    return shelf, fake


@pytest.fixture
def fbneo_home(home, disagreeing_fbneo_dat, fbneo_optional_json, monkeypatch):
    monkeypatch.setenv("INFILTRATOR_FBNEO_DAT_PATH", str(disagreeing_fbneo_dat))
    monkeypatch.setenv("INFILTRATOR_FBNEO_OPTIONAL_PATH", str(fbneo_optional_json))
    return home


@pytest.fixture
def fbneo_tv(fbneo_home, tv, tmp_path, monkeypatch):
    mame_shelf, fake = tv
    folders = tmp_path / "roms" / "fbneo", tmp_path / "bios" / "fbneo"
    for folder in folders:
        folder.mkdir(parents=True)
    monkeypatch.setenv("INFILTRATOR_FBNEO_SHELF_DIR", str(folders[0]))
    monkeypatch.setenv("INFILTRATOR_FBNEO_BIOS_DIR", str(folders[1]))
    fake.platforms.append({"id": FBNEO_PLATFORM, "fs_slug": "fbneo"})
    fake.folders[FBNEO_PLATFORM] = folders[0]
    stock_drop(fbneo_home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    assert run("play", "tom").exit_code == 0
    return mame_shelf, folders[0], fake


@pytest.fixture
def fbneo_only_tv(fbneo_home, tv, tmp_path, monkeypatch):
    mame_shelf, fake = tv
    folders = tmp_path / "roms" / "fbneo", tmp_path / "bios" / "fbneo"
    for folder in folders:
        folder.mkdir(parents=True)
    monkeypatch.setenv("INFILTRATOR_FBNEO_SHELF_DIR", str(folders[0]))
    monkeypatch.setenv("INFILTRATOR_FBNEO_BIOS_DIR", str(folders[1]))
    fake.platforms.append({"id": FBNEO_PLATFORM, "fs_slug": "fbneo"})
    fake.folders[FBNEO_PLATFORM] = folders[0]
    stock_drop(fbneo_home, "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    assert run("play", "tom").exit_code == 0
    held = make_zip(fbneo_home / "world.zip", fbneo_chips_for("alpha"))
    assert run("sieve").output == "Nothing new.\n" and held.exists()
    return mame_shelf, folders[0], held, fake


@pytest.fixture
def collection_tv(home, tmp_path, monkeypatch):
    shelf, bios = tmp_path / "roms" / "mame", tmp_path / "bios" / "mame"
    shelf.mkdir(parents=True)
    bios.mkdir(parents=True)
    for key, value in {
        "SHELF_DIR": str(shelf),
        "BIOS_DIR": str(bios),
        "ROMM_URL": "http://romm:8080",
        "ROMM_TOKEN": "rmm_t",
        "ROMM_COLLECTION": COLLECTION,
    }.items():
        monkeypatch.setenv(f"INFILTRATOR_{key}", value)
    fake = FakeRomm(platforms=[{"id": MAME_PLATFORM, "fs_slug": "mame"}], folders={1: shelf})

    def client(settings):
        return RommClient(settings.romm_url, settings.romm_token, request=fake, sleep=lambda s: 0)

    monkeypatch.setattr("infiltrator.tv.romm_client", client)
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    return shelf, fake


# --- Domain helper unit tests ---


def test_library_counts_orders_mame_first_and_splits_bios(tmp_path):
    conn = connect(tmp_path / "c.db")
    add_game(conn, "fbonly", emulator=FBNEO)
    add_game(conn, "alpha")
    add_game(conn, "delta")
    add_game(conn, "biosx", is_bios=1)
    assert list(library_counts(conn).items()) == [
        (DEFAULT_EMULATOR, (2, 1)),
        (FBNEO, (1, 0)),
    ]


def test_delete_persona_cleans_all_persona_tables_and_refuses_tv_persona(tmp_path):
    conn = connect(tmp_path / "c.db")
    tom = Persona("tom", must_haves=("Alpha Blaster",))
    kids = Persona("kids", must_haves=("Delta",))
    save_persona(conn, tom)
    save_persona(conn, kids)
    add_game(conn, "alpha", title="Alpha Blaster")
    add_game(conn, "delta", title="Delta")
    add_game(conn, "beta", title="Beta Force")
    build_shelf(conn, tom, 6)
    build_shelf(conn, kids, 6)
    drop(conn, tom, "Alpha Blaster")
    drop(conn, kids, "Delta")
    set_tv_persona(conn, "tom")

    def owners(table: str, col: str = "persona") -> set[str]:
        return {r[col] for r in conn.execute(f"SELECT {col} FROM {table}").fetchall()}

    for table, col in [
        ("personas", "name"),
        ("must_haves", "persona"),
        ("shelf", "persona"),
        ("shelf_drops", "persona"),
        ("shelf_history", "persona"),
    ]:
        assert owners(table, col) == {"tom", "kids"}, table

    with pytest.raises(PersonaOnTv):
        delete_persona(conn, "tom")
    assert load_persona(conn, "tom") == tom

    with pytest.raises(KeyError):
        delete_persona(conn, "nobody")

    delete_persona(conn, "kids")
    assert [r["name"] for r in conn.execute("SELECT name FROM personas").fetchall()] == ["tom"]
    assert [r["persona"] for r in conn.execute("SELECT persona FROM must_haves").fetchall()] == [
        "tom"
    ]
    assert [r["persona"] for r in conn.execute("SELECT persona FROM shelf_drops").fetchall()] == [
        "tom"
    ]
    assert owners("shelf") == {"tom"}
    assert owners("shelf_history") == {"tom"}


def test_dropped_games_resolves_titles_and_falls_back_to_family(tmp_path):
    conn = connect(tmp_path / "c.db")
    tom = Persona("tom")
    save_persona(conn, tom)
    add_game(conn, "alpha", title="Alpha Blaster")
    add_game(conn, "delta", title="Delta")
    drop(conn, tom, "Delta")
    drop(conn, tom, "Alpha Blaster")
    with conn:
        conn.execute("DELETE FROM games WHERE set_name = 'delta'")
    items = dropped_games(conn, tom)
    assert [(d.family, d.title) for d in items] == [("alpha", "Alpha Blaster"), ("delta", "delta")]


def test_dropped_games_uses_persona_eligible_clone_title_for_round_trip(tmp_path):
    conn = connect(tmp_path / "c.db")
    tom = Persona("tom", language="English")
    save_persona(conn, tom)
    add_game(conn, "puckman", family="puckman", parent=None, title="PuckMan", language="Japanese")
    add_game(
        conn, "pacman", family="puckman", parent="puckman", title="Pac-Man", language="English"
    )

    assert drop(conn, tom, "Pac-Man") == "Pac-Man"
    items = dropped_games(conn, tom)
    assert [(d.family, d.title) for d in items] == [("puckman", "Pac-Man")]

    out, incoming = add(conn, tom, items[0].title, 6)
    assert out == [] and incoming == ["pacman"]
    assert dropped_games(conn, tom) == []


def test_tuning_and_emulator_helpers(tmp_path):
    conn = connect(tmp_path / "c.db")
    set_tuning(conn, DEFAULT_EMULATOR, "alpha", "sabrina", "remap1")
    set_tuning(conn, DEFAULT_EMULATOR, "alpha", "shield", "remap2")
    choose_emulator(conn, "alpha", FBNEO)
    assert len(list_tuning(conn)) == 2
    assert emulator_choices(conn) == {"alpha": FBNEO}

    assert delete_tuning(conn, DEFAULT_EMULATOR, "alpha", device="shield") == 1
    assert delete_tuning(conn, DEFAULT_EMULATOR, "alpha", device="shield") == 0
    assert [r["device"] for r in list_tuning(conn)] == ["sabrina"]
    assert delete_tuning(conn, DEFAULT_EMULATOR, "alpha") == 1
    assert list_tuning(conn) == []

    assert remove_emulator_choice(conn, "alpha") is True
    assert remove_emulator_choice(conn, "alpha") is False
    assert emulator_choices(conn) == {}


# --- infiltrator status ---


def test_status_on_empty_setup(home):
    result = run("status")
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "TV: none",
        "Demo: off",
        "RomM: not configured",
        "Library: empty",
        "Shelves: none",
    ]


def test_status_shows_tv_library_counts_and_shelf_budgets(home, tv):
    stock_drop(home, "alpha", "delta", "biosx", "beta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")
    run("shelf", "build", "kids")
    run("play", "tom")
    _measure("alpha", 4.0)
    _measure("delta", 1.0)
    _measure("beta", 2.0)
    _measure("biosx", 8.0)

    result = run("status")
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == "TV: tom"
    assert lines[1] == "Demo: off"
    assert lines[2] == f"RomM: synced (collection: {COLLECTION})"
    assert "mame2003-plus  3 games (1 BIOS)" in result.output
    tom_line = next(line for line in lines if "tom (on TV)" in line)
    kids_line = next(line for line in lines if "kids" in line)
    assert lines.index(tom_line) < lines.index(kids_line)
    assert "3/6 games" in tom_line and "15 MB of 250 MB" in tom_line
    assert "3/6 games" in kids_line and "15 MB of 250 MB" in kids_line


def test_status_shows_demo_mode_active_and_since_when(home, tv):
    stock_drop(home, "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    assert run("play", "tom", "--new").exit_code == 0

    result = run("status")
    assert result.exit_code == 0, result.output
    demo_line = next(line for line in result.output.splitlines() if line.startswith("Demo:"))
    assert demo_line.startswith("Demo: active since ") and demo_line.endswith(" UTC")

    assert run("play", "tom").exit_code == 0
    assert "Demo: off" in run("status").output


def test_status_shows_romm_pending_when_stuck_and_collection_name(collection_tv):
    _folder, fake = collection_tv
    fake.forbid = {"/api/collections"}
    assert run("play", "tom").exit_code == 0
    assert f"RomM: pending (collection: {COLLECTION})" in run("status").output

    fake.forbid = set()
    assert run("sieve").exit_code == 0
    assert f"RomM: synced (collection: {COLLECTION})" in run("status").output


def test_status_shows_counts_per_emulator(fbneo_tv):
    tune("Alpha Blaster", "--emulator", "fbneo")
    result = run("status")
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    mame_line = next(line for line in lines if "mame2003-plus" in line)
    fbneo_line = next(line for line in lines if "fbneo" in line)
    assert lines.index(mame_line) < lines.index(fbneo_line)
    assert "2 games" in mame_line
    assert "1 game" in fbneo_line and "1 games" not in fbneo_line


def test_status_is_read_only_on_a_flat_library(home):
    flat_library(home, "alpha")
    result = run("status")
    assert result.exit_code == 0, result.output
    assert (home.parent / "library" / "alpha.zip").exists()
    assert not (home.parent / "library" / DEFAULT_EMULATOR).exists()


# --- infiltrator persona show / edit / rm ---


def test_persona_show_displays_saved_settings(home):
    run("persona", "add", "tom", input="any\ny\ntogether\n2\ny\nAlpha Blaster, Delta\n")
    result = run("persona", "show", "tom")
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Name: tom",
        "Language: any",
        "Mature: no",
        "Players: together",
        "Controls: gamepad, spinners",
        "One-handed: yes",
        "Must-haves: Alpha Blaster, Delta",
    ]


def test_persona_show_defaults_and_unknown(home):
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("persona", "show", "tom")
    assert result.exit_code == 0, result.output
    assert "Language: English" in result.output
    assert "Mature: yes" in result.output
    assert "Controls: gamepad" in result.output
    assert "Must-haves: none" in result.output

    save_persona(catalogue(), Persona("dial_only", controls=SPINNERS))
    custom = run("persona", "show", "dial_only")
    assert custom.exit_code == 0, custom.output
    assert "Controls: dial, paddle, trackball" in custom.output

    missing = run("persona", "show", "nobody")
    assert missing.exit_code == 1
    assert "persona add nobody" in missing.output


def test_persona_edit_interactive_keeps_defaults_and_updates_answers(home):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="Japanese\ny\nsolo\n2\ny\nAlpha Blaster\n")
    run("shelf", "build", "tom")
    # Hit Enter on everything except mature (n -> mature_ok=True) and favourites ('none' -> clear)
    result = run("persona", "edit", "tom", input="\nn\n\n\n\nnone\n")
    assert result.exit_code == 0, result.output
    assert result.output.strip().endswith("Saved tom.")
    updated = load_persona(catalogue(), "tom")
    assert updated == Persona(
        name="tom",
        language="Japanese",
        mature_ok=True,
        players="solo",
        controls=GAMEPAD | SPINNERS,
        one_handed=True,
        must_haves=(),
    )


def test_persona_edit_with_flags_updates_only_named_fields_and_keeps_shelf(home):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\nAlpha Blaster\n")
    run("shelf", "build", "tom")

    result = run(
        "persona",
        "edit",
        "tom",
        "--language",
        "any",
        "--no-mature",
        "--players",
        "together",
        "--controls",
        "lightgun",
        "--one-handed",
    )
    assert result.exit_code == 0, result.output
    assert result.output == "Saved tom.\n"
    updated = load_persona(catalogue(), "tom")
    assert updated == Persona(
        name="tom",
        language=None,
        mature_ok=False,
        players="together",
        controls=GAMEPAD | SPINNERS | LIGHT_GUN,
        one_handed=True,
        must_haves=("Alpha Blaster",),
    )
    # Editing a persona does not wipe its current shelf
    assert run("shelf", "show", "tom").output.splitlines() == ["Alpha Blaster", "Delta"]

    assert run("persona", "edit", "tom", "--must-haves", "").exit_code == 0
    assert load_persona(catalogue(), "tom").must_haves == ()


def test_persona_edit_unknown_persona_fails(home):
    result = run("persona", "edit", "nobody", "--language", "any")
    assert result.exit_code == 1
    assert "persona add nobody" in result.output


def test_persona_rm_removes_persona_and_refuses_active_tv_persona(home, tv):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\nAlpha Blaster\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")
    run("play", "tom")
    run("shelf", "drop", "kids", "Delta")

    refused = run("persona", "rm", "tom")
    assert refused.exit_code == 1
    assert "on the TV" in refused.output
    assert "tom" in run("persona", "list").output.splitlines()

    removed = run("persona", "rm", "kids")
    assert removed.exit_code == 0, removed.output
    assert removed.output == "Removed kids.\n"
    assert run("persona", "list").output.splitlines() == ["tom"]
    assert catalogue().execute("SELECT * FROM shelf_drops WHERE persona = 'kids'").fetchall() == []

    # Switching TV away lets tom be removed too
    run("persona", "add", "party", input="\n\n\n\n\n\n")
    run("play", "party")
    assert run("persona", "rm", "tom").exit_code == 0
    assert run("persona", "list").output.splitlines() == ["party"]


def test_persona_rm_unknown_persona_fails(home):
    result = run("persona", "rm", "nobody")
    assert result.exit_code == 1
    assert "persona add nobody" in result.output


# --- infiltrator shelf drops ---


def test_shelf_drops_lists_dropped_games_and_clears_on_add(home):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")

    assert run("shelf", "drops", "tom").output == "No dropped games.\n"

    run("shelf", "drop", "tom", "Delta")
    run("shelf", "drop", "tom", "Alpha Blaster")

    plain = run("shelf", "drops", "tom")
    assert plain.exit_code == 0, plain.output
    lines = plain.output.splitlines()
    assert len(lines) == 2
    assert lines[0].endswith("  Alpha Blaster") and "[alpha]" not in lines[0]
    assert lines[1].endswith("  Delta")

    verbose = run("shelf", "drops", "tom", "-v")
    assert verbose.exit_code == 0
    assert "[alpha]" in verbose.output and "[delta]" in verbose.output

    # Separate per persona
    assert run("shelf", "drops", "kids").output == "No dropped games.\n"

    # Adding back removes from drops
    run("shelf", "add", "tom", "Alpha Blaster")
    after = run("shelf", "drops", "tom").output.splitlines()
    assert len(after) == 1 and after[0].endswith("  Delta")


def test_shelf_drops_unknown_persona_fails(home):
    result = run("shelf", "drops", "nobody")
    assert result.exit_code == 1
    assert "persona add nobody" in result.output


def test_shelf_drops_shows_eligible_clone_title_that_shelf_add_accepts(home):
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    conn = catalogue()
    add_game(conn, "puckman", family="puckman", parent=None, title="PuckMan", language="Japanese")
    add_game(
        conn, "pacman", family="puckman", parent="puckman", title="Pac-Man", language="English"
    )

    assert run("shelf", "drop", "tom", "Pac-Man").exit_code == 0
    drops = run("shelf", "drops", "tom")
    assert drops.exit_code == 0, drops.output
    listed_title = drops.output.strip().split("  ", 1)[1]
    assert listed_title == "Pac-Man"

    restored = run("shelf", "add", "tom", listed_title)
    assert restored.exit_code == 0, restored.output
    assert "In: Pac-Man" in restored.output
    assert run("shelf", "drops", "tom").output == "No dropped games.\n"


# --- infiltrator tune list / rm ---


def test_tune_list_when_empty(home):
    result = run("tune", "list")
    assert result.exit_code == 0, result.output
    assert result.output == "No tuned games.\n"


def test_tune_list_shows_tunings_fbneo_switches_and_verbose_sets(fbneo_home):
    stock_drop(fbneo_home, "alphab", "delta", "biosx", "beta")
    # Remove parent alpha so Alpha Blaster is tuned via its clone alphab while game_emulators uses
    # family 'alpha'
    (fbneo_home.parent / "library" / DEFAULT_EMULATOR / "alpha.zip").unlink()
    assert run("rescan").exit_code == 0
    assert tune("Delta", settings="L1/R1 rotate").exit_code == 0
    assert tune("Alpha Blaster", "--emulator", "fbneo", settings="right stick").exit_code == 0
    assert (
        run("tune", "set", "Alpha Blaster", "--device", "shield", "--settings", "dpad").exit_code
        == 0
    )
    choose_emulator(catalogue(), "beta", FBNEO)  # switched with no control_tuning row

    plain = run("tune", "list")
    assert plain.exit_code == 0, plain.output
    assert plain.output.splitlines() == [
        "Alpha Blaster (fbneo) on sabrina: right stick",
        "Alpha Blaster (fbneo) on shield: dpad",
        "Beta Force (fbneo)",
        "Delta on sabrina: L1/R1 rotate",
    ]

    verbose = run("tune", "list", "-v")
    assert verbose.exit_code == 0, verbose.output
    assert verbose.output.splitlines() == [
        "Alpha Blaster [alphab] (fbneo) on sabrina: right stick",
        "Alpha Blaster [alphab] (fbneo) on shield: dpad",
        "Beta Force [beta] (fbneo)",
        "Delta [delta] on sabrina: L1/R1 rotate",
    ]


def test_tune_rm_with_and_without_device(fbneo_home):
    stock_drop(fbneo_home, "alpha", "delta")
    tune("Alpha Blaster", "--emulator", "fbneo", settings="right stick")
    run("tune", "set", "Alpha Blaster", "--device", "shield", "--settings", "dpad")
    tune("Delta", settings="remap")

    # Removing one device keeps the other device and the emulator choice
    res_dev = run("tune", "rm", "alpha blaster", "--device", "shield")
    assert res_dev.exit_code == 0, res_dev.output
    assert res_dev.output == "Removed.\n"
    assert choices() == [("alpha", "fbneo")]
    assert [(s, d) for _e, s, d, _st in tunings()] == [
        ("alpha", "sabrina"),
        ("delta", "sabrina"),
    ]

    # Removing a device that isn't tuned fails
    missing_dev = run("tune", "rm", "Alpha Blaster", "--device", "shield")
    assert missing_dev.exit_code == 1
    assert "No tuning" in missing_dev.output

    # Removing without --device clears all remaining tunings AND the emulator choice
    res_all = run("tune", "rm", "Alpha Blaster")
    assert res_all.exit_code == 0, res_all.output
    assert choices() == []
    assert [(s, d) for _e, s, d, _st in tunings()] == [("delta", "sabrina")]

    # Unknown / already-removed game fails cleanly
    missing = run("tune", "rm", "Alpha Blaster")
    assert missing.exit_code == 1
    assert "No tuning" in missing.output


def test_tune_rm_of_fbneo_game_switches_tv_back_to_mame(fbneo_tv):
    mame_tv, fbneo_folder, fake = fbneo_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    assert on_tv(mame_tv) == ["delta"] and on_tv(fbneo_folder) == ["alphaua"]
    assert tv_shelf(fake) == [("arcade", "delta"), ("fbneo", "alphaua")]

    result = run("tune", "rm", "Alpha Blaster")
    assert result.exit_code == 0, result.output
    assert result.output == "Removed.\n"
    assert choices() == [] and tunings() == []
    assert on_tv(mame_tv) == ["alpha", "delta"] and on_tv(fbneo_folder) == []
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]


def test_tune_rm_of_fbneo_only_game_removes_it_from_tv_without_touching_drop(fbneo_only_tv):
    mame_tv, fbneo_folder, held, fake = fbneo_only_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    assert on_tv(fbneo_folder) == ["alpha"]
    assert tv_shelf(fake) == [("arcade", "delta"), ("fbneo", "alpha")]
    left_in_drop = make_zip(held.parent / "extra.zip", chips_for("beta"))

    result = run("tune", "rm", "Alpha Blaster")
    assert result.exit_code == 0, result.output
    assert result.output == "Removed.\n"
    assert on_tv(fbneo_folder) == [] and on_tv(mame_tv) == ["delta"]
    assert tv_shelf(fake) == [("arcade", "delta")]
    assert run("shelf", "show", "tom").output.splitlines() == ["Delta"]
    assert left_in_drop.exists()  # drop folder untouched


def test_tune_rm_works_for_game_waiting_on_bios(fbneo_only_tv):
    _mame_tv, _fbneo_folder, held, _fake = fbneo_only_tv
    make_zip(held.parent / "beta-fb.zip", {"fb-b1.bin": label_bytes("b1")})
    tune("Beta Force", "--emulator", "fbneo")
    # Not in `games` table yet, so tune list shows family name and tune rm accepts title or family
    assert "beta (fbneo) on sabrina: remap" in run("tune", "list").output
    result = run("tune", "rm", "Beta Force")
    assert result.exit_code == 0, result.output
    assert choices() == [] and tunings() == []
    assert run("tune", "list").output == "No tuned games.\n"


def test_tune_rm_clears_all_matching_families_from_game_emulators(home):
    conn = catalogue()
    add_game(conn, "alpha", family="alpha", title="Twin Title")
    add_game(conn, "delta", family="delta", title="Twin Title")
    set_tuning(conn, DEFAULT_EMULATOR, "alpha", "sabrina", "remap1")
    set_tuning(conn, DEFAULT_EMULATOR, "delta", "sabrina", "remap2")
    choose_emulator(conn, "alpha", FBNEO)
    choose_emulator(conn, "delta", FBNEO)

    result = run("tune", "rm", "Twin Title")
    assert result.exit_code == 0, result.output
    assert result.output == "Removed.\n"
    assert tunings() == []
    assert choices() == []
