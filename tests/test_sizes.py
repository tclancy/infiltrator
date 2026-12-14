"""A shelf cannot fill the TV: no set over the per-game limit, no shelf over the budget."""

import pytest
from test_personas import add_game
from test_shelf import P, clock
from test_shelf_emulators import BOTH

from infiltrator.catalogue import connect
from infiltrator.catalogue.emulators import choose_emulator
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO
from infiltrator.shelf import (
    add,
    build_shelf,
    current_shelf,
    demo_shelf,
    fill_demo_shelf,
    fill_shelf,
    rotate,
)
from infiltrator.sizes import MB, Budget, TooBig, human, ledger, shelf_ledger

BUDGET = Budget(per_game=64 * MB, shelf=250 * MB)


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "c.db")


def game(conn, name, mb, **cols):
    """A catalogued game of a given size in megabytes."""
    add_game(conn, name, size_bytes=round(mb * MB), **cols)


def shelf(conn, persona="tom"):
    return sorted(r["set_name"] for r in current_shelf(conn, persona))


# The per-game limit


def test_an_oversized_game_is_never_built_onto_a_shelf(conn):
    game(conn, "huge", 80, quality_tier=9)
    game(conn, "small", 2, quality_tier=1)
    assert build_shelf(conn, P(conn, "tom"), 6, now=clock(), budget=BUDGET) == ["small"]


def test_an_oversized_game_is_never_filled_onto_a_shelf(conn):
    game(conn, "huge", 80, quality_tier=9)
    game(conn, "small", 2, quality_tier=1)
    assert fill_shelf(conn, P(conn, "tom"), 6, now=clock(), budget=BUDGET) == ["small"]


def test_an_oversized_game_is_never_rotated_in(conn):
    who = P(conn, "tom")
    game(conn, "shelved", 2, quality_tier=1)
    build_shelf(conn, who, 1, now=clock(), budget=BUDGET)
    game(conn, "huge", 80, quality_tier=9)
    assert rotate(conn, who, 1, now=clock(), budget=BUDGET) == ([], [])
    assert shelf(conn) == ["shelved"]


def test_an_oversized_arrival_is_never_demoed(conn):
    game(conn, "huge", 80, quality_tier=9)
    game(conn, "small", 2, quality_tier=1)
    who, arrived = P(conn, "tom"), {"huge", "small"}
    assert demo_shelf(conn, who, 6, arrived, now=clock(), budget=BUDGET) == ["small"]
    assert fill_demo_shelf(conn, who, 6, arrived, now=clock(), budget=BUDGET) == []


def test_the_size_that_counts_is_the_set_the_tv_would_be_given(conn):
    """A small MAME row cannot smuggle a large FBNeo set onto the shelf."""
    game(conn, "hbarrel", 2, title="Heavy Barrel", quality_tier=9)
    game(conn, "hbarrelua", 80, emulator=FBNEO, family="hbarrel", title="Heavy Barrel")
    game(conn, "other", 2, quality_tier=1)
    choose_emulator(conn, "hbarrel", FBNEO)
    built = build_shelf(conn, P(conn, "tom"), 6, now=clock(), emulators=BOTH, budget=BUDGET)
    assert built == ["other"]


# The shelf budget


def test_filling_stops_at_the_budget_with_slots_to_spare(conn):
    for i in range(8):
        game(conn, f"g{i}", 60, quality_tier=9 - i)
    built = build_shelf(conn, P(conn, "tom"), 8, now=clock(), budget=BUDGET)
    assert built == ["g0", "g1", "g2", "g3"]  # 240 MB; a fifth would be 300


def test_a_game_small_enough_still_takes_a_slot_a_big_one_cannot(conn):
    for i in range(4):
        game(conn, f"big{i}", 60, quality_tier=9)
    game(conn, "bigger", 60, quality_tier=8)
    game(conn, "tiny", 5, quality_tier=1)
    built = build_shelf(conn, P(conn, "tom"), 8, now=clock(), budget=BUDGET)
    assert built == ["big0", "big1", "big2", "big3", "tiny"]  # 245 MB


def test_a_fill_counts_what_the_shelf_already_holds(conn):
    who = P(conn, "tom")
    for i in range(4):
        game(conn, f"big{i}", 60, quality_tier=9 - i)
    fill_shelf(conn, who, 4, now=clock(), budget=BUDGET)
    game(conn, "another", 60, quality_tier=9)
    assert fill_shelf(conn, who, 8, now=clock(), budget=BUDGET) == []


def test_a_rotation_stops_before_the_budget_is_passed(conn):
    """Each retirement makes room for one arrival; the rotation stops when the next won't fit."""
    budget = Budget(per_game=100 * MB, shelf=250 * MB)
    who = P(conn, "tom")
    for name in ("x", "y", "z"):
        game(conn, name, 10, quality_tier=5)
    build_shelf(conn, who, 3, now=clock(), budget=budget)
    for i, name in enumerate(("big1", "big2", "big3")):
        game(conn, name, 90, quality_tier=9 - i)
    assert rotate(conn, who, 3, count=3, now=clock(), budget=budget) == (
        ["x", "y"],
        ["big1", "big2"],
    )
    assert shelf(conn) == ["big1", "big2", "z"]
    assert shelf_ledger(conn, "tom", budget).total == 190 * MB


def test_an_unknown_size_costs_nothing(conn):
    """A row catalogued before sizes were recorded behaves as it always did."""
    add_game(conn, "unmeasured", quality_tier=9)
    tiny = Budget(per_game=1 * MB, shelf=1 * MB)
    assert build_shelf(conn, P(conn, "tom"), 6, now=clock(), budget=tiny) == ["unmeasured"]


# A BIOS the game needs


def test_a_bios_is_paid_for_once_however_many_games_need_it(conn):
    add_game(conn, "neogeo", is_bios=1, size_bytes=20 * MB)
    game(conn, "kof", 10, bios_set="neogeo")
    game(conn, "mslug", 10, bios_set="neogeo")
    book = ledger(conn, BUDGET)
    assert book.take((DEFAULT_EMULATOR, "kof")) and book.total == 30 * MB
    assert book.take((DEFAULT_EMULATOR, "mslug")) and book.total == 40 * MB


def test_a_game_whose_bios_would_bust_the_budget_is_left_off(conn):
    add_game(conn, "neogeo", is_bios=1, size_bytes=40 * MB)
    game(conn, "kof", 20, bios_set="neogeo", quality_tier=9)
    game(conn, "plain", 20, quality_tier=1)
    budget = Budget(per_game=64 * MB, shelf=50 * MB)
    assert build_shelf(conn, P(conn, "tom"), 6, now=clock(), budget=budget) == ["plain"]


def test_the_shelf_total_counts_the_bios_on_the_tv(conn):
    add_game(conn, "neogeo", is_bios=1, size_bytes=20 * MB)
    game(conn, "kof", 10, bios_set="neogeo")
    build_shelf(conn, P(conn, "tom"), 6, now=clock(), budget=BUDGET)
    assert shelf_ledger(conn, "tom", BUDGET).total == 30 * MB


# shelf add, by name


def test_add_refuses_an_oversized_game_with_its_size_and_the_limit(conn):
    who = P(conn, "tom")
    game(conn, "small", 2, quality_tier=1)
    build_shelf(conn, who, 6, now=clock(), budget=BUDGET)
    game(conn, "huge", 80, title="Huge Game")
    with pytest.raises(TooBig) as refusal:
        add(conn, who, "Huge Game", 6, now=clock(), budget=BUDGET)
    assert "80 MB" in str(refusal.value) and "64 MB" in str(refusal.value)
    assert shelf(conn) == ["small"]


def test_add_refuses_a_game_the_budget_has_no_room_for(conn):
    who = P(conn, "tom")
    for i in range(4):
        game(conn, f"big{i}", 60, quality_tier=9 - i)
    build_shelf(conn, who, 8, now=clock(), budget=BUDGET)
    game(conn, "late", 60, title="Late Game")
    with pytest.raises(TooBig) as refusal:
        add(conn, who, "Late Game", 8, now=clock(), budget=BUDGET)
    assert "60 MB" in str(refusal.value) and "250 MB" in str(refusal.value)
    assert len(shelf(conn)) == 4


def test_add_counts_the_room_the_game_it_displaces_makes(conn):
    who = P(conn, "tom")
    for i in range(4):
        game(conn, f"big{i}", 60, quality_tier=9 - i)
    build_shelf(conn, who, 4, now=clock(), budget=BUDGET)
    game(conn, "late", 60, title="Late Game")
    out, incoming = add(conn, who, "Late Game", 4, now=clock(), budget=BUDGET)
    assert (out, incoming) == (["big0"], ["late"])


def test_add_of_a_game_already_on_the_shelf_is_never_refused(conn):
    who = P(conn, "tom")
    game(conn, "big", 60, title="Big Game", quality_tier=9)
    build_shelf(conn, who, 6, now=clock(), budget=BUDGET)
    budget = Budget(per_game=10 * MB, shelf=10 * MB)  # the limits came down afterwards
    assert add(conn, who, "Big Game", 6, now=clock(), budget=budget) == ([], [])


# Reading sizes


def test_human_sizes_read_the_way_a_person_says_them():
    assert human(0) == "0 B"
    assert human(580) == "580 B"
    assert human(16 * 1024) == "16 KB"
    assert human(round(5.7 * MB)) == "5.7 MB"
    assert human(250 * MB) == "250 MB"
