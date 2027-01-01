"""Baseline tests for the improve-agy scripts: isolation, parsing and digest structure.

Covers fake-home isolation, empty and basic session parsing, subagent separation, digest headings,
snapshot deltas, the action ledger, and review packet generation.
"""

from __future__ import annotations

import json
import pathlib
import re
from collections.abc import Callable

import analyze_sessions
import conftest
import transcript_builder

CONV_ID = "11111111-1111-1111-1111-111111111111"
DIGEST_HEADINGS: tuple[str, ...] = (
    "1. At a glance",
    "2. Friction signals",
    "3. Evidence by cause",
    "4. Correction excerpts (user turns that read as corrections)",
    "5. Highest-friction sessions (deep-dive candidates)",
    "6. Context and cost pressure",
    "7. Where the work happens (for placing rules)",
    "8. Judged evidence (review cards)",
    "9. Since last run",
    "10. Action items recorded by previous runs",
)


def _basic_session() -> transcript_builder.TranscriptBuilder:
    """Build one user session with a read, a failing test run, a passing command, and a correction."""
    return (
        transcript_builder.TranscriptBuilder()
        .user("fix the failing test in the parser")
        .read_file("/Users/fixture/proj/src/parser.py")
        .command("pytest -q", exit_code=1, output="1 failed")
        .command("ls src", output="parser.py")
        .agent("Fixed the test.")
        .user("no, that's wrong. revert it")
        .agent("Reverted.", input_tokens=200, cache_read_tokens=1_500)
    )


def _subagent_session(parent: str) -> transcript_builder.TranscriptBuilder:
    """Build a worker conversation opened by a system message from its parent with no human turn."""
    return (
        transcript_builder.TranscriptBuilder()
        .system_message(f"[Message] from sender={parent} content=summarise the parser module")
        .agent("Summary written.")
    )


def test_empty_brain_writes_digest_and_summary(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    run = run_report()

    assert run.summary["coverage"]["sessions"] == 0
    assert run.digest.startswith("# improve-agy evidence digest")
    assert "(n/a)" in run.digest
    assert "(None)" not in run.digest
    assert "None%" not in run.digest
    assert "Overall cache ratio n/a · autonomous context n/a" in run.digest
    assert "top-2 sessions n/a of context" in run.digest


def test_section_1_cache_hit_formats_integer_percent(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _basic_session().write(brain, CONV_ID)

    digest = run_report().digest
    section_1 = digest.split("\n## 1. ", 1)[1].split("\n## 2. ", 1)[0]

    assert "4,200 / 500 / 1,500 (26%)" in section_1
    assert "(26.3)" not in section_1
    assert "(None)" not in section_1


def test_digest_headings_are_stable(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    _basic_session().write(brain, CONV_ID)

    headings = tuple(re.findall(r"^## (.+)$", run_report().digest, flags=re.MULTILINE))

    assert headings == DIGEST_HEADINGS


def test_basic_session_is_parsed(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    _basic_session().write(brain, CONV_ID)

    summary = run_report().summary

    assert summary["coverage"]["sessions"] == 1
    totals = summary["totals"]
    assert (totals["user_messages"], totals["agent_turns"], totals["tool_calls"], totals["commands"]) == (2, 5, 3, 2)
    assert (totals["input_tokens"], totals["cache_read_tokens"], totals["output_tokens"]) == (4_200, 1_500, 500)
    assert summary["friction"]["failed_commands"] == 1
    assert summary["friction"]["corrections"] == 1
    assert summary["commands"] == {"pytest": 1, "ls": 1}
    [record] = summary["sessions"]
    assert (record["conv_id"], record["kind"]) == (CONV_ID, "user")
    assert record["title"] == "fix the failing test in the parser"


def test_subagents_are_counted_apart_unless_included(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _basic_session().write(brain, CONV_ID)
    _subagent_session(CONV_ID).write(brain)

    default = run_report().summary["coverage"]
    included = run_report("--include-subagents").summary["coverage"]

    assert (default["sessions"], default["subagent_sessions"]) == (1, 1)
    assert included["sessions"] == 2


def test_own_labelling_sessions_are_skipped(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    transcript_builder.TranscriptBuilder().user("Review card for session 1234abcd").agent("{}").write(brain)

    assert run_report().summary["coverage"]["sessions"] == 0


def test_snapshot_goes_to_fake_home_and_yields_deltas(
    brain: pathlib.Path, state_dir: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _basic_session().write(brain, CONV_ID)
    snapshots = state_dir / "snapshots"
    snapshots.mkdir(parents=True)
    previous = {
        "generated_at": "2026-01-01T00:00:00+00:00",
        "snapshot_schema": analyze_sessions.SNAPSHOT_SCHEMA,
        "coverage": {"sessions": 5},
    }
    suffix = analyze_sessions.snapshot_suffix(0)
    (snapshots / f"20260101T000000-{suffix}").write_text(json.dumps(previous), encoding="utf-8")

    digest = run_report(snapshot=True).digest

    assert len(list(snapshots.glob(f"*-{suffix}"))) == 2
    assert "Previous snapshot: 2026-01-01T00:00:00+00:00" in digest
    assert re.search(r"^\| sessions \| 5 \| 1 \| -4 \|$", digest, flags=re.MULTILINE)


def test_action_ledger_stays_in_fake_home(state_dir: pathlib.Path, run_script: Callable[..., conftest.Run]) -> None:
    run_script("analyze_sessions.py", "actions", "add", "Rule: ls before read_file")

    ledger = state_dir / "actions.md"
    assert "Rule: ls before read_file" in ledger.read_text(encoding="utf-8")
    assert "Rule: ls before read_file" in run_script("analyze_sessions.py", "actions", "list").stdout


def test_review_packets_are_written(
    brain: pathlib.Path, tmp_path: pathlib.Path, run_script: Callable[..., conftest.Run]
) -> None:
    _basic_session().write(brain, CONV_ID)
    packets = tmp_path / "packets"

    run_script("review_cards.py", "packets", "--days", "0", "--out-dir", str(packets))

    index = json.loads((packets / "index.json").read_text(encoding="utf-8"))
    assert [packet["conv_id"] for packet in index["packets"]] == [CONV_ID]
    packet = next(packets.glob("*.md"))
    assert "fix the failing test in the parser" in packet.read_text(encoding="utf-8")
