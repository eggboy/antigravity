"""Summary ``cost`` block metrics: model mix, autonomous share, idle re-entry, multi-day, and concentration."""

from __future__ import annotations

import datetime
import json
import pathlib
from collections.abc import Callable

import analyze_sessions
import conftest
import transcript_builder

DAY = datetime.datetime(2026, 12, 1, 3, 0, tzinfo=datetime.UTC)  # 11:00 local (+08:00).
LATE = datetime.datetime(2026, 12, 1, 15, 0, tzinfo=datetime.UTC)  # 23:00 local.


def _parse(
    builder: transcript_builder.TranscriptBuilder, tmp_path: pathlib.Path, conv_id: str
) -> analyze_sessions.Session:
    return analyze_sessions.parse_session(builder.write(tmp_path / "brain", conv_id), "antigravity")


def test_model_mix_shares_and_order(tmp_path: pathlib.Path) -> None:
    builder = (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("go")
        .agent(model="gemini-4-carbon-high", input_tokens=100, cache_read_tokens=300, output_tokens=10)
        .agent(model="claude-opus-5-5-high", input_tokens=100, cache_read_tokens=500, output_tokens=30)
        .agent(model=None, input_tokens=0, cache_read_tokens=0, output_tokens=0)
    )

    cost = analyze_sessions.cost_profile([_parse(builder, tmp_path, "a" * 8)])

    assert cost["model_mix"] == [
        {
            "model": "claude-opus-5-5",
            "effort": "high",
            "turns": 1,
            "context_share_pct": 60.0,
            "output_share_pct": 75.0,
            "cache_ratio_pct": 83.3,
        },
        {
            "model": "gemini-4-carbon",
            "effort": "high",
            "turns": 1,
            "context_share_pct": 40.0,
            "output_share_pct": 25.0,
            "cache_ratio_pct": 75.0,
        },
        {
            "model": "(unknown)",
            "effort": "",
            "turns": 1,
            "context_share_pct": 0.0,
            "output_share_pct": 0.0,
            "cache_ratio_pct": None,
        },
    ]
    assert cost["turns_without_model"] == 1


def test_autonomous_share_counts_turns_not_answering_a_human(tmp_path: pathlib.Path) -> None:
    builder = (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("go")
        .agent(input_tokens=100)  # Answers the human.
        .agent(input_tokens=300)  # Keeps going alone.
    )

    assert analyze_sessions.cost_profile([_parse(builder, tmp_path, "a" * 8)])["autonomous_context_share_pct"] == 75.0


def test_idle_reentry_counts_only_turns_after_the_user(tmp_path: pathlib.Path) -> None:
    builder = (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("go")
        .agent(input_tokens=100)
        .user("back after lunch", after=900)
        .agent(input_tokens=250_000, after=2)  # Re-entry: cache likely cold, large context.
        .agent(tools=[("run_command", {"CommandLine": "make build"})], input_tokens=50)
        .tool_result("Command exited with code 0.", after=600)
        .agent(input_tokens=600, after=1)  # Long tool wait, not the user's doing.
    )

    cost = analyze_sessions.cost_profile([_parse(builder, tmp_path, "a" * 8)])

    assert (cost["idle_reentry_turns"], cost["idle_reentry_large_turns"], cost["idle_wait_turns"]) == (1, 1, 1)
    assert cost["idle_reentry_uncached_pct"] == round(100 * 250_000 / 250_750, 1)
    assert cost["evidence"]["idle_reentry"] == ["aaaaaaaa"]


def test_multi_day_sessions(tmp_path: pathlib.Path) -> None:
    crosses_midnight = transcript_builder.TranscriptBuilder(start=LATE).user("go").agent().agent(after=2 * 3600)
    long_gap = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent().user("again", after=5 * 3600).agent()
    short = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent().agent(after=60)
    sessions = [
        _parse(crosses_midnight, tmp_path, "m" * 8),
        _parse(long_gap, tmp_path, "g" * 8),
        _parse(short, tmp_path, "s" * 8),
    ]

    cost = analyze_sessions.cost_profile(sessions)

    assert cost["multi_day_sessions"] == 2
    assert set(cost["evidence"]["multi_day"]) == {"mmmmmmmm", "gggggggg"}


def test_concentration_and_subagent_share(tmp_path: pathlib.Path) -> None:
    big = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(input_tokens=600)
    mid = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(input_tokens=200)
    small = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(input_tokens=100)
    worker = (
        transcript_builder.TranscriptBuilder(start=DAY)
        .system_message("[Message] from sender=bbbbbbbb-0000 content=help")
        .agent(input_tokens=100)
    )
    sessions = [
        _parse(big, tmp_path, "b" * 8),
        _parse(mid, tmp_path, "c" * 8),
        _parse(small, tmp_path, "d" * 8),
        _parse(worker, tmp_path, "w" * 8),
    ]

    cost = analyze_sessions.cost_profile(sessions)

    assert cost["top2_context_share_pct"] == 80.0
    assert cost["evidence"]["top2"] == ["bbbbbbbb", "cccccccc"]
    assert cost["subagent_context_share_pct"] == 10.0


def test_routine_top_effort_needs_cards(tmp_path: pathlib.Path) -> None:
    chat_top = (
        transcript_builder.TranscriptBuilder(start=DAY).user("hi").agent(model="gemini-4-neon-xhigh", input_tokens=300)
    )
    build_top = (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("build")
        .agent(model="gemini-4-neon-xhigh", input_tokens=500)
    )
    chat_low = (
        transcript_builder.TranscriptBuilder(start=DAY).user("hi").agent(model="gemini-4-carbon-high", input_tokens=200)
    )
    sessions = [
        _parse(chat_top, tmp_path, "1" * 8),
        _parse(build_top, tmp_path, "2" * 8),
        _parse(chat_low, tmp_path, "3" * 8),
    ]
    cards = {
        "1" * 8: transcript_builder.make_card("1" * 8, "chat"),
        "2" * 8: transcript_builder.make_card("2" * 8, "build"),
        "3" * 8: transcript_builder.make_card("3" * 8, "chat"),
    }

    assert analyze_sessions.cost_profile(sessions)["routine_top_effort_share_pct"] is None
    with_cards = analyze_sessions.cost_profile(sessions, cards)
    assert with_cards["routine_top_effort_share_pct"] == 30.0
    assert with_cards["evidence"]["routine_top_effort"] == ["11111111"]


def test_report_writes_cost_block_and_reads_cached_cards(
    brain: pathlib.Path, state_dir: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    conv_id = "44444444-4444-4444-4444-444444444444"
    (
        transcript_builder.TranscriptBuilder()
        .user("restart the server")
        .agent(model="gemini-4-neon-xhigh", input_tokens=500)
        .write(brain, conv_id)
    )
    cards = state_dir / "cards"
    cards.mkdir(parents=True)
    card_payload = {"card": transcript_builder.make_card(conv_id, "operate")}
    (cards / f"{conv_id}.json").write_text(json.dumps(card_payload), encoding="utf-8")

    cost = run_report().summary["cost"]

    assert cost["model_mix"][0]["model"] == "gemini-4-neon"
    assert cost["routine_top_effort_share_pct"] == 100.0
    assert set(analyze_sessions.TRACKED_METRICS) >= {
        "idle_reentry_uncached_pct",
        "multi_day_sessions",
        "top2_context_share_pct",
    }
