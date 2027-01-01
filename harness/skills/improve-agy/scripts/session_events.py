"""Event-level transcript queries, formatter classification, and session role attribution.

Imports pure helpers and constants from ``analyze_sessions`` and avoids ``isinstance`` checks against
``analyze_sessions`` classes so it works whether ``analyze_sessions.py`` runs as ``__main__`` or as a module.
"""

from __future__ import annotations

import collections
import datetime
import json
import logging
import pathlib
import re
import shlex
import statistics
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import analyze_sessions

logger = logging.getLogger(__name__)

SWARM_HEADER_RE = re.compile(r"recorded on the board as #\d+ for @([A-Za-z0-9_-]+)")
EXCERPT_LIMIT = 200
MAX_CONTEXT = 5
BETWEEN_CLASSES: tuple[str, ...] = ("nothing", "system message", "harness nudge", "user turn")
BEFORE_CLASSES: tuple[str, ...] = (
    "never read",
    "own write, no read",
    "compaction since read",
    "formatter since read",
    "own edit since read",
    "fresh read",
)
AFTER_CLASSES: tuple[str, ...] = (
    "same call again",
    "same tool, same target",
    "read the target",
    "other call",
    "none",
)
_PATH_ARG_KEYS: tuple[str, ...] = ("Path", "TargetFile", "AbsolutePath")


def _unwrap_tokens(tokens: Sequence[str]) -> list[str]:
    """Unwrap standard shell wrappers plus Node executors (``npx``, ``pnpm exec|dlx``, ``yarn exec|dlx``)."""
    remaining = list(tokens)
    while remaining:
        stripped = analyze_sessions._unwrap(remaining)
        if not stripped:
            return []
        head = pathlib.Path(stripped[0]).name
        if head == "npx":
            remaining = stripped[1:]
        elif head in {"pnpm", "yarn"} and len(stripped) > 1 and stripped[1] in {"exec", "dlx"}:
            remaining = stripped[2:]
        else:
            return stripped
    return remaining


def _segment_is_formatter(tokens: Sequence[str]) -> bool:
    if not tokens:
        return False
    if "spotless:apply" in tokens or "spotlessApply" in tokens:
        return True
    head = pathlib.Path(tokens[0]).name
    rest = tokens[1:]
    rest_set = set(rest)
    if head == "ruff" and rest:
        if rest[0] == "format":
            return not ({"--check", "--diff"} & set(rest[1:]))
        return rest[0] == "check" and "--fix" in rest[1:]
    if head == "black":
        return not ({"--check", "--diff"} & rest_set)
    if head == "prettier":
        return bool({"--write", "-w"} & rest_set)
    if head == "gofmt":
        return "-w" in rest_set
    if head == "go":
        return bool(rest) and rest[0] == "fmt"
    if head == "cargo":
        return bool(rest) and rest[0] == "fmt" and "--check" not in rest[1:]
    if head == "terraform":
        return bool(rest) and rest[0] == "fmt" and not ({"-check", "-diff"} & set(rest[1:]))
    if head == "dotnet":
        return bool(rest) and rest[0] == "format" and "--verify-no-changes" not in rest[1:]
    if head == "eslint":
        return "--fix" in rest_set
    return False


def is_formatter_command(command: str) -> bool:
    """Return whether a shell command invokes a formatter in write mode.

    Check-only modes (for example ``ruff format --check``, ``dotnet format --verify-no-changes``,
    ``gofmt -l``) return False so they do not invalidate a prior ``read_file``.
    """
    masked, groups = analyze_sessions._mask_substitutions(command)
    for segment in re.split(r"&&|\|\||;|\|", masked):
        cleaned = analyze_sessions.ENV_PREFIX_RE.sub("", segment.strip())
        if not cleaned:
            continue
        unmasked = analyze_sessions._unmask(cleaned, groups)
        try:
            tokens = shlex.split(unmasked)
        except ValueError:
            tokens = unmasked.split()
        if _segment_is_formatter(_unwrap_tokens(tokens)):
            return True
    return False


def _extract_json_objects(text: str) -> list[Any]:
    decoder = json.JSONDecoder()
    found: list[Any] = []
    pos = 0
    while pos < len(text):
        start_obj = text.find("{", pos)
        start_arr = text.find("[", pos)
        starts = [idx for idx in (start_obj, start_arr) if idx >= 0]
        if not starts:
            break
        start = min(starts)
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        found.append(value)
        pos = end
    return found


def _walk_dicts(value: Any) -> list[Mapping[str, Any]]:
    result: list[Mapping[str, Any]] = []
    if isinstance(value, Mapping):
        result.append(value)
        for child in value.values():
            result.extend(_walk_dicts(child))
    elif isinstance(value, list):
        for item in value:
            result.extend(_walk_dicts(item))
    return result


def _record_launch_result(
    launch_map: dict[str, tuple[str, str]],
    bare_name: str,
    args: Mapping[str, Any],
    content: str,
) -> None:
    if bare_name == "swarm" and str(args.get("action") or "") == "add":
        for obj in _extract_json_objects(content):
            for entry in _walk_dicts(obj):
                conv_id = entry.get("conversation_id")
                worker = entry.get("name") or args.get("name")
                if isinstance(conv_id, str) and isinstance(worker, str) and worker:
                    launch_map[conv_id] = (worker.split("-", 1)[0].lower(), worker)
    elif bare_name == "invoke_subagent":
        role = str(args.get("TypeName") or "").strip().lower() or "subagent"
        worker = str(args.get("Role") or "").strip() or role
        for obj in _extract_json_objects(content):
            for entry in _walk_dicts(obj):
                conv_id = entry.get("conversationId")
                if isinstance(conv_id, str) and conv_id:
                    launch_map[conv_id] = (role, worker)


def _scan_parent_launches(session: Any, launch_map: dict[str, tuple[str, str]]) -> None:
    if not any(call.name.removeprefix("default_api:") in ("swarm", "invoke_subagent") for call in session.tool_calls):
        return
    pending: collections.deque[tuple[str, Mapping[str, Any]]] = collections.deque()
    try:
        with session.path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rtype = row.get("type")
                content = row.get("content") or ""
                if rtype == "USER_INPUT" and not ("<USER_REQUEST>" not in content and "<SYSTEM_MESSAGE>" in content):
                    pending.clear()
                    continue
                if rtype == "PLANNER_RESPONSE":
                    calls: list[tuple[str, Mapping[str, Any]]] = []
                    for raw in row.get("tool_calls") or []:
                        bare = str(raw.get("name") or "").removeprefix("default_api:")
                        args = {key: analyze_sessions._unquote(value) for key, value in (raw.get("args") or {}).items()}
                        calls.append((bare, args))
                    pending = collections.deque(calls)
                elif rtype == "GENERIC" and row.get("source") == "MODEL" and pending:
                    bare, args = pending.popleft()
                    _record_launch_result(launch_map, bare, args, content)
    except OSError as exc:
        logger.warning("skipping parent launch scan for %s: %s", session.path, exc)


def _role_from_swarm_brief(brief: str) -> tuple[str, str] | None:
    stripped = brief.lstrip()
    if not stripped:
        return None
    header = stripped.split("\n", 1)[0][:300]
    match = SWARM_HEADER_RE.search(header)
    if match is None:
        return None
    worker = match.group(1)
    return worker.split("-", 1)[0].lower(), worker


def assign_roles(all_sessions: Sequence[Any]) -> None:
    """Populate ``role`` and ``worker`` on every session using original kind, swarm briefs, and parent calls."""
    launch_map: dict[str, tuple[str, str]] = {}
    for session in all_sessions:
        _scan_parent_launches(session, launch_map)
    for session in all_sessions:
        orig = session.original_kind
        if orig == "user":
            session.role = "main"
            session.worker = "main"
        elif orig == "automated":
            session.role = "automated"
            session.worker = "automated"
        elif orig == "subagent":
            from_brief = _role_from_swarm_brief(getattr(session, "brief", ""))
            if from_brief is not None:
                session.role, session.worker = from_brief
            elif session.conv_id in launch_map:
                session.role, session.worker = launch_map[session.conv_id]
            else:
                session.role = "subagent"
                session.worker = "subagent"
        else:
            session.role = orig
            session.worker = orig


def build_roles_summary(sessions: Sequence[Any]) -> list[dict[str, Any]]:
    """Aggregate turn, context, uncached token share, and ROI break-even factor per role."""
    stats: dict[str, list[int]] = {}
    for session in sessions:
        role = getattr(session, "role", session.original_kind)
        slot = stats.setdefault(role, [0, 0, 0, 0])
        slot[0] += 1
        slot[1] += session.agent_turns
        slot[2] += session.input_tokens + session.cache_read_tokens
        slot[3] += session.input_tokens
    total_uncached = sum(slot[3] for slot in stats.values())
    rows: list[dict[str, Any]] = []
    for role, (count, turns, context, uncached) in sorted(stats.items(), key=lambda item: (-item[1][2], item[0])):
        ctx_per_turn = round(context / turns) if turns > 0 else 0
        factor = round(turns / ctx_per_turn, 6) if ctx_per_turn > 0 else 0.0
        share = round(100 * uncached / total_uncached, 1) if total_uncached > 0 else 0.0
        rows.append(
            {
                "role": role,
                "sessions": count,
                "agent_turns": turns,
                "context_tokens": context,
                "uncached_tokens": uncached,
                "uncached_share_pct": share,
                "context_tokens_per_turn": ctx_per_turn,
                "break_even_factor": factor,
            }
        )
    return rows


def _arg_path(args: Mapping[str, Any]) -> str | None:
    for key in _PATH_ARG_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _arg_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)


def _message_prefix(kind: int, content: str) -> str:
    if kind == 1:
        body = content.split("content=", 1)[-1] if "content=" in content else content
        return analyze_sessions._one_line(body, EXCERPT_LIMIT)
    return analyze_sessions._one_line(analyze_sessions._request_text(content), EXCERPT_LIMIT)


def _slim_base(record: Mapping[str, Any]) -> dict[str, Any]:
    """Retain only the fields needed for base-call denominators and bucket breakdowns."""
    return {
        "kind": record["kind"],
        "role": record["role"],
        "model": record["model"],
        "ts": record["ts"],
    }


def _slim_event(record: Mapping[str, Any]) -> dict[str, Any]:
    """Drop heavy raw fields (``content``, ``full_error``, ``args``, ``command``, ``sig``, ``output_tail``)."""
    return {
        "conv_id": record["conv_id"],
        "kind": record["kind"],
        "role": record["role"],
        "worker": record["worker"],
        "model": record["model"],
        "step": record["step"],
        "seq": record["seq"],
        "ts": record["ts"],
        "bare": record["bare"],
        "between": record["between"],
        "gap_seconds": record["gap_seconds"],
        "between_prefix": record["between_prefix"],
        "before": record["before"],
        "after": record["after"],
        "call_excerpt": record["call_excerpt"],
        "result_excerpt": record["result_excerpt"],
        "timeline_idx": record["timeline_idx"],
    }


def _stream_session_events(session: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Stream one session's transcript and classify ``between``, ``before``, and ``after`` over full call order."""
    parse_ts = analyze_sessions._parse_ts
    unquote = analyze_sessions._unquote
    one_line = analyze_sessions._one_line
    request_text = analyze_sessions._request_text
    command_key = analyze_sessions.command_key
    exit_code_re = analyze_sessions.EXIT_CODE_RE
    sandbox_re = analyze_sessions.SANDBOX_RE
    int_or_none = analyze_sessions._int_or_none
    split_model = analyze_sessions.split_model
    read_tools = analyze_sessions.READ_TOOLS
    edit_tools = analyze_sessions.EDIT_TOOLS
    exit1_no_match = analyze_sessions.EXIT1_NO_MATCH
    nudge_text = analyze_sessions.NUDGE_TEXT
    between_labels = analyze_sessions.BETWEEN_LABELS
    output_excerpt = analyze_sessions._output_excerpt

    calls: list[dict[str, Any]] = []
    timeline: list[str] = []
    planner_steps: list[dict[str, Any]] = []
    checkpoints: list[int] = []
    pending: collections.deque[dict[str, Any]] = collections.deque()

    prev_ts: datetime.datetime | None = None
    prev_sig: str | None = None
    prev_call_ts: datetime.datetime | None = None
    between_kind = 0
    between_msg_by_rank: dict[int, str] = {}
    seq = 0

    try:
        handle = session.path.open(encoding="utf-8")
    except OSError as exc:
        logger.warning("skipping %s: %s", session.path, exc)
        return [], []

    with handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = parse_ts(row.get("created_at")) or prev_ts or datetime.datetime.now(datetime.UTC)
            prev_ts = ts
            step = int(row.get("step_index", len(timeline)))
            rtype = str(row.get("type", ""))
            content = str(row.get("content") or "")

            if rtype == "USER_INPUT" and "<USER_REQUEST>" not in content and "<SYSTEM_MESSAGE>" in content:
                rtype = "SYSTEM_MESSAGE"

            if rtype == "USER_INPUT":
                text = request_text(content)
                if text == nudge_text:
                    between_kind = max(between_kind, 2)
                    between_msg_by_rank.setdefault(2, one_line(text, EXCERPT_LIMIT))
                    timeline.append(one_line(f"step {step} NUDGE: {text}", EXCERPT_LIMIT))
                else:
                    between_kind = max(between_kind, 3)
                    between_msg_by_rank.setdefault(3, one_line(text, EXCERPT_LIMIT))
                    planner_steps.append({"kind": "user"})
                    timeline.append(one_line(f"step {step} USER: {text}", EXCERPT_LIMIT))
                pending.clear()
                continue

            if rtype == "SYSTEM_MESSAGE":
                between_kind = max(between_kind, 1)
                prefix_text = _message_prefix(1, content)
                between_msg_by_rank.setdefault(1, prefix_text)
                timeline.append(one_line(f"step {step} SYS: {prefix_text}", EXCERPT_LIMIT))
                continue

            if rtype == "CHECKPOINT":
                seq += 1
                checkpoints.append(seq)
                timeline.append(one_line(f"step {step} CHECKPOINT", EXCERPT_LIMIT))
                continue

            if rtype == "PLANNER_RESPONSE":
                base_model, effort = split_model(row.get("model"))
                model_label = f"{base_model}/{effort}" if effort else base_model
                step_calls: list[dict[str, Any]] = []
                for raw in row.get("tool_calls") or []:
                    seq += 1
                    name = str(raw.get("name") or "unknown")
                    bare = name.removeprefix("default_api:")
                    args = {key: unquote(value) for key, value in (raw.get("args") or {}).items()}
                    sig = f"{name}:{json.dumps(args, sort_keys=True, default=str)[:2000]}"
                    command = args.get("CommandLine") if isinstance(args.get("CommandLine"), str) else None
                    cmd_key = command_key(command) if command else None
                    path = _arg_path(args)
                    if bare in read_tools or bare in edit_tools:
                        target = path or bare
                    elif bare == "run_command":
                        target = cmd_key or bare
                    else:
                        target = bare
                    is_repeat = prev_sig is not None and sig == prev_sig
                    gap = (ts - prev_call_ts).total_seconds() if prev_call_ts is not None else None
                    prefix = between_msg_by_rank.get(between_kind, "") if between_kind > 0 else ""
                    call_desc = (
                        f"{bare} {command}" if command else f"{bare} {json.dumps(args, sort_keys=True, default=str)}"
                    )
                    timeline_idx = len(timeline)
                    timeline.append(one_line(f"step {step} CALL {call_desc}", EXCERPT_LIMIT))
                    record: dict[str, Any] = {
                        "conv_id": session.conv_id,
                        "kind": session.original_kind,
                        "role": getattr(session, "role", session.original_kind),
                        "worker": getattr(session, "worker", session.original_kind),
                        "model": model_label or "(unknown)",
                        "step": step,
                        "seq": seq,
                        "ts": ts,
                        "name": name,
                        "bare": bare,
                        "args": args,
                        "path": path,
                        "command": command,
                        "command_key": cmd_key,
                        "target": target,
                        "sig": sig,
                        "is_repeat": is_repeat,
                        "between": between_labels[between_kind],
                        "gap_seconds": gap,
                        "between_prefix": prefix,
                        "call_excerpt": one_line(call_desc, EXCERPT_LIMIT),
                        "timeline_idx": timeline_idx,
                        "full_error": "",
                        "content": "",
                        "failed_cmd": False,
                        "sandbox_block": False,
                        "failed": False,
                        "output_tail": "",
                        "result_excerpt": "",
                        "before": None,
                        "after": "none",
                    }
                    calls.append(record)
                    step_calls.append(record)
                    prev_sig = sig
                    prev_call_ts = ts
                    between_kind = 0
                    between_msg_by_rank = {}
                if step_calls:
                    planner_idx = len(planner_steps)
                    for item in step_calls:
                        item["planner_idx"] = planner_idx
                    planner_steps.append({"kind": "calls", "calls": step_calls})
                pending = collections.deque(step_calls)
                continue

            if rtype == "GENERIC" and row.get("source") == "MODEL" and pending:
                record = pending.popleft()
                is_shell = record["bare"] == "run_command"
                structured = int_or_none(row.get("exit_code")) if is_shell else None
                exit_match = exit_code_re.search(content) if is_shell and structured is None else None
                exit_code = structured if structured is not None else int(exit_match.group(1)) if exit_match else None
                full_error = str(row.get("error") or "")
                sandbox = bool(full_error and sandbox_re.search(full_error)) or bool(
                    is_shell and exit_code not in (None, 0) and sandbox_re.search(content)
                )
                cmd_key = record["command_key"] or ""
                failed_cmd = exit_code not in (None, 0) and not (
                    exit_code == 1 and cmd_key.split(" ", 1)[0] in exit1_no_match
                )
                tail = output_excerpt(content) if (failed_cmd or full_error or sandbox) else ""
                record["full_error"] = full_error
                record["content"] = content
                record["failed_cmd"] = failed_cmd
                record["sandbox_block"] = sandbox
                record["failed"] = bool(full_error) or failed_cmd or sandbox
                record["output_tail"] = tail
                record["result_excerpt"] = one_line(full_error or tail or content, EXCERPT_LIMIT)
                status_tag = "ERR" if record["failed"] else "OK"
                timeline.append(
                    one_line(f"step {step} {status_tag} {record['bare']}: {record['result_excerpt']}", EXCERPT_LIMIT)
                )

    _classify_before(calls, checkpoints, read_tools, edit_tools)
    _classify_after(calls, planner_steps, read_tools)
    return calls, timeline


def _classify_before(
    calls: Sequence[dict[str, Any]],
    checkpoints: Sequence[int],
    read_tools: frozenset[str],
    edit_tools: frozenset[str],
) -> None:
    last_read: dict[str, int] = {}
    last_ok_edit: dict[str, int] = {}
    last_checkpoint = -1
    last_formatter = -1
    cp_idx = 0
    for record in calls:
        while cp_idx < len(checkpoints) and checkpoints[cp_idx] < record["seq"]:
            last_checkpoint = checkpoints[cp_idx]
            cp_idx += 1
        bare = record["bare"]
        path = record["path"]
        if bare in (read_tools | edit_tools) and path:
            read_seq = last_read.get(path)
            edit_seq = last_ok_edit.get(path)
            if read_seq is None and edit_seq is None:
                record["before"] = "never read"
            elif read_seq is None:
                record["before"] = "own write, no read"
            elif last_checkpoint > read_seq:
                record["before"] = "compaction since read"
            elif last_formatter > read_seq:
                record["before"] = "formatter since read"
            elif edit_seq is not None and edit_seq > read_seq:
                record["before"] = "own edit since read"
            else:
                record["before"] = "fresh read"
        has_error = bool(record["full_error"])
        if bare in read_tools and path and not has_error:
            last_read[path] = record["seq"]
        elif bare in edit_tools and path and not has_error:
            last_ok_edit[path] = record["seq"]
        elif (
            bare == "run_command"
            and record["command"]
            and not record["sandbox_block"]
            and is_formatter_command(record["command"])
        ):
            last_formatter = record["seq"]


def _classify_after(
    calls: Sequence[dict[str, Any]],
    planner_steps: Sequence[Mapping[str, Any]],
    read_tools: frozenset[str],
) -> None:
    for record in calls:
        start = record["planner_idx"] + 1
        next_calls: Sequence[Mapping[str, Any]] | None = None
        for entry in planner_steps[start:]:
            if entry["kind"] == "user":
                break
            if entry["kind"] == "calls":
                next_calls = entry["calls"]
                break
        if not next_calls:
            record["after"] = "none"
            continue
        if any(nxt["sig"] == record["sig"] for nxt in next_calls):
            record["after"] = "same call again"
        elif any(nxt["bare"] == record["bare"] and nxt["target"] == record["target"] for nxt in next_calls):
            record["after"] = "same tool, same target"
        elif any(
            nxt["bare"] in read_tools and record["target"] and nxt["path"] == record["target"] for nxt in next_calls
        ):
            record["after"] = "read the target"
        else:
            record["after"] = "other call"


def _matches_base(record: Mapping[str, Any], selectors: Mapping[str, Any]) -> bool:
    tool_re = selectors["tool"]
    if tool_re is not None and tool_re.search(record["bare"]) is None:
        return False
    for key, arg_re in selectors["args"]:
        if key not in record["args"]:
            return False
        if arg_re.search(_arg_text(record["args"][key])) is None:
            return False
    cmd_re = selectors["command"]
    if cmd_re is not None:
        if record["bare"] != "run_command":
            return False
        haystack_cmd = record["command"] or ""
        haystack_key = record["command_key"] or ""
        if cmd_re.search(haystack_cmd) is None and cmd_re.search(haystack_key) is None:
            return False
    return True


def _matches_outcome(record: Mapping[str, Any], selectors: Mapping[str, Any]) -> bool:
    error_re = selectors["error"]
    if error_re is not None:
        in_error = error_re.search(record["full_error"]) is not None
        in_tail = record["failed_cmd"] and error_re.search(record["content"]) is not None
        if not (in_error or in_tail):
            return False
    output_re = selectors["output"]
    if output_re is not None and output_re.search(record["content"]) is None:
        return False
    if selectors["failed"] and not record["failed"]:
        return False
    return not selectors["repeat"] or bool(record["is_repeat"])


def _rate_pct(events: int, base_calls: int) -> float:
    return round(100 * events / base_calls, 1) if base_calls > 0 else 0.0


def _week_monday(ts: datetime.datetime, tz: datetime.timezone) -> str:
    local_day = ts.astimezone(tz).date()
    return (local_day - datetime.timedelta(days=local_day.weekday())).isoformat()


def _bucket_breakdown(
    base_calls: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    key_fn: Callable[[Mapping[str, Any]], str],
    *,
    include_sessions: bool,
) -> dict[str, dict[str, Any]]:
    base_counts: collections.Counter[str] = collections.Counter()
    event_counts: collections.Counter[str] = collections.Counter()
    event_sessions: dict[str, set[str]] = collections.defaultdict(set)
    for item in base_calls:
        base_counts[key_fn(item)] += 1
    for item in events:
        bucket = key_fn(item)
        event_counts[bucket] += 1
        event_sessions[bucket].add(item["conv_id"])
    ordered_keys = sorted(base_counts, key=lambda key: (-event_counts[key], -base_counts[key], key))
    out: dict[str, dict[str, Any]] = {}
    for key in ordered_keys:
        entry: dict[str, Any] = {
            "events": event_counts[key],
            "base_calls": base_counts[key],
            "rate_pct": _rate_pct(event_counts[key], base_counts[key]),
        }
        if include_sessions:
            entry["sessions"] = len(event_sessions[key])
        out[key] = entry
    return out


def _build_between_block(events: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    gaps: dict[str, list[float]] = collections.defaultdict(list)
    counts: collections.Counter[str] = collections.Counter()
    prefixes: dict[str, list[str]] = collections.defaultdict(list)
    for item in events:
        cls = item["between"]
        counts[cls] += 1
        if item["gap_seconds"] is not None:
            gaps[cls].append(item["gap_seconds"])
        prefix = item["between_prefix"]
        if prefix and prefix not in prefixes[cls] and len(prefixes[cls]) < 3:
            prefixes[cls].append(prefix)
    block: dict[str, dict[str, Any]] = {}
    for cls in BETWEEN_CLASSES:
        if counts[cls] == 0:
            continue
        cls_gaps = gaps[cls]
        block[cls] = {
            "events": counts[cls],
            "median_gap_seconds": round(statistics.median(cls_gaps), 1) if cls_gaps else None,
            "prefixes": prefixes[cls],
        }
    return block


def _build_class_block(
    events: Sequence[Mapping[str, Any]],
    field: str,
    order: Sequence[str],
) -> dict[str, dict[str, Any]]:
    counts = collections.Counter(item[field] for item in events if item[field] is not None)
    total = sum(counts.values())
    return {cls: {"events": counts[cls], "pct": _rate_pct(counts[cls], total)} for cls in order if counts[cls] > 0}


def _pick_samples(
    events: Sequence[Mapping[str, Any]],
    timelines: Mapping[str, Sequence[str]],
    *,
    tz: datetime.timezone,
    limit: int,
    context_n: int,
    has_repeat: bool,
    has_outcome: bool,
) -> list[dict[str, Any]]:
    if limit <= 0 or not events:
        return []
    grouped: dict[str, list[Mapping[str, Any]]] = collections.defaultdict(list)
    for item in sorted(events, key=lambda rec: (rec["conv_id"], rec["step"], rec["seq"])):
        grouped[item["conv_id"]].append(item)
    session_ids = sorted(grouped)
    chosen: list[Mapping[str, Any]] = []
    round_idx = 0
    while len(chosen) < limit:
        added = False
        for conv_id in session_ids:
            bucket = grouped[conv_id]
            if round_idx < len(bucket):
                chosen.append(bucket[round_idx])
                added = True
                if len(chosen) >= limit:
                    break
        if not added:
            break
        round_idx += 1

    samples: list[dict[str, Any]] = []
    for item in chosen:
        classes: dict[str, str] = {}
        if has_repeat:
            classes["between"] = item["between"]
        if item["before"] is not None:
            classes["before"] = item["before"]
        if has_outcome:
            classes["after"] = item["after"]
        ctx: list[str] = []
        if context_n > 0:
            timeline = timelines.get(item["conv_id"], ())
            idx = item["timeline_idx"]
            start = max(0, idx - context_n)
            end = min(len(timeline), idx + context_n + 1)
            ctx = list(timeline[start:end])
        samples.append(
            {
                "conv_id": item["conv_id"],
                "kind": item["kind"],
                "role": item["role"],
                "worker": item["worker"],
                "model": item["model"],
                "local_time": item["ts"].astimezone(tz).strftime("%Y-%m-%d %H:%M"),
                "step": item["step"],
                "call": item["call_excerpt"],
                "result": item["result_excerpt"],
                "classes": classes,
                "context": ctx,
            }
        )
    return samples


def query_events(
    sessions: Sequence[Any],
    *,
    selectors: Mapping[str, Any],
    kinds: Sequence[str] | None,
    event_since: datetime.datetime | None,
    context_n: int,
    limit: int,
    query_meta: Mapping[str, Any],
) -> dict[str, Any]:
    """Run an event query over ``sessions`` and return structured blocks."""
    tz = next((s.tz for s in sessions if s.original_kind == "user"), None)
    if tz is None:
        tz = sessions[0].tz if sessions else datetime.UTC
    allowed_kinds = set(kinds) if kinds else None
    clamped_context = max(0, min(MAX_CONTEXT, context_n))
    has_outcome = bool(
        selectors["error"] is not None or selectors["output"] is not None or selectors["failed"] or selectors["repeat"]
    )
    read_edit_tools = analyze_sessions.READ_TOOLS | analyze_sessions.EDIT_TOOLS

    base_calls: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    timelines: dict[str, list[str]] = {}
    for session in sessions:
        if allowed_kinds is not None and session.original_kind not in allowed_kinds:
            continue
        records, timeline = _stream_session_events(session)
        session_has_event = False
        for record in records:
            if event_since is not None and record["ts"] < event_since:
                continue
            if not _matches_base(record, selectors):
                continue
            base_calls.append(_slim_base(record))
            if not has_outcome or _matches_outcome(record, selectors):
                events.append(_slim_event(record))
                session_has_event = True
        if session_has_event and clamped_context > 0:
            timelines[session.conv_id] = timeline

    dates = sorted(item["ts"].astimezone(tz).strftime("%Y-%m-%d") for item in events)
    seven_days_ago = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=7)
    last_7 = sum(1 for item in events if item["ts"] >= seven_days_ago)

    result: dict[str, Any] = {
        "query": dict(query_meta),
        "timezone": str(tz),
        "totals": {
            "events": len(events),
            "base_calls": len(base_calls),
            "rate_pct": _rate_pct(len(events), len(base_calls)),
            "sessions": len({item["conv_id"] for item in events}),
            "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None,
            "last_7_days": last_7,
        },
        "by_kind": _bucket_breakdown(base_calls, events, lambda item: item["kind"], include_sessions=True),
        "by_role": _bucket_breakdown(base_calls, events, lambda item: item["role"], include_sessions=True),
        "by_model": _bucket_breakdown(base_calls, events, lambda item: item["model"], include_sessions=False),
        "by_week": _bucket_breakdown(
            base_calls,
            events,
            lambda item: _week_monday(item["ts"], tz),
            include_sessions=False,
        ),
    }
    if selectors["repeat"]:
        result["between"] = _build_between_block(events)
    if any(item["bare"] in read_edit_tools for item in events):
        result["before"] = _build_class_block(events, "before", BEFORE_CLASSES)
    if has_outcome:
        result["after"] = _build_class_block(events, "after", AFTER_CLASSES)
    result["samples"] = _pick_samples(
        events,
        timelines,
        tz=tz,
        limit=limit,
        context_n=clamped_context,
        has_repeat=bool(selectors["repeat"]),
        has_outcome=has_outcome,
    )
    return result


def render_events(result: Mapping[str, Any], table_fn: Callable[[Sequence[str], Sequence[Sequence[Any]]], str]) -> str:
    """Render an ``events`` query result as readable Markdown text."""
    totals = result["totals"]
    if totals["events"] == 0:
        return f"0 events (base calls: {totals['base_calls']})\n"
    lines = [
        (
            f"{totals['events']} events / {totals['base_calls']} base calls ({totals['rate_pct']}%) · "
            f"{totals['sessions']} sessions · {totals['first_date']} → {totals['last_date']} · "
            f"last 7 days: {totals['last_7_days']} · timezone {result['timezone']}\n"
        )
    ]
    for title, key, show_sessions in (
        ("By kind", "by_kind", True),
        ("By role", "by_role", True),
        ("By model", "by_model", False),
        ("By week (Monday)", "by_week", False),
    ):
        block = result[key]
        lines.append(f"### {title}\n")
        if show_sessions:
            rows = [[k, v["events"], v["base_calls"], f"{v['rate_pct']}%", v["sessions"]] for k, v in block.items()]
            lines.append(table_fn(["Key", "Events", "Base calls", "Rate", "Sessions"], rows))
        else:
            rows = [[k, v["events"], v["base_calls"], f"{v['rate_pct']}%"] for k, v in block.items()]
            lines.append(table_fn(["Key", "Events", "Base calls", "Rate"], rows))

    if "between" in result:
        lines.append("### Between\n")
        rows = [
            [
                cls,
                info["events"],
                "-" if info["median_gap_seconds"] is None else f"{info['median_gap_seconds']}s",
                "; ".join(info["prefixes"]) or "-",
            ]
            for cls, info in result["between"].items()
        ]
        lines.append(table_fn(["Class", "Events", "Median gap", "Sample prefixes"], rows))

    for title, key in (("Before", "before"), ("After", "after")):
        if key in result:
            lines.append(f"### {title}\n")
            rows = [[cls, info["events"], f"{info['pct']}%"] for cls, info in result[key].items()]
            lines.append(table_fn(["Class", "Events", "Share"], rows))

    lines.append("### Samples\n")
    for sample in result["samples"]:
        class_text = ", ".join(f"{k}={v}" for k, v in sample["classes"].items())
        lines.append(
            f"- `{sample['conv_id'][:8]}` step {sample['step']} · {sample['local_time']} · "
            f"{sample['kind']}/{sample['role']} ({sample['worker']}) · {sample['model']}"
            + (f" · [{class_text}]" if class_text else "")
        )
        lines.append(f"  - call: {sample['call']}")
        if sample["result"]:
            lines.append(f"  - result: {sample['result']}")
        for entry in sample["context"]:
            lines.append(f"  - ctx: {entry}")
    return "\n".join(lines) + "\n"
