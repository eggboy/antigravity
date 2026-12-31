"""Cost levers L1-L7 (trigger, guardrail, rank) and the digest's "Cost levers" subsection."""

from __future__ import annotations

import datetime
import json
import pathlib
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import analyze_sessions
import conftest
import transcript_builder

DAY = datetime.datetime(2026, 12, 1, 3, 0, tzinfo=datetime.UTC)
LATE = datetime.datetime(2026, 12, 1, 15, 0, tzinfo=datetime.UTC)  # 23:00 local (+08:00).
OVERLAP_NOTE = "proposable levers overlap on some turns; shares are not additive"


def _parse(
    builder: transcript_builder.TranscriptBuilder, tmp_path: pathlib.Path, conv_id: str
) -> analyze_sessions.Session:
    return analyze_sessions.parse_session(builder.write(tmp_path / "brain", conv_id), "antigravity")


def _levers(
    sessions: Sequence[analyze_sessions.Session],
    cards: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    return {lever["id"]: lever for lever in analyze_sessions.cost_profile(sessions, cards)["levers"]}


def _worker_card(conv_id: str, *blocker_types: str) -> dict[str, Any]:
    card = transcript_builder.make_card(conv_id, "investigate")
    card["blockers"] = [
        {"type": blocker_type, "step": 1, "detail": blocker_type, "cost": "medium"} for blocker_type in blocker_types
    ]
    return card


def _reentries(count: int) -> transcript_builder.TranscriptBuilder:
    """Build a session where the user comes back after 15 minutes ``count`` times into a 250k context."""
    builder = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(input_tokens=1_000)
    for _ in range(count):
        builder.user("next", after=900).agent(input_tokens=250_000, after=2)
    return builder


def _late_growth(compactions: int = 0) -> transcript_builder.TranscriptBuilder:
    """Build 20 agent turns whose context grows from 50k to 250k (ratio 5, peak 250k)."""
    builder = transcript_builder.TranscriptBuilder(start=DAY).user("go")
    for idx in range(20):
        builder.agent(input_tokens=1_000, cache_read_tokens=49_000 if idx < 5 else 249_000)
    for _ in range(compactions):
        builder.checkpoint()
    return builder


def test_quiet_sessions_trigger_nothing(tmp_path: pathlib.Path) -> None:
    session = _parse(transcript_builder.TranscriptBuilder(start=DAY).user("go").agent().agent(), tmp_path, "q" * 8)

    levers = _levers([session])

    assert [lever_id for lever_id, lever in levers.items() if lever["triggered"]] == []
    assert all(lever["rank"] is None for lever in levers.values())


def test_l1_idle_reentry_uses_judge_guardrail(tmp_path: pathlib.Path) -> None:
    session = _parse(_reentries(3), tmp_path, "a" * 8)

    no_cards = _levers([session])["L1"]
    delivered = _levers([session], {"a" * 8: transcript_builder.make_card("a" * 8, "build")})["L1"]

    for lever in (no_cards, delivered):
        assert (lever["triggered"], lever["guardrail"], lever["proposable"], lever["rank"]) == (True, None, True, 1)
        assert lever["guardrail_note"].startswith("judge:")
        assert lever["precision"] == "proxy"


def test_l1_needs_three_large_reentries(tmp_path: pathlib.Path) -> None:
    assert _levers([_parse(_reentries(2), tmp_path, "a" * 8)])["L1"]["triggered"] is False


def test_l2_multi_day_with_heavy_context(tmp_path: pathlib.Path) -> None:
    builder = (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("go")
        .agent()
        .checkpoint()
        .user("again", after=5 * 3600)
        .agent()
    )
    session = _parse(builder, tmp_path, "m" * 8)

    lever = _levers([session])["L2"]
    one_build = _levers([session], {"m" * 8: transcript_builder.make_card("m" * 8, "build")})["L2"]

    assert (lever["triggered"], lever["sessions"]) == (True, ["mmmmmmmm"])
    assert one_build["guardrail"] is True


def test_l3_late_growth_without_compaction(tmp_path: pathlib.Path) -> None:
    grows = [_parse(_late_growth(), tmp_path, f"{idx}" * 8) for idx in (1, 2)]
    compacts = [_parse(_late_growth(compactions=1), tmp_path, f"{idx}" * 8) for idx in (3, 4)]

    assert _levers(grows)["L3"]["triggered"] is True
    assert (_levers(compacts)["L3"]["triggered"], _levers(compacts)["L3"]["guardrail"]) == (False, True)


def test_l4_routine_effort_needs_five_carded_sessions(tmp_path: pathlib.Path) -> None:
    def chat(conv_id: str) -> analyze_sessions.Session:
        return _parse(
            transcript_builder.TranscriptBuilder(start=DAY)
            .user("hi")
            .agent(model="gemini-4-neon-xhigh", input_tokens=500),
            tmp_path,
            conv_id,
        )

    five = [chat(f"{idx}" * 8) for idx in range(5)]
    cards = {session.conv_id: transcript_builder.make_card(session.conv_id, "chat") for session in five}
    first_four_ids = {session.conv_id for session in five[:4]}

    ok = _levers(five, cards)["L4"]
    few = _levers(five[:4], {conv_id: card for conv_id, card in cards.items() if conv_id in first_four_ids})["L4"]
    partial_card = transcript_builder.make_card(five[0].conv_id, "chat", "partial")
    one_partial = _levers(five, cards | {five[0].conv_id: partial_card})["L4"]
    one_partial_agent = transcript_builder.make_card(five[0].conv_id, "chat", "partial")
    one_partial_agent["blockers"] = [{"type": "unverified_path", "step": 1, "detail": "x", "cost": "low"}]
    weak = _levers(five, cards | {five[0].conv_id: one_partial_agent})["L4"]

    assert (ok["triggered"], ok["guardrail"], ok["proposable"]) == (True, False, True)
    assert few["guardrail"] is True
    assert one_partial["guardrail"] is False  # Partial, but no agent-side blocker.
    assert weak["guardrail"] is True
    assert _levers(five)["L4"]["reading"] == "needs review cards"


def test_l5_subagent_guardrail_states(tmp_path: pathlib.Path) -> None:
    person = _parse(
        transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(model="gemini-4-neon-xhigh", input_tokens=100),
        tmp_path,
        "p" * 8,
    )
    worker = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .system_message("[Message] sender=pppppppp-0 content=x")
        .agent(model="gemini-4-neon-xhigh", input_tokens=900),
        tmp_path,
        "w" * 8,
    )
    worker2 = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .system_message("[Message] sender=pppppppp-0 content=y")
        .agent(model="gemini-4-neon-xhigh", input_tokens=100),
        tmp_path,
        "v" * 8,
    )

    # Unchecked without subagent cards -> triggered and proposable.
    unchecked_profile = analyze_sessions.cost_profile([person, worker])
    unchecked = {lever["id"]: lever for lever in unchecked_profile["levers"]}["L5"]
    assert (unchecked["triggered"], unchecked["guardrail"], unchecked["proposable"], unchecked["rank"]) == (
        True,
        None,
        True,
        1,
    )
    assert "invoke_subagent Model / swarm model" in unchecked["lever"]
    assert any("subagent review cards missing" in note for note in unchecked_profile["limitations"])
    assert "no review cards: L4 unavailable, L2 guardrail unchecked" in unchecked_profile["limitations"]

    # Clean subagent card -> guardrail clear, still proposable; worker-only card must not hide missing user cards.
    clean_profile = analyze_sessions.cost_profile([person, worker], {worker.conv_id: _worker_card(worker.conv_id)})
    clean_levers = {lever["id"]: lever for lever in clean_profile["levers"]}
    assert (clean_levers["L5"]["guardrail"], clean_levers["L5"]["proposable"]) == (False, True)
    assert not any("subagent review cards missing" in note for note in clean_profile["limitations"])
    assert "no review cards: L4 unavailable, L2 guardrail unchecked" in clean_profile["limitations"]
    assert clean_profile["routine_top_effort_share_pct"] is None
    assert clean_levers["L4"]["reading"] == "needs review cards"

    # Unrelated blocker (environment_wall) does not trip the quality guardrail.
    env_wall = _levers([person, worker], {worker.conv_id: _worker_card(worker.conv_id, "environment_wall")})["L5"]
    assert (env_wall["guardrail"], env_wall["proposable"]) == (False, True)

    # Quality blockers (output_mismatch, unverified_path) fire the guardrail and suppress L5.
    for blocker in ("output_mismatch", "unverified_path"):
        fired_profile = analyze_sessions.cost_profile(
            [person, worker, worker2], {worker.conv_id: _worker_card(worker.conv_id, blocker)}
        )
        fired = {lever["id"]: lever for lever in fired_profile["levers"]}["L5"]
        assert (fired["triggered"], fired["guardrail"], fired["proposable"], fired["rank"]) == (
            True,
            True,
            False,
            None,
        )
        assert not any("subagent review cards missing" in note for note in fired_profile["limitations"])


def test_report_loads_subagent_card_for_l5_while_section_8_stays_user_only(
    brain: pathlib.Path, state_dir: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    user_id = "11111111-1111-1111-1111-111111111111"
    worker_id = "22222222-2222-2222-2222-222222222222"
    (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("summarize repo")
        .agent(input_tokens=100)
        .write(brain, user_id)
    )
    (
        transcript_builder.TranscriptBuilder(start=DAY)
        .system_message(f"[Message] sender={user_id} content=read docs")
        .agent(input_tokens=900)
        .write(brain, worker_id)
    )
    cards_dir = state_dir / "cards"
    cards_dir.mkdir(parents=True)
    worker_card = transcript_builder.make_card(worker_id, "investigate")
    worker_card["blockers"] = [{"type": "output_mismatch", "step": 1, "detail": "wrong format", "cost": "medium"}]
    (cards_dir / f"{worker_id}.json").write_text(json.dumps({"card": worker_card}), encoding="utf-8")

    run = run_report()
    l5 = {lever["id"]: lever for lever in run.summary["cost"]["levers"]}["L5"]
    section_6 = run.digest.split("\n## 6. ", 1)[1].split("\n## 7. ", 1)[0]

    assert run.summary["cards"] is None
    assert "No review cards yet" in run.digest
    assert (l5["triggered"], l5["guardrail"], l5["proposable"]) == (True, True, False)
    assert "fires: subagent cards show quality blockers (output_mismatch or unverified_path)" in section_6

    # Adding a user card populates Section 8 with only the user session while L5 still reads the subagent card.
    user_card_payload = {"card": transcript_builder.make_card(user_id, "chat")}
    (cards_dir / f"{user_id}.json").write_text(json.dumps(user_card_payload), encoding="utf-8")
    run_both = run_report()
    l5_both = {lever["id"]: lever for lever in run_both.summary["cost"]["levers"]}["L5"]
    assert run_both.summary["cards"]["coverage"]["labelled"] == 1
    assert (l5_both["guardrail"], l5_both["proposable"]) == (True, False)


def test_zero_token_unknown_model_never_emits_none_pct(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("hi")
        .agent(model=None, input_tokens=0, cache_read_tokens=0, output_tokens=0)
        .write(brain, "z" * 8)
    )

    solo_digest = run_report().digest
    assert "None%" not in solo_digest
    assert "`(unknown)` n/a (cache n/a)" in solo_digest
    assert "Overall cache ratio n/a · autonomous context n/a" in solo_digest
    assert "top-2 sessions n/a of context" in solo_digest

    (
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("work")
        .agent(model="gemini-4-carbon-high", input_tokens=100, cache_read_tokens=300, output_tokens=10)
        .write(brain, "y" * 8)
    )

    mixed_digest = run_report().digest
    assert "None%" not in mixed_digest
    assert "`(unknown)` 0.0% (cache n/a)" in mixed_digest


def test_l6_pasted_logs(tmp_path: pathlib.Path) -> None:
    builder = transcript_builder.TranscriptBuilder(start=DAY).user("x" * 5_000).agent().user("thanks").agent()

    lever = _levers([_parse(builder, tmp_path, "l" * 8)])["L6"]

    assert (lever["value"], lever["triggered"], lever["guardrail"]) == (50.0, True, None)


def test_l7_churn_across_sessions_when_mostly_autonomous(tmp_path: pathlib.Path) -> None:
    def churn(conv_id: str) -> analyze_sessions.Session:
        builder = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(input_tokens=10)
        for _ in range(3):
            builder.read_file("/Users/fixture/proj/big.py")
        return _parse(builder, tmp_path, conv_id)

    lever = _levers([churn("c" * 8), churn("d" * 8)])["L7"]

    assert (lever["value"], lever["triggered"]) == (1, True)


def test_proposable_levers_rank_by_uncached_tokens(tmp_path: pathlib.Path) -> None:
    reentry = _parse(_reentries(3), tmp_path, "a" * 8)
    paster = _parse(
        transcript_builder.TranscriptBuilder(start=DAY).user("x" * 5_000).agent(input_tokens=10),
        tmp_path,
        "b" * 8,
    )

    levers = _levers([reentry, paster])

    assert (levers["L1"]["rank"], levers["L6"]["rank"]) == (1, 2)


def test_l2_counts_only_post_boundary_turns_and_ranks_sessions(tmp_path: pathlib.Path) -> None:
    gap_session = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("day 1")
        .agent(input_tokens=80_000)
        .checkpoint()
        .agent(input_tokens=1_000, after=5 * 3600)
        .agent(input_tokens=1_000, after=10),
        tmp_path,
        "a" * 8,
    )
    midnight_session = _parse(
        transcript_builder.TranscriptBuilder(start=LATE)
        .user("late night")
        .agent(input_tokens=8_000)
        .checkpoint()
        .agent(input_tokens=9_000, after=2 * 3600)
        .agent(input_tokens=1_000, after=10),
        tmp_path,
        "b" * 8,
    )

    lever = _levers([gap_session, midnight_session])["L2"]

    assert lever["triggered"] is True
    assert lever["addressed_uncached_pct"] == 12.0  # (1k + 1k + 9k + 1k) / 100k.
    assert lever["sessions"] == ["bbbbbbbb", "aaaaaaaa"]


def test_l3_counts_only_bloated_turns_and_ranks_sessions(tmp_path: pathlib.Path) -> None:
    def build(conv_id: str, early_input: int, late_input: int) -> analyze_sessions.Session:
        builder = transcript_builder.TranscriptBuilder(start=DAY).user("go")
        for _ in range(10):
            builder.agent(input_tokens=early_input, cache_read_tokens=50_000 - early_input)
        for _ in range(10):
            builder.agent(input_tokens=late_input, cache_read_tokens=250_000 - late_input)
        return _parse(builder, tmp_path, conv_id)

    early_heavy = build("a" * 8, early_input=8_000, late_input=500)  # 80k early, 5k bloated.
    late_heavy = build("b" * 8, early_input=500, late_input=1_000)  # 5k early, 10k bloated.

    lever = _levers([early_heavy, late_heavy])["L3"]

    assert lever["triggered"] is True
    assert lever["addressed_uncached_pct"] == 15.0  # (5k + 10k) / 100k.
    assert lever["sessions"] == ["bbbbbbbb", "aaaaaaaa"]


def test_l4_counts_only_top_effort_turns_when_session_switches_effort(tmp_path: pathlib.Path) -> None:
    switched = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("hi")
        .agent(model="gemini-4-neon-xhigh", input_tokens=1_000)
        .agent(model="gemini-4-neon-xhigh", input_tokens=1_000)
        .agent(model="gemini-4-carbon-low", input_tokens=70_000),
        tmp_path,
        "0" * 8,
    )
    sessions = [
        switched,
        _parse(
            transcript_builder.TranscriptBuilder(start=DAY)
            .user("hi")
            .agent(model="gemini-4-neon-xhigh", input_tokens=10_000)
            .agent(model="gemini-4-neon-xhigh", input_tokens=10_000),
            tmp_path,
            "1" * 8,
        ),
        _parse(
            transcript_builder.TranscriptBuilder(start=DAY)
            .user("hi")
            .agent(model="gemini-4-neon-xhigh", input_tokens=4_000),
            tmp_path,
            "2" * 8,
        ),
        _parse(
            transcript_builder.TranscriptBuilder(start=DAY)
            .user("hi")
            .agent(model="gemini-4-neon-xhigh", input_tokens=2_000),
            tmp_path,
            "3" * 8,
        ),
        _parse(
            transcript_builder.TranscriptBuilder(start=DAY)
            .user("hi")
            .agent(model="gemini-4-neon-xhigh", input_tokens=2_000),
            tmp_path,
            "4" * 8,
        ),
    ]
    cards = {session.conv_id: transcript_builder.make_card(session.conv_id, "chat") for session in sessions}

    lever = _levers(sessions, cards)["L4"]

    assert (lever["triggered"], lever["guardrail"], lever["proposable"]) == (True, False, True)
    assert lever["addressed_uncached_pct"] == 30.0  # 30k xhigh / 100k total (70k low excluded).
    assert lever["sessions"] == ["11111111", "22222222"]


def test_l6_counts_only_turns_answering_pasted_logs_and_ranks_sessions(tmp_path: pathlib.Path) -> None:
    mostly_normal = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("hi")
        .agent(input_tokens=50_000)
        .user("x" * 5_000)
        .agent(input_tokens=4_000)
        .agent(input_tokens=20_000)  # Autonomous follow-up: not directly answering the paste.
        .user("ok")
        .agent(input_tokens=10_000),
        tmp_path,
        "a" * 8,
    )
    heavy_paste = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("x" * 5_000)
        .agent(input_tokens=12_000)
        .user("thanks")
        .agent(input_tokens=4_000),
        tmp_path,
        "b" * 8,
    )

    lever = _levers([mostly_normal, heavy_paste])["L6"]

    assert lever["triggered"] is True
    assert lever["addressed_uncached_pct"] == 16.0  # (4k + 12k) / 100k.
    assert lever["sessions"] == ["bbbbbbbb", "aaaaaaaa"]


def test_l7_counts_only_turns_following_churned_file_calls_and_ranks_sessions(tmp_path: pathlib.Path) -> None:
    churned = "/Users/fixture/proj/big.py"
    other = "/Users/fixture/proj/other.py"

    read_churn = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("go")
        .agent(input_tokens=1_000)
        .agent(tools=[("read_file", {"Path": other})], input_tokens=500)
        .tool_result("other contents")
        .agent(input_tokens=50_000)  # Follows non-churned file: excluded.
        .agent(tools=[("read_file", {"Path": churned})], input_tokens=500)
        .tool_result("big contents")
        .agent(tools=[("read_file", {"Path": churned})], input_tokens=2_000)  # Follows churn read 1.
        .tool_result("big contents")
        .agent(tools=[("read_file", {"Path": churned})], input_tokens=2_000)  # Follows churn read 2.
        .tool_result("big contents")
        .agent(input_tokens=2_000)  # Follows churn read 3.
        .agent(input_tokens=22_000),  # Unrelated later turn: excluded.
        tmp_path,
        "c" * 8,
    )
    edit_churn = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("edit it")
        .agent(input_tokens=1_000)
        .agent(tools=[("edit_file", {"Path": churned})], input_tokens=1_000)
        .tool_result("edited")
        .agent(tools=[("edit_file", {"Path": churned})], input_tokens=4_000)  # Follows churn edit 1.
        .tool_result("edited")
        .agent(tools=[("edit_file", {"Path": churned})], input_tokens=4_000)  # Follows churn edit 2.
        .tool_result("edited")
        .agent(tools=[("edit_file", {"Path": churned})], input_tokens=4_000)  # Follows churn edit 3.
        .tool_result("edited")
        .agent(input_tokens=6_000),  # Follows churn edit 4.
        tmp_path,
        "d" * 8,
    )

    lever = _levers([read_churn, edit_churn])["L7"]

    assert (lever["value"], lever["triggered"]) == (1, True)
    assert lever["addressed_uncached_pct"] == 24.0  # (6k + 18k) / 100k.
    assert lever["sessions"] == ["dddddddd", "cccccccc"]


def test_sessions_evidence_falls_back_when_lever_turns_empty(tmp_path: pathlib.Path) -> None:
    unanswered_paste = _parse(
        transcript_builder.TranscriptBuilder(start=DAY).user("hi").agent(input_tokens=500).user("x" * 5_000),
        tmp_path,
        "u" * 8,
    )

    lever = _levers([unanswered_paste])["L6"]

    assert lever["triggered"] is True
    assert lever["addressed_uncached_pct"] == 0.0
    assert lever["sessions"] == ["uuuuuuuu"]


def test_turn_level_attribution_ranks_idle_reentry_above_day1_heavy_multiday(tmp_path: pathlib.Path) -> None:
    day1_heavy = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("start")
        .agent(input_tokens=1_000_000)
        .checkpoint()
        .agent(input_tokens=50_000, after=5 * 3600),
        tmp_path,
        "m" * 8,
    )
    reentry_builder = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(input_tokens=1_000)
    for _ in range(3):
        reentry_builder.user("next", after=900).agent(input_tokens=100_000, cache_read_tokens=150_000, after=2)
    reentry = _parse(reentry_builder, tmp_path, "r" * 8)

    levers = _levers([day1_heavy, reentry])

    assert (levers["L1"]["rank"], levers["L2"]["rank"]) == (1, 2)
    assert levers["L1"]["addressed_uncached_pct"] > levers["L2"]["addressed_uncached_pct"]


def test_turn_level_attribution_ranks_idle_reentry_above_early_heavy_late_growth(tmp_path: pathlib.Path) -> None:
    def early_heavy_growth(conv_id: str) -> analyze_sessions.Session:
        builder = transcript_builder.TranscriptBuilder(start=DAY).user("go")
        for _ in range(15):
            builder.agent(input_tokens=40_000, cache_read_tokens=10_000)  # 50k context (< 200k).
        for _ in range(5):
            builder.agent(input_tokens=10_000, cache_read_tokens=240_000)  # 250k context (>= 200k).
        return _parse(builder, tmp_path, conv_id)

    reentry_builder = transcript_builder.TranscriptBuilder(start=DAY).user("go").agent(input_tokens=1_000)
    for _ in range(3):
        reentry_builder.user("next", after=900).agent(input_tokens=100_000, cache_read_tokens=150_000, after=2)
    reentry = _parse(reentry_builder, tmp_path, "r" * 8)

    levers = _levers([early_heavy_growth("g" * 8), early_heavy_growth("h" * 8), reentry])

    assert (levers["L1"]["rank"], levers["L3"]["rank"]) == (1, 2)
    assert levers["L1"]["addressed_uncached_pct"] > levers["L3"]["addressed_uncached_pct"]


def test_overlap_limitation_note_appears_only_when_proposable_levers_share_a_turn(tmp_path: pathlib.Path) -> None:
    overlapping = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("go")
        .agent(input_tokens=1_000)
        .checkpoint()
        .user("x" * 5_000, after=5 * 3600)
        .agent(input_tokens=5_000, after=2),  # Both L2 (post-boundary) and L6 (pasted log).
        tmp_path,
        "o" * 8,
    )
    same_session_disjoint = _parse(
        transcript_builder.TranscriptBuilder(start=DAY)
        .user("x" * 5_000)
        .agent(input_tokens=5_000)  # L6 only (Day 1).
        .checkpoint()
        .agent(input_tokens=5_000, after=5 * 3600),  # L2 only (post-boundary).
        tmp_path,
        "s" * 8,
    )
    separate_reentry = _parse(_reentries(3), tmp_path, "a" * 8)
    separate_paster = _parse(
        transcript_builder.TranscriptBuilder(start=DAY).user("x" * 5_000).agent(input_tokens=1_000),
        tmp_path,
        "b" * 8,
    )

    with_overlap = analyze_sessions.cost_profile([overlapping])
    guardrailed_overlap = analyze_sessions.cost_profile(
        [overlapping], {overlapping.conv_id: transcript_builder.make_card(overlapping.conv_id, "build")}
    )
    disjoint_same_session = analyze_sessions.cost_profile([same_session_disjoint])
    disjoint_sessions = analyze_sessions.cost_profile([separate_reentry, separate_paster])

    assert OVERLAP_NOTE in with_overlap["limitations"]
    assert OVERLAP_NOTE not in guardrailed_overlap["limitations"]  # L2 guardrailed -> only L6 proposable.
    assert OVERLAP_NOTE not in disjoint_same_session["limitations"]  # L2 and L6 share session, not turns.
    assert OVERLAP_NOTE not in disjoint_sessions["limitations"]


def test_digest_shows_cost_levers_inside_section_6(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _reentries(3).write(brain)

    digest = run_report().digest
    section_6 = digest.split("\n## 6. ", 1)[1].split("\n## 7. ", 1)[0]

    assert "\n### Cost levers\n" in section_6
    assert re.search(
        r"^\| L1 Start a new conversation .*\| yes \| "
        r"judge: skip when re-entered sessions stayed on the same task \(resuming was right\) \|",
        section_6,
        re.M,
    )
    assert "Limitations: cache lifetime assumed 300 s" in section_6
