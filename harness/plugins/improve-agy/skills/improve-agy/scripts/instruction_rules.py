"""Case-insensitive search over all Antigravity / Jetski instruction surfaces.

Follows symlinks and deduplicates files reached through more than one path.
"""

from __future__ import annotations

import collections
import datetime
import logging
import pathlib
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

logger = logging.getLogger(__name__)

TEXT_LIMIT = 200
_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.*?)\s*$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_FRONTMATTER_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*?)\s*$")
_SURFACES: tuple[str, ...] = ("always-loaded", "conditional", "agent", "hook", "skill", "workspace")


def _conditional_loaded_by(text: str) -> str:
    if not text.startswith("---\n"):
        return "conditional rule"
    end = text.find("\n---", 4)
    if end == -1:
        return "conditional rule"
    fields: dict[str, str] = {}
    for line in text[4:end].splitlines():
        match = _FRONTMATTER_KEY_RE.match(line)
        if match is not None:
            fields[match.group(1)] = match.group(2).strip().strip("\"'")
    return fields.get("description") or fields.get("trigger") or "conditional rule"


def _sorted_glob(base: pathlib.Path, pattern: str) -> list[pathlib.Path]:
    if not base.is_dir():
        return []
    try:
        return sorted(path for path in base.glob(pattern) if path.is_file())
    except OSError:
        return []


def collect_instruction_files(
    *,
    rules_files: Sequence[pathlib.Path],
    state_dir: pathlib.Path,
    roots: Sequence[pathlib.Path],
    display_path: Callable[[pathlib.Path | str], str],
) -> list[tuple[pathlib.Path, str, str]]:
    """Collect ``(path, surface, loaded_by_hint)`` entries across every instruction surface.

    Deduplicates files reached twice via symlinks by resolved real path, keeping the first route.
    """
    gemini_dir = state_dir.parent
    home_dir = gemini_dir.parent
    config_dir = gemini_dir / "config"

    candidates: list[tuple[pathlib.Path, str, str]] = []
    for path in rules_files:
        if path.is_file():
            candidates.append((path, "always-loaded", "every session"))
    for path in _sorted_glob(config_dir / "rules", "*.md"):
        candidates.append((path, "conditional", ""))
    for path in _sorted_glob(config_dir / "agents", "*.md"):
        candidates.append((path, "agent", f"agent {path.stem}"))
    hooks_path = config_dir / "hooks.json"
    if hooks_path.is_file():
        candidates.append((hooks_path, "hook", "hook"))

    skill_bases = (
        config_dir / "skills",
        gemini_dir / "skills",
        home_dir / ".agents" / "skills",
    )
    for base in skill_bases:
        for path in _sorted_glob(base, "*/SKILL.md"):
            candidates.append((path, "skill", f"skill {path.parent.name}, after it loads"))
    for path in _sorted_glob(gemini_dir, "*/builtin/skills/*/SKILL.md"):
        candidates.append((path, "skill", f"skill {path.parent.name}, after it loads"))

    for root in roots:
        resolved_root = root.expanduser().resolve()
        label = f"sessions in {display_path(resolved_root)}"
        for name in ("AGENTS.md", "GEMINI.md"):
            candidate = resolved_root / name
            if candidate.is_file():
                candidates.append((candidate, "workspace", label))
        for pattern in (
            ".agents/rules/*.md",
            "_agents/rules/*.md",
            ".agents/agents/*.md",
            ".agents/skills/*/SKILL.md",
        ):
            for path in _sorted_glob(resolved_root, pattern):
                candidates.append((path, "workspace", label))

    seen_real: set[pathlib.Path] = set()
    unique: list[tuple[pathlib.Path, str, str]] = []
    for path, surface, loaded_by in candidates:
        try:
            real = path.resolve(strict=True)
        except OSError:
            continue
        if real in seen_real:
            continue
        seen_real.add(real)
        unique.append((path, surface, loaded_by))
    return unique


def search_rules(
    pattern: re.Pattern[str],
    *,
    rules_files: Sequence[pathlib.Path],
    state_dir: pathlib.Path,
    roots: Sequence[pathlib.Path],
    display_path: Callable[[pathlib.Path | str], str],
    one_line: Callable[[str, int], str],
) -> dict[str, Any]:
    """Search all instruction surfaces for lines matching ``pattern``."""
    files = collect_instruction_files(
        rules_files=rules_files,
        state_dir=state_dir,
        roots=roots,
        display_path=display_path,
    )
    searched_per_surface: collections.Counter[str] = collections.Counter()
    matched_files: set[str] = set()
    matches: list[dict[str, Any]] = []

    for path, surface, loaded_by_hint in files:
        searched_per_surface[surface] += 1
        try:
            text = path.read_text(encoding="utf-8")
            stat = path.stat()
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("skipping %s: %s", path, exc)
            continue
        loaded_by = _conditional_loaded_by(text) if surface == "conditional" else loaded_by_hint
        mtime = datetime.datetime.fromtimestamp(stat.st_mtime, tz=datetime.UTC).isoformat(timespec="seconds")
        shown_path = display_path(path)
        heading = ""
        fence_char = ""
        fence_len = 0
        is_markdown = path.suffix.lower() == ".md"
        for line_no, raw_line in enumerate(text.splitlines(), start=1):
            if is_markdown:
                if fence_char:
                    if re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}\s*$", raw_line):
                        fence_char = ""
                        fence_len = 0
                else:
                    fence_match = _FENCE_OPEN_RE.match(raw_line)
                    if fence_match is not None:
                        run = fence_match.group(1)
                        fence_char = run[0]
                        fence_len = len(run)
                    else:
                        heading_match = _HEADING_RE.match(raw_line)
                        if heading_match is not None:
                            heading = heading_match.group(1)
            if pattern.search(raw_line) is not None:
                matched_files.add(shown_path)
                matches.append(
                    {
                        "path": shown_path,
                        "line": line_no,
                        "surface": surface,
                        "loaded_by": loaded_by,
                        "heading": heading,
                        "text": one_line(raw_line, TEXT_LIMIT),
                        "mtime": mtime,
                    }
                )

    return {
        "matches": matches,
        "summary": {
            "matches": len(matches),
            "files_with_matches": len(matched_files),
            "searched_per_surface": {surface: searched_per_surface[surface] for surface in _SURFACES},
        },
    }


def render_rules(result: Mapping[str, Any]) -> str:
    """Render rule search matches and coverage footer as plain text."""
    lines: list[str] = []
    for match in result["matches"]:
        heading_note = f" [{match['heading']}]" if match["heading"] else ""
        lines.append(
            f"{match['path']}:{match['line']} ({match['surface']}; loaded_by: {match['loaded_by']}; "
            f"mtime: {match['mtime']}){heading_note}"
        )
        lines.append(f"  {match['text']}")
    summary = result["summary"]
    surface_text = ", ".join(f"{name}={count}" for name, count in summary["searched_per_surface"].items())
    lines.append(
        f"{summary['matches']} matches in {summary['files_with_matches']} files (files searched: {surface_text})"
    )
    return "\n".join(lines) + "\n"
