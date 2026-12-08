from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
INSTALLER_SKILLS_DIR = REPO_ROOT / "installer" / "skills"


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    assert lines and lines[0].strip() == "---", "SKILL.md must start with YAML frontmatter delimiter '---'"
    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    assert end_idx is not None, "SKILL.md frontmatter is missing closing '---'"
    data: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" in line:
            key, value = line.split(":", 1)
            data[key.strip()] = value.strip()
    return data


def test_canonical_skills_have_valid_frontmatter() -> None:
    skill_dirs = sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir())
    assert skill_dirs, "Expected at least one skill directory under skills/"

    for skill_dir in skill_dirs:
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.is_file(), f"Missing SKILL.md in {skill_dir}"
        frontmatter = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        assert frontmatter.get("name") == skill_dir.name
        assert frontmatter.get("description"), f"Empty description in {skill_md}"


def test_installer_skills_match_canonical_skills() -> None:
    canonical = sorted(p.name for p in SKILLS_DIR.iterdir() if p.is_dir())
    bundled = sorted(p.name for p in INSTALLER_SKILLS_DIR.iterdir() if p.is_dir())
    assert bundled == canonical

    for name in canonical:
        src_text = (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
        dst_text = (INSTALLER_SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
        assert dst_text == src_text, f"installer/skills/{name}/SKILL.md is out of sync; run sync-skills"
