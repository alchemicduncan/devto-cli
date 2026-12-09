from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from devto_cli.images import ImageUploadError
from devto_cli.markdown import is_remote_url, rewrite_article_images


class _FakeUploader:
    def __init__(self) -> None:
        self.calls: list[Path] = []

    def upload(self, file_path: Path) -> str:
        self.calls.append(file_path)
        return f"https://cdn.example.com/{file_path.name}"


def test_rewrites_frontmatter_inline_html_and_main_image_with_dedup(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    cover = assets / "cover.png"
    cover.write_bytes(b"cover")
    diagram = assets / "arch diagram.png"
    diagram.write_bytes(b"diagram")
    chart = assets / "chart.svg"
    chart.write_bytes(b"chart")

    md = (
        "---\n"
        "title: My Post\n"
        'cover_image: "./assets/cover.png"\n'
        "published: false\n"
        "---\n"
        "\n"
        'Intro with ![cover again](assets/cover.png) and ![arch](<assets/arch diagram.png> "Arch Title").\n'
        "Remote stays: ![remote](https://already.hosted/pic.png)\n"
        'HTML tag: <img alt="chart" src="assets/chart.svg" width="400" />\n'
        'HTML remote stays: <img src="https://already.hosted/a.png" />\n'
        "\n"
        "Inline code stays: `![not real](./assets/missing.png)`\n"
        "\n"
        "```markdown\n"
        "![fenced](./assets/also-missing.png)\n"
        '<img src="./assets/fenced.png" />\n'
        "```\n"
        "\n"
        "~~~html\n"
        '<img src="./assets/tilde.png" />\n'
        "~~~\n"
    )

    uploader = _FakeUploader()
    result = rewrite_article_images(md, base_dir=tmp_path, uploader=uploader, main_image="assets/cover.png")

    assert result.main_image == "https://cdn.example.com/cover.png"
    assert 'cover_image: "https://cdn.example.com/cover.png"' in result.body_markdown
    assert "![cover again](https://cdn.example.com/cover.png)" in result.body_markdown
    assert '![arch](https://cdn.example.com/arch diagram.png "Arch Title")' in result.body_markdown
    assert "![remote](https://already.hosted/pic.png)" in result.body_markdown
    assert '<img alt="chart" src="https://cdn.example.com/chart.svg" width="400" />' in result.body_markdown
    assert '<img src="https://already.hosted/a.png" />' in result.body_markdown
    assert "`![not real](./assets/missing.png)`" in result.body_markdown
    assert "![fenced](./assets/also-missing.png)" in result.body_markdown
    assert '<img src="./assets/tilde.png" />' in result.body_markdown

    # Deduplication: cover.png referenced 3 times (frontmatter, body, --main-image) but uploaded once
    assert len(uploader.calls) == 3
    assert set(uploader.calls) == {cover.resolve(), diagram.resolve(), chart.resolve()}


def test_missing_local_image_raises_clear_error(tmp_path: Path) -> None:
    uploader = _FakeUploader()
    with pytest.raises(ImageUploadError, match="not found"):
        rewrite_article_images("![missing](./does-not-exist.png)\n", base_dir=tmp_path, uploader=uploader)


def test_remote_main_image_passes_through_untouched(tmp_path: Path) -> None:
    uploader = _FakeUploader()
    result = rewrite_article_images(
        "# No local images\n",
        base_dir=tmp_path,
        uploader=uploader,
        main_image="https://example.com/hero.png",
    )
    assert result.main_image == "https://example.com/hero.png"
    assert result.uploaded == {}
    assert uploader.calls == []


@given(
    scheme=st.sampled_from(["http://", "https://", "HTTP://", "HTTPS://", "//", "data:image/png;base64,", "#"]),
    rest=st.text(min_size=1, max_size=40).filter(lambda s: "\n" not in s and "\r" not in s),
)
def test_remote_urls_are_always_recognized(scheme: str, rest: str) -> None:
    assert is_remote_url(f"{scheme}{rest}")


@given(
    code_content=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\r\n`~"),
        max_size=60,
    )
)
def test_fenced_code_blocks_are_never_modified(code_content: str) -> None:
    md = f"```markdown\n![img](./nonexistent.png) {code_content}\n```\n"
    uploader = _FakeUploader()
    result = rewrite_article_images(md, base_dir=Path("/nonexistent"), uploader=uploader)
    assert result.body_markdown == md
    assert uploader.calls == []
