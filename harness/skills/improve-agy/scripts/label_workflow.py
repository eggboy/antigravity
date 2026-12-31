"""run_workflow script: label improve-agy evidence packets with review cards, in parallel, on a light model.

Runs inside the run_workflow tool, which injects ``agent``, ``phase``, ``log``, ``call_tool`` and ``args`` and allows
top-level ``await`` (hence the ruff exemptions below). Every file it touches lives in the packets directory written
by ``review_cards.py packets`` (prompt.md, card.schema.json, index.json, <conv_id>.md), which sits in the
conversation's scratch directory where read_file/write_file need no approval.

Args (JSON object passed as ``Args``):
    packets_dir      directory produced by ``review_cards.py packets``
    cards_dir        where to write <conv_id>.json cards (then run ``review_cards.py ingest <cards_dir>``)
    model            agent tier: flash (default), flash_lite, pro, inherit
    max_concurrency  parallel agents (default 4)
    timeout_seconds  per-card time limit (default 300)
"""

# ruff: noqa: F821, F704

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

import advanced

packets_dir: str = args["packets_dir"]
cards_dir: str = args["cards_dir"]
model: str = args.get("model", "flash")
max_concurrency: int = int(args.get("max_concurrency", 4))
timeout_seconds: int = int(args.get("timeout_seconds", 300))


async def read_text(path: str) -> str:
    """Read UTF-8 text from ``path``, falling back to ``read_file`` on OS errors.

    Args:
        path: Absolute or relative filesystem path to read.

    Returns:
        The raw file text with ``read_file`` headers stripped when the fallback is used.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError as exc:
        log(f"open() fallback to read_file for {os.path.basename(path)}: {exc}")
        return strip_read_header(await call_tool("read_file", Path=path))


def strip_read_header(text: str) -> str:
    """Strip ``read_file`` header lines, line-number prefixes, and trailer markers.

    Args:
        text: Raw tool output returned by ``read_file``.

    Returns:
        The reconstructed file contents without wrapper metadata.
    """
    body: list[str] = []
    for line in text.splitlines():
        if (
            line.startswith(("Showing lines", "Created At:", "Completed At:"))
            or line.strip() == "(no newline at end of file)"
        ):
            continue
        if ": " in line and line.split(": ", 1)[0].strip().isdigit():
            body.append(line.split(": ", 1)[1])
        else:
            body.append(line)
    return "\n".join(body)


async def write_text(path: str, content: str) -> None:
    """Write UTF-8 ``content`` to ``path``, falling back to ``write_file`` on OS errors.

    Args:
        path: Destination file path.
        content: Text content to write.
    """
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        log(f"open() fallback to write_file for {os.path.basename(path)}: {exc}")
        await call_tool("write_file", Path=path, Content=content, Overwrite=True)


def card_file_is_current(path: str, source: Mapping[str, Any] | None) -> bool:
    """Return whether a staged card file matches the given transcript source stamp.

    Args:
        path: Path to a staged ``<conv_id>.json`` card file.
        source: Expected transcript identity mapping (``mtime_ns`` and ``size``).

    Returns:
        True when ``path`` exists, parses as JSON, and records an equal ``source``.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get("source") == source
    except (OSError, ValueError, AttributeError):
        return False


phase("Load inputs")
prompt = await read_text(os.path.join(packets_dir, "prompt.md"))
schema = json.loads(await read_text(os.path.join(packets_dir, "card.schema.json")))
index = json.loads(await read_text(os.path.join(packets_dir, "index.json")))
os.makedirs(cards_dir, exist_ok=True)
todo = [
    packet
    for packet in index["packets"]
    if not card_file_is_current(os.path.join(cards_dir, packet["conv_id"] + ".json"), packet.get("source"))
]
log(f"{len(todo)} packet(s) to label on tier {model}, {max_concurrency} at a time, {timeout_seconds}s each")

phase("Label sessions")


async def label(packet: Mapping[str, Any]) -> str:
    """Label one evidence packet with an agent call and stage the resulting card JSON.

    Args:
        packet: Entry from ``index.json`` describing the packet file and source stamp.

    Returns:
        The conversation ID whose card was written.
    """
    conv_id = packet["conv_id"]
    text = await read_text(os.path.join(packets_dir, packet["file"]))
    card = await advanced.with_timeout(
        agent(
            f"Review card for session {conv_id}\n\n{prompt}\n\nThe conv_id for this card is {conv_id}.\n\n"
            f"PACKET:\n{text}",
            schema=schema,
            role=f"card {conv_id[:8]}",
            model=model,
        ),
        timeout_seconds,
    )
    card["conv_id"] = conv_id
    payload = {"card": card, "model": model, "source": packet.get("source")}
    await write_text(os.path.join(cards_dir, conv_id + ".json"), json.dumps(payload, indent=1) + "\n")
    log(f"card {conv_id[:8]} written")
    return conv_id


results = await advanced.parallel(todo, label, max_concurrency=max_concurrency, return_exceptions=True)
done = [result for result in results if isinstance(result, str)]
failed = [
    (packet["conv_id"][:8], repr(result)[:160])
    for packet, result in zip(todo, results, strict=True)
    if not isinstance(result, str)
]
for conv_id, err in failed:
    log(f"failed {conv_id}: {err}")
log(f"labelled {len(done)}, failed {len(failed)}; next: review_cards.py ingest {cards_dir}")
print(json.dumps({"labelled": len(done), "failed": len(failed), "cards_dir": cards_dir}))
