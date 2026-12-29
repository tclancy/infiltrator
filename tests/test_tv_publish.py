import dataclasses
import os
from urllib.error import HTTPError

import pytest
from conftest import chips_for, fbneo_chips_for, make_zip
from test_personas import add_game
from test_romm import FakeRomm

from infiltrator.catalogue import connect
from infiltrator.catalogue.emulators import choose_emulator
from infiltrator.catalogue.tv import romm_pending, set_tv_persona
from infiltrator.config import DEFAULT_ROMM_COLLECTION, Settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO
from infiltrator.personas import Persona, save_persona
from infiltrator.publish import PublishError
from infiltrator.romm import RommClient, RommError
from infiltrator.shelf import build_shelf
from infiltrator.tv import preflight, publish_tv, shown_emulators, tell_romm

COLLECTION = DEFAULT_ROMM_COLLECTION
MAME_ID, FBNEO_ID = 1, 2


def contents(folder):
    return sorted(p.name for p in folder.iterdir())


def same_file(a, b):
    return os.stat(a).st_ino == os.stat(b).st_ino


def romm_client(fake):
    return RommClient("http://romm:8080", "rmm_t", request=fake, sleep=lambda s: None)


def sync(settings, conn, fake):
    """Publish, then tell RomM: one sieve's or one command's worth of TV work."""
    result = publish_tv(settings, conn)
    tell_romm(settings, conn, romm_client(fake))
    return result


def ids(fake, *entries):
    """RomM's ids for these (platform id, set name) pairs."""
    return {fake.rom_id(pid, f"{name}.zip") for pid, name in entries}


def shelve_only(conn, *entries):
    """Make tom's shelf exactly these (emulator, set name) entries."""
    with conn:
        conn.execute("DELETE FROM shelf")
        conn.executemany(
            "INSERT INTO shelf (persona, emulator, set_name, placed_at) VALUES ('tom', ?, ?, 'x')",
            entries,
        )


def shelf_rows(conn):
    return sorted(tuple(r) for r in conn.execute("SELECT emulator, set_name FROM shelf"))


def scanned_platforms(fake):
    slugs = {p["id"]: p["fs_slug"] for p in fake.platforms}
    return [
        slugs[pid]
        for _m, u, b in fake.calls
        if u.endswith("/api/tasks/scan")
        for pid in b.get("platforms", [])
    ]


@pytest.fixture
def world(tmp_path, synthetic_dat):
    # The games folder's name is RomM's platform: `arcade`, as before emulators.
    library, shelf, bios = (tmp_path / n for n in ("library", "arcade", "bios"))
    for folder in (library, shelf, bios):
        folder.mkdir()
    for name in ("alpha", "beta", "biosx"):
        make_zip(library / DEFAULT_EMULATOR / f"{name}.zip", chips_for(name))
    settings = Settings(
        drop_dir=tmp_path / "drop",
        library_dir=library,
        db_path=tmp_path / "c.db",
        dat_path=synthetic_dat,
        metadata_dir=tmp_path / "meta",
        shelf_size=6,
        shelf_dir=shelf,
        bios_dir=bios,
        romm_url="http://romm:8080",
        romm_token="rmm_t",
    )
    conn = connect(settings.db_path)
    add_game(conn, "alpha")
    add_game(conn, "beta")
    add_game(conn, "biosx", is_bios=1)
    save_persona(conn, Persona("tom", language=None))
    build_shelf(conn, Persona("tom", language=None), 6)
    fake = FakeRomm(platforms=[{"id": 7, "fs_slug": "arcade"}], folders={7: shelf})
    return settings, conn, fake


def test_nothing_is_published_without_a_tv_persona(world):
    settings, conn, fake = world
    assert sync(settings, conn, fake) is None
    assert list(settings.shelf_dir.iterdir()) == [] and fake.calls == []


def test_nothing_is_published_without_romm_folders(world):
    settings, conn, fake = world
    set_tv_persona(conn, "tom")
    bare = dataclasses.replace(settings, shelf_dir=None, bios_dir=None)
    assert sync(bare, conn, fake) is None
    assert fake.calls == []


def test_publishes_the_library_with_its_bios_and_tells_romm_once(world):
    settings, conn, fake = world
    set_tv_persona(conn, "tom")
    sync(settings, conn, fake)
    assert contents(settings.shelf_dir) == ["alpha.zip", "beta.zip"]
    assert contents(settings.bios_dir) == ["biosx.zip"]
    assert scanned_platforms(fake) == ["arcade"]
    assert fake.members(COLLECTION) == ids(fake, (7, "alpha"), (7, "beta"))
    calls = len(fake.calls)
    sync(settings, conn, fake)
    assert len(fake.calls) == calls


def test_a_failed_romm_call_is_retried_by_the_next_run(world):
    settings, conn, fake = world
    set_tv_persona(conn, "tom")
    down = FakeRomm(
        platforms=[{"id": 7, "fs_slug": "arcade"}],
        folders={7: settings.shelf_dir},
        forbid={"/api/tasks/scan"},
    )
    with pytest.raises(HTTPError):
        sync(settings, conn, down)
    assert romm_pending(conn)
    sync(settings, conn, fake)
    assert scanned_platforms(fake) == ["arcade"]
    assert fake.members(COLLECTION) == ids(fake, (7, "alpha"), (7, "beta"))
    assert not romm_pending(conn)
    calls = len(fake.calls)
    sync(settings, conn, fake)
    assert len(fake.calls) == calls


# One folder pair per emulator; whole library in RomM's folders, shelf as a collection.


@pytest.fixture
def library(tmp_path, synthetic_dat, disagreeing_fbneo_dat):
    """MAME alpha + delta and FBNeo betafb + fbonly with BIOS rows; tom's shelf holds alpha and
    betafb."""
    library_dir = tmp_path / "library"
    names = ("roms-mame", "bios-mame", "roms-fbneo", "bios-fbneo")
    folders = {n: tmp_path.joinpath(*n.split("-")) for n in names}  # roms/mame and so on
    for folder in folders.values():
        folder.mkdir(parents=True)
    for name in ("alpha", "delta", "biosx"):
        make_zip(library_dir / DEFAULT_EMULATOR / f"{name}.zip", chips_for(name))
    for name in ("betafb", "fbonly", "biosx"):
        make_zip(library_dir / FBNEO / f"{name}.zip", fbneo_chips_for(name))
    settings = Settings(
        drop_dir=tmp_path / "drop",
        library_dir=library_dir,
        db_path=tmp_path / "c.db",
        dat_path=synthetic_dat,
        metadata_dir=tmp_path / "meta",
        shelf_dir=folders["roms-mame"],
        bios_dir=folders["bios-mame"],
        fbneo_dat_path=disagreeing_fbneo_dat,
        fbneo_shelf_dir=folders["roms-fbneo"],
        fbneo_bios_dir=folders["bios-fbneo"],
        romm_url="http://romm:8080",
        romm_token="rmm_t",
    )
    conn = connect(settings.db_path)
    add_game(conn, "alpha")
    add_game(conn, "delta")
    add_game(conn, "biosx", is_bios=1)
    add_game(conn, "betafb", emulator=FBNEO, family="beta")
    add_game(conn, "fbonly", emulator=FBNEO)
    add_game(conn, "biosx", emulator=FBNEO, is_bios=1)
    choose_emulator(conn, "beta", FBNEO)
    choose_emulator(conn, "fbonly", FBNEO)
    save_persona(conn, Persona("tom", language=None))
    with conn:
        conn.executemany(
            "INSERT INTO shelf (persona, emulator, set_name, placed_at) VALUES ('tom', ?, ?, 'x')",
            [(DEFAULT_EMULATOR, "alpha"), (FBNEO, "betafb")],
        )
    set_tv_persona(conn, "tom")
    return settings, conn, folders


def fake_romm(published, **kw):
    """A RomM whose `mame` and `fbneo` platforms read RomM's folders when scanned."""
    reads = {MAME_ID: published["roms-mame"], FBNEO_ID: published["roms-fbneo"]}
    kw.setdefault("folders", reads)
    platforms = [{"id": MAME_ID, "fs_slug": "mame"}, {"id": FBNEO_ID, "fs_slug": "fbneo"}]
    return FakeRomm(platforms=platforms, **kw)


def test_every_verified_set_is_published_bios_sets_to_the_bios_folders(library):
    settings, conn, folders = library
    publish_tv(settings, conn)
    assert contents(folders["roms-mame"]) == ["alpha.zip", "delta.zip"]
    assert contents(folders["bios-mame"]) == ["biosx.zip"]
    assert contents(folders["roms-fbneo"]) == ["betafb.zip", "fbonly.zip"]
    assert contents(folders["bios-fbneo"]) == ["biosx.zip"]
    for emulator, bios in ((DEFAULT_EMULATOR, "bios-mame"), (FBNEO, "bios-fbneo")):
        assert same_file(folders[bios] / "biosx.zip", settings.library_dir / emulator / "biosx.zip")
    assert same_file(
        folders["roms-fbneo"] / "betafb.zip", settings.library_dir / FBNEO / "betafb.zip"
    )


def test_a_game_chosen_for_fbneo_is_published_without_its_mame_sets(library):
    """Heavy Barrel on the TV, 2026-11-25: the FBNeo set and both MAME sets were all in RomM."""
    settings, conn, folders = library
    choose_emulator(conn, "beta", DEFAULT_EMULATOR)
    for name in ("beta", "betaw"):
        make_zip(settings.library_dir / DEFAULT_EMULATOR / f"{name}.zip", chips_for("beta"))
        add_game(conn, name, family="beta")
    publish_tv(settings, conn)
    assert contents(folders["roms-mame"]) == ["alpha.zip", "beta.zip", "betaw.zip", "delta.zip"]
    assert contents(folders["roms-fbneo"]) == ["fbonly.zip"]
    choose_emulator(conn, "beta", FBNEO)
    result = publish_tv(settings, conn)
    assert result.added == ["betafb"]
    assert result.removed == ["beta", "betaw"]
    assert contents(folders["roms-mame"]) == ["alpha.zip", "delta.zip"]
    assert contents(folders["roms-fbneo"]) == ["betafb.zip", "fbonly.zip"]


def test_switching_a_game_back_to_mame_unlinks_its_fbneo_set(library):
    settings, conn, folders = library
    make_zip(settings.library_dir / DEFAULT_EMULATOR / "beta.zip", chips_for("beta"))
    add_game(conn, "beta", family="beta")
    publish_tv(settings, conn)
    assert contents(folders["roms-mame"]) == ["alpha.zip", "delta.zip"]
    assert contents(folders["roms-fbneo"]) == ["betafb.zip", "fbonly.zip"]
    choose_emulator(conn, "beta", DEFAULT_EMULATOR)
    result = publish_tv(settings, conn)
    assert result.added == ["beta"]
    assert result.removed == ["betafb"]
    assert contents(folders["roms-mame"]) == ["alpha.zip", "beta.zip", "delta.zip"]
    assert contents(folders["roms-fbneo"]) == ["fbonly.zip"]
    assert (settings.library_dir / FBNEO / "betafb.zip").exists()


def test_removing_choice_of_fbneo_only_game_unlinks_its_fbneo_set(library):
    settings, conn, folders = library
    publish_tv(settings, conn)
    assert contents(folders["roms-fbneo"]) == ["betafb.zip", "fbonly.zip"]
    choose_emulator(conn, "fbonly", DEFAULT_EMULATOR)
    result = publish_tv(settings, conn)
    assert result.removed == ["fbonly"]
    assert contents(folders["roms-fbneo"]) == ["betafb.zip"]
    assert (settings.library_dir / FBNEO / "fbonly.zip").exists()


def test_a_game_chosen_for_fbneo_keeps_its_mame_sets_until_fbneo_has_folders(library):
    settings, conn, folders = library
    make_zip(settings.library_dir / DEFAULT_EMULATOR / "beta.zip", chips_for("beta"))
    add_game(conn, "beta", family="beta")
    choose_emulator(conn, "beta", FBNEO)
    mame_only = dataclasses.replace(settings, fbneo_shelf_dir=None, fbneo_bios_dir=None)
    publish_tv(mame_only, conn)
    assert contents(folders["roms-mame"]) == ["alpha.zip", "beta.zip", "delta.zip"]


def test_a_set_that_left_the_library_is_unlinked(library):
    settings, conn, folders = library
    publish_tv(settings, conn)
    with conn:
        conn.execute("DELETE FROM games WHERE set_name = 'delta'")
    result = publish_tv(settings, conn)
    assert result.removed == ["delta"]
    assert contents(folders["roms-mame"]) == ["alpha.zip"]
    assert (settings.library_dir / DEFAULT_EMULATOR / "delta.zip").exists()


@pytest.mark.parametrize("stranger_in", ["roms-fbneo", "bios-fbneo", "roms-mame", "bios-mame"])
def test_a_stranger_in_any_folder_stops_every_folder_changing(library, stranger_in):
    settings, conn, folders = library
    (folders[stranger_in] / "hand-placed.zip").write_bytes(b"not ours")
    with pytest.raises(PublishError):
        preflight(settings)
    with pytest.raises(PublishError):
        publish_tv(settings, conn)
    for name, folder in folders.items():
        assert contents(folder) == (["hand-placed.zip"] if name == stranger_in else [])


def test_without_fbneo_folders_only_mames_are_published(library):
    settings, conn, folders = library
    mame_only = dataclasses.replace(settings, fbneo_shelf_dir=None, fbneo_bios_dir=None)
    publish_tv(mame_only, conn)
    assert contents(folders["roms-mame"]) == ["alpha.zip", "delta.zip"]
    assert contents(folders["roms-fbneo"]) == [] and contents(folders["bios-fbneo"]) == []


def test_fbneo_folders_alone_publish_fbneos_entries(library):
    settings, conn, folders = library
    fbneo_only = dataclasses.replace(settings, shelf_dir=None, bios_dir=None)
    publish_tv(fbneo_only, conn)
    assert contents(folders["roms-mame"]) == []
    assert contents(folders["roms-fbneo"]) == ["betafb.zip", "fbonly.zip"]


def test_the_tv_shows_fbneo_only_with_fbneo_folders(library):
    settings = library[0]
    assert shown_emulators(settings) == {DEFAULT_EMULATOR, FBNEO}
    mame_only = dataclasses.replace(settings, fbneo_shelf_dir=None, fbneo_bios_dir=None)
    assert shown_emulators(mame_only) == {DEFAULT_EMULATOR}
    nothing = dataclasses.replace(mame_only, shelf_dir=None, bios_dir=None)
    assert shown_emulators(nothing) == {DEFAULT_EMULATOR}


def test_romm_hears_once_per_emulator_on_the_platform_named_after_its_folder(library):
    settings, conn, folders = library
    fake = fake_romm(folders)
    published = publish_tv(settings, conn)
    assert published.changed
    tell_romm(settings, conn, romm_client(fake))
    assert scanned_platforms(fake) == ["mame", "fbneo"]
    assert not romm_pending(conn)


def test_romm_still_pending_when_one_platform_fails_and_every_one_is_tried(library):
    settings, conn, folders = library
    publish_tv(settings, conn)

    class FlakyClient:
        def __init__(self, failing=()):
            self.scanned, self.failing = [], set(failing)

        def scan_platform(self, slug):
            if slug in self.failing:
                raise OSError("RomM is down")
            self.scanned.append(slug)

    flaky = FlakyClient(failing={"mame"})
    with pytest.raises(OSError):
        tell_romm(settings, conn, flaky)
    assert flaky.scanned == ["fbneo"]
    assert romm_pending(conn)
    fake = fake_romm(folders)
    tell_romm(settings, conn, romm_client(fake))
    assert scanned_platforms(fake) == ["mame", "fbneo"] and not romm_pending(conn)


def test_without_fbneo_folders_romm_hears_about_mames_platform_only(library):
    settings, conn, folders = library
    mame_only = dataclasses.replace(settings, fbneo_shelf_dir=None, fbneo_bios_dir=None)
    fake = fake_romm(folders)
    sync(mame_only, conn, fake)
    assert scanned_platforms(fake) == ["mame"]
    assert fake.members(COLLECTION) == ids(fake, (MAME_ID, "alpha"))


def test_the_collection_is_created_public_and_holds_exactly_the_shelf(library):
    settings, conn, folders = library
    fake = fake_romm(folders)
    sync(settings, conn, fake)
    assert len(fake.roms) == 4  # the whole library is in RomM
    assert fake.members(COLLECTION) == ids(fake, (MAME_ID, "alpha"), (FBNEO_ID, "betafb"))
    assert [(c["name"], c["is_public"]) for c in fake.collections] == [(COLLECTION, True)]
    assert not romm_pending(conn)


def test_a_collection_of_that_name_is_reused(library):
    settings, conn, folders = library
    mine = {"id": 50, "name": COLLECTION, "rom_ids": [999], "is_public": False}
    fake = fake_romm(folders, collections=[mine])
    sync(settings, conn, fake)
    assert [c["id"] for c in fake.collections] == [50]
    assert not [u for m, u, _b in fake.calls if m == "POST" and u.endswith("/api/collections")]
    assert fake.members(COLLECTION) == ids(fake, (MAME_ID, "alpha"), (FBNEO_ID, "betafb"))


def test_a_shelf_change_alone_reaches_the_collection_and_moves_no_file(library):
    settings, conn, folders = library
    fake = fake_romm(folders)
    sync(settings, conn, fake)
    before = {name: contents(folder) for name, folder in folders.items()}
    shelve_only(conn, (DEFAULT_EMULATOR, "delta"), (FBNEO, "betafb"))
    assert not publish_tv(settings, conn).changed
    assert romm_pending(conn)
    tell_romm(settings, conn, romm_client(fake))
    assert fake.members(COLLECTION) == ids(fake, (MAME_ID, "delta"), (FBNEO_ID, "betafb"))
    assert {name: contents(folder) for name, folder in folders.items()} == before
    assert not romm_pending(conn)


def test_an_unchanged_shelf_asks_romm_nothing(library):
    settings, conn, folders = library
    fake = fake_romm(folders)
    sync(settings, conn, fake)
    asked = len(fake.calls)
    sync(settings, conn, fake)
    assert len(fake.calls) == asked


def test_changing_romm_collection_marks_collection_behind_and_syncs_new_collection(library):
    settings, conn, folders = library
    fake = fake_romm(folders)
    sync(settings, conn, fake)
    assert not romm_pending(conn)

    renamed = dataclasses.replace(settings, romm_collection="Living Room Shelf")
    assert not publish_tv(renamed, conn).changed
    assert romm_pending(conn)
    tell_romm(renamed, conn, romm_client(fake))
    assert fake.members("Living Room Shelf") == ids(fake, (MAME_ID, "alpha"), (FBNEO_ID, "betafb"))
    assert not romm_pending(conn)


def test_romm_is_never_asked_to_purge_missing_roms(library):
    settings, conn, folders = library
    fake = fake_romm(folders)
    sync(settings, conn, fake)
    shelve_only(conn, (DEFAULT_EMULATOR, "delta"))
    sync(settings, conn, fake)
    with conn:
        conn.execute("DELETE FROM games WHERE set_name = 'fbonly'")  # a file leaves RomM's folder
    sync(settings, conn, fake)
    assert sum(u.endswith("/api/tasks/scan") for _m, u, _b in fake.calls) == 6
    assert fake.cleanups() == []
    assert any(r["fs_name"] == "fbonly.zip" and r["missing_from_fs"] for r in fake.roms)


def test_an_fbneo_set_is_found_on_fbneos_platform_not_as_mames_namesake(library):
    settings, conn, folders = library
    # MAME 2003-Plus alpha and FBNeo alpha: one name, two different games.
    make_zip(settings.library_dir / FBNEO / "alpha.zip", fbneo_chips_for("alpha"))
    add_game(conn, "alpha", emulator=FBNEO, family="gamma")
    choose_emulator(conn, "gamma", FBNEO)
    shelve_only(conn, (FBNEO, "alpha"), (FBNEO, "betafb"))
    fake = fake_romm(folders)
    sync(settings, conn, fake)
    mame_alpha, fbneo_alpha = ids(fake, (MAME_ID, "alpha")), ids(fake, (FBNEO_ID, "alpha"))
    assert mame_alpha != fbneo_alpha
    assert fake.members(COLLECTION) == fbneo_alpha | ids(fake, (FBNEO_ID, "betafb"))


def test_a_shelved_set_romm_does_not_list_is_named_and_the_collection_is_left_alone(library):
    settings, conn, folders = library
    mine = {"id": 50, "name": COLLECTION, "rom_ids": [999]}
    fake = fake_romm(folders, folders={MAME_ID: folders["roms-mame"]}, collections=[mine])
    with pytest.raises(RommError, match="fbneo/betafb"):
        sync(settings, conn, fake)
    assert fake.members(COLLECTION) == {999}
    assert not [u for _m, u, _b in fake.calls if "/api/collections" in u]
    assert romm_pending(conn)


def test_a_failed_scan_leaves_the_collection_alone(library):
    settings, conn, folders = library
    fake = fake_romm(folders, scan_states=("started", "failed"))
    with pytest.raises(RommError, match="failed"):
        sync(settings, conn, fake)
    assert not [u for _m, u, _b in fake.calls if "/api/collections" in u]
    assert romm_pending(conn)


@pytest.mark.parametrize("forbidden", ["/api/roms", "/api/collections"])
def test_a_token_without_the_new_scopes_changes_nothing_until_it_has_them(library, forbidden):
    settings, conn, folders = library
    fake = fake_romm(folders, forbid={forbidden})
    shelf = shelf_rows(conn)
    with pytest.raises(HTTPError):
        sync(settings, conn, fake)
    assert romm_pending(conn) and shelf_rows(conn) == shelf
    assert fake.members(COLLECTION) == set()
    fake.forbid.clear()
    sync(settings, conn, fake)
    assert fake.members(COLLECTION) == ids(fake, (MAME_ID, "alpha"), (FBNEO_ID, "betafb"))
    assert not romm_pending(conn) and shelf_rows(conn) == shelf
