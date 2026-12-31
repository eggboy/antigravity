"""Per-turn usage with model and effort (``Session.turns``) and per-session ``models`` in summary.json."""

from __future__ import annotations

import pathlib
from collections.abc import Callable

import pytest

import analyze_sessions
import conftest
import transcript_builder


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("claude-opus-5-5-high", ("claude-opus-5-5", "high")),
        ("gemini-4-neon-xhigh", ("gemini-4-neon", "xhigh")),
        ("gemini-4-carbon-minimal", ("gemini-4-carbon", "minimal")),
        ("gemini-4-flash", ("gemini-4-flash", "")),
        ("", ("", "")),
        (None, ("", "")),
    ],
)
def test_split_model(raw: str | None, expected: tuple[str, str]) -> None:
    assert analyze_sessions.split_model(raw) == expected


def _parse(builder: transcript_builder.TranscriptBuilder, tmp_path: pathlib.Path) -> analyze_sessions.Session:
    return analyze_sessions.parse_session(builder.write(tmp_path / "brain"), "antigravity")


def test_turns_record_model_tokens_gap_and_initiator(tmp_path: pathlib.Path) -> None:
    builder = (
        transcript_builder.TranscriptBuilder()
        .user("build it")
        .agent(model="claude-opus-5-5-high", input_tokens=900, cache_read_tokens=100, output_tokens=50, after=3)
        .agent(model="claude-opus-5-5-high", input_tokens=50, cache_read_tokens=1_000, output_tokens=20, after=10)
        .user("now the docs", after=400)
        .agent(model="gemini-4-neon-xhigh", input_tokens=1_200, output_tokens=80, after=4)
    )

    turns = _parse(builder, tmp_path).turns

    assert [(turn.model, turn.effort) for turn in turns] == [
        ("claude-opus-5-5", "high"),
        ("claude-opus-5-5", "high"),
        ("gemini-4-neon", "xhigh"),
    ]
    assert [(turn.input_tokens, turn.cache_read_tokens, turn.output_tokens) for turn in turns] == [
        (900, 100, 50),
        (50, 1_000, 20),
        (1_200, 0, 80),
    ]
    assert [turn.gap_seconds for turn in turns] == [None, 10.0, 404.0]
    assert [turn.after_user for turn in turns] == [True, False, True]
    assert [turn.step for turn in turns] == [1, 2, 4]
    assert analyze_sessions.TurnUsage(None, "m", "high", 1, 2, 3, None, True).step == 0


def test_wakeup_turn_is_not_after_user(tmp_path: pathlib.Path) -> None:
    builder = transcript_builder.TranscriptBuilder().user("start the job").agent().wakeup(after=30).agent()

    turns = _parse(builder, tmp_path).turns

    assert [turn.after_user for turn in turns] == [True, False]


def test_missing_model_still_parses(tmp_path: pathlib.Path) -> None:
    session = _parse(transcript_builder.TranscriptBuilder().user("hi").agent("Hello.", model=None), tmp_path)

    [turn] = session.turns
    assert (turn.model, turn.effort, turn.label) == ("", "", "")
    assert session.agent_turns == 1


def test_one_turn_record_per_agent_turn(tmp_path: pathlib.Path) -> None:
    builder = (
        transcript_builder.TranscriptBuilder()
        .user("go")
        .agent(input_tokens=0, output_tokens=0)
        .command("ls")
        .agent("Done.")
    )

    session = _parse(builder, tmp_path)

    assert len(session.turns) == session.agent_turns == 3


def test_summary_records_models_per_session(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("go")
        .agent(model="gemini-4-carbon-high")
        .agent(model="gemini-4-carbon-high")
        .agent(model="claude-opus-5-5-high")
        .agent(model="gemini-4-flash")
        .agent(model=None)
        .write(brain)
    )

    [record] = run_report().summary["sessions"]

    assert record["models"] == {"gemini-4-carbon/high": 2, "claude-opus-5-5/high": 1, "gemini-4-flash": 1}
