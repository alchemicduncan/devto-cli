from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from devto_cli.client import DevToError

CONFIG_PATH_ENV = "DEVTO_CONFIG_PATH"
REDACTED_VALUE = "***"
_SENSITIVE_KEY_PARTS: tuple[str, ...] = ("token", "secret", "password", "api_key")


class ConfigError(DevToError):
    """Raised when configuration cannot be read, parsed, or validated."""


def _is_sensitive_key(key: str, extra_secret_keys: Collection[str]) -> bool:
    if key in extra_secret_keys:
        return True
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


@dataclass(frozen=True)
class ImageHostConfig:
    provider: str = "none"
    options: dict[str, str] = field(default_factory=dict)

    def is_configured(self) -> bool:
        return self.provider.strip().lower() not in ("", "none")

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"provider": self.provider}
        if self.options:
            result["options"] = dict(self.options)
        return result

    def to_redacted_dict(self, *, secret_keys: Collection[str] = ()) -> dict[str, Any]:
        result: dict[str, Any] = {"provider": self.provider}
        if self.options:
            result["options"] = {
                k: REDACTED_VALUE if (v and _is_sensitive_key(k, secret_keys)) else v for k, v in self.options.items()
            }
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ImageHostConfig:
        raw_provider = data.get("provider", "none")
        if not isinstance(raw_provider, str) or not raw_provider.strip():
            raise ConfigError("Config field 'images.provider' must be a non-empty string.")
        provider = raw_provider.strip().lower()

        options: dict[str, str] = {}
        raw_options = data.get("options")
        if raw_options is not None:
            if not isinstance(raw_options, dict):
                raise ConfigError("Config field 'images.options' must be a JSON object.")
            for key, value in raw_options.items():
                if value is not None:
                    text = str(value).strip()
                    if text:
                        options[str(key)] = text

        # Backward compatibility for flat keys alongside provider
        for key, value in data.items():
            if key in ("provider", "options") or value is None:
                continue
            text = str(value).strip()
            if text and key not in options:
                options[str(key)] = text

        return cls(provider=provider, options=options)


@dataclass(frozen=True)
class AppConfig:
    api_key: str | None = None
    images: ImageHostConfig = field(default_factory=ImageHostConfig)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.api_key:
            data["api_key"] = self.api_key
        data["images"] = self.images.to_dict()
        return data

    def to_redacted_dict(self, *, secret_option_keys: Collection[str] = ()) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.api_key:
            data["api_key"] = REDACTED_VALUE
        data["images"] = self.images.to_redacted_dict(secret_keys=secret_option_keys)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppConfig:
        raw_api_key = data.get("api_key")
        api_key: str | None = None
        if raw_api_key is not None:
            if not isinstance(raw_api_key, str):
                raise ConfigError("Config field 'api_key' must be a string.")
            api_key = raw_api_key.strip() or None

        images_raw = data.get("images")
        if images_raw is None:
            images = ImageHostConfig()
        else:
            if not isinstance(images_raw, dict):
                raise ConfigError("Config field 'images' must be a JSON object.")
            images = ImageHostConfig.from_dict(images_raw)

        return cls(api_key=api_key, images=images)


def get_config_path() -> Path:
    override = os.environ.get(CONFIG_PATH_ENV)
    if override:
        return Path(override).expanduser()
    xdg_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_home).expanduser() if xdg_home else Path.home() / ".config"
    return base / "devto-cli" / "config.json"


def load_config(path: Path | None = None) -> AppConfig:
    cfg_path = path or get_config_path()
    if not cfg_path.exists():
        return AppConfig()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to read config at {cfg_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Invalid config at {cfg_path}: expected a JSON object.")
    return AppConfig.from_dict(raw)


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    cfg_path = path or get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(config.to_dict(), indent=2) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        cfg_path.chmod(0o600)
    return cfg_path


def reset_config(path: Path | None = None) -> bool:
    cfg_path = path or get_config_path()
    if cfg_path.exists():
        cfg_path.unlink()
        return True
    return False
