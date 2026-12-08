# devto-cli

CLI for interacting with the [dev.to API](https://developers.forem.com/api).

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

For authenticated endpoints, generate an API key from your dev.to account settings and export it:

```bash
export DEVTO_API_KEY=...
```

## Usage

```bash
uv run devto --help
uv run devto articles list --username guilhermecheng --per-page 5
uv run devto articles get 1475746
uv run devto articles by-slug guilhermecheng how-to-use-devto-api-4p65
uv run devto articles me                  # requires DEVTO_API_KEY
uv run devto users by-username ben

# Upload / update markdown articles (requires DEVTO_API_KEY)
uv run devto articles create post.md --title "My post" --tag python --tag cli --draft
uv run devto articles update 1234567 post.md --published
```

Output is JSON on stdout — pipe to `jq` to filter.

## Agent skills

The repo also ships agent skills (Claude Code-compatible `SKILL.md` files) that teach an agent how to drive this CLI:

- `devto-get-article` — fetch one article by ID or `username/slug`
- `devto-list-articles` — list / filter articles, including your drafts
- `devto-publish-article` — upload or update an article from a markdown file

Canonical sources live in `skills/`. They are auto-loaded in this repo via `.claude/skills` (symlink).

To install them into another project:

```bash
cd /path/to/your/project
npx devto-cli-skills install            # writes to .claude/skills/
npx devto-cli-skills install --target .cursor/skills   # custom target
npx devto-cli-skills install --force    # overwrite existing
```

The installer source lives in `installer/` — see `installer/README.md`.

## Publishing to PyPI

### Automated release (GitHub Actions + PyPI Trusted Publishing)

`.github/workflows/release.yml` validates the package (Ruff, Pyright, pytest, `uv build`, `twine check --strict dist/*`) and publishes tokenlessly via [PyPI Trusted Publishing (OIDC)](https://docs.pypi.org/trusted-publishers/).

One-time setup on [PyPI](https://pypi.org/manage/account/publishing/) (and optionally [TestPyPI](https://test.pypi.org/manage/account/publishing/)) under **Add a new pending publisher**:

- **PyPI Project Name**: `devto-cli`
- **Owner**: `alchemicduncan`
- **Repository name**: `devto-cli`
- **Workflow name**: `release.yml`
- **Environment name**: `pypi` (and `testpypi` on TestPyPI)

Then create matching GitHub Environments (`pypi` and `testpypi`) in **Settings → Environments**.

- **Production release**: bump `version` in `pyproject.toml`, commit/push, and publish a GitHub Release tagged `v<version>` (e.g. `v0.1.0`). The workflow checks that the tag matches `pyproject.toml` and publishes to PyPI.
- **Manual / TestPyPI release**: run **Actions → Release to PyPI → Run workflow** and choose `testpypi` (default) or `pypi`.

### Local build & manual Twine upload

Follow the [PyPI publishing guide](https://docs.pypi.org/publishing/publishing-to-pypi/) to build and check locally (or upload manually with an API token):

```bash
# Install dev tools (includes twine)
uv sync --all-extras

# Build sdist and wheel cleanly
rm -rf dist && uv build

# Validate package metadata and README rendering
.venv/bin/twine check --strict dist/*
```

PyPI requires [API tokens](https://pypi.org/manage/account/token/) (username `__token__`, password `pypi-...`). Test against [TestPyPI](https://test.pypi.org/) first, then publish to PyPI:

```bash
# Upload to TestPyPI
TWINE_USERNAME=__token__ TWINE_PASSWORD="pypi-..." .venv/bin/twine upload --repository testpypi dist/*

# Verify install from TestPyPI
python3 -m pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ devto-cli

# Upload to PyPI
TWINE_USERNAME=__token__ TWINE_PASSWORD="pypi-..." .venv/bin/twine upload dist/*
```

Alternatively, store your tokens in `~/.pypirc` (with `chmod 600 ~/.pypirc`) so you can run `.venv/bin/twine upload -r testpypi dist/*` and `.venv/bin/twine upload dist/*` directly.
