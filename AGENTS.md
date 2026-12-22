# infiltrator

Takes a pile of arcade files, keeps the verified games, deletes the rest, and gives each person a small rotating shelf. Python command line with SQLite.

## Commands

```bash
uv sync --all-groups
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

## Where things are

- `src/infiltrator/sieve.py` decides what to keep, `safety.py` guards deletions, `shelf.py` picks shelves, `tv.py`, `publish.py` and `romm.py` feed a RomM server.
- `src/infiltrator/catalogue/` is the database, with numbered SQL files in `migrations/`.
- `docs/superpowers/` holds the specs and plans.

## Rules

- Work on a branch and open a pull request. Do not push to `main`.
- **This program deletes files.** The drop folder is the only place anything may be deleted. Keep every deletion behind the guards in `safety.py`, with a test.
- It never downloads, links to or ships ROMs. Do not add ROMs to tests or fixtures.
- The RomM token is a secret. It comes from `romm_token_file` or `INFILTRATOR_ROMM_TOKEN`, never from the config file.
- Add a new migration rather than editing one that has shipped.
- `scripts/gate.py` copies from a real server. Do not run it as part of the tests.
