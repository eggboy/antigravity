"""Drift checks between ``harness/skills/improve-agy`` and ``harness/plugins/improve-agy``."""

from __future__ import annotations

import json
import pathlib
import re

import pytest

SKILL_DIR = pathlib.Path(__file__).resolve().parent.parent
HARNESS_DIR = SKILL_DIR.parent.parent
PLUGIN_DIR = HARNESS_DIR / "plugins" / "improve-agy"
PLUGIN_SKILL_DIR = PLUGIN_DIR / "skills" / "improve-agy"
IGNORED_NAMES = frozenset({"__pycache__", ".DS_Store"})


def _is_ignored(rel_path: pathlib.Path) -> bool:
    return any(part in IGNORED_NAMES for part in rel_path.parts) or rel_path.suffix == ".pyc"


def _tree_files(root: pathlib.Path, subdir: str) -> dict[pathlib.Path, bytes]:
    base = root / subdir
    if not base.is_dir():
        return {}
    files: dict[pathlib.Path, bytes] = {}
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(base)
        if _is_ignored(rel):
            continue
        files[rel] = path.read_bytes()
    return files


def _skill_metadata_version(skill_md: pathlib.Path) -> str:
    text = skill_md.read_text(encoding="utf-8")
    frontmatter = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
    assert frontmatter is not None, f"missing YAML frontmatter in {skill_md}"
    match = re.search(
        r"^metadata:\s*\n(?:\s+\w[^\n]*\n)*?\s+version:\s*(\S+)", frontmatter.group(1), flags=re.MULTILINE
    )
    assert match is not None, f"missing metadata.version in {skill_md}"
    return match.group(1).strip("\"'")


@pytest.fixture
def plugin_dir() -> pathlib.Path:
    try:
        if not PLUGIN_DIR.is_dir():
            pytest.skip(f"plugin directory not found: {PLUGIN_DIR}")
    except PermissionError:
        pytest.skip(f"plugin directory unreadable in sandbox: {PLUGIN_DIR}")
    return PLUGIN_DIR


def test_plugin_skill_matches_source_byte_for_byte(plugin_dir: pathlib.Path) -> None:
    plugin_skill = plugin_dir / "skills" / "improve-agy"
    assert (plugin_skill / "SKILL.md").read_bytes() == (SKILL_DIR / "SKILL.md").read_bytes()
    assert _tree_files(plugin_skill, "references") == _tree_files(SKILL_DIR, "references")
    assert _tree_files(plugin_skill, "scripts") == _tree_files(SKILL_DIR, "scripts")


def test_plugin_ships_runnable_script_and_excludes_dev_files(plugin_dir: pathlib.Path) -> None:
    plugin_skill = plugin_dir / "skills" / "improve-agy"
    assert (plugin_skill / "scripts" / "analyze_sessions.py").is_file()
    assert not (plugin_skill / "tests").exists()
    assert list(plugin_skill.glob("DESIGN-*.md")) == []


def test_plugin_version_matches_skill_metadata_version(plugin_dir: pathlib.Path) -> None:
    plugin_meta = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    skill_version = _skill_metadata_version(SKILL_DIR / "SKILL.md")
    assert plugin_meta["version"] == skill_version
