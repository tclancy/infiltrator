import os
import time

import pytest
from conftest import chips_for, fbneo_chips_for, make_zip
from test_romm import FakeRomm
from typer.testing import CliRunner

from infiltrator import cli
from infiltrator.dat import DEFAULT_EMULATOR
from infiltrator.romm import RommClient

runner = CliRunner()


@pytest.fixture
def home(tmp_path, synthetic_dat, monkeypatch):
    drop, library = tmp_path / "drop", tmp_path / "library"
    drop.mkdir()
    env = {
        "INFILTRATOR_DROP_DIR": str(drop),
        "INFILTRATOR_LIBRARY_DIR": str(library),
        "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
        "INFILTRATOR_DAT_PATH": str(synthetic_dat),
        "INFILTRATOR_METADATA_DIR": str(tmp_path / "meta"),
        "INFILTRATOR_SHELF_SIZE": "6",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("infiltrator.config.DEFAULT_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr(cli, "SETTLE_SECONDS", 0)
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "languages.ini").write_text("[English]\nalpha\nalphab\ndelta\nbeta\n")
    return drop


def run(*args, input=None):
    return runner.invoke(cli.app, list(args), input=input)


def test_sieve_prints_titles_not_set_names(home):
    make_zip(home / "foo.zip", chips_for("alphab"))
    result = run("sieve")
    assert result.exit_code == 0, result.output
    assert "New: Alpha Blaster" in result.output
    assert "alphab" not in result.output


def test_sieve_verbose_shows_set_names(home):
    make_zip(home / "foo.zip", chips_for("alpha"))
    assert "[alpha]" in run("sieve", "-v").output


def test_sieve_on_a_busy_drop_folder_is_a_temporary_failure(home):
    (home / "alpha.zip.!qB").write_bytes(b"x")
    result = run("sieve")
    assert result.exit_code == 75
    assert result.output.strip() == "Try again later!"


def test_sieve_on_a_missing_drop_folder_is_a_real_failure(home):
    home.rmdir()
    result = run("sieve")
    assert result.exit_code == 1
    assert result.output.strip() == "Try again later!"


def test_sieve_reports_rar(home):
    (home / "pack.rar").write_bytes(b"Rar!")
    assert "1 .rar file(s)" in run("sieve").output


def test_persona_add_defaults(home):
    result = run("persona", "add", "tom", input="\n\n\n\n\n\n")
    assert result.exit_code == 0, result.output
    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings
    from infiltrator.personas import Persona, load_persona

    assert load_persona(connect(load_settings().db_path), "tom") == Persona("tom", mature_ok=True)


def test_shelf_show_titles_only(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    make_zip(home / "delta.zip", chips_for("delta"))
    run("sieve")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("shelf", "build", "tom")
    assert result.exit_code == 0, result.output
    assert set(result.output.split("\n")) >= {"Alpha Blaster", "Delta"}
    assert "alpha\n" not in result.output


def test_unknown_persona_is_friendly(home):
    result = run("shelf", "show", "nobody")
    assert result.exit_code == 1
    assert "persona add nobody" in result.output


def test_issue_log_by_title(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    run("sieve")
    result = run("issue", "log", "alpha blaster", "--device", "sabrina", "--note", "froze")
    assert result.exit_code == 0, result.output
    assert "Alpha Blaster on sabrina: froze" in run("issue", "list").output


def test_two_versions_of_one_game_print_once(home):
    merged = {**chips_for("alpha"), "ab3.bin": chips_for("alphab")["ab3.bin"]}
    make_zip(home / "alpha.zip", merged)
    assert run("sieve").output.count("New: Alpha Blaster") == 1


def test_unexpected_error_is_still_try_again_later(home, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(cli, "run_sieve", boom)
    result = run("sieve")
    assert result.exit_code == 1
    assert result.output.strip() == "Try again later!"


def test_tune_set_by_title(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    run("sieve")
    result = run("tune", "set", "Alpha Blaster", "--device", "sabrina", "--settings", "remap")
    assert result.exit_code == 0, result.output
    from infiltrator.catalogue import connect
    from infiltrator.catalogue.tuning import tuned_sets
    from infiltrator.config import load_settings

    assert tuned_sets(connect(load_settings().db_path), DEFAULT_EMULATOR) == {"alpha"}


COLLECTION = "On the shelf"
MAME_PLATFORM, FBNEO_PLATFORM = 1, 2


@pytest.fixture
def tv(home, tmp_path, monkeypatch):
    """RomM's folders, plus a fake RomM that scans them and keeps the shelf collection.

    The games folder is named `arcade`, as on an install from before emulators: RomM's platform
    is the folder's name.
    """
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


def on_tv(shelf):
    return sorted(p.stem for p in shelf.iterdir())


def tv_shelf(fake, collection=COLLECTION):
    slugs = {p["id"]: p["fs_slug"] for p in fake.platforms}
    by_id = {
        r["id"]: (slugs[r["platform_id"]], r["fs_name"].removesuffix(".zip")) for r in fake.roms
    }
    return sorted(by_id[i] for i in fake.members(collection))


def scanned(fake):
    slugs = {p["id"]: p["fs_slug"] for p in fake.platforms}
    return [
        slugs[pid]
        for _m, u, b in fake.calls
        if u.endswith("/api/tasks/scan")
        for pid in b.get("platforms", [])
    ]


def stock_drop(home, *names):
    for name in names:
        make_zip(home / f"{name}.zip", chips_for(name))
    assert run("sieve").exit_code == 0


def test_play_fills_and_publishes_the_shelf(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("play", "tom")
    assert result.exit_code == 0, result.output
    assert on_tv(shelf) == ["alpha", "delta"]
    assert scanned(fake) == ["arcade"]
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]
    assert "Alpha Blaster" in result.output


def test_play_an_unknown_persona_changes_nothing(home, tv):
    shelf, fake = tv
    assert run("play", "nobody").exit_code == 1
    assert on_tv(shelf) == [] and fake.calls == []


def test_sieve_puts_new_games_on_the_tv_shelf(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    stock_drop(home, "delta")
    assert on_tv(shelf) == ["alpha", "delta"]
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]


def test_sieve_without_a_tv_persona_publishes_nothing(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha")
    assert on_tv(shelf) == [] and fake.calls == []


def test_rotate_of_the_tv_persona_changes_the_tv(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings

    conn = connect(load_settings().db_path)
    with conn:
        conn.execute("DELETE FROM shelf WHERE set_name = 'delta'")
    run("shelf", "rotate", "tom")  # alpha has been on longest; delta is the best unshelved
    assert on_tv(shelf) == ["alpha", "delta"]
    assert tv_shelf(fake) == [("arcade", "delta")]


def test_shelf_build_for_another_persona_leaves_the_tv_alone(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")
    run("play", "tom")
    before = on_tv(shelf)
    calls = len(fake.calls)
    for path in shelf.iterdir():
        path.unlink()
    run("shelf", "build", "kids")
    assert on_tv(shelf) == [] and before == ["alpha", "delta"]
    assert len(fake.calls) == calls


def test_a_stranger_in_romms_folder_is_try_again_later(home, tv):
    shelf, _ = tv
    stock_drop(home, "alpha")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    (shelf / "hbarrelw.zip").write_bytes(b"hand placed")
    result = run("play", "tom")
    assert result.exit_code == 1
    assert result.output.strip().endswith("Try again later!")
    assert on_tv(shelf) == ["hbarrelw"]


def test_a_failed_rotate_changes_nothing_so_a_retry_rotates_once(home, tv):
    shelf, _ = tv
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings

    conn = connect(load_settings().db_path)
    before = conn.execute("SELECT COUNT(*) FROM shelf_history").fetchone()[0]
    (shelf / "hbarrelw.zip").write_bytes(b"hand placed")
    result = run("shelf", "rotate", "tom")
    assert result.exit_code == 1 and result.output.strip() == "Try again later!"
    assert conn.execute("SELECT COUNT(*) FROM shelf_history").fetchone()[0] == before


def test_play_with_a_broken_setup_is_try_again_later_and_keeps_the_old_tv(home, tv):
    shelf, _ = tv
    stock_drop(home, "alpha")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")
    run("play", "tom")
    for path in shelf.iterdir():
        path.unlink()
    shelf.rmdir()
    result = run("play", "kids")
    assert result.exit_code == 1 and result.output.strip() == "Try again later!"
    from infiltrator.catalogue import connect
    from infiltrator.catalogue.tv import tv_persona
    from infiltrator.config import load_settings

    assert tv_persona(connect(load_settings().db_path)) == "tom"


def test_the_next_sieve_finishes_a_publish_that_failed(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    (shelf / "stranger.zip").write_bytes(b"x")
    make_zip(home / "delta.zip", chips_for("delta"))
    assert run("sieve").exit_code == 1
    (shelf / "stranger.zip").unlink()
    assert run("sieve").exit_code == 0
    assert on_tv(shelf) == ["alpha", "delta"]
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]


def test_romm_down_at_a_shell_is_not_an_error(home, tv, monkeypatch):
    shelf, _ = tv
    stock_drop(home, "alpha")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")

    class Down:
        def scan_platform(self, slug):
            raise OSError("RomM is down")

    monkeypatch.setattr("infiltrator.tv.romm_client", lambda settings: Down())
    result = run("play", "tom")
    assert result.exit_code == 0
    assert "The TV will catch up shortly." in result.output
    assert on_tv(shelf) == ["alpha"]


A_MONTH_AGO = 1_760_270_400  # 2025-10-12, long before any test runs


def stock_library_long_ago(home, *names):
    """Sets that were already in the library before today, as at an upgrade."""
    library = home.parent / "library" / DEFAULT_EMULATOR
    for name in names:
        path = make_zip(library / f"{name}.zip", chips_for(name))
        os.utime(path, (A_MONTH_AGO, A_MONTH_AGO))


def demo_since():
    from infiltrator.catalogue import connect
    from infiltrator.catalogue.tv import demo_since as current
    from infiltrator.config import load_settings

    return current(connect(load_settings().db_path))


def test_play_new_shows_only_recent_arrivals(home, tv):
    shelf, fake = tv
    stock_library_long_ago(home, "alpha")
    stock_drop(home, "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("play", "tom", "--new")
    assert result.exit_code == 0, result.output
    assert on_tv(shelf) == ["alpha", "delta"]
    assert scanned(fake) == ["arcade"]
    assert tv_shelf(fake) == [("arcade", "delta")]
    assert "Delta" in result.output and "Alpha" not in result.output
    assert demo_since() is not None


def test_play_new_with_nothing_new_changes_nothing(home, tv):
    shelf, fake = tv
    stock_library_long_ago(home, "alpha")
    run("rescan")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")
    run("play", "kids")
    result = run("play", "tom", "--new")
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "Nothing new for tom in the last 24 hours."
    assert on_tv(shelf) == ["alpha"]
    assert tv_shelf(fake) == [("arcade", "alpha")]
    from infiltrator.catalogue import connect
    from infiltrator.catalogue.tv import tv_persona
    from infiltrator.config import load_settings

    assert tv_persona(connect(load_settings().db_path)) == "kids"


def test_a_sieve_during_a_demo_adds_only_new_arrivals(home, tv):
    _shelf, fake = tv
    stock_drop(home, "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom", "--new")
    stock_library_long_ago(home, "alpha")  # an old set turning up in the library
    assert run("sieve").exit_code == 0
    assert tv_shelf(fake) == [("arcade", "delta")]
    stock_drop(home, "alphab")  # a real new arrival joins the demo
    assert tv_shelf(fake) == [("arcade", "alphab"), ("arcade", "delta")]


def test_shelf_build_ends_the_demo(home, tv):
    _shelf, fake = tv
    stock_library_long_ago(home, "alpha")
    stock_drop(home, "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom", "--new")
    run("shelf", "build", "tom")
    assert demo_since() is None
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]


def test_a_plain_play_ends_the_demo(home, tv):
    stock_drop(home, "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom", "--new")
    run("play", "tom")
    assert demo_since() is None


def stock_library_hours_ago(home, hours, *names):
    library = home.parent / "library" / DEFAULT_EMULATOR
    when = time.time() - hours * 3600
    for name in names:
        path = make_zip(library / f"{name}.zip", chips_for(name))
        os.utime(path, (when, when))


def test_play_new_days_reaches_further_back(home, tv):
    shelf, fake = tv
    stock_library_hours_ago(home, 70, "alpha")
    run("rescan")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    assert run("play", "tom", "--new").output.strip() == "Nothing new for tom in the last 24 hours."
    result = run("play", "tom", "--new", "--days", "3")
    assert result.exit_code == 0, result.output
    assert on_tv(shelf) == ["alpha"]
    assert tv_shelf(fake) == [("arcade", "alpha")]


def test_play_new_days_refuses_zero(home):
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    assert run("play", "tom", "--new", "--days", "0").exit_code != 0


def test_days_without_new_is_refused(home, tv):
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("play", "tom", "--days", "2")
    assert result.exit_code != 0
    assert "--new" in result.output


# Requirement 6: drop returns Try again later! for non-existent game
def test_shelf_drop_nonexistent_game_is_try_again_later(home):
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("shelf", "drop", "tom", "Nonexistent Game")
    assert result.exit_code == 1
    assert result.output.strip() == "Try again later!"


# Requirement 6: drop returns Try again later! for ineligible game
def test_shelf_drop_ineligible_game_is_try_again_later(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    run("sieve")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    # Create an ineligible game
    from test_personas import add_game

    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings

    conn = connect(load_settings().db_path)
    add_game(conn, "dial_game", control="dial", title="Dial Game")
    conn.close()
    result = run("shelf", "drop", "tom", "Dial Game")
    assert result.exit_code == 1
    assert result.output.strip() == "Try again later!"


# Requirement 1&6: drop prints the title on success
def test_shelf_drop_prints_title_on_success(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    run("sieve")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("shelf", "build", "tom")
    result = run("shelf", "drop", "tom", "Alpha Blaster")
    assert result.exit_code == 0, result.output
    assert "Alpha Blaster" in result.output


# Requirement 7: drop for one persona changes no other persona's shelf
def test_shelf_drop_for_one_persona_leaves_others_alone(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    run("sieve")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")
    run("shelf", "build", "tom")
    run("shelf", "build", "kids")
    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings

    conn = connect(load_settings().db_path)
    before_kids = sorted(
        r["set_name"] for r in conn.execute("SELECT set_name FROM shelf WHERE persona = 'kids'")
    )
    conn.close()
    run("shelf", "drop", "tom", "Alpha Blaster")
    conn = connect(load_settings().db_path)
    after_kids = sorted(
        r["set_name"] for r in conn.execute("SELECT set_name FROM shelf WHERE persona = 'kids'")
    )
    conn.close()
    assert before_kids == after_kids


# Requirement 8: drop of TV persona changes the TV
def test_shelf_drop_of_tv_persona_changes_the_tv(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]
    result = run("shelf", "drop", "tom", "Alpha Blaster")
    assert result.exit_code == 0, result.output
    # alpha stays in RomM's library folder, and leaves the TV's shelf collection
    assert on_tv(shelf) == ["alpha", "delta"]
    assert tv_shelf(fake) == [("arcade", "delta")]
    assert "arcade" in scanned(fake)


# Requirement 6: add returns Try again later! for non-existent game
def test_shelf_add_nonexistent_game_is_try_again_later(home):
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("shelf", "add", "tom", "Nonexistent Game")
    assert result.exit_code == 1
    assert result.output.strip() == "Try again later!"


# Requirement 6: add returns Try again later! for ineligible game
def test_shelf_add_ineligible_game_is_try_again_later(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    run("sieve")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    from test_personas import add_game

    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings

    conn = connect(load_settings().db_path)
    add_game(conn, "dial_game", control="dial", title="Dial Game")
    conn.close()
    result = run("shelf", "add", "tom", "Dial Game")
    assert result.exit_code == 1
    assert result.output.strip() == "Try again later!"


# Requirement 3&6: add prints the title on success
def test_shelf_add_prints_title_on_success(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    make_zip(home / "delta.zip", chips_for("delta"))
    run("sieve")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("shelf", "build", "tom")
    # Drop a game first
    run("shelf", "drop", "tom", "Alpha Blaster")
    result = run("shelf", "add", "tom", "Alpha Blaster")
    assert result.exit_code == 0, result.output
    assert "Alpha Blaster" in result.output


# Requirement 7: add for one persona changes no other persona's shelf
def test_shelf_add_for_one_persona_leaves_others_alone(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    make_zip(home / "delta.zip", chips_for("delta"))
    run("sieve")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("persona", "add", "kids", input="\n\n\n\n\n\n")
    run("shelf", "build", "tom")
    run("shelf", "build", "kids")
    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings

    conn = connect(load_settings().db_path)
    before_kids = sorted(
        r["set_name"] for r in conn.execute("SELECT set_name FROM shelf WHERE persona = 'kids'")
    )
    conn.close()
    run("shelf", "drop", "tom", "Alpha Blaster")
    run("shelf", "add", "tom", "Alpha Blaster")
    conn = connect(load_settings().db_path)
    after_kids = sorted(
        r["set_name"] for r in conn.execute("SELECT set_name FROM shelf WHERE persona = 'kids'")
    )
    conn.close()
    assert before_kids == after_kids


# Requirement 8: add of TV persona changes the TV
def test_shelf_add_of_tv_persona_changes_the_tv(home, tv):
    shelf, fake = tv
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]
    run("shelf", "drop", "tom", "Alpha Blaster")
    assert tv_shelf(fake) == [("arcade", "delta")]
    result = run("shelf", "add", "tom", "Alpha Blaster")
    assert result.exit_code == 0, result.output
    # alpha should be back on the TV shelf
    assert on_tv(shelf) == ["alpha", "delta"]
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]
    assert scanned(fake).count("arcade") >= 2


def test_a_configured_fbneo_set_list_is_read_by_every_sieve(home, tmp_path, monkeypatch):
    monkeypatch.setenv("INFILTRATOR_FBNEO_DAT_PATH", str(tmp_path / "missing-fbneo.dat"))
    make_zip(home / "alpha.zip", chips_for("alpha"))
    result = run("sieve")
    assert result.exit_code == 1
    assert "missing-fbneo.dat" in str(result.exception)
    assert (home / "alpha.zip").exists()


def flat_library(home, *names):
    """A library as it was before emulators: sets at the top level."""
    library = home.parent / "library"
    return {
        name: make_zip(library / f"{name}.zip", chips_for(name)).stat().st_ino for name in names
    }


@pytest.mark.parametrize(
    "command",
    [("sieve",), ("rescan",), ("play", "tom"), ("play", "tom", "--new"), ("shelf", "build", "tom")],
)
def test_every_library_command_first_moves_an_old_flat_library(home, command):
    inode = flat_library(home, "alpha")["alpha"]
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run(*command)
    assert result.exit_code == 0, result.output
    library = home.parent / "library"
    assert list(library.glob("*.zip")) == []
    assert (library / DEFAULT_EMULATOR / "alpha.zip").stat().st_ino == inode


def test_a_moved_library_is_not_rebuilt_by_the_sieve(home):
    inode = flat_library(home, "alpha")["alpha"]
    make_zip(home / "alpha.zip", chips_for("alpha"))
    result = run("sieve", "-v")
    assert result.exit_code == 0, result.output
    assert "Nothing new." in result.output
    assert (home.parent / "library" / DEFAULT_EMULATOR / "alpha.zip").stat().st_ino == inode
    assert not (home / "alpha.zip").exists()


def test_a_set_in_both_layouts_stops_the_sieve_before_it_touches_anything(home):
    flat_library(home, "alpha")
    make_zip(home.parent / "library" / DEFAULT_EMULATOR / "alpha.zip", {"a1.bin": b"other"})
    make_zip(home / "delta.zip", chips_for("delta"))
    result = run("sieve", "-v")
    assert result.exit_code == 1
    assert result.output.startswith("Try again later!")
    assert "alpha.zip" in result.output  # --verbose says which
    assert (home / "delta.zip").exists()
    assert not (home.parent / "library" / DEFAULT_EMULATOR / "delta.zip").exists()


def test_a_game_named_by_title_is_its_mame_2003_plus_set(home):
    make_zip(home / "alpha.zip", chips_for("alpha"))
    run("sieve")
    from test_personas import add_game

    from infiltrator.catalogue import connect
    from infiltrator.catalogue.issues import list_issues
    from infiltrator.catalogue.tuning import tuned_sets
    from infiltrator.config import load_settings

    conn = connect(load_settings().db_path)
    add_game(conn, "fbonly", emulator="fbneo", title="Only On FBNeo")
    assert run("issue", "log", "Only On FBNeo", "--device", "s", "--note", "n").exit_code == 1
    assert run("tune", "set", "Only On FBNeo", "--device", "s", "--settings", "x").exit_code == 1
    assert run("issue", "log", "Alpha Blaster", "--device", "s", "--note", "n").exit_code == 0
    assert [(r["emulator"], r["set_name"]) for r in list_issues(conn)] == [
        (DEFAULT_EMULATOR, "alpha")
    ]
    assert tuned_sets(conn, "fbneo") == set()


@pytest.fixture
def with_fbneo(home, disagreeing_fbneo_dat, monkeypatch):
    monkeypatch.setenv("INFILTRATOR_FBNEO_DAT_PATH", str(disagreeing_fbneo_dat))
    return home


def test_with_fbneo_configured_a_mame_zip_is_sieved_as_before(with_fbneo):
    make_zip(with_fbneo / "alpha.zip", chips_for("alpha"))
    result = run("sieve")
    assert result.exit_code == 0, result.output
    assert result.output == "New: Alpha Blaster\n"
    library = with_fbneo.parent / "library"
    assert sorted(p.name for p in library.iterdir()) == [DEFAULT_EMULATOR]
    assert not (with_fbneo / "alpha.zip").exists()


def test_a_zip_only_fbneo_can_use_is_held_and_says_so_only_when_asked(with_fbneo):
    make_zip(with_fbneo / "world.zip", fbneo_chips_for("alpha"))
    assert run("sieve").output == "Nothing new.\n"
    verbose = run("sieve", "-v").output
    assert f"held for fbneo: {with_fbneo / 'world.zip'}" in verbose
    assert (with_fbneo / "world.zip").exists()


def test_fbneo_sets_in_the_library_are_catalogued_but_never_shelved_yet(with_fbneo, tv):
    shelf, _ = tv
    make_zip(with_fbneo.parent / "library" / "fbneo" / "fbonly.zip", fbneo_chips_for("fbonly"))
    stock_drop(with_fbneo, "alpha")
    assert run("rescan").output == "2 games in the library.\n"
    run("persona", "add", "tom", input="any\n\n\n\n\nOnly In FBNeo\n")
    result = run("play", "tom")
    assert result.exit_code == 0, result.output
    assert on_tv(shelf) == ["alpha"]
    assert result.output.strip().splitlines()[-1] == "Alpha Blaster"


# Choosing an emulator per game.


def catalogue():
    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings

    return connect(load_settings().db_path)


def choices():
    rows = catalogue().execute("SELECT family, emulator FROM game_emulators ORDER BY family")
    return [tuple(r) for r in rows]


def tunings():
    rows = catalogue().execute("SELECT emulator, set_name, device, settings FROM control_tuning")
    return sorted(tuple(r) for r in rows)


def tune(title, *extra, settings="remap"):
    return run("tune", "set", title, "--device", "sabrina", "--settings", settings, *extra)


def test_tune_set_with_an_emulator_records_the_choice_for_the_game(with_fbneo):
    stock_drop(with_fbneo, "alpha")
    result = tune("alpha blaster", "--emulator", "fbneo")
    assert result.exit_code == 0, result.output
    assert choices() == [("alpha", "fbneo")]
    assert tunings() == [(DEFAULT_EMULATOR, "alpha", "sabrina", "remap")]


def test_a_clones_choice_is_recorded_for_its_whole_game(with_fbneo):
    stock_drop(with_fbneo, "alphab")
    assert tune("Alpha Blaster", "--emulator", "fbneo").exit_code == 0
    assert choices() == [("alpha", "fbneo")]


def test_tune_set_with_mame_2003_plus_forgets_the_choice(with_fbneo):
    stock_drop(with_fbneo, "alpha")
    tune("Alpha Blaster", "--emulator", "fbneo")
    result = tune("Alpha Blaster", "--emulator", DEFAULT_EMULATOR, settings="plain")
    assert result.exit_code == 0, result.output
    assert choices() == []
    assert tunings() == [(DEFAULT_EMULATOR, "alpha", "sabrina", "plain")]


def test_tune_set_without_an_emulator_leaves_the_choice_alone(with_fbneo):
    stock_drop(with_fbneo, "alpha")
    tune("Alpha Blaster", "--emulator", "fbneo")
    assert tune("Alpha Blaster", settings="again").exit_code == 0
    assert choices() == [("alpha", "fbneo")]


@pytest.mark.parametrize(
    ("emulator", "says"), [("snes9x", "No emulator called snes9x"), ("fbneo", "FBNeo")]
)
def test_an_emulator_that_cannot_run_games_here_changes_nothing(home, emulator, says):
    stock_drop(home, "alpha")  # no FBNeo set list configured
    result = tune("Alpha Blaster", "--emulator", emulator)
    assert result.exit_code == 1
    assert says in result.output and "Saved." not in result.output
    assert choices() == [] and tunings() == []


def test_an_unknown_emulator_is_refused_with_fbneo_configured_too(with_fbneo):
    stock_drop(with_fbneo, "alpha")
    assert tune("Alpha Blaster", "--emulator", "FBNeo").exit_code == 1
    assert choices() == [] and tunings() == []


def test_the_choice_survives_a_rescan(with_fbneo):
    stock_drop(with_fbneo, "alpha")
    tune("Alpha Blaster", "--emulator", "fbneo")
    assert run("rescan").exit_code == 0
    assert choices() == [("alpha", "fbneo")]


@pytest.fixture
def fbneo_home(with_fbneo, fbneo_optional_json, monkeypatch):
    """FBNeo's set list and its optional-ROM list, so alphaua can be built without its PROM."""
    monkeypatch.setenv("INFILTRATOR_FBNEO_OPTIONAL_PATH", str(fbneo_optional_json))
    return with_fbneo


def fbneo_library(home):
    folder = home.parent / "library" / "fbneo"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def choose_directly(family, emulator="fbneo"):
    """The choice alone, as `tune set` records it, without the build that follows it there."""
    from infiltrator.catalogue.emulators import choose_emulator

    choose_emulator(catalogue(), family, emulator)


def test_a_sieve_with_an_empty_drop_folder_builds_a_chosen_games_fbneo_set(fbneo_home):
    stock_drop(fbneo_home, "alpha")
    choose_directly("alpha")
    assert list(fbneo_home.iterdir()) == []
    assert run("sieve").exit_code == 0
    assert fbneo_library(fbneo_home) == ["alphaua.zip"]  # FBNeo's alpha needs a chip nobody has
    found = catalogue().execute("SELECT set_name FROM games WHERE emulator = 'fbneo'").fetchall()
    assert [r["set_name"] for r in found] == ["alphaua"]


def test_a_chosen_games_fbneo_set_comes_with_the_fbneo_bios_it_needs(fbneo_home):
    stock_drop(fbneo_home, "alpha", "biosx", "beta")
    choose_directly("beta")
    assert run("sieve").exit_code == 0
    assert fbneo_library(fbneo_home) == ["betafb.zip", "biosx.zip"]


def test_games_nobody_chose_for_fbneo_get_no_fbneo_set(fbneo_home):
    stock_drop(fbneo_home, "alpha", "biosx", "beta")
    assert run("sieve").exit_code == 0
    assert fbneo_library(fbneo_home) == []


def test_tune_set_to_fbneo_builds_the_set_without_waiting_for_a_sieve(fbneo_home):
    stock_drop(fbneo_home, "alpha")
    left_there = make_zip(fbneo_home / "delta.zip", chips_for("delta"))
    result = tune("Alpha Blaster", "--emulator", "fbneo")
    assert result.exit_code == 0, result.output
    assert result.output == "Saved.\n"
    assert fbneo_library(fbneo_home) == ["alphaua.zip"]
    assert left_there.exists()  # the drop folder is the sieve's alone


def test_tune_set_to_fbneo_says_so_when_no_fbneo_set_can_be_built(fbneo_home):
    stock_drop(fbneo_home, "delta")
    result = tune("Delta", "--emulator", "fbneo")
    assert result.exit_code == 0, result.output
    assert "Not on fbneo yet" in result.output
    assert choices() == [("delta", "fbneo")]


@pytest.fixture
def fbneo_tv(fbneo_home, tv, tmp_path, monkeypatch):
    """The TV with FBNeo's folders beside MAME 2003-Plus's; tom watching Alpha and Delta."""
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


def test_tuning_a_shelved_game_to_fbneo_switches_it_on_the_tv(fbneo_tv):
    mame_tv, fbneo_tv_folder, fake = fbneo_tv
    assert on_tv(mame_tv) == ["alpha", "delta"]
    result = tune("Alpha Blaster", "--emulator", "fbneo")
    assert result.exit_code == 0, result.output
    assert on_tv(mame_tv) == ["delta"] and on_tv(fbneo_tv_folder) == ["alphaua"]
    assert tv_shelf(fake) == [("arcade", "delta"), ("fbneo", "alphaua")]
    shown = run("shelf", "show", "tom").output.splitlines()
    assert shown == ["Alpha Blaster", "Delta"]  # one Alpha Blaster, by its MAME title


def test_tuning_back_to_mame_puts_the_mame_set_back_on_the_tv(fbneo_tv):
    mame_tv, fbneo_tv_folder, fake = fbneo_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    assert tune("Alpha Blaster", "--emulator", DEFAULT_EMULATOR).exit_code == 0
    assert on_tv(mame_tv) == ["alpha", "delta"] and on_tv(fbneo_tv_folder) == []
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]


def test_drop_and_add_by_title_act_on_the_fbneo_set(fbneo_tv):
    _mame_tv, _fbneo_tv_folder, fake = fbneo_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    result = run("shelf", "drop", "tom", "Alpha Blaster")
    assert result.output == "Out: Alpha Blaster\n"
    assert tv_shelf(fake) == [("arcade", "delta")]
    result = run("shelf", "add", "tom", "alpha blaster")
    assert result.output == "In: Alpha Blaster\n"
    assert tv_shelf(fake) == [("arcade", "delta"), ("fbneo", "alphaua")]


def test_rotating_out_an_fbneo_set_prints_its_title(fbneo_tv):
    _mame_tv, _fbneo_tv_folder, fake = fbneo_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    with catalogue() as conn:  # alpha has been on longest; make it the only one that may go
        conn.execute("DELETE FROM shelf WHERE set_name = 'delta'")
    result = run("shelf", "rotate", "tom")
    assert result.output.splitlines() == ["Out: Alpha Blaster", "In: Delta"]
    assert tv_shelf(fake) == [("arcade", "delta")]


def test_a_sieve_settles_a_game_whose_fbneo_set_left_the_library(fbneo_tv):
    mame_tv, fbneo_tv_folder, fake = fbneo_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    (fbneo_tv_folder / "alphaua.zip").unlink()
    (fbneo_tv_folder.parents[1] / "library" / "fbneo" / "alphaua.zip").unlink()
    with catalogue() as conn:  # FBNeo's set list no longer names it, say, so it is not rebuilt
        conn.execute("DELETE FROM game_emulators")
    assert run("sieve").exit_code == 0
    assert on_tv(mame_tv) == ["alpha", "delta"] and on_tv(fbneo_tv_folder) == []
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]
    shelf_rows = catalogue().execute("SELECT emulator, set_name FROM shelf ORDER BY 2")
    assert [tuple(r) for r in shelf_rows] == [
        (DEFAULT_EMULATOR, "alpha"),
        (DEFAULT_EMULATOR, "delta"),
    ]


def fbneo_set_appears(home, name="alphaua"):
    """An FBNeo set lands in the library and the catalogue, and nothing else happens."""
    chips = {k: v for k, v in fbneo_chips_for(name).items() if k != "ua-prom.bin"}
    make_zip(home.parent / "library" / "fbneo" / f"{name}.zip", chips)
    assert run("rescan").exit_code == 0


@pytest.mark.parametrize(
    "command", [("shelf", "drop", "tom", "Delta"), ("play", "tom"), ("shelf", "build", "tom")]
)
def test_every_shelf_change_first_settles_the_shelf(fbneo_tv, command):
    mame_tv, fbneo_tv_folder, fake = fbneo_tv
    choose_directly("alpha")
    fbneo_set_appears(fbneo_tv_folder.parents[1] / "drop")
    assert on_tv(mame_tv) == ["alpha", "delta"]
    assert run(*command).exit_code == 0
    assert on_tv(fbneo_tv_folder) == ["alphaua"] and "alpha" not in on_tv(mame_tv)
    assert ("fbneo", "alphaua") in tv_shelf(fake) and ("arcade", "alpha") not in tv_shelf(fake)


def test_a_demo_leaves_no_set_of_an_emulator_the_tv_no_longer_shows(fbneo_tv, monkeypatch):
    mame_tv, _fbneo_tv_folder, fake = fbneo_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    monkeypatch.delenv("INFILTRATOR_FBNEO_SHELF_DIR")
    monkeypatch.delenv("INFILTRATOR_FBNEO_BIOS_DIR")
    assert run("play", "tom", "--new").exit_code == 0
    shelf_rows = catalogue().execute("SELECT emulator, set_name FROM shelf ORDER BY 2")
    assert [tuple(r) for r in shelf_rows] == [
        (DEFAULT_EMULATOR, "alpha"),
        (DEFAULT_EMULATOR, "delta"),
    ]
    assert on_tv(mame_tv) == ["alpha", "delta"]
    assert tv_shelf(fake) == [("arcade", "alpha"), ("arcade", "delta")]


def test_without_fbneo_folders_a_game_tuned_to_fbneo_stays_on_mame(fbneo_home, tv):
    mame_tv, fake = tv
    stock_drop(fbneo_home, "alpha")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    assert tune("Alpha Blaster", "--emulator", "fbneo").exit_code == 0
    assert fbneo_library(fbneo_home) == ["alphaua.zip"]  # built, ready for when it can be shown
    assert on_tv(mame_tv) == ["alpha"]
    assert tv_shelf(fake) == [("arcade", "alpha")]
    assert run("shelf", "show", "tom").output == "Alpha Blaster\n"


# The shelf as a RomM collection.


@pytest.fixture
def collection_tv(home, tmp_path, monkeypatch):
    """RomM's MAME 2003-Plus folders, a RomM that keeps the shelf as a collection, and tom.

    The library holds two versions of Alpha Blaster and Delta; a shelf holds one per game.
    """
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
    make_zip(home / "alpha.zip", {**chips_for("alpha"), "ab3.bin": chips_for("alphab")["ab3.bin"]})
    stock_drop(home, "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    return shelf, fake


def in_romm(fake, *names):
    return {fake.rom_id(MAME_PLATFORM, f"{name}.zip") for name in names}


def shelved():
    return sorted(tuple(r) for r in catalogue().execute("SELECT emulator, set_name FROM shelf"))


def pending():
    from infiltrator.catalogue.tv import romm_pending

    return romm_pending(catalogue())


def test_play_puts_the_whole_library_in_romm_and_the_shelf_in_its_collection(collection_tv):
    folder, fake = collection_tv
    result = run("play", "tom")
    assert result.exit_code == 0, result.output
    assert on_tv(folder) == ["alpha", "alphab", "delta"]
    assert fake.members(COLLECTION) == in_romm(fake, "alpha", "delta")
    assert [c["is_public"] for c in fake.collections] == [True]
    assert result.output.splitlines() == ["Alpha Blaster", "Delta"]
    assert not pending()


def test_drop_add_and_rotate_change_the_collection_and_no_file(collection_tv):
    folder, fake = collection_tv
    run("play", "tom")
    files = on_tv(folder)
    assert run("shelf", "drop", "tom", "Delta").exit_code == 0
    assert fake.members(COLLECTION) == in_romm(fake, "alpha") and on_tv(folder) == files
    assert run("shelf", "add", "tom", "Delta").exit_code == 0
    assert fake.members(COLLECTION) == in_romm(fake, "alpha", "delta") and on_tv(folder) == files
    with catalogue() as conn:  # alpha has been on longest; delta is the best unshelved
        conn.execute("DELETE FROM shelf WHERE set_name = 'delta'")
    assert run("shelf", "rotate", "tom").output.splitlines() == ["Out: Alpha Blaster", "In: Delta"]
    assert fake.members(COLLECTION) == in_romm(fake, "delta") and on_tv(folder) == files
    assert [c["id"] for c in fake.collections] == [fake.collections[0]["id"]]  # made once


def test_romm_is_never_asked_to_purge_missing_roms(collection_tv, home):
    _folder, fake = collection_tv
    run("play", "tom")
    run("shelf", "drop", "tom", "Delta")
    run("shelf", "add", "tom", "Delta")
    with catalogue() as conn:
        conn.execute("DELETE FROM shelf WHERE set_name = 'delta'")
    run("shelf", "rotate", "tom")
    stock_drop(home, "beta", "biosx")
    assert sum(u.endswith("/api/tasks/scan") for _m, u, _b in fake.calls) >= 5
    assert fake.cleanups() == []


def test_default_collection_is_used_without_setting_romm_collection(collection_tv, monkeypatch):
    folder, fake = collection_tv
    monkeypatch.delenv("INFILTRATOR_ROMM_COLLECTION")
    assert run("play", "tom").exit_code == 0
    assert on_tv(folder) == ["alpha", "alphab", "delta"]
    assert fake.members(COLLECTION) == in_romm(fake, "alpha", "delta")
    assert fake.cleanups() == []


@pytest.mark.parametrize("forbidden", ["/api/roms", "/api/collections"])
def test_a_token_without_the_new_scopes_says_the_tv_will_catch_up(collection_tv, forbidden):
    folder, fake = collection_tv
    fake.forbid = {forbidden}
    result = run("play", "tom", "-v")
    assert result.exit_code == 0, result.output
    assert "The TV will catch up shortly." in result.output and "403" in result.output
    assert shelved() == [(DEFAULT_EMULATOR, "alpha"), (DEFAULT_EMULATOR, "delta")]
    assert pending() and fake.members(COLLECTION) == set()
    assert on_tv(folder) == ["alpha", "alphab", "delta"]  # the folders need no RomM
    fake.forbid = set()
    assert run("sieve").exit_code == 0
    assert fake.members(COLLECTION) == in_romm(fake, "alpha", "delta")
    assert not pending()
    assert shelved() == [(DEFAULT_EMULATOR, "alpha"), (DEFAULT_EMULATOR, "delta")]


def test_a_shelf_change_with_a_token_short_of_scopes_still_changes_the_shelf(collection_tv):
    _folder, fake = collection_tv
    run("play", "tom")
    fake.forbid = {"/api/collections"}
    result = run("shelf", "drop", "tom", "Delta")
    assert result.exit_code == 0
    assert result.output.splitlines() == ["Out: Delta", "The TV will catch up shortly."]
    assert shelved() == [(DEFAULT_EMULATOR, "alpha")]
    assert pending() and fake.members(COLLECTION) == in_romm(fake, "alpha", "delta")


def test_shelved_sets_romm_does_not_list_are_named_and_the_collection_is_not_made(collection_tv):
    _folder, fake = collection_tv
    fake.folders = {}  # RomM's scan finds nothing
    result = run("play", "tom", "-v")
    assert result.exit_code == 0, result.output
    assert "The TV will catch up shortly." in result.output
    assert "mame/alpha" in result.output and "mame/delta" in result.output
    assert fake.collections == [] and pending()
    plain = run("play", "tom")
    assert "mame/alpha" not in plain.output


# A game the library holds for FBNeo only: no MAME 2003-Plus set of it verifies, but the files
# on hand are FBNeo's set of it whole (Puzzle Bobble 2 on the TV, 2026-11-25).


@pytest.fixture
def fbneo_only_tv(fbneo_home, tv, tmp_path, monkeypatch):
    """The TV with FBNeo's folders; tom watching Delta; FBNeo's Alpha Blaster in the drop folder.

    FBNeo's `alpha` is a1 and aw2. MAME's `alpha` needs a2, which nobody has, so the zip is held.
    """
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


def test_a_game_held_for_fbneo_only_cannot_be_named_without_choosing_fbneo(fbneo_only_tv):
    result = tune("Alpha Blaster")
    assert result.exit_code == 1 and result.output == "Couldn't find Alpha Blaster.\n"
    assert choices() == [] and tunings() == []


def test_a_game_held_for_fbneo_only_is_chosen_built_and_shown_by_name(fbneo_only_tv):
    mame_tv, fbneo_folder, held, fake = fbneo_only_tv
    result = tune("alpha blaster", "--emulator", "fbneo")
    assert result.exit_code == 0, result.output
    assert result.output == "Saved.\n"
    assert choices() == [("alpha", "fbneo")]
    assert fbneo_library(held.parent) == ["alpha.zip"]
    assert not held.exists()  # its chips are in the library now
    assert on_tv(fbneo_folder) == ["alpha"] and on_tv(mame_tv) == ["delta"]
    assert tv_shelf(fake) == [("arcade", "delta"), ("fbneo", "alpha")]
    assert run("shelf", "show", "tom").output.splitlines() == ["Alpha Blaster", "Delta"]


def test_a_game_held_for_fbneo_only_is_dropped_and_added_by_its_title(fbneo_only_tv):
    _mame_tv, _fbneo_folder, _held, fake = fbneo_only_tv
    tune("Alpha Blaster", "--emulator", "fbneo")
    assert run("shelf", "drop", "tom", "Alpha Blaster").output == "Out: Alpha Blaster\n"
    assert tv_shelf(fake) == [("arcade", "delta")]
    assert run("sieve").exit_code == 0  # a dropped game is not brought back by the top-up
    assert tv_shelf(fake) == [("arcade", "delta")]
    assert run("shelf", "add", "tom", "alpha blaster").output == "In: Alpha Blaster\n"
    assert tv_shelf(fake) == [("arcade", "delta"), ("fbneo", "alpha")]


def test_a_game_held_for_fbneo_only_still_follows_the_personas_language(fbneo_only_tv):
    _mame_tv, fbneo_folder, held, fake = fbneo_only_tv
    meta = held.parent.parent / "meta" / "languages.ini"
    meta.write_text("[English]\ndelta\n[Japanese]\nalpha\n")
    assert tune("Alpha Blaster", "--emulator", "fbneo").exit_code == 0
    assert fbneo_library(held.parent) == ["alpha.zip"]  # built and kept, as any verified set is
    assert on_tv(fbneo_folder) == ["alpha"]  # published in the library folder, not on tom's shelf
    assert tv_shelf(fake) == [("arcade", "delta")]
    result = run("shelf", "add", "tom", "Alpha Blaster")
    assert result.exit_code == 1 and result.output == "Try again later!\n"
    assert run("shelf", "show", "tom").output.splitlines() == ["Delta"]


def test_a_game_held_for_fbneo_only_borrows_its_controls_from_mames_list(fbneo_only_tv):
    tune("Alpha Blaster", "--emulator", "fbneo")
    row = catalogue().execute("SELECT * FROM games WHERE emulator = 'fbneo'").fetchone()
    assert (row["set_name"], row["family"], row["title"]) == ("alpha", "alpha", "Alpha Blaster")
    assert (row["control"], row["language"], row["players"]) == ("joy4way", "English", "2P")


def test_a_game_waiting_for_its_bios_says_which_one(fbneo_only_tv):
    _mame_tv, fbneo_folder, held, _fake = fbneo_only_tv
    from conftest import label_bytes

    make_zip(held.parent / "beta-fb.zip", {"fb-b1.bin": label_bytes("b1")})
    result = tune("Beta Force", "--emulator", "fbneo")
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Saved.",
        "Not on fbneo yet: it needs a BIOS for fbneo: put biosx.zip in the drop folder.",
    ]
    result = run("shelf", "add", "tom", "Beta Force")
    assert result.exit_code == 1
    assert result.output.splitlines() == [
        "Try again later!",
        "Beta Force needs a BIOS for fbneo: put biosx.zip in the drop folder.",
    ]
    assert on_tv(fbneo_folder) == []


def test_a_game_held_for_fbneo_only_leaves_the_shelf_when_the_tv_stops_showing_fbneo(
    fbneo_only_tv, monkeypatch
):
    tune("Alpha Blaster", "--emulator", "fbneo")
    assert run("shelf", "show", "tom").output.splitlines() == ["Alpha Blaster", "Delta"]
    monkeypatch.delenv("INFILTRATOR_FBNEO_SHELF_DIR")
    monkeypatch.delenv("INFILTRATOR_FBNEO_BIOS_DIR")
    assert run("sieve").exit_code == 0
    assert run("shelf", "show", "tom").output.splitlines() == ["Delta"]


# Issue #22: a shelf that cannot fill the TV.


def _measure(set_name: str, megabytes: float) -> None:
    """Say a catalogued set is this big, as a sieve would for a real set of that size."""
    from infiltrator.catalogue import connect
    from infiltrator.config import load_settings
    from infiltrator.sizes import MB

    conn = connect(load_settings().db_path)
    with conn:
        conn.execute(
            "UPDATE games SET size_bytes = ? WHERE set_name = ?",
            (round(megabytes * MB), set_name),
        )


def test_shelf_size_prints_each_game_and_the_total_against_the_budget(home):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("shelf", "build", "tom")
    _measure("alpha", 4.5)
    _measure("delta", 0.25)
    result = run("shelf", "size", "tom")
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].split() == ["Alpha", "Blaster", "4.5", "MB"]
    assert lines[1].split() == ["Delta", "256", "KB"]
    assert lines[-1].split() == ["Total", "4.8", "MB", "of", "250", "MB"]


def test_shelf_add_refuses_an_oversized_game_with_its_size_and_the_limit(home):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("shelf", "build", "tom")
    run("shelf", "drop", "tom", "Alpha Blaster")
    _measure("alpha", 80)
    result = run("shelf", "add", "tom", "Alpha Blaster")
    assert result.exit_code == 1
    refusal = "Alpha Blaster is 80 MB, over the 64 MB one game may take on the TV."
    assert result.output.strip() == refusal
    assert run("shelf", "show", "tom").output == "Delta\n"


def test_shelf_build_leaves_an_oversized_game_off(home):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    _measure("alpha", 80)
    assert run("shelf", "build", "tom").output == "Delta\n"


def test_shelf_size_on_an_empty_shelf_stops_after_the_hint(home):
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    result = run("shelf", "size", "tom")
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "The shelf is empty. Try: infiltrator shelf build tom"


@pytest.mark.parametrize(
    "command",
    [
        ("shelf", "build", "tom", "-v"),
        ("shelf", "rotate", "tom", "-v"),
        ("shelf", "drop", "tom", "Alpha Blaster", "-v"),
        ("shelf", "add", "tom", "Delta", "-v"),
    ],
)
def test_shelf_commands_accept_verbose_and_show_why_they_failed(home, tv, command):
    shelf, _ = tv
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("play", "tom")
    (shelf / "stranger.zip").write_bytes(b"hand placed")
    result = run(*command)
    assert result.exit_code == 1
    assert result.output.startswith("Try again later!\n")
    assert "PublishError" in result.output and "stranger.zip" in result.output


def test_play_new_includes_fbneo_only_arrivals(fbneo_only_tv):
    _mame_tv, _fbneo_folder, held, fake = fbneo_only_tv
    delta_zip = held.parent.parent / "library" / DEFAULT_EMULATOR / "delta.zip"
    os.utime(delta_zip, (A_MONTH_AGO, A_MONTH_AGO))
    with catalogue() as conn:
        conn.execute(
            "UPDATE arrivals SET arrived_at = ? WHERE emulator = ? AND set_name = 'delta'",
            ("2025-10-12T12:00:00+00:00", DEFAULT_EMULATOR),
        )
    assert tune("Alpha Blaster", "--emulator", "fbneo").exit_code == 0
    result = run("play", "tom", "--new")
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["Alpha Blaster"]
    assert tv_shelf(fake) == [("fbneo", "alpha")]


def test_issue_log_finds_a_chosen_fbneo_only_game(fbneo_only_tv):
    tune("Alpha Blaster", "--emulator", "fbneo")
    result = run("issue", "log", "Alpha Blaster", "--device", "sabrina", "--note", "audio glitch")
    assert result.exit_code == 0, result.output
    assert "Alpha Blaster on sabrina: audio glitch" in run("issue", "list").output
    from infiltrator.catalogue.issues import list_issues

    assert [(r["emulator"], r["set_name"]) for r in list_issues(catalogue())] == [
        ("fbneo", "alpha")
    ]


def test_issue_resolve_filters_and_shelf_warning(home):
    stock_drop(home, "alpha", "delta")
    run("persona", "add", "tom", input="\n\n\n\n\n\n")
    run("shelf", "build", "tom")
    logged = run("issue", "log", "Alpha Blaster", "--device", "sabrina", "--note", "froze")
    assert logged.exit_code == 0 and "#1" in logged.output
    run("issue", "log", "Delta", "--device", "deck", "--note", "quiet")

    shown = run("shelf", "show", "tom").output.splitlines()
    assert shown == ["Alpha Blaster (open issue)", "Delta (open issue)"]
    assert "Delta" not in run("issue", "list", "--device", "sabrina").output
    assert "Alpha Blaster" not in run("issue", "list", "--game", "Delta").output
    assert run("issue", "list", "--game", "No Such Game").exit_code == 1

    resolved = run("issue", "resolve", "1")
    assert resolved.exit_code == 0 and "Resolved #1." in resolved.output
    assert run("issue", "resolve", "1").exit_code == 1
    assert "Alpha Blaster" not in run("issue", "list").output
    assert "[resolved]" in run("issue", "list", "--all").output
    assert run("shelf", "show", "tom").output.splitlines() == [
        "Alpha Blaster",
        "Delta (open issue)",
    ]


def test_tune_set_does_not_swallow_drop_folder_busy(fbneo_only_tv):
    mame_tv, fbneo_folder, held, _fake = fbneo_only_tv
    busy = held.parent / "other.zip.!qB"
    busy.write_bytes(b"downloading")

    result = tune("Alpha Blaster", "--emulator", "fbneo")
    assert "The TV will catch up shortly." not in result.output
    assert result.exit_code == cli.BUSY_EXIT
    assert result.output.splitlines() == [
        "Saved.",
        "Not on fbneo yet: the drop folder is busy; the next sieve will build it.",
    ]
    assert choices() == [("alpha", "fbneo")]
    assert held.exists() and busy.exists()
    assert on_tv(fbneo_folder) == [] and on_tv(mame_tv) == ["delta"]

    busy.unlink()
    assert run("sieve").exit_code == 0
    assert on_tv(fbneo_folder) == ["alpha"] and not held.exists()


def test_tune_set_verbose_shows_drop_folder_busy_reason(fbneo_only_tv):
    _mame_tv, _fbneo_folder, held, _fake = fbneo_only_tv
    (held.parent / "other.zip.!qB").write_bytes(b"downloading")

    result = tune("Alpha Blaster", "--emulator", "fbneo", "-v")
    assert result.exit_code == cli.BUSY_EXIT
    assert "DropFolderBusy" in result.output and "other.zip.!qB" in result.output


def test_tune_set_from_library_ignores_busy_drop_folder(fbneo_tv):
    mame_tv, fbneo_folder, _fake = fbneo_tv
    busy = fbneo_folder.parents[1] / "drop" / "other.zip.!qB"
    busy.write_bytes(b"downloading")

    result = tune("Alpha Blaster", "--emulator", "fbneo")
    assert result.exit_code == 0, result.output
    assert result.output == "Saved.\n"
    assert on_tv(mame_tv) == ["delta"] and on_tv(fbneo_folder) == ["alphaua"]
    assert busy.exists()


def test_tune_set_verbose_shows_tv_sync_error(fbneo_tv, monkeypatch):
    class Down:
        def scan_platform(self, slug):
            raise OSError("RomM is down")

    monkeypatch.setattr("infiltrator.tv.romm_client", lambda settings: Down())
    result = tune("Alpha Blaster", "--emulator", "fbneo", "-v")
    assert result.exit_code == 0, result.output
    assert "Saved." in result.output
    assert "The TV will catch up shortly." in result.output
    assert "OSError: RomM is down" in result.output
