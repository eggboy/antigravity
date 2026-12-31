"""Write synthetic Antigravity transcripts and review cards for tests.

Step shapes mirror ``<brain>/<conversation-id>/.system_generated/logs/transcript.jsonl`` as Antigravity writes it:
one JSON object per step with ``step_index``, ``source``, ``type``, ``status`` and ``created_at``, tool-call args
stored as JSON-encoded strings, and token counts on ``PLANNER_RESPONSE``. All content is synthetic.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import pathlib
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Self

TRANSCRIPT_REL = pathlib.Path(".system_generated") / "logs" / "transcript.jsonl"
LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=8))
DEFAULT_MODEL = "gemini-4-carbon-high"


def _stamp(ts: datetime.datetime) -> str:
    return ts.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_card(
    conv_id: str,
    kind: str = "fix",
    outcome: str = "delivered",
    *,
    corrections: int = 0,
) -> dict[str, Any]:
    """Build a minimal schema-valid review card dictionary for tests.

    Args:
        conv_id: Conversation identifier to embed in the card.
        kind: Task kind label (for example, ``fix``, ``build``, ``chat``, or ``operate``).
        outcome: Session outcome label (for example, ``delivered`` or ``partial``).
        corrections: Number of user corrections to record under ``user_effort``.

    Returns:
        A fresh mutable review-card dictionary conforming to ``card.schema.json``.
    """
    return {
        "conv_id": conv_id,
        "task": {"kind": kind, "summary": "synthetic"},
        "outcome": outcome,
        "user_effort": {"corrections": corrections, "re_explanations": 0, "cancellations": 0},
        "blockers": [],
        "standing_instructions": [],
        "fix_candidates": [],
        "worked_well": "",
        "confidence": "high",
    }


def _default_start() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=2)


@dataclasses.dataclass
class TranscriptBuilder:
    """Fluent builder for one synthetic conversation transcript.

    Attributes:
        start: Initial UTC timestamp before the first step is appended.
        rows: Accumulated JSON-serializable transcript step dicts.
    """

    start: datetime.datetime = dataclasses.field(default_factory=_default_start)
    rows: list[dict[str, Any]] = dataclasses.field(default_factory=list)

    def __post_init__(self) -> None:
        self._clock = self.start

    def _add(self, kind: str, source: str, after: float, **fields: Any) -> dict[str, Any]:
        self._clock += datetime.timedelta(seconds=after)
        row = {
            "step_index": len(self.rows),
            "source": source,
            "type": kind,
            "status": fields.pop("status", "DONE"),
            "created_at": _stamp(self._clock),
            **{key: value for key, value in fields.items() if value is not None},
        }
        self.rows.append(row)
        return row

    def user(self, text: str, *, after: float = 5.0) -> Self:
        """Append a human user turn wrapped in Antigravity request metadata."""
        local = (self._clock + datetime.timedelta(seconds=after)).astimezone(LOCAL_TZ).isoformat(timespec="seconds")
        content = (
            f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n"
            f"<ADDITIONAL_METADATA>\nThe current local time is: {local}.\n</ADDITIONAL_METADATA>"
        )
        self._add("USER_INPUT", "USER_EXPLICIT", after, content=content)
        return self

    def agent(
        self,
        text: str = "",
        *,
        tools: Sequence[tuple[str, Mapping[str, Any]]] | None = None,
        model: str | None = DEFAULT_MODEL,
        input_tokens: int = 1_000,
        cache_read_tokens: int = 0,
        output_tokens: int = 100,
        status: str = "DONE",
        after: float = 2.0,
    ) -> Self:
        """Append a ``PLANNER_RESPONSE`` step; ``model=None`` omits the model field."""
        tool_calls = [
            {"name": name, "args": {key: json.dumps(value) for key, value in args.items()}}
            for name, args in (tools or ())
        ]
        self._add(
            "PLANNER_RESPONSE",
            "MODEL",
            after,
            status=status,
            model=model,
            input_tokens=input_tokens,
            cache_read_tokens=cache_read_tokens,
            output_tokens=output_tokens,
            content=text or None,
            tool_calls=tool_calls or None,
        )
        return self

    def tool_result(self, content: str, *, error: str | None = None, after: float = 1.0, **fields: Any) -> Self:
        """Append a ``GENERIC`` tool result step paired with the oldest pending tool call."""
        self._add("GENERIC", "MODEL", after, content=content, error=error, **fields)
        return self

    def read_file(self, path: str, *, error: str | None = None) -> Self:
        """Append an agent turn reading one file, followed by its tool result."""
        self.agent(tools=[("read_file", {"Path": path})])
        return self.tool_result("" if error else f"Showing lines 1-10 of 10\n(contents of {path})", error=error)

    def command(
        self,
        command: str,
        *,
        exit_code: int = 0,
        output: str = "",
        structured: bool = False,
        text: bool = True,
        after: float = 1.0,
    ) -> Self:
        """Append an agent turn running one shell command, followed by its result.

        ``structured`` adds the ``exit_code`` field newer transcripts carry; ``text=False`` drops the
        ``Command exited with code N`` line so only the structured field reports the code.
        """
        self.agent(tools=[("run_command", {"CommandLine": command, "WaitMsBeforeAsync": 5000})])
        lines = [f"Created At: {_stamp(self._clock)}", f"Completed At: {_stamp(self._clock)}"]
        if text:
            lines.append(f"Command exited with code {exit_code}.")
        lines += ["", "Command output:", output]
        return self.tool_result("\n".join(lines), after=after, exit_code=exit_code if structured else None)

    def checkpoint(self, *, after: float = 1.0) -> Self:
        """Append a ``CHECKPOINT`` context compaction step."""
        self._add("CHECKPOINT", "SYSTEM", after, content="(compacted)")
        return self

    def api_error(self, error: str, *, error_code: str | int | None = None, after: float = 1.0) -> Self:
        """Append an ``ERROR_MESSAGE`` step."""
        self._add("ERROR_MESSAGE", "SYSTEM", after, status="ERROR", error=error, error_code=error_code)
        return self

    def system_message(self, content: str, *, after: float = 1.0) -> Self:
        """Append a ``SYSTEM_MESSAGE`` step (subagent briefs or notifications)."""
        self._add("SYSTEM_MESSAGE", "SYSTEM", after, content=content)
        return self

    def wakeup(self, content: str = "task finished", *, after: float = 1.0) -> Self:
        """Append a system notification delivered through a ``USER_INPUT`` step."""
        self._add("USER_INPUT", "USER_EXPLICIT", after, content=f"<SYSTEM_MESSAGE>{content}</SYSTEM_MESSAGE>")
        return self

    def write(self, brain: pathlib.Path, conv_id: str | None = None) -> pathlib.Path:
        """Write the transcript JSONL file under ``brain`` and return its path."""
        target_id = conv_id if conv_id is not None else str(uuid.uuid4())
        path = brain / target_id / TRANSCRIPT_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in self.rows), encoding="utf-8")
        return path
