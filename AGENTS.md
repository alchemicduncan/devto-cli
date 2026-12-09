# AGENTS.md

Guidelines for coding agents working in `devto-cli`.

## Repository Layout

- `src/devto_cli/` — Python CLI and Forem / dev.to HTTP client (`.venv/`, managed with `uv`):
  - `client.py` — `DevToClient` (`httpx.Client` wrapper for `https://dev.to/api`), `DevToError`, and `DEVTO_API_KEY` authentication headers.
  - `config.py` — `AppConfig` (optional `api_key` + `images`), `ImageHostConfig`, XDG/env config path resolution (`DEVTO_CONFIG_PATH`), `0o600` JSON persistence, and secret redaction.
  - `images.py` — `ImageUploader` protocol, `ImageUploaderPlugin` / `PluginOption` declarative plugin registry with `devto_cli.image_plugins` entry-point discovery, `build_image_uploader`, and built-in plugins (`github`, `cloudinary`, `base-url`, `command`).
  - `markdown.py` — Pure frontmatter (`cover_image`), Markdown image, HTML `<img>`, and `--main-image` rewriter (code-block safe, deduplicated uploads).
  - `cli.py` — Click CLI entrypoint (`devto`, exposed via `[project.scripts]`) supporting `setup`, `articles`, `users`, `images`, and `config` subcommands with JSON output on stdout.
  - `__main__.py` — Module entrypoint (`python -m devto_cli`).
- `tests/` — Unit, mock-HTTP (`httpx.MockTransport`), CLI (`CliRunner`), and property-based (`Hypothesis`) tests (`.venv/bin/pytest`).
- `skills/` — Canonical Claude Code-compatible agent skills (`<skill-name>/SKILL.md`), auto-loaded locally via the `.claude/skills` symlink:
  - `devto-get-article/` — Fetch a single article by numeric ID or `username/slug`.
  - `devto-list-articles/` — List and filter published articles or authenticated drafts (`articles me`).
  - `devto-publish-article/` — Create or update an article from a local markdown file.
- `installer/` — `devto-cli-skills` Node.js (`>=18`) `npx` installer package (`bin/cli.mjs`, `scripts/sync-skills.mjs`, and synced `skills/` bundle).
- `.github/workflows/` — GitHub Actions CI (`ci.yml`) and PyPI Trusted Publishing OIDC release workflow (`release.yml`).

## Architecture & Design Conventions

Follow clean modular separation and SOLID conventions across `src/devto_cli/`, `skills/`, and `installer/`:

- **Transport Isolation (`src/devto_cli/client.py` vs. `src/devto_cli/cli.py`):**
  Keep all HTTP transport, Forem API headers (`Accept: application/vnd.forem.api-v1+json`, `api-key`), query/payload serialization, and non-2xx error mapping (`DevToError`) inside `DevToClient`. Keep `cli.py` thin: parse Click arguments/options, invoke `DevToClient`, emit JSON to stdout, and write errors to stderr with exit code `1`.
- **JSON-First CLI Contract:**
  Keep stdout strictly valid JSON (pipeable to `jq`); route error messages and diagnostics to stderr. Never log or print `DEVTO_API_KEY` or secret headers.
- **Frontmatter & Override Semantics:**
  Only include explicitly provided CLI options in article create/update payloads so unset fields inherit cleanly from markdown frontmatter or existing server state. Default agent workflows to `--draft` unless live publishing is explicitly requested.
- **Canonical Skills & Installer Sync (`skills/` + `installer/`):**
  - Treat `skills/` as the single source of truth — never hand-edit files under `installer/skills/`.
  - Every `SKILL.md` must begin with valid YAML frontmatter containing `name` (matching its directory name) and a clear, trigger-oriented `description`.
  - Every command, subcommand, flag, and environment variable documented in `skills/` must match `src/devto_cli/cli.py` and `src/devto_cli/client.py`.
  - After changing anything in `skills/`, run `npm --prefix installer run sync-skills` to mirror updates into `installer/skills/`, and update `README.md` and `installer/README.md` if adding, renaming, or removing a skill.

## Version Control (`jj`)

This repository is managed with colocated Git + Jujutsu (`jj`) with `trunk()` tracking `main@origin`:

- Always pass `--no-pager` to `jj` commands (`jj --no-pager status`, `jj --no-pager log`, `jj --no-pager diff`).
- Commit cleanly, advance bookmark `main` when ready (`jj --no-pager bookmark set main -r @-`), and push only when requested (`jj --no-pager git push --bookmark main`).
- Never commit generated or local artifacts (`.venv/`, `dist/`, `.ruff_cache/`, `.pytest_cache/`, `.coverage`, `coverage.xml`, `.hypothesis/`, `.env`, `.pypirc`, `.claude/`, `.gemini/`).

## Tooling & Best Practices

This project standardizes on **Ruff**, **Pyright**, **pytest** (`pytest-cov`, `pytest-xdist`), **Hypothesis**, and **Twine** (configured in `pyproject.toml`, synced via `uv sync --all-extras`). Do not introduce `black`, `flake8`, `isort`, or `pylint`.

### 1. Linting & Formatting (Ruff)

Run Ruff on all changed files (or the whole package) before finishing:

```bash
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
```

Use `.venv/bin/ruff check --fix src tests` and `.venv/bin/ruff format src tests` to apply safe fixes and consistent formatting (120-char line length, double quotes, sorted imports).

### 2. Static Type Checking (Pyright)

Pyright runs with `typeCheckingMode = "standard"` (bundled Node.js via `pyright[nodejs]` so it works offline):

```bash
.venv/bin/pyright src tests
```

- All newly created and refactored modules must pass Pyright with **0 errors**.
- Prefer `Protocol`, `dataclass`, `TypedDict`, or concrete type annotations over untyped dicts or `Any`.
- Narrow optional values (`is not None`, `isinstance(...)`) rather than silencing type errors with `# type: ignore`.

### 3. Testing (`pytest`, `pytest-xdist`, `pytest-cov`, `Hypothesis`)

Run tests in parallel with `pytest-xdist`:

```bash
.venv/bin/pytest -n auto
```

Check coverage with `pytest-cov`:

```bash
.venv/bin/pytest -n auto --cov=devto_cli --cov-report=term-missing:skip-covered
```

- **Property-based tests (`Hypothesis`):** Prefer `@given(...)` property tests for pure payload builders, query parameter filtering, and CLI flag/frontmatter helpers.
- **Isolation:** Keep tests fast, offline, and deterministic using `httpx.MockTransport` and Click's `CliRunner`; never call the live `dev.to` API during normal test runs.

### 4. Packaging & Publishing (`uv build` + Twine + GitHub Actions OIDC)

Validate distribution builds and PyPI metadata locally before releasing:

```bash
rm -rf dist && uv build
.venv/bin/twine check --strict dist/*
```

- Automated publishing runs via `.github/workflows/release.yml` using PyPI Trusted Publishing (OIDC, `pypa/gh-action-pypi-publish@release/v1`) on GitHub Release `published` (to `pypi`, verifying tag matches `pyproject.toml` version) or manual `workflow_dispatch` (`testpypi` / `pypi`).
- Only run `twine upload` (TestPyPI or PyPI) locally when explicitly requested by the user.
- For manual uploads, authenticate with `__token__` and a PyPI API token (`TWINE_USERNAME=__token__`, `TWINE_PASSWORD=pypi-...`, or `~/.pypirc` with `chmod 600`); never commit `.pypirc`, tokens, or `dist/`.

### 5. Skills Installer (`installer/`)

When editing `skills/` or `installer/`:

```bash
npm --prefix installer run sync-skills
node installer/bin/cli.mjs list
```

## Definition of Done for Code Changes

Before committing or handing off changes:

1. `.venv/bin/ruff check src tests` passes with **0 errors** on all touched files.
2. `.venv/bin/ruff format --check src tests` reports no formatting diffs on touched files.
3. `.venv/bin/pyright src tests` passes with **0 errors**.
4. `.venv/bin/pytest -n auto` passes with **0 failures**.
5. If `pyproject.toml` or `README.md` changed: `rm -rf dist && uv build` and `.venv/bin/twine check --strict dist/*` pass with **0 warnings/errors**.
6. If `skills/` changed: `npm --prefix installer run sync-skills` was run, YAML frontmatter is valid, and documented CLI flags match `src/devto_cli/cli.py`.
7. Never commit unrelated working-tree artifacts (`dist/`, `.coverage`, `.hypothesis/`, `.ruff_cache/`, `.pytest_cache/`, `.env`, `.pypirc`).
