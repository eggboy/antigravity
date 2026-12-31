"""Report whether each inferred workspace in section 7 has a rules file."""

from __future__ import annotations

import pathlib
from collections.abc import Callable

import pytest

import analyze_sessions
import conftest
import transcript_builder

SECTION_7_HEADING = "## 7. Where the work happens (for placing rules)"
EXPECTED_HEADERS: tuple[str, ...] = (
    "Workspace",
    "Sessions",
    "User msgs",
    "Tool calls",
    "Active",
    "Corrections",
    "Friction",
    "Rules file",
)


def _split_markdown_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _fail_is_dir(self: pathlib.Path) -> bool:
    del self  # Unused.
    raise PermissionError("stat blocked")


def _create_agents_md(repo: pathlib.Path) -> None:
    (repo / "AGENTS.md").write_text("# rules\n", encoding="utf-8")


def _create_gemini_md(repo: pathlib.Path) -> None:
    (repo / "GEMINI.md").write_text("# rules\n", encoding="utf-8")


def _create_rules_dir(repo: pathlib.Path) -> None:
    (repo / ".agents" / "rules").mkdir(parents=True)


def _section7_workspace_table(digest: str) -> tuple[list[str], dict[str, list[str]]]:
    """Extract the header cells and row cells (keyed by workspace) of section 7's workspace table."""
    _, _, tail = digest.partition(SECTION_7_HEADING)
    assert tail, f"missing heading: {SECTION_7_HEADING}"
    section = tail.split("\n## ", maxsplit=1)[0]
    table_lines: list[str] = []
    for line in section.splitlines():
        if line.startswith("|"):
            table_lines.append(line)
        elif table_lines:
            break
    assert len(table_lines) >= 3, f"expected workspace table in section 7:\n{section}"

    headers = _split_markdown_row(table_lines[0])
    rows = {cells[0]: cells for line in table_lines[2:] if (cells := _split_markdown_row(line))}
    return headers, rows


def _failing_pytest_session(file_path: pathlib.Path | str) -> transcript_builder.TranscriptBuilder:
    return (
        transcript_builder.TranscriptBuilder()
        .user("fix the failing tests")
        .read_file(str(file_path))
        .command("pytest -q", exit_code=1, output="1 failed")
        .agent("Investigating the failure.")
    )


def test_workspace_without_rules_file_reports_no(
    home: pathlib.Path, brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    repo = home / "myrepo"
    (repo / ".git").mkdir(parents=True)
    app_file = repo / "src" / "app.py"
    _failing_pytest_session(app_file).write(brain)
    _failing_pytest_session(app_file).write(brain)

    run = run_report()
    workspace_entry = run.summary["by_workspace"]["~/myrepo"]
    headers, rows = _section7_workspace_table(run.digest)

    assert workspace_entry["sessions"] == 2
    assert workspace_entry["rules_file"] is False
    assert tuple(headers) == EXPECTED_HEADERS
    assert rows["~/myrepo"][-1] == "no"


@pytest.mark.parametrize(
    ("label", "create_rules"),
    [
        ("AGENTS.md", _create_agents_md),
        ("GEMINI.md", _create_gemini_md),
        (".agents/rules/", _create_rules_dir),
    ],
)
def test_workspace_with_rules_file_or_dir_reports_yes(
    home: pathlib.Path,
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    label: str,
    create_rules: Callable[[pathlib.Path], None],
) -> None:
    repo = home / "myrepo"
    (repo / ".git").mkdir(parents=True)
    create_rules(repo)
    _failing_pytest_session(repo / "src" / "app.py").write(brain)

    run = run_report()
    headers, rows = _section7_workspace_table(run.digest)

    assert run.summary["by_workspace"]["~/myrepo"]["rules_file"] is True, label
    assert tuple(headers) == EXPECTED_HEADERS
    assert rows["~/myrepo"][-1] == "yes", label


def test_no_files_touched_reports_null_and_dash(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("explain prompt caching")
        .agent("Prompt caching reuses prefixes.")
        .write(brain)
    )

    run = run_report()
    headers, rows = _section7_workspace_table(run.digest)

    assert run.summary["by_workspace"]["(no files touched)"]["rules_file"] is None
    assert tuple(headers) == EXPECTED_HEADERS
    assert rows["(no files touched)"][-1] == "-"


@pytest.mark.parametrize(
    ("file_path", "expected_workspace"),
    [
        ("/Users/fixture/deleted-repo/app.py", "/Users/fixture"),
        ("~/deleted-repo/app.py", "~/deleted-repo"),
    ],
)
def test_missing_workspace_directory_reports_null_and_dash(
    home: pathlib.Path,
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    file_path: str,
    expected_workspace: str,
) -> None:
    resolved_path = str(home / file_path.removeprefix("~/")) if file_path.startswith("~/") else file_path
    transcript_builder.TranscriptBuilder().user("inspect deleted repo").read_file(resolved_path).agent("Done.").write(
        brain
    )

    run = run_report()
    _, rows = _section7_workspace_table(run.digest)

    assert run.summary["by_workspace"][expected_workspace]["rules_file"] is None
    assert rows[expected_workspace][-1] == "-"


def test_gemini_config_paths_inside_home_remain_excluded(
    home: pathlib.Path, brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    gemini_file = home / ".gemini" / "config" / "AGENTS.md"
    gemini_file.parent.mkdir(parents=True)
    gemini_file.write_text("# global rules\n", encoding="utf-8")
    (
        transcript_builder.TranscriptBuilder()
        .user("check global rules")
        .read_file(str(gemini_file))
        .agent("Checked.")
        .write(brain)
    )

    summary = run_report().summary

    assert list(summary["by_workspace"]) == ["(no files touched)"]
    assert summary["by_workspace"]["(no files touched)"]["rules_file"] is None


@pytest.mark.parametrize(
    "workspace",
    ["~", "~/", "/", "(no files touched)", "", str(pathlib.Path.home())],
)
def test_has_rules_file_returns_none_for_non_project_paths(workspace: str) -> None:
    assert analyze_sessions._has_rules_file(workspace) is None


def test_has_rules_file_checks_entry_types_and_handles_oserror(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    (repo / "AGENTS.md").mkdir(parents=True)
    (repo / ".agents").mkdir(parents=True)
    (repo / ".agents" / "rules").write_text("not a directory\n", encoding="utf-8")

    assert analyze_sessions._has_rules_file(str(repo)) is False

    monkeypatch.setattr(pathlib.Path, "is_dir", _fail_is_dir)
    assert analyze_sessions._has_rules_file(str(repo)) is None
