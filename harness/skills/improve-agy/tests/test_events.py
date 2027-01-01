"""Tests for the ``events`` subcommand and ``roles[]`` breakdown in ``summary.json`` and digest section 1."""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import subprocess
import sys
from collections.abc import Callable

import conftest
import pytest
import transcript_builder

NUDGE_TEXT = (
    "You did not call any tools. You should continue calling tools until you've completed your task. "
    "If you have completed your task call the finish tool."
)
FINISH_SUFFIX = "When you are done, call the finish tool with your result."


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


def _events_json(run_script: Callable[..., conftest.Run], *args: str) -> dict[str, object]:
    out = run_script("analyze_sessions.py", "events", "--days", "0", "--json", *args).stdout
    return json.loads(out)


def test_events_selectors_case_insensitive_and_blocks(
    brain: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    t0 = datetime.datetime(2026, 12, 23, 2, 0, tzinfo=datetime.UTC)  # +08: 2026-12-23 10:00 (Wed, week 2026-12-21)
    builder = transcript_builder.TranscriptBuilder(start=t0).user("edit files")
    builder.agent(tools=[("read_file", {"Path": "/repo/agents/swe.md"})], model="gemini-4-carbon-high").tool_result(
        "After a rejected `edit_file` call or a formatter run, re-read target lines."
    )
    builder.agent(
        tools=[("edit_file", {"Path": "/repo/app.py", "Target": "a", "Replacement": "b"})],
        model="gemini-4-carbon-high",
    ).tool_result("", error="x" * 400 + " target content not found in file")
    builder.agent(
        tools=[("read_file", {"Path": "/repo/app.py"})],
        model="gemini-4-carbon-high",
    ).tool_result("ok")
    builder.command("pytest -q", exit_code=1, output="AssertionError: boom")
    builder.write(brain, "11111111-0000-0000-0000-000000000001")

    # --arg unquoted matching + --output case-insensitive + 200-char excerpt cap.
    read_data = _events_json(
        run_script,
        "--tool",
        "^read_file$",
        "--arg",
        r"Path=agents/swe\.md$",
        "--output",
        "REJECTED .EDIT_FILE. CALL",
        "--context",
        "1",
    )
    assert read_data["totals"]["events"] == 1
    assert read_data["totals"]["base_calls"] == 1
    assert read_data["totals"]["first_date"] == "2026-12-23"
    assert list(read_data["by_week"]) == ["2026-12-21"]
    assert "query" in read_data
    assert "before" in read_data
    assert read_data["after"]  # --output is an outcome selector
    [sample] = read_data["samples"]
    assert len(sample["call"]) <= 200
    assert len(sample["result"]) <= 200
    assert len(sample["context"]) >= 1
    assert all(len(entry) <= 200 for entry in sample["context"])

    # --error searches the FULL untruncated error string (beyond char 300).
    err_data = _events_json(run_script, "--tool", "^edit_file$", "--error", "target content not found")
    assert err_data["totals"]["events"] == 1
    assert err_data["totals"]["base_calls"] == 1
    assert err_data["after"]["read the target"]["events"] == 1
    assert err_data["before"]["never read"]["events"] == 1

    # --command + --failed matches failed shell call.
    cmd_data = _events_json(run_script, "--command", "^pytest$", "--failed")
    assert cmd_data["totals"]["events"] == 1
    assert cmd_data["totals"]["base_calls"] == 1

    # Zero events exits 0 and prints '0 events' in text mode.
    zero_text = run_script("analyze_sessions.py", "events", "--days", "0", "--tool", "^nonexistent$").stdout
    assert "0 events" in zero_text

    # Invalid regex and --arg without '=' and missing selector are argparse errors (exit 2).
    assert _run_raw(brain.parents[2], "events", "--tool", "[unclosed").returncode == 2
    assert _run_raw(brain.parents[2], "events", "--arg", "PathWithoutEquals").returncode == 2
    assert _run_raw(brain.parents[2], "events").returncode == 2


def test_events_before_classes_and_formatter_write_vs_check_mode(
    brain: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    builder = transcript_builder.TranscriptBuilder().user("test before classes")
    # 1. never read
    builder.agent(tools=[("edit_file", {"Path": "/r/never.py", "Target": "a", "Replacement": "b"})]).tool_result(
        "", error="target content not found"
    )
    # 2. own write, no read (successful write_file, then failing edit_file)
    builder.agent(tools=[("write_file", {"Path": "/r/own.py", "Content": "x"})]).tool_result("ok")
    builder.agent(tools=[("edit_file", {"Path": "/r/own.py", "Target": "a", "Replacement": "b"})]).tool_result(
        "", error="target content not found"
    )
    # 3. fresh read with check-mode formatter and failed earlier edit in between
    builder.read_file("/r/fresh.py")
    builder.command("ruff format --check /r/fresh.py")
    builder.command("ruff check /r/fresh.py")
    builder.command("black --check /r/fresh.py")
    builder.command("prettier --check /r/fresh.py")
    builder.command("cargo fmt -- --check")
    builder.command("terraform fmt -check")
    builder.command("dotnet format --verify-no-changes")
    builder.command("eslint /r/fresh.py")
    builder.command("gofmt -d /r/fresh.py")
    builder.agent(tools=[("edit_file", {"Path": "/r/fresh.py", "Target": "x", "Replacement": "y"})]).tool_result(
        "", error="failed edit"
    )
    builder.agent(tools=[("edit_file", {"Path": "/r/fresh.py", "Target": "a", "Replacement": "b"})]).tool_result(
        "", error="target content not found"
    )
    # 4. own edit since read
    builder.read_file("/r/edited.py")
    builder.agent(tools=[("edit_file", {"Path": "/r/edited.py", "Target": "a", "Replacement": "b"})]).tool_result("ok")
    builder.agent(tools=[("edit_file", {"Path": "/r/edited.py", "Target": "c", "Replacement": "d"})]).tool_result(
        "", error="target content not found"
    )
    # 5. formatter since read (write mode)
    builder.read_file("/r/fmt.py")
    builder.command("uv run ruff format /r/fmt.py")
    builder.agent(tools=[("edit_file", {"Path": "/r/fmt.py", "Target": "a", "Replacement": "b"})]).tool_result(
        "", error="target content not found"
    )
    # 6. compaction since read
    builder.read_file("/r/cmp.py")
    builder.checkpoint()
    builder.agent(tools=[("edit_file", {"Path": "/r/cmp.py", "Target": "a", "Replacement": "b"})]).tool_result(
        "", error="target content not found"
    )
    builder.write(brain, "22222222-0000-0000-0000-000000000001")

    data = _events_json(run_script, "--tool", "^edit_file$", "--error", "target content not found")
    before = data["before"]
    assert before["never read"]["events"] == 1
    assert before["own write, no read"]["events"] == 1
    assert before["fresh read"]["events"] == 1
    assert before["own edit since read"]["events"] == 1
    assert before["formatter since read"]["events"] == 1
    assert before["compaction since read"]["events"] == 1


@pytest.mark.parametrize(
    ("command", "expected_formatter"),
    [
        ("ruff format .", True),
        ("ruff format --check .", False),
        ("ruff format --diff .", False),
        ("ruff check --fix .", True),
        ("ruff check .", False),
        ("black .", True),
        ("black --diff .", False),
        ("prettier --write .", True),
        ("prettier -w .", True),
        ("prettier --check .", False),
        ("gofmt -w .", True),
        ("gofmt -l .", False),
        ("go fmt ./...", True),
        ("cargo fmt", True),
        ("cargo fmt --check", False),
        ("terraform fmt", True),
        ("terraform fmt -diff", False),
        ("dotnet format", True),
        ("dotnet format --verify-no-changes", False),
        ("eslint --fix src", True),
        ("eslint src", False),
        ("mvn spotless:apply", True),
        ("./gradlew spotlessApply", True),
        ("ruff format src && echo --check", True),
    ],
)
def test_formatter_command_classification(command: str, expected_formatter: bool) -> None:
    import session_events

    assert session_events.is_formatter_command(command) is expected_formatter


def test_events_after_parallel_batch_and_evaluation_order(
    brain: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    t_old = datetime.datetime(2026, 12, 1, 1, 0, tzinfo=datetime.UTC)
    t_new = datetime.datetime(2026, 12, 20, 1, 0, tzinfo=datetime.UTC)
    builder = transcript_builder.TranscriptBuilder(start=t_old).user("parallel batch")
    builder.agent(
        tools=[
            ("edit_file", {"Path": "/r/a.py", "Target": "a", "Replacement": "b"}),
            ("edit_file", {"Path": "/r/b.py", "Target": "c", "Replacement": "d"}),
        ]
    ).tool_result("", error="fail a").tool_result("", error="fail b")
    # Next step reads /r/a.py and runs pytest -> for a.py, 'read the target' beats 'other call'.
    # Sibling edit_file(/r/b.py) must not affect a.py's after class.
    builder.agent(
        tools=[
            ("run_command", {"CommandLine": "pytest -q"}),
            ("read_file", {"Path": "/r/a.py"}),
        ]
    ).tool_result("ok").tool_result("content")
    # Earlier read of /r/c.py before --event-since, then failing edit after --event-since.
    builder.read_file("/r/c.py")
    builder._clock = t_new
    builder.agent(tools=[("edit_file", {"Path": "/r/c.py", "Target": "x", "Replacement": "y"})]).tool_result(
        "", error="fail c"
    )
    builder.user("stop now")
    builder.agent(tools=[("edit_file", {"Path": "/r/c.py", "Target": "x", "Replacement": "y"})]).tool_result("ok")
    builder.write(brain, "33333333-0000-0000-0000-000000000001")

    full = _events_json(run_script, "--tool", "^edit_file$", "--failed")
    assert full["after"]["read the target"]["events"] == 1
    assert full["after"]["other call"]["events"] == 1
    assert full["after"]["none"]["events"] == 1

    # With --event-since, /r/c.py STILL classifies as 'fresh read' (earlier read before cutoff is preserved).
    sliced = _events_json(run_script, "--tool", "^edit_file$", "--failed", "--event-since", "2026-12-15")
    assert sliced["totals"]["events"] == 1
    assert sliced["before"]["fresh read"]["events"] == 1


def test_events_repeat_reconciles_with_digest_and_between_precedence(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    run_script: Callable[..., conftest.Run],
) -> None:
    builder = transcript_builder.TranscriptBuilder().user("poll test")
    builder.agent(tools=[("read_board", {"since": 0})]).tool_result('{"messages": []}')
    builder.agent(tools=[("read_board", {"since": 0})]).tool_result('{"messages": []}')  # nothing -> retry
    builder.wakeup("new board message")
    builder.agent(tools=[("read_board", {"since": 0})]).tool_result('{"messages": []}')  # system -> recheck
    builder.wakeup("another wake")
    builder.user("check again")
    builder.agent(tools=[("read_board", {"since": 0})]).tool_result('{"messages": []}')  # user wins
    builder.write(brain, "44444444-0000-0000-0000-000000000001")

    # Automated session with nudge between identical calls.
    auto = transcript_builder.TranscriptBuilder().user(f"auto task. {FINISH_SUFFIX}")
    auto.agent(tools=[("read_file", {"Path": "/r/x.py"})]).tool_result("ok")
    auto.wakeup("wake")
    auto.user(NUDGE_TEXT)
    auto.agent(tools=[("read_file", {"Path": "/r/x.py"})]).tool_result("ok")
    auto.write(brain, "44444444-0000-0000-0000-000000000002")

    digest_summary = run_report().summary
    rep_user = _events_json(run_script, "--repeat", "--kind", "user")
    assert rep_user["between"]["nothing"]["events"] == digest_summary["friction"]["retries"] == 1
    assert rep_user["between"]["system message"]["events"] == digest_summary["friction"]["rechecks_after_wakeup"] == 1
    assert rep_user["between"]["user turn"]["events"] == 1
    assert len(rep_user["between"]["system message"]["prefixes"]) == 1

    # --kind automated implies --include-automated.
    rep_auto = _events_json(run_script, "--repeat", "--kind", "automated")
    assert rep_auto["totals"]["events"] == 1
    assert rep_auto["between"]["harness nudge"]["events"] == 1


def test_roles_from_brief_parent_swarm_invoke_subagent_and_roles_table(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    run_script: Callable[..., conftest.Run],
) -> None:
    parent = "55550000-0000-0000-0000-000000000000"
    brief_worker = "55550001-0000-0000-0000-000000000000"
    parent_swarm_worker = "55550002-0000-0000-0000-000000000000"
    invoke_worker = "55550003-0000-0000-0000-000000000000"
    body_mention_worker = "55550004-0000-0000-0000-000000000000"

    (
        transcript_builder.TranscriptBuilder()
        .user("coordinate work")
        .agent(
            tools=[("swarm", {"action": "add", "name": "swe-api", "brief": "work"})],
            input_tokens=1_000,
            cache_read_tokens=2_000,
        )
        .tool_result(f'{{"status":"added","name":"swe-api","conversation_id":"{parent_swarm_worker}"}}')
        .agent(
            tools=[("invoke_subagent", {"TypeName": "Rubber-Duck", "Role": "critic-1", "Prompt": "review"})],
            input_tokens=500,
            cache_read_tokens=500,
        )
        .tool_result(f'Created the following subagent: {{ "conversationId": "{invoke_worker}", "status": "running" }}')
        .write(brain, parent)
    )
    (
        transcript_builder.TranscriptBuilder()
        .system_message(
            f"[Message] sender={parent} content=You have just started. "
            "Your assignment (recorded on the board as #3 for @swe-licence): check licences"
        )
        .agent("Done.", input_tokens=200, cache_read_tokens=800)
        .write(brain, brief_worker)
    )
    (
        transcript_builder.TranscriptBuilder()
        .system_message(f"[Message] sender={parent} content=do api work")
        .agent("Done.", input_tokens=300, cache_read_tokens=700)
        .write(brain, parent_swarm_worker)
    )
    (
        transcript_builder.TranscriptBuilder()
        .system_message(f"[Message] sender={parent} content=review this diff")
        .agent("Looks good.", input_tokens=400, cache_read_tokens=600)
        .write(brain, invoke_worker)
    )
    # Contains 'for @fake' outside the header -> must stay role/worker 'subagent'.
    (
        transcript_builder.TranscriptBuilder()
        .system_message(f"[Message] sender={parent} content=General task.\nPlease watch for @fake mentions.")
        .agent("Done.", input_tokens=100, cache_read_tokens=100)
        .write(brain, body_mention_worker)
    )

    run = run_report()
    summary = run.summary
    by_id = {record["conv_id"]: record for record in summary["sessions"]}
    assert (by_id[parent]["role"], by_id[parent]["worker"]) == ("main", "main")
    assert (by_id[brief_worker]["role"], by_id[brief_worker]["worker"]) == ("swe", "swe-licence")
    assert (by_id[parent_swarm_worker]["role"], by_id[parent_swarm_worker]["worker"]) == ("swe", "swe-api")
    assert (by_id[invoke_worker]["role"], by_id[invoke_worker]["worker"]) == ("rubber-duck", "critic-1")
    assert (by_id[body_mention_worker]["role"], by_id[body_mention_worker]["worker"]) == ("subagent", "subagent")

    roles = {row["role"]: row for row in summary["roles"]}
    assert roles["swe"]["sessions"] == 2
    assert roles["swe"]["agent_turns"] == 2
    assert roles["swe"]["context_tokens"] == 2_000
    assert roles["swe"]["uncached_tokens"] == 500
    assert roles["swe"]["context_tokens_per_turn"] == 1_000
    assert roles["swe"]["break_even_factor"] == pytest.approx(2 / 1_000)

    total_sessions = sum(row["sessions"] for row in summary["roles"])
    total_turns = sum(row["agent_turns"] for row in summary["roles"])
    total_ctx = sum(row["context_tokens"] for row in summary["roles"])
    total_uncached = sum(row["uncached_tokens"] for row in summary["roles"])
    assert total_sessions == len(summary["sessions"])
    assert total_turns == sum(record["agent_turns"] for record in summary["sessions"])
    assert total_ctx == sum(record["input_tokens"] + record["cache_read_tokens"] for record in summary["sessions"])
    assert total_uncached == sum(record["input_tokens"] for record in summary["sessions"])

    # Digest section 1 includes the roles table.
    sec1 = run.digest.split("\n## 1. ", 1)[1].split("\n## 2. ", 1)[0]
    assert "| Role |" in sec1
    assert "| swe |" in sec1
    assert "| rubber-duck |" in sec1

    # events --tool reports by_role with the exact same role names.
    ev = _events_json(run_script, "--tool", "^swarm$")
    assert "main" in ev["by_role"]


def test_events_text_output_by_model_rate_pct_and_limit_spread(
    brain: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    t0 = datetime.datetime(2026, 12, 23, 2, 0, tzinfo=datetime.UTC)
    for idx, model in enumerate(("gemini-4-carbon-high", "claude-opus-5-5-high", "gemini-4-carbon-high"), start=1):
        builder = transcript_builder.TranscriptBuilder(start=t0).user(f"session {idx}")
        builder.agent(tools=[("read_file", {"Path": f"/r/f{idx}.py"})], model=model).tool_result("ok")
        builder.agent(tools=[("read_file", {"Path": f"/r/f{idx}.py"})], model=model).tool_result("ok")
        builder.agent(tools=[("read_file", {"Path": f"/r/other{idx}.py"})], model=model).tool_result("ok")
        builder.write(brain, f"7777000{idx}-0000-0000-0000-000000000000")

    # JSON checks: by_model, rate_pct, and --limit spread across sessions.
    data = _events_json(run_script, "--tool", "^read_file$", "--repeat", "--limit", "2")
    assert data["totals"]["events"] == 3
    assert data["totals"]["base_calls"] == 9
    assert data["totals"]["rate_pct"] == 33.3
    assert data["by_model"]["gemini-4-carbon/high"]["events"] == 2
    assert data["by_model"]["gemini-4-carbon/high"]["base_calls"] == 6
    assert data["by_model"]["gemini-4-carbon/high"]["rate_pct"] == 33.3
    assert data["by_model"]["claude-opus-5-5/high"]["events"] == 1
    assert data["by_model"]["claude-opus-5-5/high"]["base_calls"] == 3
    assert len(data["samples"]) == 2
    assert len({sample["conv_id"] for sample in data["samples"]}) == 2

    # Text mode includes totals line, all tables, Between, Before, After, sample line, and context.
    text = run_script(
        "analyze_sessions.py",
        "events",
        "--days",
        "0",
        "--tool",
        "^read_file$",
        "--repeat",
        "--context",
        "1",
        "--limit",
        "1",
    ).stdout
    assert "3 events / 9 base calls (33.3%)" in text
    for heading in (
        "### By kind",
        "### By role",
        "### By model",
        "### By week (Monday)",
        "### Between",
        "### Before",
        "### After",
        "### Samples",
    ):
        assert heading in text
    assert "  - call: read_file" in text
    assert "  - ctx: " in text


def test_events_drops_heavy_fields_and_unused_timelines(brain: pathlib.Path) -> None:
    import analyze_sessions
    import session_events

    transcript = (
        transcript_builder.TranscriptBuilder()
        .user("heavy fields")
        .agent(tools=[("read_file", {"Path": "/r/big.py"})])
        .tool_result("x" * 2000)
        .write(brain, "88880001-0000-0000-0000-000000000000")
    )
    session = analyze_sessions.parse_session(transcript, "antigravity")
    records, timeline = session_events._stream_session_events(session)
    assert timeline
    slim_base = session_events._slim_base(records[0])
    slim_event = session_events._slim_event(records[0])
    for heavy_key in ("content", "full_error", "args", "command", "sig", "output_tail"):
        assert heavy_key not in slim_base
        assert heavy_key not in slim_event
    assert set(slim_base) == {"kind", "role", "model", "ts"}
