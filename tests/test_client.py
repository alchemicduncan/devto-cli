from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from devto_cli.client import API_KEY_ENV, DevToClient, DevToError


def _make_client(
    handler: Any,
    *,
    api_key: str | None = None,
) -> DevToClient:
    return DevToClient(api_key=api_key, transport=httpx.MockTransport(handler))


def test_context_manager_closes_http_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=[]))
    with DevToClient(transport=transport) as client:
        assert not client._http.is_closed
        assert client.list_articles() == []
    assert client._http.is_closed


def test_headers_include_forem_accept_and_optional_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=[])

    with _make_client(handler) as client:
        client.list_articles()

    assert len(captured) == 1
    assert captured[0].headers["accept"] == "application/vnd.forem.api-v1+json"
    assert "api-key" not in captured[0].headers


def test_api_key_read_from_env_and_overridden_by_explicit_arg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API_KEY_ENV, "env-secret-key")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=[])

    with _make_client(handler) as env_client:
        env_client.list_my_articles()

    with _make_client(handler, api_key="explicit-key") as explicit_client:
        explicit_client.list_my_articles()

    assert captured[0].headers["api-key"] == "env-secret-key"
    assert captured[1].headers["api-key"] == "explicit-key"


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.list_my_articles(),
        lambda c: c.create_article({"body_markdown": "hello"}),
        lambda c: c.update_article(42, {"body_markdown": "updated"}),
    ],
)
def test_authenticated_endpoints_require_api_key_before_sending(
    monkeypatch: pytest.MonkeyPatch,
    call: Any,
) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    with _make_client(handler) as client, pytest.raises(DevToError, match=API_KEY_ENV):
        call(client)

    assert not called


def test_article_endpoints_paths_methods_and_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/api/articles" and request.method == "GET":
            return httpx.Response(200, json=[{"id": 1}])
        if request.url.path == "/api/articles/123":
            if request.method == "PUT":
                return httpx.Response(200, json={"id": 123, "published": True})
            return httpx.Response(200, json={"id": 123, "title": "Hello"})
        if request.url.path == "/api/articles/alice/my-post":
            return httpx.Response(200, json={"id": 99, "slug": "my-post"})
        if request.url.path == "/api/articles/me":
            return httpx.Response(200, json=[{"id": 7, "published": False}])
        if request.url.path == "/api/articles" and request.method == "POST":
            return httpx.Response(201, json={"id": 555})
        return httpx.Response(404, text="not found")

    with _make_client(handler, api_key="secret") as client:
        assert client.list_articles(username="alice", page=2, per_page=10) == [{"id": 1}]
        assert client.get_article(123) == {"id": 123, "title": "Hello"}
        assert client.get_article_by_slug("alice", "my-post") == {"id": 99, "slug": "my-post"}
        assert client.list_my_articles(page=1, per_page=5) == [{"id": 7, "published": False}]
        assert client.create_article({"title": "New", "body_markdown": "# Hi"}) == {"id": 555}
        assert client.update_article(123, {"published": True, "body_markdown": "# Updated"}) == {
            "id": 123,
            "published": True,
        }

    assert captured[0].method == "GET"
    assert dict(captured[0].url.params) == {"username": "alice", "page": "2", "per_page": "10"}
    assert captured[1].url.path == "/api/articles/123"
    assert captured[2].url.path == "/api/articles/alice/my-post"
    assert dict(captured[3].url.params) == {"page": "1", "per_page": "5"}
    assert captured[4].method == "POST"
    assert json.loads(captured[4].content) == {"article": {"title": "New", "body_markdown": "# Hi"}}
    assert captured[5].method == "PUT"
    assert json.loads(captured[5].content) == {"article": {"published": True, "body_markdown": "# Updated"}}


def test_user_endpoints_paths_and_params(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/api/users/42":
            return httpx.Response(200, json={"id": 42, "username": "ben"})
        if request.url.path == "/api/users/by_username":
            return httpx.Response(200, json={"id": 42, "username": "ben"})
        return httpx.Response(404, text="not found")

    with _make_client(handler) as client:
        assert client.get_user(42) == {"id": 42, "username": "ben"}
        assert client.get_user_by_username("ben") == {"id": 42, "username": "ben"}

    assert captured[0].url.path == "/api/users/42"
    assert captured[1].url.path == "/api/users/by_username"
    assert dict(captured[1].url.params) == {"url": "ben"}


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 422, 500])
def test_non_2xx_get_raises_devto_error(status_code: int) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="boom")

    with (
        _make_client(handler) as client,
        pytest.raises(DevToError, match=f"GET /articles/1 failed: {status_code} boom"),
    ):
        client.get_article(1)


@pytest.mark.parametrize("status_code", [401, 422, 503])
def test_non_2xx_send_raises_devto_error(status_code: int) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="unprocessable")

    with (
        _make_client(handler, api_key="key") as client,
        pytest.raises(DevToError, match=f"POST /articles failed: {status_code} unprocessable"),
    ):
        client.create_article({"body_markdown": "body"})


@given(
    username=st.one_of(st.none(), st.text(alphabet=st.characters(min_codepoint=97, max_codepoint=122), max_size=20)),
    page=st.one_of(st.none(), st.integers(min_value=1, max_value=10_000)),
    per_page=st.one_of(st.none(), st.integers(min_value=1, max_value=1_000)),
)
def test_list_articles_query_params_property(
    username: str | None,
    page: int | None,
    per_page: int | None,
) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=[])

    with _make_client(handler) as client:
        client.list_articles(username=username, page=page, per_page=per_page)

    params = dict(captured[0].url.params)
    expected: dict[str, str] = {}
    if username:
        expected["username"] = username
    if page is not None:
        expected["page"] = str(page)
    if per_page is not None:
        expected["per_page"] = str(per_page)
    assert params == expected


@given(
    page=st.one_of(st.none(), st.integers(min_value=1, max_value=10_000)),
    per_page=st.one_of(st.none(), st.integers(min_value=1, max_value=1_000)),
)
def test_list_my_articles_query_params_property(
    page: int | None,
    per_page: int | None,
) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=[])

    with _make_client(handler, api_key="test-key") as client:
        client.list_my_articles(page=page, per_page=per_page)

    params = dict(captured[0].url.params)
    expected: dict[str, str] = {}
    if page is not None:
        expected["page"] = str(page)
    if per_page is not None:
        expected["per_page"] = str(per_page)
    assert params == expected
