from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import shlex
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable
from urllib.parse import quote

import httpx

from devto_cli.client import DevToError
from devto_cli.config import ConfigError, ImageHostConfig

PLUGIN_ENTRY_POINT_GROUP = "devto_cli.image_plugins"
GITHUB_TOKEN_ENVS: tuple[str, ...] = ("GITHUB_TOKEN", "GH_TOKEN")
CLOUDINARY_API_KEY_ENV = "CLOUDINARY_API_KEY"
CLOUDINARY_API_SECRET_ENV = "CLOUDINARY_API_SECRET"


class ImageUploadError(DevToError):
    """Raised when a local image cannot be resolved or uploaded."""


@runtime_checkable
class ImageUploader(Protocol):
    """Protocol implemented by all devto-cli image hosting backends."""

    def upload(self, file_path: Path) -> str:
        """Upload or resolve a local image file and return its public HTTP(S) URL."""
        ...


@dataclass(frozen=True)
class PluginOption:
    """Declarative metadata for a single image-host plugin option."""

    name: str
    prompt: str
    required: bool = False
    default: str | None = None
    secret: bool = False
    env_vars: tuple[str, ...] = ()
    help: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "prompt": self.prompt,
            "required": self.required,
            "default": self.default,
            "secret": self.secret,
            "env_vars": list(self.env_vars),
            "help": self.help,
        }


PluginFactory = Callable[[Mapping[str, str], "Path | None", "httpx.BaseTransport | None"], ImageUploader]
PluginValidator = Callable[[Mapping[str, str]], None]


@dataclass(frozen=True)
class ImageUploaderPlugin:
    """Descriptor for a registered image hosting backend."""

    name: str
    description: str
    factory: PluginFactory
    options: tuple[PluginOption, ...] = field(default_factory=tuple)
    validator: PluginValidator | None = None

    def secret_option_names(self) -> frozenset[str]:
        return frozenset(opt.name for opt in self.options if opt.secret)

    def validate_options(self, options: Mapping[str, str]) -> None:
        for opt in self.options:
            if opt.required and not options.get(opt.name, "").strip():
                raise ConfigError(f"Image provider {self.name!r} requires option {opt.name!r}.")
        if self.validator is not None:
            self.validator(options)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "options": [opt.to_dict() for opt in self.options],
        }


class ImagePluginRegistry:
    """Registry of built-in and entry-point-discovered image uploader plugins."""

    def __init__(self) -> None:
        self._plugins: dict[str, ImageUploaderPlugin] = {}
        self._entry_points_loaded = False

    def register(self, plugin: ImageUploaderPlugin, *, overwrite: bool = False) -> None:
        key = plugin.name.strip().lower()
        if not key or key == "none":
            raise ConfigError(f"Invalid image plugin name: {plugin.name!r}.")
        if key in self._plugins and not overwrite:
            raise ConfigError(f"Image plugin {key!r} is already registered.")
        self._plugins[key] = plugin

    def unregister(self, name: str) -> bool:
        return self._plugins.pop(name.strip().lower(), None) is not None

    def load_entry_points(self) -> None:
        if self._entry_points_loaded:
            return
        self._entry_points_loaded = True
        eps = metadata.entry_points()
        group_eps = (
            eps.select(group=PLUGIN_ENTRY_POINT_GROUP)
            if hasattr(eps, "select")
            else eps.get(PLUGIN_ENTRY_POINT_GROUP, ())
        )
        for ep in group_eps:
            loaded = ep.load()
            plugin = loaded() if callable(loaded) and not isinstance(loaded, ImageUploaderPlugin) else loaded
            if isinstance(plugin, ImageUploaderPlugin):
                self.register(plugin, overwrite=True)

    def get(self, name: str) -> ImageUploaderPlugin | None:
        self.load_entry_points()
        return self._plugins.get(name.strip().lower())

    def names(self) -> tuple[str, ...]:
        self.load_entry_points()
        return tuple(self._plugins.keys())

    def list_plugins(self) -> tuple[ImageUploaderPlugin, ...]:
        self.load_entry_points()
        return tuple(self._plugins.values())


def _resolve_secret(explicit: str | None, env_vars: tuple[str, ...], config_value: str | None = None) -> str | None:
    if explicit:
        return explicit
    for env_name in env_vars:
        env_val = os.environ.get(env_name)
        if env_val:
            return env_val
    return config_value or None


def _validate_image_file(file_path: Path) -> Path:
    resolved = file_path.expanduser().resolve()
    if not resolved.is_file():
        raise ImageUploadError(f"Local image file not found: {file_path}")
    return resolved


def _content_addressed_name(file_path: Path, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()[:12]
    stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in file_path.stem).strip("-") or "image"
    suffix = file_path.suffix.lower()
    return f"{stem}-{digest}{suffix}"


class GitHubImageUploader:
    """Uploads images into a GitHub repository via the Contents API."""

    def __init__(
        self,
        *,
        repo: str,
        branch: str = "main",
        path_prefix: str = "images",
        url_template: str | None = None,
        token: str | None = None,
        config_token: str | None = None,
        api_base_url: str = "https://api.github.com",
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if "/" not in repo:
            raise ImageUploadError(f"Invalid GitHub repository {repo!r}; expected 'owner/repo'.")
        self.repo = repo
        self.branch = branch
        self.path_prefix = path_prefix.strip("/")
        self.url_template = url_template
        self.token = _resolve_secret(token, GITHUB_TOKEN_ENVS, config_token)
        self._api_base_url = api_base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        if not self.token:
            envs = " or ".join(f"${name}" for name in GITHUB_TOKEN_ENVS)
            raise ImageUploadError(f"GitHub image upload requires an access token. Set {envs} or run 'devto setup'.")
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _public_url(self, remote_path: str) -> str:
        quoted_path = quote(remote_path, safe="/")
        if self.url_template:
            return self.url_template.format(repo=self.repo, branch=self.branch, path=quoted_path)
        return f"https://raw.githubusercontent.com/{self.repo}/{self.branch}/{quoted_path}"

    def upload(self, file_path: Path) -> str:
        resolved = _validate_image_file(file_path)
        data = resolved.read_bytes()
        filename = _content_addressed_name(resolved, data)
        remote_path = f"{self.path_prefix}/{filename}" if self.path_prefix else filename
        endpoint = f"/repos/{self.repo}/contents/{quote(remote_path, safe='/')}"
        headers = self._headers()

        with httpx.Client(base_url=self._api_base_url, timeout=self._timeout, transport=self._transport) as http:
            existing = http.get(endpoint, params={"ref": self.branch}, headers=headers)
            if existing.status_code == 200:
                return self._public_url(remote_path)
            if existing.status_code != 404:
                raise ImageUploadError(
                    f"GitHub lookup failed for {remote_path}: {existing.status_code} {existing.text}"
                )

            payload = {
                "message": f"Upload image {filename}",
                "content": base64.b64encode(data).decode("ascii"),
                "branch": self.branch,
            }
            response = http.put(endpoint, json=payload, headers=headers)
            if response.status_code not in (200, 201):
                raise ImageUploadError(
                    f"GitHub image upload failed for {file_path}: {response.status_code} {response.text}"
                )

        return self._public_url(remote_path)


class CloudinaryImageUploader:
    """Uploads images to Cloudinary via unsigned preset or signed API credentials."""

    def __init__(
        self,
        *,
        cloud_name: str,
        upload_preset: str | None = None,
        folder: str | None = None,
        api_key: str | None = None,
        api_secret: str | None = None,
        config_api_key: str | None = None,
        config_api_secret: str | None = None,
        api_base_url: str = "https://api.cloudinary.com",
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.cloud_name = cloud_name
        self.upload_preset = upload_preset
        self.folder = folder
        self.api_key = _resolve_secret(api_key, (CLOUDINARY_API_KEY_ENV,), config_api_key)
        self.api_secret = _resolve_secret(api_secret, (CLOUDINARY_API_SECRET_ENV,), config_api_secret)
        self._api_base_url = api_base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    def _build_form_data(self) -> dict[str, str]:
        data: dict[str, str] = {}
        if self.folder:
            data["folder"] = self.folder

        if self.upload_preset:
            data["upload_preset"] = self.upload_preset
            return data

        if not self.api_key or not self.api_secret:
            raise ImageUploadError(
                "Cloudinary upload requires either an 'upload_preset' in config or "
                f"${CLOUDINARY_API_KEY_ENV} and ${CLOUDINARY_API_SECRET_ENV} (or stored via 'devto setup')."
            )

        timestamp = str(int(time.time()))
        params_to_sign: dict[str, str] = {"timestamp": timestamp}
        if self.folder:
            params_to_sign["folder"] = self.folder
        sign_str = "&".join(f"{k}={params_to_sign[k]}" for k in sorted(params_to_sign))
        signature = hashlib.sha1(f"{sign_str}{self.api_secret}".encode()).hexdigest()

        data["timestamp"] = timestamp
        data["api_key"] = self.api_key
        data["signature"] = signature
        return data

    def upload(self, file_path: Path) -> str:
        resolved = _validate_image_file(file_path)
        mime_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        form_data = self._build_form_data()
        endpoint = f"/v1_1/{self.cloud_name}/image/upload"

        with (
            resolved.open("rb") as fh,
            httpx.Client(base_url=self._api_base_url, timeout=self._timeout, transport=self._transport) as http,
        ):
            response = http.post(
                endpoint,
                data=form_data,
                files={"file": (resolved.name, fh, mime_type)},
            )

        if response.status_code >= 400:
            raise ImageUploadError(f"Cloudinary upload failed for {file_path}: {response.status_code} {response.text}")

        body = response.json()
        url = body.get("secure_url") or body.get("url")
        if not isinstance(url, str) or not url:
            raise ImageUploadError(f"Cloudinary upload response missing URL for {file_path}.")
        return url


class BaseUrlImageRewriter:
    """Maps local image paths onto an existing public HTTP(S) base URL without uploading."""

    def __init__(self, *, base_url: str, root_dir: Path | None = None) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ImageUploadError(f"Invalid base_url {base_url!r}; must start with http:// or https://.")
        self.base_url = base_url.rstrip("/")
        self.root_dir = root_dir.expanduser().resolve() if root_dir is not None else None

    def upload(self, file_path: Path) -> str:
        resolved = _validate_image_file(file_path)
        if self.root_dir is not None:
            try:
                rel = resolved.relative_to(self.root_dir).as_posix()
            except ValueError:
                rel = resolved.name
        else:
            rel = resolved.name
        return f"{self.base_url}/{quote(rel, safe='/')}"


class CommandImageUploader:
    """Runs a user-configured command that prints the uploaded image HTTP(S) URL to stdout."""

    def __init__(self, *, command: str, timeout: float = 60.0) -> None:
        if not command.strip():
            raise ImageUploadError("Custom image upload command must not be empty.")
        self.command = command
        self.timeout = timeout

    def upload(self, file_path: Path) -> str:
        resolved = _validate_image_file(file_path)
        tokens = shlex.split(self.command)
        if not tokens:
            raise ImageUploadError("Custom image upload command must not be empty.")

        if any("{file}" in token for token in tokens):
            argv = [token.replace("{file}", str(resolved)) for token in tokens]
        else:
            argv = [*tokens, str(resolved)]

        try:
            proc = subprocess.run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except OSError as exc:
            raise ImageUploadError(f"Failed to execute image upload command {argv[0]!r}: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ImageUploadError(f"Image upload command timed out after {self.timeout}s for {file_path}.") from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise ImageUploadError(f"Image upload command failed (exit {proc.returncode}) for {file_path}: {detail}")

        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        url = lines[-1] if lines else ""
        if not url.startswith(("http://", "https://")):
            raise ImageUploadError(
                f"Image upload command for {file_path} did not output an http(s):// URL (got: {url!r})."
            )
        return url


def _validate_github_options(options: Mapping[str, str]) -> None:
    repo = options.get("repo", "")
    if "/" not in repo:
        raise ConfigError("GitHub image host requires 'repo' in 'owner/repo' format.")
    branch = options.get("branch", "main")
    if not branch.strip():
        raise ConfigError("GitHub image host requires a non-empty 'branch'.")


def _build_github_uploader(
    options: Mapping[str, str],
    _base_dir: Path | None,
    transport: httpx.BaseTransport | None,
) -> ImageUploader:
    return GitHubImageUploader(
        repo=options["repo"],
        branch=options.get("branch") or "main",
        path_prefix=options.get("path_prefix", "images"),
        url_template=options.get("url_template") or None,
        config_token=options.get("token") or None,
        transport=transport,
    )


def _build_cloudinary_uploader(
    options: Mapping[str, str],
    _base_dir: Path | None,
    transport: httpx.BaseTransport | None,
) -> ImageUploader:
    return CloudinaryImageUploader(
        cloud_name=options["cloud_name"],
        upload_preset=options.get("upload_preset") or None,
        folder=options.get("folder") or None,
        config_api_key=options.get("api_key") or None,
        config_api_secret=options.get("api_secret") or None,
        transport=transport,
    )


def _validate_base_url_options(options: Mapping[str, str]) -> None:
    base_url = options.get("base_url", "")
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError("base-url image host requires an http(s):// 'base_url'.")


def _build_base_url_uploader(
    options: Mapping[str, str],
    base_dir: Path | None,
    _transport: httpx.BaseTransport | None,
) -> ImageUploader:
    return BaseUrlImageRewriter(base_url=options["base_url"], root_dir=base_dir)


def _build_command_uploader(
    options: Mapping[str, str],
    _base_dir: Path | None,
    _transport: httpx.BaseTransport | None,
) -> ImageUploader:
    return CommandImageUploader(command=options["command"])


_DEFAULT_REGISTRY = ImagePluginRegistry()

_BUILTIN_PLUGINS: tuple[ImageUploaderPlugin, ...] = (
    ImageUploaderPlugin(
        name="github",
        description="Upload images to a GitHub repository via the Contents API (raw.githubusercontent.com or custom CDN).",
        options=(
            PluginOption(name="repo", prompt="GitHub repository (owner/repo)", required=True),
            PluginOption(name="branch", prompt="GitHub branch", default="main"),
            PluginOption(name="path_prefix", prompt="Path prefix inside repo", default="images"),
            PluginOption(
                name="url_template",
                prompt="Custom URL template (optional, e.g. https://cdn.jsdelivr.net/gh/{repo}@{branch}/{path})",
            ),
            PluginOption(
                name="token",
                prompt="GitHub token (optional; leave blank to use $GITHUB_TOKEN / $GH_TOKEN)",
                secret=True,
                env_vars=GITHUB_TOKEN_ENVS,
            ),
        ),
        validator=_validate_github_options,
        factory=_build_github_uploader,
    ),
    ImageUploaderPlugin(
        name="cloudinary",
        description="Upload images to Cloudinary via an unsigned preset or API key/secret.",
        options=(
            PluginOption(name="cloud_name", prompt="Cloudinary cloud name", required=True),
            PluginOption(
                name="upload_preset",
                prompt="Unsigned upload preset (optional; leave blank for signed API credentials)",
            ),
            PluginOption(name="folder", prompt="Destination folder (optional)"),
            PluginOption(
                name="api_key",
                prompt="Cloudinary API key (optional; leave blank to use $CLOUDINARY_API_KEY)",
                secret=True,
                env_vars=(CLOUDINARY_API_KEY_ENV,),
            ),
            PluginOption(
                name="api_secret",
                prompt="Cloudinary API secret (optional; leave blank to use $CLOUDINARY_API_SECRET)",
                secret=True,
                env_vars=(CLOUDINARY_API_SECRET_ENV,),
            ),
        ),
        factory=_build_cloudinary_uploader,
    ),
    ImageUploaderPlugin(
        name="base-url",
        description="Rewrite local relative image paths onto an existing public HTTP(S) base URL without uploading.",
        options=(
            PluginOption(name="base_url", prompt="Public base URL (e.g. https://example.com/assets)", required=True),
        ),
        validator=_validate_base_url_options,
        factory=_build_base_url_uploader,
    ),
    ImageUploaderPlugin(
        name="command",
        description="Run a custom local command (e.g. wrangler, gcloud, aws s3) that prints the hosted URL to stdout.",
        options=(
            PluginOption(name="command", prompt="Upload command template (use {file} placeholder)", required=True),
        ),
        factory=_build_command_uploader,
    ),
)

for _builtin in _BUILTIN_PLUGINS:
    _DEFAULT_REGISTRY.register(_builtin)


def get_image_plugin_registry() -> ImagePluginRegistry:
    return _DEFAULT_REGISTRY


def register_image_plugin(plugin: ImageUploaderPlugin, *, overwrite: bool = False) -> None:
    _DEFAULT_REGISTRY.register(plugin, overwrite=overwrite)


def get_image_plugin(name: str) -> ImageUploaderPlugin | None:
    return _DEFAULT_REGISTRY.get(name)


def list_image_plugins() -> tuple[ImageUploaderPlugin, ...]:
    return _DEFAULT_REGISTRY.list_plugins()


def validate_image_config(config: ImageHostConfig, *, registry: ImagePluginRegistry | None = None) -> None:
    reg = registry or _DEFAULT_REGISTRY
    if not config.is_configured():
        return
    plugin = reg.get(config.provider)
    if plugin is None:
        valid = ", ".join(("none", *reg.names()))
        raise ConfigError(f"Unknown image provider {config.provider!r}. Available providers: {valid}.")
    plugin.validate_options(config.options)


def secret_keys_for_provider(provider: str, *, registry: ImagePluginRegistry | None = None) -> frozenset[str]:
    if provider == "none":
        return frozenset()
    plugin = (registry or _DEFAULT_REGISTRY).get(provider)
    if plugin is None:
        return frozenset()
    return plugin.secret_option_names()


def build_image_uploader(
    config: ImageHostConfig,
    *,
    base_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    registry: ImagePluginRegistry | None = None,
) -> ImageUploader | None:
    """Instantiate the configured ImageUploader via the plugin registry, or None when provider == 'none'."""
    reg = registry or _DEFAULT_REGISTRY
    if not config.is_configured():
        return None
    plugin = reg.get(config.provider)
    if plugin is None:
        valid = ", ".join(("none", *reg.names()))
        raise ImageUploadError(f"Unknown image provider {config.provider!r}. Available providers: {valid}.")
    plugin.validate_options(config.options)
    return plugin.factory(config.options, base_dir, transport)
