"""Human-curated accessibility tags per game family, layered over DAT heuristics."""

import sqlite3
from collections import defaultdict
from collections.abc import Mapping

from infiltrator.catalogue import utcnow

A11Y_TAGS: dict[str, str] = {
    "one_handed": "playable with one hand (DAT default: joystick + at most 1 button)",
    "stick_only": "joystick only, no buttons needed (DAT default: joystick + 0 buttons)",
    "button_only": "buttons only, no directional stick needed (DAT default: only_buttons)",
    "no_rapid_input": "no rapid button mashing or twitch reflexes required",
    "no_flashing": "no heavy strobing / safe for photosensitivity",
    "no_audio_needed": "playable without sound cues",
}


def normalize_tag(tag: str) -> str:
    """Validate and normalize an accessibility tag name (accepts hyphen or underscore)."""
    cleaned = tag.strip().lower().replace("-", "_")
    if cleaned not in A11Y_TAGS:
        known = ", ".join(A11Y_TAGS)
        raise ValueError(f"Unknown accessibility tag: {tag!r}. Known tags: {known}")
    return cleaned


def set_a11y_tag(
    conn: sqlite3.Connection,
    family: str,
    tag: str,
    *,
    allowed: bool = True,
    note: str = "",
) -> None:
    """Record a curated accessibility judgement for a game family."""
    tag = normalize_tag(tag)
    with conn:
        conn.execute(
            "INSERT INTO a11y_tags (family, tag, allowed, note, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (family, tag) DO UPDATE SET "
            "allowed = excluded.allowed, note = excluded.note, updated_at = excluded.updated_at",
            (family, tag, int(allowed), note, utcnow()),
        )


def delete_a11y_tag(conn: sqlite3.Connection, family: str, tag: str | None = None) -> int:
    """Remove one curated tag or all curated tags for a game family; returns rows deleted."""
    with conn:
        if tag is None:
            cur = conn.execute("DELETE FROM a11y_tags WHERE family = ?", (family,))
        else:
            cur = conn.execute(
                "DELETE FROM a11y_tags WHERE family = ? AND tag = ?",
                (family, normalize_tag(tag)),
            )
    return cur.rowcount


def list_a11y_tags(
    conn: sqlite3.Connection,
    *,
    family: str | None = None,
    tag: str | None = None,
) -> list[sqlite3.Row]:
    """Curated accessibility tags, optionally filtered by family and/or tag."""
    clauses, params = [], []
    if family is not None:
        clauses.append("family = ?")
        params.append(family)
    if tag is not None:
        clauses.append("tag = ?")
        params.append(normalize_tag(tag))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    return conn.execute(
        f"SELECT * FROM a11y_tags {where}ORDER BY family, tag",
        params,
    ).fetchall()


def a11y_overrides(conn: sqlite3.Connection) -> dict[str, dict[str, bool]]:
    """Family → {tag: allowed} for every human-curated accessibility entry."""
    found: dict[str, dict[str, bool]] = defaultdict(dict)
    for row in conn.execute("SELECT family, tag, allowed FROM a11y_tags"):
        found[row["family"]][row["tag"]] = bool(row["allowed"])
    return dict(found)


def dat_a11y_tags(game: sqlite3.Row) -> frozenset[str]:
    """First-cut accessibility tags derived from the DAT's input columns."""
    tags: set[str] = set()
    if game["a11y_one_button"]:
        tags.add("one_handed")
    if game["a11y_stick_only"]:
        tags.add("stick_only")
    if game["control"] == "only_buttons":
        tags.add("button_only")
    return frozenset(tags)


def effective_a11y_tags(
    game: sqlite3.Row, overrides: Mapping[str, Mapping[str, bool]]
) -> frozenset[str]:
    """DAT-derived tags with human curation applied (allowed=True adds, allowed=False removes)."""
    tags = set(dat_a11y_tags(game))
    for tag, allowed in overrides.get(game["family"], {}).items():
        if allowed:
            tags.add(tag)
        else:
            tags.discard(tag)
    return frozenset(tags)
