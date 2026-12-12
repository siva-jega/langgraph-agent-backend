# Contributing

## Setup

Follow [docs/setup.md](docs/setup.md): `uv sync --all-packages`, `cp .env.example .env`, `docker compose --profile infra up -d`, `./run.sh`.

## Workflow

- Branch from `main` (`feat/...`, `fix/...`) and open a pull request. CI must pass before merging.
- Write commit messages in the imperative ("Add retry endpoint", not "Added retry endpoint").

## Code style

- Python 3.11+, type hints on public functions, async I/O throughout.
- `uvx ruff check .` must pass (rules are pinned in `pyproject.toml`).
- SQL lives in `packages/shared/common/db_queries/*.sql`, not inline in Python.
- New integrations go in `packages/shared/common/tools/providers/<slug>/` and register in the tool registry (see [docs/tools-providers.md](docs/tools-providers.md)).

## Tests

```bash
uv run pytest -m "not integration"                            # agent
(cd packages/workflow && uv run pytest -m "not integration")  # workflow
```

Add or update tests with every behaviour change. Unit tests must not need network access or real credentials. Mock the infrastructure clients instead.
