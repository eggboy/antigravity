#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Review cards: the judgement layer of improve-agy.

The local modes (``packets``, ``ingest``, and ``status``) never call a model: they prepare one evidence packet per
session, validate and cache returned cards, and report cache coverage. Only ``label`` calls a model, invoking
``agy --print`` headlessly to label a packets directory. The module also turns cached cards into recurrence counts
that ``analyze_sessions.py report`` merges into the digest.

Modes
-----
packets  Write ``<out-dir>/<conv_id>.md`` for every session in the window that has no fresh card, plus ``index.json``.
ingest   Validate ``<dir>/*.json`` cards against ``card.schema.json`` and store them in ``~/.gemini/improve-agy/cards``.
label    Headless labelling of a packets directory through ``agy --print --json-schema`` (for cron runs).
status   Coverage of cached cards for the window.

Examples
--------
    uv run review_cards.py packets --days 30 --out-dir /tmp/improve-agy/packets
    uv run review_cards.py label --packets /tmp/improve-agy/packets --out /tmp/improve-agy/cards --jobs 6
    uv run review_cards.py ingest /tmp/improve-agy/cards
    uv run review_cards.py status --days 30
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import contextlib
import datetime
import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import types
from collections.abc import Iterator, Mapping, MutableMapping, Sequence
from typing import Any

import analyze_sessions

logger = logging.getLogger("improve_agy.cards")

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
SCHEMA_PATH = SCRIPT_DIR / "card.schema.json"
PROMPT_PATH = SCRIPT_DIR.parent / "references" / "review-card-prompt.md"
CARDS_DIR = analyze_sessions.STATE_DIR / "cards"
LOCK_FILE = analyze_sessions.STATE_DIR / "label.lock"
READ_CHURN = analyze_sessions.READ_CHURN_MIN
EDIT_CHURN = analyze_sessions.EDIT_CHURN_MIN
DEFAULT_LABEL_MODEL = "gemini-flash-next"

TRIVIAL_MAX_USER_TURNS = 1  # Sessions with <= 1 user turn...
TRIVIAL_MAX_ACTIVE_SECONDS = 180  # ...and under 3 active minutes are not labelled.
PACKET_LIMITS = types.MappingProxyType(
    {"request": 600, "turn": 400, "turns": 25, "failures": 12, "output": 200, "reply": 300}
)
BLOCKER_SIDE = analyze_sessions.BLOCKER_SIDE
COST_WEIGHT = types.MappingProxyType({"low": 1, "medium": 2, "high": 3})
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "without",
        "from",
        "by",
        "at",
        "as",
        "is",
        "are",
        "be",
        "been",
        "do",
        "does",
        "did",
        "not",
        "no",
        "never",
        "always",
        "please",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "you",
        "your",
        "we",
        "our",
        "i",
        "my",
        "me",
        "use",
        "using",
        "instead",
        "when",
        "if",
        "then",
        "than",
        "into",
        "onto",
    ]
)
CLUSTER_THRESHOLD = 0.5
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_./-]*")
_UNICODE_WORD_RE = re.compile(r"[^\W_]{2,}")


# --------------------------------------------------------------------------------------------------------------------
# Packets
# --------------------------------------------------------------------------------------------------------------------
def source_stamp(path: pathlib.Path) -> dict[str, int]:
    """Return the transcript file identity (mtime in nanoseconds and size) for cache freshness.

    Args:
        path: Path to the transcript file.

    Returns:
        A dict containing ``mtime_ns`` and ``size``.
    """
    stat = path.stat()
    return {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size}


def is_trivial(session: analyze_sessions.Session) -> bool:
    """Return whether a session is too brief to justify a model labelling call.

    Args:
        session: Parsed conversation session.

    Returns:
        True when the session has at most one user turn and under three active minutes.
    """
    return len(session.user_messages) <= TRIVIAL_MAX_USER_TURNS and session.active_seconds < TRIVIAL_MAX_ACTIVE_SECONDS


def cached_card(conv_id: str) -> dict[str, Any] | None:
    """Load the cached card entry JSON for ``conv_id`` if it exists and parses cleanly.

    Args:
        conv_id: Full conversation identifier.

    Returns:
        The parsed cache entry dict, or None when absent or unreadable.
    """
    path = CARDS_DIR / f"{conv_id}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def card_is_fresh(session: analyze_sessions.Session) -> bool:
    """Return whether ``session`` already has a cached card matching its current transcript stamp.

    Args:
        session: Parsed conversation session.

    Returns:
        True when a cached card exists with an equal ``source`` stamp.
    """
    entry = cached_card(session.conv_id)
    return entry is not None and entry.get("source") == source_stamp(session.path)


def _render_packet_turns(session: analyze_sessions.Session) -> list[str]:
    """Render the Request and User turns sections of an evidence packet."""
    limits = PACKET_LIMITS
    first = session.user_messages[0] if session.user_messages else None
    lines = [
        f"## Request (step {first.step if first is not None else '-'})",
        analyze_sessions._one_line(first.text, limits["request"]) if first is not None else "(no user turn)",
        "",
        "## User turns",
    ]
    later = session.user_messages[1:]
    gaps: dict[int, str] = {}
    # Gap since the agent last did something before this turn (tool call or result timestamps).
    agent_timestamps = sorted({call.ts for call in session.tool_calls} | {res.ts for res in session.tool_results})
    for message in later:
        previous = max((ts for ts in agent_timestamps if ts < message.ts), default=None)
        if previous is not None:
            gaps[message.step] = f"+{int((message.ts - previous).total_seconds())}s after agent activity"
        else:
            gaps[message.step] = "first turn"
    for message in later[: limits["turns"]]:
        flag = " [correction?]" if message.correction_score >= 2 else ""
        summary_text = analyze_sessions._one_line(message.text, limits["turn"])
        lines.append(f'- step {message.step} ({gaps[message.step]}){flag}: "{summary_text}"')
    if len(later) > limits["turns"]:
        lines.append(f"- … {len(later) - limits['turns']} more user turns omitted")
    if not later:
        lines.append("- (none after the request)")
    lines.append("")
    return lines


def _render_packet_failures(session: analyze_sessions.Session) -> list[str]:
    """Render the Failures and Repeats sections of an evidence packet."""
    limits = PACKET_LIMITS
    failures = {
        result.step: result for result in session.failed_commands + session.tool_errors + session.sandbox_blocked
    }
    lines = [f"## Failures ({len(failures)} total, showing up to {limits['failures']})"]
    for step in sorted(failures)[: limits["failures"]]:
        result = failures[step]
        target_text = analyze_sessions._one_line(result.target, 160)
        detail = f"exit {result.exit_code}" if result.exit_code is not None else ""
        detail += f" error: {analyze_sessions._one_line(result.error, 120)}" if result.error else ""
        detail += " [sandbox]" if result.sandbox_block else ""
        line = f"- step {step} · `{target_text}` · {detail.strip() or '-'}"
        if result.excerpt:
            line += f' · output: "{analyze_sessions._one_line(result.excerpt, limits["output"])}"'
        lines.append(line)
    if not failures:
        lines.append("- (none)")
    lines.append("")
    lines.append("## Repeats")
    repeats = [f"`{key}` failed {count}×" for key, count in session.repeated_failures.most_common(8)]
    lines.append("- " + ("; ".join(repeats) if repeats else "no command failed twice"))
    retry_desc = ", ".join(f"{tool} ×{count}" for tool, count in session.retry_tools.most_common()) or "none"
    lines.append(f"- identical consecutive calls: {session.retries} ({retry_desc})")
    lines.append("")
    return lines


def _render_packet_pressure(session: analyze_sessions.Session) -> list[str]:
    """Render the Pressure and Ending sections of an evidence packet."""
    limits = PACKET_LIMITS
    dev_loop = session.dev_loop()
    pressure = session.pressure()
    growth_text = pressure["late_growth_ratio"] if pressure["late_growth_ratio"] is not None else "-"
    ended_red_note = ", ended with a red check" if dev_loop["ended_red"] else ""
    reply_text = analyze_sessions._one_line(session.final_reply, limits["reply"]) or "(none)"
    return [
        "## Pressure",
        (
            f"compactions {session.compactions} · API errors {len(session.api_errors)} · "
            f"sandbox blocks {len(session.sandbox_blocked)} · longest autonomous streak {session.max_streak} "
            f"tool calls · polling calls {session.polls} · "
            f"tokens in/out {session.input_tokens:,}/{session.output_tokens:,}"
        ),
        (
            f"dev loop: {dev_loop['edits']} edits, {dev_loop['checks_run']} verification runs "
            f"({dev_loop['checks_failed']} failed), {dev_loop['edit_fail_cycles']} edit→fail cycles, "
            f"longest run of failing fixes {dev_loop['max_fix_attempts']}{ended_red_note}"
        ),
        (
            f"context: pasted-log user turns {pressure['large_user_messages']} · peak context "
            f"{pressure['peak_context_tokens']:,} tokens · late growth ×{growth_text} · "
            f"files read ≥{READ_CHURN}× {len(pressure['read_churn_files'])} · "
            f"files edited ≥{EDIT_CHURN}× {len(pressure['edit_churn_files'])} · "
            f"turn latency median {pressure['median_turn_seconds']}s p90 {pressure['p90_turn_seconds']}s"
        ),
        "",
        "## Ending",
        f"outcome flag: {session.outcome}",
        f'final reply: "{reply_text}"',
        "",
    ]


def render_packet(session: analyze_sessions.Session) -> str:
    """Render a compact Markdown evidence packet for one session.

    Args:
        session: Parsed conversation session.

    Returns:
        Markdown text containing bounded excerpts and deterministic summaries (never the full transcript).
    """
    started = session.started.astimezone(session.tz).strftime("%Y-%m-%d %H:%M") if session.started is not None else "?"
    lines = [
        f"# Session {session.short_id} · {started} · {session.workspace()} · {session.active_seconds / 60:.0f} min "
        f"active · {len(session.user_messages)} user turns / {len(session.tool_calls)} tool calls",
        f"Brain: {session.brain} · ending flag: {session.outcome} · friction score: {session.friction_score}",
        "",
    ]
    lines.extend(_render_packet_turns(session))
    lines.extend(_render_packet_failures(session))
    lines.extend(_render_packet_pressure(session))
    return "\n".join(lines)


def _packet_priority_key(session: analyze_sessions.Session) -> tuple[int, int, int, str]:
    """Return the primary sort key for selecting evidence packets to label."""
    return (-session.friction_score, -session.non_english_followups, -len(session.user_messages), session.conv_id)


def _non_english_priority_key(session: analyze_sessions.Session) -> tuple[int, int, str]:
    """Return the secondary sort key for promoting capped non-English sessions."""
    return (-session.non_english_followups, -len(session.user_messages), session.conv_id)


def _select_packets(
    candidates: Sequence[analyze_sessions.Session],
    max_label: int,
) -> tuple[list[analyze_sessions.Session], list[analyze_sessions.Session]]:
    """Select up to ``max_label`` sessions to label, keeping a non-English floor when capped.

    Orders by friction first, then non-English follow-up count, user turns, and conversation id. When capped
    (``len(candidates) > max_label`` and ``max_label >= 2``), reserves at least ``ceil(max_label / 4)`` slots for
    sessions with non-English follow-up turns by displacing the lowest-ranked English-only sessions from the tail.
    """
    ordered = sorted(candidates, key=_packet_priority_key)
    limit = max(0, max_label)
    if len(ordered) <= limit or limit <= 1:
        return ordered[:limit], ordered[limit:]
    chosen = ordered[:limit]
    capped = ordered[limit:]
    floor = (limit + 3) // 4
    already_non_english = sum(1 for session in chosen if session.non_english_followups > 0)
    if already_non_english >= floor:
        return chosen, capped
    non_english_capped = sorted(
        (session for session in capped if session.non_english_followups > 0),
        key=_non_english_priority_key,
    )
    needed = min(len(non_english_capped), floor - already_non_english)
    if needed <= 0:
        return chosen, capped
    promoted = non_english_capped[:needed]
    promoted_ids = {session.conv_id for session in promoted}
    english_only_indices = [idx for idx, session in enumerate(chosen) if session.non_english_followups == 0]
    displaced_indices = set(english_only_indices[-needed:])
    displaced = [session for idx, session in enumerate(chosen) if idx in displaced_indices]
    kept = [session for idx, session in enumerate(chosen) if idx not in displaced_indices]
    return kept + promoted, displaced + [session for session in capped if session.conv_id not in promoted_ids]


def _filter_packet_candidates(
    sessions: Sequence[analyze_sessions.Session],
    force: bool,
) -> tuple[list[analyze_sessions.Session], collections.Counter[str]]:
    """Separate sessions needing a new card from trivial and already-fresh sessions."""
    skipped: collections.Counter[str] = collections.Counter()
    candidates: list[analyze_sessions.Session] = []
    for session in sessions:
        if is_trivial(session):
            skipped["trivial"] += 1
        elif card_is_fresh(session) and not force:
            skipped["cached"] += 1
        else:
            candidates.append(session)
    return candidates, skipped


def _write_packet_files(
    chosen: Sequence[analyze_sessions.Session],
    out_dir: pathlib.Path,
) -> list[dict[str, Any]]:
    """Write Markdown packet files to ``out_dir`` and return their ``index.json`` entries."""
    packet_entries: list[dict[str, Any]] = []
    for session in chosen:
        filename = f"{session.conv_id}.md"
        (out_dir / filename).write_text(render_packet(session), encoding="utf-8")
        packet_entries.append(
            {
                "conv_id": session.conv_id,
                "file": filename,
                "friction_score": session.friction_score,
                "workspace": session.workspace(),
                "source": source_stamp(session.path),
            }
        )
    return packet_entries


def write_packets(args: argparse.Namespace) -> str:
    """Write evidence packets for sessions needing a new or refreshed card.

    Args:
        args: Parsed CLI namespace containing window filters, ``out_dir``, ``max_label``, and ``force``.

    Returns:
        A one-line summary describing how many packets were written and skipped.
    """
    sessions = [session for session in analyze_sessions.load_sessions(args) if session.kind == "user"]
    out_dir: pathlib.Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    candidates, skipped = _filter_packet_candidates(sessions, args.force)
    chosen, capped = _select_packets(candidates, args.max_label)
    skipped["capped"] = len(capped)
    index = {
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "window_days": args.days,
        "packets": _write_packet_files(chosen, out_dir),
        "skipped": dict(skipped),
        "eligible": len(sessions) - skipped["trivial"],
    }
    # Keep index.json on one line so read_file stays compact.
    (out_dir / "index.json").write_text(json.dumps(index) + "\n", encoding="utf-8")
    # The in-agent workflow reads only from this directory, so give it the prompt and schema too.
    shutil.copyfile(PROMPT_PATH, out_dir / "prompt.md")
    shutil.copyfile(SCHEMA_PATH, out_dir / "card.schema.json")
    return (
        f"{len(chosen)} packets written to {out_dir} "
        f"(eligible {index['eligible']}, cached {skipped['cached']}, trivial {skipped['trivial']}, "
        f"capped {skipped['capped']}; raise --max-label to include capped sessions)\n"
    )


# --------------------------------------------------------------------------------------------------------------------
# Validation and ingest
# --------------------------------------------------------------------------------------------------------------------
def load_schema() -> dict[str, Any]:
    """Load and return the review-card JSON schema from disk.

    Returns:
        The parsed JSON schema mapping from ``card.schema.json``.
    """
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate(value: Any, schema: Mapping[str, Any], path: str = "$") -> list[str]:
    """Validate ``value`` against the subset of JSON Schema used by ``card.schema.json``.

    Args:
        value: Decoded JSON value to check.
        schema: JSON Schema object for ``value``.
        path: JSONPath-like location prefix used in reported problem strings.

    Returns:
        A list of human-readable validation problem descriptions (empty when valid).
    """
    problems: list[str] = []
    expected = schema.get("type")
    checks = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    if (expected is not None and not isinstance(value, checks[expected])) or (
        expected == "integer" and isinstance(value, bool)
    ):
        return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, str):
        if len(value) > schema.get("maxLength", 10**9):
            problems.append(f"{path}: longer than {schema['maxLength']} chars")
        if len(value) < schema.get("minLength", 0):
            problems.append(f"{path}: shorter than {schema['minLength']} chars")
    if isinstance(value, int) and not isinstance(value, bool) and value < schema.get("minimum", -(10**9)):
        problems.append(f"{path}: below minimum {schema['minimum']}")
    if isinstance(value, list):
        if len(value) > schema.get("maxItems", 10**9):
            problems.append(f"{path}: more than {schema['maxItems']} items")
        for idx, item in enumerate(value):
            problems += validate(item, schema.get("items", {}), f"{path}[{idx}]")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path}: missing {key}")
        if schema.get("additionalProperties") is False:
            problems += [f"{path}: unexpected key {key}" for key in value if key not in props]
        for key, sub_schema in props.items():
            if key in value:
                problems += validate(value[key], sub_schema, f"{path}.{key}")
    return problems


def find_transcript(conv_id: str, brains: Sequence[pathlib.Path]) -> pathlib.Path | None:
    """Resolve the winning transcript for ``conv_id`` across ``brains``.

    Args:
        conv_id: Full conversation identifier.
        brains: Brain directories to search.

    Returns:
        Path to the newest matching transcript file, or None when not found.
    """
    return analyze_sessions.find_transcript(conv_id, brains)


def _ingest_card_file(
    card_file: pathlib.Path,
    schema: Mapping[str, Any],
    index_sources: Mapping[str, dict[str, int]],
    brains: Sequence[pathlib.Path],
    default_model: str | None,
) -> str | None:
    """Validate and persist one card JSON file; return a rejection message or None on success."""
    try:
        raw = json.loads(card_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return f"{card_file.name}: invalid JSON ({exc})"
    card = raw.get("card", raw) if isinstance(raw, dict) else raw
    fallback_id = card.get("conv_id", "") if isinstance(card, dict) else ""
    conv_id = card_file.stem if len(card_file.stem) >= 8 else fallback_id
    if isinstance(card, dict):
        card["conv_id"] = conv_id  # The file name is authoritative.
    problems = validate(card, schema)
    if problems:
        return f"{card_file.name}: " + "; ".join(problems[:4])
    source = (raw.get("source") if isinstance(raw, dict) else None) or index_sources.get(conv_id)
    if not source:
        transcript = find_transcript(conv_id, brains)
        source = source_stamp(transcript) if transcript is not None else {}
    entry = {
        "card": card,
        "source": source,
        "labelled_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "model": (raw.get("model") if isinstance(raw, dict) else None) or default_model,
    }
    (CARDS_DIR / f"{conv_id}.json").write_text(json.dumps(entry, indent=1) + "\n", encoding="utf-8")
    return None


def ingest(args: argparse.Namespace) -> str:
    """Validate card files and store them in the cache with their source stamps.

    Args:
        args: Parsed CLI namespace containing ``cards_dir``, ``index``, ``model``, and ``brain``.

    Returns:
        A summary reporting how many cards were stored and listing up to 20 rejections.
    """
    schema = load_schema()
    CARDS_DIR.mkdir(parents=True, exist_ok=True)
    index_sources: dict[str, dict[str, int]] = {}
    if args.index is not None and args.index.is_file():
        for packet in json.loads(args.index.read_text(encoding="utf-8")).get("packets", []):
            index_sources[packet["conv_id"]] = packet["source"]
    brains = args.brain or analyze_sessions.default_brains(include_cli=True)
    stored = 0
    rejected: list[str] = []
    for card_file in sorted(args.cards_dir.glob("*.json")):
        rejection = _ingest_card_file(card_file, schema, index_sources, brains, args.model)
        if rejection is not None:
            rejected.append(rejection)
        else:
            stored += 1
    lines = [f"stored {stored} card(s) in {analyze_sessions._tilde(CARDS_DIR)}; rejected {len(rejected)}"]
    lines += [f"  - {item}" for item in rejected[:20]]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------------------------------------
# Headless labelling (agy --print)
# --------------------------------------------------------------------------------------------------------------------
def _looks_like_card(value: Any) -> bool:
    return isinstance(value, dict) and "blockers" in value and "outcome" in value


def _find_card(value: Any, depth: int = 0) -> dict[str, Any] | None:
    """Search depth-first for the card inside whatever wrapper the runner printed."""
    if depth > 4:
        return None
    if _looks_like_card(value):
        return value
    if isinstance(value, dict):
        for inner in value.values():
            found = _find_card(inner, depth + 1)
            if found is not None:
                return found
    elif isinstance(value, str) and "{" in value:
        try:
            return _find_card(json.loads(value), depth + 1)
        except json.JSONDecodeError:
            match = re.search(r"\{[\s\S]*\}", value)
            if match is not None and match.group(0) != value:
                return _find_card(match.group(0), depth + 1)
    return None


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Find the card inside agy's output envelope (``structured_output`` or ``response``) or raw JSON text."""
    return _find_card(text)


def _denied_actions(stdout: str) -> str:
    try:
        return ", ".join(entry.get("action", "?") for entry in json.loads(stdout).get("denied_actions", []))
    except (json.JSONDecodeError, AttributeError):
        return ""


class _InvalidModelError(RuntimeError):
    """The agy CLI rejected the requested model identifier."""


def _build_agy_command(args: argparse.Namespace, prompt_text: str) -> list[str]:
    """Build the ``agy --print`` command line for a single labelling attempt."""
    cmd = [
        args.agy,
        "--print",
        prompt_text,
        "--output-format",
        "json",
        "--json-schema",
        str(SCHEMA_PATH),
        "--model",
        args.model,
        "--disable-slash-commands",
    ]
    if args.effort:
        cmd += ["--effort", args.effort]  # Not accepted by every model, so opt-in.
    if args.print_timeout:
        cmd += ["--print-timeout", args.print_timeout]
    return cmd


def _write_labelled_card(
    out_dir: pathlib.Path,
    conv_id: str,
    card: Mapping[str, Any],
    model: str,
    source: Any,
) -> None:
    """Persist one labelled card payload as formatted JSON in ``out_dir``."""
    payload = {"card": {**card, "conv_id": conv_id}, "model": model, "source": source}
    (out_dir / f"{conv_id}.json").write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")


def _label_one(
    packet: Mapping[str, Any],
    packets_dir: pathlib.Path,
    out_dir: pathlib.Path,
    prompt: str,
    args: argparse.Namespace,
    abort: threading.Event | None = None,
) -> tuple[bool, str]:
    if abort is not None and abort.is_set():
        return False, ""
    conv_id = packet["conv_id"]
    text = (packets_dir / packet["file"]).read_text(encoding="utf-8")
    full_prompt = f"{analyze_sessions.TOOLING_MARKER} {conv_id}\n\n{prompt}\n\nPACKET:\n{text}"
    retry_suffix = "\n\nYour previous attempt produced no JSON. Do not call tools. Reply with the JSON object only."
    last_error = ""
    for attempt in (1, 2):
        if abort is not None and abort.is_set():
            return False, ""
        prompt_text = full_prompt + (retry_suffix if attempt == 2 else "")
        cmd = _build_agy_command(args, prompt_text)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=args.timeout)
        if proc.returncode != 0:
            if "invalid model selection" in f"{proc.stderr}\n{proc.stdout}".lower():
                if abort is not None:
                    abort.set()
                raise _InvalidModelError(args.model)
            last_error = f"agy exited {proc.returncode}: {analyze_sessions._one_line(proc.stderr or proc.stdout, 200)}"
            continue
        card = _extract_json_object(proc.stdout)
        if card is not None:
            _write_labelled_card(out_dir, conv_id, card, args.model, packet.get("source"))
            return True, f"{conv_id[:8]}: ok" + (" (retry)" if attempt == 2 else "")
        denied = _denied_actions(proc.stdout)
        last_error = "no JSON card in agy output" + (f" (denied tool calls: {denied})" if denied else "")
    return False, f"{conv_id[:8]}: {last_error}"


def label_one(
    packet: Mapping[str, Any],
    packets_dir: pathlib.Path,
    out_dir: pathlib.Path,
    prompt: str,
    args: argparse.Namespace,
) -> str:
    """Label a single evidence packet via ``agy --print`` and return its status line.

    Args:
        packet: Entry from ``index.json`` describing the packet file and source stamp.
        packets_dir: Directory containing the rendered packet Markdown files.
        out_dir: Directory where the labelled card JSON file should be written.
        prompt: Base prompt text from ``review-card-prompt.md``.
        args: Parsed CLI namespace configuring the ``agy`` binary, model, and timeouts.

    Returns:
        A single-line status message for the packet.
    """
    return _label_one(packet, packets_dir, out_dir, prompt, args)[1]


def card_file_is_current(path: pathlib.Path, source: Mapping[str, int] | None) -> bool:
    """Return whether a staged card file matches the given transcript source stamp.

    Args:
        path: Path to a staged ``<conv_id>.json`` card file.
        source: Expected transcript identity mapping (``mtime_ns`` and ``size``).

    Returns:
        True when ``path`` exists, parses as JSON, and records an equal ``source``.
    """
    if not path.is_file():
        return False
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("source") == source
    except (OSError, json.JSONDecodeError, AttributeError):
        return False


@contextlib.contextmanager
def _label_lock() -> Iterator[str | None]:
    """Acquire an exclusive PID lock file for headless labelling runs.

    Returns:
        A context manager yielding a user-facing blocked message when another live process
        holds the lock, or None once this process owns the lock (cleaned up on exit).
    """
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    if LOCK_FILE.is_file():
        try:
            other_pid = int(LOCK_FILE.read_text(encoding="utf-8").strip() or 0)
            if other_pid > 0:
                os.kill(other_pid, 0)  # Raises when the process is gone.
                yield (
                    f"another labelling run (pid {other_pid}) is active; "
                    f"wait for it or remove {analyze_sessions._tilde(LOCK_FILE)}\n"
                )
                return
        except (OSError, ValueError):
            pass  # Stale lock.
    LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
    try:
        yield None
    finally:
        LOCK_FILE.unlink(missing_ok=True)


def label(args: argparse.Namespace) -> tuple[str, int]:
    """Label every packet in the index with ``agy --print`` in parallel.

    Args:
        args: Parsed CLI namespace containing ``packets``, ``out``, ``agy``, ``model``, and concurrency options.

    Returns:
        A tuple ``(output_text, exit_code)`` suitable for writing to stdout and exiting the CLI.
    """
    if shutil.which(args.agy) is None:
        return f"{args.agy} not found on PATH; label inside the agent with the run_workflow fan-out instead\n", 1
    with _label_lock() as blocked:
        if blocked is not None:
            return blocked, 1
        return _label_all(args)


def _run_label_pool(
    todo: Sequence[Mapping[str, Any]],
    prompt: str,
    args: argparse.Namespace,
) -> tuple[list[str], int, int, bool]:
    """Execute parallel labelling tasks and return ``(lines, produced, failed, aborted)``."""
    lines: list[str] = []
    abort = threading.Event()
    produced = 0
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(_label_one, packet, args.packets, args.out, prompt, args, abort) for packet in todo]
        for future in concurrent.futures.as_completed(futures):
            if future.cancelled():
                continue
            try:
                succeeded, line = future.result()
            except _InvalidModelError:
                abort.set()
                for pending_future in futures:
                    pending_future.cancel()
                break
            except (subprocess.TimeoutExpired, OSError) as exc:
                failed += 1
                lines.append(f"labelling failed: {exc}")
                continue
            if abort.is_set() and not line:
                continue
            lines.append(line)
            if succeeded:
                produced += 1
            else:
                failed += 1
    return lines, produced, failed, abort.is_set()


def _label_all(args: argparse.Namespace) -> tuple[str, int]:
    index = json.loads((args.packets / "index.json").read_text(encoding="utf-8"))
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    args.out.mkdir(parents=True, exist_ok=True)
    todo = [
        packet
        for packet in index["packets"]
        if args.force or not card_file_is_current(args.out / f"{packet['conv_id']}.json", packet.get("source"))
    ]
    lines = [f"labelling {len(todo)} packet(s) with {args.agy} --print, {args.jobs} in parallel, model {args.model}"]
    pool_lines, produced, failed, aborted = _run_label_pool(todo, prompt, args)
    lines.extend(pool_lines)
    if aborted:
        sys.stderr.write(f"label: agy does not accept --model {args.model}; run 'agy models' and pass --model <id>\n")
        return "\n".join(lines) + "\n", 1
    if todo and produced == 0:
        sys.stderr.write(f"label: no card produced ({failed} packet(s) failed)\n")
        return "\n".join(lines) + "\n", 1
    lines.append(f"done; now run: review_cards.py ingest {args.out} --index {args.packets / 'index.json'}")
    return "\n".join(lines) + "\n", 0


# --------------------------------------------------------------------------------------------------------------------
# Recurrence engine
# --------------------------------------------------------------------------------------------------------------------
def content_tokens(text: str) -> frozenset[str]:
    """Extract normalized content tokens: ASCII identifiers, CJK/Kana bigrams, and non-ASCII words.

    Args:
        text: Input phrase or standing instruction.

    Returns:
        A frozenset of lowercase content tokens with English stopwords removed.
    """
    lowered = text.lower()
    tokens: set[str] = set()
    for match in analyze_sessions._CJK_UNSPACED_RE.finditer(lowered):
        tokens.update(analyze_sessions.cjk_bigrams(match.group(0)))
    without_cjk = analyze_sessions._CJK_UNSPACED_RE.sub(" ", lowered)

    def _consume_non_ascii(match: re.Match[str]) -> str:
        word = match.group(0)
        if analyze_sessions.has_non_ascii_letters(word):
            tokens.add(word)
            return " "
        return word

    ascii_only = _UNICODE_WORD_RE.sub(_consume_non_ascii, without_cjk)
    tokens.update(word for word in _ASCII_TOKEN_RE.findall(ascii_only) if word not in STOPWORDS and len(word) > 1)
    return frozenset(tokens)


def similarity(left: frozenset[str], right: frozenset[str]) -> float:
    """Compute Jaccard similarity between two token sets, treating containment as 1.0 for phrases >= 3 tokens.

    Args:
        left: First normalized token set.
        right: Second normalized token set.

    Returns:
        Similarity score in ``[0.0, 1.0]``.
    """
    if not left or not right:
        return 0.0
    intersection = len(left & right)
    if min(len(left), len(right)) >= 3 and (left <= right or right <= left):
        return 1.0  # One phrasing contains the other.
    return intersection / len(left | right)


class Cluster:
    """Group of near-identical texts across sessions using single linkage against individual members.

    Attributes:
        label: Shortest representative phrasing seen in the cluster.
        member_tokens: Content token sets for every text added to the cluster.
        sessions: Distinct conversation IDs supporting this cluster.
        count: Total number of mentions grouped into this cluster.
        meta: Metadata mappings attached to each mention.
    """

    def __init__(self, text: str, conv_id: str, meta: Mapping[str, Any]) -> None:
        """Initialize a single-member cluster."""
        self.label = text
        self.member_tokens: list[frozenset[str]] = [content_tokens(text)]
        self.sessions: set[str] = {conv_id}
        self.count = 1
        self.meta: list[Mapping[str, Any]] = [meta]

    def add(self, text: str, conv_id: str, meta: Mapping[str, Any]) -> None:
        """Add a matching phrasing, session ID, and metadata entry to the cluster.

        Args:
            text: Phrasing to merge into this cluster.
            conv_id: Conversation ID where ``text`` appeared.
            meta: Associated metadata mapping for this mention.
        """
        self.sessions.add(conv_id)
        self.count += 1
        self.meta.append(meta)
        if len(text) < len(self.label):
            self.label = text  # Shortest phrasing is the cleanest label.
        self.member_tokens.append(content_tokens(text))

    def score(self, tokens: frozenset[str]) -> float:
        """Return the highest similarity between ``tokens`` and any existing cluster member.

        Args:
            tokens: Content tokens for a candidate phrasing.

        Returns:
            Maximum member similarity so a growing cluster cannot drift beyond single-member support.
        """
        return max(similarity(tokens, member) for member in self.member_tokens)

    @property
    def support(self) -> int:
        """Number of distinct sessions supporting this cluster."""
        return len(self.sessions)


def cluster_texts(items: Sequence[tuple[str, str, Mapping[str, Any]]]) -> list[Cluster]:
    """Group texts greedily by content-word overlap.

    Args:
        items: Sequence of ``(text, conv_id, meta)`` tuples to cluster.

    Returns:
        Clusters ordered by descending session support, descending mention count, and label.
    """
    clusters: list[Cluster] = []
    for text, conv_id, meta in sorted(items, key=lambda item: len(item[0])):
        tokens = content_tokens(text)
        best: Cluster | None = None
        best_score = 0.0
        for cluster in clusters:
            score = cluster.score(tokens)
            if score > best_score:
                best, best_score = cluster, score
        if best is not None and best_score >= CLUSTER_THRESHOLD:
            best.add(text, conv_id, meta)
        else:
            clusters.append(Cluster(text, conv_id, meta))
    return sorted(clusters, key=lambda cluster: (-cluster.support, -cluster.count, cluster.label))


def _majority(values: Sequence[str]) -> str:
    return collections.Counter(values).most_common(1)[0][0] if values else ""


def _load_cards(users: Sequence[analyze_sessions.Session]) -> tuple[dict[str, dict[str, Any]], int, int]:
    """Load schema-valid cached cards by conversation ID, plus stale and invalid counts."""
    schema = load_schema()
    cards: dict[str, dict[str, Any]] = {}
    stale = 0
    invalid = 0
    for session in users:
        entry = cached_card(session.conv_id)
        if entry is None or not isinstance(entry.get("card"), dict):
            continue
        if validate(entry["card"], schema):
            invalid += 1  # A malformed cached card is skipped, never allowed to break the digest.
            continue
        cards[session.conv_id] = entry["card"]
        if entry.get("source") != source_stamp(session.path):
            stale += 1
    return cards, stale, invalid


def valid_cards(sessions: Sequence[analyze_sessions.Session]) -> dict[str, dict[str, Any]]:
    """Return schema-valid cached cards for user and subagent sessions keyed by conversation ID.

    Args:
        sessions: Parsed sessions to check against the local card cache.

    Returns:
        A dict mapping conversation IDs to validated card objects (including stale cards).
    """
    return _load_cards([session for session in sessions if session.kind in ("user", "subagent")])[0]


def _empty_blocker_slot() -> dict[str, Any]:
    """Return a fresh aggregation bucket for a blocker type."""
    return {"count": 0, "weighted": 0, "sessions": [], "details": []}


def _empty_fix_slot() -> dict[str, Any]:
    """Return a fresh aggregation bucket for fix candidates grouped by blocker type."""
    return {"sessions": set(), "mechanisms": collections.Counter(), "candidates": []}


def _record_card_blockers(
    conv_id: str,
    card: Mapping[str, Any],
    blockers: MutableMapping[str, dict[str, Any]],
) -> None:
    """Fold one card's blockers into the aggregated ``blockers`` table."""
    short_id = conv_id[:8]
    for blocker in card["blockers"]:
        slot = blockers[blocker["type"]]
        slot["count"] += 1
        slot["weighted"] += COST_WEIGHT[blocker["cost"]]
        if short_id not in slot["sessions"]:
            slot["sessions"].append(short_id)
        if len(slot["details"]) < 3:
            slot["details"].append(f"{short_id}#{blocker['step']}: {blocker['detail']}")


def _record_card_fixes(
    conv_id: str,
    card: Mapping[str, Any],
    fixes_by_type: MutableMapping[str, dict[str, Any]],
) -> None:
    """Fold one card's fix candidates into ``fixes_by_type`` keyed by linked blocker type."""
    short_id = conv_id[:8]
    card_blockers = card["blockers"]
    for fix_candidate in card["fix_candidates"]:
        blocker_types = {
            card_blockers[idx]["type"] for idx in fix_candidate["blockers"] if 0 <= idx < len(card_blockers)
        } or {"unlinked"}
        for blocker_type in blocker_types:
            slot = fixes_by_type[blocker_type]
            slot["sessions"].add(short_id)
            slot["mechanisms"][fix_candidate["mechanism"]] += 1
            if len(slot["candidates"]) < 3:
                slot["candidates"].append(
                    f"[{fix_candidate['mechanism']}/{fix_candidate['scope']}] {fix_candidate['text']}"
                )


def _accumulate_card_stats(cards: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate counters, blockers, instructions, fix candidates, and worked-well notes across cards."""
    outcomes: collections.Counter[str] = collections.Counter()
    kinds: collections.Counter[str] = collections.Counter()
    confidence: collections.Counter[str] = collections.Counter()
    effort: collections.Counter[str] = collections.Counter()
    blockers: dict[str, dict[str, Any]] = collections.defaultdict(_empty_blocker_slot)
    instructions: list[tuple[str, str, Mapping[str, Any]]] = []
    fixes_by_type: dict[str, dict[str, Any]] = collections.defaultdict(_empty_fix_slot)
    worked_well: list[tuple[str, str]] = []
    for conv_id, card in cards.items():
        outcomes[card["outcome"]] += 1
        kinds[card["task"]["kind"]] += 1
        confidence[card["confidence"]] += 1
        effort.update(card["user_effort"])
        if card.get("worked_well"):
            worked_well.append((conv_id[:8], card["worked_well"]))
        _record_card_blockers(conv_id, card, blockers)
        if card["confidence"] != "low":
            for instruction in card["standing_instructions"]:
                instructions.append((instruction["text"], conv_id, {"scope": instruction["scope"]}))
        _record_card_fixes(conv_id, card, fixes_by_type)
    return {
        "outcomes": outcomes,
        "kinds": kinds,
        "confidence": confidence,
        "effort": effort,
        "blockers": blockers,
        "instructions": instructions,
        "fixes_by_type": fixes_by_type,
        "worked_well": worked_well,
    }


def _build_cards_summary(
    users: Sequence[analyze_sessions.Session],
    cards: Mapping[str, Mapping[str, Any]],
    stale: int,
    invalid: int,
    stats: Mapping[str, Any],
) -> dict[str, Any]:
    """Assemble the final JSON-serializable review-card summary payload."""
    trivial = sum(1 for session in users if is_trivial(session))
    blockers: dict[str, dict[str, Any]] = stats["blockers"]
    sides: collections.Counter[str] = collections.Counter()
    for blocker_type, slot in blockers.items():
        sides[BLOCKER_SIDE.get(blocker_type, "agent")] += slot["weighted"]
    instruction_clusters = cluster_texts(stats["instructions"])
    labelled_user_msgs = sum(len(session.user_messages) for session in users if session.conv_id in cards)
    effort: collections.Counter[str] = stats["effort"]
    return {
        "coverage": {
            "labelled": len(cards),
            "labelled_user_messages": labelled_user_msgs,
            "eligible": len(users) - trivial,
            "trivial": trivial,
            "stale": stale,
            "invalid_cached": invalid,
            "low_confidence": stats["confidence"]["low"],
        },
        "corrections_per_100_user_msgs": analyze_sessions._rate(effort.get("corrections", 0), labelled_user_msgs, 100),
        "outcomes": dict(stats["outcomes"]),
        "task_kinds": dict(stats["kinds"].most_common()),
        "user_effort": dict(effort),
        "blockers": [
            {"type": blocker_type, "side": BLOCKER_SIDE.get(blocker_type, "agent"), **slot}
            for blocker_type, slot in sorted(blockers.items(), key=lambda entry: -entry[1]["weighted"])
        ],
        "sides": dict(sides),
        "standing_instructions": [
            {
                "text": cluster.label,
                "support": cluster.support,
                "mentions": cluster.count,
                "sessions": sorted(conv_id[:8] for conv_id in cluster.sessions)[:5],
                "scope": _majority([meta["scope"] for meta in cluster.meta]),
            }
            for cluster in instruction_clusters[:15]
        ],
        "fix_candidates": [
            {
                "blocker_type": blocker_type,
                "support": len(slot["sessions"]),
                "sessions": sorted(slot["sessions"])[:5],
                "mechanisms": dict(slot["mechanisms"].most_common()),
                "candidates": slot["candidates"],
            }
            for blocker_type, slot in sorted(
                stats["fixes_by_type"].items(), key=lambda entry: -len(entry[1]["sessions"])
            )
        ],
        "worked_well": stats["worked_well"][:5],
    }


def summarize_cards(sessions: Sequence[analyze_sessions.Session]) -> dict[str, Any] | None:
    """Aggregate cached review cards for user sessions in ``sessions``.

    Args:
        sessions: Parsed sessions in the reporting window.

    Returns:
        An aggregated summary dict, or None when no valid cached card exists yet.
    """
    users = [session for session in sessions if session.kind == "user"]
    cards, stale, invalid = _load_cards(users)
    if not cards:
        return None
    stats = _accumulate_card_stats(cards)
    return _build_cards_summary(users, cards, stale, invalid, stats)


def _render_blockers_section(summary: Mapping[str, Any]) -> list[str]:
    """Render the blockers table and weighted cost-by-side line."""
    rows = [
        [
            blocker["type"],
            blocker["side"],
            blocker["count"],
            blocker["weighted"],
            ", ".join(f"`{short_id}`" for short_id in blocker["sessions"][:5]),
            " / ".join(blocker["details"][:2]),
        ]
        for blocker in summary["blockers"]
    ]
    sides_line = ", ".join(f"{side} {weight}" for side, weight in summary["sides"].items())
    return [
        "Blockers by type (weighted cost: low 1 · medium 2 · high 3):\n",
        analyze_sessions._table(["Type", "Side", "Count", "Weighted", "Sessions", "Examples"], rows),
        f"\nWeighted cost by side: {sides_line}\n",
    ]


def _render_instructions_section(summary: Mapping[str, Any]) -> list[str]:
    """Render the clustered standing-instructions table."""
    rows = [
        [
            cluster["support"],
            cluster["mentions"],
            cluster["scope"],
            cluster["text"],
            ", ".join(f"`{short_id}`" for short_id in cluster["sessions"]),
        ]
        for cluster in summary["standing_instructions"]
    ]
    return [
        "\nStanding instructions you gave (clustered; support = distinct sessions):\n",
        analyze_sessions._table(["Support", "Mentions", "Scope", "Instruction", "Sessions"], rows),
    ]


def _render_fix_candidates_section(summary: Mapping[str, Any]) -> list[str]:
    """Render the fix-candidates table grouped by blocker type."""
    rows = [
        [
            candidate["blocker_type"],
            candidate["support"],
            ", ".join(f"{mechanism} {count}" for mechanism, count in candidate["mechanisms"].items()),
            " / ".join(analyze_sessions._one_line(text, 160) for text in candidate["candidates"][:2]),
            ", ".join(f"`{short_id}`" for short_id in candidate["sessions"]),
        ]
        for candidate in summary["fix_candidates"]
    ]
    return [
        "\nFix candidates proposed by the cards, grouped by the blocker type they address "
        "(support = sessions proposing a fix for that type):\n",
        analyze_sessions._table(["Blocker type", "Support", "Mechanisms", "Sample candidates", "Sessions"], rows),
    ]


def render_sections(summary: Mapping[str, Any]) -> str:
    """Render Markdown tables for the digest's judged-evidence section.

    Args:
        summary: Aggregated card summary produced by ``summarize_cards``.

    Returns:
        Markdown text for section 8 of the evidence digest.
    """
    coverage = summary["coverage"]
    outcomes_text = ", ".join(f"{name} {count}" for name, count in summary["outcomes"].items())
    kinds_text = ", ".join(f"{name} {count}" for name, count in summary["task_kinds"].items())
    effort_text = ", ".join(f"{name} {count}" for name, count in summary["user_effort"].items())
    out = [
        f"Cards: **{coverage['labelled']} of {coverage['eligible']} eligible sessions labelled** "
        f"({coverage['trivial']} trivial sessions skipped, {coverage['stale']} cards stale, "
        f"{coverage['low_confidence']} low confidence). "
        "Cards are model judgements over evidence packets; counts below are deterministic over those cards.\n",
        f"Outcomes: {outcomes_text} · Task kinds: {kinds_text} · User effort: {effort_text}\n",
    ]
    out.extend(_render_blockers_section(summary))
    out.extend(_render_instructions_section(summary))
    out.extend(_render_fix_candidates_section(summary))
    if summary["worked_well"]:
        worked_text = "; ".join(f"`{short_id}` {text}" for short_id, text in summary["worked_well"])
        out.append(f"\nWorked well: {worked_text}\n")
    return "\n".join(out)


def status(args: argparse.Namespace) -> str:
    """Return a JSON or plain-text coverage report for cached review cards in the window.

    Args:
        args: Parsed CLI namespace with window and workspace filters.

    Returns:
        Pretty-printed JSON coverage stats, or a plain-text status line when no cards exist yet.
    """
    sessions = analyze_sessions.load_sessions(args)
    summary = summarize_cards(sessions)
    if summary is None:
        users = [session for session in sessions if session.kind == "user"]
        trivial = sum(1 for session in users if is_trivial(session))
        return f"no cards yet; {len(users) - trivial} eligible sessions in the window ({trivial} trivial)\n"
    return json.dumps(summary["coverage"], indent=2) + "\n"


# --------------------------------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    """Build and return the argument parser for the ``review_cards.py`` CLI."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.set_defaults(verbose=False, brain=None, started_since=None, include_cli=False)
    common = argparse.ArgumentParser(add_help=False)
    common.set_defaults(started_since=None)
    common.add_argument("--days", type=int, default=30, help="look-back window in days (0 = all time)")
    common.add_argument("--since", help="start date YYYY-MM-DD (overrides --days)")
    common.add_argument("--until", help="end date YYYY-MM-DD (inclusive)")
    common.add_argument("--brain", type=pathlib.Path, action="append", help="brain directory to scan (repeatable)")
    common.add_argument("--workspace", help="only sessions whose inferred workspace contains this text")
    common.add_argument("--include-subagents", action="store_true")
    common.add_argument(
        "--include-cli",
        action="store_true",
        help="include ~/.gemini/antigravity-cli/brain sessions, including headless agy --print runs",
    )
    common.add_argument("-v", "--verbose", action="store_true")

    sub = parser.add_subparsers(dest="mode", required=True)
    packets_parser = sub.add_parser(
        "packets", parents=[common], help="write evidence packets for sessions needing a card"
    )
    packets_parser.add_argument("--out-dir", type=pathlib.Path, required=True)
    packets_parser.add_argument("--max-label", type=int, default=60, help="cap per run, highest friction first")
    packets_parser.add_argument("--force", action="store_true", help="re-label sessions that already have a fresh card")

    ingest_parser = sub.add_parser("ingest", help="validate and cache card files")
    ingest_parser.add_argument("cards_dir", type=pathlib.Path)
    ingest_parser.add_argument(
        "--index",
        type=pathlib.Path,
        help="packets/index.json (source stamps); found automatically if omitted",
    )
    ingest_parser.add_argument("--model", default=None, help="model name to record when the card file does not say")
    ingest_parser.add_argument("--brain", type=pathlib.Path, action="append")

    label_parser = sub.add_parser("label", help="headless labelling with agy --print (cron use)")
    label_parser.add_argument("--packets", type=pathlib.Path, required=True)
    label_parser.add_argument("--out", type=pathlib.Path, required=True)
    label_parser.add_argument("--agy", default="agy", help="agy binary")
    label_parser.add_argument(
        "--model",
        default=DEFAULT_LABEL_MODEL,
        help="measured 2026-11-20: ~160 s per card at 4 parallel (default: %(default)s)",
    )
    label_parser.add_argument("--effort", default=None, help="reasoning effort flag, only for models that accept it")
    label_parser.add_argument("--jobs", type=int, default=4, help="parallel agy processes (default: %(default)s)")
    label_parser.add_argument("--timeout", type=int, default=600, help="seconds per packet")
    label_parser.add_argument("--print-timeout", default="5m", help="agy --print-timeout value")
    label_parser.add_argument("--force", action="store_true")

    sub.add_parser("status", parents=[common], help="card coverage for the window")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ``review_cards.py`` CLI and return a process exit code.

    Args:
        argv: Optional sequence of CLI argument strings; defaults to ``sys.argv[1:]``.

    Returns:
        Zero on success, or a non-zero exit code on failure.
    """
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    if args.mode in ("packets", "status"):
        args.brain = args.brain or analyze_sessions.default_brains(include_cli=args.include_cli)
    elif args.mode == "ingest":
        # Always search the CLI brain so cards produced by `packets --include-cli` find their transcripts.
        args.brain = args.brain or analyze_sessions.default_brains(include_cli=True)
    exit_code = 0
    if args.mode == "packets":
        text = write_packets(args)
    elif args.mode == "ingest":
        if args.index is None:
            guess = args.cards_dir.parent / "packets" / "index.json"
            args.index = guess if guess.is_file() else None
        text = ingest(args)
    elif args.mode == "label":
        text, exit_code = label(args)
    else:
        text = status(args)
    sys.stdout.write(text)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
