"""infiltrator: point it at a pile of arcade files, get a shelf of games."""

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal

import click
import typer

from infiltrator.catalogue import connect
from infiltrator.catalogue.a11y import (
    A11Y_TAGS,
    delete_a11y_tag,
    list_a11y_tags,
    normalize_tag,
    set_a11y_tag,
)
from infiltrator.catalogue.arrivals import arrived_keys_since, window_start
from infiltrator.catalogue.emulators import choose_emulator, remove_emulator_choice
from infiltrator.catalogue.games import family_titles, library_counts
from infiltrator.catalogue.issues import list_issues, log_issue, open_issue_keys, resolve_issue
from infiltrator.catalogue.tuning import delete_tuning, set_tuning
from infiltrator.catalogue.tv import (
    demo_since,
    end_demo,
    romm_pending,
    set_tv_persona,
    start_demo,
    tv_persona,
)
from infiltrator.choices import (
    awaited_bios_notes,
    emulator_refusal,
    family_held_for,
    follow_choice,
    sync_library,
    wanted_sets,
)
from infiltrator.config import Settings, load_settings
from infiltrator.dat import DEFAULT_EMULATOR, IS_BIOS, Dat
from infiltrator.dats import load_dats
from infiltrator.library import move_flat_library
from infiltrator.lookup import (
    choosable_for_title,
    family_of,
    label_titles,
    set_for_title,
    set_titles,
    tuned_targets,
    tuning_entries,
)
from infiltrator.names import Key, set_label, title
from infiltrator.personas import (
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
from infiltrator.safety import DropFolderBusy
from infiltrator.scan import rar_extractor
from infiltrator.shelf import (
    add,
    build_shelf,
    current_shelf,
    demo_shelf,
    drop,
    dropped_games,
    fill_shelf,
    next_rotation_at,
    rotate,
    rotation_due,
    settle_emulators,
)
from infiltrator.sieve import SieveReport, run_sieve
from infiltrator.sizes import Spend, TooBig, bios_paid_for, human, shelf_ledger
from infiltrator.tv import (
    preflight,
    publish_tv,
    romm_configured,
    shown_emulators,
    sync_tv,
    tell_romm,
)

app = typer.Typer(help="Slip into the stack, make it work, sneak back out.", no_args_is_help=True)
persona_app = typer.Typer(help="Who's playing.", no_args_is_help=True)
shelf_app = typer.Typer(help="What's on the shelf.", no_args_is_help=True)
issue_app = typer.Typer(help="Note a game that misbehaved.", no_args_is_help=True)
tune_app = typer.Typer(help="Save what it took to make a game play right.", no_args_is_help=True)
a11y_app = typer.Typer(help="Curate accessibility tags for games.", no_args_is_help=True)
app.add_typer(persona_app, name="persona")
app.add_typer(shelf_app, name="shelf")
app.add_typer(issue_app, name="issue")
app.add_typer(tune_app, name="tune")
app.add_typer(a11y_app, name="a11y")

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
EmulatorOption = Annotated[
    str | None,
    typer.Option(help=f"Run the game on this emulator from now on: {', '.join(IS_BIOS)}."),
]


def _settings() -> Settings:
    return load_settings()


def _library_ready(settings: Settings) -> None:
    """Before anything reads or writes the library: move an old flat one into place."""
    move_flat_library(settings.library_dir)


def _db(settings: Settings) -> sqlite3.Connection:
    return connect(settings.db_path)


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


def _shrug_tv(err: Exception, verbose: bool) -> None:
    typer.echo("The TV will catch up shortly.")
    if verbose:
        typer.echo(f"  ({type(err).__name__}: {err})")


def _tell_romm_or_shrug(settings: Settings, conn: sqlite3.Connection, verbose: bool) -> None:
    """At a shell, the change is made already; RomM catching up is the sieve timer's job."""
    try:
        tell_romm(settings, conn)
    except Exception as err:
        _shrug_tv(err, verbose)


def _sync_tv_or_shrug(config: Settings, conn: sqlite3.Connection, verbose: bool) -> None:
    try:
        _library_ready(config)
        sync_tv(config, load_dats(config), conn)
    except Exception as err:
        _shrug_tv(err, verbose)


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
        if rar_extractor() is None:
            typer.echo(f"Left alone: {len(rars)} .rar file(s), no rar extractor installed.")
        else:
            typer.echo(f"Left alone: {len(rars)} .rar file(s).")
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
            wanted=wanted_sets(dats, conn),
            settle_seconds=SETTLE_SECONDS,
            on_library_changed=lambda: sync_library(settings, dats, conn),
        )
    except DropFolderBusy as err:
        raise _give_up(err, verbose, BUSY_EXIT) from err
    except Exception as err:
        raise _give_up(err, verbose) from err
    _echo_sieved(dats, report, verbose)
    with _or_try_again_later(verbose):
        sync_tv(settings, dats, conn)


@app.command()
def rescan() -> None:
    """Rebuild the game list from the library."""
    settings = _settings()
    _library_ready(settings)
    count = sync_library(settings, load_dats(settings), _db(settings))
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


def _rotate_status(
    settings: Settings, conn: sqlite3.Connection, on_tv: str | None, since: str | None
) -> str | None:
    if settings.rotate_days is None:
        return None
    days = "1 day" if settings.rotate_days == 1 else f"{settings.rotate_days} days"
    count = f", {settings.rotate_count} at a time" if settings.rotate_count > 1 else ""
    base = f"every {days}{count}"
    if on_tv is None:
        return base
    if since is not None:
        return f"{base} (paused during demo)"
    due_at = next_rotation_at(conn, on_tv, settings.rotate_days)
    if due_at is None:
        return f"{base} (shelf empty)"
    if datetime.now(UTC) >= due_at:
        return f"{base} (due now)"
    return f"{base} (next {_format_utc(due_at.isoformat())})"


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
    rot = _rotate_status(settings, conn, on_tv, since)
    if rot is not None:
        typer.echo(f"Rotate: {rot}")
    _echo_library_counts(conn)
    _echo_shelf_budgets(settings, conn, on_tv)


def _parse_language(value: str) -> str | None:
    cleaned = value.strip()
    return None if not cleaned or cleaned.lower() == "any" else cleaned


def _parse_must_haves(value: str) -> tuple[str, ...]:
    return tuple(t.strip() for t in value.split(",") if t.strip())


def _parse_a11y_tags(value: str) -> frozenset[str]:
    cleaned = value.strip()
    if not cleaned or cleaned.lower() == "none":
        return frozenset()
    tags = []
    for raw in cleaned.split(","):
        if not raw.strip():
            continue
        try:
            tags.append(normalize_tag(raw))
        except ValueError as err:
            raise typer.BadParameter(str(err), param_hint="--a11y") from err
    return frozenset(tags)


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
        a11y_tags=current.a11y_tags if current is not None else frozenset(),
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
    if who.a11y_tags:
        typer.echo(f"Accessibility: {', '.join(sorted(who.a11y_tags))}")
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
    a11y: Annotated[
        str | None,
        typer.Option(
            "--a11y",
            help="Required accessibility tags, comma-separated (empty or 'none' to clear).",
        ),
    ] = None,
    must_haves: Annotated[
        str | None,
        typer.Option("--must-haves", help="Favourite games, comma-separated (empty to clear)."),
    ] = None,
) -> None:
    """Update a persona's answers, interactively or with options."""
    conn = _db(_settings())
    who = _persona(conn, name)
    options = (language, mature, players, controls, one_handed, a11y, must_haves)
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
            a11y_tags=who.a11y_tags if a11y is None else _parse_a11y_tags(a11y),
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


def _resolve_rotate_persona(conn: sqlite3.Connection, persona: str | None) -> Persona:
    if persona is not None:
        return _persona(conn, persona)
    on_tv = tv_persona(conn)
    if on_tv is None:
        typer.echo("No one is on the TV yet. Name a persona or run: infiltrator play <persona>")
        raise typer.Exit(1)
    return _persona(conn, on_tv)


@shelf_app.command("rotate")
def shelf_rotate(
    persona: Annotated[
        str | None, typer.Argument(help="Persona to rotate (defaults to who's on the TV).")
    ] = None,
    count: Annotated[int | None, typer.Option(min=1)] = None,
    due: Annotated[
        bool, typer.Option("--due", help="Only rotate when the schedule says it's time.")
    ] = False,
    every_days: Annotated[
        int | None,
        typer.Option("--every-days", min=1, help="With --due: days between rotations."),
    ] = None,
    verbose: Verbose = False,
) -> None:
    """Swap the longest-shelved games for fresh ones."""
    if every_days is not None and not due:
        raise typer.BadParameter("goes with --due.", param_hint="--every-days")
    settings = _settings()
    conn = _db(settings)
    who = _resolve_rotate_persona(conn, persona)
    rotate_count = settings.rotate_count if count is None else count
    if due:
        days = settings.rotate_days if every_days is None else every_days
        if days is None:
            typer.echo("No rotation schedule set. Set rotate_days in config or pass --every-days.")
            raise typer.Exit(1)
        if tv_persona(conn) == who.name and demo_since(conn) is not None:
            typer.echo("Demo mode is active; skipping scheduled rotation.")
            return
        if not rotation_due(conn, who.name, days):
            typer.echo("Not due yet.")
            return
    with _changing_shelf(settings, conn, who, verbose=verbose) as shown:
        out, incoming = rotate(
            conn, who, settings.shelf_size, rotate_count, emulators=shown, budget=settings.budget
        )
    if not incoming:
        typer.echo("Nothing new to rotate in.")
    _echo_moves(conn, out, incoming)
    _tell_romm_or_shrug(settings, conn, verbose=verbose)


def _echo_moves(conn: sqlite3.Connection, out: list[str], incoming: list[str]) -> None:
    """One line per game that left or arrived, by title."""
    titles = label_titles(conn)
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
        for note in awaited_bios_notes(settings, conn, title):
            typer.echo(note)
        raise
    _echo_moves(conn, out, incoming)
    _tell_romm_or_shrug(settings, conn, verbose=verbose)


@issue_app.command("log")
def issue_log(
    game: str,
    device: Annotated[str, typer.Option(help="Which TV or box.")],
    note: Annotated[str, typer.Option(help="What happened.")],
) -> None:
    conn = _db(_settings())
    found = choosable_for_title(conn, game)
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
        key = choosable_for_title(conn, game)
        if key is None:
            typer.echo(f"Couldn't find {game}.")
            raise typer.Exit(1)
    titles = set_titles(conn)
    for row in list_issues(conn, include_resolved=include_resolved, device=device, key=key):
        name = titles.get((row["emulator"], row["set_name"]), row["set_name"])
        extra = f" [{row['set_name']}]" if verbose else ""
        status = " [resolved]" if row["resolved_at"] else ""
        typer.echo(
            f"#{row['id']}  {row['at'][:10]}  {name}{extra} on {row['device']}: "
            f"{row['note']}{status}"
        )


@tune_app.command("set")
def tune_set(
    game: str,
    device: Annotated[str, typer.Option(help="Which TV or box.")],
    settings: Annotated[str, typer.Option(help="The remap or settings that fixed it.")],
    emulator: EmulatorOption = None,
    verbose: Verbose = False,
) -> None:
    """A tuned game counts as playable on that pad, whatever MAME lists its control as."""
    config = _settings()
    conn = _db(config)
    refusal = None if emulator is None else emulator_refusal(config, emulator)
    if refusal is not None:
        typer.echo(refusal)
        raise typer.Exit(1)
    set_name = set_for_title(conn, game)
    if set_name:
        family: str | None = family_of(conn, set_name)
    else:
        chosen = choosable_for_title(conn, game)
        family = (
            family_of(conn, chosen[1], chosen[0])
            if chosen is not None
            else family_held_for(config, game, emulator)
        )
    if family is None:
        typer.echo(f"Couldn't find {game}.")
        raise typer.Exit(1)
    set_tuning(conn, DEFAULT_EMULATOR, set_name or family, device, settings)
    if emulator is None:
        typer.echo("Saved.")
        return
    choose_emulator(conn, family, emulator)
    typer.echo("Saved.")
    try:
        note = follow_choice(config, conn, family, emulator, settle_seconds=SETTLE_SECONDS)
    except DropFolderBusy as err:
        typer.echo(f"Not on {emulator} yet: the drop folder is busy; the next sieve will build it.")
        if verbose:
            typer.echo(f"  ({type(err).__name__}: {err})")
        raise typer.Exit(BUSY_EXIT) from err
    except Exception as err:
        _shrug_tv(err, verbose)
        return
    if note is not None:
        typer.echo(note)


@tune_app.command("list")
def tune_list(verbose: Verbose = False) -> None:
    """List tuned games and games switched to another emulator."""
    entries = tuning_entries(_db(_settings()))
    if not entries:
        typer.echo("No tuned games.")
        return
    for entry in entries:
        extra = f" [{entry.set_name}]" if verbose else ""
        emu = f" ({entry.emulator})" if entry.emulator else ""
        if entry.device is not None:
            typer.echo(f"{entry.title}{extra}{emu} on {entry.device}: {entry.settings}")
        else:
            typer.echo(f"{entry.title}{extra}{emu}")


@tune_app.command("rm")
def tune_rm(
    game: str,
    device: Annotated[str | None, typer.Option(help="Remove tuning for this device only.")] = None,
    verbose: Verbose = False,
) -> None:
    """Remove saved control tuning (and emulator choice, unless --device is given)."""
    config = _settings()
    conn = _db(config)
    tuning_keys, families = tuned_targets(config, conn, game)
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


def _a11y_family(
    conn: sqlite3.Connection, game: str, *, allow_existing: bool = False
) -> str | None:
    chosen = choosable_for_title(conn, game)
    if chosen is not None:
        return family_of(conn, chosen[1], chosen[0])
    row = conn.execute(
        "SELECT family FROM games WHERE title = ? COLLATE NOCASE "
        "OR set_name = ? COLLATE NOCASE OR family = ? COLLATE NOCASE "
        "ORDER BY is_bios, emulator != ?, set_name LIMIT 1",
        (game, game, game, DEFAULT_EMULATOR),
    ).fetchone()
    if row is not None:
        return row["family"]
    if allow_existing:
        tagged = conn.execute(
            "SELECT family FROM a11y_tags WHERE family = ? COLLATE NOCASE LIMIT 1", (game,)
        ).fetchone()
        if tagged is not None:
            return tagged["family"]
    return None


@a11y_app.command("tags")
def a11y_tags_cmd() -> None:
    """List the available accessibility tags."""
    width = max(len(name) for name in A11Y_TAGS)
    for name, desc in A11Y_TAGS.items():
        typer.echo(f"{name.ljust(width)}  {desc}")


@a11y_app.command("set")
def a11y_set(
    game: str,
    tag: Annotated[str, typer.Option(help="Accessibility tag (see 'infiltrator a11y tags').")],
    allowed: Annotated[
        bool,
        typer.Option("--yes/--no", help="Confirm (--yes) or deny (--no, overrides DAT)."),
    ] = True,
    note: Annotated[str, typer.Option(help="Optional note explaining why.")] = "",
) -> None:
    """Curate an accessibility tag for a game."""
    try:
        normalized = normalize_tag(tag)
    except ValueError as err:
        typer.echo(str(err))
        raise typer.Exit(1) from err
    conn = _db(_settings())
    family = _a11y_family(conn, game)
    if family is None:
        typer.echo(f"Couldn't find {game}.")
        raise typer.Exit(1)
    set_a11y_tag(conn, family, normalized, allowed=allowed, note=note)
    typer.echo("Saved.")


@a11y_app.command("list")
def a11y_list(
    game: Annotated[str | None, typer.Option(help="Only tags for this game.")] = None,
    tag: Annotated[str | None, typer.Option(help="Only entries for this tag.")] = None,
    verbose: Verbose = False,
) -> None:
    """List curated accessibility tags."""
    conn = _db(_settings())
    family = None
    if game is not None:
        family = _a11y_family(conn, game, allow_existing=True)
        if family is None:
            typer.echo(f"Couldn't find {game}.")
            raise typer.Exit(1)
    try:
        rows = list_a11y_tags(conn, family=family, tag=tag)
    except ValueError as err:
        typer.echo(str(err))
        raise typer.Exit(1) from err
    if not rows:
        typer.echo("No curated accessibility tags.")
        return
    titles = family_titles(conn)
    for row in rows:
        name = titles.get(row["family"], row["family"])
        extra = f" [{row['family']}]" if verbose else ""
        verdict = "yes" if row["allowed"] else "no"
        note = f" — {row['note']}" if row["note"] else ""
        typer.echo(f"{name}{extra}: {row['tag']} ({verdict}){note}")


@a11y_app.command("rm")
def a11y_rm(
    game: str,
    tag: Annotated[str | None, typer.Option(help="Remove only this tag.")] = None,
) -> None:
    """Remove curated accessibility tags for a game."""
    conn = _db(_settings())
    family = _a11y_family(conn, game, allow_existing=True)
    if family is None:
        typer.echo(f"Couldn't find {game}.")
        raise typer.Exit(1)
    try:
        removed = delete_a11y_tag(conn, family, tag=tag)
    except ValueError as err:
        typer.echo(str(err))
        raise typer.Exit(1) from err
    if removed == 0:
        typer.echo(f"No curated accessibility tags for {game}.")
        raise typer.Exit(1)
    typer.echo("Removed.")
