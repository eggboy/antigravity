"""Tests for retry vs wake-up re-check counters and poll vs board call counters."""

from __future__ import annotations

import pathlib
import re
from collections.abc import Callable

import conftest
import transcript_builder

NUDGE_TEXT = (
    "You did not call any tools. You should continue calling tools until you've completed your task. "
    "If you have completed your task call the finish tool."
)


def _section(digest: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", digest, flags=re.MULTILINE | re.DOTALL)
    assert match is not None, f"missing section {heading!r}"
    return match.group(1)


def _call_pair(
    tool_name: str,
    args: dict[str, object],
    *,
    between: str,
) -> transcript_builder.TranscriptBuilder:
    builder = transcript_builder.TranscriptBuilder().user("monitor the task")
    builder.agent(tools=[(tool_name, args)]).tool_result('{"messages": []}')
    if between == "wakeup":
        builder.wakeup("new board message")
    elif between == "system":
        builder.system_message("[Message] sender=abc content=status update")
    elif between == "user":
        builder.user("check again please")
    elif between == "wakeup_and_user":
        builder.wakeup("new board message").user("check again please")
    elif between == "user_and_wakeup":
        builder.user("check again please").wakeup("new board message")
    elif between == "nudge":
        builder.user(NUDGE_TEXT)
    elif between == "nudge_and_wakeup":
        builder.wakeup("new board message").user(NUDGE_TEXT)
    elif between == "text_turn":
        builder.agent("Still waiting.")
    elif between != "none":
        raise ValueError(f"unknown between mode: {between}")
    builder.agent(tools=[(tool_name, args)]).tool_result('{"messages": []}')
    return builder


def test_identical_calls_with_wakeup_count_as_recheck_not_retry(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    _call_pair("swarm_wait", {"mentions_only": True}, between="wakeup").write(brain)

    summary = run_report().summary
    [record] = summary["sessions"]

    assert summary["friction"]["retries"] == 0
    assert summary["friction"]["rechecks_after_wakeup"] == 1
    assert record["friction"]["retries"] == 0
    assert record["friction"]["rechecks_after_wakeup"] == 1
    assert record["friction_score"] == 0
    assert summary["retries_by_tool"] == []
    assert [item["key"] for item in summary["rechecks_by_tool"]] == ["swarm_wait"]
    assert summary["rechecks_by_tool"][0]["count"] == 1


def test_identical_calls_with_system_message_row_count_as_recheck(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    _call_pair("read_board", {"since": 1}, between="system").write(brain)

    summary = run_report().summary

    assert summary["friction"]["retries"] == 0
    assert summary["friction"]["rechecks_after_wakeup"] == 1


def test_identical_calls_with_nothing_between_count_as_retry(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    _call_pair("read_file", {"Path": "/repo/app.py"}, between="none").write(brain)

    summary = run_report().summary

    assert summary["friction"]["retries"] == 1
    assert summary["friction"]["rechecks_after_wakeup"] == 0
    assert [item["key"] for item in summary["retries_by_tool"]] == ["read_file"]
    assert summary["rechecks_by_tool"] == []


def test_agent_text_turn_between_identical_calls_is_still_a_retry(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    _call_pair("read_file", {"Path": "/repo/app.py"}, between="text_turn").write(brain)

    summary = run_report().summary

    assert summary["friction"]["retries"] == 1
    assert summary["friction"]["rechecks_after_wakeup"] == 0


def test_message_precedence_between_identical_calls(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    modes = ("user", "wakeup_and_user", "user_and_wakeup", "nudge", "nudge_and_wakeup")
    for idx, mode in enumerate(modes, start=1):
        _call_pair("read_file", {"Path": f"/repo/{mode}.py"}, between=mode).write(
            brain, f"1000000{idx}-0000-0000-0000-000000000000"
        )

    summary = run_report("--include-automated").summary

    assert summary["coverage"]["sessions"] == len(modes)
    assert summary["friction"]["nudges"] == 2
    assert summary["friction"]["retries"] == 0
    assert summary["friction"]["rechecks_after_wakeup"] == 0
    by_id = {record["conv_id"]: record for record in summary["sessions"]}
    assert by_id["10000004-0000-0000-0000-000000000000"]["original_kind"] == "automated"
    assert by_id["10000004-0000-0000-0000-000000000000"]["friction"]["nudges"] == 1
    assert by_id["10000005-0000-0000-0000-000000000000"]["original_kind"] == "automated"
    assert by_id["10000005-0000-0000-0000-000000000000"]["friction"]["nudges"] == 1


def test_board_calls_and_empty_reads_are_outside_polls(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("coordinate swarm")
        .agent(tools=[("manage_task", {"Action": "status", "TaskId": "t1"})])
        .tool_result("running")
        .agent(tools=[("manage_task", {"Action": "list"})])
        .tool_result("t1")
        .agent(tools=[("manage_task", {"Action": "kill", "TaskId": "t1"})])
        .tool_result("killed")
        .agent(tools=[("manage_task", {"Action": "send_input", "TaskId": "t2", "Input": "hi"})])
        .tool_result("sent")
        .agent(tools=[("read_board", {"since": 0})])
        .tool_result('{"messages": []}')
        .agent(tools=[("read_board", {"since": 1})])
        .tool_result('{"messages": [], "last_seq": 1}')
        .agent(tools=[("read_board", {"since": 2})])
        .tool_result('{"messages": [{"seq": 3, "text": "done"}]}')
        .agent(tools=[("read_board", {"since": 3})])
        .tool_result('{"messages": []}', error="board unavailable")
        .agent(tools=[("swarm_wait", {"mentions_only": True})])
        .tool_result("woke")
        .write(brain)
    )

    run = run_report()
    summary = run.summary
    [record] = summary["sessions"]
    sec2 = _section(run.digest, "2. Friction signals")

    assert summary["friction"]["polls"] == 2
    assert summary["friction_rates"]["polls_per_session"] == 2.0
    assert summary["friction"]["board_calls"] == 5
    assert summary["friction"]["board_reads_empty"] == 2
    assert record["friction"]["polls"] == 2
    assert record["friction"]["board_calls"] == 5
    assert record["friction"]["board_reads_empty"] == 2
    assert "| Polling calls (manage_task status/list) | 2 | 2.0 per session |" in sec2
    assert "| Re-checks after wake-up (informational) | 0 |" in sec2
    assert "| Board calls: read_board/swarm_wait (informational) | 5 | 2 empty read_board |" in sec2
