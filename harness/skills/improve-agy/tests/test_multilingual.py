"""Multilingual correction pipeline, CJK-aware tokenization, clustering, and packet floor."""

from __future__ import annotations

import json
import pathlib
import re
from collections.abc import Callable

import pytest

import analyze_sessions
import conftest
import review_cards
import transcript_builder


def _write_card(state_dir: pathlib.Path, transcript: pathlib.Path, conv_id: str, *, corrections: int = 0) -> None:
    cards_dir = state_dir / "cards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    entry = {
        "card": transcript_builder.make_card(conv_id, corrections=corrections),
        "source": review_cards.source_stamp(transcript),
    }
    (cards_dir / f"{conv_id}.json").write_text(json.dumps(entry), encoding="utf-8")


def _two_turn_session(first: str, second: str, *, after: float = 10.0) -> transcript_builder.TranscriptBuilder:
    return (
        transcript_builder.TranscriptBuilder()
        .user(first)
        .agent("Working on it.")
        .user(second, after=after)
        .agent("Done.")
    )


def _section(digest: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", digest, flags=re.MULTILINE | re.DOTALL)
    assert match is not None, f"missing section {heading!r}"
    return match.group(1)


# --------------------------------------------------------------------------------------------------------------------
# Non-ASCII letter detection & CJK tokenization
# --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("한국어 답변 부탁해", True),
        ("네", True),
        ("ㅇㅇ", True),
        ("运行测试", True),
        ("テストを実行して", True),
        ("résumé über café", True),
        ("исправь тесты", True),
        ("fix the failing test", False),
        ("", False),
        ("12345", False),
        ("—", False),
        ("…", False),
        ("→", False),
        ("≥", False),
        ("latency — 10s → 2s ≥ 5x…", False),
    ],
)
def test_has_non_ascii_letters(text: str, expected: bool) -> None:
    assert analyze_sessions.has_non_ascii_letters(text) is expected


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ("", []),
        ("好", ["好"]),
        ("好的", ["好的"]),
        ("运行测试", ["运行", "行测", "测试"]),
    ],
)
def test_cjk_bigrams(run: str, expected: list[str]) -> None:
    assert analyze_sessions.cjk_bigrams(run) == expected


def test_norm_tokens_splits_mixed_ascii_and_cjk() -> None:
    assert analyze_sessions._norm_tokens("READMEも更新して") == frozenset({"readme", "も更", "更新", "新し", "して"})
    assert analyze_sessions._norm_tokens("run the tests") == frozenset({"run", "the", "tests"})
    assert analyze_sessions._norm_tokens("pytest 다시 실행해줘") == frozenset({"pytest", "다시", "실행해줘"})


# --------------------------------------------------------------------------------------------------------------------
# Non-English follow-up coverage
# --------------------------------------------------------------------------------------------------------------------
def test_non_english_followups_ignores_turn_zero_and_reports_pct(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    # Turn 0 is Korean, follow-up is English (plus typography punctuation) -> 0 non-English follow-ups.
    (
        transcript_builder.TranscriptBuilder()
        .user("파서 버그 고쳐줘")
        .agent("Looking.")
        .user("looks good — proceed → step 2", after=120.0)
        .agent("Done.")
        .write(brain, "aaaaaaaa-1111-1111-1111-111111111111")
    )
    # 1 English follow-up + 2 non-English follow-ups (Korean + Japanese).
    (
        transcript_builder.TranscriptBuilder()
        .user("fix parser")
        .agent("Done.")
        .user("also add a test", after=120.0)
        .agent("Added.")
        .user("아니 그 파일 말고 다른 파일 수정해줘", after=120.0)
        .agent("Updated.")
        .user("テストも実行して", after=120.0)
        .agent("Passed.")
        .write(brain, "bbbbbbbb-2222-2222-2222-222222222222")
    )

    coverage = run_report().summary["coverage"]

    # Total follow-up turns across both sessions = 1 + 3 = 4; non-English follow-ups = 2 (50.0%).
    assert coverage["non_english_followups"] == 2
    assert coverage["non_english_followups_pct"] == 50.0


# --------------------------------------------------------------------------------------------------------------------
# Digest section 2, card correction rate, and snapshot deltas
# --------------------------------------------------------------------------------------------------------------------
def test_digest_section2_without_cards_warns_for_non_english(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    (
        transcript_builder.TranscriptBuilder()
        .user("버그 고쳐줘")
        .agent("수정했습니다.")
        .user("아니요, 원래대로 돌려주세요", after=120.0)
        .agent("되돌렸습니다.")
        .write(brain, "11111111-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    )

    run = run_report()
    summary = run.summary
    sec2 = _section(run.digest, "2. Friction signals")

    assert summary["friction_rates"]["card_corrections_per_100_user_msgs"] is None
    assert "| User corrections (English regex) | 0 | 0.0 per 100 user msgs |" in sec2
    assert "User corrections (review cards, all languages)" not in sec2
    assert (
        "Note: 1 follow-up user turn(s) (100.0%) contain non-English text; "
        "regex corrections match English only. Run review cards (step 3) for multilingual correction counts."
    ) in sec2


def test_digest_section2_with_cards_shows_multilingual_rate_and_tracks_delta(
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    conv_id = "22222222-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    transcript = (
        transcript_builder.TranscriptBuilder()
        .user("테스트 고쳐줘")
        .agent("고쳤습니다.")
        .user("아니, 그 파일이 아니라 다른 파일이야", after=120.0)
        .agent("다시 고쳤습니다.")
        .user("결과가 여전히 틀려", after=120.0)
        .agent("수정 완료.")
        .user("좋아 이제 끝", after=120.0)
        .agent("완료.")
        .write(brain, conv_id)
    )
    _write_card(state_dir, transcript, conv_id, corrections=2)
    snapshots = state_dir / "snapshots"
    snapshots.mkdir(parents=True)
    previous = {
        "generated_at": "2026-01-01T00:00:00+00:00",
        "snapshot_schema": analyze_sessions.SNAPSHOT_SCHEMA,
        "friction_rates": {"card_corrections_per_100_user_msgs": 20.0},
    }
    (snapshots / f"20260101T000000-{analyze_sessions.snapshot_suffix(0)}").write_text(
        json.dumps(previous), encoding="utf-8"
    )

    run = run_report(snapshot=True)
    summary = run.summary
    sec2 = _section(run.digest, "2. Friction signals")

    # 2 corrections across 4 labelled user messages = 50.0 per 100 labelled user msgs.
    assert summary["cards"]["coverage"]["labelled_user_messages"] == 4
    assert summary["cards"]["corrections_per_100_user_msgs"] == 50.0
    assert summary["friction_rates"]["card_corrections_per_100_user_msgs"] == 50.0
    assert analyze_sessions.TRACKED_METRICS["card_corrections_per_100_user_msgs"] == (
        "friction_rates",
        "card_corrections_per_100_user_msgs",
    )

    lines = [line for line in sec2.splitlines() if line.startswith("| User corrections")]
    assert lines == [
        "| User corrections (English regex) | 0 | 0.0 per 100 user msgs |",
        "| User corrections (review cards, all languages) | 2 | 50.0 per 100 labelled user msgs (1 sessions) |",
    ]
    assert (
        "Note: 3 follow-up user turn(s) (100.0%) contain non-English text; "
        "regex corrections match English only; use the review-card row above for all languages."
    ) in sec2
    assert re.search(
        r"^\| card_corrections_per_100_user_msgs \| 20\.0 \| 50\.0 \| 30\.0 \|$",
        run.digest,
        flags=re.MULTILINE,
    )


def test_digest_section2_partial_card_coverage_note(
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    conv1 = "33333333-cccc-cccc-cccc-cccccccccccc"
    conv2 = "44444444-dddd-dddd-dddd-dddddddddddd"
    transcript_1 = _two_turn_session("fix bug", "아니 다시 해줘", after=120.0).write(brain, conv1)
    _two_turn_session("add feature", "테스트 실행해줘", after=120.0).write(brain, conv2)
    _write_card(state_dir, transcript_1, conv1, corrections=1)

    sec2 = _section(run_report().digest, "2. Friction signals")

    assert (
        "Note: 2 follow-up user turn(s) (100.0%) contain non-English text; "
        "regex corrections match English only. Use the review-card row above (1/2 eligible sessions labelled)."
    ) in sec2


def test_digest_section2_pure_english_omits_non_english_note(
    brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    _two_turn_session("fix the parser", "great — proceed → next step ≥ 2", after=120.0).write(brain)

    sec2 = _section(run_report().digest, "2. Friction signals")

    assert "non-English text" not in sec2
    assert "Note:" not in sec2


# --------------------------------------------------------------------------------------------------------------------
# CJK rapid repeats
# --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("prev_text", "text", "expected"),
    [
        ("运行测试", "再运行测试", True),
        ("部署到生产", "顺便更新文档", False),
        ("テストを実行して", "もう一度テストを実行して", True),
        ("デプロイして", "READMEも更新して", False),
        ("pytest 실행해줘", "pytest 다시 실행해줘", True),
        ("배포해줘", "문서도 같이 수정해줘", False),
        ("네", "네", False),
        ("응", "응", False),
        ("ㅇㅇ", "ㅇㅇ", False),
        ("고", "고", False),
        ("진행", "진행", False),
        ("好", "好", False),
        ("好的", "好的", False),
        ("好的。", "好的！", False),
        ("是", "是", False),
        ("はい", "はい", False),
        ("うん", "うん", False),
    ],
)
def test_is_rapid_repeat_multilingual(prev_text: str, text: str, expected: bool) -> None:
    assert analyze_sessions._is_rapid_repeat(prev_text, text, 0) is expected


def test_cjk_rapid_repeats_end_to_end(brain: pathlib.Path, run_report: Callable[..., conftest.Run]) -> None:
    _two_turn_session("运行测试", "再运行测试").write(brain)
    _two_turn_session("部署到生产", "顺便更新文档").write(brain)
    _two_turn_session("テストを実行して", "もう一度テストを実行して").write(brain)
    _two_turn_session("デプロイして", "READMEも更新して").write(brain)
    _two_turn_session("pytest 실행해줘", "pytest 다시 실행해줘").write(brain)
    _two_turn_session("네", "네").write(brain)
    _two_turn_session("好的", "好的").write(brain)
    _two_turn_session("はい", "はい").write(brain)

    summary = run_report().summary

    assert summary["friction"]["rapid_followups"] == 8
    assert summary["friction"]["rapid_repeats"] == 3


# --------------------------------------------------------------------------------------------------------------------
# Unicode / CJK clustering in review_cards
# --------------------------------------------------------------------------------------------------------------------
def test_content_tokens_pure_english_unchanged() -> None:
    tokens = review_cards.content_tokens("Always use uv tool run instead of uvx — check src/app_1.py ≥ 2x")

    assert tokens == frozenset({"uv", "tool", "run", "uvx", "check", "src/app_1.py", "2x"})


def test_content_tokens_accented_latin_and_mixed_cjk() -> None:
    assert review_cards.content_tokens("toujours vérifier le résumé") == frozenset(
        {"toujours", "vérifier", "le", "résumé"}
    )
    assert review_cards.content_tokens("READMEも更新して") == frozenset({"readme", "も更", "更新", "新し", "して"})


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("답변을 짧게 써줘", "답변을 좀 더 짧게 써줘"),
        ("总是使用 uv tool run", "请总是使用 uv tool run"),
        ("変更前に必ずテストを実行して", "変更前にテストを実行して"),
        ("toujours vérifier le résumé", "vérifier le résumé"),
    ],
)
def test_cluster_texts_groups_multilingual_standing_instructions(first: str, second: str) -> None:
    items = [
        (first, "11111111-1111-1111-1111-111111111111", {"scope": "global"}),
        (second, "22222222-2222-2222-2222-222222222222", {"scope": "global"}),
    ]

    clusters = review_cards.cluster_texts(items)

    assert len(clusters) == 1
    assert clusters[0].support == 2
    assert clusters[0].count == 2


def test_cluster_texts_keeps_unrelated_cjk_instructions_separate() -> None:
    items = [
        ("変更前にテストを実行して", "11111111-1111-1111-1111-111111111111", {"scope": "global"}),
        ("READMEも更新して", "22222222-2222-2222-2222-222222222222", {"scope": "global"}),
    ]

    clusters = review_cards.cluster_texts(items)

    assert len(clusters) == 2
    assert all(cluster.support == 1 for cluster in clusters)


# --------------------------------------------------------------------------------------------------------------------
# Non-English packet selection floor
# --------------------------------------------------------------------------------------------------------------------
def _make_english_friction_session(brain: pathlib.Path, conv_id: str, failed_cmds: int) -> analyze_sessions.Session:
    builder = transcript_builder.TranscriptBuilder().user("run tests")
    for _ in range(failed_cmds):
        builder.command("pytest -q", exit_code=1, output="failed")
    builder.agent("Still failing.").user("try again", after=120.0).agent("Done.")
    return analyze_sessions.parse_session(builder.write(brain, conv_id), "antigravity")


def _make_korean_session(brain: pathlib.Path, conv_id: str, followups: int) -> analyze_sessions.Session:
    builder = transcript_builder.TranscriptBuilder().user("코드 리뷰해줘").agent("확인했습니다.")
    for idx in range(followups):
        builder.user(f"추가 확인 부탁해 {idx + 1}", after=120.0).agent("반영했습니다.")
    return analyze_sessions.parse_session(builder.write(brain, conv_id), "antigravity")


def test_select_packets_guarantees_non_english_floor_and_cli_matches(
    brain: pathlib.Path,
    tmp_path: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    en_ids = [f"e000000{idx}-0000-0000-0000-000000000000" for idx in range(6)]
    ko_small_id = "c0000001-0000-0000-0000-000000000000"
    ko_large_id = "c0000002-0000-0000-0000-000000000000"

    sessions = [
        _make_english_friction_session(brain, conv_id, failed_cmds=6 - idx) for idx, conv_id in enumerate(en_ids)
    ]
    sessions.append(_make_korean_session(brain, ko_small_id, followups=1))
    sessions.append(_make_korean_session(brain, ko_large_id, followups=3))

    chosen, capped = review_cards._select_packets(sessions, max_label=4)
    chosen_ids = [session.conv_id for session in chosen]
    capped_ids = [session.conv_id for session in capped]

    assert len(chosen) == 4
    assert len(capped) == 4
    assert len(set(chosen_ids) | set(capped_ids)) == 8
    assert set(chosen_ids).isdisjoint(capped_ids)
    # Top 3 English sessions stay; the Korean session with more follow-ups replaces the 4th English session.
    assert chosen_ids == [en_ids[0], en_ids[1], en_ids[2], ko_large_id]
    assert en_ids[3] in capped_ids
    assert ko_small_id in capped_ids

    # Verify the CLI write_packets path produces the same selection.
    packets_dir = tmp_path / "packets"
    run_script("review_cards.py", "packets", "--days", "0", "--max-label", "4", "--out-dir", str(packets_dir))
    index = json.loads((packets_dir / "index.json").read_text(encoding="utf-8"))
    assert [packet["conv_id"] for packet in index["packets"]] == chosen_ids
    assert index["skipped"]["capped"] == 4


def test_select_packets_english_only_unchanged(brain: pathlib.Path) -> None:
    en_ids = [f"e100000{idx}-0000-0000-0000-000000000000" for idx in range(6)]
    sessions = [
        _make_english_friction_session(brain, conv_id, failed_cmds=6 - idx) for idx, conv_id in enumerate(en_ids)
    ]

    chosen, capped = review_cards._select_packets(sessions, max_label=4)

    assert [session.conv_id for session in chosen] == en_ids[:4]
    assert [session.conv_id for session in capped] == en_ids[4:]


def test_select_packets_max_label_one_picks_highest_friction(brain: pathlib.Path) -> None:
    en_id = "e2000000-0000-0000-0000-000000000000"
    ko_id = "c2000000-0000-0000-0000-000000000000"
    sessions = [
        _make_english_friction_session(brain, en_id, failed_cmds=3),
        _make_korean_session(brain, ko_id, followups=5),
    ]

    chosen, capped = review_cards._select_packets(sessions, max_label=1)

    assert [session.conv_id for session in chosen] == [en_id]
    assert [session.conv_id for session in capped] == [ko_id]


def test_select_packets_does_not_displace_existing_non_english_session(brain: pathlib.Path) -> None:
    en_ids = [f"e300000{idx}-0000-0000-0000-000000000000" for idx in range(4)]
    ko_high_id = "c3000001-0000-0000-0000-000000000000"
    ko_low_id = "c3000002-0000-0000-0000-000000000000"

    sessions = [
        _make_english_friction_session(brain, conv_id, failed_cmds=5 - idx) for idx, conv_id in enumerate(en_ids)
    ]
    # Korean session with friction_score=1 lands at tail of chosen (index 4 out of max_label=5; floor=2).
    ko_high_builder = (
        transcript_builder.TranscriptBuilder()
        .user("빌드 해줘")
        .command("pytest -q", exit_code=1, output="failed")
        .agent("실패했습니다.")
        .user("다시 확인해줘", after=120.0)
        .agent("확인.")
    )
    sessions.append(analyze_sessions.parse_session(ko_high_builder.write(brain, ko_high_id), "antigravity"))
    sessions.append(_make_korean_session(brain, ko_low_id, followups=2))

    chosen, capped = review_cards._select_packets(sessions, max_label=5)
    chosen_ids = [session.conv_id for session in chosen]

    assert len(chosen) == 5
    assert ko_high_id in chosen_ids
    assert ko_low_id in chosen_ids
    assert [session.conv_id for session in capped] == [en_ids[3]]
