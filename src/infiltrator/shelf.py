"""The shelf: a few games per persona, best first, and the sommelier that rotates them.

Choosing works on MAME 2003-Plus rows: a game is a MAME family (a game the library holds for
another emulator only is chosen as that emulator's row, see `personas.eligible`). Only when a
choice is written to the shelf is each chosen game put on the emulator picked for it (see
`stand_ins`), so the
shelf holds one entry per game whichever emulator runs it. `emulators` says which emulators the
TV can show; MAME 2003-Plus always, the others only once their folders are configured.

A shelf is bounded in bytes as well as in games: nothing larger than the per-game limit goes
on one, and the sets on one shelf never total more than the budget (see `sizes`). The bound is
applied to the set that would actually be published for a game -- its stand-in, where it has
one -- so a small MAME 2003-Plus row cannot smuggle a large FBNeo set onto the TV. Settling
(see `settle_emulators`) is bounded the same way, so a stand-in that appears after a game is
shelved cannot grow the shelf past the budget either.
"""

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from infiltrator.catalogue import utcnow
from infiltrator.catalogue.games import family_titles
from infiltrator.dat import DEFAULT_EMULATOR
from infiltrator.names import Key, set_label
from infiltrator.personas import Persona, eligible, is_must_have
from infiltrator.sizes import DEFAULT_BUDGET, Budget, Spend, TooBig, human, ledger

MAME_ONLY: Collection[str] = (DEFAULT_EMULATOR,)


def key(g: sqlite3.Row) -> Key:
    return (g["emulator"], g["set_name"])


def _labels(keys: list[Key]) -> list[str]:
    return [set_label(*k) for k in keys]


def _family_choice(group: list[sqlite3.Row], p: Persona) -> sqlite3.Row:
    """One version per game: a named one, a clone in your language, the parent, the rest."""

    def preference(g: sqlite3.Row) -> tuple:
        speaks = p.language is None or g["language"] == p.language
        return (
            not is_must_have(p, g["title"]),
            not speaks,
            g["parent"] is not None,
            g["set_name"],
        )

    return min(group, key=preference)


def pick_one_per_family(rows: list[sqlite3.Row], p: Persona) -> list[sqlite3.Row]:
    families: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        families[row["family"]].append(row)
    return [_family_choice(group, p) for group in families.values()]


def last_shelved(conn: sqlite3.Connection, persona: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT set_name, MAX(at) AS at FROM shelf_history "
        "WHERE persona = ? AND emulator = ? AND action = 'on' GROUP BY set_name",
        (persona, DEFAULT_EMULATOR),
    )
    return {r["set_name"]: r["at"] for r in rows}


def _last_shelved_elsewhere(conn: sqlite3.Connection, persona: str) -> dict[str, str]:
    """Family → when the game was last put on this shelf as another emulator's set."""
    rows = conn.execute(
        "SELECT g.family, MAX(h.at) AS at FROM shelf_history h "
        "JOIN games g ON g.emulator = h.emulator AND g.set_name = h.set_name "
        "WHERE h.persona = ? AND h.emulator != ? AND h.action = 'on' GROUP BY g.family",
        (persona, DEFAULT_EMULATOR),
    )
    return {r["family"]: r["at"] for r in rows}


def _last_seen(conn: sqlite3.Connection, persona: str) -> Callable[[sqlite3.Row], str]:
    """When this MAME row's game was last put on the shelf, as itself or as a stand-in."""
    as_itself, elsewhere = last_shelved(conn, persona), _last_shelved_elsewhere(conn, persona)
    return lambda g: max(as_itself.get(g["set_name"], ""), elsewhere.get(g["family"], ""))


def _rank(conn: sqlite3.Connection, p: Persona, rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """One per family, best first; among equals, the one off the shelf longest."""
    seen = _last_seen(conn, p.name)

    def rank(g: sqlite3.Row) -> tuple:
        tier = g["quality_tier"]
        return (tier is None, -(tier or 0), seen(g), g["set_name"])

    return sorted(pick_one_per_family(rows, p), key=rank)


def _ranked(conn: sqlite3.Connection, p: Persona) -> list[sqlite3.Row]:
    return _rank(conn, p, eligible(conn, p))


def current_shelf(conn: sqlite3.Connection, persona: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT g.*, s.placed_at FROM shelf s "
        "JOIN games g ON g.emulator = s.emulator AND g.set_name = s.set_name "
        "WHERE s.persona = ? ORDER BY g.title",
        (persona,),
    ).fetchall()


def stand_ins(conn: sqlite3.Connection, emulators: Collection[str]) -> dict[str, Key]:
    """Family → the set to shelve in place of its MAME 2003-Plus one, for each game that has one.

    A game gets one when someone chose another emulator for it, that emulator's set for it is
    in the library (built and verified), and the TV can show that emulator. Of several, the
    one its own DAT calls a parent, then the lowest name.
    """
    others = sorted(set(emulators) - {DEFAULT_EMULATOR})
    if not others:
        return {}
    rows = conn.execute(
        "SELECT g.family, g.emulator, g.set_name FROM game_emulators c "
        "JOIN games g ON g.emulator = c.emulator AND g.family = c.family "
        f"WHERE g.is_bios = 0 AND c.emulator IN ({', '.join('?' * len(others))}) "
        "ORDER BY g.parent IS NOT NULL, g.set_name",
        others,
    )
    found: dict[str, Key] = {}
    for r in rows:
        found.setdefault(r["family"], key(r))
    return found


def _placed_key(swaps: dict[str, Key], g: sqlite3.Row) -> Key:
    """Where one chosen MAME row goes on the shelf: its game's stand-in, or itself."""
    return swaps.get(g["family"], key(g))


def _placed(conn: sqlite3.Connection, chosen: list[sqlite3.Row], emulators) -> list[Key]:
    """Where each chosen MAME row goes on the shelf: its game's stand-in, or itself."""
    swaps = stand_ins(conn, emulators)
    return [_placed_key(swaps, g) for g in chosen]


def _affordable(
    conn: sqlite3.Connection,
    chosen: list[sqlite3.Row],
    room: int,
    emulators: Collection[str],
    budget: Budget,
    shelved: Collection[Key] = (),
) -> list[Key]:
    """The best of `chosen` that the TV can hold: at most `room` of them, inside the budget.

    A set that would break the budget is passed over and the next candidate tried, so one big
    game does not keep three small ones off a shelf with room for them.
    """
    swaps = stand_ins(conn, emulators)
    book = ledger(conn, budget, shelved)
    taken: list[Key] = []
    for g in chosen:
        if len(taken) == room:
            break
        k = _placed_key(swaps, g)
        if book.take(k):
            taken.append(k)
    return taken


def _shelf_keys(conn: sqlite3.Connection, persona: str, emulators: Collection[str]) -> set[Key]:
    rows = conn.execute("SELECT emulator, set_name FROM shelf WHERE persona = ?", (persona,))
    return {key(r) for r in rows if r["emulator"] in emulators}


def _insert(conn: sqlite3.Connection, persona: str, k: Key, placed_at: str) -> None:
    """Put a set on the shelf, remembering which game it is in case its row ever goes."""
    conn.execute(
        "INSERT INTO shelf (persona, emulator, set_name, placed_at, family) VALUES "
        "(?, ?, ?, ?, (SELECT family FROM games WHERE emulator = ? AND set_name = ?))",
        (persona, *k, placed_at, *k),
    )


def _delete(conn: sqlite3.Connection, persona: str, k: Key) -> None:
    conn.execute(
        "DELETE FROM shelf WHERE persona = ? AND emulator = ? AND set_name = ?", (persona, *k)
    )


def _replace_shelf(
    conn: sqlite3.Connection,
    persona: str,
    wanted: list[Key],
    now: str,
    emulators: Collection[str] = MAME_ONLY,
) -> None:
    """Make the persona's shelf hold exactly these sets, logging each move.

    Only the rows of `emulators` are this call's to change; settling handles the rest.
    """
    before = _shelf_keys(conn, persona, emulators)
    after = {k for k in wanted if k[0] in emulators}
    with conn:
        for k in sorted(before - after):
            _delete(conn, persona, k)
            _log_move(conn, persona, *k, "off", now)
        for k in sorted(after - before):
            _insert(conn, persona, k, now)
            _log_move(conn, persona, *k, "on", now)


def _log_move(
    conn: sqlite3.Connection, persona: str, emulator: str, set_name: str, action: str, now: str
) -> None:
    conn.execute(
        "INSERT INTO shelf_history (persona, emulator, set_name, action, at) "
        "VALUES (?, ?, ?, ?, ?)",
        (persona, emulator, set_name, action, now),
    )


def _record_rotation(conn: sqlite3.Connection, persona: str, at: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO shelf_rotations (persona, last_rotated_at) VALUES (?, ?) "
            "ON CONFLICT(persona) DO UPDATE SET last_rotated_at = excluded.last_rotated_at",
            (persona, at),
        )


def last_rotated_at(conn: sqlite3.Connection, persona: str) -> str | None:
    """When this persona's shelf was last rotated or built; falls back to newest shelf entry."""
    row = conn.execute(
        "SELECT last_rotated_at FROM shelf_rotations WHERE persona = ?", (persona,)
    ).fetchone()
    if row is not None:
        return row["last_rotated_at"]
    placed = conn.execute(
        "SELECT MAX(placed_at) AS at FROM shelf WHERE persona = ?", (persona,)
    ).fetchone()
    return placed["at"] if placed else None


def next_rotation_at(conn: sqlite3.Connection, persona: str, rotate_days: int) -> datetime | None:
    """When the next scheduled rotation is due (UTC), or None if the shelf is empty."""
    if not current_shelf(conn, persona):
        return None
    last = last_rotated_at(conn, persona)
    if last is None:
        return None
    return datetime.fromisoformat(last).astimezone(UTC) + timedelta(days=rotate_days)


def rotation_due(
    conn: sqlite3.Connection,
    persona: str,
    rotate_days: int,
    now: Callable[[], str] = utcnow,
) -> bool:
    """True when the shelf is non-empty and at least `rotate_days` have passed since last rotate."""
    due_at = next_rotation_at(conn, persona, rotate_days)
    if due_at is None:
        return False
    return datetime.fromisoformat(now()).astimezone(UTC) >= due_at


def build_shelf(
    conn: sqlite3.Connection,
    p: Persona,
    size: int,
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
    budget: Budget = DEFAULT_BUDGET,
) -> list[str]:
    ranked = _ranked(conn, p)
    musts = [g for g in ranked if is_must_have(p, g["title"])]
    if len(musts) >= size:
        seen = _last_seen(conn, p.name)
        chosen = sorted(musts, key=lambda g: (seen(g), g["set_name"]))
    else:
        chosen = musts + [g for g in ranked if not is_must_have(p, g["title"])]
    wanted = _affordable(conn, chosen, size, emulators, budget)
    at = now()
    _replace_shelf(conn, p.name, wanted, at, emulators)
    if wanted:
        _record_rotation(conn, p.name, at)
    return _labels(wanted)


def _book(
    conn: sqlite3.Connection,
    shelf: list[sqlite3.Row],
    leaving: list[sqlite3.Row],
    incoming: list[Key],
    budget: Budget,
) -> Spend:
    """What the shelf costs with these games gone and these sets brought in already."""
    gone = {key(g) for g in leaving}
    staying = [key(g) for g in shelf if key(g) not in gone]
    return ledger(conn, budget, [*staying, *incoming])


def _swap_pairs(
    conn: sqlite3.Connection,
    shelf: list[sqlite3.Row],
    retirable: list[sqlite3.Row],
    candidates: list[sqlite3.Row],
    emulators: Collection[str],
    budget: Budget,
) -> tuple[list[sqlite3.Row], list[Key]]:
    """Pair each retirement with the best arrival that fits in the room it makes.

    One out, one in, in order. A retirement that nothing affordable can replace is cancelled and
    ends the rotation, so the shelf neither shrinks nor passes the budget.
    """
    swaps = stand_ins(conn, emulators)
    waiting, out, incoming = list(candidates), [], []
    for candidate_to_retire in retirable:
        book = _book(conn, shelf, [*out, candidate_to_retire], incoming, budget)
        arriving = next((g for g in waiting if book.take(_placed_key(swaps, g))), None)
        if arriving is None:
            break
        out.append(candidate_to_retire)
        incoming.append(_placed_key(swaps, arriving))
        waiting.remove(arriving)
    return out, incoming


def rotate(
    conn: sqlite3.Connection,
    p: Persona,
    size: int,
    count: int = 1,
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
    budget: Budget = DEFAULT_BUDGET,
) -> tuple[list[str], list[str]]:
    """Retire the longest-shelved games and bring in the best ones not on the shelf.

    Must-haves stay put unless there are more of them than the shelf holds, in
    which case only must-haves rotate. Returns the sets out and in, as `set_label` names them.
    """
    ranked = _ranked(conn, p)
    over_cap = sum(is_must_have(p, g["title"]) for g in ranked) >= size
    shelf = current_shelf(conn, p.name)
    taken = {g["family"] for g in shelf}
    candidates = [
        g
        for g in ranked
        if g["family"] not in taken and (not over_cap or is_must_have(p, g["title"]))
    ]
    retirable = _retirable(shelf, p, over_cap)[:count]
    out, placed = _swap_pairs(conn, shelf, retirable, candidates, emulators, budget)
    if not out:
        return [], []
    retired = {key(g) for g in out}
    wanted = [key(g) for g in shelf if key(g) not in retired] + placed
    at = now()
    _replace_shelf(conn, p.name, wanted, at, emulators)
    _record_rotation(conn, p.name, at)
    return _labels([key(g) for g in out]), _labels(placed)


def rotate_if_due(
    conn: sqlite3.Connection,
    p: Persona,
    size: int,
    rotate_days: int,
    count: int = 1,
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
    budget: Budget = DEFAULT_BUDGET,
) -> tuple[list[str], list[str]]:
    """Rotate when at least `rotate_days` have passed since the last build or rotation."""
    at = now()
    if not rotation_due(conn, p.name, rotate_days, now=lambda: at):
        return [], []
    return rotate(conn, p, size, count, now=lambda: at, emulators=emulators, budget=budget)


def _fill(
    conn: sqlite3.Connection,
    p: Persona,
    size: int,
    ranked: list[sqlite3.Row],
    now: str,
    emulators: Collection[str],
    budget: Budget,
) -> list[str]:
    """Put the best of ranked in the empty slots; nothing already shelved moves."""
    shelf = current_shelf(conn, p.name)
    taken = {g["family"] for g in shelf}
    chosen = [g for g in ranked if g["family"] not in taken]
    shelved = [key(g) for g in shelf]
    room = max(size - len(shelf), 0)
    incoming = _affordable(conn, chosen, room, emulators, budget, shelved)
    if incoming:
        _replace_shelf(conn, p.name, shelved + incoming, now, emulators)
    return _labels(incoming)


def fill_shelf(
    conn: sqlite3.Connection,
    p: Persona,
    size: int,
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
    budget: Budget = DEFAULT_BUDGET,
) -> list[str]:
    """Put the best new games in the empty slots; nothing already shelved moves."""
    return _fill(conn, p, size, _ranked(conn, p), now(), emulators, budget)


def _arrived(g: sqlite3.Row, arrived: set[str] | set[Key]) -> bool:
    return g["set_name"] in arrived or key(g) in arrived


def _ranked_arrivals(
    conn: sqlite3.Connection, p: Persona, arrived: set[str] | set[Key]
) -> list[sqlite3.Row]:
    """Arrivals only, chosen one per family among themselves: a new clone of an old game counts."""
    return _rank(conn, p, [g for g in eligible(conn, p) if _arrived(g, arrived)])


def demo_shelf(
    conn: sqlite3.Connection,
    p: Persona,
    size: int,
    arrived: set[str] | set[Key],
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
    budget: Budget = DEFAULT_BUDGET,
) -> list[str]:
    """Replace the shelf with the best of these arrivals; with none eligible, change nothing."""
    arrivals = _ranked_arrivals(conn, p, arrived)
    wanted = _affordable(conn, arrivals, size, emulators, budget)
    if wanted:
        _replace_shelf(conn, p.name, wanted, now(), emulators)
    return _labels(wanted)


def fill_demo_shelf(
    conn: sqlite3.Connection,
    p: Persona,
    size: int,
    arrived: set[str] | set[Key],
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
    budget: Budget = DEFAULT_BUDGET,
) -> list[str]:
    """Like fill_shelf, but only these arrivals may take an empty slot."""
    return _fill(conn, p, size, _ranked_arrivals(conn, p, arrived), now(), emulators, budget)


def _retirable(shelf: list[sqlite3.Row], p: Persona, over_cap: bool) -> list[sqlite3.Row]:
    """What may leave, longest-shelved first. Must-haves stay unless they outnumber the shelf."""
    oldest_first = sorted(shelf, key=lambda g: (g["placed_at"], g["set_name"]))
    return [g for g in oldest_first if over_cap or not is_must_have(p, g["title"])]


def _titled(conn: sqlite3.Connection, p: Persona, title: str) -> list[sqlite3.Row]:
    """Every version of the game so titled that this persona could play, dropped or not."""
    wanted = title.casefold()
    rows = [g for g in eligible(conn, p, ignore_drops=True) if g["title"].casefold() == wanted]
    if not rows:
        raise LookupError(f"no game called {title!r} that {p.name} can play")
    return rows


@dataclass(frozen=True)
class DroppedGame:
    family: str
    title: str
    at: str


def dropped_games(conn: sqlite3.Connection, p: Persona) -> list[DroppedGame]:
    """The games this persona dropped, by title, with when each was dropped."""
    rows = conn.execute(
        "SELECT family, at FROM shelf_drops WHERE persona = ?", (p.name,)
    ).fetchall()
    if not rows:
        return []
    titles = family_titles(conn)
    for g in pick_one_per_family(eligible(conn, p, ignore_drops=True), p):
        if g["title"]:
            titles[g["family"]] = g["title"]
    items = [DroppedGame(r["family"], titles.get(r["family"], r["family"]), r["at"]) for r in rows]
    return sorted(items, key=lambda d: (d.title.casefold(), d.family))


def drop(
    conn: sqlite3.Connection,
    p: Persona,
    title: str,
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
) -> str:
    """Take a game off the shelf and keep it off: no fill, build or rotate brings it back.

    Works whether or not the game is on the shelf now, on whichever emulator. Returns its title
    as the catalogue has it.
    """
    rows = _titled(conn, p, title)
    families = {g["family"] for g in rows}
    at = now()
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO shelf_drops (persona, family, at) VALUES (?, ?, ?)",
            [(p.name, family, at) for family in sorted(families)],
        )
    shelf = current_shelf(conn, p.name)
    staying = [key(g) for g in shelf if g["family"] not in families]
    _replace_shelf(conn, p.name, staying, at, {*emulators, *(g["emulator"] for g in shelf)})
    return rows[0]["title"]


def _leaving_for(
    conn: sqlite3.Connection, p: Persona, shelf: list[sqlite3.Row], game: sqlite3.Row, size: int
) -> list[sqlite3.Row]:
    """What makes room for `game`: its other version, or the longest-shelved on a full shelf."""
    same_game = [g for g in shelf if g["family"] == game["family"]]
    if same_game or len(shelf) < size:
        return same_game
    over_cap = sum(is_must_have(p, g["title"]) for g in _ranked(conn, p)) >= size
    retirable = _retirable(shelf, p, over_cap)
    if not retirable:
        raise LookupError("the shelf is full and nothing on it may leave")
    return retirable[:1]


def _check_room(
    conn: sqlite3.Connection,
    game_title: str,
    target: Key,
    staying: list[Key],
    budget: Budget,
) -> None:
    """Refuse a game the TV has no room for, saying its size and the limit it breaks."""
    book = ledger(conn, budget, staying)
    if book.oversized(target):
        raise TooBig(
            f"{game_title} is {human(book.size(target))}, over the "
            f"{human(budget.per_game)} one game may take on the TV."
        )
    if not book.affordable(target):
        raise TooBig(
            f"{game_title} is {human(book.cost(target))} and only {human(book.free())} of the "
            f"{human(budget.shelf)} shelf budget is left."
        )


def add(
    conn: sqlite3.Connection,
    p: Persona,
    title: str,
    size: int,
    now: Callable[[], str] = utcnow,
    emulators: Collection[str] = MAME_ONLY,
    budget: Budget = DEFAULT_BUDGET,
) -> tuple[list[str], list[str]]:
    """Put a game on the shelf, forgetting it was ever dropped. Returns (sets out, sets in).

    Its other version leaves if one is shelved, on any emulator; otherwise, on a full shelf, the
    game `rotate` would retire first. The game goes on as its chosen emulator's set. A game too
    big for the TV is refused, changing nothing, with `TooBig`.
    """
    game = _family_choice(_titled(conn, p, title), p)
    (target,) = _placed(conn, [game], emulators)
    shelf = current_shelf(conn, p.name)
    leaving = {key(g) for g in _leaving_for(conn, p, shelf, game, size)} - {target}
    already = target in {key(g) for g in shelf}
    if not already:
        staying = [key(g) for g in shelf if key(g) not in leaving]
        _check_room(conn, game["title"] or title, target, staying, budget)
    with conn:
        conn.execute(
            "DELETE FROM shelf_drops WHERE persona = ? AND family = ?", (p.name, game["family"])
        )
    wanted = [key(g) for g in shelf if key(g) not in leaving] + ([] if already else [target])
    _replace_shelf(conn, p.name, wanted, now(), {*emulators, *(k[0] for k in leaving)})
    return sorted(_labels(list(leaving))), [] if already else _labels([target])


# Settling: a game already on a shelf follows its emulator choice without a rebuild.


def _raw_shelf(conn: sqlite3.Connection, persona: str) -> list[sqlite3.Row]:
    """Every shelf row, including one whose set has left the catalogue (`present` is 0)."""
    return conn.execute(
        "SELECT s.emulator, s.set_name, s.placed_at, COALESCE(g.family, s.family) AS family, "
        "g.set_name IS NOT NULL AS present FROM shelf s "
        "LEFT JOIN games g ON g.emulator = s.emulator AND g.set_name = s.set_name "
        "WHERE s.persona = ? ORDER BY s.emulator, s.set_name",
        (persona,),
    ).fetchall()


def _mame_versions(conn: sqlite3.Connection, p: Persona) -> dict[str, Key]:
    """Family → the MAME 2003-Plus set this persona would be given for it."""
    mame = [g for g in eligible(conn, p) if g["emulator"] == DEFAULT_EMULATOR]
    return {g["family"]: key(g) for g in pick_one_per_family(mame, p)}


def _settled(row: sqlite3.Row, swaps: dict[str, Key], mame: Callable[[], dict]) -> Key | None:
    """Where a shelf row's game belongs now; None when it has nowhere to go."""
    if row["family"] in swaps:
        return swaps[row["family"]]
    if row["emulator"] == DEFAULT_EMULATOR:
        return key(row)
    return mame().get(row["family"])


def _move(
    conn: sqlite3.Connection, persona: str, old: Key, new: Key | None, placed_at: str, now: str
) -> None:
    """Swap one set for another as the same game, keeping its place in the rotation queue."""
    _delete(conn, persona, old)
    _log_move(conn, persona, *old, "off", now)
    if new is not None:
        _insert(conn, persona, new, placed_at)
        _log_move(conn, persona, *new, "on", now)


def _may_stay(row: sqlite3.Row, emulators: Collection[str]) -> bool:
    """Whether leaving this row alone is still a state the TV can show."""
    return bool(row["present"]) and row["emulator"] in emulators


def _placed_or_left(
    book: Spend, row: sqlite3.Row, new: Key | None, emulators: Collection[str]
) -> Key | None:
    """Where one settling row goes once its set must be paid for.

    A switch the budget cannot afford is abandoned, leaving the game on the set it already has.
    Where staying is not a state the TV can show, the row goes instead, and the next fill puts
    an affordable game in the slot.
    """
    if new is None or new == key(row) or book.take(new):
        return new
    if _may_stay(row, emulators):
        book.pay(key(row))  # the switch is off, and what is up there is up there
        return key(row)
    return None


def _costed(
    conn: sqlite3.Connection,
    wanted: list[tuple[sqlite3.Row, Key | None]],
    emulators: Collection[str],
    budget: Budget,
) -> list[tuple[sqlite3.Row, Key | None]]:
    """The same settling, with the budget counted: where each row goes once it is paid for.

    A row that is not changing set is paid for first, so an unaffordable switch cannot push a
    settled game off its own slot.
    """
    book = ledger(conn, budget, [new for row, new in wanted if new == key(row)])
    return [(row, _placed_or_left(book, row, new, emulators)) for row, new in wanted]


def settle_emulators(
    conn: sqlite3.Connection,
    p: Persona,
    emulators: Collection[str] = MAME_ONLY,
    now: Callable[[], str] = utcnow,
    budget: Budget = DEFAULT_BUDGET,
) -> list[tuple[str, str]]:
    """Put each shelved game on the emulator chosen for it now; returns (from, to) labels.

    MAME 2003-Plus becomes the chosen emulator's set once that exists and the TV can show it;
    that set goes back to MAME 2003-Plus when the choice is removed, the set leaves the library
    or the TV can no longer show it. A game keeps when it was placed, so a switch does not send
    it to the back of the rotation queue.

    The budget is counted here too: a switch onto a set the shelf cannot afford does not happen,
    so a shelf cannot grow past its bounds between one choosing and the next (see `_costed`).
    """
    swaps = stand_ins(conn, emulators)
    cache: dict[str, dict[str, Key]] = {}

    def mame() -> dict[str, Key]:
        return cache.setdefault("versions", _mame_versions(conn, p))

    rows = _raw_shelf(conn, p.name)
    wanted = [(row, _settled(row, swaps, mame)) for row in rows]
    shelved, moves, at = {key(r) for r in rows}, [], now()
    with conn:
        for row, new in _costed(conn, wanted, emulators, budget):
            if new == key(row):
                continue
            target = None if new in shelved else new
            _move(conn, p.name, key(row), target, row["placed_at"], at)
            shelved.discard(key(row))
            shelved |= {target} if target else set()
            moves.append((set_label(*key(row)), set_label(*target) if target else ""))
    return moves
