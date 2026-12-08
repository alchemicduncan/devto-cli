from __future__ import annotations

from importlib import metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_package_metadata_is_pypi_ready() -> None:
    meta = metadata.metadata("devto-cli")

    assert meta["Name"] == "devto-cli"
    assert meta["Version"]
    assert meta["Summary"]
    assert meta["License-Expression"] == "MIT"
    assert meta["Description-Content-Type"] == "text/markdown"
    assert meta.get_payload()

    urls = meta.get_all("Project-URL") or []
    assert any(u.startswith("Homepage, https://") for u in urls)
    assert any(u.startswith("Repository, https://") for u in urls)
    assert any(u.startswith("Issues, https://") for u in urls)

    assert (REPO_ROOT / "README.md").is_file()
    assert (REPO_ROOT / "LICENSE").is_file()


def test_console_script_entry_point_is_registered() -> None:
    eps = metadata.entry_points()
    console_scripts = eps.select(group="console_scripts") if hasattr(eps, "select") else eps["console_scripts"]
    devto_eps = [ep for ep in console_scripts if ep.name == "devto"]
    assert len(devto_eps) == 1
    assert devto_eps[0].value == "devto_cli.cli:cli"
