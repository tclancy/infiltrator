"""infiltrator: point it at a pile of arcade files, get a shelf of games."""

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal

import click
import typer

from infiltrator.catalogue import connect
from infiltrator.catalogue.arrivals import arrived_keys_since, window_start
from infiltrator.catalogue.emulators import (
    choose_emulator,
    emulator_choices,
    families_on,
    remove_emulator_choice,
)
from infiltrator.catalogue.games import family_titles, library_counts, sync_games
from infiltrator.catalogue.issues import list_issues, log_issue, open_issue_keys, resolve_issue
from infiltrator.catalogue.tuning import delete_tuning, list_tuning, set_tuning
from infiltrator.catalogue.tv import (
    demo_since,
    end_demo,
    romm_pending,
    set_tv_persona,
    start_demo,
    tv_persona,
)
from infiltrator.config import Settings, load_settings
from infiltrator.dat import DEFAULT_EMULATOR, FBNEO, IS_BIOS, Dat
from infiltrator.dats import Wanted, load_dats, wanted_for
from infiltrator.library import emulator_dir, move_flat_library
from infiltrator.metadata import load_metadata
from infiltrator.names import Key, set_label, title
from infiltrator.personas import (
    CHOOSABLE,
    GAMEPAD,
    LIGHT_GUN,
    SPINNERS,
    Persona,
    PersonaOnTv,
    delete_persona,
    list_personas,
    load_persona,
    save_persona,
)
from infiltrator.rebuild import bios_ready
from infiltrator.safety import DropFolderBusy
from infiltrator.shelf import (
    add,
    build_shelf,
    current_shelf,
    demo_shelf,
    drop,
    dropped_games,
    fill_demo_shelf,
    fill_shelf,
    rotate,
    settle_emulators,
)
from infiltrator.sieve import SieveReport, rebuild_library, run_sieve
from infiltrator.sizes import Spend, TooBig, bios_paid_for, human, shelf_ledger
from infiltrator.standins import families_titled, standins
from infiltrator.tv import (
    preflight,
    publish_tv,
    romm_configured,
    shown_emulators,
    tell_romm,
)

app = typer.Typer(help="Slip into the stack, make it work, sneak back out.", no_args_is_help=True)
persona_app = typer.Typer(help="Who's playing.", no_args_is_help=True)
shelf_app = typer.Typer(help="What's on the shelf.", no_args_is_help=True)
issue_app = typer.Typer(help="Note a game that misbehaved.", no_args_is_help=True)
tune_app = typer.Typer(help="Save what it took to make a game play right.", no_args_is_help=True)
app.add_typer(persona_app, name="persona")
app.add_typer(shelf_app, name="shelf")
app.add_typer(issue_app, name="issue")
app.add_typer(tune_app, name="tune")

TRY_AGAIN = "Try again later!"
BUSY_EXIT = 75  # EX_TEMPFAIL: still copying in; the service treats it as success
SETTLE_SECONDS = 5.0  # how long the drop folder must sit still before the sieve trusts it
INPUT_CHOICES = {1: GAMEPAD, 2: GAMEPAD | SPINNERS, 3: GAMEPAD | SPINNERS | LIGHT_GUN}
CONTROLS_BY_NAME = {
    "gamepad": GAMEPAD,
    "spinners": GAMEPAD | SPINNERS,
    "lightgun": GAMEPAD | SPINNERS | LIGHT_GUN,
}

Verbose = Annotated[bool, typer.Option("--verbose", "-v", help="Show the nerd stuff.")]
New = Annotated[
    bool, typer.Option("--new", help="Only the games that arrived in the last 24 hours.")
]
Days = Annotated[
    int | None,
    typer.Option("--days", min=1, help="With --new: look back this many days instead of one."),
]


def _settings() -> Settings:
    return load_settings()


def _library_ready(settings: Settings) -> None:
    """Before anything reads or writes the library: move an old flat one into place."""
    move_flat_library(settings.library_dir)


def _db(settings: Settings) -> sqlite3.Connection:
    return connect(settings.db_path)


def _wanted(dats: Mapping[str, Dat], conn: sqlite3.Connection) -> Wanted:
    """What to build: every MAME 2003-Plus set, and the FBNeo sets of games chosen for it."""
    return wanted_for(dats, families_on(conn, FBNEO))


def _sync(settings: Settings, dats: Mapping[str, Dat], conn: sqlite3.Connection) -> int:
    # The metadata files are keyed by MAME names, replayed from MAME 0.78's: MAME's DAT only.
    meta = load_metadata(settings.metadata_dir, dats[DEFAULT_EMULATOR])
    return sync_games(conn, settings.library_dir, dats, meta)


def _give_up(err: Exception, verbose: bool, code: int = 1) -> typer.Exit:
    """The person sees one line; --verbose shows why."""
    typer.echo(TRY_AGAIN)
    if verbose:
        typer.echo(f"  ({type(err).__name__}: {err})")
    return typer.Exit(code)


@contextmanager
def _or_try_again_later(verbose: bool) -> Iterator[None]:
    try:
        yield
    except (typer.Exit, TooBig):
        raise  # a size refusal is the person's answer, not something to try again later
    except Exception as err:
        raise _give_up(err, verbose) from err


def _sync_tv(settings: Settings, dats: Mapping[str, Dat], conn: sqlite3.Connection) -> None:
    """Fill the TV shelf's empty slots, publish it, and tell RomM anything it missed.

    Every sieve runs this, new games or not, so a publish or a RomM call that
    failed last time is retried until the TV matches the shelf.
    """
    persona = tv_persona(conn)
    if persona is None:
        return
    _top_up(settings, conn, load_persona(conn, persona))
    publish_tv(settings, dats, conn)
    tell_romm(settings, conn)


def _top_up(settings: Settings, conn: sqlite3.Connection, who: Persona) -> None:
    """Settle the TV shelf's emulators, then fill its empty slots.

    During a demo, only games new since it began may fill a slot.
    """
    shown = shown_emulators(settings)
    settle_emulators(conn, who, shown, budget=settings.budget)
    since = demo_since(conn)
    if since is None:
        fill_shelf(conn, who, settings.shelf_size, emulators=shown, budget=settings.budget)
    else:
        arrived = arrived_keys_since(conn, shown, since)
        fill_demo_shelf(
            conn, who, settings.shelf_size, arrived, emulators=shown, budget=settings.budget
        )


def _tell_romm_or_shrug(settings: Settings, conn: sqlite3.Connection, verbose: bool) -> None:
    """At a shell, the change is made already; RomM catching up is the sieve timer's job."""
    try:
        tell_romm(settings, conn)
    except Exception as err:
        typer.echo("The TV will catch up shortly.")
        if verbose:
            typer.echo(f"  ({type(err).__name__}: {err})")


def _new_titles(dat: Dat, set_names: list[str]) -> dict[str, list[str]]:
    """One line per game, not per version: two Heavy Barrels are one new game."""
    by_family: dict[str, list[str]] = {}
    for name in set_names:
        by_family.setdefault(dat.family(dat.games[name]), []).append(name)
    titles: dict[str, list[str]] = {}
    for family, names in by_family.items():
        root = dat.games.get(family) or dat.games[names[0]]
        titles.setdefault(title(root.description), []).extend(
            set_label(dat.emulator, n) for n in names
        )
    return titles


def _all_new_titles(dats: Mapping[str, Dat], report: SieveReport) -> dict[str, list[str]]:
    """New games of every emulator; one title is one line, whichever emulators it came in."""
    titles: dict[str, list[str]] = {}
    for emulator, names in report.new_games.items():
        for game_title, labels in _new_titles(dats[emulator], names).items():
            titles.setdefault(game_title, []).extend(labels)
    return titles


def _echo_sieved(dats: Mapping[str, Dat], report: SieveReport, verbose: bool) -> None:
    """Titles for the person; with --verbose, every file and set the sieve touched."""
    for game_title, names in _all_new_titles(dats, report).items():
        line = f"New: {game_title}"
        typer.echo(f"{line}  [{', '.join(names)}]" if verbose else line)
    if not any(report.new_games.values()):
        typer.echo("Nothing new.")
    rars = [p for p in report.left_alone if p.suffix.lower() == ".rar"]
    if rars:
        typer.echo(f"Left alone: {len(rars)} .rar file(s), not supported yet.")
    if verbose:
        _echo_sieve_details(report)


def _echo_sieve_details(report: SieveReport) -> None:
    for path in report.deleted:
        typer.echo(f"  deleted {path}")
    for path in report.left_alone:
        typer.echo(f"  left alone {path}")
    for path, emulators in report.held.items():
        typer.echo(f"  held for {', '.join(emulators)}: {path} has chips no library set holds")
    for emulator, names in report.new_bios.items():
        for name in names:
            typer.echo(f"  bios {set_label(emulator, name)}")
    for emulator, names in report.blocked.items():
        for name in names:
            typer.echo(
                f"  not overwritten: {set_label(emulator, name)}.zip is in the library "
                "but isn't this set"
            )


@app.command()
def sieve(verbose: Verbose = False) -> None:
    """Keep the real games from the drop folder; delete the rest."""
    settings = _settings()
    try:
        _library_ready(settings)
    except Exception as err:
        raise _give_up(err, verbose) from err
    dats = load_dats(settings)
    conn = _db(settings)
    try:
        report = run_sieve(
            settings,
            dats,
            wanted=_wanted(dats, conn),
            settle_seconds=SETTLE_SECONDS,
            on_library_changed=lambda: _sync(settings, dats, conn),
        )
    except DropFolderBusy as err:
        raise _give_up(err, verbose, BUSY_EXIT) from err
    except Exception as err:
        raise _give_up(err, verbose) from err
    _echo_sieved(dats, report, verbose)
    with _or_try_again_later(verbose):
        _sync_tv(settings, dats, conn)


@app.command()
def rescan() -> None:
    """Rebuild the game list from the library."""
    settings = _settings()
    _library_ready(settings)
    count = _sync(settings, load_dats(settings), _db(settings))
    typer.echo(f"{count} games in the library.")


def _format_utc(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return ts


def _romm_status(settings: Settings, pending: bool) -> str:
    coll = f" (collection: {settings.romm_collection})" if settings.romm_collection else ""
    if not romm_configured(settings):
        return "not configured (pending)" if pending else "not configured"
    return f"pending{coll}" if pending else f"synced{coll}"


def _echo_library_counts(conn: sqlite3.Connection) -> None:
    counts = library_counts(conn)
    if not counts:
        typer.echo("Library: empty")
        return
    typer.echo("Library:")
    width = max(len(e) for e in counts)
    for emulator, (games, bios) in counts.items():
        noun = "game" if games == 1 else "games"
        suffix = f" ({bios} BIOS)" if bios else ""
        typer.echo(f"  {emulator.ljust(width)}  {games} {noun}{suffix}")


def _echo_shelf_budgets(settings: Settings, conn: sqlite3.Connection, on_tv: str | None) -> None:
    personas = list_personas(conn)
    if not personas:
        typer.echo("Shelves: none")
        return
    ordered = sorted(personas, key=lambda n: (n != on_tv, n))
    labels = [f"{name} (on TV)" if name == on_tv else name for name in ordered]
    width = max(len(label) for label in labels)
    budget = human(settings.budget.shelf)
    typer.echo("Shelves:")
    for name, label in zip(ordered, labels, strict=True):
        rows = current_shelf(conn, name)
        book = shelf_ledger(conn, name, settings.budget)
        slots = f"{len(rows)}/{settings.shelf_size} games"
        typer.echo(f"  {label.ljust(width)}  {slots}  {human(book.total)} of {budget}")


@app.command()
def status() -> None:
    """Show who's on the TV, demo mode, RomM sync, library counts, and shelf budgets."""
    settings = _settings()
    conn = _db(settings)
    on_tv = tv_persona(conn)
    since = demo_since(conn)
    typer.echo(f"TV: {on_tv or 'none'}")
    typer.echo(f"Demo: {'active since ' + _format_utc(since) if since else 'off'}")
    typer.echo(f"RomM: {_romm_status(settings, romm_pending(conn))}")
    _echo_library_counts(conn)
    _echo_shelf_budgets(settings, conn, on_tv)


def _parse_language(value: str) -> str | None:
    cleaned = value.strip()
    return None if not cleaned or cleaned.lower() == "any" else cleaned


def _parse_must_haves(value: str) -> tuple[str, ...]:
    return tuple(t.strip() for t in value.split(",") if t.strip())


def _input_choice_for(controls: frozenset[str]) -> int:
    if controls >= LIGHT_GUN:
        return 3
    if controls >= SPINNERS:
        return 2
    return 1


def _format_controls(controls: frozenset[str]) -> str:
    if controls == INPUT_CHOICES[1]:
        return "gamepad"
    if controls == INPUT_CHOICES[2]:
        return "gamepad, spinners"
    if controls == INPUT_CHOICES[3]:
        return "gamepad, spinners, light gun"
    return ", ".join(sorted(controls)) or "none"


def _prompt_persona(name: str, current: Persona | None = None) -> Persona:
    default_lang = "English" if current is None else (current.language or "any")
    default_kids = False if current is None else (not current.mature_ok)
    default_players = "any" if current is None else current.players
    default_plugged = 1 if current is None else _input_choice_for(current.controls)
    default_one_handed = False if current is None else current.one_handed

    language = typer.prompt("Language (or 'any')", default=default_lang)
    kids = typer.confirm("Is anyone playing under 18?", default=default_kids)
    players = typer.prompt(
        "Solo, together, or any?",
        default=default_players,
        type=click.Choice(["solo", "together", "any"]),
        show_choices=False,
    )
    plugged = typer.prompt(
        "What's plugged in? 1) a gamepad or joystick  2) also a spinner or trackball  "
        "3) also a light gun",
        default=default_plugged,
        type=click.IntRange(1, 3),
    )
    one_handed = typer.confirm("One hand or one button only?", default=default_one_handed)
    if current is not None and current.must_haves:
        favourites = typer.prompt(
            "Favourite games, comma-separated (or 'none')",
            default=", ".join(current.must_haves),
        )
        must_haves = () if favourites.strip().lower() == "none" else _parse_must_haves(favourites)
    else:
        favourites = typer.prompt(
            "Favourite games, comma-separated", default="", show_default=False
        )
        must_haves = _parse_must_haves(favourites)
    controls = (
        current.controls
        if current is not None and plugged == default_plugged
        else INPUT_CHOICES[plugged]
    )
    return Persona(
        name=name,
        language=_parse_language(language),
        mature_ok=not kids,
        players=players,
        controls=controls,
        one_handed=one_handed,
        must_haves=must_haves,
    )


@persona_app.command("add")
def persona_add(name: str) -> None:
    """Answer a few questions about who's playing."""
    persona = _prompt_persona(name)
    save_persona(_db(_settings()), persona)
    typer.echo(f"Saved {name}.")


@persona_app.command("list")
def persona_list() -> None:
    for name in list_personas(_db(_settings())):
        typer.echo(name)


@persona_app.command("show")
def persona_show(name: str) -> None:
    """Show a persona's saved answers."""
    who = _persona(_db(_settings()), name)
    typer.echo(f"Name: {who.name}")
    typer.echo(f"Language: {who.language or 'any'}")
    typer.echo(f"Mature: {'yes' if who.mature_ok else 'no'}")
    typer.echo(f"Players: {who.players}")
    typer.echo(f"Controls: {_format_controls(who.controls)}")
    typer.echo(f"One-handed: {'yes' if who.one_handed else 'no'}")
    typer.echo(f"Must-haves: {', '.join(who.must_haves) if who.must_haves else 'none'}")


@persona_app.command("edit")
def persona_edit(
    name: str,
    language: Annotated[str | None, typer.Option(help="Language, or 'any'.")] = None,
    mature: Annotated[
        bool | None, typer.Option("--mature/--no-mature", help="Allow mature games.")
    ] = None,
    players: Annotated[
        Literal["solo", "together", "any"] | None,
        typer.Option(help="Solo, together, or any."),
    ] = None,
    controls: Annotated[
        Literal["gamepad", "spinners", "lightgun"] | None,
        typer.Option(help="What's plugged in."),
    ] = None,
    one_handed: Annotated[
        bool | None,
        typer.Option("--one-handed/--no-one-handed", help="One hand or one button only."),
    ] = None,
    must_haves: Annotated[
        str | None,
        typer.Option("--must-haves", help="Favourite games, comma-separated (empty to clear)."),
    ] = None,
) -> None:
    """Update a persona's answers, interactively or with options."""
    conn = _db(_settings())
    who = _persona(conn, name)
    options = (language, mature, players, controls, one_handed, must_haves)
    if all(opt is None for opt in options):
        updated = _prompt_persona(name, current=who)
    else:
        updated = Persona(
            name=name,
            language=who.language if language is None else _parse_language(language),
            mature_ok=who.mature_ok if mature is None else mature,
            players=who.players if players is None else players,
            controls=who.controls if controls is None else CONTROLS_BY_NAME[controls],
            one_handed=who.one_handed if one_handed is None else one_handed,
            must_haves=who.must_haves if must_haves is None else _parse_must_haves(must_haves),
        )
    save_persona(conn, updated)
    typer.echo(f"Saved {name}.")


@persona_app.command("rm")
def persona_rm(name: str) -> None:
    """Remove a persona and its shelf."""
    conn = _db(_settings())
    _persona(conn, name)
    try:
        delete_persona(conn, name)
    except PersonaOnTv as err:
        typer.echo(
            f"{name} is on the TV. Switch with 'infiltrator play <other>' before removing {name}."
        )
        raise typer.Exit(1) from err
    typer.echo(f"Removed {name}.")


def _persona(conn: sqlite3.Connection, name: str) -> Persona:
    try:
        return load_persona(conn, name)
    except KeyError as err:
        typer.echo(f"No one called {name} yet. Try: infiltrator persona add {name}")
        raise typer.Exit(1) from err


@app.command()
def play(persona: str, new: New = False, days: Days = None, verbose: Verbose = False) -> None:
    """Put this persona's shelf on the TV."""
    if days is not None and not new:
        raise typer.BadParameter("goes with --new.", param_hint="--days")
    if new:
        _play_new(persona, days or 1, verbose)
        return
    settings = _settings()
    conn = _db(settings)
    who = _persona(conn, persona)
    with _or_try_again_later(verbose):
        _library_ready(settings)
        dats = load_dats(settings)
        preflight(settings)
        set_tv_persona(conn, persona)
        shown = shown_emulators(settings)
        settle_emulators(conn, who, shown, budget=settings.budget)
        fill_shelf(conn, who, settings.shelf_size, emulators=shown, budget=settings.budget)
        publish_tv(settings, dats, conn)
    _tell_romm_or_shrug(settings, conn, verbose)
    shelf_show(persona)


def _window_words(days: int) -> str:
    return "the last 24 hours" if days == 1 else f"the last {days} days"


def _play_new(persona: str, days: int, verbose: bool) -> None:
    """Put the last *days* of arrivals on the TV as this persona's shelf, until a normal play."""
    settings = _settings()
    conn = _db(settings)
    who = _persona(conn, persona)
    since = window_start(days)
    with _or_try_again_later(verbose):
        _library_ready(settings)
        dats = load_dats(settings)
        preflight(settings)
        shown = shown_emulators(settings)
        arrived = arrived_keys_since(conn, shown, since)
        if not demo_shelf(
            conn, who, settings.shelf_size, arrived, emulators=shown, budget=settings.budget
        ):
            typer.echo(f"Nothing new for {persona} in {_window_words(days)}.")
            return
        # a set of an emulator the TV can't show goes too
        settle_emulators(conn, who, shown, budget=settings.budget)
        set_tv_persona(conn, persona)
        start_demo(conn, since)
        publish_tv(settings, dats, conn)
    _tell_romm_or_shrug(settings, conn, verbose)
    shelf_show(persona)


@contextmanager
def _changing_shelf(
    settings: Settings, conn: sqlite3.Connection, who: Persona, verbose: bool = False
) -> Iterator[frozenset[str]]:
    """Around a shelf change: refuse before it if the TV can't follow, publish after it.

    Before the change, each shelved game is put on the emulator chosen for it. Yields the
    emulators the TV can show, for the change to place games with.
    """
    on_tv = tv_persona(conn) == who.name
    with _or_try_again_later(verbose):
        _library_ready(settings)
        dats = load_dats(settings) if on_tv else {}
        if on_tv:
            preflight(settings)
        shown = shown_emulators(settings)
        settle_emulators(conn, who, shown, budget=settings.budget)
        yield shown
        if on_tv:
            end_demo(conn)
            publish_tv(settings, dats, conn)


@shelf_app.command("show")
def shelf_show(persona: str) -> None:
    conn = _db(_settings())
    _persona(conn, persona)
    rows = current_shelf(conn, persona)
    if not rows:
        typer.echo("The shelf is empty. Try: infiltrator shelf build " + persona)
    flagged = open_issue_keys(conn)
    for row in rows:
        note = " (open issue)" if _key(row) in flagged else ""
        typer.echo(f"{row['title']}{note}")


def _key(row: sqlite3.Row) -> Key:
    return (row["emulator"], row["set_name"])


def _size_lines(rows: list[sqlite3.Row], book: Spend) -> list[tuple[str, int]]:
    """A line per shelved game, then the BIOS sets they need: everything the TV is holding."""
    games = [(row["title"] or set_label(*_key(row)), row["size_bytes"] or 0) for row in rows]
    bios = bios_paid_for(book, [_key(row) for row in rows])
    return games + [(f"{set_label(*k)} (BIOS)", book.size(k)) for k in bios]


@shelf_app.command("size")
def shelf_size(persona: str) -> None:
    """How much of the TV this shelf takes, game by game, against the budget."""
    settings = _settings()
    conn = _db(settings)
    _persona(conn, persona)
    rows = current_shelf(conn, persona)
    if not rows:
        typer.echo("The shelf is empty. Try: infiltrator shelf build " + persona)
        return
    book = shelf_ledger(conn, persona, settings.budget)
    lines = _size_lines(rows, book)
    width = max(len("Total"), *(len(name) for name, _size in lines or [("", 0)]))
    for name, size in lines:
        typer.echo(f"{name.ljust(width)}  {human(size).rjust(8)}")
    budget = human(settings.budget.shelf)
    typer.echo(f"{'Total'.ljust(width)}  {human(book.total).rjust(8)}  of {budget}")


@shelf_app.command("build")
def shelf_build(persona: str, verbose: Verbose = False) -> None:
    settings = _settings()
    conn = _db(settings)
    who = _persona(conn, persona)
    with _changing_shelf(settings, conn, who, verbose=verbose) as shown:
        build_shelf(conn, who, settings.shelf_size, emulators=shown, budget=settings.budget)
    _tell_romm_or_shrug(settings, conn, verbose=verbose)
    shelf_show(persona)


@shelf_app.command("rotate")
def shelf_rotate(
    persona: str, count: Annotated[int, typer.Option(min=1)] = 1, verbose: Verbose = False
) -> None:
    """Swap the longest-shelved games for fresh ones."""
    settings = _settings()
    conn = _db(settings)
    who = _persona(conn, persona)
    with _changing_shelf(settings, conn, who, verbose=verbose) as shown:
        out, incoming = rotate(
            conn, who, settings.shelf_size, count, emulators=shown, budget=settings.budget
        )
    if not incoming:
        typer.echo("Nothing new to rotate in.")
    _echo_moves(conn, out, incoming)
    _tell_romm_or_shrug(settings, conn, verbose=verbose)


def _titles(conn: sqlite3.Connection) -> dict[str, str]:
    """Set → title, every emulator's, keyed as `set_label` names a set."""
    rows = conn.execute("SELECT emulator, set_name, title FROM games")
    return {set_label(r["emulator"], r["set_name"]): r["title"] for r in rows}


def _echo_moves(conn: sqlite3.Connection, out: list[str], incoming: list[str]) -> None:
    """One line per game that left or arrived, by title."""
    titles = _titles(conn)
    for name in out:
        typer.echo(f"Out: {titles.get(name, name)}")
    for name in incoming:
        typer.echo(f"In: {titles.get(name, name)}")


@shelf_app.command("drop")
def shelf_drop(persona: str, title: str, verbose: Verbose = False) -> None:
    """Take a game off the shelf and keep it off until you add it back."""
    settings = _settings()
    conn = _db(settings)
    who = _persona(conn, persona)
    with _changing_shelf(settings, conn, who, verbose=verbose) as shown:
        dropped = drop(conn, who, title, emulators=shown)
    typer.echo(f"Out: {dropped}")
    _tell_romm_or_shrug(settings, conn, verbose=verbose)


@shelf_app.command("drops")
def shelf_drops(persona: str, verbose: Verbose = False) -> None:
    """List the games taken off this persona's shelf."""
    conn = _db(_settings())
    who = _persona(conn, persona)
    rows = dropped_games(conn, who)
    if not rows:
        typer.echo("No dropped games.")
        return
    for item in rows:
        extra = f" [{item.family}]" if verbose else ""
        typer.echo(f"{item.at[:10]}  {item.title}{extra}")


@shelf_app.command("add")
def shelf_add(persona: str, title: str, verbose: Verbose = False) -> None:
    """Put a game on the shelf. On a full shelf, the longest-shelved game makes room."""
    settings = _settings()
    conn = _db(settings)
    who = _persona(conn, persona)
    try:
        with _changing_shelf(settings, conn, who, verbose=verbose) as shown:
            out, incoming = add(
                conn, who, title, settings.shelf_size, emulators=shown, budget=settings.budget
            )
    except TooBig as err:
        typer.echo(str(err))
        raise typer.Exit(1) from err
    except typer.Exit:
        _echo_awaited_bios(settings, conn, title)
        raise
    _echo_moves(conn, out, incoming)
    _tell_romm_or_shrug(settings, conn, verbose=verbose)


def _set_for_title(conn: sqlite3.Connection, game_title: str) -> str | None:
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


def _choosable_for_title(conn: sqlite3.Connection, game_title: str) -> Key | None:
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


@issue_app.command("log")
def issue_log(
    game: str,
    device: Annotated[str, typer.Option(help="Which TV or box.")],
    note: Annotated[str, typer.Option(help="What happened.")],
) -> None:
    conn = _db(_settings())
    found = _choosable_for_title(conn, game)
    if found is None:
        typer.echo(f"Couldn't find {game}.")
        raise typer.Exit(1)
    issue_id = log_issue(conn, *found, device, note)
    typer.echo(f"Noted (#{issue_id}).")


@issue_app.command("resolve")
def issue_resolve(issue_id: int) -> None:
    """Mark an open issue resolved."""
    conn = _db(_settings())
    if not resolve_issue(conn, issue_id):
        typer.echo(f"No open issue #{issue_id}.")
        raise typer.Exit(1)
    typer.echo(f"Resolved #{issue_id}.")


@issue_app.command("list")
def issue_list(
    game: Annotated[str | None, typer.Option(help="Only issues for this game.")] = None,
    device: Annotated[str | None, typer.Option(help="Only issues on this device.")] = None,
    include_resolved: Annotated[
        bool, typer.Option("--all", help="Include resolved issues.")
    ] = False,
    verbose: Verbose = False,
) -> None:
    conn = _db(_settings())
    key = None
    if game is not None:
        key = _choosable_for_title(conn, game)
        if key is None:
            typer.echo(f"Couldn't find {game}.")
            raise typer.Exit(1)
    rows = conn.execute("SELECT emulator, set_name, title FROM games")
    titles = {(r["emulator"], r["set_name"]): r["title"] for r in rows}
    for row in list_issues(conn, include_resolved=include_resolved, device=device, key=key):
        name = titles.get((row["emulator"], row["set_name"]), row["set_name"])
        extra = f" [{row['set_name']}]" if verbose else ""
        status = " [resolved]" if row["resolved_at"] else ""
        typer.echo(
            f"#{row['id']}  {row['at'][:10]}  {name}{extra} on {row['device']}: "
            f"{row['note']}{status}"
        )


def _emulator_refusal(settings: Settings, emulator: str) -> str | None:
    """Why a game can't be put on this emulator here; None when it can."""
    if emulator not in IS_BIOS:
        return f"No emulator called {emulator}. Try: {', '.join(IS_BIOS)}"
    if emulator == FBNEO and settings.fbneo_dat_path is None:
        return "FBNeo isn't set up here."
    return None


def _family_of(conn: sqlite3.Connection, set_name: str) -> str:
    """The game a MAME 2003-Plus set is a version of."""
    row = conn.execute(
        "SELECT family FROM games WHERE emulator = ? AND set_name = ?",
        (DEFAULT_EMULATOR, set_name),
    ).fetchone()
    return row["family"]


EmulatorOption = Annotated[
    str | None,
    typer.Option(help=f"Run the game on this emulator from now on: {', '.join(IS_BIOS)}."),
]


@tune_app.command("set")
def tune_set(
    game: str,
    device: Annotated[str, typer.Option(help="Which TV or box.")],
    settings: Annotated[str, typer.Option(help="The remap or settings that fixed it.")],
    emulator: EmulatorOption = None,
) -> None:
    """A tuned game counts as playable on that pad, whatever MAME lists its control as."""
    config = _settings()
    conn = _db(config)
    refusal = None if emulator is None else _emulator_refusal(config, emulator)
    if refusal is not None:
        typer.echo(refusal)
        raise typer.Exit(1)
    set_name = _set_for_title(conn, game)
    family = _family_of(conn, set_name) if set_name else _family_held_for(config, game, emulator)
    if family is None:
        typer.echo(f"Couldn't find {game}.")
        raise typer.Exit(1)
    set_tuning(conn, DEFAULT_EMULATOR, set_name or family, device, settings)
    if emulator is None:
        typer.echo("Saved.")
        return
    choose_emulator(conn, family, emulator)
    typer.echo("Saved.")
    _follow_choice(config, conn, family, emulator)


def _tuning_entries(
    conn: sqlite3.Connection,
) -> list[tuple[str, str, str | None, str | None, str | None]]:
    """(title, set_name, chosen_emulator, device, settings) for every tuned or switched game."""
    by_set = {
        (r["emulator"], r["set_name"]): (r["family"], r["title"])
        for r in conn.execute("SELECT emulator, set_name, family, title FROM games")
    }
    by_family = family_titles(conn)
    choices = emulator_choices(conn)
    entries: list[tuple[str, str, str | None, str | None, str | None]] = []
    seen_families: set[str] = set()
    for row in list_tuning(conn):
        info = by_set.get((row["emulator"], row["set_name"]))
        family = info[0] if info else row["set_name"]
        name = (info[1] if info and info[1] else None) or by_family.get(family) or row["set_name"]
        seen_families.add(family)
        entries.append((name, row["set_name"], choices.get(family), row["device"], row["settings"]))
    for family, chosen in choices.items():
        if family not in seen_families:
            entries.append((by_family.get(family, family), family, chosen, None, None))
    return sorted(entries, key=lambda e: (e[0].casefold(), e[3] or "", e[1]))


@tune_app.command("list")
def tune_list(verbose: Verbose = False) -> None:
    """List tuned games and games switched to another emulator."""
    entries = _tuning_entries(_db(_settings()))
    if not entries:
        typer.echo("No tuned games.")
        return
    for name, set_name, chosen, device, settings in entries:
        extra = f" [{set_name}]" if verbose else ""
        emu = f" ({chosen})" if chosen else ""
        if device is not None:
            typer.echo(f"{name}{extra}{emu} on {device}: {settings}")
        else:
            typer.echo(f"{name}{extra}{emu}")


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


def _tuned_targets(
    config: Settings, conn: sqlite3.Connection, game: str
) -> tuple[list[Key], set[str]]:
    """Find saved control_tuning keys and game_emulators families for a title or set name."""
    rows = conn.execute(
        "SELECT set_name, family FROM games "
        "WHERE title = ? COLLATE NOCASE OR set_name = ? COLLATE NOCASE "
        "OR family = ? COLLATE NOCASE",
        (game, game, game),
    ).fetchall()
    families = {r["family"] for r in rows} | {game}
    names = {r["set_name"] for r in rows} | families
    tuning_keys, matched_families = _match_tuned(conn, names, families)
    if tuning_keys or matched_families:
        return tuning_keys, matched_families
    try:
        dat_families = families_titled(load_dats(config)[DEFAULT_EMULATOR], game)
    except Exception:
        return [], set()
    return _match_tuned(conn, dat_families, dat_families)


def _sync_tv_or_shrug(config: Settings, conn: sqlite3.Connection, verbose: bool) -> None:
    try:
        _library_ready(config)
        _sync_tv(config, load_dats(config), conn)
    except Exception as err:
        typer.echo("The TV will catch up shortly.")
        if verbose:
            typer.echo(f"  ({type(err).__name__}: {err})")


@tune_app.command("rm")
def tune_rm(
    game: str,
    device: Annotated[str | None, typer.Option(help="Remove tuning for this device only.")] = None,
    verbose: Verbose = False,
) -> None:
    """Remove saved control tuning (and emulator choice, unless --device is given)."""
    config = _settings()
    conn = _db(config)
    tuning_keys, families = _tuned_targets(config, conn, game)
    removed_tuning = sum(delete_tuning(conn, emu, s, device=device) for emu, s in tuning_keys)
    if device is not None:
        if removed_tuning == 0:
            typer.echo(f"No tuning for {game} on {device}.")
            raise typer.Exit(1)
        typer.echo("Removed.")
        return
    removed_emulator = sum(1 for family in sorted(families) if remove_emulator_choice(conn, family))
    if removed_tuning == 0 and removed_emulator == 0:
        typer.echo(f"No tuning for {game}.")
        raise typer.Exit(1)
    typer.echo("Removed.")
    if removed_emulator and tv_persona(conn) is not None:
        _sync_tv_or_shrug(config, conn, verbose)


def _family_held_for(settings: Settings, game_title: str, emulator: str | None) -> str | None:
    """The game so titled that only another emulator's set list can make a set of.

    For a game with no MAME 2003-Plus set in the library: the files on hand may still suit the
    emulator being chosen. It is named by its MAME title, and must have a stand-in there.
    """
    if emulator in (None, DEFAULT_EMULATOR):
        return None
    dats = load_dats(settings)
    mame = dats[DEFAULT_EMULATOR]
    families = families_titled(mame, game_title)
    return min(standins(mame, dats[emulator], families), default=None)


def _awaited_bios(
    settings: Settings, dats: Mapping[str, Dat], family: str, emulator: str
) -> list[str]:
    """The BIOS sets this game's sets on an emulator need and the library does not hold."""
    if emulator == DEFAULT_EMULATOR or emulator not in dats:
        return []
    dat, folder = dats[emulator], emulator_dir(settings.library_dir, emulator)
    names = standins(dats[DEFAULT_EMULATOR], dat, [family]).get(family, ())
    waiting = [dat.games[n] for n in names if not bios_ready(dat.games[n], dat, folder)]
    return sorted({dat.bios_of(g).name for g in waiting})


def _bios_note(emulator: str, bios: list[str]) -> str:
    files = ", ".join(f"{name}.zip" for name in bios)
    return f"needs a BIOS for {emulator}: put {files} in the drop folder."


def _echo_awaited_bios(settings: Settings, conn: sqlite3.Connection, game_title: str) -> None:
    """After a refusal: if the game so titled is only waiting for a BIOS, say which."""
    try:
        dats = load_dats(settings)
        families = families_titled(dats[DEFAULT_EMULATOR], game_title)
        chosen = conn.execute("SELECT family, emulator FROM game_emulators").fetchall()
        for row in (r for r in chosen if r["family"] in families):
            bios = _awaited_bios(settings, dats, row["family"], row["emulator"])
            if bios:
                typer.echo(f"{game_title} {_bios_note(row['emulator'], bios)}")
    except Exception:
        return  # the refusal has been said; a note that can't be worked out adds nothing


def _build_choices(settings: Settings, conn: sqlite3.Connection) -> None:
    """What a sieve with an empty drop folder would do: build, catalogue, then show the TV.

    The chosen games' FBNeo sets are made from chips the library holds already, so nobody
    has to wait for the sieve timer to see a choice take effect.
    """
    _library_ready(settings)
    dats = load_dats(settings)
    if FBNEO in dats:
        rebuild_library(settings, dats, {FBNEO: _wanted(dats, conn)[FBNEO]})
    _sync(settings, dats, conn)
    _sync_tv(settings, dats, conn)


def _on_emulator(conn: sqlite3.Connection, family: str, emulator: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM games WHERE emulator = ? AND family = ? AND is_bios = 0",
        (emulator, family),
    ).fetchone()
    return row is not None


def _sieve_choices(settings: Settings, conn: sqlite3.Connection) -> None:
    """A sieve now, for a chosen game whose chips are still in the drop folder."""
    dats = load_dats(settings)
    run_sieve(
        settings,
        dats,
        wanted=_wanted(dats, conn),
        settle_seconds=SETTLE_SECONDS,
        on_library_changed=lambda: _sync(settings, dats, conn),
    )
    _sync_tv(settings, dats, conn)


def _not_yet(settings: Settings, family: str, emulator: str) -> str:
    bios = _awaited_bios(settings, load_dats(settings), family, emulator)
    if bios:
        return f"Not on {emulator} yet: it {_bios_note(emulator, bios)}"
    return f"Not on {emulator} yet: the next sieve builds it once its chips are in."


def _follow_choice(
    settings: Settings, conn: sqlite3.Connection, family: str, emulator: str
) -> None:
    """Make the choice real now; if that fails, the sieve timer will.

    From the library's own chips first. A game the library has no set of at all has its chips
    in the drop folder still, so that takes a sieve.
    """
    try:
        _build_choices(settings, conn)
        if not _on_emulator(conn, family, emulator):
            _sieve_choices(settings, conn)
    except Exception:
        typer.echo("The TV will catch up shortly.")
        return
    if not _on_emulator(conn, family, emulator):
        typer.echo(_not_yet(settings, family, emulator))
