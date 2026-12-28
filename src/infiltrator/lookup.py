"""Find games, families, titles and saved tuning in the catalogue."""

import sqlite3
from dataclasses import dataclass

from infiltrator.catalogue.emulators import emulator_choices
from infiltrator.catalogue.games import family_titles
from infiltrator.catalogue.tuning import list_tuning
from infiltrator.config import Settings
from infiltrator.dat import DEFAULT_EMULATOR
from infiltrator.dats import load_dats
from infiltrator.names import Key, set_label
from infiltrator.personas import CHOOSABLE
from infiltrator.standins import families_titled, fbneo_only_families_titled


@dataclass(frozen=True)
class TuningEntry:
    """One row for `tune list`: a saved control tuning, an emulator choice, or both."""

    title: str
    set_name: str
    emulator: str | None
    device: str | None
    settings: str | None


def set_titles(conn: sqlite3.Connection) -> dict[Key, str]:
    """`(emulator, set_name)` → title, for every catalogued set."""
    rows = conn.execute("SELECT emulator, set_name, title FROM games")
    return {(r["emulator"], r["set_name"]): r["title"] for r in rows}


def label_titles(conn: sqlite3.Connection) -> dict[str, str]:
    """Set label → title, every emulator's, keyed as `set_label` names a set."""
    return {set_label(emu, name): title for (emu, name), title in set_titles(conn).items()}


def set_for_title(conn: sqlite3.Connection, game_title: str) -> str | None:
    """The MAME 2003-Plus set a person means by this title: shelved, then parent, then name."""
    rows = conn.execute(
        "SELECT g.set_name, g.parent, EXISTS(SELECT 1 FROM shelf s "
        "WHERE s.emulator = g.emulator AND s.set_name = g.set_name) AS shelved "
        "FROM games g WHERE g.emulator = ? AND g.title = ? COLLATE NOCASE",
        (DEFAULT_EMULATOR, game_title),
    ).fetchall()
    if not rows:
        return None
    best = min(rows, key=lambda r: (not r["shelved"], r["parent"] is not None, r["set_name"]))
    return best["set_name"]


def choosable_for_title(conn: sqlite3.Connection, game_title: str) -> Key | None:
    """The choosable set a person means by this title (MAME, or a chosen FBNeo-only game)."""
    wanted = game_title.casefold()
    rows = [
        r
        for r in conn.execute(CHOOSABLE, {"mame": DEFAULT_EMULATOR}).fetchall()
        if (r["title"] or "").casefold() == wanted
    ]
    if not rows:
        return None
    shelved = {
        (r["emulator"], r["set_name"])
        for r in conn.execute("SELECT emulator, set_name FROM shelf").fetchall()
    }
    best = min(
        rows,
        key=lambda r: (
            (r["emulator"], r["set_name"]) not in shelved,
            r["emulator"] != DEFAULT_EMULATOR,
            r["parent"] is not None,
            r["set_name"],
        ),
    )
    return (best["emulator"], best["set_name"])


def family_of(conn: sqlite3.Connection, set_name: str, emulator: str = DEFAULT_EMULATOR) -> str:
    """The game a catalogued set is a version of."""
    row = conn.execute(
        "SELECT family FROM games WHERE emulator = ? AND set_name = ?",
        (emulator, set_name),
    ).fetchone()
    return row["family"]


def on_emulator(conn: sqlite3.Connection, family: str, emulator: str) -> bool:
    """Whether the catalogue holds a verified non-BIOS set of this family for this emulator."""
    row = conn.execute(
        "SELECT 1 FROM games WHERE emulator = ? AND family = ? AND is_bios = 0",
        (emulator, family),
    ).fetchone()
    return row is not None


def tuning_entries(conn: sqlite3.Connection) -> list[TuningEntry]:
    """Every tuned or emulator-switched game, ready to display."""
    by_set = {
        (r["emulator"], r["set_name"]): (r["family"], r["title"])
        for r in conn.execute("SELECT emulator, set_name, family, title FROM games")
    }
    by_family = family_titles(conn)
    choices = emulator_choices(conn)
    entries: list[TuningEntry] = []
    seen_families: set[str] = set()
    for row in list_tuning(conn):
        info = by_set.get((row["emulator"], row["set_name"]))
        family = info[0] if info else row["set_name"]
        name = (info[1] if info and info[1] else None) or by_family.get(family) or row["set_name"]
        seen_families.add(family)
        entries.append(
            TuningEntry(name, row["set_name"], choices.get(family), row["device"], row["settings"])
        )
    for family, chosen in choices.items():
        if family not in seen_families:
            entries.append(TuningEntry(by_family.get(family, family), family, chosen, None, None))
    return sorted(entries, key=lambda e: (e.title.casefold(), e.device or "", e.set_name))


def _match_tuned(
    conn: sqlite3.Connection, names: set[str], families: set[str]
) -> tuple[list[Key], set[str]]:
    names_cf = {n.casefold() for n in names}
    families_cf = {f.casefold() for f in families}
    tuning_keys = sorted(
        {
            (r["emulator"], r["set_name"])
            for r in list_tuning(conn)
            if r["set_name"].casefold() in names_cf
        }
    )
    matched_families = {f for f in emulator_choices(conn) if f.casefold() in families_cf}
    return tuning_keys, matched_families


def tuned_targets(
    config: Settings, conn: sqlite3.Connection, game: str
) -> tuple[list[Key], set[str]]:
    """Find saved control_tuning keys and game_emulators families for a title or set name."""
    rows = conn.execute(
        "SELECT emulator, set_name, family FROM games "
        "WHERE title = ? COLLATE NOCASE "
        "OR (emulator = ? AND set_name = ? COLLATE NOCASE) "
        "OR family = ? COLLATE NOCASE",
        (game, DEFAULT_EMULATOR, game, game),
    ).fetchall()
    families = {r["family"] for r in rows} | {game}
    names = {r["set_name"] for r in rows if r["emulator"] == DEFAULT_EMULATOR} | families
    tuning_keys, matched_families = _match_tuned(conn, names, families)
    if tuning_keys or matched_families:
        return tuning_keys, matched_families
    try:
        dats = load_dats(config)
        mame = dats[DEFAULT_EMULATOR]
        dat_families = set(families_titled(mame, game))
        for emu, dat in dats.items():
            if emu != DEFAULT_EMULATOR:
                dat_families |= fbneo_only_families_titled(mame, dat, game)
    except Exception:
        return [], set()
    return _match_tuned(conn, dat_families, dat_families)
