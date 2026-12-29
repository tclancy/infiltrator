"""Where things live, read from a TOML file with environment overrides."""

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from infiltrator.sizes import BUDGET_MAX_MB, MB, PER_GAME_MB, SHELF_MB, Budget

DEFAULT_CONFIG = Path("~/.config/infiltrator/config.toml").expanduser()
PATH_KEYS = ("drop_dir", "library_dir", "db_path", "dat_path", "metadata_dir")
OPTIONAL_PATH_KEYS = (
    "shelf_dir",
    "bios_dir",
    "fbneo_dat_path",
    "fbneo_optional_path",
    "fbneo_shelf_dir",
    "fbneo_bios_dir",
)
FOLDER_PAIRS = (("shelf_dir", "bios_dir"), ("fbneo_shelf_dir", "fbneo_bios_dir"))
TOKEN_ENV = "INFILTRATOR_ROMM_TOKEN"  # a secret: the environment or romm_token_file, never the TOML
DEFAULT_ROMM_COLLECTION = "On the shelf"
SHELF_MIN, SHELF_MAX = 6, 12  # 10 until 2026-11-25: Tom wanted all 12 of his games on at once
LIMIT_KEYS = ("max_game_mb", "shelf_budget_mb")  # how much of the TV a shelf may take


@dataclass(frozen=True)
class Settings:
    drop_dir: Path
    library_dir: Path
    db_path: Path
    dat_path: Path  # MAME 2003-Plus's set list
    metadata_dir: Path
    shelf_size: int = 8
    # The TV has a few gigabytes for everything, so a shelf is bounded in bytes too (see `sizes`).
    max_game_mb: int = PER_GAME_MB  # no game larger than this goes on a shelf
    shelf_budget_mb: int = SHELF_MB  # nor may one shelf's sets total more than this
    shelf_dir: Path | None = None  # RomM's roms/mame: MAME 2003-Plus's verified library
    bios_dir: Path | None = None  # RomM's bios/mame
    romm_url: str | None = None
    romm_token: str | None = None
    fbneo_dat_path: Path | None = None  # FBNeo's set list; FBNeo is off without it
    fbneo_optional_path: Path | None = None  # `scripts/fbneo_optional.py`'s output
    fbneo_shelf_dir: Path | None = None  # RomM's roms/fbneo: FBNeo's verified library
    fbneo_bios_dir: Path | None = None  # RomM's bios/fbneo
    # The RomM collection that holds the TV's shelf.
    romm_collection: str = DEFAULT_ROMM_COLLECTION
    # Scheduled shelf rotation: unset means manual only; set, rotate_count games swap every N days.
    rotate_days: int | None = None
    rotate_count: int = 1

    @property
    def budget(self) -> Budget:
        return Budget(per_game=self.max_game_mb * MB, shelf=self.shelf_budget_mb * MB)


def _read_toml(config_file: Path | None) -> dict:
    path = config_file or DEFAULT_CONFIG
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def _merge_env(raw: dict, env: Mapping[str, str]) -> dict:
    merged = dict(raw)
    keys = (
        *PATH_KEYS,
        *OPTIONAL_PATH_KEYS,
        *LIMIT_KEYS,
        "shelf_size",
        "romm_url",
        "romm_collection",
        "rotate_days",
        "rotate_count",
    )
    for key in keys:
        value = env.get(f"INFILTRATOR_{key.upper()}")
        if value is not None:
            merged[key] = value
    return merged


def _shelf_size(value) -> int:
    size = int(value)
    if not SHELF_MIN <= size <= SHELF_MAX:
        raise ValueError(f"shelf_size must be {SHELF_MIN}-{SHELF_MAX}, got {size}")
    return size


def _positive_int(key: str, value) -> int:
    number = int(value)
    if number < 1:
        raise ValueError(f"{key} must be at least 1, got {number}")
    return number


def _rotate_days(merged: dict) -> int | None:
    raw = merged.get("rotate_days")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    return _positive_int("rotate_days", raw)


def _megabytes(key: str, value) -> int:
    size = int(value)
    if not 1 <= size <= BUDGET_MAX_MB:
        raise ValueError(f"{key} must be 1-{BUDGET_MAX_MB} MB, got {size}")
    return size


def _limits(merged: dict) -> dict[str, int]:
    """The two size limits, each in megabytes; no game may be larger than the whole shelf."""
    limits = {
        k: _megabytes(k, merged.get(k, d))
        for k, d in zip(LIMIT_KEYS, (PER_GAME_MB, SHELF_MB), strict=True)
    }
    if limits["max_game_mb"] > limits["shelf_budget_mb"]:
        raise ValueError("max_game_mb cannot be more than shelf_budget_mb")
    return limits


def _check_pairs(optional: dict[str, Path]) -> None:
    """An emulator's games and its BIOS sets are published together or not at all."""
    for shelf, bios in FOLDER_PAIRS:
        if (shelf in optional) != (bios in optional):
            raise ValueError(f"set both {shelf} and {bios}, or neither")


def _check_separate(optional: dict[str, Path]) -> None:
    """Each folder's publish would undo another's if they were one folder or nested."""
    folders = [k for pair in FOLDER_PAIRS for k in pair if k in optional]
    for i, one in enumerate(folders):
        for other in folders[i + 1 :]:
            a, b = optional[one], optional[other]
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise ValueError(f"{one} and {other} must be separate folders")


def _check_romm_folders(optional: dict[str, Path]) -> None:
    _check_pairs(optional)
    _check_separate(optional)


def _check_fbneo(optional: dict[str, Path]) -> None:
    """An optional-ROM list, or FBNeo's folders, mean nothing without FBNeo's set list."""
    for needs_it in ("fbneo_optional_path", "fbneo_shelf_dir"):
        if needs_it in optional and "fbneo_dat_path" not in optional:
            raise ValueError(f"{needs_it} needs fbneo_dat_path")


def _romm_collection(merged: dict, url: str | None, token: str | None) -> str:
    """The collection's name; defaults to DEFAULT_ROMM_COLLECTION when omitted.

    Setting it explicitly requires RomM's address and a token so a misconfigured install fails
    loudly instead of silently ignoring the name.
    """
    if "romm_collection" not in merged:
        return DEFAULT_ROMM_COLLECTION
    name = str(merged["romm_collection"]).strip()
    if not name:
        raise ValueError("romm_collection cannot be empty")
    if not (url and token):
        raise ValueError("romm_collection needs romm_url and a RomM token")
    return name


def _romm_token(merged: dict, env: Mapping[str, str]) -> str | None:
    if env.get(TOKEN_ENV):
        return env[TOKEN_ENV]
    path = merged.get("romm_token_file")
    if not path:
        return None
    try:
        return Path(str(path)).expanduser().read_text().strip() or None
    except FileNotFoundError:
        return None


def load_settings(env: Mapping[str, str] = os.environ, config_file: Path | None = None) -> Settings:
    merged = _merge_env(_read_toml(config_file), env)
    missing = [k for k in PATH_KEYS if k not in merged]
    if missing:
        raise ValueError(f"missing setting(s): {', '.join(missing)}")
    paths = {k: Path(str(merged[k])).expanduser() for k in PATH_KEYS}
    optional = {k: Path(str(merged[k])).expanduser() for k in OPTIONAL_PATH_KEYS if k in merged}
    _check_romm_folders(optional)
    _check_fbneo(optional)
    url = merged.get("romm_url")
    romm_url = str(url).rstrip("/") if url else None
    token = _romm_token(merged, env)
    return Settings(
        **paths,
        **optional,
        shelf_size=_shelf_size(merged.get("shelf_size", 8)),
        **_limits(merged),
        romm_url=romm_url,
        romm_token=token,
        romm_collection=_romm_collection(merged, romm_url, token),
        rotate_days=_rotate_days(merged),
        rotate_count=_positive_int("rotate_count", merged.get("rotate_count", 1)),
    )
