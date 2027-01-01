"""Tests for local calendar-date handling of ``--since`` and ``--until``."""

from __future__ import annotations

import datetime
import json
import pathlib
import zoneinfo
from collections.abc import Callable

import conftest
import pytest
import transcript_builder

SINGAPORE = zoneinfo.ZoneInfo("Asia/Singapore")
LOS_ANGELES = zoneinfo.ZoneInfo("America/Los_Angeles")


def _write_session(
    brain: pathlib.Path,
    conv_id: str,
    start: datetime.datetime,
    end: datetime.datetime,
) -> pathlib.Path:
    """Write a non-trivial two-turn user session with exact ``start`` and ``end`` instants."""
    span = (end - start).total_seconds()
    assert span >= 10.0
    builder = transcript_builder.TranscriptBuilder(start=start.astimezone(datetime.UTC) - datetime.timedelta(seconds=5))
    return (
        builder.user("start task", after=5.0)
        .agent("Working.", after=5.0)
        .user("wrap up", after=span - 7.0)
        .agent("Done.", after=2.0)
        .write(brain, conv_id)
    )


def _session_ids(run: conftest.Run) -> set[str]:
    return {record["conv_id"] for record in run.summary["sessions"]}


def test_singapore_since_and_until_use_local_calendar_dates(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "Asia/Singapore")
    ended_before = "11110001-0000-0000-0000-000000000000"
    ended_early_since = "11110002-0000-0000-0000-000000000000"
    started_midnight_after = "11110003-0000-0000-0000-000000000000"
    started_after_until = "11110004-0000-0000-0000-000000000000"

    _write_session(
        brain,
        ended_before,
        datetime.datetime(2026, 12, 31, 22, 0, tzinfo=SINGAPORE),
        datetime.datetime(2026, 12, 31, 23, 0, tzinfo=SINGAPORE),
    )
    _write_session(
        brain,
        ended_early_since,
        datetime.datetime(2026, 12, 31, 22, 0, tzinfo=SINGAPORE),
        datetime.datetime(2027, 1, 1, 3, 0, tzinfo=SINGAPORE),
    )
    _write_session(
        brain,
        started_midnight_after,
        datetime.datetime(2027, 1, 3, 0, 0, tzinfo=SINGAPORE),
        datetime.datetime(2027, 1, 3, 0, 5, tzinfo=SINGAPORE),
    )
    _write_session(
        brain,
        started_after_until,
        datetime.datetime(2027, 1, 3, 2, 0, tzinfo=SINGAPORE),
        datetime.datetime(2027, 1, 3, 2, 5, tzinfo=SINGAPORE),
    )

    ids = _session_ids(run_report("--since", "2027-01-01", "--until", "2027-01-02"))
    assert ids == {ended_early_since}


def test_los_angeles_until_includes_local_evening(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    evening_on_until = "22220001-0000-0000-0000-000000000000"
    midnight_after_until = "22220002-0000-0000-0000-000000000000"

    _write_session(
        brain,
        evening_on_until,
        datetime.datetime(2026, 12, 31, 20, 0, tzinfo=LOS_ANGELES),
        datetime.datetime(2026, 12, 31, 20, 5, tzinfo=LOS_ANGELES),
    )
    _write_session(
        brain,
        midnight_after_until,
        datetime.datetime(2027, 1, 1, 0, 0, tzinfo=LOS_ANGELES),
        datetime.datetime(2027, 1, 1, 0, 5, tzinfo=LOS_ANGELES),
    )

    ids = _session_ids(run_report("--since", "2026-12-31", "--until", "2026-12-31"))
    assert ids == {evening_on_until}


@pytest.mark.parametrize(
    ("day", "included_start", "excluded_start"),
    [
        # Fall-back day (25h): PDT (-07:00) -> PST (-08:00).
        (
            "2026-11-01",
            datetime.datetime(2026, 11, 1, 23, 30, tzinfo=LOS_ANGELES),
            datetime.datetime(2026, 11, 2, 0, 0, tzinfo=LOS_ANGELES),
        ),
        # Spring-forward day (23h): PST (-08:00) -> PDT (-07:00).
        (
            "2026-03-08",
            datetime.datetime(2026, 3, 8, 23, 30, tzinfo=LOS_ANGELES),
            datetime.datetime(2026, 3, 9, 0, 30, tzinfo=LOS_ANGELES),
        ),
    ],
)
def test_los_angeles_dst_until_ends_at_next_local_midnight(
    brain: pathlib.Path,
    run_report: Callable[..., conftest.Run],
    monkeypatch: pytest.MonkeyPatch,
    day: str,
    included_start: datetime.datetime,
    excluded_start: datetime.datetime,
) -> None:
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    included_id = "33330001-0000-0000-0000-000000000000"
    excluded_id = "33330002-0000-0000-0000-000000000000"
    _write_session(brain, included_id, included_start, included_start + datetime.timedelta(minutes=5))
    _write_session(brain, excluded_id, excluded_start, excluded_start + datetime.timedelta(minutes=5))

    ids = _session_ids(run_report("--since", day, "--until", day))
    assert ids == {included_id}


def test_review_cards_packets_and_status_follow_local_window(
    brain: pathlib.Path,
    tmp_path: pathlib.Path,
    run_script: Callable[..., conftest.Run],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "Asia/Singapore")
    ended_before = "44440001-0000-0000-0000-000000000000"
    ended_early_since = "44440002-0000-0000-0000-000000000000"
    started_after_until = "44440003-0000-0000-0000-000000000000"

    _write_session(
        brain,
        ended_before,
        datetime.datetime(2026, 12, 31, 22, 0, tzinfo=SINGAPORE),
        datetime.datetime(2026, 12, 31, 23, 0, tzinfo=SINGAPORE),
    )
    _write_session(
        brain,
        ended_early_since,
        datetime.datetime(2026, 12, 31, 22, 0, tzinfo=SINGAPORE),
        datetime.datetime(2027, 1, 1, 3, 0, tzinfo=SINGAPORE),
    )
    _write_session(
        brain,
        started_after_until,
        datetime.datetime(2027, 1, 3, 2, 0, tzinfo=SINGAPORE),
        datetime.datetime(2027, 1, 3, 2, 5, tzinfo=SINGAPORE),
    )

    packets_dir = tmp_path / "packets"
    run_script(
        "review_cards.py",
        "packets",
        "--since",
        "2027-01-01",
        "--until",
        "2027-01-02",
        "--out-dir",
        str(packets_dir),
    )
    index = json.loads((packets_dir / "index.json").read_text(encoding="utf-8"))
    assert [packet["conv_id"] for packet in index["packets"]] == [ended_early_since]

    status_out = run_script("review_cards.py", "status", "--since", "2027-01-01", "--until", "2027-01-02").stdout
    assert "1 eligible sessions" in status_out
