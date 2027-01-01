#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Turn local Antigravity / Jetski transcripts into an evidence digest for action items.

Modes
-----
report   (default) Friction evidence digest + ``summary.json``; stores a scoped snapshot so the next run can show
         deltas and lists open action items recorded in ``~/.gemini/improve-agy/actions.md``.
events   Event-level queries over call streams (note: compact transcripts cut long arguments and outputs, so
         ``--arg`` and ``--output`` can miss on them).
rules    Case-insensitive line search across all instruction surfaces, following symlinks.
session  Deep dive into one conversation (id prefix accepted; searches all kinds and ignores exclusions).
actions  Ledger of recorded action items: ``add <text>``, ``list``, ``done <n> [note]``, ``note <n> <text>``,
         ``applied <n> [where]``, ``withdraw <n> <reason>``.
brains   Known brain registry: ``brains add <dir>``, ``brains list``.

Everything runs locally and reads only ``<brain>/<conversation-id>/.system_generated/logs/transcript.jsonl``.
Nothing is uploaded; transcripts are never modified.

Examples
--------
    uv run analyze_sessions.py report --days 30 --out-dir /tmp/improve-agy
    uv run analyze_sessions.py events --tool '^edit_file$' --error 'target content not found'
    uv run analyze_sessions.py rules --grep 'rejected .edit_file. call'
    uv run analyze_sessions.py session d6b91250
    uv run analyze_sessions.py actions add "Rule: ls before read_file · verify tool_errors_per_100_calls 1.5 → <0.8"
    uv run analyze_sessions.py brains list
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import datetime
import functools
import json
import logging
import pathlib
import re
import shlex
import statistics
import sys
import types
from collections.abc import Callable, Collection, Mapping, MutableMapping, Sequence
from typing import Any

logger = logging.getLogger("improve_agy")

DEFAULT_BRAINS: tuple[pathlib.Path, ...] = (
    pathlib.Path.home() / ".gemini" / "jetski" / "brain",
    pathlib.Path.home() / ".gemini" / "antigravity" / "brain",
    pathlib.Path.home() / ".gemini" / "antigravity-ide" / "brain",
)
# agy CLI sessions, including headless --print runs; excluded unless --include-cli is passed.
CLI_BRAIN: pathlib.Path = pathlib.Path.home() / ".gemini" / "antigravity-cli" / "brain"


def default_brains(*, include_cli: bool = False) -> list[pathlib.Path]:
    """Return existing default brain directories, or all candidates when none exist.

    Args:
        include_cli: When True, include ``CLI_BRAIN`` (``~/.gemini/antigravity-cli/brain``).

    Returns:
        Existing brain directories in priority order, falling back to the full candidate tuple.
    """
    candidates = (*DEFAULT_BRAINS, CLI_BRAIN) if include_cli else DEFAULT_BRAINS
    return [brain for brain in candidates if brain.is_dir()] or list(candidates)


STATE_DIR = pathlib.Path.home() / ".gemini" / "improve-agy"
ACTIONS_FILE = STATE_DIR / "actions.md"
RULES_FILES: tuple[pathlib.Path, ...] = (
    pathlib.Path.home() / ".gemini" / "config" / "AGENTS.md",
    pathlib.Path.home() / ".gemini" / "config" / "GEMINI.md",
    pathlib.Path.home() / ".gemini" / "GEMINI.md",
    pathlib.Path.home() / ".gemini" / "AGENTS.md",
)
TRANSCRIPT_REL = pathlib.Path(".system_generated") / "logs" / "transcript.jsonl"
# First line of improve-agy's own labelling prompts; those sessions are skipped.
TOOLING_MARKER = "Review card for session"
# Automated-run markers: harness nudge text and opening-prompt finish instruction.
NUDGE_TEXT = (
    "You did not call any tools. You should continue calling tools until you've completed your task. "
    "If you have completed your task call the finish tool."
)
FINISH_SUFFIX = "When you are done, call the finish tool with your result."
# Precedence order for messages sitting between two identical calls.
BETWEEN_NONE = 0
BETWEEN_SYSTEM = 1
BETWEEN_NUDGE = 2
BETWEEN_USER = 3
BETWEEN_LABELS: tuple[str, ...] = ("nothing", "system message", "harness nudge", "user turn")
SNAPSHOT_SCHEMA = 2
LEDGER_DATE_RE = re.compile(r"^- \[[ x-]\] (\d{4}-\d{2}-\d{2})\b")
IMPROVE_AGY_REQUEST_RE = re.compile(r"^/improve-agy(?:\s|$)")

IDLE_GAP_SECONDS = 600  # Gaps longer than this do not count as active time.
RAPID_FOLLOWUP_SECONDS = 90
RAPID_FOLLOWUP_MAX_CHARS = 120
RAPID_REPEAT_JACCARD = 0.5
RAPID_CANCEL_STATUSES = frozenset({"CANCELED", "ERROR"})
RAPID_ACK_TOKENS = frozenset(
    {
        "go",
        "yes",
        "y",
        "ok",
        "okay",
        "sure",
        "continue",
        "proceed",
        "next",
        "k",
        "lgtm",
        "네",
        "응",
        "ㅇㅇ",
        "고",
        "진행",
        "好",
        "好的",
        "是",
        "はい",
        "うん",
    }
)
EXCERPT_CHARS = 240
EXAMPLE_SESSIONS = 3
EDIT_TOOLS = frozenset(
    {"edit_file", "write_file", "notebook_edit", "replace_file_content", "multi_replace_file_content"}
)
POLL_TOOLS = frozenset({"manage_task"})
BOARD_TOOLS = frozenset({"read_board", "swarm_wait"})
READ_TOOLS = frozenset({"read_file", "view_file"})
LARGE_USER_MESSAGE_CHARS = 4000  # A user turn longer than this is almost always a pasted log or document.
READ_CHURN_MIN = 3  # Same file read this many times in one session.
EDIT_CHURN_MIN = 4  # Same file edited this many times in one session.
LATE_GROWTH_MIN_PEAK = 200_000  # Late growth only matters once the context is actually large.
CHECK_KEYS = frozenset(
    {
        "pytest",
        "ruff",
        "ruff check",
        "ruff format",
        "mypy",
        "pyright",
        "tsc",
        "eslint",
        "shellcheck",
        "golangci-lint",
        "go test",
        "go build",
        "go vet",
        "make test",
        "make lint",
        "make build",
        "make check",
        "make verify",
        "make",
        "npm test",
        "pnpm test",
        "yarn test",
        "cargo test",
        "cargo build",
        "cargo check",
        "cargo clippy",
        "mvn",
        "mvnw",
        "gradle",
        "gradlew",
        "bazel test",
        "bazel build",
        "blaze test",
        "blaze build",
        "terraform validate",
        "terraform plan",
        "claat export",
        "dotnet build",
        "dotnet test",
        "dotnet vstest",
        "agmod task-check",
        "agmod doctor",
        "agmod leak-scan",
    }
)
AGMOD_MIGRATE_CHECK_SUBCOMMANDS = frozenset({"verify-tests", "verify-model", "verify-runtime", "canary", "review"})
CHECK_WORDS_RE = re.compile(
    r"\b(test|tests|lint|vet|build|compile|typecheck|type-check|validate|verify|check|package)\b"
)


def is_check_command(command: str, key: str) -> bool:
    """Return whether a shell command looks like a verification command (test, build, lint, validate).

    Args:
        command: Full shell command line.
        key: Normalized ``binary [subcommand]`` key from ``command_key``.

    Returns:
        True when failure of this command after an edit marks a dev-loop cycle.
    """
    if key in CHECK_KEYS:
        return True
    if key == "dotnet format":
        return "--verify-no-changes" in _first_command_tokens(command)[2:]
    if key == "agmod migrate":
        tokens = _first_command_tokens(command)
        return len(tokens) > 2 and tokens[2] in AGMOD_MIGRATE_CHECK_SUBCOMMANDS
    head = key.split(" ")[0]
    if head in {"make", "go", "cargo", "npm", "pnpm", "yarn", "bazel", "blaze", "tsc", "ruff"}:
        return bool(CHECK_WORDS_RE.search(command))
    return head in {"python3", "python", "uv"} and bool(re.search(r"\b(pytest|unittest)\b", command))


SUBCOMMAND_BINARIES = frozenset(
    {
        "git",
        "make",
        "go",
        "kubectl",
        "gcloud",
        "gsutil",
        "bq",
        "npm",
        "pnpm",
        "yarn",
        "uv",
        "pip",
        "pip3",
        "python",
        "python3",
        "docker",
        "helm",
        "terraform",
        "cargo",
        "mvn",
        "gradle",
        "az",
        "gh",
        "brew",
        "skaffold",
        "bazel",
        "blaze",
        "agentapi",
        "ruff",
        "pytest",
        "node",
        "npx",
        "santactl",
        "claat",
        "skillshare",
        "mvnw",
        "gradlew",
        "dotnet",
        "agmod",
    }
)
IGNORED_PATH_PREFIXES = (
    "/tmp",
    "/private",
    "/opt",
    "/usr",
    "/etc",
    "/bin",
    "/sbin",
    "/Library",
    "/System",
    "/Applications",
    "/dev",
    "/var",
    "/proc",
    "/nix",
    "/google/src/files",
)
WORKSPACE_MARKERS = (
    "AGENTS.md",
    "GEMINI.md",
    ".git",
    "go.mod",
    "pyproject.toml",
    "package.json",
    "Makefile",
    "pom.xml",
)
WORKSPACE_RULES_FILES: tuple[str, ...] = ("AGENTS.md", "GEMINI.md")
WORKSPACE_RULES_DIRS: tuple[pathlib.Path, ...] = (pathlib.Path(".agents") / "rules",)

STRONG_CORRECTION = re.compile(
    r"^(no[,.!\s]|nope\b|wrong\b|that'?s (not|wrong)|not what i|i (said|asked|meant|told)|don'?t\b|do not\b|stop\b"
    r"|undo\b|revert\b|you (didn'?t|did not|broke|ignored|missed|forgot|skipped)|why did you|again[.!?]?$"
    r"|still (not|doesn'?t|fails|failing|broken|wrong)|incorrect\b|didn'?t work|doesn'?t work|not working|rollback\b)",
    re.IGNORECASE,
)
MEDIUM_CORRECTION = re.compile(
    r"\b(instead|actually|should have|rather than|too (long|verbose|many|much)|simpler|i already|as i said"
    r"|please follow|you must|never|always|re-?do|try again|once more|not (that|this|what)"
    r"|wrong (file|place|branch))\b",
    re.IGNORECASE,
)
_CJK_UNSPACED_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+")
REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
LOCAL_TIME_RE = re.compile(r"current local time is:\s*\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?([+-]\d{2}:\d{2}|Z)")
SLASH_RE = re.compile(r"(/[a-z][a-z0-9-]*) is a \[Slash Command\]")
SKILL_RE = re.compile(r"explicitly invoked the \(([a-z0-9-]+)\) skill")
EXIT_CODE_RE = re.compile(r"Command exited with code (\d+)")
BACKGROUND_RE = re.compile(r"Tool is running as a background task")
SANDBOX_RE = re.compile(
    r"operation not permitted|permission check failed|Permission denied for (?:read|write)_file|No matching rule",
    re.IGNORECASE,
)
ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
MESSAGE_SENDER_RE = re.compile(r"\[Message\].*?sender=([0-9a-f-]{8,})", re.DOTALL)
API_STATUS_RE = re.compile(r"\b(RESOURCE_EXHAUSTED|UNAVAILABLE|DEADLINE_EXCEEDED|INTERNAL|PERMISSION_DENIED)\b")
API_HTTP_CODE_RE = re.compile(r"\bcode (\d{3})\b")
# Exit 1 from these means "no match" or "differs", an answer rather than a failure; exit >= 2 is still a failure.
EXIT1_NO_MATCH = frozenset({"grep", "rg", "diff", "cmp", "test", "["})
EFFORT_SUFFIX_RE = re.compile(r"-(minimal|low|medium|high|xhigh|max)$")  # PLANNER_RESPONSE.model, e.g. ...-high.
EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max")
CACHE_IDLE_SECONDS = 300  # Assumed prompt-cache lifetime; real TTL is absent, so idle re-entry is a proxy.
MULTI_DAY_GAP_SECONDS = 4 * 3600  # An agent-turn gap this long inside one session marks it as multi-day work.
ROUTINE_TASK_KINDS = frozenset({"operate", "chat", "learn", "configure"})  # Card task kinds rarely needing top effort.
L5_QUALITY_BLOCKERS = frozenset({"output_mismatch", "unverified_path"})  # Subagent blockers that suppress L5.
LARGE_USER_MESSAGES_PCT_MAX = 5.0  # signals.md: pasted-log user turns above this share of user turns.
LATE_GROWTH_RATIO = 3  # signals.md: late context growth when last quarter's median context is >= 3x the first.
# Review-card blocker types by who caused them (review_cards.py reads this too).
BLOCKER_SIDE = types.MappingProxyType(
    {
        "unverified_path": "agent",
        "repeat_without_change": "agent",
        "scope_creep": "agent",
        "missed_standing_instruction": "agent",
        "thin_request": "user",
        "environment_wall": "environment",
        "context_overflow": "agent",
        "output_mismatch": "agent",
        "external_fault": "environment",
    }
)
ENV_PREFIX_RE = re.compile(r"""^(?:[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|'[^']*'|\$\([^)]*\)|\S+)\s+)+""")
SHELL_KEYWORDS = frozenset(
    {"for", "while", "until", "if", "do", "then", "else", "elif", "fi", "done", "case", "function"}
)
ABS_PATH_RE = re.compile(r"^/[^\s'\"`]+$")
STARTED_SINCE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?$")
SUBST_RE = re.compile(r"\$\([^()]*\)")
PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")


# --------------------------------------------------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True, slots=True)
class TurnUsage:
    """One agent turn (``PLANNER_RESPONSE``) with model, effort tier, token usage, and timing metadata.

    Attributes:
        ts: UTC timestamp of the planner response step, or None if unavailable.
        model: Base model name with effort suffix removed, or empty string when absent.
        effort: Effort suffix (``minimal``..``max``), or empty string when absent.
        input_tokens: Uncached input token count for this turn.
        cache_read_tokens: Prompt-cache read token count for this turn.
        output_tokens: Generated output token count for this turn.
        gap_seconds: Elapsed seconds since the previous agent turn in this session, or None for the first.
        after_user: True when this is the first agent turn following a human user message.
        step: Transcript ``step_index`` of this agent turn.
    """

    ts: datetime.datetime | None
    model: str
    effort: str
    input_tokens: int
    cache_read_tokens: int
    output_tokens: int
    gap_seconds: float | None
    after_user: bool
    step: int = 0

    @property
    def label(self) -> str:
        """Model label formatted as ``model/effort``, or the bare model when no effort suffix exists."""
        return f"{self.model}/{self.effort}" if self.effort else self.model


def split_model(raw: str | None) -> tuple[str, str]:
    """Split a transcript model name into a ``(base_model, effort)`` pair.

    For example, ``claude-opus-5-5-high`` splits into ``("claude-opus-5-5", "high")``.

    Args:
        raw: Raw model identifier from a ``PLANNER_RESPONSE`` step, or None.

    Returns:
        A tuple ``(base_model, effort)`` where ``effort`` is empty when no effort suffix matches.
    """
    name = (raw or "").strip()
    match = EFFORT_SUFFIX_RE.search(name)
    return (name[: match.start()], match.group(1)) if match is not None else (name, "")


@dataclasses.dataclass(slots=True)
class UserMessage:
    """One human user turn extracted from a transcript.

    Attributes:
        step: Transcript ``step_index`` of the ``USER_INPUT`` step.
        ts: Timestamp of the user message.
        text: Unwrapped request body text.
        slash_commands: Slash command names invoked in this turn.
        skills: Skill names explicitly invoked in this turn.
        correction_score: Heuristic score indicating how strongly this turn reads as a correction.
        rapid_followup: True when sent shortly after the previous model reply and under the length threshold.
        rapid_repeat: True when a rapid follow-up repeats the prior user turn or scores as a correction.
        rapid_after_cancel: True when a rapid follow-up directly follows a ``CANCELED`` or ``ERROR`` step.
    """

    step: int
    ts: datetime.datetime
    text: str
    slash_commands: list[str]
    skills: list[str]
    correction_score: int = 0
    rapid_followup: bool = False
    rapid_repeat: bool = False
    rapid_after_cancel: bool = False


@dataclasses.dataclass(slots=True)
class ToolCall:
    """One tool invocation requested by the agent.

    Attributes:
        step: Transcript ``step_index`` of the planner response that emitted this call.
        ts: Timestamp of the planner response step.
        name: Tool name (for example, ``run_command`` or ``read_file``).
        signature: Normalized call signature used to detect identical consecutive retries.
        command: Shell command line when ``CommandLine`` was passed, otherwise None.
        command_key: Normalized ``binary [subcommand]`` key for shell commands, otherwise None.
        paths: Absolute filesystem paths appearing in tool arguments.
        poll: True when this call is a polling status/list call against a background task.
        board: True when this call is a ``read_board`` or ``swarm_wait`` call.
        between_prev: Strongest message kind between the previous call and this one.
    """

    step: int
    ts: datetime.datetime
    name: str
    signature: str
    command: str | None
    command_key: str | None
    paths: list[str]
    poll: bool = False
    board: bool = False
    between_prev: str = "nothing"


@dataclasses.dataclass(slots=True)
class ToolResult:
    """The transcript step carrying a tool's output, paired with its originating call when available.

    Attributes:
        step: Transcript ``step_index`` of the ``GENERIC`` tool result step.
        ts: Timestamp of the tool result step.
        call: Originating ``ToolCall``, or None if unpaired.
        exit_code: Shell exit code for ``run_command`` results, otherwise None.
        error: Truncated tool error string, or None when no error occurred.
        background: True when the tool reported running as a background task.
        sandbox_block: True when the output or error indicates a sandbox or permission denial.
        excerpt: Informative tail excerpt kept only for failing or blocked results.
        structured_exit: True when ``exit_code`` came from the structured transcript field rather than output text.
        board_empty: True when this result is a non-error ``read_board`` response with an empty ``messages`` array.
    """

    step: int
    ts: datetime.datetime
    call: ToolCall | None
    exit_code: int | None
    error: str | None
    background: bool
    sandbox_block: bool
    excerpt: str = ""
    structured_exit: bool = False
    board_empty: bool = False

    @property
    def failed(self) -> bool:
        """Whether this result represents a failed command (excluding exit 1 from no-match commands)."""
        if self.exit_code in (None, 0):
            return False
        key = (self.call.command_key or "") if self.call is not None else ""
        return not (self.exit_code == 1 and key.split(" ", 1)[0] in EXIT1_NO_MATCH)

    @property
    def label(self) -> str:
        """Short label of what ran: command key for shell commands, or tool name otherwise."""
        if self.call is None:
            return "(unpaired)"
        return self.call.command_key or self.call.name

    @property
    def target(self) -> str:
        """Human-readable target acted on: cleaned command line for shell calls, or tool plus paths."""
        if self.call is None:
            return "(unpaired result)"
        if self.call.command:
            return display_command(self.call.command)
        return f"{self.call.name} {' '.join(self.call.paths)}".strip()


def _check_result_for_call(
    call: ToolCall,
    result_by_call: Mapping[int, ToolResult],
) -> ToolResult | None:
    """Return the evaluated ToolResult if ``call`` is a non-sandbox-blocked verification command."""
    if not call.command or not is_check_command(call.command, call.command_key or ""):
        return None
    result = result_by_call.get(id(call))
    if result is None or result.exit_code is None or result.sandbox_block:
        return None  # A check the sandbox refused to run says nothing about the code.
    return result


def _friction_score_from_counts(
    *,
    corrections: int,
    retries: int,
    failed_commands: int,
    tool_errors: int,
    sandbox_blocked: int,
    compactions: int,
    rapid_repeats: int,
    edit_fail_cycles: int,
) -> int:
    """Compute the weighted friction score from pre-aggregated signal counts."""
    return (
        3 * corrections
        + 2 * retries
        + failed_commands
        + tool_errors
        + sandbox_blocked
        + compactions
        + rapid_repeats
        + edit_fail_cycles
    )


@dataclasses.dataclass(slots=True)
class Session:
    """Everything extracted from a single conversation transcript.

    Attributes:
        conv_id: Full conversation identifier (directory name under the brain directory).
        brain: Brain source label (for example, ``antigravity`` or ``jetski``).
        path: Path to the underlying ``transcript.jsonl`` file.
        kind: Session classification: ``user``, ``subagent``, ``automated``, ``tooling``, or ``empty``.
        original_kind: Unpromoted classification recorded before ``--include-*`` flags run.
        brain_path: Resolved brain directory path owning this session's transcript.
        parent_id: Parent conversation ID for subagent sessions, otherwise None.
        brief: Opening brief text for subagent sessions.
        tz: Local timezone inferred from the first user request metadata (defaults to UTC).
        started: Timestamp of the first step in the transcript, or None when empty.
        ended: Timestamp of the last step in the transcript, or None when empty.
        steps: Total number of JSONL steps parsed from the transcript.
        agent_turns: Total number of ``PLANNER_RESPONSE`` steps.
        input_tokens: Cumulative uncached input tokens across all agent turns.
        output_tokens: Cumulative output tokens across all agent turns.
        cache_read_tokens: Cumulative prompt-cache read tokens across all agent turns.
        compactions: Number of ``CHECKPOINT`` compaction steps.
        api_errors: Truncated error text strings from ``ERROR_MESSAGE`` steps.
        api_error_codes: Structured ``error_code`` integers aligned with ``api_errors``.
        user_messages: Ordered list of parsed human user turns.
        tool_calls: Ordered list of parsed tool calls.
        tool_results: Ordered list of parsed tool results.
        active_seconds: Cumulative elapsed seconds across steps separated by at most ``IDLE_GAP_SECONDS``.
        max_streak: Longest streak of consecutive tool calls between user turns.
        retries: Count of identical consecutive tool calls with no message in between.
        retry_tools: Counter of consecutive retry counts keyed by tool name.
        rechecks_after_wakeup: Count of identical calls separated only by a system message (informational).
        recheck_tools: Counter of re-check counts keyed by tool name.
        polls: Count of ``manage_task`` status/list polling calls.
        board_calls: Count of ``read_board`` and ``swarm_wait`` calls (informational).
        board_reads_empty: Count of non-error ``read_board`` calls returning an empty ``messages`` array.
        last_step_type: Type string of the final transcript step.
        last_step_status: Status string of the final transcript step.
        last_tool: Name of the most recent tool called by the agent.
        final_reply: Content of the last non-empty ``PLANNER_RESPONSE``.
        turn_contexts: Input plus cache-read token totals for each non-zero agent turn.
        turns: Ordered per-turn usage records.
        turn_latencies: Elapsed seconds from ``PLANNER_RESPONSE`` to the immediately following ``GENERIC`` step.
    """

    conv_id: str
    brain: str
    path: pathlib.Path
    kind: str = "user"
    original_kind: str = "user"
    role: str = "main"
    worker: str = "main"
    brain_path: pathlib.Path | None = None
    parent_id: str | None = None
    brief: str = ""
    tz: datetime.timezone = datetime.UTC
    started: datetime.datetime | None = None
    ended: datetime.datetime | None = None
    steps: int = 0
    agent_turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    compactions: int = 0
    api_errors: list[str] = dataclasses.field(default_factory=list)
    api_error_codes: list[int | None] = dataclasses.field(default_factory=list)
    user_messages: list[UserMessage] = dataclasses.field(default_factory=list)
    tool_calls: list[ToolCall] = dataclasses.field(default_factory=list)
    tool_results: list[ToolResult] = dataclasses.field(default_factory=list)
    active_seconds: float = 0.0
    max_streak: int = 0
    nudges: int = 0
    has_finish_call: bool = False
    last_step_is_nudge: bool = False
    last_result_finish_ok: bool = False
    retries: int = 0
    retry_tools: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    rechecks_after_wakeup: int = 0
    recheck_tools: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    polls: int = 0
    board_calls: int = 0
    board_reads_empty: int = 0
    last_step_type: str = ""
    last_step_status: str = ""
    last_tool: str = ""
    final_reply: str = ""
    turn_contexts: list[int] = dataclasses.field(default_factory=list)
    turns: list[TurnUsage] = dataclasses.field(default_factory=list)
    turn_latencies: list[float] = dataclasses.field(default_factory=list)

    @property
    def short_id(self) -> str:
        """First eight characters of the conversation ID, used in tables."""
        return self.conv_id[:8]

    # ---- dev-loop analysis ------------------------------------------------------------------------------------------
    def dev_loop(self) -> dict[str, Any]:
        """Compute edit-to-check verification cycles for this session.

        A cycle is one or more edits followed by a failing check command (test, build, lint, validate) before the
        next user turn. ``max_fix_attempts`` is the longest run of consecutive failing checks with edits in between.

        Returns:
            A dict containing edit counts, check counts, edit-fail cycles, max fix attempts, ``ended_red``,
            and top failing check commands.
        """
        edits_since_check = 0
        cycles = 0
        failing_streak = 0
        max_attempts = 0
        checks_run = 0
        checks_failed = 0
        ended_red = False
        failing_checks: collections.Counter[str] = collections.Counter()
        result_by_call = {id(result.call): result for result in self.tool_results if result.call is not None}
        user_steps = sorted(message.step for message in self.user_messages)
        next_user = 0
        for call in self.tool_calls:
            while next_user < len(user_steps) and user_steps[next_user] < call.step:
                next_user += 1  # A user turn in between breaks the edit->check causal chain.
                edits_since_check = 0
                failing_streak = 0
            if call.name in EDIT_TOOLS:
                edits_since_check += 1
                continue
            result = _check_result_for_call(call, result_by_call)
            if result is None:
                continue
            checks_run += 1
            if result.exit_code != 0:
                checks_failed += 1
                if edits_since_check > 0:
                    failing_checks[call.command_key or "?"] += 1
                    cycles += 1
                    failing_streak += 1
                    max_attempts = max(max_attempts, failing_streak)
                ended_red = True
            else:
                failing_streak = 0
                ended_red = False
            edits_since_check = 0
        edits = sum(1 for call in self.tool_calls if call.name in EDIT_TOOLS)
        return {
            "edits": edits,
            "checks_run": checks_run,
            "checks_failed": checks_failed,
            "edit_fail_cycles": cycles,
            "max_fix_attempts": max_attempts,
            "ended_red": ended_red and checks_run > 0,
            "failing_checks": dict(failing_checks.most_common(5)),
        }

    # ---- context and cost pressure ----------------------------------------------------------------------------------
    def pressure(self) -> dict[str, Any]:
        """Compute deterministic context and cost pressure signals for this session.

        Returns:
            A dict containing pasted-log counts, peak context tokens, late growth ratio,
            read/edit churn maps, and median/p90 turn latencies.
        """
        large = [len(message.text) for message in self.user_messages if len(message.text) > LARGE_USER_MESSAGE_CHARS]
        contexts = self.turn_contexts
        growth = None
        if len(contexts) >= 20:
            quarter = max(1, len(contexts) // 4)
            early = statistics.median(contexts[:quarter])
            late = statistics.median(contexts[-quarter:])
            growth = round(late / early, 1) if early > 0 else None
        reads: collections.Counter[str] = collections.Counter()
        edits: collections.Counter[str] = collections.Counter()
        for call in self.tool_calls:
            if call.name in READ_TOOLS:
                reads.update(call.paths)
            if call.name in EDIT_TOOLS:
                edits.update(call.paths)
        churned_reads = {path: count for path, count in reads.items() if count >= READ_CHURN_MIN}
        churned_edits = {path: count for path, count in edits.items() if count >= EDIT_CHURN_MIN}
        latencies = sorted(self.turn_latencies)
        p90 = latencies[int(len(latencies) * 0.9) - 1] if len(latencies) >= 10 else None
        return {
            "large_user_messages": len(large),
            "largest_user_message_chars": max(large, default=0),
            "peak_context_tokens": max(contexts, default=0),
            "late_growth_ratio": growth,
            "read_churn_files": churned_reads,
            "edit_churn_files": churned_edits,
            "median_turn_seconds": round(statistics.median(latencies), 1) if latencies else None,
            "p90_turn_seconds": round(p90, 1) if p90 is not None else None,
        }

    @property
    def title(self) -> str:
        """First user request (or subagent brief), trimmed for summary tables."""
        if not self.user_messages:
            return f"[subagent] {_one_line(self.brief, 90)}" if self.brief else "(no user input)"
        text = re.sub(r"^/[a-z0-9-]+\s*", "", self.user_messages[0].text)
        return _one_line(text, 100) or "(empty request)"

    @property
    def duration_seconds(self) -> float:
        """Wall-clock span in seconds between the first and last step."""
        if self.started is not None and self.ended is not None:
            return (self.ended - self.started).total_seconds()
        return 0.0

    @property
    def corrections(self) -> list[UserMessage]:
        """User turns that read as corrections of the agent."""
        return [message for message in self.user_messages if message.correction_score >= 2]

    @property
    def non_english_followups(self) -> int:
        """Count of follow-up user turns (excluding the initial request) containing non-ASCII letters."""
        return sum(1 for message in self.user_messages[1:] if has_non_ascii_letters(message.text))

    @property
    def rapid_followups(self) -> int:
        """Count of short user turns sent within seconds of the previous reply."""
        return sum(1 for message in self.user_messages if message.rapid_followup)

    @property
    def rapid_repeats(self) -> int:
        """Count of rapid follow-ups repeating the previous user message or scoring as a correction."""
        return sum(1 for message in self.user_messages if message.rapid_repeat)

    @property
    def rapid_after_cancel(self) -> int:
        """Count of rapid follow-ups immediately following a CANCELED or ERROR step."""
        return sum(1 for message in self.user_messages if message.rapid_after_cancel)

    @property
    def tool_errors(self) -> list[ToolResult]:
        """Tool results carrying an error string."""
        return [result for result in self.tool_results if result.error]

    @property
    def failed_commands(self) -> list[ToolResult]:
        """Failed ``run_command`` results (excluding exit 1 from no-match commands)."""
        return [result for result in self.tool_results if result.failed]

    @property
    def sandbox_blocked(self) -> list[ToolResult]:
        """Tool results that hit a sandbox or permission denial."""
        return [result for result in self.tool_results if result.sandbox_block]

    @property
    def files_edited(self) -> set[str]:
        """Distinct absolute paths touched by editing tools."""
        edited: set[str] = set()
        for call in self.tool_calls:
            if call.name in EDIT_TOOLS:
                edited.update(call.paths)
        return edited

    @property
    def commits(self) -> int:
        """Approximate count of successful ``git commit`` invocations."""
        return sum(
            1
            for result in self.tool_results
            if result.exit_code == 0 and result.call is not None and "git commit" in (result.call.command or "")
        )

    @property
    def repeated_failures(self) -> collections.Counter[str]:
        """Command keys that failed at least twice in this session."""
        counts = collections.Counter(
            result.call.command_key
            for result in self.failed_commands
            if result.call is not None and result.call.command_key
        )
        return collections.Counter({key: count for key, count in counts.items() if count >= 2})

    @property
    def friction_score(self) -> int:
        """Weighted friction score used to rank sessions for deep dives; higher is worse."""
        return _friction_score_from_counts(
            corrections=len(self.corrections),
            retries=self.retries,
            failed_commands=len(self.failed_commands),
            tool_errors=len(self.tool_errors),
            sandbox_blocked=len(self.sandbox_blocked),
            compactions=self.compactions,
            rapid_repeats=self.rapid_repeats,
            edit_fail_cycles=self.dev_loop()["edit_fail_cycles"],
        )

    @property
    def outcome(self) -> str:
        """Best-effort description of how the session ended."""
        if self.last_step_status == "RUNNING":
            return "background task still running"
        if self.last_step_is_nudge:
            return "ended on a harness nudge"
        if self.last_step_type == "USER_INPUT":
            return "ended on a user message (cancelled or unanswered)"
        if self.last_tool == "ask_question":
            return "waiting on a question to the user"
        if self.last_step_status == "ERROR":
            return "ended on a tool error"
        if self.last_result_finish_ok:
            return "completed (finish tool)"
        if self.last_step_type == "PLANNER_RESPONSE":
            return "completed turn"
        return f"ended on {self.last_step_type or 'unknown'}"

    def workspace(self) -> str:
        """Infer the workspace root from the most common project root touched by tool calls.

        Returns:
            A tilde-shortened workspace root path, or ``"(no files touched)"`` when none apply.
        """
        home = str(pathlib.Path.home())
        roots: collections.Counter[pathlib.Path] = collections.Counter()
        for call in self.tool_calls:
            for path_str in call.paths:
                if path_str.startswith(f"{home}/.gemini"):
                    continue
                if path_str.startswith(f"{home}/") or not path_str.startswith(IGNORED_PATH_PREFIXES):
                    roots[_workspace_root(pathlib.Path(path_str).parent)] += 1
        if not roots:
            return "(no files touched)"
        return _tilde(roots.most_common(1)[0][0])


def _path_exists(path: pathlib.Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


@functools.lru_cache(maxsize=4096)
def _workspace_root(directory: pathlib.Path) -> pathlib.Path:
    """Walk up from ``directory`` to the nearest ancestor that looks like a project root.

    Falls back to at most two components below ``$HOME`` (e.g. ``~/Develop/project``) when no marker file exists,
    which also covers workspaces that were deleted since the session ran.
    """
    home = pathlib.Path.home()
    for candidate in (directory, *directory.parents):
        if candidate in (home, home.parent, pathlib.Path("/")):
            break
        if any(_path_exists(candidate / marker) for marker in WORKSPACE_MARKERS):
            return candidate
    try:
        rel = directory.relative_to(home)
    except ValueError:
        return pathlib.Path(*directory.parts[:3]) if len(directory.parts) > 3 else directory
    return home.joinpath(*rel.parts[:2]) if rel.parts else directory


def _has_rules_file(workspace: str) -> bool | None:
    """Return whether ``workspace`` has a project rules file or rules directory (read-only stat).

    Returns ``None`` when ``workspace`` is not a concrete project path (such as ``"(no files touched)"``, ``"~"``,
    or ``"/"``) or when the directory does not exist on this host.
    """
    if not workspace.startswith(("~/", "/")):
        return None
    root = pathlib.Path(workspace).expanduser()
    if root in (pathlib.Path.home(), pathlib.Path("/")):
        return None
    try:
        if not root.is_dir():
            return None
        return any((root / name).is_file() for name in WORKSPACE_RULES_FILES) or any(
            (root / rel).is_dir() for rel in WORKSPACE_RULES_DIRS
        )
    except OSError:
        return None


# --------------------------------------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------------------------------------
def _parse_ts(raw: str | None) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=datetime.UTC)


_TRUNCATED_RE = re.compile(r"\n<truncated \d+ bytes>$")


def _unquote(value: Any) -> Any:
    """Unwrap one level of JSON string quoting commonly present in transcript tool arguments."""
    if not isinstance(value, str) or len(value) < 2 or value[0] != '"':
        return value
    if value[-1] == '"':
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value[1:-1]
    if _TRUNCATED_RE.search(value):
        return re.sub(r'\\(["\\])', r"\1", value[1:])
    return value


def _one_line(text: str, limit: int) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip()
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def _tilde(path: pathlib.Path | str) -> str:
    text = str(path)
    home = str(pathlib.Path.home())
    return "~" + text[len(home) :] if text.startswith(home) else text


def _request_text(content: str) -> str:
    match = REQUEST_RE.search(content)
    return (match.group(1) if match is not None else content).strip()


def _tz_from_content(content: str) -> datetime.timezone | None:
    match = LOCAL_TIME_RE.search(content)
    if match is None:
        return None
    offset = match.group(1)
    if offset == "Z":
        return datetime.UTC
    sign = 1 if offset[0] == "+" else -1
    hours, minutes = int(offset[1:3]), int(offset[4:6])
    return datetime.timezone(sign * datetime.timedelta(hours=hours, minutes=minutes))


def _mask_substitutions(command: str) -> tuple[str, list[str]]:
    """Replace ``$(...)`` groups (up to three nesting levels) with placeholders so separators inside are ignored."""
    groups: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        groups.append(match.group(0))
        return f"\x00{len(groups) - 1}\x00"

    masked = command
    for _ in range(3):
        updated = SUBST_RE.sub(_replace, masked)
        if updated == masked:
            break
        masked = updated
    return masked, groups


def _unmask(text: str, groups: Sequence[str]) -> str:
    for _ in range(3):
        text = PLACEHOLDER_RE.sub(lambda match: groups[int(match.group(1))], text)
    return text


def display_command(command: str) -> str:
    """Format a command line for humans by dropping leading ``VAR=value`` assignments from every segment.

    Args:
        command: Raw shell command line.

    Returns:
        Command line with per-segment environment prefixes stripped.
    """
    masked, groups = _mask_substitutions(command)
    segments = re.split(r"(\s*&&\s*|\s*;\s*|\s*\|\s*)", masked)
    stripped = "".join(ENV_PREFIX_RE.sub("", seg) if idx % 2 == 0 else seg for idx, seg in enumerate(segments))
    return _unmask(stripped, groups).strip()


def _first_command_tokens(command: str) -> list[str]:
    """Return unwrapped tokens for the first non-setup command segment, or empty if shell-only."""
    masked, groups = _mask_substitutions(command)
    segments = [segment.strip() for segment in re.split(r"&&|\|\||;|\|", masked) if segment.strip()]
    for segment in segments:
        cleaned = ENV_PREFIX_RE.sub("", segment)
        try:
            tokens = shlex.split(_unmask(cleaned, groups))
        except ValueError:
            tokens = _unmask(cleaned, groups).split()
        tokens = _unwrap(tokens)
        if not tokens or tokens[0] in {"cd", "export", "set", "source", ".", "pushd", "popd", "unset"}:
            continue
        if ASSIGNMENT_RE.match(tokens[0]):
            continue
        return tokens
    return []


def command_key(command: str) -> str:
    """Normalize a shell command line to ``binary [subcommand]`` for grouping.

    Skips leading ``cd``/``export``/``VAR=value`` segments and wrapper tokens (``time``, ``sudo``, ``env``,
    ``uv run``, ``uv tool run``) so the key names the program that did the work.

    Args:
        command: Raw shell command line.

    Returns:
        Normalized grouping key such as ``pytest``, ``git status``, ``python3 (inline)``, or ``(shell only)``.
    """
    tokens = _first_command_tokens(command)
    if not tokens:
        return "(shell only)"
    if tokens[0] in SHELL_KEYWORDS:
        return "(shell control flow)"  # Control-flow blocks run work inside, keyed separately.
    binary = pathlib.Path(tokens[0]).name
    if binary in {"python", "python3"} and len(tokens) > 1 and tokens[1] in {"-", "-c"}:
        return f"{binary} (inline)"
    if binary in SUBCOMMAND_BINARIES and len(tokens) > 1 and not tokens[1].startswith(("/", "-")):
        return f"{binary} {tokens[1]}"
    return binary


def _unwrap(tokens: Sequence[str]) -> list[str]:
    """Drop wrapper programs so ``uv tool run ruff check`` is keyed as ``ruff check``."""
    remaining = list(tokens)
    while remaining:
        head = pathlib.Path(remaining[0]).name
        if head in {"time", "sudo", "nohup", "exec", "command", "env", "uvx"} or ASSIGNMENT_RE.match(remaining[0]):
            remaining = remaining[1:]
        elif head == "uv" and len(remaining) > 1 and remaining[1] == "run":
            remaining = remaining[2:]
        elif head == "uv" and len(remaining) > 2 and remaining[1] == "tool" and remaining[2] == "run":
            remaining = remaining[3:]
        else:
            return remaining
    return remaining


def _extract_tool_call(step: int, ts: datetime.datetime, raw: Mapping[str, Any]) -> ToolCall:
    name = str(raw.get("name") or "unknown")
    args = {key: _unquote(value) for key, value in (raw.get("args") or {}).items()}
    command = None
    paths: list[str] = []
    for key, value in args.items():
        if key == "CommandLine" and isinstance(value, str):
            command = value
        elif isinstance(value, str) and ABS_PATH_RE.match(value) and len(value) < 400:
            paths.append(value)
    signature = f"{name}:{json.dumps(args, sort_keys=True, default=str)[:2000]}"
    bare = name.removeprefix("default_api:")
    poll = bare in POLL_TOOLS and str(args.get("Action", "status")).lower() in {"status", "list"}
    board = bare in BOARD_TOOLS
    return ToolCall(step, ts, name, signature, command, command_key(command) if command else None, paths, poll, board)


def _score_correction(text: str) -> int:
    """Score a user turn as a correction: strong cue = 3; medium cues = 2 when short or repeated, else 1.

    A single soft word ("instead", "always") buried in a long request is not evidence of a correction.
    """
    score = 3 if STRONG_CORRECTION.search(text) else 0
    medium_hits = len(MEDIUM_CORRECTION.findall(text))
    if medium_hits > 0:
        score += 2 if (medium_hits >= 2 or len(text) < 300) else 1
    return score


def has_non_ascii_letters(text: str) -> bool:
    """Return whether ``text`` contains any non-ASCII alphabetic character.

    Args:
        text: Input string to inspect (non-ASCII punctuation and symbols are ignored).

    Returns:
        True when at least one character satisfies ``ord(ch) > 127`` and ``ch.isalpha()``.
    """
    return any(ord(ch) > 127 and ch.isalpha() for ch in text)


def cjk_bigrams(run: str) -> list[str]:
    """Split an unspaced CJK/Kana run into overlapping character bigrams.

    Args:
        run: Contiguous CJK or Kana character substring.

    Returns:
        Overlapping 2-character bigrams, keeping a single-character run intact and returning ``[]`` when empty.
    """
    if len(run) < 2:
        return [run] if run else []
    return [run[idx : idx + 2] for idx in range(len(run) - 1)]


def _norm_tokens(text: str) -> frozenset[str]:
    """Lowercase ``text``, strip punctuation, and return tokens with character bigrams for CJK/Kana runs."""
    cleaned = re.sub(r"[^\w\s]", "", text.lower())
    tokens: set[str] = set()
    for piece in cleaned.split():
        pos = 0
        for match in _CJK_UNSPACED_RE.finditer(piece):
            if match.start() > pos:
                tokens.add(piece[pos : match.start()])
            tokens.update(cjk_bigrams(match.group(0)))
            pos = match.end()
        if pos < len(piece):
            tokens.add(piece[pos:])
    return frozenset(tokens)


def _is_rapid_repeat(prev_text: str, text: str, correction_score: int) -> bool:
    """Return whether a rapid follow-up reads as a correction or repeats the previous user message."""
    if correction_score >= 2:
        return True
    stripped = re.sub(r"[^\w\s]", "", text.lower()).strip()
    if not stripped or stripped in RAPID_ACK_TOKENS or stripped.isdigit():
        return False
    prev_tokens = _norm_tokens(prev_text)
    cur_tokens = _norm_tokens(text)
    if not prev_tokens or not cur_tokens:
        return False
    return len(prev_tokens & cur_tokens) / len(prev_tokens | cur_tokens) >= RAPID_REPEAT_JACCARD


@dataclasses.dataclass(slots=True)
class _ParseState:
    """Mutable cursor state maintained while streaming steps in ``parse_session``."""

    pending: collections.deque[ToolCall] = dataclasses.field(default_factory=collections.deque)
    prev_ts: datetime.datetime | None = None
    prev_kind: str = ""
    last_model_ts: datetime.datetime | None = None
    awaiting_reply: bool = False  # A human message arrived and no agent turn has answered it yet.
    streak: int = 0
    prev_signature: str | None = None
    between_kind: int = BETWEEN_NONE


def _apply_user_input(
    session: Session,
    state: _ParseState,
    step: int,
    ts: datetime.datetime,
    content: str,
    prev_status: str,
) -> None:
    """Record one human ``USER_INPUT`` or harness nudge step and update message ordering state."""
    text = _request_text(content)
    tz = _tz_from_content(content)
    if tz is not None and not session.user_messages:
        session.tz = tz
    if text == NUDGE_TEXT:
        session.nudges += 1
        session.last_step_is_nudge = True
        state.between_kind = max(state.between_kind, BETWEEN_NUDGE)
        state.pending.clear()
        return
    message = UserMessage(step, ts, text, SLASH_RE.findall(content), SKILL_RE.findall(content))
    if session.user_messages:
        message.correction_score = _score_correction(text)
        if state.last_model_ts is not None and (ts - state.last_model_ts).total_seconds() < RAPID_FOLLOWUP_SECONDS:
            message.rapid_followup = len(text) < RAPID_FOLLOWUP_MAX_CHARS
        if message.rapid_followup:
            message.rapid_repeat = _is_rapid_repeat(session.user_messages[-1].text, text, message.correction_score)
            message.rapid_after_cancel = prev_status in RAPID_CANCEL_STATUSES
    session.user_messages.append(message)
    state.awaiting_reply = True
    session.max_streak = max(session.max_streak, state.streak)
    state.streak = 0
    state.between_kind = max(state.between_kind, BETWEEN_USER)
    session.last_tool = ""
    state.pending.clear()


def _apply_planner_response(
    session: Session,
    state: _ParseState,
    step: int,
    ts: datetime.datetime,
    row: Mapping[str, Any],
    content: str,
) -> None:
    """Record one ``PLANNER_RESPONSE`` step including tokens, turn usage, and tool calls."""
    session.agent_turns += 1
    turn_input = int(row.get("input_tokens") or 0)
    turn_cache = int(row.get("cache_read_tokens") or 0)
    turn_output = int(row.get("output_tokens") or 0)
    session.input_tokens += turn_input
    session.output_tokens += turn_output
    session.cache_read_tokens += turn_cache
    if turn_input > 0 or turn_cache > 0:
        session.turn_contexts.append(turn_input + turn_cache)
    model, effort = split_model(row.get("model"))
    gap_seconds = (ts - state.last_model_ts).total_seconds() if state.last_model_ts is not None else None
    session.turns.append(
        TurnUsage(
            ts=ts,
            model=model,
            effort=effort,
            input_tokens=turn_input,
            cache_read_tokens=turn_cache,
            output_tokens=turn_output,
            gap_seconds=gap_seconds,
            after_user=state.awaiting_reply,
            step=step,
        )
    )
    state.awaiting_reply = False
    state.last_model_ts = ts
    if content:
        session.final_reply = content
    calls = [_extract_tool_call(step, ts, raw_call) for raw_call in row.get("tool_calls") or []]
    for call in calls:
        if call.name.removeprefix("default_api:") == "finish":
            session.has_finish_call = True
        call.between_prev = BETWEEN_LABELS[state.between_kind]
        if call.signature == state.prev_signature:
            if state.between_kind == BETWEEN_NONE:
                session.retries += 1
                session.retry_tools[call.name] += 1
            elif state.between_kind == BETWEEN_SYSTEM:
                session.rechecks_after_wakeup += 1
                session.recheck_tools[call.name] += 1
        state.prev_signature = call.signature
        state.between_kind = BETWEEN_NONE
        session.polls += int(call.poll)
        session.board_calls += int(call.board)
    session.last_tool = calls[-1].name if calls else ""
    session.tool_calls.extend(calls)
    state.streak += len(calls)
    state.pending = collections.deque(calls)


def _apply_system_message(session: Session, content: str) -> None:
    """Detect subagent parent metadata from an initial ``SYSTEM_MESSAGE`` step."""
    sender = MESSAGE_SENDER_RE.search(content)
    brief = content.split("content=", 1)[-1] if "content=" in content else ""
    if sender is not None and (session.kind != "subagent" or session.brief.startswith("[swarm] new board message")):
        session.kind = "subagent"
        session.parent_id = sender.group(1)
        session.brief = brief


def _finalize_session_kind(session: Session, streak: int) -> None:
    """Finalize ``max_streak`` and classify empty, tooling, subagent, automated, or user sessions."""
    session.max_streak = max(session.max_streak, streak)
    if session.steps == 0:
        session.kind = "empty"
    elif session.user_messages and session.user_messages[0].text.startswith(TOOLING_MARKER):
        session.kind = "tooling"  # Improve-agy's own labelling runs must not analyze themselves.
    elif not session.user_messages and session.kind != "subagent":
        session.kind = "subagent"
    elif session.kind != "subagent" and (
        session.has_finish_call or session.nudges > 0 or session.user_messages[0].text.endswith(FINISH_SUFFIX)
    ):
        session.kind = "automated"
    session.original_kind = session.kind
    if session.original_kind == "automated":
        # Later user-channel turns in automated runs are scripted harness prompts, not human corrections.
        for message in session.user_messages:
            message.correction_score = 0
            message.rapid_followup = False
            message.rapid_repeat = False
            message.rapid_after_cancel = False


def _record_step_timing(session: Session, state: _ParseState, ts: datetime.datetime, kind: str) -> None:
    """Update session span, active time, and model turn latency for one transcript step."""
    session.steps += 1
    session.started = session.started or ts
    session.ended = ts
    step_gap = (ts - state.prev_ts).total_seconds() if state.prev_ts is not None else None
    if step_gap is not None and 0 <= step_gap <= IDLE_GAP_SECONDS:
        session.active_seconds += step_gap
        # A planner step is stamped when generation starts, so the gap to the tool step that follows is
        # model thinking + generation time (tool execution is the gap after that step).
        if state.prev_kind == "PLANNER_RESPONSE" and kind == "GENERIC":
            session.turn_latencies.append(step_gap)
    state.prev_ts = ts
    state.prev_kind = kind


def parse_session(transcript: pathlib.Path, brain_label: str) -> Session:
    """Parse one ``transcript.jsonl`` file into a ``Session``.

    Args:
        transcript: Path to a conversation's ``transcript.jsonl`` file.
        brain_label: Name of the parent brain source (for example, ``antigravity``).

    Returns:
        The populated ``Session`` instance for the transcript.
    """
    session = Session(
        conv_id=transcript.parents[2].name,
        brain=brain_label,
        path=transcript,
        brain_path=transcript.parents[3].resolve(),
    )
    state = _ParseState()
    with transcript.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = _parse_ts(row.get("created_at")) or state.prev_ts or datetime.datetime.now(datetime.UTC)
            step = int(row.get("step_index", session.steps))
            kind = str(row.get("type", ""))
            status = str(row.get("status", ""))
            content = row.get("content") or ""
            _record_step_timing(session, state, ts, kind)
            if kind == "USER_INPUT" and "<USER_REQUEST>" not in content and "<SYSTEM_MESSAGE>" in content:
                kind = "SYSTEM_MESSAGE"  # System message delivered through a user step: treat it as one.
            prev_status = session.last_step_status
            session.last_step_type, session.last_step_status = kind, status
            session.last_step_is_nudge = False
            session.last_result_finish_ok = False
            if kind == "USER_INPUT":
                _apply_user_input(session, state, step, ts, content, prev_status)
            elif kind == "PLANNER_RESPONSE":
                _apply_planner_response(session, state, step, ts, row, content)
            elif kind == "GENERIC" and row.get("source") == "MODEL":
                pending_call = state.pending.popleft() if state.pending else None
                result = _tool_result(step, ts, pending_call, row, content)
                if result.board_empty:
                    session.board_reads_empty += 1
                if (
                    pending_call is not None
                    and pending_call.name.removeprefix("default_api:") == "finish"
                    and result.error is None
                    and status != "ERROR"
                ):
                    session.last_result_finish_ok = True
                session.tool_results.append(result)
            elif kind == "CHECKPOINT":
                session.compactions += 1
            elif kind == "ERROR_MESSAGE" and (row.get("error") or row.get("error_code") is not None):
                session.api_errors.append(str(row.get("error") or f"code {row['error_code']}")[:200])
                session.api_error_codes.append(_int_or_none(row.get("error_code")))
            elif kind == "SYSTEM_MESSAGE":
                state.between_kind = max(state.between_kind, BETWEEN_SYSTEM)
                if session.agent_turns == 0 and not session.user_messages:
                    _apply_system_message(session, content)
    _finalize_session_kind(session, state.streak)
    return session


def _tool_result(
    step: int,
    ts: datetime.datetime,
    call: ToolCall | None,
    row: Mapping[str, Any],
    content: str,
) -> ToolResult:
    """Build a ToolResult; exit codes and sandbox text are trusted on shell results, errors on any tool."""
    is_shell = call is not None and call.name == "run_command"
    structured = _int_or_none(row.get("exit_code")) if is_shell else None
    exit_match = EXIT_CODE_RE.search(content) if is_shell and structured is None else None
    exit_code = structured if structured is not None else int(exit_match.group(1)) if exit_match is not None else None
    error = str(row["error"])[:300] if row.get("error") else None
    sandbox = bool(error and SANDBOX_RE.search(error)) or bool(
        is_shell and exit_code not in (None, 0) and SANDBOX_RE.search(content)
    )
    excerpt = _output_excerpt(content) if (exit_code not in (None, 0) or error or sandbox) else ""
    background = bool(BACKGROUND_RE.search(content))
    is_read_board = call is not None and call.name.removeprefix("default_api:") == "read_board"
    board_empty = is_read_board and error is None and '"messages":[]' in re.sub(r"\s+", "", content)
    return ToolResult(
        step,
        ts,
        call,
        exit_code,
        error,
        background,
        sandbox,
        excerpt,
        structured is not None,
        board_empty,
    )


def _int_or_none(value: Any) -> int | None:
    """Return an int from a structured transcript field (int or digit string), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value)
    return None


def _api_error_key(text: str, code: int | None) -> str:
    """Build a group key for an API error, preferring the structured ``error_code`` field."""
    status = API_STATUS_RE.search(text)
    if code is None and (http_match := API_HTTP_CODE_RE.search(text)):
        code = int(http_match.group(1))
    if status is not None and code is not None:
        return f"{status.group(1)} ({code})"
    if status is not None:
        return status.group(1)
    if code is not None:
        return f"code {code}"
    return _normalize_error(re.sub(r"\(attempt \d+\):?", "", text))[:60]


def _output_excerpt(content: str, limit: int = 320) -> str:
    """Keep the informative tail of a tool output by dropping timing boilerplate and sandbox hints."""
    kept = [
        line
        for line in content.splitlines()
        if line.strip()
        and not line.startswith(("Created At:", "Completed At:", "Command exited with code", "Command output:"))
        and "sandbox errors that may or may not" not in line
        and "BypassSandbox" not in line
    ]
    return _one_line(" ⏎ ".join(kept[-6:]), limit)


def _transcript_mtime_ns(path: pathlib.Path) -> int:
    """Return transcript mtime in nanoseconds, or -1 if the file cannot be stat'd."""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def pick_newest_transcript(candidates: Sequence[tuple[pathlib.Path, str]]) -> tuple[pathlib.Path, str] | None:
    """Return the candidate with the newest mtime, breaking ties toward the earlier entry.

    Args:
        candidates: Sequence of ``(transcript_path, brain_label)`` pairs for one conversation ID.

    Returns:
        The winning ``(transcript_path, brain_label)`` pair, or None if ``candidates`` is empty.
    """
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    return max(candidates, key=lambda item: _transcript_mtime_ns(item[0]))


def find_transcript(conv_id: str, brains: Sequence[pathlib.Path]) -> pathlib.Path | None:
    """Resolve the winning transcript for ``conv_id`` across ``brains`` using discovery rules.

    Args:
        conv_id: Full conversation identifier.
        brains: Brain directories to search in priority order.

    Returns:
        Path to the newest matching ``transcript.jsonl`` file, or None when absent.
    """
    candidates = [
        (candidate, brain.parent.name) for brain in brains if (candidate := brain / conv_id / TRANSCRIPT_REL).is_file()
    ]
    chosen = pick_newest_transcript(candidates)
    return chosen[0] if chosen is not None else None


def discover_transcripts(brains: Sequence[pathlib.Path]) -> list[tuple[pathlib.Path, str]]:
    """Discover one ``(transcript_path, brain_label)`` per conversation across ``brains``.

    When a conversation ID exists in multiple brains, keeps the copy with the newest mtime; ties go to the
    earlier brain in ``brains``.

    Args:
        brains: Brain directories to scan.

    Returns:
        List of deduplicated ``(transcript_path, brain_label)`` pairs.
    """
    by_conv: dict[str, list[tuple[pathlib.Path, str]]] = collections.defaultdict(list)
    for brain in brains:
        if not brain.is_dir():
            logger.warning("brain directory not found: %s", brain)
            continue
        label = brain.parent.name  # jetski | antigravity | antigravity-ide | antigravity-cli.
        for conv_dir in brain.iterdir():
            transcript = conv_dir / TRANSCRIPT_REL
            if transcript.is_file():
                by_conv[conv_dir.name].append((transcript, label))
    found: list[tuple[pathlib.Path, str]] = []
    for candidates in by_conv.values():
        chosen = pick_newest_transcript(candidates)
        if chosen is not None:
            found.append(chosen)
    return found


def _load_session_scope() -> types.ModuleType:
    """Import the sibling ``session_scope`` module lazily."""
    import session_scope

    return session_scope


def _load_session_events() -> types.ModuleType:
    """Import the sibling ``session_events`` module lazily."""
    import session_events

    return session_events


def _load_instruction_rules() -> types.ModuleType:
    """Import the sibling ``instruction_rules`` module lazily."""
    import instruction_rules

    return instruction_rules


def load_session_scope(
    args: argparse.Namespace,
    *,
    ignore_exclusions: bool = False,
    include_all_kinds: bool = False,
) -> tuple[list[Session], dict[str, Any]]:
    """Parse transcripts in ``args.brain`` and apply parent chains, roles, exclusions, window, and kind filters.

    Returns:
        ``(sessions, scope_coverage)`` where ``scope_coverage`` carries automated exclusion totals,
        explicit exclusion counts, per-brain coverage rows, and coverage warnings.
    """
    scope_mod = _load_session_scope()
    events_mod = _load_session_events()
    include_cli = bool(getattr(args, "include_cli", False))
    brain_arg = getattr(args, "brain", None)
    scanned = list(brain_arg or default_brains(include_cli=include_cli))
    brain_overridden = bool(getattr(args, "brain_overridden", bool(brain_arg)))
    since, until = _window(args)
    started_since = _coerce_started_since(getattr(args, "started_since", None))

    all_sessions: list[Session] = []
    for transcript, label in discover_transcripts(scanned):
        try:
            all_sessions.append(parse_session(transcript, label))
        except OSError as exc:
            logger.warning("skipping %s: %s", transcript, exc)
            continue

    chains = scope_mod.build_parent_chains(all_sessions)
    events_mod.assign_roles(all_sessions)
    if include_all_kinds:
        eligible = all_sessions
    else:
        eligible = [s for s in all_sessions if s.kind not in ("empty", "tooling") and s.ended is not None]

    in_window = [
        session
        for session in eligible
        if (since is None or (session.ended is not None and session.ended >= since))
        and (until is None or (session.started is not None and session.started < until))
        and (started_since is None or (session.started is not None and session.started >= started_since))
    ]

    if ignore_exclusions:
        excluded_count = 0
        after_exclusion = in_window
    else:
        prefixes = tuple(getattr(args, "exclude_session", None) or ())
        out_dir = getattr(args, "out_dir", None)
        known = scope_mod.known_brains(
            scanned,
            default_brains=DEFAULT_BRAINS,
            cli_brain=CLI_BRAIN,
            state_dir=STATE_DIR,
        )
        exact_ids = scope_mod.infer_out_dir_exclusions(out_dir, known) if out_dir is not None else set()
        after_exclusion = [
            session
            for session in in_window
            if not scope_mod.is_excluded(
                session.conv_id,
                chains.get(session.conv_id, ()),
                prefixes=prefixes,
                exact_ids=exact_ids,
            )
        ]
        excluded_count = len(in_window) - len(after_exclusion)

    sessions_for_brain_coverage = list(after_exclusion)
    automated_roots = {session.conv_id for session in all_sessions if session.original_kind == "automated"}
    include_automated = bool(getattr(args, "include_automated", False))
    include_subagents = bool(getattr(args, "include_subagents", False))

    automated_dropped = 0
    automated_subagents_dropped = 0
    automated_included = 0
    automated_context = 0
    if include_all_kinds:
        population = after_exclusion
    elif include_automated:
        population = after_exclusion
        for session in population:
            if session.original_kind == "automated":
                automated_included += 1
                session.kind = "user"
            elif session.kind == "subagent" and include_subagents:
                session.kind = "user"
    else:
        population = []
        for session in after_exclusion:
            in_auto_tree = session.original_kind == "automated" or any(
                ancestor in automated_roots for ancestor in chains.get(session.conv_id, ())
            )
            if in_auto_tree:
                if session.original_kind == "automated":
                    automated_dropped += 1
                else:
                    automated_subagents_dropped += 1
                automated_context += session.input_tokens + session.cache_read_tokens
                continue
            if session.kind == "subagent" and include_subagents:
                session.kind = "user"
            population.append(session)

    workspace_filter = getattr(args, "workspace", None)
    if workspace_filter and not include_all_kinds:
        needle = workspace_filter.lower()
        kept_roots = {
            session.conv_id
            for session in population
            if session.kind == "user" and needle in session.workspace().lower()
        }
        population = [
            session
            for session in population
            if session.conv_id in kept_roots
            or any(ancestor in kept_roots for ancestor in chains.get(session.conv_id, ()))
        ]

    population.sort(key=_session_start_key)
    if brain_overridden:
        warn_if_empty = {pathlib.Path(path).expanduser().resolve() for path in scanned}
    elif include_cli:
        warn_if_empty = {CLI_BRAIN.expanduser().resolve()}
    else:
        warn_if_empty = set()
    brain_rows, warnings = scope_mod.build_coverage_brains_and_warnings(
        scanned,
        sessions_for_brain_coverage,
        default_brains=DEFAULT_BRAINS,
        cli_brain=CLI_BRAIN,
        state_dir=STATE_DIR,
        since=since,
        until=until,
        started_since=started_since,
        transcript_rel=TRANSCRIPT_REL,
        display_path=_tilde,
        warn_if_empty=warn_if_empty,
    )
    scope_coverage = {
        "automated_sessions": automated_dropped,
        "automated_subagent_sessions": automated_subagents_dropped,
        "automated_included": automated_included,
        "automated_context_tokens": automated_context,
        "excluded_sessions": excluded_count,
        "brains": brain_rows,
        "warnings": warnings,
    }
    return population, scope_coverage


def load_sessions(args: argparse.Namespace) -> list[Session]:
    """Parse all transcripts in ``args.brain`` and apply window, workspace, exclusion, and kind filters.

    Args:
        args: Parsed CLI namespace containing ``brain``, window options, ``workspace``, ``exclude_session``,
            ``include_subagents``, and ``include_automated``.

    Returns:
        Chronologically sorted list of matching user and subagent ``Session`` objects.
    """
    sessions, _ = load_session_scope(args)
    return sessions


def _session_start_key(session: Session) -> datetime.datetime:
    """Return a UTC sort key for chronological session ordering."""
    return session.started if session.started is not None else datetime.datetime.min.replace(tzinfo=datetime.UTC)


def _parse_started_since(raw: str) -> datetime.datetime:
    """Parse ``--started-since`` as local time when naive, or with its explicit offset."""
    if not STARTED_SINCE_RE.match(raw):
        raise argparse.ArgumentTypeError(f"invalid date/datetime {raw!r}; expected YYYY-MM-DD or YYYY-MM-DDTHH:MM")
    try:
        parsed = datetime.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"invalid date/datetime {raw!r}; expected YYYY-MM-DD or YYYY-MM-DDTHH:MM"
        ) from exc
    return parsed if parsed.tzinfo is not None else parsed.astimezone()


def _coerce_started_since(value: datetime.datetime | str | None) -> datetime.datetime | None:
    if value is None or isinstance(value, datetime.datetime):
        return value
    return _parse_started_since(value)


def _local_midnight(raw: str, *, day_offset: int = 0) -> datetime.datetime:
    """Parse ``YYYY-MM-DD`` as local midnight, optionally shifted by whole calendar days."""
    day = datetime.date.fromisoformat(raw) + datetime.timedelta(days=day_offset)
    return datetime.datetime.combine(day, datetime.time.min).astimezone()


def _window(args: argparse.Namespace) -> tuple[datetime.datetime | None, datetime.datetime | None]:
    """Return ``(since, until)`` bounds; ``--since`` and ``--until`` are local dates with exclusive ``until``."""
    until = _local_midnight(args.until, day_offset=1) if args.until else None
    if args.since:
        return _local_midnight(args.since), until
    if args.days is not None and args.days > 0:
        return datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=args.days), until
    return None, until


# --------------------------------------------------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------------------------------------------------
def _fmt_hours(seconds: float) -> str:
    return f"{seconds / 3600:.1f}h"


def _fmt_int(value: int | float) -> str:
    return f"{int(value):,}"


def _fmt_rules_file(value: bool | None) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "-"


def _fmt_pct(numerator: float, denominator: float) -> str:
    return f"{100 * numerator / denominator:.0f}%" if denominator != 0 else "n/a"


def _fmt_opt_pct(value: float | None) -> str:
    return f"{value}%" if value is not None else "n/a"


def _normalize_error(text: str) -> str:
    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>", text)
    text = re.sub(r"/[^\s'\"]+", "<path>", text)
    text = re.sub(r"\d+", "<n>", text)
    return _one_line(text, 110)


def _local_date(ts: datetime.datetime, tz: datetime.timezone) -> str:
    return ts.astimezone(tz).strftime("%Y-%m-%d")


class Evidence:
    """Counter that tracks distinct supporting sessions and sample session IDs per key.

    Attributes:
        counts: Occurrence counts keyed by evidence label.
        seen: Distinct conversation IDs observed per key.
        examples: Up to ``EXAMPLE_SESSIONS`` short session IDs recorded per key.
    """

    def __init__(self) -> None:
        """Initialize empty occurrence, session, and example buckets."""
        self.counts: collections.Counter[str] = collections.Counter()
        self.seen: dict[str, set[str]] = collections.defaultdict(set)
        self.examples: dict[str, list[str]] = collections.defaultdict(list)

    def add(self, key: str, session: Session) -> None:
        """Record one occurrence of ``key`` attributed to ``session``.

        Args:
            key: Evidence grouping label (for example, normalized error text or command key).
            session: Session where the evidence occurred.
        """
        self.counts[key] += 1
        self.seen[key].add(session.conv_id)
        if session.short_id not in self.examples[key] and len(self.examples[key]) < EXAMPLE_SESSIONS:
            self.examples[key].append(session.short_id)

    def top(self, limit: int) -> list[dict[str, Any]]:
        """Return the ``limit`` most frequent evidence keys with counts and example sessions.

        Args:
            limit: Maximum number of ranked evidence entries to return.

        Returns:
            List of dicts with ``key``, ``count``, ``session_count``, and ``sessions``.
        """
        return [
            {"key": key, "count": count, "session_count": len(self.seen[key]), "sessions": self.examples[key]}
            for key, count in self.counts.most_common(limit)
        ]


@dataclasses.dataclass(slots=True)
class _AggregateBuckets:
    """Intermediate accumulators collected in a single pass over user sessions."""

    by_workspace: dict[str, collections.Counter[str]] = dataclasses.field(
        default_factory=lambda: collections.defaultdict(collections.Counter)
    )
    tools: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    commands: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    slash: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    skills: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    errors: Evidence = dataclasses.field(default_factory=Evidence)
    failed_cmds: Evidence = dataclasses.field(default_factory=Evidence)
    sandbox_targets: Evidence = dataclasses.field(default_factory=Evidence)
    repeated: Evidence = dataclasses.field(default_factory=Evidence)
    retried: Evidence = dataclasses.field(default_factory=Evidence)
    rechecks: Evidence = dataclasses.field(default_factory=Evidence)
    failing_checks: Evidence = dataclasses.field(default_factory=Evidence)
    read_churn: Evidence = dataclasses.field(default_factory=Evidence)
    edit_churn: Evidence = dataclasses.field(default_factory=Evidence)
    api_codes: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    days: set[str] = dataclasses.field(default_factory=set)
    dev_loops: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    pressures: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    all_latencies: list[float] = dataclasses.field(default_factory=list)
    all_edited_files: set[str] = dataclasses.field(default_factory=set)
    total_commands: int = 0
    command_results: list[ToolResult] = dataclasses.field(default_factory=list)
    friction_totals: dict[str, int] = dataclasses.field(default_factory=dict)


def _record_session_evidence(
    session: Session,
    buckets: _AggregateBuckets,
    dev_loop: Mapping[str, Any],
    pressure: Mapping[str, Any],
    tool_errors: Sequence[ToolResult],
    failed_commands: Sequence[ToolResult],
    sandbox_blocked: Sequence[ToolResult],
) -> None:
    """Fold one session's errors, failures, churn, and API codes into ``buckets``."""
    for key, count in dev_loop["failing_checks"].items():
        for _ in range(count):
            buckets.failing_checks.add(key, session)
    for path in pressure["read_churn_files"]:
        buckets.read_churn.add(_tilde(path), session)
    for path in pressure["edit_churn_files"]:
        buckets.edit_churn.add(_tilde(path), session)
    for result in tool_errors:
        buckets.errors.add(_normalize_error(result.error or ""), session)
    for result in failed_commands:
        if result.call is not None and result.call.command_key:
            buckets.failed_cmds.add(result.call.command_key, session)
    for result in sandbox_blocked:
        buckets.sandbox_targets.add(result.label, session)
    for key in session.repeated_failures:
        buckets.repeated.add(key, session)
    for tool, count in session.retry_tools.items():
        for _ in range(count):
            buckets.retried.add(tool, session)
    for tool, count in session.recheck_tools.items():
        for _ in range(count):
            buckets.rechecks.add(tool, session)
    for err, code in zip(session.api_errors, session.api_error_codes, strict=True):
        buckets.api_codes[_api_error_key(err, code)] += 1


def _accumulate_session(
    session: Session,
    buckets: _AggregateBuckets,
    friction: MutableMapping[str, int],
    tz: datetime.timezone,
) -> None:
    """Fold one user session's metrics and evidence into ``buckets`` and ``friction``."""
    buckets.days.add(_local_date(session.started or session.ended or datetime.datetime.now(datetime.UTC), tz))
    dev_loop = session.dev_loop()
    pressure = session.pressure()
    buckets.dev_loops[session.conv_id] = dev_loop
    buckets.pressures[session.conv_id] = pressure
    buckets.all_latencies.extend(session.turn_latencies)
    buckets.all_edited_files.update(session.files_edited)

    corrections = session.corrections
    tool_errors = session.tool_errors
    failed_commands = session.failed_commands
    sandbox_blocked = session.sandbox_blocked
    rapid_repeats = session.rapid_repeats
    score = _friction_score_from_counts(
        corrections=len(corrections),
        retries=session.retries,
        failed_commands=len(failed_commands),
        tool_errors=len(tool_errors),
        sandbox_blocked=len(sandbox_blocked),
        compactions=session.compactions,
        rapid_repeats=rapid_repeats,
        edit_fail_cycles=dev_loop["edit_fail_cycles"],
    )

    for message in session.user_messages:
        buckets.slash.update(message.slash_commands)
        buckets.skills.update(message.skills)
    buckets.by_workspace[session.workspace()].update(
        sessions=1,
        user_messages=len(session.user_messages),
        tool_calls=len(session.tool_calls),
        tokens=session.input_tokens + session.output_tokens,
        friction=score,
        active_seconds=int(session.active_seconds),
        corrections=len(corrections),
    )
    for call in session.tool_calls:
        buckets.tools[call.name] += 1
        if call.command_key:
            buckets.commands[call.command_key] += 1
            buckets.total_commands += 1
    for result in session.tool_results:
        if result.call is not None and result.call.name == "run_command":
            buckets.command_results.append(result)

    _record_session_evidence(session, buckets, dev_loop, pressure, tool_errors, failed_commands, sandbox_blocked)

    friction["corrections"] += len(corrections)
    friction["rapid_followups"] += session.rapid_followups
    friction["rapid_repeats"] += rapid_repeats
    friction["rapid_after_cancel"] += session.rapid_after_cancel
    friction["retries"] += session.retries
    friction["rechecks_after_wakeup"] += session.rechecks_after_wakeup
    friction["polls"] += session.polls
    friction["board_calls"] += session.board_calls
    friction["board_reads_empty"] += session.board_reads_empty
    friction["failed_commands"] += len(failed_commands)
    friction["tool_errors"] += len(tool_errors)
    friction["sandbox_blocks"] += len(sandbox_blocked)
    friction["compactions"] += session.compactions
    friction["api_errors"] += len(session.api_errors)
    friction["nudges"] += session.nudges
    friction["unfinished_sessions"] += int(session.outcome not in ("completed turn", "completed (finish tool)"))
    friction["edit_fail_cycles"] += dev_loop["edit_fail_cycles"]
    friction["large_user_messages"] += pressure["large_user_messages"]


def _collect_session_aggregates(users: Sequence[Session], tz: datetime.timezone) -> _AggregateBuckets:
    """Collect cross-session counters and evidence in one pass over ``users``."""
    buckets = _AggregateBuckets()
    friction = {
        "corrections": 0,
        "rapid_followups": 0,
        "rapid_repeats": 0,
        "rapid_after_cancel": 0,
        "retries": 0,
        "rechecks_after_wakeup": 0,
        "polls": 0,
        "board_calls": 0,
        "board_reads_empty": 0,
        "failed_commands": 0,
        "tool_errors": 0,
        "sandbox_blocks": 0,
        "compactions": 0,
        "api_errors": 0,
        "nudges": 0,
        "unfinished_sessions": 0,
        "edit_fail_cycles": 0,
        "large_user_messages": 0,
    }
    for session in users:
        _accumulate_session(session, buckets, friction, tz)
    buckets.friction_totals = friction
    return buckets


def _build_dev_loop_summary(
    users: Sequence[Session],
    dev_loops: Mapping[str, Mapping[str, Any]],
    failing_checks: Evidence,
    edit_fail_cycles: int,
) -> dict[str, Any]:
    """Assemble the cross-session ``dev_loop`` summary block."""
    stuck = sorted(
        (session for session in users if dev_loops[session.conv_id]["max_fix_attempts"] >= 3),
        key=lambda session: -dev_loops[session.conv_id]["max_fix_attempts"],
    )
    return {
        "edits": sum(loop["edits"] for loop in dev_loops.values()),
        "checks_run": sum(loop["checks_run"] for loop in dev_loops.values()),
        "checks_failed": sum(loop["checks_failed"] for loop in dev_loops.values()),
        "edit_fail_cycles": edit_fail_cycles,
        "sessions_ended_red": sum(1 for loop in dev_loops.values() if loop["ended_red"]),
        "stuck_sessions": [
            {
                "conv_id": session.short_id,
                "attempts": dev_loops[session.conv_id]["max_fix_attempts"],
                "title": session.title,
            }
            for session in stuck[:8]
        ],
        "failing_checks": failing_checks.top(10),
    }


def _build_pressure_summary(
    users: Sequence[Session],
    pressures: Mapping[str, Mapping[str, Any]],
    all_latencies: Sequence[float],
    read_churn: Evidence,
    edit_churn: Evidence,
    large_user_messages: int,
) -> tuple[dict[str, Any], list[Session]]:
    """Assemble the cross-session ``pressure`` summary block and return late-growth sessions."""
    sorted_latencies = sorted(all_latencies)
    p90_turn = sorted_latencies[int(len(sorted_latencies) * 0.9) - 1] if len(sorted_latencies) >= 10 else None
    late_growth = sorted(
        (
            session
            for session in users
            if (pressures[session.conv_id]["late_growth_ratio"] or 0) >= LATE_GROWTH_RATIO
            and pressures[session.conv_id]["peak_context_tokens"] >= LATE_GROWTH_MIN_PEAK
        ),
        key=lambda session: -(pressures[session.conv_id]["late_growth_ratio"] or 0),
    )
    slow = sorted(
        (session for session in users if (pressures[session.conv_id]["p90_turn_seconds"] or 0) >= 120),
        key=lambda session: -(pressures[session.conv_id]["p90_turn_seconds"] or 0),
    )
    summary = {
        "large_user_messages": large_user_messages,
        "largest_user_message_chars": max(
            (item["largest_user_message_chars"] for item in pressures.values()), default=0
        ),
        "peak_context_tokens": max((item["peak_context_tokens"] for item in pressures.values()), default=0),
        "late_growth_sessions": [
            {
                "conv_id": session.short_id,
                "ratio": pressures[session.conv_id]["late_growth_ratio"],
                "peak_context": pressures[session.conv_id]["peak_context_tokens"],
                "compactions": session.compactions,
            }
            for session in late_growth[:8]
        ],
        "read_churn": read_churn.top(8),
        "edit_churn": edit_churn.top(8),
        "median_turn_seconds": round(statistics.median(sorted_latencies), 1) if sorted_latencies else None,
        "p90_turn_seconds": round(p90_turn, 1) if p90_turn is not None else None,
        "slow_sessions": [
            {
                "conv_id": session.short_id,
                "p90": pressures[session.conv_id]["p90_turn_seconds"],
                "turns": session.agent_turns,
            }
            for session in slow[:8]
        ],
    }
    return summary, late_growth


def _build_totals_summary(
    users: Sequence[Session],
    subagents: Sequence[Session],
    total_user_msgs: int,
    total_tool_calls: int,
    total_commands: int,
    all_edited_files: Collection[str],
) -> dict[str, Any]:
    """Assemble the ``totals`` summary block across user and subagent sessions."""
    total_input = sum(session.input_tokens for session in users)
    total_cache = sum(session.cache_read_tokens for session in users)
    total_context = total_input + total_cache
    return {
        "user_messages": total_user_msgs,
        "agent_turns": sum(session.agent_turns for session in users),
        "tool_calls": total_tool_calls,
        "commands": total_commands,
        "active_seconds": int(sum(session.active_seconds for session in users)),
        "input_tokens": total_input,
        "output_tokens": sum(session.output_tokens for session in users),
        "cache_read_tokens": total_cache,
        "cache_ratio": round(total_cache / total_context, 3) if total_context > 0 else None,
        "subagent_input_tokens": sum(session.input_tokens + session.cache_read_tokens for session in subagents),
        "subagent_output_tokens": sum(session.output_tokens for session in subagents),
        "files_edited": len(all_edited_files),
        "commits": sum(session.commits for session in users),
        "median_session_minutes": round(statistics.median(session.active_seconds for session in users) / 60, 1)
        if users
        else 0,
        "median_user_messages": statistics.median(len(session.user_messages) for session in users) if users else 0,
        "max_autonomous_streak": max((session.max_streak for session in users), default=0),
    }


def _build_friction_rates(
    friction_totals: Mapping[str, int],
    *,
    total_user_msgs: int,
    total_commands: int,
    total_tool_calls: int,
    user_count: int,
    total_edits: int,
    p90_turn_seconds: float | None,
    late_growth_count: int,
) -> dict[str, Any]:
    """Assemble the normalized ``friction_rates`` summary block."""
    return {
        "corrections_per_100_user_msgs": _rate(friction_totals["corrections"], total_user_msgs, 100),
        "card_corrections_per_100_user_msgs": None,
        "rapid_followups_pct": _rate(friction_totals["rapid_followups"], total_user_msgs, 100),
        "rapid_repeats_pct": _rate(friction_totals["rapid_repeats"], total_user_msgs, 100),
        "failed_commands_pct": _rate(friction_totals["failed_commands"], total_commands, 100),
        "tool_errors_per_100_calls": _rate(friction_totals["tool_errors"], total_tool_calls, 100),
        "retries_per_100_calls": _rate(friction_totals["retries"], total_tool_calls, 100),
        "sandbox_blocks_per_session": _rate(friction_totals["sandbox_blocks"], user_count, 1, 2),
        "polls_per_session": _rate(friction_totals["polls"], user_count, 1, 2),
        "compactions_per_session": _rate(friction_totals["compactions"], user_count, 1, 2),
        "unfinished_sessions_pct": _rate(friction_totals["unfinished_sessions"], user_count, 100),
        "edit_fail_cycles_per_100_edits": _rate(friction_totals["edit_fail_cycles"], total_edits, 100),
        "large_user_messages_pct": _rate(friction_totals["large_user_messages"], total_user_msgs, 100),
        "p90_turn_seconds": p90_turn_seconds or 0.0,
        "late_growth_sessions": late_growth_count,
    }


def aggregate(
    sessions: Sequence[Session],
    *,
    scope_coverage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the cross-session summary used by both the digest and ``summary.json``.

    Args:
        sessions: Sequence of parsed user and subagent sessions in the reporting window.
        scope_coverage: Optional coverage metadata returned by ``load_session_scope``.

    Returns:
        A JSON-serializable summary dict containing coverage, totals, ROI, friction counts/rates,
        dev-loop stats, pressure stats, workspace breakdown, and top evidence lists.
    """
    users = [session for session in sessions if session.kind == "user"]
    subagents = [session for session in sessions if session.kind == "subagent"]
    tz = next((session.tz for session in users), datetime.UTC)
    buckets = _collect_session_aggregates(users, tz)

    total_tool_calls = sum(len(session.tool_calls) for session in users)
    total_user_msgs = sum(len(session.user_messages) for session in users)
    structured_exit_pct = (
        round(100 * sum(result.structured_exit for result in buckets.command_results) / len(buckets.command_results), 1)
        if buckets.command_results
        else None
    )
    dev_loop_summary = _build_dev_loop_summary(
        users,
        buckets.dev_loops,
        buckets.failing_checks,
        buckets.friction_totals["edit_fail_cycles"],
    )
    pressure_summary, late_growth = _build_pressure_summary(
        users,
        buckets.pressures,
        buckets.all_latencies,
        buckets.read_churn,
        buckets.edit_churn,
        buckets.friction_totals["large_user_messages"],
    )
    ordered_days = sorted(buckets.days)
    non_english_followups = sum(session.non_english_followups for session in users)
    total_followups = sum(max(0, len(session.user_messages) - 1) for session in users)
    return {
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "timezone": str(tz),
        "coverage": {
            "sessions": len(users),
            "subagent_sessions": len(subagents),
            "first_day": ordered_days[0] if ordered_days else None,
            "last_day": ordered_days[-1] if ordered_days else None,
            "active_days": len(ordered_days),
            "structured_exit_code_pct": structured_exit_pct,
            "non_english_followups": non_english_followups,
            "non_english_followups_pct": _rate(non_english_followups, total_followups, 100),
            **(
                dict(scope_coverage)
                if scope_coverage is not None
                else {
                    "automated_sessions": 0,
                    "automated_subagent_sessions": 0,
                    "automated_included": 0,
                    "automated_context_tokens": 0,
                    "excluded_sessions": 0,
                    "brains": [],
                    "warnings": [],
                }
            ),
        },
        "roles": _load_session_events().build_roles_summary(sessions),
        "totals": _build_totals_summary(
            users,
            subagents,
            total_user_msgs,
            total_tool_calls,
            buckets.total_commands,
            buckets.all_edited_files,
        ),
        "roi": _compute_roi(users, subagents),
        "friction": buckets.friction_totals,
        "friction_rates": _build_friction_rates(
            buckets.friction_totals,
            total_user_msgs=total_user_msgs,
            total_commands=buckets.total_commands,
            total_tool_calls=total_tool_calls,
            user_count=len(users),
            total_edits=dev_loop_summary["edits"],
            p90_turn_seconds=pressure_summary["p90_turn_seconds"],
            late_growth_count=len(late_growth),
        ),
        "dev_loop": dev_loop_summary,
        "pressure": pressure_summary,
        "by_workspace": {
            workspace: {**counts, "rules_file": _has_rules_file(workspace)}
            for workspace, counts in sorted(buckets.by_workspace.items(), key=lambda entry: -entry[1]["friction"])
        },
        "tools": dict(buckets.tools.most_common(20)),
        "commands": dict(buckets.commands.most_common(25)),
        "slash_commands": dict(buckets.slash.most_common()),
        "skills": dict(buckets.skills.most_common()),
        "top_errors": buckets.errors.top(15),
        "top_failed_commands": buckets.failed_cmds.top(15),
        "repeated_failures": buckets.repeated.top(10),
        "retries_by_tool": buckets.retried.top(10),
        "rechecks_by_tool": buckets.rechecks.top(10),
        "sandbox_targets": buckets.sandbox_targets.top(10),
        "api_error_codes": dict(buckets.api_codes.most_common(10)),
    }


def _compute_roi(users: Sequence[Session], subagents: Sequence[Session]) -> dict[str, Any]:
    """Compute rule-token ROI constants across main and subagent sessions in the window."""
    turns_main = sum(session.agent_turns for session in users)
    turns_sub = sum(session.agent_turns for session in subagents)
    main_context = sum(session.input_tokens + session.cache_read_tokens for session in users)
    sub_context = sum(session.input_tokens + session.cache_read_tokens for session in subagents)
    total_turns = turns_main + turns_sub
    total_context = main_context + sub_context
    ctx_per_main_turn = round(main_context / turns_main) if turns_main > 0 else 0
    raw_factor = total_turns / ctx_per_main_turn if ctx_per_main_turn > 0 else 0.0
    factor = round(raw_factor, 6) if ctx_per_main_turn > 0 else 0
    rules_files: list[dict[str, Any]] = []
    for path in RULES_FILES:
        try:
            if not path.is_file():
                continue
            size = path.stat().st_size
        except OSError:
            continue
        approx_tokens = round(size / 4)
        share_pct = round(approx_tokens * total_turns / total_context * 100, 2) if total_context > 0 else 0.0
        rules_files.append(
            {
                "path": _tilde(path),
                "bytes": size,
                "approx_tokens": approx_tokens,
                "context_share_pct": share_pct,
                "break_even_events": round(approx_tokens * raw_factor, 1),
            }
        )
    return {
        "agent_turns_main": turns_main,
        "agent_turns_subagent": turns_sub,
        "context_tokens_per_main_turn": ctx_per_main_turn,
        "break_even_factor": factor,
        "rules_files": rules_files,
    }


def _rate(numerator: float, denominator: float, scale: float, digits: int = 1) -> float:
    return round(scale * numerator / denominator, digits) if denominator != 0 else 0.0


def session_record(session: Session) -> dict[str, Any]:
    """Build a compact per-session record for ``summary.json`` and ranking tables.

    Args:
        session: Parsed conversation session.

    Returns:
        A JSON-serializable dict summarizing metrics, friction breakdown, dev loop, and pressure.
    """
    dev_loop = session.dev_loop()
    corrections_count = len(session.corrections)
    failed_commands_count = len(session.failed_commands)
    tool_errors_count = len(session.tool_errors)
    sandbox_blocks_count = len(session.sandbox_blocked)
    rapid_repeats = session.rapid_repeats
    slash_commands: set[str] = set()
    for message in session.user_messages:
        slash_commands.update(message.slash_commands)
    friction_score = _friction_score_from_counts(
        corrections=corrections_count,
        retries=session.retries,
        failed_commands=failed_commands_count,
        tool_errors=tool_errors_count,
        sandbox_blocked=sandbox_blocks_count,
        compactions=session.compactions,
        rapid_repeats=rapid_repeats,
        edit_fail_cycles=dev_loop["edit_fail_cycles"],
    )
    return {
        "conv_id": session.conv_id,
        "brain": session.brain,
        "kind": session.kind,
        "original_kind": session.original_kind,
        "role": session.role,
        "worker": session.worker,
        "parent_id": session.parent_id,
        "date": _local_date(session.started, session.tz) if session.started is not None else None,
        "start_local": session.started.astimezone(session.tz).strftime("%Y-%m-%d %H:%M")
        if session.started is not None
        else None,
        "workspace": session.workspace(),
        "title": session.title,
        "user_messages": len(session.user_messages),
        "agent_turns": session.agent_turns,
        "tool_calls": len(session.tool_calls),
        "active_minutes": round(session.active_seconds / 60, 1),
        "input_tokens": session.input_tokens,
        "output_tokens": session.output_tokens,
        "cache_read_tokens": session.cache_read_tokens,
        "models": dict(collections.Counter(turn.label for turn in session.turns if turn.model).most_common()),
        "files_edited": len(session.files_edited),
        "commits": session.commits,
        "slash_commands": sorted(slash_commands),
        "friction_score": friction_score,
        "friction": {
            "corrections": corrections_count,
            "rapid_followups": session.rapid_followups,
            "rapid_repeats": rapid_repeats,
            "rapid_after_cancel": session.rapid_after_cancel,
            "retries": session.retries,
            "rechecks_after_wakeup": session.rechecks_after_wakeup,
            "polls": session.polls,
            "board_calls": session.board_calls,
            "board_reads_empty": session.board_reads_empty,
            "failed_commands": failed_commands_count,
            "tool_errors": tool_errors_count,
            "sandbox_blocks": sandbox_blocks_count,
            "compactions": session.compactions,
            "api_errors": len(session.api_errors),
            "nudges": session.nudges,
        },
        "repeated_failures": dict(session.repeated_failures),
        "max_autonomous_streak": session.max_streak,
        "dev_loop": dev_loop,
        "pressure": {key: value for key, value in session.pressure().items() if not key.endswith("_files")},
        "outcome": session.outcome,
    }


# --------------------------------------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------------------------------------
def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    if not rows:
        return "_none_\n"
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(cell).replace("|", "\\|") for cell in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


def _evidence_rows(items: Sequence[Mapping[str, Any]], *, include_sessions: bool = False) -> list[list[Any]]:
    if include_sessions:
        return [
            [
                item["key"],
                item["count"],
                item["session_count"],
                ", ".join(f"`{short_id}`" for short_id in item["sessions"]),
            ]
            for item in items
        ]
    return [[item["key"], item["count"], ", ".join(f"`{short_id}`" for short_id in item["sessions"])] for item in items]


def _format_guardrail(lever: Mapping[str, Any]) -> str:
    """Format a cost lever's guardrail status cell for the digest table."""
    if lever["guardrail"] is True:
        return f"fires: {lever['guardrail_note']}"
    if lever["guardrail"] is False:
        return "clear"
    note = lever["guardrail_note"]
    return note if note.startswith("judge:") else "unchecked (needs review cards)"


def _render_cost_levers(cost: Mapping[str, Any]) -> str:
    """Render section 6's Cost levers subsection (model mix, lever table, limitations)."""
    mix = " · ".join(
        f"`{entry['model']}{'/' + entry['effort'] if entry['effort'] else ''}` "
        f"{_fmt_opt_pct(entry['context_share_pct'])} (cache {_fmt_opt_pct(entry['cache_ratio_pct'])})"
        for entry in cost["model_mix"]
    )
    rows = [
        [
            f"{lever['id']} {lever['lever']}",
            lever["trigger"],
            lever["reading"],
            "yes" if lever["triggered"] else "no",
            _format_guardrail(lever),
            lever["precision"],
            f"{lever['addressed_uncached_pct']}%",
            f"#{lever['rank']}" if lever["rank"] is not None else "-",
            ", ".join(f"`{short_id}`" for short_id in lever["sessions"]) or "-",
        ]
        for lever in cost["levers"]
    ]
    headers = [
        "Lever",
        "Trigger",
        "Reading",
        "Triggered",
        "Guardrail",
        "Precision",
        "Uncached addressed",
        "Rank",
        "Sessions",
    ]
    return (
        "\n### Cost levers\n\n"
        f"Model mix (share of context, cache ratio): {mix or 'none'}. Overall cache ratio "
        f"{_fmt_opt_pct(cost['cache_ratio_pct'])} · autonomous context "
        f"{_fmt_opt_pct(cost['autonomous_context_share_pct'])} · idle re-entries "
        f"{cost['idle_reentry_turns']} (after a user turn) and {cost['idle_wait_turns']} idle waits (tool runs, "
        f"not levers) · top-2 sessions {_fmt_opt_pct(cost['top2_context_share_pct'])} of context.\n\n"
        + _table(headers, rows)
        + "\nLimitations: "
        + "; ".join(cost["limitations"])
        + ".\n"
    )


def _render_digest_header(summary: Mapping[str, Any], args: argparse.Namespace) -> list[str]:
    """Render the top-level title, metadata line, and coverage summary of the digest."""
    coverage = summary["coverage"]
    if args.days is not None and args.days > 0 and not args.since:
        window = f"last {args.days} days"
    else:
        window = f"since {args.since or 'the beginning'}"
    started_since = _coerce_started_since(args.started_since)
    started_note = (
        f" · sessions started since {started_since.astimezone().strftime('%Y-%m-%d %H:%M')}"
        if started_since is not None
        else ""
    )
    subagent_note = "included" if args.include_subagents else "excluded from stats, counted in cost"
    parts = [
        f"# improve-agy evidence digest ({window})\n",
        f"Generated {summary['generated_at']} · timezone {summary['timezone']} · brains: "
        f"{', '.join(_tilde(brain) for brain in args.brain)}\n",
        f"Coverage: **{coverage['sessions']} user sessions** ({coverage['subagent_sessions']} subagent/worker sessions "
        f"{subagent_note}), {coverage['first_day']} → {coverage['last_day']}, "
        f"{coverage['active_days']} active days{started_note}.\n",
    ]
    left_out: list[str] = []
    auto_n = coverage.get("automated_sessions", 0)
    auto_sub_n = coverage.get("automated_subagent_sessions", 0)
    if auto_n > 0 or auto_sub_n > 0:
        auto_label = f"{auto_n} automated session{'s' if auto_n != 1 else ''}"
        if auto_sub_n > 0:
            pronoun = "it" if auto_n == 1 else "them"
            auto_label += f" and {auto_sub_n} subagent{'s' if auto_sub_n != 1 else ''} below {pronoun}"
        auto_label += f" ({_fmt_int(coverage.get('automated_context_tokens', 0))} context tokens)"
        left_out.append(auto_label)
    excl_n = coverage.get("excluded_sessions", 0)
    if excl_n > 0:
        left_out.append(f"{excl_n} session{'s' if excl_n != 1 else ''} by --exclude-session")
    if left_out:
        parts.append(f"Left out: {'; '.join(left_out)}.\n")
    auto_inc = coverage.get("automated_included", 0)
    if auto_inc > 0:
        parts.append(
            f"Included: {auto_inc} automated session{'s' if auto_inc != 1 else ''} "
            "counted as user sessions (--include-automated).\n"
        )
    brain_rows = coverage.get("brains") or []
    if brain_rows:
        table_rows = [
            [
                _tilde(row["path"]),
                row["status"],
                "-" if row["user_sessions"] is None else row["user_sessions"],
                "-" if row["automated_sessions"] is None else row["automated_sessions"],
                "-" if row["subagent_sessions"] is None else row["subagent_sessions"],
                "-" if row["single_turn_no_tool_sessions"] is None else row["single_turn_no_tool_sessions"],
                row["transcripts_changed_in_window"],
                row["newest_activity"] or "-",
            ]
            for row in brain_rows
        ]
        parts.append(
            _table(
                ["Brain", "Status", "User", "Automated", "Subagent", "1-turn no-tool", "Changed", "Newest"],
                table_rows,
            )
        )
    for warning in coverage.get("warnings") or []:
        parts.append(f"{warning}\n")
    return parts


def _render_at_a_glance_section(summary: Mapping[str, Any]) -> list[str]:
    """Render section 1 (At a glance) of the digest."""
    coverage = summary["coverage"]
    totals = summary["totals"]
    roi = summary["roi"]
    rule_rows = [
        [
            "Always-loaded rules",
            (
                f"{rule['path']} {_fmt_int(rule['bytes'])} bytes ≈ {_fmt_int(rule['approx_tokens'])} tokens · "
                f"{rule['context_share_pct']}% of context read · break-even ≈ {rule['break_even_events']} failed calls"
            ),
        ]
        for rule in roi["rules_files"]
    ]
    rows = [
        [
            "Sessions / user messages / agent turns",
            f"{coverage['sessions']} / {totals['user_messages']} / {totals['agent_turns']}",
        ],
        ["Tool calls (shell commands)", f"{_fmt_int(totals['tool_calls'])} ({_fmt_int(totals['commands'])})"],
        ["Active time", _fmt_hours(totals["active_seconds"])],
        [
            "Median session (active min / user msgs)",
            f"{totals['median_session_minutes']} / {totals['median_user_messages']}",
        ],
        [
            "Tokens in / out / cache-read (cache hit)",
            f"{_fmt_int(totals['input_tokens'])} / {_fmt_int(totals['output_tokens'])} / "
            f"{_fmt_int(totals['cache_read_tokens'])} "
            f"({_fmt_pct(totals['cache_read_tokens'], totals['input_tokens'] + totals['cache_read_tokens'])})",
        ],
        [
            "Subagent tokens in(+cache) / out",
            f"{_fmt_int(totals['subagent_input_tokens'])} / {_fmt_int(totals['subagent_output_tokens'])}",
        ],
        ["Files edited / commits", f"{totals['files_edited']} / {totals['commits']}"],
        ["Longest autonomous streak (tool calls between user turns)", totals["max_autonomous_streak"]],
        [
            "Agent turns, main + subagent",
            f"{_fmt_int(roi['agent_turns_main'])} + {_fmt_int(roi['agent_turns_subagent'])}",
        ],
        ["Context tokens per main-session turn", _fmt_int(roi["context_tokens_per_main_turn"])],
        [
            "ROI break-even factor",
            f"{roi['break_even_factor']:.4g} failed calls per added rule token (window of this length)",
        ],
        *rule_rows,
    ]
    parts = [_table(["Metric", "Value"], rows)]
    roles = summary.get("roles") or []
    if roles:
        shown_roles = list(roles[:12])
        rest_roles = roles[12:]
        role_rows = [
            [
                entry["role"],
                entry["sessions"],
                _fmt_int(entry["agent_turns"]),
                _fmt_int(entry["context_tokens"]),
                _fmt_int(entry["uncached_tokens"]),
                f"{entry['uncached_share_pct']}%",
                _fmt_int(entry["context_tokens_per_turn"]),
                f"{entry['break_even_factor']:.4g}",
            ]
            for entry in shown_roles
        ]
        if rest_roles:
            other_sessions = sum(entry["sessions"] for entry in rest_roles)
            other_turns = sum(entry["agent_turns"] for entry in rest_roles)
            other_context = sum(entry["context_tokens"] for entry in rest_roles)
            other_uncached = sum(entry["uncached_tokens"] for entry in rest_roles)
            total_uncached = sum(entry["uncached_tokens"] for entry in roles)
            other_share = round(100 * other_uncached / total_uncached, 1) if total_uncached > 0 else 0.0
            other_cpt = round(other_context / other_turns) if other_turns > 0 else 0
            other_be = round(other_turns / other_cpt, 6) if other_cpt > 0 else 0.0
            label = f"other ({len(rest_roles)} role{'s' if len(rest_roles) != 1 else ''})"
            role_rows.append(
                [
                    label,
                    other_sessions,
                    _fmt_int(other_turns),
                    _fmt_int(other_context),
                    _fmt_int(other_uncached),
                    f"{other_share}%",
                    _fmt_int(other_cpt),
                    f"{other_be:.4g}",
                ]
            )
        parts.append(
            "\nBy role (for role-scoped rule ROI):\n\n"
            + _table(
                [
                    "Role",
                    "Sessions",
                    "Agent turns",
                    "Context tokens",
                    "Uncached tokens",
                    "Uncached share",
                    "Ctx / turn",
                    "Break-even factor",
                ],
                role_rows,
            )
        )
    return parts


def _render_non_english_note(coverage: Mapping[str, Any], cards: Mapping[str, Any] | None) -> str | None:
    """Build the multilingual correction disclaimer note when non-English follow-ups exist."""
    non_english = coverage.get("non_english_followups", 0)
    if non_english <= 0:
        return None
    non_english_pct = coverage["non_english_followups_pct"]
    if not cards:
        return (
            f"\nNote: {non_english} follow-up user turn(s) ({non_english_pct}%) contain non-English text; "
            "regex corrections match English only. Run review cards (step 3) for multilingual correction counts.\n"
        )
    if cards["coverage"]["labelled"] < cards["coverage"]["eligible"]:
        return (
            f"\nNote: {non_english} follow-up user turn(s) ({non_english_pct}%) contain non-English text; "
            f"regex corrections match English only. Use the review-card row above "
            f"({cards['coverage']['labelled']}/{cards['coverage']['eligible']} eligible sessions labelled).\n"
        )
    return (
        f"\nNote: {non_english} follow-up user turn(s) ({non_english_pct}%) contain non-English text; "
        "regex corrections match English only; use the review-card row above for all languages.\n"
    )


def _render_friction_signals_section(summary: Mapping[str, Any]) -> list[str]:
    """Render section 2 (Friction signals) of the digest."""
    friction = summary["friction"]
    rates = summary["friction_rates"]
    cards = summary.get("cards")
    friction_rows: list[list[Any]] = [
        [
            "User corrections (English regex)",
            friction["corrections"],
            f"{rates['corrections_per_100_user_msgs']} per 100 user msgs",
        ],
    ]
    if cards:
        friction_rows.append(
            [
                "User corrections (review cards, all languages)",
                cards["user_effort"].get("corrections", 0),
                f"{cards['corrections_per_100_user_msgs']} per 100 labelled user msgs "
                f"({cards['coverage']['labelled']} sessions)",
            ]
        )
    friction_rows.extend(
        [
            [
                "Rapid repeats (<90s, repeat or correction)",
                friction["rapid_repeats"],
                f"{rates['rapid_repeats_pct']}% of user msgs",
            ],
            ["Rapid follow-ups after cancel/error", friction["rapid_after_cancel"], ""],
            [
                "Rapid re-prompts (<90s, short; informational)",
                friction["rapid_followups"],
                f"{rates['rapid_followups_pct']}% of user msgs",
            ],
            [
                "Identical consecutive tool calls (retries)",
                friction["retries"],
                f"{rates['retries_per_100_calls']} per 100 calls",
            ],
            [
                "Re-checks after wake-up (informational)",
                friction["rechecks_after_wakeup"],
                "",
            ],
            [
                "Polling calls (manage_task status/list)",
                friction["polls"],
                f"{rates['polls_per_session']} per session",
            ],
            [
                "Board calls: read_board/swarm_wait (informational)",
                friction["board_calls"],
                f"{friction['board_reads_empty']} empty read_board",
            ],
            *([["Harness nudges (automated runs)", friction["nudges"], ""]] if friction.get("nudges", 0) > 0 else []),
            [
                "Failed shell commands (exit != 0)",
                friction["failed_commands"],
                f"{rates['failed_commands_pct']}% of commands",
            ],
            ["Tool errors", friction["tool_errors"], f"{rates['tool_errors_per_100_calls']} per 100 calls"],
            [
                "Sandbox / permission blocks",
                friction["sandbox_blocks"],
                f"{rates['sandbox_blocks_per_session']} per session",
            ],
            ["Context compactions", friction["compactions"], f"{rates['compactions_per_session']} per session"],
            ["API errors (429 etc.)", friction["api_errors"], ""],
            [
                "Sessions not ending in a completed turn",
                friction["unfinished_sessions"],
                f"{rates['unfinished_sessions_pct']}%",
            ],
            [
                "Edit→fail cycles (edits followed by a failing test/build/lint)",
                friction["edit_fail_cycles"],
                f"{rates['edit_fail_cycles_per_100_edits']} per 100 edits",
            ],
            [
                f"Pasted-log user turns (> {LARGE_USER_MESSAGE_CHARS:,} chars)",
                friction["large_user_messages"],
                f"{rates['large_user_messages_pct']}% of user msgs",
            ],
        ]
    )
    parts = [_table(["Signal", "Count", "Rate"], friction_rows)]
    note = _render_non_english_note(summary["coverage"], cards)
    if note is not None:
        parts.append(note)
    return parts


def _render_evidence_by_cause_section(summary: Mapping[str, Any]) -> list[str]:
    """Render section 3 (Evidence by cause) of the digest."""
    dev_loop = summary["dev_loop"]
    parts = [
        f"Dev loop: {dev_loop['edits']} edits, {dev_loop['checks_run']} verification runs, "
        f"{dev_loop['checks_failed']} failed, {dev_loop['edit_fail_cycles']} edit→fail cycles, "
        f"{dev_loop['sessions_ended_red']} sessions ended with a red check.\n",
        "\nFailing verification commands after edits:\n\n"
        + _table(
            ["Check", "Failures", "Sessions", "Example sessions"],
            _evidence_rows(dev_loop["failing_checks"], include_sessions=True),
        ),
        "\nSessions that needed ≥ 3 consecutive fix attempts:\n\n"
        + _table(
            ["Session", "Attempts", "Title"],
            [[f"`{item['conv_id']}`", item["attempts"], item["title"]] for item in dev_loop["stuck_sessions"]],
        ),
        "\nTool errors (normalized):\n\n"
        + _table(
            ["Error", "Count", "Sessions", "Example sessions"],
            _evidence_rows(summary["top_errors"], include_sessions=True),
        ),
        "\nFailing commands:\n\n"
        + _table(
            ["Command", "Failures", "Sessions", "Example sessions"],
            _evidence_rows(summary["top_failed_commands"], include_sessions=True),
        ),
        "\nCommands failing ≥2× inside one session:\n\n"
        + _table(["Command", "Sessions", "Example sessions"], _evidence_rows(summary["repeated_failures"])),
        "\nIdentical consecutive calls (retries) by tool:\n\n"
        + _table(
            ["Tool", "Retries", "Sessions", "Example sessions"],
            _evidence_rows(summary["retries_by_tool"], include_sessions=True),
        ),
        "\nSandbox / permission blocks by target:\n\n"
        + _table(
            ["Target", "Blocks", "Sessions", "Example sessions"],
            _evidence_rows(summary["sandbox_targets"], include_sessions=True),
        ),
    ]
    if summary["api_error_codes"]:
        parts.append(
            "\nAPI errors by code:\n\n"
            + _table(["Code", "Count"], [[code, count] for code, count in summary["api_error_codes"].items()])
        )
    return parts


def _render_corrections_section(users: Sequence[Session], max_excerpts: int) -> list[str]:
    """Render section 4 (Correction excerpts) of the digest."""
    corrections: list[tuple[UserMessage, Session]] = []
    for session in users:
        for message in session.corrections:
            corrections.append((message, session))
    corrections.sort(key=lambda pair: (-pair[0].correction_score, pair[0].ts))
    rows = [
        [
            message.ts.astimezone(session.tz).strftime("%m-%d %H:%M"),
            f"`{session.short_id}`",
            session.workspace(),
            message.correction_score,
            _one_line(message.text, EXCERPT_CHARS),
        ]
        for message, session in corrections[:max_excerpts]
    ]
    return [_table(["When", "Session", "Workspace", "Score", "User said"], rows)]


def _render_highest_friction_section(users: Sequence[Session]) -> list[str]:
    """Render section 5 (Highest-friction sessions) of the digest."""
    scored = [(session, session.friction_score) for session in users]
    ranked = [pair for pair in sorted(scored, key=lambda pair: -pair[1]) if pair[1] > 0][:10]
    rows = [
        [
            f"`{session.short_id}`",
            _local_date(session.started, session.tz) if session.started is not None else "",
            session.workspace(),
            session.title,
            score,
            f"corr {len(session.corrections)} · retry {session.retries} · fail {len(session.failed_commands)} · "
            f"err {len(session.tool_errors)} · sbx {len(session.sandbox_blocked)} · "
            f"cmp {session.compactions} · poll {session.polls}",
            session.outcome,
        ]
        for session, score in ranked
    ]
    return [_table(["Session", "Date", "Workspace", "Title", "Score", "Breakdown", "Outcome"], rows)]


def _render_pressure_section(summary: Mapping[str, Any], users: Sequence[Session]) -> list[str]:
    """Render section 6 (Context and cost pressure) of the digest."""
    heavy = sorted(users, key=lambda session: -(session.input_tokens + session.output_tokens))[:8]
    heavy_rows = [
        [
            f"`{session.short_id}`",
            _local_date(session.started, session.tz) if session.started is not None else "",
            session.title,
            _fmt_int(session.input_tokens),
            _fmt_int(session.output_tokens),
            _fmt_int(session.cache_read_tokens),
            session.compactions,
            session.agent_turns,
            session.max_streak,
        ]
        for session in heavy
    ]
    pressure = summary["pressure"]
    growth_rows = [
        [f"`{item['conv_id']}`", item["ratio"], _fmt_int(item["peak_context"]), item["compactions"]]
        for item in pressure["late_growth_sessions"]
    ]
    parts = [
        _table(["Session", "Date", "Title", "In", "Out", "Cache", "Compactions", "Turns", "Max streak"], heavy_rows),
        f"\nPressure signals: {pressure['large_user_messages']} pasted-log user turns (largest "
        f"{_fmt_int(pressure['largest_user_message_chars'])} chars) · peak context "
        f"{_fmt_int(pressure['peak_context_tokens'])} tokens · agent turn latency median "
        f"{pressure['median_turn_seconds']}s, p90 {pressure['p90_turn_seconds']}s.\n",
        "\nLate context growth (median context of the last quarter of turns ÷ first quarter, "
        f"sessions ≥ 20 turns and peak context ≥ {_fmt_int(LATE_GROWTH_MIN_PEAK)} tokens):\n\n"
        + _table(["Session", "Growth ×", "Peak context", "Compactions"], growth_rows),
        f"\nRead churn (same file read ≥ {READ_CHURN_MIN}× in one session):\n\n"
        + _table(["File", "Sessions", "Example sessions"], _evidence_rows(pressure["read_churn"])),
        f"\nEdit churn (same file edited ≥ {EDIT_CHURN_MIN}× in one session):\n\n"
        + _table(["File", "Sessions", "Example sessions"], _evidence_rows(pressure["edit_churn"])),
        "\nSlow sessions (p90 agent-turn latency ≥ 120 s):\n\n"
        + _table(
            ["Session", "p90 seconds", "Agent turns"],
            [[f"`{item['conv_id']}`", item["p90"], item["turns"]] for item in pressure["slow_sessions"]],
        ),
    ]
    if summary.get("cost"):
        parts.append(_render_cost_levers(summary["cost"]))
    return parts


def _render_workspaces_section(summary: Mapping[str, Any]) -> list[str]:
    """Render section 7 (Where the work happens) of the digest."""
    workspace_rows = [
        [
            workspace,
            counts.get("sessions", 0),
            counts.get("user_messages", 0),
            counts.get("tool_calls", 0),
            _fmt_hours(counts.get("active_seconds", 0)),
            counts.get("corrections", 0),
            counts.get("friction", 0),
            _fmt_rules_file(counts.get("rules_file")),
        ]
        for workspace, counts in list(summary["by_workspace"].items())[:12]
    ]
    slash_rows = [[cmd, count] for cmd, count in list(summary["slash_commands"].items())[:12]]
    slash_names = {cmd.lstrip("/") for cmd in summary["slash_commands"]}
    slash_rows += [[f"skill {name}", count] for name, count in summary["skills"].items() if name not in slash_names][:8]
    return [
        _table(
            ["Workspace", "Sessions", "User msgs", "Tool calls", "Active", "Corrections", "Friction", "Rules file"],
            workspace_rows,
        ),
        "\nTools:\n\n"
        + _table(["Tool", "Calls"], [[tool, count] for tool, count in list(summary["tools"].items())[:12]]),
        "\nShell commands:\n\n"
        + _table(["Command", "Runs"], [[cmd, count] for cmd, count in list(summary["commands"].items())[:15]]),
        "\nSlash commands / user-invoked skills:\n\n" + _table(["Invocation", "Uses"], slash_rows),
    ]


def _render_cards_section(summary: Mapping[str, Any]) -> list[str]:
    """Render section 8 (Judged evidence / review cards) of the digest."""
    if summary.get("cards"):
        review_cards = _load_review_cards()
        if review_cards is not None:
            return [review_cards.render_sections(summary["cards"])]
    return [
        "No review cards yet. Run `review_cards.py packets`, label them (run_workflow fan-out or "
        "`review_cards.py label`), then `review_cards.py ingest` and re-run this report.\n"
    ]


def _render_deltas_section(deltas: Mapping[str, Any]) -> list[str]:
    """Render section 9 (Since last run) of the digest."""
    if deltas.get("metrics"):
        return [
            f"Previous snapshot: {deltas['previous_generated_at']} (same window length).\n",
            _table(
                ["Metric", "Previous", "Now", "Δ"],
                [
                    [name, values["previous"], values["now"], values["delta"]]
                    for name, values in deltas["metrics"].items()
                ],
            ),
        ]
    note = deltas.get("note", "No earlier snapshot with this window length; trends start with the next run.")
    return [f"{note}\n"]


def _is_improve_agy_run(session: Session) -> bool:
    """Return whether any human user turn in ``session`` invoked the ``improve-agy`` skill."""
    return any(
        "/improve-agy" in message.slash_commands
        or "improve-agy" in message.skills
        or IMPROVE_AGY_REQUEST_RE.match(message.text) is not None
        for message in session.user_messages
    )


def _ledger_creation_dates() -> list[str]:
    """Return the creation date (right after checkbox) for each ledger line."""
    if not ACTIONS_FILE.is_file():
        return []
    dates: list[str] = []
    for line in ACTIONS_FILE.read_text(encoding="utf-8").splitlines():
        match = LEDGER_DATE_RE.match(line)
        if match is not None:
            dates.append(match.group(1))
    return dates


def _render_earlier_runs(users: Sequence[Session]) -> str:
    """Render the table of earlier ``improve-agy`` runs in scope for digest section 10."""
    runs = [session for session in users if _is_improve_agy_run(session)]
    if not runs:
        return ""
    creation_dates = _ledger_creation_dates()
    rows: list[list[Any]] = []
    for session in runs:
        start_day = _local_date(session.started, session.tz) if session.started is not None else ""
        end_day = _local_date(session.ended, session.tz) if session.ended is not None else start_day
        artifact = session.path.parents[2] / "improve-agy-actions.md"
        artifact_cell = _tilde(artifact) if artifact.is_file() else "-"
        ledger_count = sum(1 for day in creation_dates if start_day <= day <= end_day) if start_day else 0
        flag = "no ledger lines" if ledger_count == 0 else ""
        rows.append([start_day or "-", f"`{session.short_id}`", artifact_cell, ledger_count, flag])
    return "\n### Earlier improve-agy runs in this window\n\n" + _table(
        ["Date", "Session", "Artifact", "Ledger lines", "Flag"],
        rows,
    )


def _render_actions_section(users: Sequence[Session] = ()) -> list[str]:
    """Render section 10 (Action items recorded by previous runs) of the digest."""
    parts = [_actions_tail() or f"None yet (file: {_tilde(ACTIONS_FILE)}).\n"]
    earlier = _render_earlier_runs(users)
    if earlier:
        parts.append(earlier)
    return parts


def render_digest(
    summary: Mapping[str, Any],
    sessions: Sequence[Session],
    args: argparse.Namespace,
    deltas: Mapping[str, Any],
) -> str:
    """Render the Markdown evidence digest consumed by the agent.

    Args:
        summary: Aggregated report dictionary from ``aggregate`` (with ``cards`` and ``cost`` merged).
        sessions: Parsed user and subagent sessions in the reporting window.
        args: Parsed CLI namespace controlling window wording, excerpt cap, and brain labels.
        deltas: Snapshot delta dictionary returned by ``save_snapshot`` (or a skip note).

    Returns:
        Full Markdown text of the 10-section evidence digest.
    """
    users = [session for session in sessions if session.kind == "user"]
    sections: list[tuple[str, list[str]]] = [
        ("At a glance", _render_at_a_glance_section(summary)),
        ("Friction signals", _render_friction_signals_section(summary)),
        ("Evidence by cause", _render_evidence_by_cause_section(summary)),
        (
            "Correction excerpts (user turns that read as corrections)",
            _render_corrections_section(users, args.max_excerpts),
        ),
        ("Highest-friction sessions (deep-dive candidates)", _render_highest_friction_section(users)),
        ("Context and cost pressure", _render_pressure_section(summary, users)),
        ("Where the work happens (for placing rules)", _render_workspaces_section(summary)),
        ("Judged evidence (review cards)", _render_cards_section(summary)),
        ("Since last run", _render_deltas_section(deltas)),
        ("Action items recorded by previous runs", _render_actions_section(users)),
    ]
    out = _render_digest_header(summary, args)
    for index, (title, parts) in enumerate(sections, start=1):
        out.append(f"\n## {index}. {title}\n")
        out.extend(parts)
    out.append("")
    return "\n".join(out)


def _actions_tail(max_lines: int = 60) -> str:
    """Return the most recent lines of the persisted action list, if any."""
    if not ACTIONS_FILE.is_file():
        return ""
    lines = ACTIONS_FILE.read_text(encoding="utf-8").splitlines()
    tail = lines[-max_lines:]
    prefix = f"_(showing last {max_lines} of {len(lines)} lines)_\n\n" if len(lines) > max_lines else ""
    return prefix + "\n".join(tail) + "\n"


def _user_turn_flag(message: UserMessage) -> str:
    """Format the inline status tag for a user turn in ``render_session``."""
    if message.correction_score >= 2:
        return " **[correction]**"
    if message.rapid_repeat and message.rapid_after_cancel:
        return " _[rapid repeat, after cancel]_"
    if message.rapid_repeat:
        return " _[rapid repeat]_"
    if message.rapid_after_cancel:
        return " _[rapid after cancel]_"
    if message.rapid_followup:
        return " _[rapid]_"
    return ""


def render_session(sessions: Sequence[Session], args: argparse.Namespace) -> str:
    """Render a deep-dive Markdown digest for one conversation matching ``args.conv_id``.

    Args:
        sessions: Parsed sessions available in the reporting window.
        args: Parsed CLI namespace containing the target ``conv_id`` prefix.

    Returns:
        Markdown breakdown of the matching session, or a not-found message.
    """
    matches = [session for session in sessions if session.conv_id.startswith(args.conv_id)]
    if not matches:
        return f"No session matching '{args.conv_id}' in the selected window (try --days 0).\n"
    session = matches[0]
    out = [
        f"# Session {session.conv_id} ({session.brain})\n",
        "```json",
        json.dumps(session_record(session), indent=2),
        "```\n",
        "## User turns\n",
    ]
    for message in session.user_messages:
        flag = _user_turn_flag(message)
        local_time = message.ts.astimezone(session.tz).strftime("%H:%M")
        out.append(f"- step {message.step} {local_time}{flag}: {_one_line(message.text, 300)}")
    out.append("\n## Failed commands, tool errors and sandbox blocks (chronological)\n")
    failures = {
        result.step: result for result in session.failed_commands + session.tool_errors + session.sandbox_blocked
    }
    for step in sorted(failures):
        result = failures[step]
        detail = f"exit={result.exit_code}" if result.exit_code is not None else ""
        detail += f" error={_one_line(result.error, 160)}" if result.error else ""
        detail += " [sandbox]" if result.sandbox_block else ""
        out.append(f"- step {step}: {detail.strip() or '-'} ← `{_one_line(result.target, 160)}`")
        if result.excerpt:
            out.append(f"  - output: {result.excerpt}")
    if not failures:
        out.append("_none_")
    if session.api_errors:
        out.append("\n## API errors\n")
        out += [f"- {_one_line(error, 160)}" for error in session.api_errors[:10]]
    out.append("\n## Files edited\n")
    out += [f"- {_tilde(path)}" for path in sorted(session.files_edited)[:40]] or ["_none_"]
    out.append("\n## Final reply\n")
    out.append(_one_line(session.final_reply, 600) or "_none_")
    out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------------------------------------------------
# Cost profile
# --------------------------------------------------------------------------------------------------------------------
def _pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole != 0 else None


def _turn_context(turn: TurnUsage) -> int:
    """Return context tokens of one agent turn: uncached input plus cache reads."""
    return turn.input_tokens + turn.cache_read_tokens


def _is_idle_turn(turn: TurnUsage) -> bool:
    """Return whether ``turn`` followed an idle gap longer than ``CACHE_IDLE_SECONDS``."""
    return turn.gap_seconds is not None and turn.gap_seconds > CACHE_IDLE_SECONDS


def _is_multi_day(session: Session) -> bool:
    """Return whether agent turns span >= 2 local calendar days or contain a >= 4h gap."""
    stamps = [turn.ts for turn in session.turns if turn.ts is not None]
    if len({_local_date(ts, session.tz) for ts in stamps}) >= 2:
        return True
    return any((turn.gap_seconds or 0) >= MULTI_DAY_GAP_SECONDS for turn in session.turns)


def _dominant_effort(session: Session) -> str:
    efforts = collections.Counter(turn.effort for turn in session.turns if turn.effort)
    return efforts.most_common(1)[0][0] if efforts else ""


def _build_model_mix(
    turns: Sequence[tuple[Session, TurnUsage]],
    total_ctx: int,
    total_out: int,
) -> list[dict[str, Any]]:
    """Aggregate per-(model, effort) turn counts and context/output/cache shares."""
    mix: dict[tuple[str, str], list[int]] = collections.defaultdict(lambda: [0, 0, 0, 0])
    for _, turn in turns:
        slot = mix[(turn.model or "(unknown)", turn.effort)]
        slot[0] += 1
        slot[1] += _turn_context(turn)
        slot[2] += turn.output_tokens
        slot[3] += turn.cache_read_tokens
    return [
        {
            "model": model,
            "effort": effort,
            "turns": count,
            "context_share_pct": _pct(ctx, total_ctx),
            "output_share_pct": _pct(out, total_out),
            "cache_ratio_pct": _pct(cached, ctx),
        }
        for (model, effort), (count, ctx, out, cached) in sorted(mix.items(), key=lambda entry: -entry[1][1])
    ]


def _find_routine_top_effort_sessions(
    people: Sequence[Session],
    cards: Mapping[str, Mapping[str, Any]] | None,
    top_effort: str,
    session_ctx: Mapping[str, int],
    total_ctx: int,
) -> tuple[list[Session], float | None]:
    """Identify routine-task sessions running at ``top_effort`` and their context share."""
    if not cards or not any(session.conv_id in cards for session in people) or not top_effort:
        return [], None
    routine = sorted(
        (
            session
            for session in people
            if session.conv_id in cards
            and cards[session.conv_id]["task"]["kind"] in ROUTINE_TASK_KINDS
            and _dominant_effort(session) == top_effort
        ),
        key=lambda session: -session_ctx[session.short_id],
    )
    routine_pct = _pct(sum(session_ctx[session.short_id] for session in routine), total_ctx) or 0.0
    return routine, routine_pct


def cost_profile(
    sessions: Sequence[Session],
    cards: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute deterministic token-cost metrics and evaluate levers L1-L7.

    Covers user and subagent sessions alike (subagents are always loaded, flagged by kind or, when promoted with
    ``--include-subagents``, by having no human turn). "Context" is uncached input plus cache reads; "uncached" is
    ``input_tokens``. No price data exists locally, so nothing here is in dollars or credits.

    Args:
        sessions: Parsed user and subagent sessions in the reporting window.
        cards: Optional mapping of conversation ID to schema-valid review card.

    Returns:
        A dict containing model mix, share metrics, evidence IDs, evaluated levers, and limitations.
    """
    loaded = [session for session in sessions if session.kind in ("user", "subagent")]
    workers = [session for session in loaded if not session.user_messages]
    people = [session for session in loaded if session.user_messages]
    turns: list[tuple[Session, TurnUsage]] = []
    for session in loaded:
        for turn in session.turns:
            turns.append((session, turn))
    total_ctx = sum(_turn_context(turn) for _, turn in turns)
    total_out = sum(turn.output_tokens for _, turn in turns)
    total_uncached = sum(turn.input_tokens for _, turn in turns)

    reentries = [(session, turn) for session, turn in turns if _is_idle_turn(turn) and turn.after_user]
    reentry_sessions = list({session.conv_id: session for session, _ in reentries}.values())
    session_ctx = collections.Counter(
        {session.short_id: sum(_turn_context(turn) for turn in session.turns) for session in loaded}
    )
    multi_day = sorted(
        (session for session in people if _is_multi_day(session)),
        key=lambda session: -session_ctx[session.short_id],
    )
    top2 = [short_id for short_id, _ in session_ctx.most_common(2)]
    seen_efforts = [turn.effort for _, turn in turns if turn.effort]
    top_effort = max(seen_efforts, key=EFFORT_ORDER.index) if seen_efforts else ""
    routine, routine_pct = _find_routine_top_effort_sessions(people, cards, top_effort, session_ctx, total_ctx)

    profile: dict[str, Any] = {
        "model_mix": _build_model_mix(turns, total_ctx, total_out),
        "autonomous_context_share_pct": _pct(
            sum(_turn_context(turn) for _, turn in turns if not turn.after_user), total_ctx
        ),
        "subagent_context_share_pct": _pct(sum(session_ctx[session.short_id] for session in workers), total_ctx),
        "idle_reentry_turns": len(reentries),
        "idle_reentry_uncached_pct": _pct(sum(turn.input_tokens for _, turn in reentries), total_uncached),
        "idle_reentry_large_turns": sum(1 for _, turn in reentries if _turn_context(turn) >= LATE_GROWTH_MIN_PEAK),
        "idle_wait_turns": sum(1 for _, turn in turns if _is_idle_turn(turn) and not turn.after_user),
        "multi_day_sessions": len(multi_day),
        "top2_context_share_pct": _pct(sum(session_ctx[short_id] for short_id in top2), total_ctx),
        "routine_top_effort_share_pct": routine_pct,
        "turns_without_model": sum(1 for _, turn in turns if not turn.model),
        "evidence": {
            "idle_reentry": _top_sessions(reentries, reentry_sessions),
            "multi_day": [session.short_id for session in multi_day[:2]],
            "top2": top2,
            "routine_top_effort": [session.short_id for session in routine[:2]],
        },
        "cache_ratio_pct": _pct(sum(turn.cache_read_tokens for _, turn in turns), total_ctx),
    }
    card_map = cards or {}
    levers, lever_turn_ids = _cost_levers(
        profile,
        people,
        workers,
        card_map,
        reentries=reentries,
        multi_day=multi_day,
        routine=routine,
        top_effort=top_effort,
    )
    l5_guardrail = next(lever["guardrail"] for lever in levers if lever["id"] == "L5")
    profile["levers"] = levers
    profile["limitations"] = _cost_limitations(
        profile,
        card_map,
        people=people,
        workers=workers,
        l5_guardrail=l5_guardrail,
        proposable_overlap=_proposable_levers_overlap(levers, lever_turn_ids),
    )
    return profile


def _uncached(sessions: Sequence[Session]) -> int:
    total = 0
    for session in sessions:
        for turn in session.turns:
            total += turn.input_tokens
    return total


def _turns_uncached(lever_turns: Sequence[tuple[Session, TurnUsage]]) -> int:
    return sum(turn.input_tokens for _, turn in lever_turns)


def _top_sessions(
    lever_turns: Sequence[tuple[Session, TurnUsage]],
    fallback: Sequence[Session],
    limit: int = 2,
) -> list[str]:
    """Return top distinct session short IDs ordered by uncached tokens across ``lever_turns``.

    Falls back to whole-session uncached tokens across ``fallback`` when ``lever_turns`` is empty or all zero so
    the evidence list stays informative.
    """
    counts: collections.Counter[str] = collections.Counter()
    for session, turn in lever_turns:
        counts[session.short_id] += turn.input_tokens
    if any(count > 0 for count in counts.values()):
        return [short_id for short_id, _ in counts.most_common(limit)]
    fallback_counts: collections.Counter[str] = collections.Counter()
    for session in fallback:
        fallback_counts[session.short_id] += _uncached([session])
    return [short_id for short_id, _ in fallback_counts.most_common(limit)]


def _multi_day_turns(sessions: Sequence[Session]) -> list[tuple[Session, TurnUsage]]:
    """Collect post-boundary turns of multi-day sessions from the first >= 4h gap or local date change onward."""
    result: list[tuple[Session, TurnUsage]] = []
    for session in sessions:
        first_ts = next((turn.ts for turn in session.turns if turn.ts is not None), None)
        first_day = _local_date(first_ts, session.tz) if first_ts is not None else None
        for idx, turn in enumerate(session.turns):
            gap_crossed = (turn.gap_seconds or 0) >= MULTI_DAY_GAP_SECONDS
            day_crossed = (
                first_day is not None and turn.ts is not None and _local_date(turn.ts, session.tz) != first_day
            )
            if gap_crossed or day_crossed:
                result.extend((session, post_turn) for post_turn in session.turns[idx:])
                break
    return result


def _late_growth_turns(sessions: Sequence[Session]) -> list[tuple[Session, TurnUsage]]:
    """Collect bloated turns whose context reaches at least ``LATE_GROWTH_MIN_PEAK`` tokens."""
    result: list[tuple[Session, TurnUsage]] = []
    for session in sessions:
        for turn in session.turns:
            if _turn_context(turn) >= LATE_GROWTH_MIN_PEAK:
                result.append((session, turn))
    return result


def _routine_top_effort_turns(sessions: Sequence[Session], top_effort: str) -> list[tuple[Session, TurnUsage]]:
    """Collect turns running at ``top_effort`` inside routine sessions (excluding lower-effort switches)."""
    if not top_effort:
        return []
    result: list[tuple[Session, TurnUsage]] = []
    for session in sessions:
        for turn in session.turns:
            if turn.effort == top_effort:
                result.append((session, turn))
    return result


def _worker_turns(workers: Sequence[Session]) -> list[tuple[Session, TurnUsage]]:
    """Collect every agent turn across subagent/worker sessions."""
    result: list[tuple[Session, TurnUsage]] = []
    for session in workers:
        for turn in session.turns:
            result.append((session, turn))
    return result


def _pasted_log_turns(sessions: Sequence[Session]) -> list[tuple[Session, TurnUsage]]:
    """Collect agent turns that directly follow a user message exceeding ``LARGE_USER_MESSAGE_CHARS``."""
    result: list[tuple[Session, TurnUsage]] = []
    for session in sessions:
        large_steps = [
            message.step for message in session.user_messages if len(message.text) > LARGE_USER_MESSAGE_CHARS
        ]
        if not large_steps:
            continue
        for idx, turn in enumerate(session.turns):
            prev_step = session.turns[idx - 1].step if idx > 0 else -1
            if any(prev_step < msg_step < turn.step for msg_step in large_steps):
                result.append((session, turn))
    return result


def _churn_turns(
    sessions: Sequence[Session],
    churn_files: Collection[str],
) -> list[tuple[Session, TurnUsage]]:
    """Collect agent turns that directly follow a read/edit call touching any cross-session churned file."""
    if not churn_files:
        return []
    churn_tools = READ_TOOLS | EDIT_TOOLS
    result: list[tuple[Session, TurnUsage]] = []
    for session in sessions:
        churn_call_steps = {
            call.step
            for call in session.tool_calls
            if call.name in churn_tools and any(path in churn_files for path in call.paths)
        }
        if not churn_call_steps:
            continue
        for idx in range(len(session.turns) - 1):
            if session.turns[idx].step in churn_call_steps:
                result.append((session, session.turns[idx + 1]))
    return result


def _proposable_levers_overlap(
    levers: Sequence[Mapping[str, Any]],
    lever_turn_ids: Mapping[str, Collection[tuple[str, int]]],
) -> bool:
    """Return whether at least two proposable levers share at least one ``(conv_id, step)`` turn identity."""
    seen: set[tuple[str, int]] = set()
    for lever in levers:
        if not lever.get("proposable"):
            continue
        turn_ids = set(lever_turn_ids.get(lever["id"], ()))
        if seen & turn_ids:
            return True
        seen.update(turn_ids)
    return False


def _cards_say(
    sessions: Sequence[Session],
    cards: Mapping[str, Mapping[str, Any]],
    test: Callable[[Mapping[str, Any]], bool],
) -> bool | None:
    """Return whether every session has a card passing ``test``, or None when any session lacks a card."""
    if not sessions or any(session.conv_id not in cards for session in sessions):
        return None
    return all(test(cards[session.conv_id]) for session in sessions)


def _is_delivered_build_card(card: Mapping[str, Any]) -> bool:
    """Return whether a review card represents a single delivered build task."""
    return card["task"]["kind"] == "build" and card["outcome"] == "delivered"


def _routine_guardrail(
    routine: Sequence[Session],
    cards: Mapping[str, Mapping[str, Any]],
    routine_pct: float | None,
) -> bool | None:
    """Return whether L4's routine-effort guardrail fires, is clear, or is unchecked."""
    if routine_pct is None:
        return None
    for session in routine:
        card = cards[session.conv_id]
        if card["outcome"] not in ("partial", "abandoned"):
            continue
        if any(BLOCKER_SIDE.get(blocker["type"]) == "agent" for blocker in card["blockers"]):
            return True
    return len(routine) < 5


def _subagent_guardrail(
    workers: Sequence[Session],
    cards: Mapping[str, Mapping[str, Any]],
) -> bool | None:
    """Return whether L5's subagent quality guardrail fires, is clear, or is unchecked."""
    for session in workers:
        card = cards.get(session.conv_id)
        if card is None:
            continue
        for blocker in card["blockers"]:
            if blocker["type"] in L5_QUALITY_BLOCKERS:
                return True
    if not workers or any(session.conv_id not in cards for session in workers):
        return None
    return False


def _addressed_uncached_pct(
    turns: Sequence[tuple[Session, TurnUsage]],
    total_uncached: int,
) -> float:
    """Return the percentage of total uncached input tokens addressed by ``turns``."""
    return _pct(_turns_uncached(turns), total_uncached) or 0.0


def _collect_churn_files(
    people: Sequence[Session],
    pressures: Mapping[str, Mapping[str, Any]],
) -> tuple[set[str], list[Session]]:
    """Return files churned in >= 2 sessions and the sessions that touched them."""
    churn_seen: dict[str, set[str]] = collections.defaultdict(set)
    for session in people:
        session_pressure = pressures[session.conv_id]
        for path in [*session_pressure["read_churn_files"], *session_pressure["edit_churn_files"]]:
            churn_seen[path].add(session.conv_id)
    churn_files = {path for path, convs in churn_seen.items() if len(convs) >= 2}
    churning = [session for session in people if any(session.conv_id in churn_seen[path] for path in churn_files)]
    return churn_files, churning


def _build_session_levers(
    profile: Mapping[str, Any],
    cards: Mapping[str, Mapping[str, Any]],
    *,
    lever_turns: Mapping[str, Sequence[tuple[Session, TurnUsage]]],
    total_uncached: int,
    reentry_sessions: Sequence[Session],
    heavy_multi_day: Sequence[Session],
    late: Sequence[Session],
    compactions_per_session: float,
) -> list[dict[str, Any]]:
    """Build lever evaluation records for session-shape levers L1-L3."""
    idle_pct = profile["idle_reentry_uncached_pct"] or 0.0
    multi_day_count = profile["multi_day_sessions"]
    return [
        {
            "id": "L1",
            "lever": "Start a new conversation for an unrelated task; return to a large one only to continue it",
            "metric": "idle_reentry_uncached_pct",
            "value": idle_pct,
            "reading": f"{idle_pct}% of uncached input · {profile['idle_reentry_large_turns']} at ≥ 200k context",
            "trigger": "≥ 10% and ≥ 3 re-entries at ≥ 200k context",
            "triggered": idle_pct >= 10 and profile["idle_reentry_large_turns"] >= 3,
            "guardrail": None,
            "guardrail_note": "judge: skip when re-entered sessions stayed on the same task (resuming was right)",
            "precision": "proxy",
            "addressed_uncached_pct": _addressed_uncached_pct(lever_turns["L1"], total_uncached),
            "sessions": _top_sessions(lever_turns["L1"], reentry_sessions),
            "verify": "idle_reentry_uncached_pct below half its current value",
        },
        {
            "id": "L2",
            "lever": "One conversation per task, not per day of work",
            "metric": "multi_day_sessions",
            "value": multi_day_count,
            "reading": f"{multi_day_count} multi-day · {len(heavy_multi_day)} compacted or ≥ 200k context",
            "trigger": "≥ 1 multi-day session with a compaction or ≥ 200k peak context",
            "triggered": bool(heavy_multi_day),
            "guardrail": _cards_say(heavy_multi_day, cards, _is_delivered_build_card),
            "guardrail_note": "each one is a single long build task, delivered",
            "precision": "proxy",
            "addressed_uncached_pct": _addressed_uncached_pct(lever_turns["L2"], total_uncached),
            "sessions": _top_sessions(lever_turns["L2"], heavy_multi_day),
            "verify": "multi_day_sessions → 0; top2_context_share_pct down",
        },
        {
            "id": "L3",
            "lever": "Compact before switching subtask inside a long conversation",
            "metric": "late_growth_sessions",
            "value": len(late),
            "reading": f"{len(late)} late-growth sessions · {compactions_per_session:.2f} compactions per session",
            "trigger": "≥ 2 late-growth sessions and < 1 compaction per session",
            "triggered": len(late) >= 2 and compactions_per_session < 1,
            "guardrail": compactions_per_session >= 1,
            "guardrail_note": "compactions already ≥ 1 per session: section 6's compaction item covers it",
            "precision": "exact",
            "addressed_uncached_pct": _addressed_uncached_pct(lever_turns["L3"], total_uncached),
            "sessions": _top_sessions(lever_turns["L3"], late),
            "verify": "late_growth_sessions down",
        },
    ]


def _build_usage_levers(
    profile: Mapping[str, Any],
    cards: Mapping[str, Mapping[str, Any]],
    *,
    lever_turns: Mapping[str, Sequence[tuple[Session, TurnUsage]]],
    total_uncached: int,
    routine: Sequence[Session],
    workers: Sequence[Session],
    pasting: Sequence[Session],
    large_pct: float,
    churn_files: Collection[str],
    churning: Sequence[Session],
) -> list[dict[str, Any]]:
    """Build lever evaluation records for model/context-usage levers L4-L7."""
    sub_pct = profile["subagent_context_share_pct"] or 0.0
    routine_pct = profile["routine_top_effort_share_pct"]
    autonomous = profile["autonomous_context_share_pct"] or 0.0
    return [
        {
            "id": "L4",
            "lever": "Lower the effort tier for routine task kinds",
            "metric": "routine_top_effort_share_pct",
            "value": routine_pct,
            "reading": "needs review cards" if routine_pct is None else f"{routine_pct}% of context",
            "trigger": "≥ 30% of context",
            "triggered": (routine_pct or 0) >= 30,
            "guardrail": _routine_guardrail(routine, cards, routine_pct),
            "guardrail_note": (
                "fewer than 5 carded sessions in the bucket, or one ended partial/abandoned on an agent-side blocker"
            ),
            "precision": "mixed",
            "addressed_uncached_pct": _addressed_uncached_pct(lever_turns["L4"], total_uncached),
            "sessions": _top_sessions(lever_turns["L4"], routine),
            "verify": "routine_top_effort_share_pct below 15%",
        },
        {
            "id": "L5",
            "lever": "Cheaper model for subagents and swarm workers (invoke_subagent Model / swarm model)",
            "metric": "subagent_context_share_pct",
            "value": sub_pct,
            "reading": f"{sub_pct}% of context",
            "trigger": "≥ 30% of context",
            "triggered": sub_pct >= 30,
            "guardrail": _subagent_guardrail(workers, cards),
            "guardrail_note": "subagent cards show quality blockers (output_mismatch or unverified_path)",
            "precision": "exact",
            "addressed_uncached_pct": _addressed_uncached_pct(lever_turns["L5"], total_uncached),
            "sessions": _top_sessions(lever_turns["L5"], workers),
            "verify": "subagent_context_share_pct or its model mix",
        },
        {
            "id": "L6",
            "lever": "Pass a file path instead of pasting a log",
            "metric": "large_user_messages_pct",
            "value": large_pct,
            "reading": f"{large_pct}% of user turns over {LARGE_USER_MESSAGE_CHARS:,} chars",
            "trigger": f"> {LARGE_USER_MESSAGES_PCT_MAX}% of user turns",
            "triggered": large_pct > LARGE_USER_MESSAGES_PCT_MAX,
            "guardrail": None,
            "guardrail_note": "judge: skip when the pasted content was not on disk (chat or web copy)",
            "precision": "exact",
            "addressed_uncached_pct": _addressed_uncached_pct(lever_turns["L6"], total_uncached),
            "sessions": _top_sessions(lever_turns["L6"], pasting),
            "verify": "large_user_messages_pct",
        },
        {
            "id": "L7",
            "lever": "Narrow the working set: read line ranges, not whole files",
            "metric": "churn_files",
            "value": len(churn_files),
            "reading": f"{len(churn_files)} files churned in ≥ 2 sessions · {autonomous}% autonomous",
            "trigger": "≥ 1 file churned in ≥ 2 sessions and ≥ 70% autonomous context",
            "triggered": bool(churn_files) and autonomous >= 70,
            "guardrail": None,
            "guardrail_note": "judge: skip when the churn is a few files the task genuinely needs",
            "precision": "exact",
            "addressed_uncached_pct": _addressed_uncached_pct(lever_turns["L7"], total_uncached),
            "sessions": _top_sessions(lever_turns["L7"], churning),
            "verify": "read/edit churn files in ≥ 2 sessions down",
        },
    ]


def _rank_proposable_levers(levers: Sequence[dict[str, Any]]) -> None:
    """Populate ``proposable`` and ``rank`` on each lever record in place."""
    proposable = [
        lever["id"]
        for lever in sorted(levers, key=lambda lever: -lever["addressed_uncached_pct"])
        if lever["triggered"] and lever["guardrail"] is not True
    ]
    for lever in levers:
        lever["proposable"] = lever["id"] in proposable
        lever["rank"] = proposable.index(lever["id"]) + 1 if lever["proposable"] else None


def _cost_levers(
    profile: Mapping[str, Any],
    people: Sequence[Session],
    workers: Sequence[Session],
    cards: Mapping[str, Mapping[str, Any]],
    *,
    reentries: Sequence[tuple[Session, TurnUsage]],
    multi_day: Sequence[Session],
    routine: Sequence[Session],
    top_effort: str = "",
) -> tuple[list[dict[str, Any]], dict[str, set[tuple[str, int]]]]:
    """Evaluate levers L1-L7 and map each lever ID to its addressed ``(conv_id, step)`` turn set."""
    total_uncached = _uncached([*people, *workers])
    pressures = {session.conv_id: session.pressure() for session in people}
    late = [
        session
        for session in people
        if (pressures[session.conv_id]["late_growth_ratio"] or 0) >= LATE_GROWTH_RATIO
        and pressures[session.conv_id]["peak_context_tokens"] >= LATE_GROWTH_MIN_PEAK
    ]
    compactions_per_session = sum(session.compactions for session in people) / len(people) if people else 0.0
    user_msgs = sum(len(session.user_messages) for session in people)
    large_pct = _pct(sum(pressures[session.conv_id]["large_user_messages"] for session in people), user_msgs) or 0.0
    pasting = [session for session in people if pressures[session.conv_id]["large_user_messages"] > 0]
    churn_files, churning = _collect_churn_files(people, pressures)
    heavy_multi_day = [
        session
        for session in multi_day
        if session.compactions >= 1 or max(session.turn_contexts, default=0) >= LATE_GROWTH_MIN_PEAK
    ]
    reentry_sessions = list({session.conv_id: session for session, _ in reentries}.values())
    lever_turns: dict[str, list[tuple[Session, TurnUsage]]] = {
        "L1": list(reentries),
        "L2": _multi_day_turns(heavy_multi_day),
        "L3": _late_growth_turns(late),
        "L4": _routine_top_effort_turns(routine, top_effort),
        "L5": _worker_turns(workers),
        "L6": _pasted_log_turns(pasting),
        "L7": _churn_turns(churning, churn_files),
    }
    levers = _build_session_levers(
        profile,
        cards,
        lever_turns=lever_turns,
        total_uncached=total_uncached,
        reentry_sessions=reentry_sessions,
        heavy_multi_day=heavy_multi_day,
        late=late,
        compactions_per_session=compactions_per_session,
    ) + _build_usage_levers(
        profile,
        cards,
        lever_turns=lever_turns,
        total_uncached=total_uncached,
        routine=routine,
        workers=workers,
        pasting=pasting,
        large_pct=large_pct,
        churn_files=churn_files,
        churning=churning,
    )
    _rank_proposable_levers(levers)
    lever_turn_ids: dict[str, set[tuple[str, int]]] = {}
    for lever_id, turns in lever_turns.items():
        lever_turn_ids[lever_id] = {(session.conv_id, turn.step) for session, turn in turns}
    return levers, lever_turn_ids


def _cost_limitations(
    profile: Mapping[str, Any],
    cards: Mapping[str, Mapping[str, Any]],
    *,
    people: Sequence[Session] = (),
    workers: Sequence[Session] = (),
    l5_guardrail: bool | None = None,
    proposable_overlap: bool = False,
) -> list[str]:
    notes = [f"cache lifetime assumed {CACHE_IDLE_SECONDS} s: idle re-entry is a proxy"]
    turns_without_model = profile["turns_without_model"]
    if turns_without_model > 0:
        notes.append(f"{turns_without_model} agent turns without a model name (transcripts before 2026-11-17)")
    if not any(session.conv_id in cards for session in people):
        notes.append("no review cards: L4 unavailable, L2 guardrail unchecked")
    if workers and any(session.conv_id not in cards for session in workers) and l5_guardrail is not True:
        notes.append(
            "subagent review cards missing: L5 guardrail unchecked "
            "(run review_cards.py packets --include-subagents to label workers)"
        )
    if proposable_overlap:
        notes.append("proposable levers overlap on some turns; shares are not additive")
    return notes


# --------------------------------------------------------------------------------------------------------------------
# Snapshots
# --------------------------------------------------------------------------------------------------------------------
TRACKED_METRICS = types.MappingProxyType(
    {
        "sessions": ("coverage", "sessions"),
        "user_messages": ("totals", "user_messages"),
        "tool_calls": ("totals", "tool_calls"),
        "output_tokens": ("totals", "output_tokens"),
        "cache_ratio": ("totals", "cache_ratio"),
        "corrections_per_100_user_msgs": ("friction_rates", "corrections_per_100_user_msgs"),
        "card_corrections_per_100_user_msgs": ("friction_rates", "card_corrections_per_100_user_msgs"),
        "rapid_followups_pct": ("friction_rates", "rapid_followups_pct"),
        "rapid_repeats_pct": ("friction_rates", "rapid_repeats_pct"),
        "failed_commands_pct": ("friction_rates", "failed_commands_pct"),
        "tool_errors_per_100_calls": ("friction_rates", "tool_errors_per_100_calls"),
        "retries_per_100_calls": ("friction_rates", "retries_per_100_calls"),
        "sandbox_blocks_per_session": ("friction_rates", "sandbox_blocks_per_session"),
        "polls_per_session": ("friction_rates", "polls_per_session"),
        "compactions_per_session": ("friction_rates", "compactions_per_session"),
        "unfinished_sessions_pct": ("friction_rates", "unfinished_sessions_pct"),
        "edit_fail_cycles_per_100_edits": ("friction_rates", "edit_fail_cycles_per_100_edits"),
        "large_user_messages_pct": ("friction_rates", "large_user_messages_pct"),
        "p90_turn_seconds": ("friction_rates", "p90_turn_seconds"),
        "late_growth_sessions": ("friction_rates", "late_growth_sessions"),
        "idle_reentry_uncached_pct": ("cost", "idle_reentry_uncached_pct"),
        "multi_day_sessions": ("cost", "multi_day_sessions"),
        "top2_context_share_pct": ("cost", "top2_context_share_pct"),
        "routine_top_effort_share_pct": ("cost", "routine_top_effort_share_pct"),
    }
)


def snapshot_scope(args: argparse.Namespace) -> dict[str, Any]:
    """Return the canonical scope dictionary identifying a snapshot baseline chain."""
    return _load_session_scope().snapshot_scope(args)


def snapshot_scope_key(scope: Mapping[str, Any]) -> str:
    """Return the 8-hex-digit SHA-1 key for ``scope``."""
    return _load_session_scope().snapshot_scope_key(scope)


def snapshot_suffix(
    days: int | None,
    *,
    brains: str | Sequence[pathlib.Path | str] = "default",
    workspace: str | None = None,
    include_subagents: bool = False,
    include_automated: bool = False,
) -> str:
    """Return the snapshot file-name suffix ``d<days>-<key>.json`` for a scope."""
    return _load_session_scope().snapshot_suffix(
        days,
        brains=brains,
        workspace=workspace,
        include_subagents=include_subagents,
        include_automated=include_automated,
    )


def save_snapshot(summary: Mapping[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """Persist this run's summary under its scope key and compute deltas against the prior schema-2 snapshot.

    Only explicit date-bound windows (``--since``/``--until``, ``--started-since``) skip snapshots. Runs differing
    by brain set, ``--workspace``, ``--include-subagents``, or ``--include-automated`` keep separate chains.

    Args:
        summary: Aggregated report dictionary to persist.
        args: Parsed CLI namespace indicating window length, scope, and active filters.

    Returns:
        A dict with ``previous_generated_at`` and per-metric ``metrics`` deltas, or a ``note`` when skipped
        or when no prior schema-2 baseline exists for this scope.
    """
    filters = [
        name
        for name, active in (
            ("--since/--until", args.since or args.until),
            ("--started-since", args.started_since),
        )
        if active
    ]
    if filters:
        return {"note": f"Snapshot skipped: {', '.join(filters)} changes the window bounds; deltas need a --days run."}
    scope_mod = _load_session_scope()
    scope = scope_mod.snapshot_scope(args)
    key = scope_mod.snapshot_scope_key(scope)
    tag = f"d{args.days}-{key}"
    snap_dir = STATE_DIR / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    old = scope_mod.load_scope_baseline(snap_dir, tag)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%f")
    payload = {**summary, "snapshot_schema": SNAPSHOT_SCHEMA, "scope": scope}
    (snap_dir / f"{stamp}-{tag}.json").write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
    if old is None:
        return {
            "note": (
                f"No earlier snapshot (schema {SNAPSHOT_SCHEMA}) for scope {tag} "
                f"({json.dumps(scope, sort_keys=True)}); trends start with the next run."
            )
        }
    metrics: dict[str, Any] = {}
    for name, (section, metric_key) in TRACKED_METRICS.items():
        before, now = old.get(section, {}).get(metric_key), summary.get(section, {}).get(metric_key)
        numeric = isinstance(before, int | float) and isinstance(now, int | float)
        metrics[name] = {"previous": before, "now": now, "delta": round(now - before, 3) if numeric else "n/a"}
    return {"previous_generated_at": old.get("generated_at"), "metrics": metrics}


# --------------------------------------------------------------------------------------------------------------------
# Action-item ledger and brain registry
# --------------------------------------------------------------------------------------------------------------------
def _parse_item_number(words: Sequence[str], total: int) -> int:
    number = int(words[0]) if words and words[0].isdigit() else 0
    return number if 1 <= number <= total else 0


def actions_command(args: argparse.Namespace) -> str:
    """Manage action items in ``~/.gemini/improve-agy/actions.md``.

    Supports ``add <text>``, ``list``, ``done <n> [note]``, ``note <n> <text>``, ``applied <n> [where]``,
    and ``withdraw <n> <reason>`` (open items only).

    Args:
        args: Parsed CLI namespace containing ``verb`` and ``words``.

    Returns:
        Human-readable confirmation, usage hint, or numbered action-item listing.
    """
    ACTIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = ACTIONS_FILE.read_text(encoding="utf-8").splitlines() if ACTIONS_FILE.is_file() else []
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    if args.verb == "add":
        text = " ".join(args.words).strip()
        if not text:
            return "nothing to add: pass the item text\n"
        entry = f"- [ ] {today} · {text}"
        lines.append(entry)
        ACTIONS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"recorded as item {sum(1 for line in lines if line.startswith('- ['))}: {entry}\n"
    items = [idx for idx, line in enumerate(lines) if line.startswith("- [")]
    if args.verb == "done":
        number = _parse_item_number(args.words, len(items))
        if number == 0:
            return f"usage: actions done <n> [note]; {len(items)} items recorded\n"
        idx = items[number - 1]
        note = " ".join(args.words[1:]).strip()
        lines[idx] = lines[idx].replace("- [ ]", "- [x]", 1) + (f" · {note}" if note else "")
        ACTIONS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"checked off item {number}: {lines[idx]}\n"
    if args.verb == "note":
        number = _parse_item_number(args.words, len(items))
        text = " ".join(args.words[1:]).strip()
        if number == 0 or not text:
            return f"usage: actions note <n> <text>; {len(items)} items recorded\n"
        idx = items[number - 1]
        lines[idx] = f"{lines[idx]} · note {today}: {text}"
        ACTIONS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"noted item {number}: {lines[idx]}\n"
    if args.verb == "applied":
        number = _parse_item_number(args.words, len(items))
        if number == 0:
            return f"usage: actions applied <n> [where]; {len(items)} items recorded\n"
        idx = items[number - 1]
        where = " ".join(args.words[1:]).strip()
        suffix = f" · applied {today}: {where}" if where else f" · applied {today}"
        lines[idx] = f"{lines[idx]}{suffix}"
        ACTIONS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"marked item {number} applied: {lines[idx]}\n"
    if args.verb == "withdraw":
        number = _parse_item_number(args.words, len(items))
        reason = " ".join(args.words[1:]).strip()
        if number == 0 or not reason:
            return f"usage: actions withdraw <n> <reason>; {len(items)} items recorded\n"
        idx = items[number - 1]
        if not lines[idx].startswith("- [ ]"):
            return f"usage: actions withdraw <n> <reason>; item {number} is not open\n"
        lines[idx] = lines[idx].replace("- [ ]", "- [-]", 1) + f" · withdrawn {today}: {reason}"
        ACTIONS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"withdrew item {number}: {lines[idx]}\n"
    numbered = [
        f"{num}. {line}" for num, line in enumerate((line for line in lines if line.startswith("- [")), start=1)
    ]
    return ("\n".join(numbered) + "\n") if numbered else f"no action items recorded yet ({_tilde(ACTIONS_FILE)})\n"


def _existing_dir(raw: str) -> pathlib.Path:
    """Validate that a CLI argument points to an existing directory."""
    path = pathlib.Path(raw).expanduser()
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"not a directory: {raw}")
    return path.resolve()


def brains_command(args: argparse.Namespace) -> str:
    """Register or list known brain directories."""
    scope_mod = _load_session_scope()
    if args.brains_verb == "add":
        added, resolved = scope_mod.register_brain(STATE_DIR, args.directory)
        return f"registered {_tilde(resolved)}\n" if added else f"already registered: {_tilde(resolved)}\n"
    return scope_mod.format_brains_list(
        default_brains=DEFAULT_BRAINS,
        cli_brain=CLI_BRAIN,
        state_dir=STATE_DIR,
        transcript_rel=TRANSCRIPT_REL,
        display_path=_tilde,
        table_fn=_table,
    )


# --------------------------------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------------------------------
def add_scope_arguments(parser: argparse.ArgumentParser, *, default_days: int | None = 30) -> None:
    """Register the shared session-scope flags on ``parser``."""
    parser.add_argument(
        "--days",
        type=int,
        default=default_days,
        help="look-back window in days (0 = all time; default %(default)s)",
    )
    parser.add_argument("--since", help="local start date YYYY-MM-DD, from local midnight (overrides --days)")
    parser.add_argument("--until", help="local end date YYYY-MM-DD (inclusive, through local end of day)")
    parser.add_argument(
        "--started-since",
        type=_parse_started_since,
        default=None,
        help="keep only sessions whose first step is at or after this local date or datetime (YYYY-MM-DD[THH:MM])",
    )
    parser.add_argument("--brain", type=pathlib.Path, action="append", help="brain directory to scan (repeatable)")
    parser.add_argument("--workspace", help="only sessions whose inferred workspace contains this text")
    parser.add_argument(
        "--include-subagents",
        action="store_true",
        help="treat subagent/worker conversations as sessions",
    )
    parser.add_argument(
        "--include-cli",
        action="store_true",
        help="include ~/.gemini/antigravity-cli/brain (automated runs stay excluded without --include-automated)",
    )
    parser.add_argument(
        "--include-automated",
        action="store_true",
        help="promote automated sessions to user sessions (descendants remain subagents)",
    )
    parser.add_argument(
        "--exclude-session",
        action="append",
        default=[],
        help="exclude a session (full id or prefix) and its descendants (repeatable)",
    )


def _parse_regex(raw: str) -> re.Pattern[str]:
    """Compile a case-insensitive regex argument or raise an argparse error."""
    try:
        return re.compile(raw, re.IGNORECASE)
    except re.error as exc:
        raise argparse.ArgumentTypeError(f"invalid regex {raw!r}: {exc}") from exc


def _parse_arg_selector(raw: str) -> tuple[str, re.Pattern[str]]:
    """Parse ``KEY=REGEX`` for ``events --arg``."""
    if "=" not in raw:
        raise argparse.ArgumentTypeError(f"invalid --arg selector {raw!r}; expected KEY=REGEX")
    key, pattern = raw.split("=", 1)
    if not key:
        raise argparse.ArgumentTypeError(f"invalid --arg selector {raw!r}; key must not be empty")
    return key, _parse_regex(pattern)


def events_command(args: argparse.Namespace) -> str:
    """Run an event-level query over the scoped session population."""
    events_mod = _load_session_events()
    if args.kind and "automated" in args.kind:
        args.include_automated = True
    args.brain_overridden = bool(args.brain)
    args.brain = args.brain or default_brains(include_cli=args.include_cli)
    sessions, _ = load_session_scope(args)
    selectors = {
        "tool": args.tool,
        "args": args.arg,
        "command": args.command,
        "error": args.error,
        "output": args.output,
        "failed": args.failed,
        "repeat": args.repeat,
    }
    query_meta = {
        "selectors": {
            "tool": args.tool.pattern if args.tool is not None else None,
            "arg": [f"{k}={p.pattern}" for k, p in args.arg],
            "command": args.command.pattern if args.command is not None else None,
            "error": args.error.pattern if args.error is not None else None,
            "output": args.output.pattern if args.output is not None else None,
            "failed": bool(args.failed),
            "repeat": bool(args.repeat),
            "kind": list(args.kind or ()),
            "event_since": args.event_since.isoformat() if args.event_since is not None else None,
        },
        "scope": {
            "days": args.days,
            "since": args.since,
            "until": args.until,
            "workspace": args.workspace,
            "include_subagents": args.include_subagents,
            "include_cli": args.include_cli,
            "include_automated": args.include_automated,
            "exclude_session": list(args.exclude_session or ()),
            "brains": [_tilde(path) for path in args.brain],
        },
    }
    result = events_mod.query_events(
        sessions,
        selectors=selectors,
        kinds=args.kind,
        event_since=args.event_since,
        context_n=args.context,
        limit=args.limit,
        query_meta=query_meta,
    )
    if args.json:
        return json.dumps(result, indent=2, default=str) + "\n"
    return events_mod.render_events(result, _table)


def rules_command(args: argparse.Namespace) -> str:
    """Search every instruction surface (following symlinks, deduplicated)."""
    rules_mod = _load_instruction_rules()
    result = rules_mod.search_rules(
        args.grep,
        rules_files=RULES_FILES,
        state_dir=STATE_DIR,
        roots=args.root,
        display_path=_tilde,
        one_line=_one_line,
    )
    if args.json:
        return json.dumps(result, indent=2, default=str) + "\n"
    return rules_mod.render_rules(result)


def build_parser() -> argparse.ArgumentParser:
    """Build and return the argument parser for the ``analyze_sessions.py`` CLI."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.set_defaults(started_since=None)

    sub = parser.add_subparsers(dest="mode")
    report = sub.add_parser("report", help="evidence digest (default; options go after the mode)")
    add_scope_arguments(report, default_days=30)
    report.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=STATE_DIR / "out",
        help="where digest.md / summary.json are written",
    )
    report.add_argument("--max-excerpts", type=int, default=20, help="max correction excerpts in the digest")
    report.add_argument("-v", "--verbose", action="store_true")
    report.add_argument("--no-snapshot", action="store_true", help="skip writing a snapshot / trend deltas")
    report.add_argument("--json", action="store_true", help="print summary.json to stdout instead of the digest")

    session = sub.add_parser("session", help="deep dive into one conversation (all time by default)")
    add_scope_arguments(session, default_days=0)
    session.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=STATE_DIR / "out",
        help="unused for session lookup; kept for compatibility",
    )
    session.add_argument("--max-excerpts", type=int, default=20, help="max correction excerpts")
    session.add_argument("-v", "--verbose", action="store_true")
    session.add_argument("conv_id", help="conversation id or unique prefix")

    actions = sub.add_parser("actions", help="record, annotate, apply, withdraw, or check off action items")
    actions.add_argument("verb", choices=["add", "list", "done", "note", "applied", "withdraw"])
    actions.add_argument(
        "words",
        nargs="*",
        help="'add': text; 'done'/'note'/'applied'/'withdraw': item number then note/where/reason",
    )

    brains = sub.add_parser("brains", help="register or list known brain directories")
    brains_sub = brains.add_subparsers(dest="brains_verb", required=True)
    brains_add = brains_sub.add_parser("add", help="register an additional brain directory (not scanned by default)")
    brains_add.add_argument("directory", type=_existing_dir, help="existing brain directory to register")
    brains_sub.add_parser("list", help="list known brain directories")

    events = sub.add_parser(
        "events",
        help="query call-level events (compact transcripts truncate long args and outputs)",
        description=(
            "Query call-level events across scoped sessions using original kinds (no promotion). "
            "Compact transcripts truncate long arguments and outputs, so --arg and --output can miss on them."
        ),
    )
    add_scope_arguments(events, default_days=30)
    events.add_argument("--tool", type=_parse_regex, default=None, help="base selector: tool name regex")
    events.add_argument(
        "--arg",
        type=_parse_arg_selector,
        action="append",
        default=[],
        help="base selector: KEY=REGEX against unquoted argument value (repeatable)",
    )
    events.add_argument("--command", type=_parse_regex, default=None, help="base selector: shell command/key regex")
    events.add_argument("--error", type=_parse_regex, default=None, help="outcome selector: full error or failed tail")
    events.add_argument("--output", type=_parse_regex, default=None, help="outcome selector: result text regex")
    events.add_argument("--failed", action="store_true", help="outcome selector: error, failed command, or sandbox")
    events.add_argument("--repeat", action="store_true", help="outcome selector: identical to previous call")
    events.add_argument(
        "--kind",
        action="append",
        choices=["user", "subagent", "automated"],
        default=[],
        help="filter by original kind (repeatable; 'automated' implies --include-automated)",
    )
    events.add_argument(
        "--event-since",
        type=_parse_started_since,
        default=None,
        help="drop base calls and events before this local date or datetime (YYYY-MM-DD[THH:MM])",
    )
    events.add_argument("--context", type=int, default=0, help="timeline entries on each side of each sample (max 5)")
    events.add_argument("--limit", type=int, default=5, help="max sample events spread across sessions")
    events.add_argument("--json", action="store_true", help="emit JSON instead of text")
    events.add_argument("-v", "--verbose", action="store_true")

    rules = sub.add_parser("rules", help="search all instruction surfaces (follows symlinks)")
    rules.add_argument("--grep", type=_parse_regex, required=True, help="case-insensitive line regex")
    rules.add_argument(
        "--root",
        type=pathlib.Path,
        action="append",
        default=[],
        help="workspace root to include in the search (repeatable)",
    )
    rules.add_argument("--json", action="store_true", help="emit JSON instead of text")
    return parser


def _load_review_cards() -> types.ModuleType | None:
    """Import the sibling ``review_cards`` module lazily to avoid circular imports."""
    try:
        import review_cards  # Local sibling module; imported lazily to avoid a cycle.
    except ImportError:
        return None
    return review_cards


def _cards_summary(sessions: Sequence[Session]) -> dict[str, Any] | None:
    """Aggregate cached review cards when the sibling module is available; never fails the report."""
    review_cards = _load_review_cards()
    if review_cards is None:
        return None
    try:
        return review_cards.summarize_cards(sessions)
    except (OSError, KeyError, ValueError) as exc:  # A malformed cached card must not break the digest.
        logger.warning("review cards skipped: %s", exc)
        return None


def _valid_cards(sessions: Sequence[Session]) -> dict[str, dict[str, Any]]:
    """Return cached review cards by conversation ID for the cost lens; empty when unavailable."""
    review_cards = _load_review_cards()
    if review_cards is None:
        return {}
    try:
        return review_cards.valid_cards(sessions)
    except (OSError, KeyError, ValueError) as exc:
        logger.warning("review cards skipped for the cost lens: %s", exc)
        return {}


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ``analyze_sessions.py`` CLI and return a process exit code.

    Args:
        argv: Optional sequence of CLI argument strings; defaults to ``sys.argv[1:]``.

    Returns:
        Zero on success.
    """
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or (raw[0].startswith("-") and raw[0] not in ("-h", "--help")):
        raw.insert(0, "report")  # Bare options mean 'report'; use -h for the mode list.
    args = parser.parse_args(raw)
    if args.mode == "actions":
        sys.stdout.write(actions_command(args))
        return 0
    if args.mode == "brains":
        sys.stdout.write(brains_command(args))
        return 0
    if args.mode == "rules":
        sys.stdout.write(rules_command(args))
        return 0
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    if args.mode == "events":
        has_selector = (
            any(
                (
                    args.tool is not None,
                    args.arg,
                    args.command is not None,
                    args.error is not None,
                    args.output is not None,
                )
            )
            or args.failed
            or args.repeat
        )
        if not has_selector:
            parser.error("at least one selector is required")
        sys.stdout.write(events_command(args))
        return 0
    if args.days is None:
        args.days = 0 if args.mode == "session" else 30  # Per-mode defaults; keep fallback for direct callers.
    args.brain_overridden = bool(args.brain)
    args.brain = args.brain or default_brains(include_cli=args.include_cli)

    if args.mode == "session":
        sessions, _ = load_session_scope(args, ignore_exclusions=True, include_all_kinds=True)
        sys.stdout.write(render_session(sessions, args))
        return 0
    sessions, scope_coverage = load_session_scope(args)
    summary = aggregate(sessions, scope_coverage=scope_coverage)
    summary["sessions"] = [session_record(session) for session in sessions]
    summary["cards"] = _cards_summary(sessions)
    summary["friction_rates"]["card_corrections_per_100_user_msgs"] = (
        summary["cards"]["corrections_per_100_user_msgs"] if summary["cards"] else None
    )
    summary["cost"] = cost_profile(sessions, _valid_cards(sessions))
    deltas = {"note": "Snapshot skipped (--no-snapshot)."} if args.no_snapshot else save_snapshot(summary, args)
    digest = render_digest(summary, sessions, args, deltas)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    (args.out_dir / "digest.md").write_text(digest, encoding="utf-8")
    text = json.dumps(summary, indent=2, default=str) if args.json else digest
    footer = f"\n\n_written: {args.out_dir / 'digest.md'} and {args.out_dir / 'summary.json'}_\n"
    sys.stdout.write(text + ("\n" if args.json else footer))
    if args.json:
        sys.stderr.write(footer)  # Keep stdout pure JSON for jq / json.loads.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
