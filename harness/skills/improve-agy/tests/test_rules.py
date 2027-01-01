"""Tests for the ``rules`` subcommand across all instruction surfaces, symlinks, and ``--root``."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from collections.abc import Callable

import conftest


def _run_raw(home: pathlib.Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HOME": str(home)}
    return subprocess.run(
        [sys.executable, str(conftest.SCRIPTS / "analyze_sessions.py"), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


def test_rules_searches_all_surfaces_follows_symlinks_and_dedupes(
    home: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    needle = "MAGIC_EDIT_RULE"

    # 1. Always-loaded rule.
    always = home / ".gemini" / "config" / "AGENTS.md"
    always.parent.mkdir(parents=True)
    always.write_text(f"# Global\n\nUse {needle} everywhere.\n", encoding="utf-8")

    # 2. Conditional rule with front-matter description.
    cond = home / ".gemini" / "config" / "rules" / "python.md"
    cond.parent.mkdir(parents=True)
    cond.write_text(
        f"---\ndescription: Python editing rule\n---\n\n## Style\nCheck {needle} before edits.\n",
        encoding="utf-8",
    )

    # 3. Symlinked agent definitions directory.
    real_agents = home / "dotfiles" / "agents"
    real_agents.mkdir(parents=True)
    (real_agents / "swe.md").write_text(
        f"# SWE\n\n## Tool Use\nApply {needle} on rejected calls.\n",
        encoding="utf-8",
    )
    os.symlink(real_agents, home / ".gemini" / "config" / "agents")

    # 4. Symlinked hooks.json.
    real_hooks = home / "dotfiles" / "hooks.json"
    real_hooks.write_text(f'{{"note": "{needle}"}}\n', encoding="utf-8")
    os.symlink(real_hooks, home / ".gemini" / "config" / "hooks.json")

    # 5. Skill reached through TWO symlink routes (must appear only once).
    real_skill_dir = home / "dotfiles" / "skills" / "demo-skill"
    real_skill_dir.mkdir(parents=True)
    (real_skill_dir / "SKILL.md").write_text(
        f"---\nname: demo-skill\n---\n\n# Demo\nFollow {needle}.\n",
        encoding="utf-8",
    )
    (home / ".gemini" / "config" / "skills").mkdir(parents=True)
    (home / ".agents" / "skills").mkdir(parents=True)
    os.symlink(real_skill_dir, home / ".gemini" / "config" / "skills" / "demo-skill")
    os.symlink(real_skill_dir, home / ".agents" / "skills" / "demo-skill")

    # 6. Workspace root files.
    repo = home / "myrepo"
    (repo / ".agents" / "rules").mkdir(parents=True)
    (repo / "_agents" / "rules").mkdir(parents=True)
    (repo / ".agents" / "agents").mkdir(parents=True)
    (repo / ".agents" / "skills" / "ws-skill").mkdir(parents=True)
    (repo / "AGENTS.md").write_text(f"# Repo\n{needle} in repo AGENTS\n", encoding="utf-8")
    (repo / "GEMINI.md").write_text(f"# Repo Gemini\n{needle} in repo GEMINI\n", encoding="utf-8")
    (repo / ".agents" / "rules" / "r1.md").write_text(f"{needle} dotagents rule\n", encoding="utf-8")
    (repo / "_agents" / "rules" / "r2.md").write_text(f"{needle} underagents rule\n", encoding="utf-8")
    (repo / ".agents" / "agents" / "a1.md").write_text(f"{needle} ws agent\n", encoding="utf-8")
    (repo / ".agents" / "skills" / "ws-skill" / "SKILL.md").write_text(f"{needle} ws skill\n", encoding="utf-8")

    raw_json = run_script(
        "analyze_sessions.py", "rules", "--grep", needle.lower(), "--root", str(repo), "--json"
    ).stdout
    data = json.loads(raw_json)
    matches = data["matches"]

    by_surface: dict[str, list[dict[str, object]]] = {}
    for item in matches:
        by_surface.setdefault(str(item["surface"]), []).append(item)

    assert len(by_surface["always-loaded"]) == 1
    assert by_surface["always-loaded"][0]["loaded_by"] == "every session"
    assert by_surface["always-loaded"][0]["heading"] == "Global"
    assert by_surface["always-loaded"][0]["mtime"]

    assert len(by_surface["conditional"]) == 1
    assert by_surface["conditional"][0]["loaded_by"] == "Python editing rule"
    assert by_surface["conditional"][0]["heading"] == "Style"

    assert len(by_surface["agent"]) == 1
    assert by_surface["agent"][0]["loaded_by"] == "agent swe"
    assert by_surface["agent"][0]["heading"] == "Tool Use"

    assert len(by_surface["hook"]) == 1
    assert by_surface["hook"][0]["loaded_by"] == "hook"

    assert len(by_surface["skill"]) == 1
    assert by_surface["skill"][0]["loaded_by"] == "skill demo-skill, after it loads"

    assert len(by_surface["workspace"]) == 6
    assert all(str(item["loaded_by"]).startswith("sessions in ") for item in by_surface["workspace"])

    assert data["summary"]["matches"] == 11
    assert data["summary"]["files_with_matches"] == 11
    assert all(len(str(item["text"])) <= 200 for item in matches)

    # Text mode footer and no-match exit 0.
    empty = run_script("analyze_sessions.py", "rules", "--grep", "DOES_NOT_EXIST_XYZ").stdout
    assert "0 matches" in empty
    assert "searched" in empty

    # Invalid regex is an argparse error (exit 2).
    assert _run_raw(home, "rules", "--grep", "[unclosed").returncode == 2


def test_rules_text_output_and_fenced_code_headings(
    home: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    needle = "FENCE_TOKEN_99"
    guide = home / ".gemini" / "config" / "AGENTS.md"
    guide.parent.mkdir(parents=True, exist_ok=True)
    guide.write_text(
        "\n".join(
            [
                "# Real Heading",
                "```bash",
                "# comment inside backtick fence",
                f"echo {needle}",
                "```",
                "~~~python",
                "# comment inside tilde fence",
                f"print('{needle}')",
                "~~~",
                "## After Fence",
                f"Note {needle} here.",
                "",
            ]
        ),
        encoding="utf-8",
    )

    data = json.loads(run_script("analyze_sessions.py", "rules", "--grep", needle, "--json").stdout)
    assert [item["heading"] for item in data["matches"]] == ["Real Heading", "Real Heading", "After Fence"]

    text = run_script("analyze_sessions.py", "rules", "--grep", needle).stdout
    assert "~/.gemini/config/AGENTS.md:4 (always-loaded; loaded_by: every session; mtime: " in text
    assert "[Real Heading]" in text
    assert "[After Fence]" in text
    assert f"echo {needle}" in text
    assert "3 matches in 1 files (files searched: always-loaded=1" in text
