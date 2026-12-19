# Infiltrator: a shelf that cannot fill the TV

Scope for issue #22. Requirements and numbers chosen here, unattended, from the issue's
suggestions; Tom can move any of them in config. Builds on
`2026-11-22-emulator-per-game-design.md`.

## Intent

On 2026-12-13 the living room TV (4.2 GB) fell to 204 MB free and Android started emptying app
caches once a minute; YouTube TV went to a black screen. Games were not the cause that night (7
zips, 5.8 MB in total), and Infiltrator cannot see the TV's free space. What it can do is bound
its own appetite: the shelf is the only thing Infiltrator puts on the TV, and nothing in the code
looks at bytes. A late Neo Geo FBNeo set runs to tens of MB; twelve of those would be a few
hundred MB, more than the TV's whole margin.

So: a known, small ceiling, enforced where games are chosen, from sizes nobody keeps by hand.

## Requirements

| # | Requirement | Check |
|---|-------------|-------|
| 1 | A set larger than the per-game limit is never put on a shelf. Default 64 MB. | Test: an oversized set is skipped by `build_shelf`, `fill_shelf`, `rotate` and `demo_shelf`, though it ranks first. |
| 2 | `shelf add` by name refuses an oversized game, saying its size and the limit. | Test: `add` raises `TooBig` whose message names both; the CLI prints it and exits 1, shelf unchanged. |
| 3 | The sets on one shelf never total more than the shelf budget. Default 250 MB. | Test: filling a shelf stops taking games once the budget would be passed, with `shelf_size` slots still free. |
| 4 | A BIOS a shelved game needs counts once towards the budget. | Test: two games sharing a BIOS pay for it once; a game whose BIOS would bust the budget is left off. |
| 5 | Sizes come from the built set, not a second list kept by hand. | `games.size_bytes` is `path.stat().st_size`, written by the same sync that writes the row; no table of sizes, no number typed anywhere. |
| 6 | `infiltrator` can say how big the current shelf is. | `infiltrator shelf size <persona>` prints a line per shelved game with its size, the BIOS sets, and the total against the budget. |
| 7 | The limits live in config beside `shelf_size`. | `max_game_mb` and `shelf_budget_mb`, with `INFILTRATOR_*` overrides, validated like `shelf_size`. |

## Design

- **Where the size comes from.** `games` is regenerated from the library on every sync, so a
  column on it is derived data, not a hand-kept list. Sync adds two: `size_bytes`, the zip's
  size on disk, and `bios_set`, the name of the BIOS set that set needs (from the DAT, which
  sync has and the shelf does not). The zip, not the DAT's `Rom.size` totals: the zip is what
  RomM serves and the TV stores, and it is about half the uncompressed figure.
- **Where the cap bites.** Every way onto a shelf (`build_shelf`, `fill_shelf`, `rotate`,
  `demo_shelf`, `fill_demo_shelf`, `add`) ends in `_placed`, which maps each chosen game to the
  set that will actually be published — its FBNeo stand-in, where it has one. The cap is applied
  there, to the placed set, so a small MAME row cannot smuggle a large FBNeo set onto the TV.
- **The ledger.** `sizes.Spend` holds the budget, the sizes, and what is spent so far, and
  answers one question: may this set go on? A BIOS already paid for by another shelved set is
  free, so `neogeo.zip` costs once however many Neo Geo games are up.
- **Over budget, not stopped.** A game that would bust the budget is passed over and the next
  candidate tried, rather than ending the fill: a 60 MB game does not keep three 2 MB ones off.
- **Unknown sizes are free.** A row synced before this change has `size_bytes` NULL and costs 0,
  so an un-rescanned catalogue behaves exactly as it does today. The next sieve or `rescan`
  fills every size in.

## Not doing

- Watching the TV's free space, or freeing it. Infiltrator cannot see the TV (issue #22's
  "Not in scope").
- Games that rotated off but are still on the TV. That is Argosy's folder, and living-room-tv
  issue 25.
- Capping what the library holds. The library is on the homelab disk; only the shelf reaches the
  TV, and `rebuild` is left alone.

## Settled in issue #24

`settle_emulators` was the one way onto a shelf left uncapped: a game already shelved that
switches to a larger set kept its place, so a stand-in catalogued after the game was shelved
could grow the shelf past both bounds. It is now costed the same way the rest are:

| # | Requirement | Check |
|---|-------------|-------|
| 8 | A switch onto a set the shelf cannot afford does not happen. | Test: a stand-in over the per-game limit, and one the budget has no room for, each leave the game on the set it has. |

- **Rows that are not changing set are paid for first**, so an unaffordable switch cannot push
  a settled game off its own slot.
- **Abandoning the switch, not the game.** The game stays on the set it already has, which the
  TV can still show, rather than being dropped on a config change.
- **Unless staying is not a state the TV can show** -- the set has left the library, or its
  emulator is no longer configured. Then the row goes, as a stale row always did, and the next
  fill puts an affordable game in the slot. Nothing over the limits reaches the TV either way.
