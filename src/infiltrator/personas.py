"""Who's playing: a few plain answers, saved, that decide which games qualify."""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Literal

from infiltrator.catalogue.a11y import a11y_overrides, effective_a11y_tags
from infiltrator.catalogue.tuning import tuned_sets
from infiltrator.catalogue.tv import tv_persona
from infiltrator.dat import DEFAULT_EMULATOR

_LEGACY_GAMEPAD = frozenset({"joy4way", "joy8way", "doublejoy4way", "doublejoy8way", "stick"})
GAMEPAD = _LEGACY_GAMEPAD | {"only_buttons"}
SPINNERS = frozenset({"dial", "trackball", "paddle"})
LIGHT_GUN = frozenset({"lightgun"})


class PersonaOnTv(Exception):
    """Cannot remove the persona whose shelf is currently on the TV."""


@dataclass(frozen=True)
class Persona:
    name: str
    language: str | None = "English"
    mature_ok: bool = False
    players: Literal["solo", "together", "any"] = "any"
    controls: frozenset[str] = GAMEPAD
    one_handed: bool = False
    a11y_tags: frozenset[str] = field(default_factory=frozenset)
    must_haves: tuple[str, ...] = field(default=())


def save_persona(conn: sqlite3.Connection, p: Persona) -> None:
    data = asdict(p)
    data["controls"] = sorted(p.controls)
    if p.a11y_tags:
        data["a11y_tags"] = sorted(p.a11y_tags)
    else:
        data.pop("a11y_tags")
    data.pop("must_haves")
    data.pop("name")
    with conn:
        conn.execute(
            "INSERT INTO personas (name, data) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET data = excluded.data",
            (p.name, json.dumps(data)),
        )
        conn.execute("DELETE FROM must_haves WHERE persona = ?", (p.name,))
        conn.executemany(
            "INSERT OR IGNORE INTO must_haves (persona, title) VALUES (?, ?)",
            [(p.name, t) for t in p.must_haves],
        )


def _normalize_controls(controls: Iterable[str]) -> frozenset[str]:
    """Upgrade pre-existing gamepad control sets saved before `only_buttons` was added."""
    found = frozenset(controls)
    return found | GAMEPAD if found >= _LEGACY_GAMEPAD else found


def load_persona(conn: sqlite3.Connection, name: str) -> Persona:
    found = conn.execute("SELECT data FROM personas WHERE name = ?", (name,)).fetchone()
    if found is None:
        raise KeyError(name)
    data = json.loads(found["data"])
    data["controls"] = _normalize_controls(data["controls"])
    data["a11y_tags"] = frozenset(data.get("a11y_tags", ()))
    titles = conn.execute(
        "SELECT title FROM must_haves WHERE persona = ? ORDER BY title", (name,)
    ).fetchall()
    return Persona(name=name, must_haves=tuple(r["title"] for r in titles), **data)


def list_personas(conn: sqlite3.Connection) -> list[str]:
    return [r["name"] for r in conn.execute("SELECT name FROM personas ORDER BY name")]


def delete_persona(conn: sqlite3.Connection, name: str) -> None:
    """Remove a persona and its shelf, drops, history and must-haves.

    Refuses with `PersonaOnTv` when the persona is currently on the TV.
    """
    if tv_persona(conn) == name:
        raise PersonaOnTv(name)
    with conn:
        cur = conn.execute("DELETE FROM personas WHERE name = ?", (name,))
        if cur.rowcount == 0:
            raise KeyError(name)
        conn.execute("DELETE FROM shelf_drops WHERE persona = ?", (name,))
        conn.execute("DELETE FROM shelf_history WHERE persona = ?", (name,))


def is_must_have(p: Persona, title: str | None) -> bool:
    wanted = {t.casefold() for t in p.must_haves}
    return title is not None and title.casefold() in wanted


def _tuned_as(game: sqlite3.Row) -> str:
    """The MAME 2003-Plus set a game's tuning is saved under: its own, or for another
    emulator's set the game it stands in for (tuning is saved by MAME name)."""
    return game["set_name"] if game["emulator"] == DEFAULT_EMULATOR else game["family"]


def _playable(
    p: Persona,
    game: sqlite3.Row,
    tuned: set[str],
    overrides: Mapping[str, Mapping[str, bool]],
) -> bool:
    """Controls and the body: no must-have can override these.

    A game with saved control tuning counts as playable whatever its listed
    control: Heavy Barrel is a dial in MAME but plays fine with an L1/R1 remap.
    """
    if game["control"] not in p.controls and _tuned_as(game) not in tuned:
        return False
    needed = set(p.a11y_tags)
    if p.one_handed:
        needed.add("one_handed")
    return not needed or needed <= effective_a11y_tags(game, overrides)


def _players_ok(p: Persona, players: str | None) -> bool:
    if p.players != "together":
        return True
    text = players or ""
    return "sim" in text or "alt" in text or (text[:1].isdigit() and int(text[0]) >= 2)


def _suitable(p: Persona, game: sqlite3.Row) -> bool:
    """Language and age: a lifer naming a game overrides these."""
    if p.language is not None and game["language"] != p.language:
        return False
    return p.mature_ok or game["mature"] != 1


def _dropped_families(conn: sqlite3.Connection, persona: str) -> set[str]:
    """The families that this persona has dropped; these won't be offered."""
    rows = conn.execute("SELECT family FROM shelf_drops WHERE persona = ?", (persona,))
    return {r["family"] for r in rows}


CHOOSABLE = """
    SELECT g.* FROM games g WHERE g.is_bios = 0 AND (
        g.emulator = :mame
        OR (
            EXISTS (SELECT 1 FROM game_emulators c
                    WHERE c.family = g.family AND c.emulator = g.emulator)
            AND NOT EXISTS (SELECT 1 FROM games m
                            WHERE m.emulator = :mame AND m.family = g.family AND m.is_bios = 0)
        )
    ) ORDER BY g.set_name
"""


def eligible(conn: sqlite3.Connection, p: Persona, ignore_drops: bool = False) -> list[sqlite3.Row]:
    # A game is a MAME family, and is chosen as a MAME 2003-Plus row. An FBNeo set stands in for
    # a MAME game once someone chose FBNeo for it (see `shelf.stand_ins`). It is chosen in its
    # own right only when the library has no MAME set of that game: then its row, which carries
    # the MAME game's title and play columns, is the one the game is chosen as.
    games = conn.execute(CHOOSABLE, {"mame": DEFAULT_EMULATOR}).fetchall()
    tuned = tuned_sets(conn, DEFAULT_EMULATOR)
    overrides = a11y_overrides(conn)
    dropped = set() if ignore_drops else _dropped_families(conn, p.name)
    return [
        g
        for g in games
        if g["family"] not in dropped
        and _playable(p, g, tuned, overrides)
        and _players_ok(p, g["players"])
        and (is_must_have(p, g["title"]) or _suitable(p, g))
    ]
