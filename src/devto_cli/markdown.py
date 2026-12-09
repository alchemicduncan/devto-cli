from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from devto_cli.images import ImageUploader, ImageUploadError

_FRONTMATTER_RE = re.compile(r"\A(---[ \t]*\r?\n)(.*?)(\r?\n---[ \t]*(?:\r?\n|\Z))", re.DOTALL)
_COVER_IMAGE_LINE_RE = re.compile(
    r"^(?P<prefix>[ \t]*cover_image[ \t]*:[ \t]*)(?P<quote>['\"]?)(?P<value>[^'\"\r\n#]+?)(?P=quote)(?P<suffix>[ \t]*(?:#.*)?)$",
    re.MULTILINE,
)
_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")

# Matches either inline code spans (left untouched) or markdown images / HTML <img> tags.
_INLINE_TOKEN_RE = re.compile(
    r"(?P<code>(`+)[^\n`]*?\2)"
    r"|(?P<md_img>!\[(?P<alt>(?:\\.|[^\]\\])*)\]\("
    r"(?P<md_ws1>[ \t]*)"
    r"(?:<(?P<md_angle>[^>\r\n]+)>|(?P<md_bare>[^\s)\r\n]+))"
    r"(?P<md_tail>(?:[ \t]+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?[ \t]*)\))"
    r"|(?P<html_img><img\b[^>]*?\bsrc[ \t]*=[ \t]*(?P<html_quote>['\"])(?P<html_src>[^'\"]+)(?P=html_quote)[^>]*?>)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ImageRewriteResult:
    body_markdown: str
    main_image: str | None = None
    uploaded: dict[str, str] = field(default_factory=dict)


def is_remote_url(ref: str) -> bool:
    stripped = ref.strip()
    if not stripped:
        return True
    lowered = stripped.lower()
    return lowered.startswith(("http://", "https://", "//", "data:", "mailto:", "#"))


def resolve_local_image(raw_ref: str, *, base_dir: Path) -> Path:
    cleaned = raw_ref.strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):
        cleaned = cleaned[1:-1].strip()
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        candidate = base_dir / candidate
    if candidate.is_file():
        return candidate.resolve()

    unquoted = unquote(cleaned)
    if unquoted != cleaned:
        alt = Path(unquoted).expanduser()
        if not alt.is_absolute():
            alt = base_dir / alt
        if alt.is_file():
            return alt.resolve()

    raise ImageUploadError(f"Local image referenced in markdown not found: {raw_ref!r} (looked at {candidate})")


def _upload_cached(
    raw_ref: str,
    *,
    base_dir: Path,
    uploader: ImageUploader,
    cache: dict[Path, str],
) -> str:
    resolved = resolve_local_image(raw_ref, base_dir=base_dir)
    if resolved not in cache:
        cache[resolved] = uploader.upload(resolved)
    return cache[resolved]


def _rewrite_frontmatter(
    frontmatter: str,
    *,
    base_dir: Path,
    uploader: ImageUploader,
    cache: dict[Path, str],
) -> str:
    def _replace_cover(match: re.Match[str]) -> str:
        value = match.group("value").strip()
        if is_remote_url(value):
            return match.group(0)
        url = _upload_cached(value, base_dir=base_dir, uploader=uploader, cache=cache)
        quote = match.group("quote")
        return f"{match.group('prefix')}{quote}{url}{quote}{match.group('suffix')}"

    return _COVER_IMAGE_LINE_RE.sub(_replace_cover, frontmatter)


def _rewrite_body_line(
    line: str,
    *,
    base_dir: Path,
    uploader: ImageUploader,
    cache: dict[Path, str],
) -> str:
    def _replace_token(match: re.Match[str]) -> str:
        if match.group("code") is not None:
            return match.group(0)

        if match.group("md_img") is not None:
            raw_ref = match.group("md_angle") if match.group("md_angle") is not None else match.group("md_bare")
            if raw_ref is None or is_remote_url(raw_ref):
                return match.group(0)
            url = _upload_cached(raw_ref, base_dir=base_dir, uploader=uploader, cache=cache)
            alt = match.group("alt")
            ws1 = match.group("md_ws1")
            tail = match.group("md_tail")
            return f"![{alt}]({ws1}{url}{tail})"

        if match.group("html_img") is not None:
            raw_src = match.group("html_src")
            if raw_src is None or is_remote_url(raw_src):
                return match.group(0)
            url = _upload_cached(raw_src, base_dir=base_dir, uploader=uploader, cache=cache)
            full = match.group(0)
            start = match.start("html_src") - match.start(0)
            end = match.end("html_src") - match.start(0)
            return f"{full[:start]}{url}{full[end:]}"

        return match.group(0)

    return _INLINE_TOKEN_RE.sub(_replace_token, line)


def _rewrite_markdown_body(
    body: str,
    *,
    base_dir: Path,
    uploader: ImageUploader,
    cache: dict[Path, str],
) -> str:
    lines = body.splitlines(keepends=True)
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    for line in lines:
        stripped_line = line.rstrip("\r\n")
        if fence_char is None:
            fence_match = _FENCE_OPEN_RE.match(stripped_line)
            if fence_match is not None:
                marker = fence_match.group(1)
                fence_char = marker[0]
                fence_len = len(marker)
                out.append(line)
                continue
            out.append(_rewrite_body_line(line, base_dir=base_dir, uploader=uploader, cache=cache))
        else:
            close_re = re.compile(rf"^[ \t]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$")
            if close_re.match(stripped_line):
                fence_char = None
                fence_len = 0
            out.append(line)

    return "".join(out)


def rewrite_article_images(
    markdown_text: str,
    *,
    base_dir: Path,
    uploader: ImageUploader,
    main_image: str | None = None,
) -> ImageRewriteResult:
    """Upload local images in frontmatter, markdown body, and main_image, rewriting to hosted URLs."""
    cache: dict[Path, str] = {}
    fm_match = _FRONTMATTER_RE.match(markdown_text)

    if fm_match is not None:
        fm_open, fm_body, fm_close = fm_match.group(1), fm_match.group(2), fm_match.group(3)
        rewritten_fm = _rewrite_frontmatter(fm_body, base_dir=base_dir, uploader=uploader, cache=cache)
        rest = markdown_text[fm_match.end() :]
        rewritten_rest = _rewrite_markdown_body(rest, base_dir=base_dir, uploader=uploader, cache=cache)
        rewritten_markdown = f"{fm_open}{rewritten_fm}{fm_close}{rewritten_rest}"
    else:
        rewritten_markdown = _rewrite_markdown_body(markdown_text, base_dir=base_dir, uploader=uploader, cache=cache)

    resolved_main_image = main_image
    if main_image is not None and not is_remote_url(main_image):
        cwd_candidate = Path(main_image).expanduser()
        effective_base = Path.cwd() if not cwd_candidate.is_absolute() and cwd_candidate.is_file() else base_dir
        resolved_main_image = _upload_cached(main_image, base_dir=effective_base, uploader=uploader, cache=cache)

    return ImageRewriteResult(
        body_markdown=rewritten_markdown,
        main_image=resolved_main_image,
        uploaded={str(path): url for path, url in cache.items()},
    )
