"""Tests for ledger verbs (note, applied, withdraw) and section 10 earlier improve-agy runs."""

from __future__ import annotations

import datetime
import pathlib
import re
from collections.abc import Callable

import conftest
import transcript_builder


def _section10(digest: str) -> str:
    match = re.search(
        r"^## 10\. Action items recorded by previous runs\n(.*)\Z",
        digest,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, "missing section 10"
    return match.group(1)


def test_ledger_note_applied_withdraw_and_stable_numbering(
    state_dir: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    run_script("analyze_sessions.py", "actions", "add", "First item")
    run_script("analyze_sessions.py", "actions", "add", "Second item")
    run_script("analyze_sessions.py", "actions", "add", "Third item")

    noted = run_script("analyze_sessions.py", "actions", "note", "1", "checked events").stdout
    applied = run_script("analyze_sessions.py", "actions", "applied", "1", "AGENTS.md").stdout
    applied_bare = run_script("analyze_sessions.py", "actions", "applied", "2").stdout
    withdrew = run_script("analyze_sessions.py", "actions", "withdraw", "2", "covered by swe.md").stdout
    run_script("analyze_sessions.py", "actions", "done", "3", "finished")

    assert noted.startswith(f"noted item 1: - [ ] {today} · First item · note {today}: checked events")
    assert applied.startswith("marked item 1 applied: ")
    assert f" · applied {today}: AGENTS.md" in applied
    assert applied_bare.startswith("marked item 2 applied: ")
    assert f" · applied {today}\n" in applied_bare
    assert withdrew.startswith("withdrew item 2: - [-] ")
    assert f" · withdrawn {today}: covered by swe.md" in withdrew

    lines = (state_dir / "actions.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("- [ ] ")
    assert lines[1].startswith("- [-] ")
    assert lines[2].startswith("- [x] ")

    listed = run_script("analyze_sessions.py", "actions", "list").stdout
    assert "1. - [ ] " in listed
    assert "2. - [-] " in listed
    assert "3. - [x] " in listed


def test_ledger_usage_errors_exit_zero(
    state_dir: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    run_script("analyze_sessions.py", "actions", "add", "Open item")
    run_script("analyze_sessions.py", "actions", "add", "Done item")
    run_script("analyze_sessions.py", "actions", "done", "2")

    missing_reason = run_script("analyze_sessions.py", "actions", "withdraw", "1").stdout
    not_open = run_script("analyze_sessions.py", "actions", "withdraw", "2", "stale").stdout
    missing_note = run_script("analyze_sessions.py", "actions", "note", "1").stdout
    bad_applied = run_script("analyze_sessions.py", "actions", "applied", "99").stdout
    bad_note = run_script("analyze_sessions.py", "actions", "note", "abc", "text").stdout

    assert "usage: actions withdraw" in missing_reason
    assert "usage: actions withdraw" in not_open
    assert "usage: actions note" in missing_note
    assert "usage: actions applied" in bad_applied
    assert "usage: actions note" in bad_note
    # Original open item stays open.
    assert (state_dir / "actions.md").read_text(encoding="utf-8").splitlines()[0].startswith("- [ ] ")


def test_section10_lists_earlier_improve_agy_runs_and_ignores_suffix_dates(
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    run_with_ledger_id = "11111111-aaaa-0000-0000-000000000001"
    run_no_ledger_id = "22222222-bbbb-0000-0000-000000000002"
    run_skill_id = "33333333-cccc-0000-0000-000000000003"
    not_a_run_id = "44444444-dddd-0000-0000-000000000004"

    t1 = datetime.datetime(2026, 12, 20, 4, 0, tzinfo=datetime.UTC)  # +08: 2026-12-20 12:00
    t2 = datetime.datetime(2026, 12, 25, 4, 0, tzinfo=datetime.UTC)  # +08: 2026-12-25 12:00
    t3 = datetime.datetime(2026, 12, 28, 4, 0, tzinfo=datetime.UTC)  # +08: 2026-12-28 12:00

    p1 = (
        transcript_builder.TranscriptBuilder(start=t1)
        .user("/improve-agy check last 30 days")
        .agent("Done.")
        .write(brain, run_with_ledger_id)
    )
    (p1.parents[2] / "improve-agy-actions.md").write_text("# report\n", encoding="utf-8")

    (transcript_builder.TranscriptBuilder(start=t2).user("/improve-agy").agent("Done.").write(brain, run_no_ledger_id))

    (
        transcript_builder.TranscriptBuilder(start=t3)
        .user("please run it\nThe user explicitly invoked the (improve-agy) skill.")
        .agent("Done.")
        .write(brain, run_skill_id)
    )

    (
        transcript_builder.TranscriptBuilder(start=t2)
        .user("/improve-agy-foo something unrelated")
        .agent("Done.")
        .write(brain, not_a_run_id)
    )

    # Ledger has one line created on 2026-12-20, and one line created earlier with a note/applied/withdrawn on 2026-12-25.
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "actions.md").write_text(
        "- [ ] 2026-12-20 · item from run 1\n"
        "- [-] 2026-12-10 · old item · note 2026-12-25: checked · applied 2026-12-25: x · withdrawn 2026-12-25: dup\n",
        encoding="utf-8",
    )

    sec10 = _section10(run_report().digest)

    assert "Earlier improve-agy runs in this window" in sec10
    assert run_with_ledger_id[:8] in sec10
    assert "improve-agy-actions.md" in sec10
    assert run_no_ledger_id[:8] in sec10
    assert run_skill_id[:8] in sec10
    assert not_a_run_id[:8] not in sec10
    # Run 1 has 1 ledger line; run 2 and run 3 have 0 (the suffix date 2026-12-25 does not count).
    row1 = next(line for line in sec10.splitlines() if run_with_ledger_id[:8] in line)
    row2 = next(line for line in sec10.splitlines() if run_no_ledger_id[:8] in line)
    row3 = next(line for line in sec10.splitlines() if run_skill_id[:8] in line)
    assert "| 1 |" in row1
    assert "no ledger lines" not in row1
    assert "| 0 |" in row2
    assert "no ledger lines" in row2
    assert "| 0 |" in row3
    assert "no ledger lines" in row3
