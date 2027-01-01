"""Session scope helpers: parent chains, exclusions, brain registry, coverage, and snapshot keys.

Kept free of ``isinstance`` checks against ``analyze_sessions`` classes so it works whether
``analyze_sessions.py`` runs as ``__main__`` or is imported as a module.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import pathlib
import shlex
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

SNAPSHOT_SCHEMA = 2
BRAINS_FILE_NAME = "brains.txt"


def parent_key(session: Any) -> str:
    """Return the parent conversation ID portion before any ``/`` suffix, or empty string."""
    return (getattr(session, "parent_id", None) or "").split("/", 1)[0]


def parent_chain(session: Any, by_id: Mapping[str, Any]) -> list[str]:
    """Return ancestor conversation IDs from immediate parent up to root, stopping on cycles."""
    chain: list[str] = []
    seen = {session.conv_id}
    current = session
    while True:
        pid = parent_key(current)
        if not pid or pid in seen:
            break
        parent = by_id.get(pid)
        if parent is None:
            chain.append(pid)
            break
        seen.add(parent.conv_id)
        chain.append(parent.conv_id)
        current = parent
    return chain


def build_parent_chains(sessions: Sequence[Any]) -> dict[str, list[str]]:
    """Build a mapping from conversation ID to ancestor ID chain over all parsed sessions."""
    by_id = {session.conv_id: session for session in sessions}
    return {session.conv_id: parent_chain(session, by_id) for session in sessions}


def infer_out_dir_exclusions(out_dir: pathlib.Path, brains: Sequence[pathlib.Path]) -> set[str]:
    """Return conversation IDs implied when ``out_dir`` lies under ``<brain>/<conv_id>/``."""
    resolved_out = out_dir.expanduser().resolve()
    excluded: set[str] = set()
    for brain in brains:
        try:
            rel = resolved_out.relative_to(brain.expanduser().resolve())
        except ValueError:
            continue
        if rel.parts:
            excluded.add(rel.parts[0])
    return excluded


def is_excluded(
    conv_id: str,
    chain: Sequence[str],
    *,
    prefixes: Sequence[str],
    exact_ids: Collection[str],
) -> bool:
    """Return whether ``conv_id`` or any ancestor in ``chain`` matches an exclusion rule."""
    if not prefixes and not exact_ids:
        return False
    lineage = (conv_id, *chain)
    for member in lineage:
        if member in exact_ids:
            return True
        if any(member.startswith(prefix) for prefix in prefixes if prefix):
            return True
    return False


def read_registered_brains(state_dir: pathlib.Path) -> list[pathlib.Path]:
    """Read absolute brain paths from ``<state_dir>/brains.txt``, ignoring blanks and ``#`` comments."""
    registry = state_dir / BRAINS_FILE_NAME
    if not registry.is_file():
        return []
    paths: list[pathlib.Path] = []
    for raw_line in registry.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        paths.append(pathlib.Path(stripped))
    return paths


def register_brain(state_dir: pathlib.Path, directory: pathlib.Path) -> tuple[bool, pathlib.Path]:
    """Append ``directory`` (resolved absolute path) to ``brains.txt`` if not already present.

    Returns:
        ``(added, resolved_path)`` where ``added`` is False when already registered.
    """
    resolved = directory.expanduser().resolve()
    existing = read_registered_brains(state_dir)
    if any(item.expanduser().resolve() == resolved for item in existing):
        return False, resolved
    state_dir.mkdir(parents=True, exist_ok=True)
    registry = state_dir / BRAINS_FILE_NAME
    lines = registry.read_text(encoding="utf-8").splitlines() if registry.is_file() else []
    lines.append(str(resolved))
    registry.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True, resolved


def _discovered_gemini_brains(state_dir: pathlib.Path) -> list[pathlib.Path]:
    gemini_dir = state_dir.parent
    if not gemini_dir.is_dir():
        return []
    try:
        entries = sorted(gemini_dir.glob("*/brain"))
    except OSError:
        return []
    return [entry for entry in entries if entry.is_dir()]


def known_brains(
    scanned: Sequence[pathlib.Path],
    *,
    default_brains: Sequence[pathlib.Path],
    cli_brain: pathlib.Path,
    state_dir: pathlib.Path,
) -> list[pathlib.Path]:
    """Return deduplicated known brain directories preserving discovery order."""
    candidates = [
        *scanned,
        *default_brains,
        cli_brain,
        *_discovered_gemini_brains(state_dir),
        *read_registered_brains(state_dir),
    ]
    seen: set[pathlib.Path] = set()
    ordered: list[pathlib.Path] = []
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        ordered.append(resolved)
    return ordered


def brain_stat_summary(
    brain_dir: pathlib.Path,
    *,
    since: datetime.datetime | None,
    until: datetime.datetime | None,
    started_since: datetime.datetime | None,
    transcript_rel: pathlib.Path,
) -> tuple[int, int, str | None]:
    """Inspect a brain directory with ``stat`` only.

    Returns:
        ``(total_transcripts, changed_in_window, newest_activity_iso)``.
    """
    total = 0
    changed = 0
    newest: datetime.datetime | None = None
    try:
        entries = list(brain_dir.iterdir())
    except OSError:
        return 0, 0, None
    for conv_dir in entries:
        transcript = conv_dir / transcript_rel
        try:
            stat = transcript.stat()
        except OSError:
            continue
        total += 1
        mtime_dt = datetime.datetime.fromtimestamp(stat.st_mtime, tz=datetime.UTC)
        if newest is None or mtime_dt > newest:
            newest = mtime_dt
        in_window = (
            (since is None or mtime_dt >= since)
            and (until is None or mtime_dt <= until)
            and (started_since is None or mtime_dt >= started_since)
        )
        if in_window:
            changed += 1
    return total, changed, newest.isoformat(timespec="seconds") if newest is not None else None


def _hint_for_brain(resolved: pathlib.Path, cli_brain: pathlib.Path) -> str:
    if resolved == cli_brain.expanduser().resolve():
        return "--include-cli"
    return f"--brain {shlex.quote(str(resolved))}"


def build_coverage_brains_and_warnings(
    scanned: Sequence[pathlib.Path],
    sessions_in_window: Sequence[Any],
    *,
    default_brains: Sequence[pathlib.Path],
    cli_brain: pathlib.Path,
    state_dir: pathlib.Path,
    since: datetime.datetime | None,
    until: datetime.datetime | None,
    started_since: datetime.datetime | None,
    transcript_rel: pathlib.Path,
    display_path: Callable[[pathlib.Path | str], str],
    warn_if_empty: Collection[pathlib.Path] = (),
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build ``coverage.brains`` rows and ``coverage.warnings`` lines keyed by resolved brain path."""
    scanned_set = {path.expanduser().resolve() for path in scanned}
    warn_empty_set = {path.expanduser().resolve() for path in warn_if_empty}
    by_brain: dict[pathlib.Path, list[Any]] = {}
    for session in sessions_in_window:
        brain_path = getattr(session, "brain_path", None)
        if brain_path is None:
            continue
        by_brain.setdefault(pathlib.Path(brain_path).resolve(), []).append(session)

    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for resolved in known_brains(
        scanned,
        default_brains=default_brains,
        cli_brain=cli_brain,
        state_dir=state_dir,
    ):
        if not resolved.is_dir():
            rows.append(
                {
                    "path": str(resolved),
                    "status": "missing",
                    "user_sessions": None,
                    "automated_sessions": None,
                    "subagent_sessions": None,
                    "single_turn_no_tool_sessions": None,
                    "transcripts_changed_in_window": 0,
                    "newest_activity": None,
                    "hint": "",
                }
            )
            continue
        _, changed, newest = brain_stat_summary(
            resolved,
            since=since,
            until=until,
            started_since=started_since,
            transcript_rel=transcript_rel,
        )
        if resolved in scanned_set:
            bucket = by_brain.get(resolved, [])
            user_count = sum(1 for s in bucket if s.original_kind == "user")
            automated_count = sum(1 for s in bucket if s.original_kind == "automated")
            subagent_count = sum(1 for s in bucket if s.original_kind == "subagent")
            single_turn_no_tool = sum(
                1 for s in bucket if s.original_kind == "user" and len(s.user_messages) == 1 and not s.tool_calls
            )
            rows.append(
                {
                    "path": str(resolved),
                    "status": "scanned",
                    "user_sessions": user_count,
                    "automated_sessions": automated_count,
                    "subagent_sessions": subagent_count,
                    "single_turn_no_tool_sessions": single_turn_no_tool,
                    "transcripts_changed_in_window": changed,
                    "newest_activity": newest,
                    "hint": "",
                }
            )
            if resolved in warn_empty_set and user_count + automated_count + subagent_count == 0:
                warnings.append(f"Coverage warning: {display_path(resolved)} scanned, no sessions in this window")
        else:
            hint = _hint_for_brain(resolved, cli_brain)
            rows.append(
                {
                    "path": str(resolved),
                    "status": "not scanned",
                    "user_sessions": None,
                    "automated_sessions": None,
                    "subagent_sessions": None,
                    "single_turn_no_tool_sessions": None,
                    "transcripts_changed_in_window": changed,
                    "newest_activity": newest,
                    "hint": hint,
                }
            )
            if changed > 0:
                warnings.append(
                    f"Coverage warning: {display_path(resolved)} not scanned, "
                    f"{changed} transcripts changed in this window (pass {hint})"
                )
    return rows, warnings


def format_brains_list(
    *,
    default_brains: Sequence[pathlib.Path],
    cli_brain: pathlib.Path,
    state_dir: pathlib.Path,
    transcript_rel: pathlib.Path,
    display_path: Callable[[pathlib.Path | str], str],
    table_fn: Callable[[Sequence[str], Sequence[Sequence[Any]]], str],
) -> str:
    """Format a Markdown table listing every known brain directory."""
    default_set = {path.expanduser().resolve() for path in default_brains}
    rows: list[list[Any]] = []
    for resolved in known_brains((), default_brains=default_brains, cli_brain=cli_brain, state_dir=state_dir):
        if resolved.is_dir():
            total, _, newest = brain_stat_summary(
                resolved,
                since=None,
                until=None,
                started_since=None,
                transcript_rel=transcript_rel,
            )
            count_text: str | int = total
            newest_text = newest or "-"
        else:
            count_text = "missing"
            newest_text = "-"
        rows.append([display_path(resolved), "yes" if resolved in default_set else "no", count_text, newest_text])
    return table_fn(["Brain", "Scanned by default", "Transcripts", "Newest transcript"], rows)


def snapshot_scope(args: argparse.Namespace) -> dict[str, Any]:
    """Return the canonical scope dictionary that identifies a snapshot baseline chain."""
    if getattr(args, "brain_overridden", False) and args.brain:
        brains: str | list[str] = sorted({str(pathlib.Path(item).expanduser().resolve()) for item in args.brain})
    else:
        brains = "default+cli" if getattr(args, "include_cli", False) else "default"
    return {
        "brains": brains,
        "workspace": (getattr(args, "workspace", None) or "").lower(),
        "include_subagents": bool(getattr(args, "include_subagents", False)),
        "include_automated": bool(getattr(args, "include_automated", False)),
    }


def snapshot_scope_key(scope: Mapping[str, Any]) -> str:
    """Return the first 8 hex digits of the SHA-1 digest of ``scope``'s canonical JSON."""
    canonical = json.dumps(scope, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:8]


def snapshot_suffix(
    days: int | None,
    *,
    brains: str | Sequence[pathlib.Path | str] = "default",
    workspace: str | None = None,
    include_subagents: bool = False,
    include_automated: bool = False,
) -> str:
    """Return the snapshot file-name suffix ``d<days>-<key>.json`` for a scope."""
    norm_brains: str | list[str] = (
        brains
        if isinstance(brains, str)
        else sorted({str(pathlib.Path(item).expanduser().resolve()) for item in brains})
    )
    scope = {
        "brains": norm_brains,
        "workspace": (workspace or "").lower(),
        "include_subagents": bool(include_subagents),
        "include_automated": bool(include_automated),
    }
    return f"d{days}-{snapshot_scope_key(scope)}.json"


def load_scope_baseline(snap_dir: pathlib.Path, tag: str) -> dict[str, Any] | None:
    """Return the newest earlier schema-2 snapshot matching ``tag``, ignoring older schemas."""
    for candidate in sorted(snap_dir.glob(f"*-{tag}.json"), reverse=True):
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("snapshot_schema") == SNAPSHOT_SCHEMA:
            return data
    return None
