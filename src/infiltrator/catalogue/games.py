"""Rebuild the games table from the verified library. Human tables are untouched.

One row per set per emulator, from that emulator's library folder and DAT. The columns that come
from MAME-only data (the metadata files, and the DAT's players, control and buttons, which
FBNeo's list lacks) are MAME 2003-Plus's. An FBNeo set stands in for a MAME game: it is
catalogued under that game's family and borrows its title and those columns from the game's MAME
row, so a person sees one game whichever emulator runs it. When the library holds no MAME set of
that game (the files on hand suit FBNeo only), they come from MAME's DAT and the metadata files
instead: the game is still a MAME family, known by the same title and the same controls. An FBNeo
set that shares no ROM with any MAME game keeps its own family and leaves those columns empty.
"""

import sqlite3
from collections.abc import Mapping
from pathlib import Path

from infiltrator.catalogue import utcnow
from infiltrator.catalogue.arrivals import record_arrivals
from infiltrator.dat import DEFAULT_EMULATOR, Dat, Game
from infiltrator.library import emulator_dir
from infiltrator.metadata import SetMeta
from infiltrator.names import title
from infiltrator.rebuild import bios_ready, set_is_valid
from infiltrator.standins import fbneo_only_family_of, stands_in_for

IDENTITY_COLUMNS = (
    "emulator, set_name, parent, family, description, title, year, manufacturer, is_bios, path, "
    "synced_at, size_bytes, bios_set"
)
PLAY_COLUMNS = (
    "language, mature, genre, players, control, buttons, quality_tier, "
    "a11y_one_button, a11y_stick_only"
)


def verified_sets(folder: Path, dat: Dat) -> list[Game]:
    """The sets in one emulator's folder that its DAT recognises, whole, with their BIOS."""
    games = []
    for path in sorted(folder.glob("*.zip")):
        game = dat.games.get(path.stem)
        if (
            game is not None
            and set_is_valid(path, dat.required_roms(game))
            and bios_ready(game, dat, folder)
        ):
            games.append(game)
    return games


def _bios_name(game: Game, dat: Dat) -> str | None:
    bios = dat.bios_of(game)
    return bios.name if bios else None


def _identity(game: Game, dat: Dat, path: Path, now: str, family: str | None = None) -> tuple:
    """What the set is, where it is, and what holding it costs: its own bytes and its BIOS's."""
    return (
        dat.emulator,
        game.name,
        game.cloneof,
        family or dat.family(game),
        game.description,
        title(game.description),
        game.year,
        game.manufacturer,
        int(game.is_bios),
        str(path),
        now,
        path.stat().st_size,
        _bios_name(game, dat),
    )


def _play(game: Game, meta: SetMeta) -> tuple:
    """Who and what can play it, from MAME 2003-Plus's DAT and the metadata files."""
    joystick = (game.control or "").startswith("joy")
    players = meta.players or (f"{game.players}P" if game.players else None)
    return (
        meta.language,
        None if meta.mature is None else int(meta.mature),
        meta.genre,
        players,
        game.control,
        game.buttons,
        meta.quality_tier,
        int(joystick and game.buttons <= 1),
        int(joystick and game.buttons == 0),
    )


def _insert(conn: sqlite3.Connection, columns: str, rows: list[tuple]) -> None:
    marks = ", ".join("?" * len(columns.split(",")))
    conn.executemany(f"INSERT INTO games ({columns}) VALUES ({marks})", rows)


def _sync_mame(
    conn: sqlite3.Connection, folder: Path, dat: Dat, meta: Mapping[str, SetMeta], now: str
) -> list[Game]:
    games = verified_sets(folder, dat)
    rows = [
        _identity(g, dat, folder / f"{g.name}.zip", now) + _play(g, meta.get(g.name, SetMeta()))
        for g in games
    ]
    _insert(conn, f"{IDENTITY_COLUMNS}, {PLAY_COLUMNS}", rows)
    return games


BORROWED = ("title", *(c.strip() for c in PLAY_COLUMNS.split(",")))
NOTHING_BORROWED = (None,) * (len(BORROWED) - 1)


def _mame_row(conn: sqlite3.Connection, family: str) -> sqlite3.Row | None:
    """A MAME game's own row: the family's parent if it is in the library, else its lowest name."""
    return conn.execute(
        f"SELECT {', '.join(BORROWED)} FROM games "
        "WHERE emulator = ? AND family = ? AND is_bios = 0 "
        "ORDER BY set_name = family DESC, set_name LIMIT 1",
        (DEFAULT_EMULATOR, family),
    ).fetchone()


def _from_the_lists(mame: Dat, meta: Mapping[str, SetMeta], family: str) -> tuple | None:
    """A MAME game's title and play columns from its DAT and metadata: one not in the library."""
    game = mame.games.get(family)
    if game is None:
        return None
    return (title(game.description), *_play(game, meta.get(family, SetMeta())))


def _borrowed(
    conn: sqlite3.Connection, mame: Dat, meta: Mapping[str, SetMeta], family: str | None
) -> tuple | None:
    """The title and play columns of the MAME game a set stands in for: its library row's, or
    the lists' when the library has no MAME set of it; None for a set that stands in for nothing."""
    if family is None:
        return None
    row = _mame_row(conn, family)
    return tuple(row) if row is not None else _from_the_lists(mame, meta, family)


def _standing_in(identity: tuple, borrowed: tuple | None) -> tuple:
    """A set's row, with the title and play columns of the MAME game it stands in for, if any."""
    if borrowed is None:
        return identity + NOTHING_BORROWED
    title_at = IDENTITY_COLUMNS.split(", ").index("title")
    return identity[:title_at] + borrowed[:1] + identity[title_at + 1 :] + borrowed[1:]


def _native_play(meta: SetMeta) -> tuple:
    """Metadata-file play columns for an FBNeo-only game (FBNeo's DAT lacks control/buttons)."""
    return (
        meta.language,
        None if meta.mature is None else int(meta.mature),
        meta.genre,
        meta.players,
        None,
        None,
        meta.quality_tier,
        None,
        None,
    )


def _sync_other(
    conn: sqlite3.Connection,
    folder: Path,
    dat: Dat,
    now: str,
    mame: Dat | None,
    meta: Mapping[str, SetMeta],
    other_meta: Mapping[str, SetMeta] | None = None,
) -> list[Game]:
    """Each set under the MAME family it stands in for, or its own FBNeo-only family."""
    games = verified_sets(folder, dat)
    family_of = stands_in_for(mame, dat) if games and mame is not None else {}
    native_of = fbneo_only_family_of(mame, dat) if games and mame is not None else {}
    own_meta = other_meta or {}
    rows = []
    for g in games:
        mame_family = family_of.get(g.name)  # never a BIOS: those stand in for nothing
        if mame_family is not None:
            identity = _identity(g, dat, folder / f"{g.name}.zip", now, mame_family)
            rows.append(_standing_in(identity, _borrowed(conn, mame, meta, mame_family)))
        else:
            family = native_of.get(g.name)
            identity = _identity(g, dat, folder / f"{g.name}.zip", now, family)
            play = NOTHING_BORROWED if g.is_bios else _native_play(own_meta.get(g.name, SetMeta()))
            rows.append(identity + play)
    _insert(conn, f"{IDENTITY_COLUMNS}, {PLAY_COLUMNS}", rows)
    return games


def _mame_first(dats: Mapping[str, Dat]) -> list[str]:
    """Other emulators' rows borrow from MAME 2003-Plus's, so those go in first."""
    return sorted(dats, key=lambda emulator: emulator != DEFAULT_EMULATOR)


def sync_games(
    conn: sqlite3.Connection,
    library: Path,
    dats: Mapping[str, Dat],
    meta: Mapping[str, SetMeta],
    *,
    other_meta: Mapping[str, Mapping[str, SetMeta]] | None = None,
) -> int:
    """Replace the games table with every verified set of every emulator; returns the count.

    `meta` is the MAME 2003-Plus metadata (see `metadata.load_metadata`).
    `other_meta` is optional per-emulator direct metadata for sets with no MAME family.
    """
    now = utcnow()
    count = 0
    with conn:
        conn.execute("DELETE FROM games")
        for emulator in _mame_first(dats):
            dat, folder = dats[emulator], emulator_dir(library, emulator)
            if emulator == DEFAULT_EMULATOR:
                games = _sync_mame(conn, folder, dat, meta, now)
            else:
                games = _sync_other(
                    conn,
                    folder,
                    dat,
                    now,
                    dats.get(DEFAULT_EMULATOR),
                    meta,
                    (other_meta or {}).get(emulator),
                )
            record_arrivals(conn, emulator, {g.name: folder / f"{g.name}.zip" for g in games})
            count += len(games)
    return count


def library_sets(conn: sqlite3.Connection, emulator: str) -> tuple[list[sqlite3.Row], list[str]]:
    """(games, BIOS sets): every verified set of one emulator, as the last sync found them.

    Each game is a row with its `set_name` and `family`; the BIOS sets are names.
    """
    rows = conn.execute(
        "SELECT set_name, family, is_bios FROM games WHERE emulator = ? ORDER BY set_name",
        (emulator,),
    ).fetchall()
    games = [r for r in rows if not r["is_bios"]]
    return games, [r["set_name"] for r in rows if r["is_bios"]]


def library_counts(conn: sqlite3.Connection) -> dict[str, tuple[int, int]]:
    """Per-emulator counts of (games, BIOS sets) in the catalogue, MAME 2003-Plus first."""
    rows = conn.execute(
        "SELECT emulator, "
        "SUM(CASE WHEN is_bios = 0 THEN 1 ELSE 0 END) AS games, "
        "SUM(CASE WHEN is_bios = 1 THEN 1 ELSE 0 END) AS bios "
        "FROM games GROUP BY emulator"
    ).fetchall()
    ordered = sorted(rows, key=lambda r: (r["emulator"] != DEFAULT_EMULATOR, r["emulator"]))
    return {r["emulator"]: (r["games"], r["bios"]) for r in ordered}


def family_titles(conn: sqlite3.Connection) -> dict[str, str]:
    """Family → title, preferring MAME 2003-Plus, then the family parent, then lowest set."""
    rows = conn.execute(
        "SELECT family, title FROM games WHERE is_bios = 0 AND title IS NOT NULL "
        "ORDER BY emulator != ?, set_name != family, parent IS NOT NULL, set_name",
        (DEFAULT_EMULATOR,),
    )
    titles: dict[str, str] = {}
    for row in rows:
        titles.setdefault(row["family"], row["title"])
    return titles
