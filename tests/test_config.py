from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from devto_cli.config import (
    CONFIG_PATH_ENV,
    REDACTED_VALUE,
    AppConfig,
    ConfigError,
    ImageHostConfig,
    get_config_path,
    load_config,
    reset_config,
    save_config,
)


def test_get_config_path_respects_env_and_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    custom = tmp_path / "custom.json"
    monkeypatch.setenv(CONFIG_PATH_ENV, str(custom))
    assert get_config_path() == custom

    monkeypatch.delenv(CONFIG_PATH_ENV)
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert get_config_path() == xdg / "devto-cli" / "config.json"


def test_load_missing_config_returns_defaults(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "missing.json")
    assert cfg == AppConfig()
    assert cfg.api_key is None
    assert not cfg.images.is_configured()


def test_save_load_redact_and_reset_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "nested" / "config.json"
    app_cfg = AppConfig(
        api_key="devto_super_secret",
        images=ImageHostConfig(
            provider="github",
            options={
                "repo": "alchemicduncan/devto-assets",
                "branch": "assets",
                "path_prefix": "posts/img",
                "token": "ghp_super_secret",
            },
        ),
    )
    written = save_config(app_cfg, cfg_path)
    assert written == cfg_path
    assert load_config(cfg_path) == app_cfg

    redacted = app_cfg.to_redacted_dict(secret_option_keys={"token"})
    assert redacted["api_key"] == REDACTED_VALUE
    assert redacted["images"]["options"]["token"] == REDACTED_VALUE
    assert redacted["images"]["options"]["repo"] == "alchemicduncan/devto-assets"

    assert reset_config(cfg_path) is True
    assert not cfg_path.exists()
    assert reset_config(cfg_path) is False


def test_legacy_flat_image_config_folds_into_options(tmp_path: Path) -> None:
    cfg_path = tmp_path / "legacy.json"
    cfg_path.write_text(
        '{"images": {"provider": "github", "repo": "owner/repo", "branch": "main"}}',
        encoding="utf-8",
    )
    loaded = load_config(cfg_path)
    assert loaded.images == ImageHostConfig(provider="github", options={"repo": "owner/repo", "branch": "main"})


def test_corrupt_or_invalid_config_raises_config_error(tmp_path: Path) -> None:
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="Failed to read config"):
        load_config(bad_json)

    not_obj = tmp_path / "list.json"
    not_obj.write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError, match="expected a JSON object"):
        load_config(not_obj)

    bad_images = tmp_path / "bad_images.json"
    bad_images.write_text('{"images": "invalid"}', encoding="utf-8")
    with pytest.raises(ConfigError, match="must be a JSON object"):
        load_config(bad_images)

    bad_key = tmp_path / "bad_key.json"
    bad_key.write_text('{"api_key": 123}', encoding="utf-8")
    with pytest.raises(ConfigError, match="must be a string"):
        load_config(bad_key)


@given(
    api_key=st.one_of(st.none(), st.from_regex(r"[A-Za-z0-9_-]{4,24}", fullmatch=True)),
    provider=st.from_regex(r"[a-z][a-z0-9-]{1,12}", fullmatch=True),
    options=st.dictionaries(
        keys=st.from_regex(r"[a-z][a-z0-9_]{1,12}", fullmatch=True),
        values=st.from_regex(r"[A-Za-z0-9._:/-]{1,24}", fullmatch=True),
        max_size=4,
    ),
)
def test_app_config_dict_roundtrip_property(
    api_key: str | None,
    provider: str,
    options: dict[str, str],
) -> None:
    original = AppConfig(api_key=api_key, images=ImageHostConfig(provider=provider, options=options))
    restored = AppConfig.from_dict(original.to_dict())
    assert restored == original
