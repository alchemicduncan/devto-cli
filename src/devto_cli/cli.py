from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

import click

from devto_cli.client import API_KEY_ENV, DevToClient, DevToError
from devto_cli.config import (
    AppConfig,
    ConfigError,
    ImageHostConfig,
    get_config_path,
    load_config,
    reset_config,
    save_config,
)
from devto_cli.images import (
    build_image_uploader,
    get_image_plugin,
    get_image_plugin_registry,
    list_image_plugins,
    secret_keys_for_provider,
    validate_image_config,
)
from devto_cli.markdown import rewrite_article_images


def _emit(payload: object) -> None:
    click.echo(json.dumps(payload, indent=2, sort_keys=False))


def _run(ctx: click.Context, fn: Callable[[DevToClient], Any]) -> None:
    try:
        result = fn(ctx.obj["client"])
    except DevToError as exc:
        click.echo(str(exc), err=True)
        sys.exit(1)
    _emit(result)


def _run_local(fn: Callable[[], Any]) -> None:
    try:
        result = fn()
    except DevToError as exc:
        click.echo(str(exc), err=True)
        sys.exit(1)
    _emit(result)


def _load_saved_api_key() -> str | None:
    try:
        return load_config().api_key
    except ConfigError:
        return None


def _parse_key_value_options(items: tuple[str, ...]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ConfigError(f"Invalid option {item!r}; expected KEY=VALUE format.")
        key, value = item.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            raise ConfigError(f"Invalid option {item!r}; option name must not be empty.")
        parsed[clean_key] = value.strip()
    return parsed


def _resolve_image_config(
    *,
    image_provider: str | None = None,
    image_options: tuple[str, ...] = (),
    image_base_url: str | None = None,
    image_upload_cmd: str | None = None,
) -> ImageHostConfig:
    override_modes = sum(bool(x) for x in (image_provider, image_base_url, image_upload_cmd))
    if override_modes > 1:
        raise DevToError("Pass at most one of --image-provider, --image-base-url, or --image-upload-cmd.")

    parsed_opts = _parse_key_value_options(image_options)
    if image_base_url:
        cfg = ImageHostConfig(provider="base-url", options={"base_url": image_base_url, **parsed_opts})
        validate_image_config(cfg)
        return cfg
    if image_upload_cmd:
        cfg = ImageHostConfig(provider="command", options={"command": image_upload_cmd, **parsed_opts})
        validate_image_config(cfg)
        return cfg
    if image_provider:
        cfg = ImageHostConfig(provider=image_provider.strip().lower(), options=parsed_opts)
        validate_image_config(cfg)
        return cfg

    saved = load_config().images
    if parsed_opts:
        merged = ImageHostConfig(provider=saved.provider, options={**saved.options, **parsed_opts})
        validate_image_config(merged)
        return merged
    return saved


def _prepare_article_images(
    *,
    markdown_path: Path,
    body_markdown: str,
    main_image: str | None,
    upload_images: bool | None,
    image_provider: str | None,
    image_options: tuple[str, ...],
    image_base_url: str | None,
    image_upload_cmd: str | None,
) -> tuple[str, str | None]:
    if upload_images is False:
        return body_markdown, main_image

    img_config = _resolve_image_config(
        image_provider=image_provider,
        image_options=image_options,
        image_base_url=image_base_url,
        image_upload_cmd=image_upload_cmd,
    )
    if not img_config.is_configured():
        if upload_images is True:
            raise DevToError(
                "No image host configured. Run 'devto setup' or pass --image-provider / --image-base-url / --image-upload-cmd."
            )
        return body_markdown, main_image

    uploader = build_image_uploader(img_config, base_dir=markdown_path.parent)
    if uploader is None:
        return body_markdown, main_image

    rewritten = rewrite_article_images(
        body_markdown,
        base_dir=markdown_path.parent,
        uploader=uploader,
        main_image=main_image,
    )
    return rewritten.body_markdown, rewritten.main_image


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--api-key",
    envvar=API_KEY_ENV,
    help=f"dev.to API key (or set ${API_KEY_ENV} or store via 'devto setup').",
)
@click.pass_context
def cli(ctx: click.Context, api_key: str | None) -> None:
    """Interact with the dev.to API."""
    ctx.ensure_object(dict)
    resolved_key = api_key or _load_saved_api_key()
    ctx.obj["client"] = DevToClient(api_key=resolved_key)
    ctx.call_on_close(ctx.obj["client"].__exit__)


@cli.group()
def articles() -> None:
    """Read, create, and update dev.to articles."""


@articles.command("list")
@click.option("--username", "-u", help="Filter by author username.")
@click.option("--page", type=int, help="Pagination page number.")
@click.option("--per-page", type=int, help="Articles per page.")
@click.pass_context
def articles_list(ctx: click.Context, username: str | None, page: int | None, per_page: int | None) -> None:
    """List articles, optionally filtered by username."""
    _run(ctx, lambda c: c.list_articles(username=username, page=page, per_page=per_page))


@articles.command("get")
@click.argument("article_id", type=int)
@click.pass_context
def articles_get(ctx: click.Context, article_id: int) -> None:
    """Get a single article by numeric ID."""
    _run(ctx, lambda c: c.get_article(article_id))


@articles.command("by-slug")
@click.argument("username")
@click.argument("slug")
@click.pass_context
def articles_by_slug(ctx: click.Context, username: str, slug: str) -> None:
    """Get an article by USERNAME and SLUG."""
    _run(ctx, lambda c: c.get_article_by_slug(username, slug))


@articles.command("me")
@click.option("--page", type=int)
@click.option("--per-page", type=int)
@click.pass_context
def articles_me(ctx: click.Context, page: int | None, per_page: int | None) -> None:
    """List your own articles (requires API key)."""
    _run(ctx, lambda c: c.list_my_articles(page=page, per_page=per_page))


_OPTIONAL_FIELDS = ("title", "description", "canonical_url", "main_image", "series")


def _build_article_payload(
    *,
    body_markdown: str,
    title: str | None,
    description: str | None,
    tags: tuple[str, ...],
    published: bool | None,
    canonical_url: str | None,
    main_image: str | None,
    series: str | None,
    organization_id: int | None,
) -> dict[str, object]:
    payload: dict[str, object] = {"body_markdown": body_markdown}
    locals_map = {
        "title": title,
        "description": description,
        "canonical_url": canonical_url,
        "main_image": main_image,
        "series": series,
    }
    for key in _OPTIONAL_FIELDS:
        value = locals_map[key]
        if value is not None:
            payload[key] = value
    if tags:
        payload["tags"] = list(tags)
    if published is not None:
        payload["published"] = published
    if organization_id is not None:
        payload["organization_id"] = organization_id
    return payload


def _article_options(fn: Any) -> Any:
    fn = click.option("--title", help="Override article title (else taken from frontmatter).")(fn)
    fn = click.option("--description", help="Short description / subtitle.")(fn)
    fn = click.option("--tag", "tags", multiple=True, help="Tag (repeatable).")(fn)
    fn = click.option(
        "--published/--draft",
        "published",
        default=None,
        help="Publish or save as draft. Omit to inherit from frontmatter.",
    )(fn)
    fn = click.option("--canonical-url", help="Canonical URL for cross-posting.")(fn)
    fn = click.option("--main-image", help="Cover image URL or local file path (uploaded if image host is set).")(fn)
    fn = click.option("--series", help="Series name to attach the article to.")(fn)
    fn = click.option("--organization-id", type=int, help="Publish under an organization.")(fn)
    fn = click.option(
        "--upload-images/--no-upload-images",
        "upload_images",
        default=None,
        help="Upload and rewrite local image paths (default: auto when image host is configured).",
    )(fn)
    fn = click.option("--image-provider", help="Image uploader plugin name for this command (overrides saved config).")(
        fn
    )
    fn = click.option(
        "--image-option",
        "image_options",
        multiple=True,
        help="Image plugin option in KEY=VALUE format (repeatable).",
    )(fn)
    fn = click.option("--image-base-url", help="Rewrite local images to this public base URL for this command.")(fn)
    fn = click.option("--image-upload-cmd", help="Custom command to upload each local image for this command.")(fn)
    return fn


@articles.command("create")
@click.argument("markdown_file", type=click.Path(exists=True, dir_okay=False, readable=True))
@_article_options
@click.pass_context
def articles_create(
    ctx: click.Context,
    markdown_file: str,
    title: str | None,
    description: str | None,
    tags: tuple[str, ...],
    published: bool | None,
    canonical_url: str | None,
    main_image: str | None,
    series: str | None,
    organization_id: int | None,
    upload_images: bool | None,
    image_provider: str | None,
    image_options: tuple[str, ...],
    image_base_url: str | None,
    image_upload_cmd: str | None,
) -> None:
    """Create a new article from a markdown file (requires API key)."""
    with click.open_file(markdown_file, "r", encoding="utf-8") as fh:
        body = fh.read()
    md_path = Path(markdown_file).resolve()

    def _op(client: DevToClient) -> dict[str, Any]:
        rewritten_body, rewritten_main_image = _prepare_article_images(
            markdown_path=md_path,
            body_markdown=body,
            main_image=main_image,
            upload_images=upload_images,
            image_provider=image_provider,
            image_options=image_options,
            image_base_url=image_base_url,
            image_upload_cmd=image_upload_cmd,
        )
        payload = _build_article_payload(
            body_markdown=rewritten_body,
            title=title,
            description=description,
            tags=tags,
            published=published,
            canonical_url=canonical_url,
            main_image=rewritten_main_image,
            series=series,
            organization_id=organization_id,
        )
        return client.create_article(payload)

    _run(ctx, _op)


@articles.command("update")
@click.argument("article_id", type=int)
@click.argument("markdown_file", type=click.Path(exists=True, dir_okay=False, readable=True))
@_article_options
@click.pass_context
def articles_update(
    ctx: click.Context,
    article_id: int,
    markdown_file: str,
    title: str | None,
    description: str | None,
    tags: tuple[str, ...],
    published: bool | None,
    canonical_url: str | None,
    main_image: str | None,
    series: str | None,
    organization_id: int | None,
    upload_images: bool | None,
    image_provider: str | None,
    image_options: tuple[str, ...],
    image_base_url: str | None,
    image_upload_cmd: str | None,
) -> None:
    """Update an existing article from a markdown file (requires API key)."""
    with click.open_file(markdown_file, "r", encoding="utf-8") as fh:
        body = fh.read()
    md_path = Path(markdown_file).resolve()

    def _op(client: DevToClient) -> dict[str, Any]:
        rewritten_body, rewritten_main_image = _prepare_article_images(
            markdown_path=md_path,
            body_markdown=body,
            main_image=main_image,
            upload_images=upload_images,
            image_provider=image_provider,
            image_options=image_options,
            image_base_url=image_base_url,
            image_upload_cmd=image_upload_cmd,
        )
        payload = _build_article_payload(
            body_markdown=rewritten_body,
            title=title,
            description=description,
            tags=tags,
            published=published,
            canonical_url=canonical_url,
            main_image=rewritten_main_image,
            series=series,
            organization_id=organization_id,
        )
        return client.update_article(article_id, payload)

    _run(ctx, _op)


@cli.group()
def images() -> None:
    """Manage image uploader plugins and upload local images."""


@images.command("plugins")
def images_plugins() -> None:
    """List all registered image uploader plugins (built-in and entry points)."""
    _run_local(lambda: [plugin.to_dict() for plugin in list_image_plugins()])


@images.command("upload")
@click.argument("image_file", type=click.Path(exists=True, dir_okay=False, readable=True))
@click.option("--provider", "image_provider", help="Image uploader plugin name (overrides saved config).")
@click.option("-o", "--option", "image_options", multiple=True, help="Plugin option in KEY=VALUE format (repeatable).")
@click.option("--image-base-url", help="Rewrite the image to this public base URL (overrides saved config).")
@click.option("--image-upload-cmd", help="Custom command to upload the image (overrides saved config).")
def images_upload(
    image_file: str,
    image_provider: str | None,
    image_options: tuple[str, ...],
    image_base_url: str | None,
    image_upload_cmd: str | None,
) -> None:
    """Upload a single local image file and print its hosted URL as JSON."""

    def _op() -> dict[str, str]:
        img_config = _resolve_image_config(
            image_provider=image_provider,
            image_options=image_options,
            image_base_url=image_base_url,
            image_upload_cmd=image_upload_cmd,
        )
        if not img_config.is_configured():
            raise DevToError(
                "No image host configured. Run 'devto setup' or pass --provider / --image-base-url / --image-upload-cmd."
            )
        img_path = Path(image_file).resolve()
        uploader = build_image_uploader(img_config, base_dir=img_path.parent)
        assert uploader is not None
        url = uploader.upload(img_path)
        return {"file": str(img_path), "url": url}

    _run_local(_op)


def _setup_options(fn: Any) -> Any:
    fn = click.option("--api-key", default=None, help="Store your dev.to API key in the local config (chmod 600).")(fn)
    fn = click.option("--clear-api-key", is_flag=True, help="Remove any stored dev.to API key from config.")(fn)
    fn = click.option(
        "--provider",
        default=None,
        help="Image hosting plugin name (or 'none'). Omit to run the interactive wizard.",
    )(fn)
    fn = click.option(
        "-o",
        "--option",
        "raw_options",
        multiple=True,
        help="Plugin option in KEY=VALUE format (repeatable; works for any plugin).",
    )(fn)
    fn = click.option("--repo", default=None, help="[github] Target repository in owner/repo format.")(fn)
    fn = click.option("--branch", default=None, help="[github] Target branch (default: main).")(fn)
    fn = click.option("--path-prefix", default=None, help="[github] Directory prefix inside repo (default: images).")(
        fn
    )
    fn = click.option("--url-template", default=None, help="[github] Custom URL template ({repo}, {branch}, {path}).")(
        fn
    )
    fn = click.option("--token", default=None, help="[github] Store a GitHub token in config (optional).")(fn)
    fn = click.option("--cloud-name", default=None, help="[cloudinary] Cloudinary cloud name.")(fn)
    fn = click.option("--upload-preset", default=None, help="[cloudinary] Unsigned upload preset.")(fn)
    fn = click.option("--folder", default=None, help="[cloudinary] Destination folder.")(fn)
    fn = click.option("--base-url", default=None, help="[base-url] Public HTTP(S) base URL for hosted images.")(fn)
    fn = click.option("--command", default=None, help="[command] Upload command template (use {file} placeholder).")(fn)
    return fn


def _execute_setup(
    *,
    api_key: str | None,
    clear_api_key: bool,
    provider: str | None,
    raw_options: tuple[str, ...],
    repo: str | None,
    branch: str | None,
    path_prefix: str | None,
    url_template: str | None,
    token: str | None,
    cloud_name: str | None,
    upload_preset: str | None,
    folder: str | None,
    base_url: str | None,
    command: str | None,
) -> dict[str, Any]:
    try:
        existing_app = load_config()
    except ConfigError:
        existing_app = AppConfig()

    shortcut_options: dict[str, str] = {}
    for key, val in (
        ("repo", repo),
        ("branch", branch),
        ("path_prefix", path_prefix),
        ("url_template", url_template),
        ("token", token),
        ("cloud_name", cloud_name),
        ("upload_preset", upload_preset),
        ("folder", folder),
        ("base_url", base_url),
        ("command", command),
    ):
        if val is not None:
            shortcut_options[key] = val.strip()

    explicit_options = {**shortcut_options, **_parse_key_value_options(raw_options)}
    interactive = provider is None and api_key is None and not clear_api_key and not explicit_options

    # 1. Resolve dev.to API key
    if clear_api_key:
        final_api_key: str | None = None
    elif api_key is not None:
        final_api_key = api_key.strip() or None
    elif interactive:
        hint = (
            " (saved; press Enter to keep)"
            if existing_app.api_key
            else " (optional; leave blank to use $DEVTO_API_KEY)"
        )
        entered_key: str = click.prompt(
            f"dev.to API key{hint}",
            default="",
            show_default=False,
            hide_input=True,
            err=True,
        )
        final_api_key = entered_key.strip() or existing_app.api_key
    else:
        final_api_key = existing_app.api_key

    # 2. Resolve image hosting provider & plugin options
    registry = get_image_plugin_registry()
    available_providers = ("none", *registry.names())

    if provider is not None:
        selected_provider = provider.strip().lower()
    elif interactive:
        click.echo("Available image hosting plugins:", err=True)
        click.echo("  none       - Disable automatic local image uploads", err=True)
        for plugin in registry.list_plugins():
            click.echo(f"  {plugin.name:<10} - {plugin.description}", err=True)
        default_provider = (
            existing_app.images.provider if existing_app.images.provider in available_providers else "github"
        )
        selected_provider = click.prompt(
            "Select image hosting provider",
            type=click.Choice(available_providers, case_sensitive=False),
            default=default_provider,
            err=True,
        ).lower()
    else:
        selected_provider = existing_app.images.provider

    if selected_provider == "none":
        img_cfg = ImageHostConfig(provider="none")
    else:
        plugin = get_image_plugin(selected_provider)
        if plugin is None:
            valid = ", ".join(available_providers)
            raise ConfigError(f"Unknown image provider {selected_provider!r}. Available providers: {valid}.")

        prior_opts = existing_app.images.options if existing_app.images.provider == selected_provider else {}
        final_opts: dict[str, str] = {}

        if interactive:
            for opt in plugin.options:
                existing_val = prior_opts.get(opt.name)
                if opt.secret:
                    secret_hint = " (saved; press Enter to keep)" if existing_val else ""
                    entered: str = click.prompt(
                        f"{opt.prompt}{secret_hint}",
                        default="",
                        show_default=False,
                        hide_input=True,
                        err=True,
                    )
                    chosen = entered.strip() or existing_val
                else:
                    default_val = existing_val if existing_val is not None else (opt.default or "")
                    entered = click.prompt(
                        opt.prompt,
                        default=default_val,
                        show_default=bool(default_val),
                        err=True,
                    )
                    chosen = entered.strip() or None
                if chosen:
                    final_opts[opt.name] = chosen
        else:
            # Start from existing options when updating the same provider, apply defaults, then explicit CLI options
            for opt in plugin.options:
                if opt.name in explicit_options:
                    val = explicit_options[opt.name]
                    if val:
                        final_opts[opt.name] = val
                elif opt.name in prior_opts:
                    final_opts[opt.name] = prior_opts[opt.name]
                elif opt.default is not None:
                    final_opts[opt.name] = opt.default
            for key, val in explicit_options.items():
                if key not in final_opts and val:
                    final_opts[key] = val

        img_cfg = ImageHostConfig(provider=selected_provider, options=final_opts)
        validate_image_config(img_cfg)

    app_cfg = AppConfig(api_key=final_api_key, images=img_cfg)
    saved_path = save_config(app_cfg)
    redacted = app_cfg.to_redacted_dict(secret_option_keys=secret_keys_for_provider(img_cfg.provider))
    return {"config_path": str(saved_path), "config": redacted}


@cli.command("setup")
@_setup_options
def setup_command(
    api_key: str | None,
    clear_api_key: bool,
    provider: str | None,
    raw_options: tuple[str, ...],
    repo: str | None,
    branch: str | None,
    path_prefix: str | None,
    url_template: str | None,
    token: str | None,
    cloud_name: str | None,
    upload_preset: str | None,
    folder: str | None,
    base_url: str | None,
    command: str | None,
) -> None:
    """Configure dev.to API key and image hosting plugin settings."""
    _run_local(
        lambda: _execute_setup(
            api_key=api_key,
            clear_api_key=clear_api_key,
            provider=provider,
            raw_options=raw_options,
            repo=repo,
            branch=branch,
            path_prefix=path_prefix,
            url_template=url_template,
            token=token,
            cloud_name=cloud_name,
            upload_preset=upload_preset,
            folder=folder,
            base_url=base_url,
            command=command,
        )
    )


@cli.group()
def config() -> None:
    """Configure devto-cli settings (API key and image hosting plugins)."""


@config.command("setup")
@_setup_options
def config_setup(
    api_key: str | None,
    clear_api_key: bool,
    provider: str | None,
    raw_options: tuple[str, ...],
    repo: str | None,
    branch: str | None,
    path_prefix: str | None,
    url_template: str | None,
    token: str | None,
    cloud_name: str | None,
    upload_preset: str | None,
    folder: str | None,
    base_url: str | None,
    command: str | None,
) -> None:
    """Configure dev.to API key and image hosting plugin settings (alias for 'devto setup')."""
    _run_local(
        lambda: _execute_setup(
            api_key=api_key,
            clear_api_key=clear_api_key,
            provider=provider,
            raw_options=raw_options,
            repo=repo,
            branch=branch,
            path_prefix=path_prefix,
            url_template=url_template,
            token=token,
            cloud_name=cloud_name,
            upload_preset=upload_preset,
            folder=folder,
            base_url=base_url,
            command=command,
        )
    )


@config.command("show")
@click.option("--reveal-secrets", is_flag=True, help="Print stored tokens unredacted.")
def config_show(reveal_secrets: bool) -> None:
    """Print the resolved devto-cli configuration as JSON (secrets redacted by default)."""

    def _op() -> dict[str, Any]:
        cfg_path = get_config_path()
        app_cfg = load_config(cfg_path)
        rendered = (
            app_cfg.to_dict()
            if reveal_secrets
            else app_cfg.to_redacted_dict(secret_option_keys=secret_keys_for_provider(app_cfg.images.provider))
        )
        return {
            "config_path": str(cfg_path),
            "exists": cfg_path.exists(),
            "config": rendered,
        }

    _run_local(_op)


@config.command("reset")
def config_reset() -> None:
    """Remove saved devto-cli configuration."""

    def _op() -> dict[str, Any]:
        cfg_path = get_config_path()
        removed = reset_config(cfg_path)
        return {"config_path": str(cfg_path), "removed": removed}

    _run_local(_op)


@cli.group()
def users() -> None:
    """Look up users on dev.to."""


@users.command("get")
@click.argument("user_id", type=int)
@click.pass_context
def users_get(ctx: click.Context, user_id: int) -> None:
    """Get a user by numeric ID."""
    _run(ctx, lambda c: c.get_user(user_id))


@users.command("by-username")
@click.argument("username")
@click.pass_context
def users_by_username(ctx: click.Context, username: str) -> None:
    """Get a user by USERNAME."""
    _run(ctx, lambda c: c.get_user_by_username(username))


if __name__ == "__main__":
    cli()
