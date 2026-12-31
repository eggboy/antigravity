"""Structured ``exit_code`` / ``error_code`` first, and no-match exits are not failures."""

from __future__ import annotations

import datetime
import pathlib
from collections.abc import Callable

import pytest

import analyze_sessions
import conftest
import transcript_builder


def _one_command(command: str, exit_code: int, *, structured: bool, text: bool) -> transcript_builder.TranscriptBuilder:
    return (
        transcript_builder.TranscriptBuilder()
        .user("check the repo")
        .command(command, exit_code=exit_code, structured=structured, text=text)
        .agent("Done.")
    )


@pytest.mark.parametrize(
    ("fixture", "command", "exit_code", "structured", "text", "failed"),
    [
        ("A: structured field only", "make build", 2, True, False, 1),
        ("B: text only", "make build", 2, False, True, 1),
        ("C: grep no match", "grep -rn foo src", 1, True, True, 0),
        ("D: grep error", "grep -rn foo missing/", 2, True, True, 1),
    ],
)
def test_failed_commands(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    fixture: str,
    command: str,
    exit_code: int,
    structured: bool,
    text: bool,
    failed: int,
) -> None:
    _one_command(command, exit_code, structured=structured, text=text).write(brain)

    assert run_report().summary["friction"]["failed_commands"] == failed, fixture


def test_structured_field_wins_over_text(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    builder = (
        transcript_builder.TranscriptBuilder()
        .user("build it")
        .agent(tools=[("run_command", {"CommandLine": "make build"})])
    )
    builder.tool_result("Command exited with code 0.\n\nCommand output:\nok", exit_code=3)
    builder.agent("Done.").write(brain)

    assert run_report().summary["friction"]["failed_commands"] == 1


@pytest.mark.parametrize(
    ("command", "exit_code", "failed"),
    [
        ("rg TODO", 1, False),
        ("diff a.txt b.txt", 1, False),
        ("cmp a.bin b.bin", 1, False),
        ("test -f missing", 1, False),
        ("[ -f missing ]", 1, False),
        ("FOO=1 grep x y", 1, False),
        ("pytest -q", 1, True),
        ("git diff --exit-code", 1, True),
        ("diff a.txt missing.txt", 2, True),
    ],
)
def test_no_match_rule(command: str, exit_code: int, failed: bool) -> None:
    ts = datetime.datetime(2026, 12, 1, 3, 0, tzinfo=datetime.UTC)
    call = analyze_sessions.ToolCall(
        0, ts, "run_command", "", command, analyze_sessions.command_key(command), [], False
    )
    result = analyze_sessions.ToolResult(0, ts, call, exit_code, None, False, False)

    assert result.failed is failed


def test_structured_exit_code_coverage(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("run things")
        .command("ls", structured=True)
        .command("pwd", structured=False)
        .command("whoami", structured=False)
        .command("date", structured=True)
        .agent("Done.")
        .write(brain)
    )

    assert run_report().summary["coverage"]["structured_exit_code_pct"] == 50.0


def test_structured_exit_code_coverage_is_null_without_commands(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    transcript_builder.TranscriptBuilder().user("hello").agent("Hi.").write(brain)

    assert run_report().summary["coverage"]["structured_exit_code_pct"] is None


def test_api_error_codes_prefer_structured_field(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("summarise the repo")
        .api_error("API error (attempt 1): UNAVAILABLE (code 503): No capacity available", error_code=503)
        .api_error("API error (attempt 2): UNAVAILABLE (code 503): No capacity available")
        .api_error("API error (attempt 1): quota hit", error_code=429)
        .api_error("API error (attempt 1): RESOURCE_EXHAUSTED: slow down")
        .agent("Done.")
        .write(brain)
    )

    summary = run_report().summary

    assert summary["api_error_codes"] == {"UNAVAILABLE (503)": 2, "code 429": 1, "RESOURCE_EXHAUSTED": 1}
    assert summary["friction"]["api_errors"] == 4


def test_api_error_with_code_and_no_text_is_counted(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    transcript_builder.TranscriptBuilder().user("go").api_error("", error_code=503).agent("Done.").write(brain)

    summary = run_report().summary

    assert summary["api_error_codes"] == {"code 503": 1}
