"""Tests for .NET / agmod check-command recognition and opt-in ``antigravity-cli`` brain scanning."""

from __future__ import annotations

import argparse
import json
import pathlib
from collections.abc import Callable

import pytest

import analyze_sessions
import conftest
import review_cards
import transcript_builder

INTERACTIVE_CONV = "11111111-1111-1111-1111-111111111111"
CLI_CONV = "22222222-2222-2222-2222-222222222222"


def _sample_session(prompt: str) -> transcript_builder.TranscriptBuilder:
    return (
        transcript_builder.TranscriptBuilder()
        .user(prompt)
        .read_file("/Users/fixture/proj/src/app.py")
        .command("pytest -q", exit_code=1, output="1 failed")
        .agent("Checked the test.")
        .user("please fix it")
        .agent("Fixed.")
    )


def _setup_brains(home: pathlib.Path) -> tuple[tuple[pathlib.Path, ...], pathlib.Path]:
    interactive = (
        home / ".gemini" / "jetski" / "brain",
        home / ".gemini" / "antigravity" / "brain",
        home / ".gemini" / "antigravity-ide" / "brain",
    )
    cli = home / ".gemini" / "antigravity-cli" / "brain"
    return interactive, cli


@pytest.mark.parametrize(
    ("command", "expected_key", "expected_check"),
    [
        ("dotnet build", "dotnet build", True),
        ("dotnet test", "dotnet test", True),
        ("dotnet vstest", "dotnet vstest", True),
        ("dotnet format --verify-no-changes", "dotnet format", True),
        ("cd src && FOO=1 dotnet format --verify-no-changes --severity warn", "dotnet format", True),
        ("dotnet format", "dotnet format", False),
        ("dotnet format && echo --verify-no-changes", "dotnet format", False),
        ("dotnet format --verify-no-changes-extra", "dotnet format", False),
        ("dotnet run --project Foo.Tests", "dotnet run", False),
        ("dotnet --version", "dotnet", False),
        ("agmod task-check", "agmod task-check", True),
        (".venv/bin/agmod task-check", "agmod task-check", True),
        ("agmod doctor", "agmod doctor", True),
        ("agmod leak-scan", "agmod leak-scan", True),
        ("agmod migrate verify-tests", "agmod migrate", True),
        ("agmod migrate verify-model", "agmod migrate", True),
        ("agmod migrate verify-runtime", "agmod migrate", True),
        ("agmod migrate canary", "agmod migrate", True),
        ("agmod migrate review", "agmod migrate", True),
        ('cd /repo && ENV=1 .venv/bin/agmod migrate verify-tests "unclosed', "agmod migrate", True),
        ("agmod migrate", "agmod migrate", False),
        ("agmod migrate port --task t.foo-test", "agmod migrate", False),
        ('agmod migrate port --note "agmod migrate review"', "agmod migrate", False),
        ("uv run pytest -q", "pytest", True),
        ("npm run test", "npm run", True),
        ("git status", "git status", False),
    ],
)
def test_dotnet_and_agmod_check_commands(command: str, expected_key: str, expected_check: bool) -> None:
    key = analyze_sessions.command_key(command)

    assert key == expected_key
    assert analyze_sessions.is_check_command(command, key) is expected_check


def test_default_brains_constants_separate_cli_brain() -> None:
    expected_cli = pathlib.Path.home() / ".gemini" / "antigravity-cli" / "brain"

    assert analyze_sessions.CLI_BRAIN == expected_cli
    assert [path.parent.name for path in analyze_sessions.DEFAULT_BRAINS] == [
        "jetski",
        "antigravity",
        "antigravity-ide",
    ]
    assert analyze_sessions.CLI_BRAIN not in analyze_sessions.DEFAULT_BRAINS


def test_default_brains_helper_respects_include_cli(home: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    interactive, cli = _setup_brains(home)
    monkeypatch.setattr(analyze_sessions, "DEFAULT_BRAINS", interactive)
    monkeypatch.setattr(analyze_sessions, "CLI_BRAIN", cli)

    # None exist: fall back to full candidate list.
    assert analyze_sessions.default_brains(include_cli=False) == list(interactive)
    assert analyze_sessions.default_brains(include_cli=True) == [*interactive, cli]

    # Only CLI brain exists.
    cli.mkdir(parents=True)
    assert analyze_sessions.default_brains(include_cli=False) == list(interactive)
    assert analyze_sessions.default_brains(include_cli=True) == [cli]

    # Both interactive and CLI brains exist.
    interactive[1].mkdir(parents=True)
    assert analyze_sessions.default_brains(include_cli=False) == [interactive[1]]
    assert analyze_sessions.default_brains(include_cli=True) == [interactive[1], cli]


def test_report_excludes_cli_brain_by_default_unless_opted_in_or_explicit(
    home: pathlib.Path, brain: pathlib.Path, run_report: Callable[..., conftest.Run]
) -> None:
    cli_brain = home / ".gemini" / "antigravity-cli" / "brain"
    _sample_session("interactive session").write(brain, INTERACTIVE_CONV)
    _sample_session("headless cli session").write(cli_brain, CLI_CONV)

    default_ids = {session["conv_id"] for session in run_report().summary["sessions"]}
    included_ids = {session["conv_id"] for session in run_report("--include-cli").summary["sessions"]}
    explicit_ids = {session["conv_id"] for session in run_report("--brain", str(cli_brain)).summary["sessions"]}

    assert default_ids == {INTERACTIVE_CONV}
    assert included_ids == {INTERACTIVE_CONV, CLI_CONV}
    assert explicit_ids == {CLI_CONV}


def test_report_include_cli_uses_separate_snapshot_chain(
    home: pathlib.Path,
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    run_report: Callable[..., conftest.Run],
) -> None:
    cli_brain = home / ".gemini" / "antigravity-cli" / "brain"
    _sample_session("interactive session").write(brain, INTERACTIVE_CONV)
    _sample_session("headless cli session").write(cli_brain, CLI_CONV)
    snapshots = state_dir / "snapshots"
    snapshots.mkdir(parents=True)
    default_suffix = analyze_sessions.snapshot_suffix(0, brains="default")
    cli_suffix = analyze_sessions.snapshot_suffix(0, brains="default+cli")
    (snapshots / f"20260101T000000-{default_suffix}").write_text(
        json.dumps(
            {
                "generated_at": "2026-01-01T00:00:00+00:00",
                "snapshot_schema": analyze_sessions.SNAPSHOT_SCHEMA,
                "coverage": {"sessions": 5},
            }
        ),
        encoding="utf-8",
    )

    first = run_report("--include-cli", snapshot=True).digest
    second = run_report("--include-cli", snapshot=True).digest

    assert default_suffix != cli_suffix
    assert "No earlier snapshot" in first
    assert "default+cli" in first
    assert "Previous snapshot:" in second
    assert len(list(snapshots.glob(f"*-{default_suffix}"))) == 1
    assert len(list(snapshots.glob(f"*-{cli_suffix}"))) == 2


def test_review_cards_parser_supports_include_cli(tmp_path: pathlib.Path) -> None:
    parser = review_cards.build_parser()

    assert parser.parse_args(["packets", "--out-dir", str(tmp_path)]).include_cli is False
    assert parser.parse_args(["packets", "--out-dir", str(tmp_path), "--include-cli"]).include_cli is True
    assert parser.parse_args(["status"]).include_cli is False
    assert parser.parse_args(["status", "--include-cli"]).include_cli is True
    assert parser.parse_args(["ingest", str(tmp_path)]).include_cli is False


def test_review_cards_packets_and_status_respect_include_cli(
    home: pathlib.Path,
    brain: pathlib.Path,
    tmp_path: pathlib.Path,
    run_script: Callable[..., conftest.Run],
) -> None:
    cli_brain = home / ".gemini" / "antigravity-cli" / "brain"
    _sample_session("interactive session").write(brain, INTERACTIVE_CONV)
    _sample_session("headless cli session").write(cli_brain, CLI_CONV)

    default_packets = tmp_path / "packets-default"
    run_script("review_cards.py", "packets", "--days", "0", "--out-dir", str(default_packets))
    default_index = json.loads((default_packets / "index.json").read_text(encoding="utf-8"))

    cli_packets = tmp_path / "packets-cli"
    run_script("review_cards.py", "packets", "--days", "0", "--include-cli", "--out-dir", str(cli_packets))
    cli_index = json.loads((cli_packets / "index.json").read_text(encoding="utf-8"))

    default_status = run_script("review_cards.py", "status", "--days", "0").stdout
    cli_status = run_script("review_cards.py", "status", "--days", "0", "--include-cli").stdout

    assert [packet["conv_id"] for packet in default_index["packets"]] == [INTERACTIVE_CONV]
    assert {packet["conv_id"] for packet in cli_index["packets"]} == {INTERACTIVE_CONV, CLI_CONV}
    assert "1 eligible sessions" in default_status
    assert "2 eligible sessions" in cli_status


def test_review_cards_ingest_finds_cli_transcript_by_default(
    home: pathlib.Path,
    brain: pathlib.Path,
    state_dir: pathlib.Path,
    tmp_path: pathlib.Path,
    run_script: Callable[..., conftest.Run],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    interactive, cli_brain = _setup_brains(home)
    _sample_session("interactive session").write(brain, INTERACTIVE_CONV)
    cli_transcript = _sample_session("headless cli session").write(cli_brain, CLI_CONV)
    expected_source = review_cards.source_stamp(cli_transcript)

    cards_dir = tmp_path / "cards-in"
    cards_dir.mkdir()
    (cards_dir / f"{CLI_CONV}.json").write_text(
        json.dumps(transcript_builder.make_card(CLI_CONV)),
        encoding="utf-8",
    )

    # Via CLI (review_cards.main) without --index or --brain.
    run_script("review_cards.py", "ingest", str(cards_dir))
    cached_cli = json.loads((state_dir / "cards" / f"{CLI_CONV}.json").read_text(encoding="utf-8"))
    assert cached_cli["source"] == expected_source

    # Via direct review_cards.ingest call with brain=None.
    direct_cache = tmp_path / "direct-cards"
    monkeypatch.setattr(review_cards, "CARDS_DIR", direct_cache)
    monkeypatch.setattr(analyze_sessions, "DEFAULT_BRAINS", interactive)
    monkeypatch.setattr(analyze_sessions, "CLI_BRAIN", cli_brain)
    review_cards.ingest(argparse.Namespace(cards_dir=cards_dir, index=None, model="test-model", brain=None))
    cached_direct = json.loads((direct_cache / f"{CLI_CONV}.json").read_text(encoding="utf-8"))
    assert cached_direct["source"] == expected_source
