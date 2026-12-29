"""Publish the verified library to RomM's folders and keep the TV's shelf collection.

RomM's folders hold the whole verified library (each game as its chosen emulator's sets) and the
TV persona's shelf is a RomM collection. Nothing is ever purged from RomM.
"""

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from infiltrator.catalogue.arrivals import arrived_keys_since
from infiltrator.catalogue.games import library_sets
from infiltrator.catalogue.tv import (
    demo_since,
    romm_pending,
    romm_shelf,
    set_romm_pending,
    set_romm_shelf,
    tv_persona,
)
from infiltrator.config import Settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO
from infiltrator.library import emulator_dir
from infiltrator.names import Key
from infiltrator.personas import Persona, load_persona
from infiltrator.publish import PublishResult, Target, check_folders, locked, publish_all
from infiltrator.romm import RommClient, RommError
from infiltrator.shelf import (
    current_shelf,
    fill_demo_shelf,
    fill_shelf,
    rotate_if_due,
    settle_emulators,
    stand_ins,
)

Folders = tuple[Path, Path]  # (games, BIOS sets)


def publish_folders(settings: Settings) -> dict[str, Folders]:
    """Each emulator that has RomM folders configured, and those folders."""
    pairs = {
        DEFAULT_EMULATOR: (settings.shelf_dir, settings.bios_dir),
        FBNEO: (settings.fbneo_shelf_dir, settings.fbneo_bios_dir),
    }
    return {e: (shelf, bios) for e, (shelf, bios) in pairs.items() if shelf and bios}


def shown_emulators(settings: Settings) -> frozenset[str]:
    """The emulators whose sets may be shelved: MAME 2003-Plus, and any with folders of its own.

    A game chosen for FBNeo stays on MAME 2003-Plus until FBNeo's folders are configured, so a
    half-configured install shows a game the TV can launch rather than none.
    """
    return frozenset({DEFAULT_EMULATOR, *publish_folders(settings)})


def preflight(settings: Settings) -> None:
    """Raise now, before the shelf changes, if publishing to any folder would refuse later."""
    for emulator, folders in publish_folders(settings).items():
        check_folders(emulator_dir(settings.library_dir, emulator), *folders)


def _chosen_for(stood_in: Mapping[str, Key], family: str) -> str:
    """Which emulator RomM lists this game under: its stand-in's, or MAME 2003-Plus."""
    chosen = stood_in.get(family)
    return chosen[0] if chosen is not None else DEFAULT_EMULATOR


def _shown_games(emulator: str, games: list[sqlite3.Row], stood_in: Mapping[str, Key]) -> list[str]:
    """An emulator's sets RomM should list: only the games whose chosen emulator is this one,
    so RomM has one emulator's copy of a game, not both."""
    return [g["set_name"] for g in games if _chosen_for(stood_in, g["family"]) == emulator]


def _library_targets(settings: Settings, conn: sqlite3.Connection) -> list[Target]:
    """Each emulator with folders: its verified sets, one emulator per game, and its BIOS sets
    in the BIOS folder."""
    stood_in = stand_ins(conn, shown_emulators(settings))
    targets = []
    for emulator, folders in publish_folders(settings).items():
        games, bios = library_sets(conn, emulator)
        shown = _shown_games(emulator, games, stood_in)
        targets.append(Target(emulator_dir(settings.library_dir, emulator), *folders, shown, bios))
    return targets


def publish_tv(settings: Settings, conn: sqlite3.Connection) -> PublishResult | None:
    """Make RomM's folders hold the verified library; None when there's nothing to publish to.

    Each emulator's verified sets (one emulator per game) go to its games folder, and its BIOS
    sets to its BIOS folder. Every folder is checked before any changes, under one lock.
    """
    persona = tv_persona(conn)
    if persona is None or not publish_folders(settings):
        return None
    targets = _library_targets(settings, conn)
    with locked(settings.db_path.parent / "publish.lock"):
        result = publish_all(targets)
    if result.changed or _collection_behind(settings, conn):
        set_romm_pending(conn, True)
    return result


def shelf_on_tv(settings: Settings, conn: sqlite3.Connection) -> dict[str, list[str]]:
    """The TV persona's shelf by RomM platform: each emulator with folders, its shelved sets."""
    persona = tv_persona(conn)
    shelf = current_shelf(conn, persona) if persona else []
    return {
        games.name: sorted(row["set_name"] for row in shelf if row["emulator"] == emulator)
        for emulator, (games, _bios) in publish_folders(settings).items()
    }


def _shelf_key(shelf: dict[str, list[str]], collection: str) -> str:
    return json.dumps({"collection": collection, "shelf": shelf}, sort_keys=True)


def _collection_behind(settings: Settings, conn: sqlite3.Connection) -> bool:
    """Has the shelf or target collection changed since RomM last matched it?"""
    return romm_shelf(conn) != _shelf_key(shelf_on_tv(settings, conn), settings.romm_collection)


def romm_client(settings: Settings) -> RommClient | None:
    if not (settings.romm_url and settings.romm_token):
        return None
    return RommClient(settings.romm_url, settings.romm_token)


def romm_configured(settings: Settings) -> bool:
    """Whether RomM is configured to receive updates."""
    return romm_client(settings) is not None


def romm_platforms(settings: Settings) -> list[str]:
    """One RomM platform per emulator with folders: named after its games folder (`mame`)."""
    return [shelf.name for shelf, _bios in publish_folders(settings).values()]


def shelf_rom_ids(client: RommClient, shelf: dict[str, list[str]]) -> set[int]:
    """The RomM id of every shelved set, from its own platform; raises naming any RomM lacks."""
    ids, unlisted = set(), []
    for platform, sets in shelf.items():
        if not sets:
            continue
        listed = client.roms(client.platform_id(platform))
        ids |= {listed[f"{name}.zip"] for name in sets if f"{name}.zip" in listed}
        unlisted += [f"{platform}/{name}" for name in sets if f"{name}.zip" not in listed]
    if unlisted:
        raise RommError(f"RomM does not list {', '.join(unlisted)}")
    return ids


def sync_collection(settings: Settings, conn: sqlite3.Connection, client: RommClient) -> None:
    """Make the `romm_collection` collection hold exactly the TV's shelf, made if need be.

    Every shelved set is found in RomM before the collection is touched, so a set RomM has not
    listed yet changes nothing.
    """
    name = settings.romm_collection
    shelf = shelf_on_tv(settings, conn)
    rom_ids = shelf_rom_ids(client, shelf)
    collection = client.collection(name) or client.create_collection(name)
    client.set_collection_roms(collection, rom_ids)
    set_romm_shelf(conn, _shelf_key(shelf, name))


def _scan_platforms(settings: Settings, client: RommClient) -> list[Exception]:
    """Scan each platform, trying every one; returns what failed.

    Nothing is purged from RomM: a game keeps its RomM record, its cover and its id.
    """
    failures = []
    for platform in romm_platforms(settings):
        try:
            client.scan_platform(platform)
        except Exception as err:
            failures.append(err)
    return failures


def tell_romm(
    settings: Settings, conn: sqlite3.Connection, client: RommClient | None = None
) -> None:
    """If RomM hasn't heard about the last change, rescan each platform and update the shelf.

    The flag clears only if every scan and the collection update succeeded, so a failure here is
    retried by the next run. The first scan failure is raised after every platform was tried,
    and the collection is left alone unless every scan succeeded.
    """
    client = client or romm_client(settings)
    if client is None or not romm_pending(conn):
        return
    failures = _scan_platforms(settings, client)
    if failures:
        raise failures[0]
    sync_collection(settings, conn, client)
    set_romm_pending(conn, False)


def top_up(settings: Settings, conn: sqlite3.Connection, who: Persona) -> None:
    """Settle the TV shelf's emulators, fill empty slots, and rotate if scheduled and due.

    During a demo, only games new since it began may fill a slot, and scheduled rotation waits.
    """
    shown = shown_emulators(settings)
    settle_emulators(conn, who, shown, budget=settings.budget)
    since = demo_since(conn)
    if since is None:
        fill_shelf(conn, who, settings.shelf_size, emulators=shown, budget=settings.budget)
        if settings.rotate_days is not None:
            rotate_if_due(
                conn,
                who,
                settings.shelf_size,
                settings.rotate_days,
                settings.rotate_count,
                emulators=shown,
                budget=settings.budget,
            )
    else:
        arrived = arrived_keys_since(conn, shown, since)
        fill_demo_shelf(
            conn, who, settings.shelf_size, arrived, emulators=shown, budget=settings.budget
        )


def sync_tv(settings: Settings, conn: sqlite3.Connection) -> None:
    """Fill the TV shelf's empty slots, publish it, and tell RomM anything it missed.

    Every sieve runs this, new games or not, so a publish or a RomM call that
    failed last time is retried until the TV matches the shelf.
    """
    persona = tv_persona(conn)
    if persona is None:
        return
    top_up(settings, conn, load_persona(conn, persona))
    publish_tv(settings, conn)
    tell_romm(settings, conn)
