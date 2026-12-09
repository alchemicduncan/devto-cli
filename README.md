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

## Setup & local image hosting (plugin architecture)

Because the public dev.to API only accepts hosted HTTPS image URLs, `devto-cli` includes a pluggable `ImageUploaderPlugin` architecture and a unified `devto setup` command. Configuration (optional `dev.to` API key + selected image plugin and options/tokens) is saved to `~/.config/devto-cli/config.json` with `chmod 600` (overridable via `DEVTO_CONFIG_PATH`). Precedence is always `CLI flag > environment variable > saved config`, and secrets are redacted (`***`) in CLI output by default.

```bash
# Interactive setup wizard (dev.to API key + image host plugin)
uv run devto setup

# Or configure non-interactively for any plugin using -o KEY=VALUE:
uv run devto setup --api-key "..." --provider github -o repo=your-user/devto-assets -o token="ghp_..."
uv run devto setup --provider cloudinary -o cloud_name=mycloud -o upload_preset=mypreset
uv run devto setup --provider base-url -o base_url=https://example.com/assets
uv run devto setup --provider command -o command='my-upload-script {file}'

# Inspect config (secrets redacted), list installed plugins, or reset
uv run devto config show
uv run devto images plugins
uv run devto config reset

# Upload a single local image directly
uv run devto images upload ./assets/diagram.png
```

Once configured, `articles create` and `articles update` automatically upload and rewrite local image paths in inline Markdown (`![alt](./img.png)`), HTML `<img src="...">`, frontmatter `cover_image`, and `--main-image` (use `--no-upload-images` to skip, or `--image-provider` / `--image-option` / `--image-base-url` / `--image-upload-cmd` for one-off overrides).

### Adding a custom image backend plugin

Implement `ImageUploader` (`upload(self, file_path: Path) -> str`) and expose an `ImageUploaderPlugin` via Python entry points (`[project.entry-points."devto_cli.image_plugins"]`) or `register_image_plugin(...)`:

```python
from pathlib import Path
from devto_cli import ImageUploaderPlugin, PluginOption, register_image_plugin

class MyUploader:
    def __init__(self, bucket: str, token: str) -> None:
        self.bucket, self.token = bucket, token

    def upload(self, file_path: Path) -> str:
        ...  # upload and return public HTTPS URL

plugin = ImageUploaderPlugin(
    name="my-cdn",
    description="Upload images to My CDN",
    options=(
        PluginOption(name="bucket", prompt="Bucket name", required=True),
        PluginOption(name="token", prompt="API token", secret=True),
    ),
    factory=lambda opts, _base_dir, _transport: MyUploader(opts["bucket"], opts.get("token", "")),
)
register_image_plugin(plugin)
```

Registered plugins automatically appear in `devto setup`, `devto images plugins`, and `devto images upload` — including masked prompts and secret redaction for any `PluginOption(secret=True)`.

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
