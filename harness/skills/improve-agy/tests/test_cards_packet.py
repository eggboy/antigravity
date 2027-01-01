"""Tests for review-card packet exclusions and packet stamp version 2."""

from __future__ import annotations

import json
import pathlib
from collections.abc import Callable

import analyze_sessions
import conftest
import pytest
import review_cards
import transcript_builder

CONV_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _session_with_retry_and_poll() -> transcript_builder.TranscriptBuilder:
    return (
        transcript_builder.TranscriptBuilder()
        .user("check the running build")
        .agent(tools=[("manage_task", {"Action": "status", "TaskId": "t1"})])
        .tool_result("running")
        .agent(tools=[("manage_task", {"Action": "status", "TaskId": "t1"})])
        .tool_result("running")
        .agent("Still running.")
        .user("thanks, check again", after=30.0)
        .agent("Done.", after=120.0)
    )


def test_packet_omits_identical_calls_and_polling_fields(
    brain: pathlib.Path,
    tmp_path: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    _session_with_retry_and_poll().write(brain, CONV_ID)
    packets = tmp_path / "packets"

    run_script("review_cards.py", "packets", "--days", "0", "--out-dir", str(packets))

    packet_text = (packets / f"{CONV_ID}.md").read_text(encoding="utf-8")
    assert "identical consecutive calls" not in packet_text
    assert "polling calls" not in packet_text


def test_source_stamp_includes_packet_version_2(brain: pathlib.Path) -> None:
    transcript = _session_with_retry_and_poll().write(brain, CONV_ID)

    stamp = review_cards.source_stamp(transcript)

    assert stamp["packet"] == 2
    assert "mtime_ns" in stamp
    assert "size" in stamp


def test_cached_card_without_packet_version_is_stale(
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    tmp_path: pathlib.Path,
    run_script: Callable[..., conftest.Run],
    run_report: Callable[..., conftest.Run],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript = _session_with_retry_and_poll().write(brain, CONV_ID)
    stat = transcript.stat()
    old_stamp = {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size}
    cards_dir = state_dir / "cards"
    cards_dir.mkdir(parents=True)
    (cards_dir / f"{CONV_ID}.json").write_text(
        json.dumps({"card": transcript_builder.make_card(CONV_ID), "source": old_stamp}),
        encoding="utf-8",
    )

    monkeypatch.setattr(review_cards, "CARDS_DIR", cards_dir)
    session = analyze_sessions.parse_session(transcript, "antigravity")
    assert review_cards.card_is_fresh(session) is False

    status_out = run_script("review_cards.py", "status", "--days", "0").stdout
    assert json.loads(status_out)["stale"] == 1

    packets = tmp_path / "packets"
    run_script("review_cards.py", "packets", "--days", "0", "--out-dir", str(packets))
    index = json.loads((packets / "index.json").read_text(encoding="utf-8"))
    assert [packet["conv_id"] for packet in index["packets"]] == [CONV_ID]
    assert index["packets"][0]["source"]["packet"] == 2

    run = run_report()
    assert run.summary["cards"]["coverage"]["stale"] == 1
    assert run.summary["cards"]["coverage"]["labelled"] == 1
    assert "1 cards stale" in run.digest


def test_old_staged_card_is_not_current(brain: pathlib.Path, tmp_path: pathlib.Path) -> None:
    transcript = _session_with_retry_and_poll().write(brain, CONV_ID)
    stat = transcript.stat()
    staged = tmp_path / f"{CONV_ID}.json"
    old_source = {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size}
    staged.write_text(
        json.dumps({"card": transcript_builder.make_card(CONV_ID), "source": old_source}),
        encoding="utf-8",
    )

    assert review_cards.card_file_is_current(staged, review_cards.source_stamp(transcript)) is False
