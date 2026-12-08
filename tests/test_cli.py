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

cli_module = importlib.import_module("devto_cli.cli")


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
