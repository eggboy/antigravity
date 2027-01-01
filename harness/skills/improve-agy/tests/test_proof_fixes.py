"""Regression tests for the six gaps found during the real-transcript proof run."""

from __future__ import annotations

import datetime
import json
import pathlib
import re
from collections.abc import Callable

import analyze_sessions
import conftest
import transcript_builder

NUDGE_TEXT = (
    "You did not call any tools. You should continue calling tools until you've completed your task. "
    "If you have completed your task call the finish tool."
)
FINISH_SUFFIX = "When you are done, call the finish tool with your result."


def test_include_automated_adds_included_line_and_json_count(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user(f"gate job. {FINISH_SUFFIX}")
        .agent("Working.")
        .user(NUDGE_TEXT, after=5.0)
        .agent("Finished.")
        .write(brain, "a1000001-0000-0000-0000-000000000001")
    )
    transcript_builder.TranscriptBuilder().user("human chat").agent("Hi.").write(
        brain, "a1000002-0000-0000-0000-000000000002"
    )

    default_run = run_report()
    assert default_run.summary["coverage"]["automated_included"] == 0
    assert "Included:" not in default_run.digest

    run = run_report("--include-automated")
    assert run.summary["coverage"]["sessions"] == 2
    assert run.summary["coverage"]["automated_included"] == 1
    assert "Coverage: **2 user sessions**" in run.digest
    assert "Included: 1 automated session counted as user sessions (--include-automated)." in run.digest
    sec2 = run.digest.split("\n## 2. ", 1)[1].split("\n## 3. ", 1)[0]
    assert "| Harness nudges (automated runs) | 1 |  |" in sec2


def test_automated_later_user_turns_never_score_as_corrections_or_rapids(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user(f"auto task. {FINISH_SUFFIX}")
        .agent("Stopped.", status="CANCELED")
        .user("no, wrong! Gate run failed; retry that again", after=5.0)
        .agent("Retried.")
        .user("no, wrong! Gate run failed; retry that again", after=5.0)
        .agent("Done.")
        .write(brain, "b1000001-0000-0000-0000-000000000001")
    )

    run = run_report("--include-automated")
    summary = run.summary
    sec4 = run.digest.split("\n## 4. ", 1)[1].split("\n## 5. ", 1)[0]

    assert summary["friction"]["corrections"] == 0
    assert summary["friction"]["rapid_followups"] == 0
    assert summary["friction"]["rapid_repeats"] == 0
    assert summary["friction"]["rapid_after_cancel"] == 0
    assert "Gate run failed" not in sec4
    [record] = summary["sessions"]
    assert record["user_messages"] == 3
    assert record["friction"]["corrections"] == 0
    assert record["friction"]["rapid_followups"] == 0
    assert record["friction"]["rapid_repeats"] == 0
    assert record["friction"]["rapid_after_cancel"] == 0


def test_roles_table_caps_to_top_12_plus_other_row_while_json_stays_complete(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    parent = "c1000000-0000-0000-0000-000000000000"
    transcript_builder.TranscriptBuilder().user("spawn workers").agent("Done.", input_tokens=50_000).write(
        brain, parent
    )
    for idx in range(1, 15):
        (
            transcript_builder.TranscriptBuilder()
            .system_message(
                f"[Message] sender={parent} content=You have just started. "
                f"Your assignment (recorded on the board as #{idx} for @role{idx:02d}-1): work"
            )
            .agent("Done.", input_tokens=idx * 100, cache_read_tokens=idx * 1000)
            .write(brain, f"c10000{idx:02d}-0000-0000-0000-000000000000")
        )

    run = run_report()
    assert len(run.summary["roles"]) == 15
    sec1 = run.digest.split("\n## 1. ", 1)[1].split("\n## 2. ", 1)[0]
    role_block = sec1.split("By role (for role-scoped rule ROI):", 1)[1]
    data_rows = [line for line in role_block.splitlines() if line.startswith("|")][2:]

    assert len(data_rows) == 13
    assert data_rows[-1].startswith("| other (3 roles) |")
    # The three smallest roles are role01, role02, role03: ctx = (1+2+3)*1100 = 6,600, uncached = 600.
    assert "| 3 | 3 | 6,600 | 600 |" in data_rows[-1]


def test_unquote_handles_truncated_json_command_line() -> None:
    raw = '"python3 -c \'\\nimport os\\nrepo = \\"/tmp/x\\\\y\\"\n<truncated 1234 bytes>'
    unquoted = analyze_sessions._unquote(raw)

    assert unquoted == 'python3 -c \'\\nimport os\\nrepo = "/tmp/x\\y"\n<truncated 1234 bytes>'
    assert analyze_sessions.command_key(unquoted) == "python3 (inline)"
    # Non-truncated strings starting with '"' remain untouched.
    assert analyze_sessions._unquote('"unterminated without marker') == '"unterminated without marker'


def test_snapshot_filename_uses_utc_stamp(
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    transcript_builder.TranscriptBuilder().user("hi").agent("ok").write(brain, "d1000001-0000-0000-0000-000000000001")
    before = datetime.datetime.now(datetime.UTC)
    run_report(snapshot=True)
    after = datetime.datetime.now(datetime.UTC)

    [snap] = list((state_dir / "snapshots").glob("*-d0-*.json"))
    match = re.match(r"^(\d{8}T\d{12})-", snap.name)
    assert match is not None
    stamp_dt = datetime.datetime.strptime(match.group(1), "%Y%m%dT%H%M%S%f").replace(tzinfo=datetime.UTC)
    assert before - datetime.timedelta(seconds=2) <= stamp_dt <= after + datetime.timedelta(seconds=2)
    payload = json.loads(snap.read_text(encoding="utf-8"))
    assert payload["snapshot_schema"] == 2
