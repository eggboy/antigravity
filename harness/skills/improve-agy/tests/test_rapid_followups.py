"""Split rapid re-prompts into steering (informational), true repeats, and post-cancel/error follow-ups."""

from __future__ import annotations

import json
import pathlib
import re
from collections.abc import Callable

import pytest

import analyze_sessions
import conftest
import transcript_builder


def _two_turn_session(
    first: str, second: str, *, after: float = 10.0, agent_status: str = "DONE"
) -> transcript_builder.TranscriptBuilder:
    return (
        transcript_builder.TranscriptBuilder()
        .user(first)
        .agent("Working on it.", status=agent_status)
        .user(second, after=after)
        .agent("Done.")
    )


def test_repeat_followup_counts_as_rapid_repeat(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    _two_turn_session("run the tests", "run the tests again").write(brain)

    summary = run_report().summary

    assert summary["friction"]["rapid_followups"] == 1
    assert summary["friction"]["rapid_repeats"] == 1
    assert summary["friction"]["rapid_after_cancel"] == 0
    assert summary["friction_rates"]["rapid_followups_pct"] == 50.0
    assert summary["friction_rates"]["rapid_repeats_pct"] == 50.0


def test_steering_followup_is_informational_not_repeat(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _two_turn_session("deploy it", "also update the README").write(brain)

    summary = run_report().summary

    assert summary["friction"]["rapid_followups"] == 1
    assert summary["friction"]["rapid_repeats"] == 0
    assert summary["friction"]["rapid_after_cancel"] == 0
    assert summary["friction_rates"]["rapid_followups_pct"] == 50.0
    assert summary["friction_rates"]["rapid_repeats_pct"] == 0.0


def test_rapid_followup_after_canceled_planner_response(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _two_turn_session("deploy it", "use the staging target instead", agent_status="CANCELED").write(brain)

    summary = run_report().summary

    assert summary["friction"]["rapid_followups"] == 1
    assert summary["friction"]["rapid_after_cancel"] == 1


@pytest.mark.parametrize("tool_status", ["CANCELED", "ERROR"])
def test_rapid_followup_after_canceled_or_error_tool_result(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run], tool_status: str
) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("run the build")
        .agent(tools=[("run_command", {"CommandLine": "make build"})])
        .tool_result("interrupted", status=tool_status)
        .user("check the makefile first", after=5.0)
        .agent("Checking.")
        .write(brain)
    )

    summary = run_report().summary

    assert summary["friction"]["rapid_followups"] == 1
    assert summary["friction"]["rapid_after_cancel"] == 1
    assert summary["friction"]["rapid_repeats"] == 0


def test_correction_without_word_overlap_counts_as_rapid_repeat(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _two_turn_session("refactor the parser", "no, stop that").write(brain)

    summary = run_report().summary

    assert summary["friction"]["corrections"] == 1
    assert summary["friction"]["rapid_followups"] == 1
    assert summary["friction"]["rapid_repeats"] == 1


@pytest.mark.parametrize(
    ("second", "after"),
    [
        ("run the tests again", 120.0),
        ("run the tests " + "x" * 110, 10.0),
    ],
)
def test_slow_or_long_followup_is_not_rapid_repeat_or_after_cancel(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run], second: str, after: float
) -> None:
    _two_turn_session("run the tests", second, after=after, agent_status="CANCELED").write(brain)

    summary = run_report().summary

    assert summary["friction"]["rapid_followups"] == 0
    assert summary["friction"]["rapid_repeats"] == 0
    assert summary["friction"]["rapid_after_cancel"] == 0


@pytest.mark.parametrize(
    ("prev_text", "text", "correction_score", "expected"),
    [
        ("run the tests", "run the tests again", 0, True),
        ("Run the tests!", "run the tests...", 0, True),
        ("deploy it", "also update the README", 0, False),
        ("refactor parser", "no, stop that", 3, True),
        ("go", "go", 0, False),
        ("yes", "yes", 0, False),
        ("OK!", "ok.", 0, False),
        ("lgtm", "lgtm", 0, False),
        ("2", "2", 0, False),
        ("pytest", "pytest", 0, True),
        ("...", "...", 0, False),
        ("run tests", "!!!", 0, False),
    ],
)
def test_is_rapid_repeat_helper(prev_text: str, text: str, correction_score: int, expected: bool) -> None:
    assert analyze_sessions._is_rapid_repeat(prev_text, text, correction_score) is expected


def test_single_word_acks_and_digits_vs_real_single_word_repeat(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("go")
        .agent("Step 1.")
        .user("go", after=5.0)
        .agent("Step 2.")
        .user("yes", after=5.0)
        .agent("Step 3.")
        .user("yes", after=5.0)
        .agent("Pick 1 or 2.")
        .user("2", after=5.0)
        .agent("Pick again.")
        .user("2", after=5.0)
        .agent("Running.")
        .user("pytest", after=5.0)
        .agent("No output.")
        .user("pytest", after=5.0)
        .agent("Passed.")
        .write(brain)
    )

    summary = run_report().summary

    assert summary["friction"]["rapid_followups"] == 7
    assert summary["friction"]["rapid_repeats"] == 1


def test_punctuation_and_casing_repeat_matches_end_to_end(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _two_turn_session("Run the tests!", "run the tests...").write(brain)

    assert run_report().summary["friction"]["rapid_repeats"] == 1


def test_friction_score_counts_rapid_repeats_not_steering(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    steering_id = "11111111-1111-1111-1111-111111111111"
    repeat_id = "22222222-2222-2222-2222-222222222222"
    _two_turn_session("deploy it", "also update the README").write(brain, steering_id)
    _two_turn_session("run the tests", "run the tests again").write(brain, repeat_id)

    records = {record["conv_id"]: record for record in run_report().summary["sessions"]}

    assert records[steering_id]["friction_score"] == 0
    assert records[steering_id]["friction"]["rapid_followups"] == 1
    assert records[steering_id]["friction"]["rapid_repeats"] == 0
    assert records[repeat_id]["friction_score"] == 1
    assert records[repeat_id]["friction"]["rapid_followups"] == 1
    assert records[repeat_id]["friction"]["rapid_repeats"] == 1


def test_summary_digest_session_view_and_tracked_metrics(
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    run_script: Callable[..., conftest.Run],
) -> None:
    conv_id = "33333333-3333-3333-3333-333333333333"
    (
        transcript_builder.TranscriptBuilder()
        .user("run the tests")
        .agent("Running.")
        .user("run the tests again", after=5.0)
        .agent("Stopped.", status="CANCELED")
        .user("check the config", after=5.0)
        .agent("Stopped.", status="CANCELED")
        .user("check the config now", after=5.0)
        .agent("Checked.")
        .user("also update the README", after=5.0)
        .agent("Updated.")
        .user("no, undo that", after=5.0)
        .agent("Reverted.")
        .write(brain, conv_id)
    )
    snapshots = state_dir / "snapshots"
    snapshots.mkdir(parents=True)
    previous = {
        "generated_at": "2026-01-01T00:00:00+00:00",
        "snapshot_schema": analyze_sessions.SNAPSHOT_SCHEMA,
        "friction_rates": {"rapid_followups_pct": 10.0, "rapid_repeats_pct": 5.0},
    }
    (snapshots / f"20260101T000000-{analyze_sessions.snapshot_suffix(0)}").write_text(
        json.dumps(previous), encoding="utf-8"
    )

    run = run_report(snapshot=True)
    summary = run.summary
    digest = run.digest

    # 6 user messages: 5 rapid followups; 3 rapid repeats ("run the tests again", "check the config now",
    # "no, undo that"); 2 rapid_after_cancel ("check the config", "check the config now").
    assert summary["friction"]["rapid_followups"] == 5
    assert summary["friction"]["rapid_repeats"] == 3
    assert summary["friction"]["rapid_after_cancel"] == 2
    assert summary["friction_rates"]["rapid_followups_pct"] == 83.3
    assert summary["friction_rates"]["rapid_repeats_pct"] == 50.0
    [record] = summary["sessions"]
    assert record["friction"]["rapid_followups"] == 5
    assert record["friction"]["rapid_repeats"] == 3
    assert record["friction"]["rapid_after_cancel"] == 2

    assert "| Rapid repeats (<90s, repeat or correction) | 3 | 50.0% of user msgs |" in digest
    assert "| Rapid follow-ups after cancel/error | 2 |  |" in digest
    assert "| Rapid re-prompts (<90s, short; informational) | 5 | 83.3% of user msgs |" in digest

    assert analyze_sessions.TRACKED_METRICS["rapid_followups_pct"] == ("friction_rates", "rapid_followups_pct")
    assert analyze_sessions.TRACKED_METRICS["rapid_repeats_pct"] == ("friction_rates", "rapid_repeats_pct")
    assert re.search(r"^\| rapid_repeats_pct \| 5\.0 \| 50\.0 \| 45\.0 \|$", digest, flags=re.MULTILINE)
    assert re.search(r"^\| rapid_followups_pct \| 10\.0 \| 83\.3 \| 73\.3 \|$", digest, flags=re.MULTILINE)

    session_out = run_script("analyze_sessions.py", "session", conv_id[:8]).stdout
    assert " _[rapid repeat]_: run the tests again" in session_out
    assert " _[rapid after cancel]_: check the config" in session_out
    assert " _[rapid repeat, after cancel]_: check the config now" in session_out
    assert " _[rapid]_: also update the README" in session_out
    assert " **[correction]**: no, undo that" in session_out
