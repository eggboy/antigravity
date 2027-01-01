"""Tests for automated kind, parent chains, exclusion, coverage, brain registry, and scoped snapshots."""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Callable

import conftest
import transcript_builder

NUDGE_TEXT = (
    "You did not call any tools. You should continue calling tools until you've completed your task. "
    "If you have completed your task call the finish tool."
)
FINISH_SUFFIX = "When you are done, call the finish tool with your result."


def _user_session(text: str = "fix the parser", path: str | None = None) -> transcript_builder.TranscriptBuilder:
    builder = transcript_builder.TranscriptBuilder().user(text)
    if path is not None:
        builder.read_file(path)
    return builder.agent("Done.")


def _subagent_session(parent_id: str, brief: str = "do subtask") -> transcript_builder.TranscriptBuilder:
    return (
        transcript_builder.TranscriptBuilder()
        .system_message(f"[Message] sender={parent_id} content={brief}")
        .agent("Subtask done.", input_tokens=300, cache_read_tokens=700)
    )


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


# --------------------------------------------------------------------------------------------------------------------
# Automated kind and nudge turns
# --------------------------------------------------------------------------------------------------------------------
def test_each_automated_marker_alone_classifies_automated(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("run task A")
        .agent(tools=[("finish", {"result": "ok"})])
        .tool_result("finished")
        .write(brain, "a0000001-0000-0000-0000-000000000000")
    )
    (
        transcript_builder.TranscriptBuilder()
        .user("run task B")
        .agent("Still working.")
        .user(NUDGE_TEXT, after=5.0)
        .agent("Done.")
        .write(brain, "a0000002-0000-0000-0000-000000000000")
    )
    (
        transcript_builder.TranscriptBuilder()
        .user(f"migrate module. {FINISH_SUFFIX}")
        .agent("Done.")
        .write(brain, "a0000003-0000-0000-0000-000000000000")
    )
    # Tooling wins over automated.
    (
        transcript_builder.TranscriptBuilder()
        .user(f"Review card for session 1234abcd. {FINISH_SUFFIX}")
        .agent(tools=[("finish", {"result": "{}"})])
        .tool_result("ok")
        .write(brain, "a0000004-0000-0000-0000-000000000000")
    )
    _user_session("interactive human turn").write(brain, "b0000001-0000-0000-0000-000000000000")

    default = run_report().summary
    assert default["coverage"]["sessions"] == 1
    assert default["coverage"]["automated_sessions"] == 3
    assert [record["conv_id"] for record in default["sessions"]] == ["b0000001-0000-0000-0000-000000000000"]

    included = run_report("--include-automated").summary
    assert included["coverage"]["sessions"] == 4
    assert included["coverage"]["automated_sessions"] == 0
    by_id = {record["conv_id"]: record for record in included["sessions"]}
    # Nudge turn is not counted as a user message, correction, or rapid follow-up.
    assert by_id["a0000002-0000-0000-0000-000000000000"]["user_messages"] == 1
    assert by_id["a0000002-0000-0000-0000-000000000000"]["friction"]["corrections"] == 0
    assert by_id["a0000002-0000-0000-0000-000000000000"]["friction"]["rapid_followups"] == 0
    # Tooling session stays excluded even with --include-automated.
    assert "a0000004-0000-0000-0000-000000000000" not in by_id


def test_automated_grandchild_leaves_by_default_and_stays_subagent_when_included(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    root = "c0000001-0000-0000-0000-000000000000"
    child = "c0000002-0000-0000-0000-000000000000"
    grandchild = "c0000003-0000-0000-0000-000000000000"
    (
        transcript_builder.TranscriptBuilder()
        .user(f"headless root. {FINISH_SUFFIX}")
        .agent("Spawning.", input_tokens=400, cache_read_tokens=600)
        .write(brain, root)
    )
    _subagent_session(root, "child").write(brain, child)
    _subagent_session(f"{child}/worker-1", "grandchild").write(brain, grandchild)
    _user_session("normal user").write(brain, "d0000001-0000-0000-0000-000000000000")

    default = run_report().summary
    assert default["coverage"]["sessions"] == 1
    assert default["coverage"]["subagent_sessions"] == 0
    assert default["coverage"]["automated_sessions"] == 1
    assert default["coverage"]["automated_subagent_sessions"] == 2
    assert default["coverage"]["automated_context_tokens"] == 3_000
    default_digest = run_report().digest
    assert "Left out: 1 automated session and 2 subagents below it (3,000 context tokens)." in default_digest

    # Even with --include-subagents alone, automated descendants stay excluded.
    sub_only = run_report("--include-subagents").summary
    assert sub_only["coverage"]["sessions"] == 1
    assert sub_only["coverage"]["automated_sessions"] == 1
    assert sub_only["coverage"]["automated_subagent_sessions"] == 2

    # With --include-automated, root becomes user and child + grandchild stay subagent.
    included = run_report("--include-automated").summary
    assert included["coverage"]["sessions"] == 2
    assert included["coverage"]["subagent_sessions"] == 2
    kinds = {record["conv_id"]: record["kind"] for record in included["sessions"]}
    orig_kinds = {record["conv_id"]: record["original_kind"] for record in included["sessions"]}
    assert kinds[root] == "user"
    assert orig_kinds[root] == "automated"
    assert kinds[child] == "subagent"
    assert orig_kinds[child] == "subagent"
    assert kinds[grandchild] == "subagent"
    assert orig_kinds[grandchild] == "subagent"


def test_finish_outcome_is_completed_and_nudge_outcome_is_unfinished(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    finish_id = "f1000001-0000-0000-0000-000000000000"
    nudge_id = "f1000002-0000-0000-0000-000000000000"
    (
        transcript_builder.TranscriptBuilder()
        .user("task with finish")
        .agent(tools=[("finish", {"result": "done"})])
        .tool_result("finished")
        .write(brain, finish_id)
    )
    (
        transcript_builder.TranscriptBuilder()
        .user("task ending on nudge")
        .agent("Thinking.")
        .user(NUDGE_TEXT)
        .write(brain, nudge_id)
    )

    summary = run_report("--include-automated").summary
    by_id = {record["conv_id"]: record for record in summary["sessions"]}

    assert by_id[finish_id]["outcome"] == "completed (finish tool)"
    assert by_id[nudge_id]["outcome"] == "ended on a harness nudge"
    assert summary["friction"]["unfinished_sessions"] == 1
    assert summary["friction"]["nudges"] == 1
    assert by_id[nudge_id]["friction"]["nudges"] == 1


def test_ask_question_with_error_status_keeps_waiting_outcome(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    ask_id = "f1000003-0000-0000-0000-000000000000"
    (
        transcript_builder.TranscriptBuilder()
        .user("clarify target")
        .agent(tools=[("ask_question", {"Question": "which file?"})], status="ERROR")
        .write(brain, ask_id)
    )

    [record] = run_report().summary["sessions"]
    assert record["outcome"] == "waiting on a question to the user"


# --------------------------------------------------------------------------------------------------------------------
# Exclusion and parent chains (including --workspace and --out-dir)
# --------------------------------------------------------------------------------------------------------------------
def test_exclude_session_removes_descendants_and_out_of_window_parent_child(
    brain: pathlib.Path,
    tmp_path: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    run_script: Callable[..., conftest.Run],
) -> None:
    old_parent = "e0000001-0000-0000-0000-000000000000"
    child_of_old = "e0000002-0000-0000-0000-000000000000"
    grandchild = "e0000003-0000-0000-0000-000000000000"
    kept = "f0000001-0000-0000-0000-000000000000"
    old_start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=45)
    (transcript_builder.TranscriptBuilder(start=old_start).user("old parent").agent("Done.").write(brain, old_parent))
    _subagent_session(old_parent, "child").write(brain, child_of_old)
    _subagent_session(child_of_old, "grandchild").write(brain, grandchild)
    _user_session("kept session").write(brain, kept)

    # Full id and prefix both exclude descendants even though old_parent is outside the 30-day window.
    out = tmp_path / "out"
    by_prefix = run_script(
        "analyze_sessions.py",
        "report",
        "--days",
        "30",
        "--no-snapshot",
        "--exclude-session",
        "e0000001",
        "--out-dir",
        str(out),
    ).summary
    assert [record["conv_id"] for record in by_prefix["sessions"]] == [kept]
    assert by_prefix["coverage"]["excluded_sessions"] == 2

    by_full = run_report("--exclude-session", old_parent).summary
    assert [record["conv_id"] for record in by_full["sessions"]] == [kept]
    assert by_full["coverage"]["excluded_sessions"] == 3

    # --out-dir under <brain>/<uuid>/ infers exclusion of that uuid.
    conv_out = brain / kept / "scratch" / "out"
    inferred = run_script(
        "analyze_sessions.py",
        "report",
        "--days",
        "0",
        "--no-snapshot",
        "--out-dir",
        str(conv_out),
        out_dir=conv_out,
    ).summary
    assert kept not in {record["conv_id"] for record in inferred["sessions"]}
    assert inferred["coverage"]["excluded_sessions"] == 1

    # packets infers exclusion from --out-dir under <brain>/<uuid>/ too.
    conv_packets = brain / kept / "scratch" / "packets"
    run_script(
        "review_cards.py",
        "packets",
        "--days",
        "0",
        "--out-dir",
        str(conv_packets),
        out_dir=conv_packets,
    )
    conv_index = json.loads((conv_packets / "index.json").read_text(encoding="utf-8"))
    assert kept not in {packet["conv_id"] for packet in conv_index["packets"]}

    # packets and status honor --exclude-session.
    packets_dir = tmp_path / "packets"
    run_script(
        "review_cards.py",
        "packets",
        "--days",
        "0",
        "--exclude-session",
        kept[:8],
        "--out-dir",
        str(packets_dir),
    )
    index = json.loads((packets_dir / "index.json").read_text(encoding="utf-8"))
    assert index["packets"] == []
    status_out = run_script("review_cards.py", "status", "--days", "0", "--exclude-session", kept[:8]).stdout
    assert "0 eligible sessions" in status_out


def test_session_subcommand_finds_excluded_and_automated_sessions(
    brain: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    auto_id = "12345678-0000-0000-0000-000000000000"
    (
        transcript_builder.TranscriptBuilder()
        .user(f"automated job. {FINISH_SUFFIX}")
        .agent("All done.")
        .write(brain, auto_id)
    )

    out = run_script("analyze_sessions.py", "session", auto_id[:8], "--exclude-session", auto_id[:8]).stdout
    assert f"# Session {auto_id}" in out


def test_workspace_keeps_grandchild_of_matching_session(
    home: pathlib.Path,
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    repo = home / "alpha"
    (repo / ".git").mkdir(parents=True)
    root = "22220001-0000-0000-0000-000000000000"
    child = "22220002-0000-0000-0000-000000000000"
    grandchild = "22220003-0000-0000-0000-000000000000"
    other = "33330001-0000-0000-0000-000000000000"
    _user_session("work on alpha", str(repo / "app.py")).write(brain, root)
    _subagent_session(root, "child").write(brain, child)
    _subagent_session(child, "grandchild").write(brain, grandchild)
    _user_session("work elsewhere", str(home / "beta" / "b.py")).write(brain, other)

    ids = {record["conv_id"] for record in run_report("--workspace", "alpha").summary["sessions"]}
    assert ids == {root, child, grandchild}


# --------------------------------------------------------------------------------------------------------------------
# Coverage, known brains, and registry CLI
# --------------------------------------------------------------------------------------------------------------------
def test_coverage_rows_warnings_and_duplicate_labels(
    home: pathlib.Path,
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    cli_brain = home / ".gemini" / "antigravity-cli" / "brain"
    backup_brain = home / ".gemini" / "antigravity-backup" / "brain"
    agmod_brain = home / "agmod" / ".gemini" / "antigravity-cli" / "brain"
    empty_brain = home / ".gemini" / "jetski" / "brain"
    empty_brain.mkdir(parents=True)

    # Interactive brain: 1 normal user, 1 single-turn no-tool user, 1 automated, 1 subagent.
    parent = "44440001-0000-0000-0000-000000000000"
    _user_session("with tool", str(home / "repo" / "a.py")).write(brain, parent)
    transcript_builder.TranscriptBuilder().user("Reply OK.").agent("OK.").write(
        brain, "44440002-0000-0000-0000-000000000000"
    )
    transcript_builder.TranscriptBuilder().user(f"auto. {FINISH_SUFFIX}").agent("Done.").write(
        brain, "44440003-0000-0000-0000-000000000000"
    )
    _subagent_session(parent, "worker").write(brain, "44440004-0000-0000-0000-000000000000")

    # Two unscanned brains sharing label 'antigravity-cli', plus discovered backup brain.
    _user_session("cli run").write(cli_brain, "55550001-0000-0000-0000-000000000000")
    _user_session("agmod run").write(agmod_brain, "66660001-0000-0000-0000-000000000000")
    _user_session("backup run").write(backup_brain, "77770001-0000-0000-0000-000000000000")

    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "brains.txt").write_text(f"# comment line\n\n{agmod_brain}\n", encoding="utf-8")

    run = run_report()
    by_path = {row["path"]: row for row in run.summary["coverage"]["brains"]}

    scanned_row = by_path[str(brain.resolve())]
    assert scanned_row["status"] == "scanned"
    assert scanned_row["user_sessions"] == 2
    assert scanned_row["automated_sessions"] == 1
    assert scanned_row["subagent_sessions"] == 1
    assert scanned_row["single_turn_no_tool_sessions"] == 1

    cli_row = by_path[str(cli_brain.resolve())]
    agmod_row = by_path[str(agmod_brain.resolve())]
    backup_row = by_path[str(backup_brain.resolve())]
    missing_row = by_path[str((home / ".gemini" / "antigravity-ide" / "brain").resolve())]
    empty_row = by_path[str(empty_brain.resolve())]

    for row in (cli_row, agmod_row, backup_row):
        assert row["status"] == "not scanned"
        assert row["user_sessions"] is None
        assert row["automated_sessions"] is None
        assert row["subagent_sessions"] is None
        assert row["single_turn_no_tool_sessions"] is None
        assert row["transcripts_changed_in_window"] == 1
        assert row["newest_activity"] is not None

    assert missing_row["status"] == "missing"
    assert missing_row["user_sessions"] is None
    assert empty_row["status"] == "scanned"
    assert empty_row["user_sessions"] == 0

    warnings = run.summary["coverage"]["warnings"]
    assert any("not scanned, 1 transcripts changed in this window (pass --include-cli)" in w for w in warnings)
    assert any("agmod" in w and "not scanned, 1 transcripts changed in this window" in w for w in warnings)
    assert any("antigravity-backup" in w and "not scanned, 1 transcripts changed in this window" in w for w in warnings)
    # Dormant default brains show zeros in the table and emit no warning.
    assert not any("jetski/brain scanned, no sessions in this window" in w for w in warnings)
    for warning in warnings:
        assert warning in run.digest

    # Explicit --brain and --include-cli DO warn when empty, and two scanned antigravity-cli brains keep separate rows.
    empty_explicit = home / "empty-explicit"
    empty_explicit.mkdir()
    explicit_warnings = run_report("--brain", str(empty_explicit)).summary["coverage"]["warnings"]
    assert any("empty-explicit scanned, no sessions in this window" in w for w in explicit_warnings)

    _user_session("agmod run 2").write(agmod_brain, "66660002-0000-0000-0000-000000000000")
    both_cli = run_report("--brain", str(cli_brain), "--brain", str(agmod_brain)).summary
    both_by_path = {row["path"]: row for row in both_cli["coverage"]["brains"]}
    assert both_by_path[str(cli_brain.resolve())]["status"] == "scanned"
    assert both_by_path[str(cli_brain.resolve())]["user_sessions"] == 1
    assert both_by_path[str(agmod_brain.resolve())]["status"] == "scanned"
    assert both_by_path[str(agmod_brain.resolve())]["user_sessions"] == 2


def test_brains_cli_add_list_dedupe_and_reject_non_dir(
    home: pathlib.Path,
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    custom = home / "custom-brain"
    _user_session("custom").write(custom, "88880001-0000-0000-0000-000000000000")
    not_a_dir = home / "missing-brain"

    run_script("analyze_sessions.py", "brains", "add", str(custom))
    run_script("analyze_sessions.py", "brains", "add", str(custom))
    lines = [line for line in (state_dir / "brains.txt").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines == [str(custom.resolve())]

    bad = _run_raw(home, "brains", "add", str(not_a_dir))
    assert bad.returncode != 0

    listed = run_script("analyze_sessions.py", "brains", "list").stdout
    assert "custom-brain" in listed
    assert str(brain.parent.name) in listed


# --------------------------------------------------------------------------------------------------------------------
# Scoped snapshots
# --------------------------------------------------------------------------------------------------------------------
def test_scoped_snapshots_chain_per_scope_and_ignore_schema1(
    home: pathlib.Path,
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    _user_session("default user", str(home / "proj-a" / "a.py")).write(brain, "99990001-0000-0000-0000-000000000000")
    snapshots = state_dir / "snapshots"
    snapshots.mkdir(parents=True)
    legacy = snapshots / "20260101T000000-d0.json"
    legacy_bytes = json.dumps({"generated_at": "2026-01-01T00:00:00+00:00", "coverage": {"sessions": 99}}).encode()
    legacy.write_bytes(legacy_bytes)

    first = run_report(snapshot=True)
    assert "No earlier snapshot" in first.digest
    assert "default" in first.digest
    assert legacy.read_bytes() == legacy_bytes

    # Two runs inside one second create two distinct files and chain deltas.
    second = run_report(snapshot=True)
    assert "Previous snapshot:" in second.digest
    assert re.search(r"^\| sessions \| 1 \| 1 \| 0 \|$", second.digest, flags=re.MULTILINE)
    assert len(list(snapshots.glob("*-d0-*.json"))) == 2

    # Different scope (--workspace, --include-automated, --include-subagents, --brain) does not cross.
    ws_run = run_report("--workspace", "proj-a", snapshot=True)
    auto_run = run_report("--include-automated", snapshot=True)
    sub_run = run_report("--include-subagents", snapshot=True)
    brain_run = run_report("--brain", str(brain), snapshot=True)
    for run in (ws_run, auto_run, sub_run, brain_run):
        assert "No earlier snapshot" in run.digest

    # A new default brain directory created between runs keeps the default scope chain.
    jetski = home / ".gemini" / "jetski" / "brain"
    jetski.mkdir(parents=True)
    _user_session("jetski session").write(jetski, "99990002-0000-0000-0000-000000000000")
    third = run_report(snapshot=True)
    assert "Previous snapshot:" in third.digest
    assert re.search(r"^\| sessions \| 1 \| 2 \| 1 \|$", third.digest, flags=re.MULTILINE)

    # --since, --until, --started-since still skip snapshots.
    count_before = len(list(snapshots.glob("*-d0-*.json")))
    since_run = run_report("--since", "2026-01-01", snapshot=True)
    until_run = run_report("--until", "2027-12-31", snapshot=True)
    started_run = run_report("--started-since", "2026-01-01", snapshot=True)
    for run in (since_run, until_run, started_run):
        assert "Snapshot skipped:" in run.digest
    assert len(list(snapshots.glob("*-d0-*.json"))) == count_before
