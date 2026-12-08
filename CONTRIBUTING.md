# Contributing to gsheets-weekly-reporter

Thank you for your interest in contributing!

## Local Setup

```bash
uv sync --all-groups
```

## Quality Checks

Before opening a pull request, verify formatting, linting, and tests pass:

```bash
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

## Guidelines

- Keep all new functions and classes typed and documented with concise docstrings.
- Do not commit credentials, `.env` files, or generated `.db` / `.xlsx` / `.eml` artifacts.
- Add unit tests under `tests/` for any new data sources, KPI metrics, or CLI flags.
