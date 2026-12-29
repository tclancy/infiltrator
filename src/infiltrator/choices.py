"""Emulator choices: building chosen sets, sieving held ones, and reporting missing BIOS."""

import sqlite3
from collections.abc import Mapping

from infiltrator.catalogue.emulators import emulator_choices, families_on
from infiltrator.catalogue.games import sync_games
from infiltrator.config import Settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO, IS_BIOS, Dat
from infiltrator.dats import Wanted, load_dats, wanted_for
from infiltrator.library import emulator_dir, move_flat_library
from infiltrator.lookup import on_emulator
from infiltrator.metadata import load_direct_metadata, load_metadata
from infiltrator.rebuild import bios_ready
from infiltrator.sieve import rebuild_library, run_sieve
from infiltrator.standins import (
    families_titled,
    fbneo_only_families_titled,
    sets_for_family,
    standins,
)
from infiltrator.tv import sync_tv


def wanted_sets(dats: Mapping[str, Dat], conn: sqlite3.Connection) -> Wanted:
    """What to build: every MAME 2003-Plus set, and the FBNeo sets of games chosen for it."""
    return wanted_for(dats, families_on(conn, FBNEO))


def sync_library(settings: Settings, dats: Mapping[str, Dat], conn: sqlite3.Connection) -> int:
    """Load metadata and sync the games table from the verified library."""
    meta = load_metadata(settings.metadata_dir, dats[DEFAULT_EMULATOR])
    other_meta = {
        emulator: load_direct_metadata(settings.metadata_dir, dat)
        for emulator, dat in dats.items()
        if emulator != DEFAULT_EMULATOR
    }
    return sync_games(conn, settings.library_dir, dats, meta, other_meta=other_meta)


def emulator_refusal(settings: Settings, emulator: str) -> str | None:
    """Why a game can't be put on this emulator here; None when it can."""
    if emulator not in IS_BIOS:
        return f"No emulator called {emulator}. Try: {', '.join(IS_BIOS)}"
    if emulator == FBNEO and settings.fbneo_dat_path is None:
        return "FBNeo isn't set up here."
    return None


def family_held_for(settings: Settings, game_title: str, emulator: str | None) -> str | None:
    """The game so titled that only another emulator's set list can make a set of.

    Checks MAME games with a stand-in on `emulator` first, then games that exist only on
    `emulator` with no MAME family at all.
    """
    if emulator in (None, DEFAULT_EMULATOR):
        return None
    dats = load_dats(settings)
    mame, other = dats[DEFAULT_EMULATOR], dats[emulator]
    families = families_titled(mame, game_title)
    found = min(standins(mame, other, families), default=None)
    if found is not None:
        return found
    return min(fbneo_only_families_titled(mame, other, game_title), default=None)


def awaited_bios(
    settings: Settings, dats: Mapping[str, Dat], family: str, emulator: str
) -> list[str]:
    """The BIOS sets this game's sets on an emulator need and the library does not hold."""
    if emulator == DEFAULT_EMULATOR or emulator not in dats:
        return []
    dat, folder = dats[emulator], emulator_dir(settings.library_dir, emulator)
    names = sets_for_family(dats[DEFAULT_EMULATOR], dat, family)
    waiting = [dat.games[n] for n in names if not bios_ready(dat.games[n], dat, folder)]
    return sorted({dat.bios_of(g).name for g in waiting})


def bios_note(emulator: str, bios: list[str]) -> str:
    files = ", ".join(f"{name}.zip" for name in bios)
    return f"needs a BIOS for {emulator}: put {files} in the drop folder."


def awaited_bios_notes(settings: Settings, conn: sqlite3.Connection, game_title: str) -> list[str]:
    """After a refusal: if the game so titled is only waiting for a BIOS, say which."""
    try:
        dats = load_dats(settings)
        mame = dats[DEFAULT_EMULATOR]
        families = set(families_titled(mame, game_title))
        for emu, dat in dats.items():
            if emu != DEFAULT_EMULATOR:
                families |= fbneo_only_families_titled(mame, dat, game_title)
        notes = []
        for family, emulator in emulator_choices(conn).items():
            if family not in families:
                continue
            bios = awaited_bios(settings, dats, family, emulator)
            if bios:
                notes.append(f"{game_title} {bios_note(emulator, bios)}")
        return notes
    except Exception:
        return []  # the refusal has been said; a note that can't be worked out adds nothing


def not_yet_note(
    settings: Settings,
    family: str,
    emulator: str,
    *,
    dats: Mapping[str, Dat] | None = None,
) -> str:
    """Why a newly chosen emulator doesn't have a verified set for this family yet."""
    loaded = load_dats(settings) if dats is None else dats
    bios = awaited_bios(settings, loaded, family, emulator)
    if bios:
        return f"Not on {emulator} yet: it {bios_note(emulator, bios)}"
    return f"Not on {emulator} yet: the next sieve builds it once its chips are in."


def build_choices(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    dats: Mapping[str, Dat] | None = None,
) -> None:
    """Build chosen FBNeo sets from chips the library already holds and sync the catalogue.

    The drop folder is not read, so nobody has to wait for the sieve timer when the library
    already has the chips.
    """
    move_flat_library(settings.library_dir)
    loaded = load_dats(settings) if dats is None else dats
    if FBNEO in loaded:
        rebuild_library(settings, loaded, {FBNEO: wanted_sets(loaded, conn)[FBNEO]})
    sync_library(settings, loaded, conn)


def sieve_choices(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    settle_seconds: float = 5.0,
    dats: Mapping[str, Dat] | None = None,
) -> None:
    """A sieve now, for a chosen game whose chips are still in the drop folder.

    Does not catch `DropFolderBusy`: callers decide how to handle an active download.
    """
    loaded = load_dats(settings) if dats is None else dats
    run_sieve(
        settings,
        loaded,
        wanted=wanted_sets(loaded, conn),
        settle_seconds=settle_seconds,
        on_library_changed=lambda: sync_library(settings, loaded, conn),
    )


def follow_choice(
    settings: Settings,
    conn: sqlite3.Connection,
    family: str,
    emulator: str,
    *,
    settle_seconds: float = 5.0,
) -> str | None:
    """Make an emulator choice real now: build from library, else sieve drop, then sync the TV.

    Returns None when a verified set is on `emulator`, or a note explaining why it isn't yet.
    Lets `DropFolderBusy` and other errors propagate so the CLI can handle them cleanly.
    """
    move_flat_library(settings.library_dir)
    dats = load_dats(settings)
    build_choices(settings, conn, dats=dats)
    if not on_emulator(conn, family, emulator):
        sieve_choices(settings, conn, settle_seconds=settle_seconds, dats=dats)
    sync_tv(settings, dats, conn)
    if on_emulator(conn, family, emulator):
        return None
    return not_yet_note(settings, family, emulator, dats=dats)
