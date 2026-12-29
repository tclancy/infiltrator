"""FBNeo-only games that have no MAME family at all (e.g. `fbonly`)."""

import pytest
from conftest import chips_for, fbneo_chips_for, fbneo_dat_xml, label_bytes, make_zip
from typer.testing import CliRunner

from infiltrator import cli
from infiltrator.catalogue import connect
from infiltrator.catalogue.games import sync_games
from infiltrator.config import load_settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO, load_dat, load_optional_roms
from infiltrator.metadata import load_direct_metadata
from infiltrator.standins import (
    fbneo_only_families_titled,
    fbneo_only_family_of,
    fbneo_only_sets,
    fbneo_wanted,
)

runner = CliRunner()


def run(*args, input=None):
    return runner.invoke(cli.app, list(args), input=input)


def on_tv(folder):
    return sorted(p.stem for p in folder.iterdir())


# --- Stand-ins and family resolution ---


def test_fbneo_only_sets_and_wanted(synthetic_dat, disagreeing_fbneo_dat, fbneo_optional_json):
    mame = load_dat(synthetic_dat)
    fbneo = load_dat(
        disagreeing_fbneo_dat,
        FBNEO,
        load_optional_roms(fbneo_optional_json),
    )
    assert fbneo_only_sets(mame, fbneo) == {"fbonly": frozenset({"fbonly"})}
    assert fbneo_only_family_of(mame, fbneo) == {"fbonly": "fbonly"}
    assert fbneo_only_families_titled(mame, fbneo, "only in fbneo") == frozenset({"fbonly"})
    assert fbneo_wanted(mame, fbneo, {"fbonly"}) == frozenset({"fbonly"})


def test_fbneo_only_family_namespaces_on_collision_with_unrelated_mame_family(
    tmp_path, synthetic_dat
):
    # FBNeo has an unrelated game named `delta` sharing zero ROMs with MAME's `delta`.
    fbneo_games = [
        ("delta", {"description": "Delta Striker (FBNeo)"}, [("fb.rom", "fb1", {})], ""),
        ("biosx", {"description": "BIOS X", "runnable": "no"}, [("bx.rom", "bx-std", {})], ""),
        (
            "fbbios",
            {"description": "Needs BIOS (FBNeo)", "romof": "biosx"},
            [("bx.rom", "bx-std", {"merge": "bx.rom"}), ("g.rom", "aw2", {})],
            "",
        ),
    ]
    fb_path = tmp_path / "fb.dat"
    fb_path.write_text(fbneo_dat_xml(fbneo_games))
    mame = load_dat(synthetic_dat)
    fbneo = load_dat(fb_path, FBNEO)

    assert fbneo_only_sets(mame, fbneo) == {
        "fbneo:delta": frozenset({"delta"}),
        "fbbios": frozenset({"fbbios"}),
    }
    assert fbneo_wanted(mame, fbneo, {"fbneo:delta"}) == frozenset({"delta"})
    assert fbneo_wanted(mame, fbneo, {"fbbios"}) == frozenset({"fbbios", "biosx"})


def test_direct_metadata_populates_fbneo_only_game(
    tmp_path, synthetic_dat, disagreeing_fbneo_dat, fbneo_optional_json
):
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    (meta_dir / "languages.ini").write_text("[English]\nfbonly\n")
    (meta_dir / "catver.ini").write_text("[Category]\nfbonly=Shooter / Vertical\n")
    (meta_dir / "bestgames.ini").write_text("[80 to 90]\nfbonly\n")
    (meta_dir / "nplayers.ini").write_text("[NPlayers]\nfbonly=2P sim\n")

    mame = load_dat(synthetic_dat)
    fbneo = load_dat(disagreeing_fbneo_dat, FBNEO, load_optional_roms(fbneo_optional_json))
    library = tmp_path / "library"
    make_zip(library / FBNEO / "fbonly.zip", fbneo_chips_for("fbonly"))
    conn = connect(tmp_path / "c.db")
    other_meta = {FBNEO: load_direct_metadata(meta_dir, fbneo)}
    sync_games(conn, library, {DEFAULT_EMULATOR: mame, FBNEO: fbneo}, {}, other_meta=other_meta)

    row = conn.execute(
        "SELECT * FROM games WHERE emulator = ? AND set_name = ?", (FBNEO, "fbonly")
    ).fetchone()
    assert row["family"] == "fbonly"
    assert row["title"] == "Only In FBNeo"
    assert row["language"] == "English"
    assert row["genre"] == "Shooter / Vertical"
    assert row["mature"] == 0
    assert row["players"] == "2P sim"
    assert row["quality_tier"] == 8
    # FBNeo DAT lacks input controls, so those stay NULL.
    assert row["control"] is None and row["buttons"] is None


# --- Full end-to-end CLI workflow for an FBNeo-only game with no MAME family ---


@pytest.fixture
def fbneo_native_tv(
    tmp_path, synthetic_dat, disagreeing_fbneo_dat, fbneo_optional_json, monkeypatch
):
    drop, library = tmp_path / "drop", tmp_path / "library"
    drop.mkdir()
    mame_shelf, mame_bios = tmp_path / "roms" / "mame", tmp_path / "bios" / "mame"
    fb_shelf, fb_bios = tmp_path / "roms" / "fbneo", tmp_path / "bios" / "fbneo"
    for folder in (mame_shelf, mame_bios, fb_shelf, fb_bios):
        folder.mkdir(parents=True)
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "languages.ini").write_text("[English]\nalpha\ndelta\nfbonly\n")
    for key, value in {
        "INFILTRATOR_DROP_DIR": str(drop),
        "INFILTRATOR_LIBRARY_DIR": str(library),
        "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
        "INFILTRATOR_DAT_PATH": str(synthetic_dat),
        "INFILTRATOR_METADATA_DIR": str(meta),
        "INFILTRATOR_SHELF_SIZE": "6",
        "INFILTRATOR_SHELF_DIR": str(mame_shelf),
        "INFILTRATOR_BIOS_DIR": str(mame_bios),
        "INFILTRATOR_FBNEO_DAT_PATH": str(disagreeing_fbneo_dat),
        "INFILTRATOR_FBNEO_OPTIONAL_PATH": str(fbneo_optional_json),
        "INFILTRATOR_FBNEO_SHELF_DIR": str(fb_shelf),
        "INFILTRATOR_FBNEO_BIOS_DIR": str(fb_bios),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("infiltrator.config.DEFAULT_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr(cli, "SETTLE_SECONDS", 0)
    monkeypatch.setattr("infiltrator.tv.romm_client", lambda settings: None)

    make_zip(drop / "delta.zip", chips_for("delta"))
    assert run("sieve").exit_code == 0
    assert run("persona", "add", "tom", input="\n\n\n\n\n\n").exit_code == 0
    assert run("play", "tom").exit_code == 0
    return drop, library, mame_shelf, fb_shelf


def test_fbneo_only_game_end_to_end_lifecycle(fbneo_native_tv):
    drop, library, mame_shelf, fb_shelf = fbneo_native_tv

    # Drop fbonly.zip -> sieve holds it for fbneo.
    held = make_zip(drop / "fbonly.zip", fbneo_chips_for("fbonly"))
    sieve_res = run("sieve", "-v")
    assert sieve_res.exit_code == 0, sieve_res.output
    assert "held for fbneo" in sieve_res.output
    assert held.exists()

    # Without --emulator, tune set refuses.
    no_emu = run("tune", "set", "Only In FBNeo", "--device", "sabrina", "--settings", "stick")
    assert no_emu.exit_code == 1
    assert "Couldn't find" in no_emu.output

    # Choose FBNeo: builds library/fbneo/fbonly.zip, deletes drop zip, shelves & publishes to TV!
    chosen = run(
        "tune",
        "set",
        "Only In FBNeo",
        "--device",
        "sabrina",
        "--settings",
        "FBNeo native",
        "--emulator",
        "fbneo",
    )
    assert chosen.exit_code == 0, chosen.output
    assert "Saved." in chosen.output
    assert not held.exists()
    assert (library / FBNEO / "fbonly.zip").is_file()
    assert on_tv(mame_shelf) == ["delta"]
    assert on_tv(fb_shelf) == ["fbonly"]
    assert "Only In FBNeo" in run("shelf", "show", "tom").output

    # Re-tuning without --emulator works once in the library.
    retune = run("tune", "set", "Only In FBNeo", "--device", "sabrina", "--settings", "updated")
    assert retune.exit_code == 0, retune.output
    assert "Only In FBNeo (fbneo) on sabrina: updated" in run("tune", "list").output

    # Issue logging by title works.
    issue = run("issue", "log", "Only In FBNeo", "--device", "sabrina", "--note", "audio pop")
    assert issue.exit_code == 0, issue.output
    assert "Only In FBNeo on sabrina: audio pop" in run("issue", "list").output

    # Shelf drop and add work by title (RomM's folder keeps the verified set).
    dropped = run("shelf", "drop", "tom", "Only In FBNeo")
    assert dropped.exit_code == 0, dropped.output
    assert "Only In FBNeo" not in run("shelf", "show", "tom").output
    assert on_tv(fb_shelf) == ["fbonly"]
    assert "Only In FBNeo" in run("shelf", "drops", "tom").output

    readded = run("shelf", "add", "tom", "Only In FBNeo")
    assert readded.exit_code == 0, readded.output
    assert "Only In FBNeo" in run("shelf", "show", "tom").output
    assert on_tv(fb_shelf) == ["fbonly"]

    # Removing tuning takes the FBNeo-only game off the shelf and TV.
    removed = run("tune", "rm", "Only In FBNeo")
    assert removed.exit_code == 0, removed.output
    assert on_tv(fb_shelf) == []
    assert "No tuned games." in run("tune", "list").output


def test_fbneo_only_game_missing_bios_names_the_bios(tmp_path, synthetic_dat, monkeypatch):
    fbneo_games = [
        (
            "biosx",
            {"description": "BIOS X", "runnable": "no"},
            [("bx-std.bin", "bx-std", {}), ("bx-fix.bin", "bx-fix", {})],
            "",
        ),
        (
            "fbonly_bios",
            {"description": "FBNeo Exclusive With BIOS", "romof": "biosx"},
            [
                ("bx-std.bin", "bx-std", {"merge": "bx-std.bin"}),
                ("bx-fix.bin", "bx-fix", {"merge": "bx-fix.bin"}),
                ("fbo.bin", "fb1", {}),
            ],
            "",
        ),
    ]
    fb_dat = tmp_path / "fb.dat"
    fb_dat.write_text(fbneo_dat_xml(fbneo_games))
    drop = tmp_path / "drop"
    drop.mkdir()
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "languages.ini").write_text("[English]\nfbonly_bios\n")
    for key, value in {
        "INFILTRATOR_DROP_DIR": str(drop),
        "INFILTRATOR_LIBRARY_DIR": str(tmp_path / "library"),
        "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
        "INFILTRATOR_DAT_PATH": str(synthetic_dat),
        "INFILTRATOR_METADATA_DIR": str(meta),
        "INFILTRATOR_FBNEO_DAT_PATH": str(fb_dat),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("infiltrator.config.DEFAULT_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr(cli, "SETTLE_SECONDS", 0)

    make_zip(drop / "fbonly_bios.zip", {"fbo.bin": label_bytes("fb1")})
    res = run(
        "tune",
        "set",
        "FBNeo Exclusive With BIOS",
        "--device",
        "sabrina",
        "--settings",
        "FBNeo",
        "--emulator",
        "fbneo",
    )
    assert res.exit_code == 0, res.output
    assert "needs a BIOS for fbneo: put biosx.zip in the drop folder." in res.output

    # tune rm works even before the zip has been built into the library.
    rm = run("tune", "rm", "FBNeo Exclusive With BIOS")
    assert rm.exit_code == 0, rm.output
    assert connect(load_settings().db_path).execute("SELECT * FROM game_emulators").fetchall() == []


def test_tune_rm_on_colliding_fbneo_only_game_keeps_mame_tuning(
    tmp_path, synthetic_dat, monkeypatch
):
    fbneo_games = [
        ("delta", {"description": "Delta Striker (FBNeo)"}, [("fb.rom", "fb1", {})], ""),
    ]
    fb_dat = tmp_path / "fb.dat"
    fb_dat.write_text(fbneo_dat_xml(fbneo_games))
    drop = tmp_path / "drop"
    drop.mkdir()
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "languages.ini").write_text("[English]\ndelta\n")
    for key, value in {
        "INFILTRATOR_DROP_DIR": str(drop),
        "INFILTRATOR_LIBRARY_DIR": str(tmp_path / "library"),
        "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
        "INFILTRATOR_DAT_PATH": str(synthetic_dat),
        "INFILTRATOR_METADATA_DIR": str(meta),
        "INFILTRATOR_FBNEO_DAT_PATH": str(fb_dat),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("infiltrator.config.DEFAULT_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr(cli, "SETTLE_SECONDS", 0)
    monkeypatch.setattr("infiltrator.tv.romm_client", lambda settings: None)

    make_zip(drop / "delta.zip", chips_for("delta"))
    assert run("sieve").exit_code == 0
    make_zip(drop / "delta_fb.zip", {"fb.rom": label_bytes("fb1")})

    assert (
        run("tune", "set", "Delta", "--device", "sabrina", "--settings", "mame remap").exit_code
        == 0
    )
    assert (
        run(
            "tune",
            "set",
            "Delta Striker",
            "--device",
            "sabrina",
            "--settings",
            "fbneo remap",
            "--emulator",
            "fbneo",
        ).exit_code
        == 0
    )

    # Removing Delta Striker (family 'fbneo:delta', set_name 'delta') leaves MAME's Delta intact.
    rm_fb = run("tune", "rm", "Delta Striker")
    assert rm_fb.exit_code == 0, rm_fb.output
    listed = run("tune", "list", "-v").output
    assert "Delta [delta] on sabrina: mame remap" in listed
    assert "Delta Striker" not in listed

    # Re-add Delta Striker and remove MAME's Delta: Delta Striker stays intact.
    assert (
        run(
            "tune",
            "set",
            "Delta Striker",
            "--device",
            "sabrina",
            "--settings",
            "fbneo remap",
            "--emulator",
            "fbneo",
        ).exit_code
        == 0
    )
    rm_mame = run("tune", "rm", "Delta")
    assert rm_mame.exit_code == 0, rm_mame.output
    listed_after = run("tune", "list", "-v").output
    assert "Delta Striker [fbneo:delta] (fbneo) on sabrina: fbneo remap" in listed_after
    assert "Delta [delta]" not in listed_after


def test_fbneo_only_family_colliding_with_mame_clone_set_name_is_prefixed(tmp_path, synthetic_dat):
    """An FBNeo-only family matching a MAME clone set_name (e.g. 'alphab') gets 'fbneo:' prefix."""
    mame = load_dat(synthetic_dat)
    assert "alphab" in mame.games
    assert mame.family(mame.games["alphab"]) == "alpha"

    fb_dat_path = tmp_path / "fb_clone_collision.dat"
    fb_dat_path.write_text(
        fbneo_dat_xml(
            [("alphab", {"description": "Alpha B (FBNeo Exclusive)"}, [("fb.rom", "fb1", {})], "")]
        )
    )
    fbneo = load_dat(fb_dat_path, emulator=FBNEO)
    native = fbneo_only_sets(mame, fbneo)
    assert "fbneo:alphab" in native
    assert "alphab" not in native
    assert native["fbneo:alphab"] == frozenset({"alphab"})
