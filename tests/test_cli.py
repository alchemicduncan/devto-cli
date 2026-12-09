from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner
from hypothesis import given
from hypothesis import strategies as st

from devto_cli.cli import _build_article_payload, cli
from devto_cli.client import API_KEY_ENV, DevToClient
from devto_cli.config import CONFIG_PATH_ENV

cli_module = importlib.import_module("devto_cli.cli")


@pytest.fixture(autouse=True)
def _isolated_config_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(CONFIG_PATH_ENV, str(tmp_path / "devto-config.json"))


def _patch_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    transport = httpx.MockTransport(handler)

    def _client_factory(*, api_key: str | None = None) -> DevToClient:
        return DevToClient(api_key=api_key, transport=transport)

    monkeypatch.setattr(cli_module, "DevToClient", _client_factory)


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["-h"],
        ["articles", "--help"],
        ["users", "--help"],
    ],
)
def test_cli_help_exits_zero(args: list[str]) -> None:
    runner = CliRunner()
    result = runner.invoke(cli, args)
    assert result.exit_code == 0
    assert "Usage:" in result.output


def test_articles_list_get_by_slug_and_me(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/api/articles":
            return httpx.Response(200, json=[{"id": 1, "title": "Post 1"}])
        if request.url.path == "/api/articles/1475746":
            return httpx.Response(200, json={"id": 1475746, "title": "API Guide"})
        if request.url.path == "/api/articles/alice/hello-world":
            return httpx.Response(200, json={"id": 2, "slug": "hello-world"})
        if request.url.path == "/api/articles/me":
            return httpx.Response(200, json=[{"id": 3, "published": False}])
        return httpx.Response(404, text="not found")

    _patch_transport(monkeypatch, handler)
    runner = CliRunner()

    res_list = runner.invoke(cli, ["articles", "list", "--username", "alice", "--page", "2", "--per-page", "5"])
    assert res_list.exit_code == 0
    assert json.loads(res_list.stdout) == [{"id": 1, "title": "Post 1"}]
    assert dict(captured[0].url.params) == {"username": "alice", "page": "2", "per_page": "5"}

    res_get = runner.invoke(cli, ["articles", "get", "1475746"])
    assert res_get.exit_code == 0
    assert json.loads(res_get.stdout) == {"id": 1475746, "title": "API Guide"}

    res_slug = runner.invoke(cli, ["articles", "by-slug", "alice", "hello-world"])
    assert res_slug.exit_code == 0
    assert json.loads(res_slug.stdout) == {"id": 2, "slug": "hello-world"}

    res_me = runner.invoke(cli, ["--api-key", "secret-token", "articles", "me", "--per-page", "20"])
    assert res_me.exit_code == 0
    assert json.loads(res_me.stdout) == [{"id": 3, "published": False}]
    assert captured[3].headers["api-key"] == "secret-token"
    assert dict(captured[3].url.params) == {"per_page": "20"}


def test_articles_create_and_update_from_markdown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(API_KEY_ENV, "env-token")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.method == "POST" and request.url.path == "/api/articles":
            return httpx.Response(201, json={"id": 100, "url": "https://dev.to/alice/post"})
        if request.method == "PUT" and request.url.path == "/api/articles/100":
            return httpx.Response(200, json={"id": 100, "published": True})
        return httpx.Response(404, text="not found")

    _patch_transport(monkeypatch, handler)
    md_file = tmp_path / "post.md"
    md_file.write_text("# Hello dev.to\n\nBody with unicode — ✓\n", encoding="utf-8")

    runner = CliRunner()
    res_create = runner.invoke(
        cli,
        [
            "articles",
            "create",
            str(md_file),
            "--title",
            "My Post",
            "--description",
            "Short summary",
            "--tag",
            "python",
            "--tag",
            "cli",
            "--draft",
            "--canonical-url",
            "https://example.com/post",
            "--main-image",
            "https://example.com/cover.png",
            "--series",
            "CLI Series",
            "--organization-id",
            "77",
        ],
    )
    assert res_create.exit_code == 0
    assert json.loads(res_create.stdout) == {"id": 100, "url": "https://dev.to/alice/post"}
    assert json.loads(captured[0].content) == {
        "article": {
            "body_markdown": "# Hello dev.to\n\nBody with unicode — ✓\n",
            "title": "My Post",
            "description": "Short summary",
            "canonical_url": "https://example.com/post",
            "main_image": "https://example.com/cover.png",
            "series": "CLI Series",
            "tags": ["python", "cli"],
            "published": False,
            "organization_id": 77,
        }
    }

    res_update = runner.invoke(cli, ["articles", "update", "100", str(md_file), "--published"])
    assert res_update.exit_code == 0
    assert json.loads(res_update.stdout) == {"id": 100, "published": True}
    assert json.loads(captured[1].content) == {
        "article": {
            "body_markdown": "# Hello dev.to\n\nBody with unicode — ✓\n",
            "published": True,
        }
    }


def test_users_get_and_by_username(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/users/1":
            return httpx.Response(200, json={"id": 1, "username": "ben"})
        if request.url.path == "/api/users/by_username" and request.url.params.get("url") == "ben":
            return httpx.Response(200, json={"id": 1, "username": "ben"})
        return httpx.Response(404, text="not found")

    _patch_transport(monkeypatch, handler)
    runner = CliRunner()

    res_get = runner.invoke(cli, ["users", "get", "1"])
    assert res_get.exit_code == 0
    assert json.loads(res_get.stdout) == {"id": 1, "username": "ben"}

    res_by_username = runner.invoke(cli, ["users", "by-username", "ben"])
    assert res_by_username.exit_code == 0
    assert json.loads(res_by_username.stdout) == {"id": 1, "username": "ben"}


def test_errors_write_to_stderr_only_and_exit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    _patch_transport(monkeypatch, lambda _req: httpx.Response(422, text='{"error":"Title can\'t be blank"}'))
    runner = CliRunner()

    res_no_auth = runner.invoke(cli, ["articles", "me"])
    assert res_no_auth.exit_code == 1
    assert res_no_auth.stdout == ""
    assert API_KEY_ENV in res_no_auth.stderr

    res_http_err = runner.invoke(cli, ["articles", "get", "999"])
    assert res_http_err.exit_code == 1
    assert res_http_err.stdout == ""
    assert "422" in res_http_err.stderr


@given(
    body_markdown=st.text(max_size=200),
    title=st.one_of(st.none(), st.text(max_size=50)),
    description=st.one_of(st.none(), st.text(max_size=50)),
    tags=st.lists(st.text(min_size=1, max_size=20), max_size=4).map(tuple),
    published=st.one_of(st.none(), st.booleans()),
    canonical_url=st.one_of(st.none(), st.text(max_size=50)),
    main_image=st.one_of(st.none(), st.text(max_size=50)),
    series=st.one_of(st.none(), st.text(max_size=50)),
    organization_id=st.one_of(st.none(), st.integers(min_value=1, max_value=1_000_000)),
)
def test_build_article_payload_preserves_override_semantics(
    body_markdown: str,
    title: str | None,
    description: str | None,
    tags: tuple[str, ...],
    published: bool | None,
    canonical_url: str | None,
    main_image: str | None,
    series: str | None,
    organization_id: int | None,
) -> None:
    payload = _build_article_payload(
        body_markdown=body_markdown,
        title=title,
        description=description,
        tags=tags,
        published=published,
        canonical_url=canonical_url,
        main_image=main_image,
        series=series,
        organization_id=organization_id,
    )

    assert payload["body_markdown"] == body_markdown
    optional_values: dict[str, object] = {
        "title": title,
        "description": description,
        "canonical_url": canonical_url,
        "main_image": main_image,
        "series": series,
        "published": published,
        "organization_id": organization_id,
    }
    for key, value in optional_values.items():
        if value is None:
            assert key not in payload
        else:
            assert payload[key] == value

    if tags:
        assert payload["tags"] == list(tags)
    else:
        assert "tags" not in payload


def test_setup_config_tokens_and_redaction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=[{"id": 9, "title": "Draft"}])

    _patch_transport(monkeypatch, handler)
    runner = CliRunner()

    res_initial = runner.invoke(cli, ["config", "show"])
    assert res_initial.exit_code == 0
    initial_data = json.loads(res_initial.stdout)
    assert initial_data["exists"] is False
    assert initial_data["config"]["images"]["provider"] == "none"

    # Non-interactive `devto setup` stores both dev.to api_key and github token, redacting stdout
    res_setup = runner.invoke(
        cli,
        [
            "setup",
            "--api-key",
            "devto_saved_key",
            "--provider",
            "github",
            "-o",
            "repo=alchemicduncan/devto-assets",
            "-o",
            "path_prefix=blog",
            "-o",
            "token=ghp_saved_token",
        ],
    )
    assert res_setup.exit_code == 0
    setup_data = json.loads(res_setup.stdout)
    assert setup_data["config"]["api_key"] == "***"
    assert setup_data["config"]["images"]["provider"] == "github"
    assert setup_data["config"]["images"]["options"]["repo"] == "alchemicduncan/devto-assets"
    assert setup_data["config"]["images"]["options"]["path_prefix"] == "blog"
    assert setup_data["config"]["images"]["options"]["token"] == "***"
    assert "devto_saved_key" not in res_setup.stdout
    assert "ghp_saved_token" not in res_setup.stdout

    # Authenticated CLI command automatically uses saved api_key when env/flag are unset
    res_me = runner.invoke(cli, ["articles", "me"])
    assert res_me.exit_code == 0
    assert captured[0].headers["api-key"] == "devto_saved_key"

    # Environment variable overrides saved api_key
    monkeypatch.setenv(API_KEY_ENV, "env_override_key")
    res_me_env = runner.invoke(cli, ["articles", "me"])
    assert res_me_env.exit_code == 0
    assert captured[1].headers["api-key"] == "env_override_key"
    monkeypatch.delenv(API_KEY_ENV)

    # `config show` redacts by default, reveals only with --reveal-secrets
    res_show = runner.invoke(cli, ["config", "show"])
    assert json.loads(res_show.stdout)["config"]["api_key"] == "***"
    res_revealed = runner.invoke(cli, ["config", "show", "--reveal-secrets"])
    assert json.loads(res_revealed.stdout)["config"]["api_key"] == "devto_saved_key"
    assert json.loads(res_revealed.stdout)["config"]["images"]["options"]["token"] == "ghp_saved_token"

    # Interactive wizard keeps saved api_key when blank and switches provider to base-url
    res_interactive = runner.invoke(
        cli,
        ["setup"],
        input="\nbase-url\nhttps://roboticsconcepts.dev/assets\n",
    )
    assert res_interactive.exit_code == 0
    interactive_data = json.loads(res_interactive.stdout[res_interactive.stdout.index("{") :])
    assert interactive_data["config"]["api_key"] == "***"
    assert interactive_data["config"]["images"] == {
        "provider": "base-url",
        "options": {"base_url": "https://roboticsconcepts.dev/assets"},
    }

    # --clear-api-key removes stored api_key
    res_clear = runner.invoke(cli, ["setup", "--clear-api-key"])
    assert res_clear.exit_code == 0
    assert "api_key" not in json.loads(res_clear.stdout)["config"]

    res_reset = runner.invoke(cli, ["config", "reset"])
    assert res_reset.exit_code == 0
    assert json.loads(res_reset.stdout)["removed"] is True


def test_images_plugins_and_custom_plugin_cli_flow(tmp_path: Path) -> None:
    from devto_cli.images import ImageUploaderPlugin, PluginOption, get_image_plugin_registry

    runner = CliRunner()
    res_plugins = runner.invoke(cli, ["images", "plugins"])
    assert res_plugins.exit_code == 0
    names = {p["name"] for p in json.loads(res_plugins.stdout)}
    assert {"github", "cloudinary", "base-url", "command"}.issubset(names)

    class _CustomUploader:
        def __init__(self, prefix: str) -> None:
            self.prefix = prefix

        def upload(self, file_path: Path) -> str:
            return f"https://custom.cdn/{self.prefix}/{file_path.name}"

    custom_plugin = ImageUploaderPlugin(
        name="test-custom",
        description="Test custom uploader plugin",
        options=(PluginOption(name="prefix", prompt="Prefix", required=True),),
        factory=lambda opts, _base, _t: _CustomUploader(opts["prefix"]),
    )
    registry = get_image_plugin_registry()
    registry.register(custom_plugin, overwrite=True)
    try:
        img = tmp_path / "banner.png"
        img.write_bytes(b"png")

        res_setup = runner.invoke(cli, ["setup", "--provider", "test-custom", "-o", "prefix=posts"])
        assert res_setup.exit_code == 0
        assert json.loads(res_setup.stdout)["config"]["images"] == {
            "provider": "test-custom",
            "options": {"prefix": "posts"},
        }

        res_upload = runner.invoke(cli, ["images", "upload", str(img)])
        assert res_upload.exit_code == 0
        assert json.loads(res_upload.stdout)["url"] == "https://custom.cdn/posts/banner.png"
    finally:
        registry.unregister("test-custom")


def test_images_upload_and_article_auto_rewrite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(API_KEY_ENV, "env-token")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.method == "POST" and request.url.path == "/api/articles":
            return httpx.Response(201, json={"id": 200, "url": "https://dev.to/alice/with-images"})
        if request.method == "PUT" and request.url.path == "/api/articles/200":
            return httpx.Response(200, json={"id": 200, "published": True})
        return httpx.Response(404, text="not found")

    _patch_transport(monkeypatch, handler)
    runner = CliRunner()

    assets = tmp_path / "assets"
    assets.mkdir()
    cover = assets / "cover.png"
    cover.write_bytes(b"cover")
    pic = assets / "pic.png"
    pic.write_bytes(b"pic")

    md_file = tmp_path / "post.md"
    md_file.write_text(
        "---\ntitle: Images Post\ncover_image: ./assets/cover.png\n---\n\n![diagram](./assets/pic.png)\n",
        encoding="utf-8",
    )

    # Without config: --upload-images fails cleanly to stderr
    res_unconfigured = runner.invoke(cli, ["articles", "create", str(md_file), "--upload-images"])
    assert res_unconfigured.exit_code == 1
    assert res_unconfigured.stdout == ""
    assert "devto setup" in res_unconfigured.stderr

    # Configure base-url host via setup
    res_cfg = runner.invoke(
        cli,
        ["setup", "--provider", "base-url", "--base-url", "https://cdn.example.com/posts"],
    )
    assert res_cfg.exit_code == 0

    # Standalone image upload command
    res_img = runner.invoke(cli, ["images", "upload", str(pic)])
    assert res_img.exit_code == 0
    assert json.loads(res_img.stdout)["url"] == "https://cdn.example.com/posts/pic.png"

    # Auto-rewrites frontmatter cover_image, inline markdown image, and local --main-image
    res_create = runner.invoke(
        cli,
        ["articles", "create", str(md_file), "--main-image", str(cover), "--draft"],
    )
    assert res_create.exit_code == 0
    sent_create = json.loads(captured[0].content)["article"]
    assert "cover_image: https://cdn.example.com/posts/assets/cover.png" in sent_create["body_markdown"]
    assert "![diagram](https://cdn.example.com/posts/assets/pic.png)" in sent_create["body_markdown"]
    assert sent_create["main_image"] == "https://cdn.example.com/posts/assets/cover.png"

    # --no-upload-images skips rewriting even when host is configured
    res_skip = runner.invoke(
        cli,
        ["articles", "update", "200", str(md_file), "--no-upload-images"],
    )
    assert res_skip.exit_code == 0
    sent_skip = json.loads(captured[1].content)["article"]
    assert "![diagram](./assets/pic.png)" in sent_skip["body_markdown"]
