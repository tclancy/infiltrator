"""Tests for .rar archive support in the sieve (with both real archives and mocked extractors)."""

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from conftest import chips_for, make_zip
from typer.testing import CliRunner

from infiltrator import cli, scan
from infiltrator.config import Settings
from infiltrator.dat import DEFAULT_EMULATOR, load_dat
from infiltrator.sieve import run_sieve

MAME = DEFAULT_EMULATOR
HAS_RAR_CREATOR = shutil.which("rar") is not None
runner = CliRunner()


@pytest.fixture
def env(tmp_path, synthetic_dat):
    drop, library = tmp_path / "drop", tmp_path / "library"
    drop.mkdir()
    settings = Settings(
        drop_dir=drop,
        library_dir=library,
        db_path=tmp_path / "c.db",
        dat_path=synthetic_dat,
        metadata_dir=tmp_path / "meta",
    )
    return settings, {MAME: load_dat(synthetic_dat)}


def sieve(env):
    settings, dats = env
    return run_sieve(settings, dats, settle_seconds=0, sleep=lambda _s: None)


def drop_files(settings) -> set[str]:
    return {
        str(p.relative_to(settings.drop_dir)) for p in settings.drop_dir.rglob("*") if p.is_file()
    }


def members(path: Path) -> set[str]:
    with zipfile.ZipFile(path) as zf:
        return set(zf.namelist())


def make_real_rar(path: Path, files: dict[str, bytes], *, password: str | None = None) -> Path:
    """Create a real RAR archive using the `rar` CLI (caller checks HAS_RAR_CREATOR)."""
    staging = path.parent / f".staging_{path.stem}"
    staging.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        target = staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    cmd = ["rar", "a", "-ep1", "-r"]
    if password is not None:
        cmd.append(f"-p{password}")
    cmd.extend([str(path), *sorted(str(p) for p in staging.iterdir())])
    subprocess.run(cmd, check=True, capture_output=True)
    shutil.rmtree(staging)
    return path


def _fake_rar_from_zip(monkeypatch):
    """Pretend a .rar file is actually a zip payload, testing scan/sieve logic without rar CLI."""
    monkeypatch.setattr(scan, "rar_extractor", lambda: ("fake", "/bin/fake"))

    def fake_extract(archive: Path, dest: Path) -> None:
        try:
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(dest)
        except zipfile.BadZipFile as err:
            raise scan.RarError(str(err)) from err

    monkeypatch.setattr(scan, "_extract_rar", fake_extract)


# --- Always-run tests (no external `rar` creator required) ---


def test_rar_clean_set_is_rebuilt_and_deleted(env, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    make_zip(settings.drop_dir / "pack.rar", chips_for("alpha"))
    report = sieve(env)
    assert report.new_games == {MAME: ["alpha"]}
    assert members(settings.library_dir / MAME / "alpha.zip") == {"a1.bin", "a2.bin"}
    assert drop_files(settings) == set()


def test_rar_with_nested_zip_is_rebuilt_and_deleted(env, tmp_path, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    inner = make_zip(tmp_path / "delta.zip", chips_for("delta"))
    make_zip(settings.drop_dir / "bundle.rar", {"delta.zip": inner.read_bytes()})
    report = sieve(env)
    assert report.new_games == {MAME: ["delta"]}
    assert drop_files(settings) == set()


def test_rar_with_foreign_nested_archive_is_left_alone(env, tmp_path, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    nes = make_zip(tmp_path / "nes.zip", {"mario.nes": b"NES\x1a"})
    make_zip(
        settings.drop_dir / "everything.rar",
        {**chips_for("alpha"), "nes.zip": nes.read_bytes()},
    )
    report = sieve(env)
    assert report.new_games == {MAME: []}
    assert drop_files(settings) == {"everything.rar"}


def test_rar_with_unrelated_files_is_left_alone(env, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    make_zip(settings.drop_dir / "music.rar", {"song.mp3": b"ID3 music"})
    report = sieve(env)
    assert report.new_games == {MAME: []}
    assert drop_files(settings) == {"music.rar"}


def test_rar_named_like_set_with_junk_is_deleted(env, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    make_zip(settings.drop_dir / "alpha.rar", {"readme.txt": b"fake set"})
    report = sieve(env)
    assert report.new_games == {MAME: []}
    assert drop_files(settings) == set()


def test_nested_rar_inside_zip_is_rebuilt_and_deleted(env, tmp_path, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    inner = make_zip(tmp_path / "alpha.rar", chips_for("alpha"))
    make_zip(settings.drop_dir / "outer.zip", {"alpha.rar": inner.read_bytes()})
    report = sieve(env)
    assert report.new_games == {MAME: ["alpha"]}
    assert drop_files(settings) == set()


def test_corrupt_rar_is_left_alone(env, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    (settings.drop_dir / "alpha.rar").write_bytes(b"Rar!\x1a\x07truncated")
    report = sieve(env)
    assert report.new_games == {MAME: []}
    assert drop_files(settings) == {"alpha.rar"}


def test_executable_disguised_as_rar_is_deleted(env, monkeypatch):
    _fake_rar_from_zip(monkeypatch)
    settings, _ = env
    (settings.drop_dir / "game.rar").write_bytes(b"MZ\x90\x00not really a rar")
    sieve(env)
    assert drop_files(settings) == set()


def test_rar_left_alone_when_no_extractor_is_installed(env, monkeypatch):
    monkeypatch.setattr(scan, "rar_extractor", lambda: None)
    settings, _ = env
    make_zip(settings.drop_dir / "alpha.rar", chips_for("alpha"))
    report = sieve(env)
    assert report.new_games == {MAME: []}
    assert drop_files(settings) == {"alpha.rar"}


def test_nested_rar_cache_does_not_collide_across_zips_with_same_member_name(
    env, tmp_path, monkeypatch
):
    _fake_rar_from_zip(monkeypatch)
    settings, dats = env
    foreign_rar = make_zip(tmp_path / "foreign.rar", {"readme.txt": b"not a rom"})
    arcade_rar = make_zip(tmp_path / "arcade.rar", chips_for("alpha"))
    zip_a = make_zip(settings.drop_dir / "a.zip", {"inner.rar": foreign_rar.read_bytes()})
    zip_b = make_zip(settings.drop_dir / "b.zip", {"inner.rar": arcade_rar.read_bytes()})

    # Even if two outer zips share the same inner member name and the first yields
    # no surviving Chip closures (freeing its opener), each nested archive gets its
    # own cache key.
    sources = {s.path: s for s in scan.scan(settings.drop_dir, dats)}
    assert sources[zip_a].chips == []
    assert sources[zip_a].nested_foreign is True
    assert len(sources[zip_b].chips) == len(chips_for("alpha"))
    assert sources[zip_b].nested_foreign is False
    assert len(scan._RAR_CACHE) == 2


def test_cli_reports_missing_rar_extractor(tmp_path, synthetic_dat, monkeypatch):
    drop = tmp_path / "drop"
    drop.mkdir()
    for key, value in {
        "INFILTRATOR_DROP_DIR": str(drop),
        "INFILTRATOR_LIBRARY_DIR": str(tmp_path / "lib"),
        "INFILTRATOR_DB_PATH": str(tmp_path / "c.db"),
        "INFILTRATOR_DAT_PATH": str(synthetic_dat),
        "INFILTRATOR_METADATA_DIR": str(tmp_path / "meta"),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("infiltrator.config.DEFAULT_CONFIG", tmp_path / "none.toml")
    monkeypatch.setattr(cli, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(scan, "rar_extractor", lambda: None)
    monkeypatch.setattr(cli, "rar_extractor", lambda: None)
    (drop / "pack.rar").write_bytes(b"Rar!\x1a\x07")
    res = runner.invoke(cli.app, ["sieve"])
    assert res.exit_code == 0, res.output
    assert "no rar extractor installed" in res.output
    assert (drop / "pack.rar").exists()


# --- End-to-end tests with real RAR5 archives (when `rar` is installed) ---


@pytest.mark.skipif(not HAS_RAR_CREATOR, reason="rar CLI not installed")
@pytest.mark.parametrize("tool", [t for t in ("unrar", "unar", "bsdtar") if shutil.which(t)])
def test_real_rar_extraction_with_installed_tool(env, monkeypatch, tool):
    exe = shutil.which(tool)
    assert exe is not None
    monkeypatch.setattr(scan, "rar_extractor", lambda: (tool, exe))
    settings, _ = env
    make_real_rar(settings.drop_dir / "alpha.rar", chips_for("alpha"))
    report = sieve(env)
    assert report.new_games == {MAME: ["alpha"]}
    assert members(settings.library_dir / MAME / "alpha.zip") == {"a1.bin", "a2.bin"}
    assert drop_files(settings) == set()


@pytest.mark.skipif(not HAS_RAR_CREATOR, reason="rar CLI not installed")
def test_real_encrypted_rar_is_left_alone_without_hanging(env):
    settings, _ = env
    make_real_rar(settings.drop_dir / "alpha.rar", chips_for("alpha"), password="secret")
    report = sieve(env)
    assert report.new_games == {MAME: []}
    assert drop_files(settings) == {"alpha.rar"}


@pytest.mark.skipif(not HAS_RAR_CREATOR, reason="rar CLI not installed")
def test_real_nested_rar_inside_zip(env, tmp_path):
    settings, _ = env
    inner = make_real_rar(tmp_path / "alpha.rar", chips_for("alpha"))
    make_zip(settings.drop_dir / "bundle.zip", {"alpha.rar": inner.read_bytes()})
    report = sieve(env)
    assert report.new_games == {MAME: ["alpha"]}
    assert drop_files(settings) == set()
