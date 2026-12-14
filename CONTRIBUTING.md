# Contributing

Run from the repository root with [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run python -m unittest discover -s tests
uv build
```

Tests use synthetic archives, a local OAuth callback and simulated API responses. Keep personal data, exports, database files and credentials out of pull requests.

- **Import** — `archive.py` reads CSVs, `tracks.py` decodes FIT, GPX and TCX. Add localized activity headers to `activities.tsv` in source order. Other CSV layouts live in `columns.py`.
- **Sync** — `auth.py` handles OAuth and HTTP, `api.py` schedules requests and `store.py` writes results.
- **Storage** — `database.py` manages transactions and file replacement. Update the [data model](docs/model.md) and tests alongside SQL changes.

Benchmark imports in an empty directory. Reusing the same ZIP only measures the checksum.
