from __future__ import annotations

import base64
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest

from devto_cli.config import ConfigError, ImageHostConfig
from devto_cli.images import (
    CLOUDINARY_API_KEY_ENV,
    CLOUDINARY_API_SECRET_ENV,
    BaseUrlImageRewriter,
    CloudinaryImageUploader,
    CommandImageUploader,
    GitHubImageUploader,
    ImagePluginRegistry,
    ImageUploader,
    ImageUploaderPlugin,
    ImageUploadError,
    PluginOption,
    build_image_uploader,
    validate_image_config,
)


def test_github_uploader_puts_new_file_and_skips_existing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token")
    img = tmp_path / "diagram.png"
    img_bytes = b"\x89PNG\r\n\x1a\nfakedata"
    img.write_bytes(img_bytes)

    requests_seen: list[httpx.Request] = []
    uploaded_paths: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        assert request.headers["authorization"] == "Bearer ghp_test_token"
        if request.method == "GET":
            if request.url.path in uploaded_paths:
                return httpx.Response(200, json={"sha": "abc"})
            return httpx.Response(404, json={"message": "Not Found"})
        if request.method == "PUT":
            body = json.loads(request.content)
            assert base64.b64decode(body["content"]) == img_bytes
            assert body["branch"] == "main"
            uploaded_paths.add(request.url.path)
            return httpx.Response(201, json={"content": {"path": request.url.path}})
        return httpx.Response(405)

    uploader = GitHubImageUploader(
        repo="alchemicduncan/devto-assets",
        branch="main",
        path_prefix="blog/img",
        transport=httpx.MockTransport(handler),
    )
    assert isinstance(uploader, ImageUploader)

    url1 = uploader.upload(img)
    assert url1.startswith("https://raw.githubusercontent.com/alchemicduncan/devto-assets/main/blog/img/diagram-")
    assert url1.endswith(".png")
    assert [r.method for r in requests_seen] == ["GET", "PUT"]

    # Second upload of identical file short-circuits on GET 200 without PUT
    url2 = uploader.upload(img)
    assert url2 == url1
    assert [r.method for r in requests_seen] == ["GET", "PUT", "GET"]


def test_github_token_precedence_env_over_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    img = tmp_path / "pic.jpg"
    img.write_bytes(b"jpgdata")

    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers["authorization"])
        return httpx.Response(200, json={"sha": "exists"})

    # Falls back to stored config token when env var is unset
    from_config = build_image_uploader(
        ImageHostConfig(provider="github", options={"repo": "owner/repo", "token": "cfg_tok"}),
        transport=httpx.MockTransport(handler),
    )
    assert from_config is not None
    from_config.upload(img)
    assert seen_auth[-1] == "Bearer cfg_tok"

    # Environment variable overrides stored config token
    monkeypatch.setenv("GITHUB_TOKEN", "env_tok")
    from_env = build_image_uploader(
        ImageHostConfig(provider="github", options={"repo": "owner/repo", "token": "cfg_tok"}),
        transport=httpx.MockTransport(handler),
    )
    assert from_env is not None
    from_env.upload(img)
    assert seen_auth[-1] == "Bearer env_tok"


def test_github_uploader_custom_url_template_and_missing_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    img = tmp_path / "pic.jpg"
    img.write_bytes(b"jpgdata")

    no_token = GitHubImageUploader(repo="owner/repo")
    with pytest.raises(ImageUploadError, match="GITHUB_TOKEN"):
        no_token.upload(img)

    uploader = GitHubImageUploader(
        repo="owner/repo",
        branch="assets",
        path_prefix="",
        url_template="https://cdn.jsdelivr.net/gh/{repo}@{branch}/{path}",
        token="tok",
        transport=httpx.MockTransport(lambda req: httpx.Response(200 if req.method == "GET" else 201, json={})),
    )
    url = uploader.upload(img)
    assert url.startswith("https://cdn.jsdelivr.net/gh/owner/repo@assets/pic-")


def test_cloudinary_uploader_unsigned_and_signed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(CLOUDINARY_API_KEY_ENV, raising=False)
    monkeypatch.delenv(CLOUDINARY_API_SECRET_ENV, raising=False)
    img = tmp_path / "hero.png"
    img.write_bytes(b"pngbytes")

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"secure_url": "https://res.cloudinary.com/demo/image/upload/hero.png"})

    unsigned = CloudinaryImageUploader(
        cloud_name="demo",
        upload_preset="devto_unsigned",
        folder="blog",
        transport=httpx.MockTransport(handler),
    )
    url = unsigned.upload(img)
    assert url == "https://res.cloudinary.com/demo/image/upload/hero.png"
    assert captured[0].url.path == "/v1_1/demo/image/upload"
    assert b"devto_unsigned" in captured[0].content
    assert b"blog" in captured[0].content

    # Signed mode without preset requires API key & secret
    missing_creds = CloudinaryImageUploader(cloud_name="demo", transport=httpx.MockTransport(handler))
    with pytest.raises(ImageUploadError, match=CLOUDINARY_API_KEY_ENV):
        missing_creds.upload(img)

    signed = CloudinaryImageUploader(
        cloud_name="demo",
        config_api_key="key123",
        config_api_secret="sec456",
        transport=httpx.MockTransport(handler),
    )
    assert signed.upload(img) == "https://res.cloudinary.com/demo/image/upload/hero.png"
    assert b"key123" in captured[1].content
    assert b"signature" in captured[1].content


def test_base_url_image_rewriter(tmp_path: Path) -> None:
    nested = tmp_path / "assets" / "my diagram.png"
    nested.parent.mkdir(parents=True)
    nested.write_bytes(b"img")

    rewriter = BaseUrlImageRewriter(base_url="https://roboticsconcepts.dev/blog/", root_dir=tmp_path)
    assert rewriter.upload(nested) == "https://roboticsconcepts.dev/blog/assets/my%20diagram.png"

    with pytest.raises(ImageUploadError, match="not found"):
        rewriter.upload(tmp_path / "missing.png")


def test_command_image_uploader_success_and_errors(tmp_path: Path) -> None:
    img = tmp_path / "shot.png"
    img.write_bytes(b"png")

    py = sys.executable
    uploader = CommandImageUploader(
        command=f"\"{py}\" -c \"import sys; print('https://cdn.example/' + sys.argv[1].split('/')[-1])\" {{file}}"
    )
    assert uploader.upload(img) == "https://cdn.example/shot.png"

    bad_exit = CommandImageUploader(command=f'"{py}" -c "import sys; sys.stderr.write(\'denied\'); sys.exit(2)"')
    with pytest.raises(ImageUploadError, match="denied"):
        bad_exit.upload(img)

    bad_url = CommandImageUploader(command=f'"{py}" -c "print(\'not-a-url\')"')
    with pytest.raises(ImageUploadError, match="did not output an http"):
        bad_url.upload(img)


def test_builtin_plugin_validation_and_factory() -> None:
    assert build_image_uploader(ImageHostConfig(provider="none")) is None
    assert isinstance(
        build_image_uploader(ImageHostConfig(provider="github", options={"repo": "owner/repo"})),
        GitHubImageUploader,
    )
    assert isinstance(
        build_image_uploader(ImageHostConfig(provider="cloudinary", options={"cloud_name": "demo"})),
        CloudinaryImageUploader,
    )
    assert isinstance(
        build_image_uploader(ImageHostConfig(provider="base-url", options={"base_url": "https://example.com"})),
        BaseUrlImageRewriter,
    )
    assert isinstance(
        build_image_uploader(
            ImageHostConfig(provider="command", options={"command": "echo https://example.com/a.png"})
        ),
        CommandImageUploader,
    )

    with pytest.raises(ConfigError, match="owner/repo"):
        validate_image_config(ImageHostConfig(provider="github", options={"repo": "bad-repo"}))
    with pytest.raises(ConfigError, match="Unknown image provider"):
        validate_image_config(ImageHostConfig(provider="nonexistent"))


def test_custom_plugin_registry_and_entry_point_discovery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class _DummyUploader:
        def __init__(self, bucket: str, token: str) -> None:
            self.bucket = bucket
            self.token = token

        def upload(self, file_path: Path) -> str:
            return f"https://{self.bucket}.r2.dev/{file_path.name}?auth={len(self.token)}"

    def _factory(
        opts: Mapping[str, str], _base_dir: Path | None, _transport: httpx.BaseTransport | None
    ) -> ImageUploader:
        return _DummyUploader(opts["bucket"], opts.get("api_token", ""))

    r2_plugin = ImageUploaderPlugin(
        name="r2",
        description="Cloudflare R2 plugin",
        options=(
            PluginOption(name="bucket", prompt="Bucket name", required=True),
            PluginOption(name="api_token", prompt="R2 API token", secret=True),
        ),
        factory=_factory,
    )

    class _FakeEntryPoint:
        def load(self) -> Any:
            return lambda: r2_plugin

    class _FakeEntryPoints:
        def select(self, *, group: str) -> list[Any]:
            return [_FakeEntryPoint()] if group == "devto_cli.image_plugins" else []

    monkeypatch.setattr("devto_cli.images.metadata.entry_points", lambda: _FakeEntryPoints())

    registry = ImagePluginRegistry()
    discovered = registry.get("r2")
    assert discovered is not None
    assert discovered.secret_option_names() == frozenset({"api_token"})

    img = tmp_path / "photo.png"
    img.write_bytes(b"png")
    uploader = build_image_uploader(
        ImageHostConfig(provider="r2", options={"bucket": "my-assets", "api_token": "secret123"}),
        registry=registry,
    )
    assert uploader is not None
    assert uploader.upload(img) == "https://my-assets.r2.dev/photo.png?auth=9"
