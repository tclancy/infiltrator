"""What a shelf costs the TV in bytes, and the budget it is kept inside.

The TV has a few gigabytes for everything it runs, so the shelf is bounded twice: no single set
larger than `Budget.per_game`, and no shelf larger than `Budget.shelf` all told. Sizes come from
the library itself -- the size of the zip on disk, recorded by the same sync that catalogues the
set -- so there is no list of sizes to keep by hand. A set whose size is unknown (a row
catalogued before sizes were recorded) costs nothing until the next sieve or `rescan`.
"""

import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field

from infiltrator.names import Key

MB = 1024 * 1024
PER_GAME_MB, SHELF_MB = 64, 250  # suggested by Tom in issue #22; both live in config
BUDGET_MAX_MB = 1000  # a quarter of the living room TV: Infiltrator may not be what fills it


class TooBig(Exception):
    """A named game cannot go on the shelf without breaking the budget."""


@dataclass(frozen=True)
class Budget:
    """How much of the TV a shelf may take, in bytes."""

    per_game: int = PER_GAME_MB * MB
    shelf: int = SHELF_MB * MB


DEFAULT_BUDGET = Budget()


def human(size: int) -> str:
    """A size as a person reads it: `250 MB`, `5.7 MB`, `16 KB`, `580 B`."""
    if size < 1024:
        return f"{size} B"
    if size < MB:
        return f"{round(size / 1024):g} KB"
    return f"{round(size / MB, 1):g} MB"


def set_sizes(conn: sqlite3.Connection) -> dict[Key, int]:
    """Every catalogued set and the bytes its zip takes; an unrecorded size reads as zero."""
    rows = conn.execute("SELECT emulator, set_name, size_bytes FROM games")
    return {(r["emulator"], r["set_name"]): r["size_bytes"] or 0 for r in rows}


def bios_sets(conn: sqlite3.Connection) -> dict[Key, Key]:
    """Each set that needs a BIOS, and the BIOS set it needs: more bytes the TV must hold."""
    rows = conn.execute("SELECT emulator, set_name, bios_set FROM games WHERE bios_set IS NOT NULL")
    return {(r["emulator"], r["set_name"]): (r["emulator"], r["bios_set"]) for r in rows}


@dataclass
class Spend:
    """What a shelf costs so far, and whether one more set would break the budget.

    A BIOS set another shelved set has already paid for is free, so `neogeo.zip` is counted once
    however many Neo Geo games are up.
    """

    budget: Budget
    sizes: dict[Key, int]
    bios: dict[Key, Key]
    paid: set[Key] = field(default_factory=set)
    total: int = 0

    def size(self, k: Key) -> int:
        return self.sizes.get(k, 0)

    def _unpaid(self, k: Key) -> set[Key]:
        """This set and any BIOS it needs, less whatever the shelf is paying for already."""
        bios = self.bios.get(k)
        return {k, *([bios] if bios else [])} - self.paid

    def cost(self, k: Key) -> int:
        """The bytes this set would add to the shelf."""
        return sum(self.size(s) for s in self._unpaid(k))

    def oversized(self, k: Key) -> bool:
        return self.size(k) > self.budget.per_game

    def affordable(self, k: Key) -> bool:
        return not self.oversized(k) and self.total + self.cost(k) <= self.budget.shelf

    def free(self) -> int:
        return max(self.budget.shelf - self.total, 0)

    def pay(self, k: Key) -> None:
        """Count a set as on the shelf, fitting or not: what is up there is up there."""
        new = self._unpaid(k)
        self.total += sum(self.size(s) for s in new)
        self.paid |= new

    def take(self, k: Key) -> bool:
        """Put a set on the shelf if it fits; True when it did."""
        if not self.affordable(k):
            return False
        self.pay(k)
        return True


def ledger(
    conn: sqlite3.Connection, budget: Budget = DEFAULT_BUDGET, shelved: Iterable[Key] = ()
) -> Spend:
    """A `Spend` for this catalogue, with these sets already on the shelf paid for."""
    book = Spend(budget, set_sizes(conn), bios_sets(conn))
    for k in shelved:
        book.pay(k)
    return book


def shelf_ledger(conn: sqlite3.Connection, persona: str, budget: Budget = DEFAULT_BUDGET) -> Spend:
    """What this persona's shelf costs the TV now."""
    rows = conn.execute("SELECT emulator, set_name FROM shelf WHERE persona = ?", (persona,))
    return ledger(conn, budget, [(r["emulator"], r["set_name"]) for r in rows])


def bios_paid_for(book: Spend, shelved: Collection[Key]) -> list[Key]:
    """The BIOS sets a shelf is paying for, which are on the TV but are nobody's game."""
    return sorted(book.paid - set(shelved))
