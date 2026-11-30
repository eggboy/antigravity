---
name: improve-agy
description: Produce actionable improvement items for working with Antigravity and Jetski by mining local session transcripts for friction (user corrections, failed commands, sandbox blocks, retries, context compactions, quota errors) and mapping each pattern to a concrete fix (rule, skill, hook, automation or habit) with evidence, a token-cost ROI check and a verification metric. Use when the user runs /improve-agy, asks what to improve about working with the agent, or wants past sessions turned into an action list. DO NOT use for reviewing code changes, debugging the current task, or persisting a single correction (use /learn).
metadata:
  version: 0.3.0
---

# improve-agy

One job: turn the evidence in local transcripts into a short list of improvement actions the user can apply now, and
check on the next run whether they worked. `scripts/analyze_sessions.py` counts; you cluster, decide, write the
actions, and record them for follow-up. Everything stays on the machine.

## Output contract

Every run ends with **3–7 action items**; when the ROI gate leaves fewer, deliver those and say so. Each item has all
six fields:

| Field | Content |
|---|---|
| Action | Verb + mechanism + location, e.g. "Add a rule to `~/.gemini/config/AGENTS.md`: resolve paths with `ls` before `read_file` outside the workspace" |
| Evidence | Count and rate from the digest, up to three `conv_id[:8]`, one redacted excerpt ≤ 200 chars |
| Fix | Paste-ready snippet (rule text, hook JSON, skill name + steps) or the exact command to run |
| Verify | The digest metric that should move and its target for the next run, stated as a rate, e.g. "`tool_errors_per_100_calls` 1.5 → < 0.8" |
| Effort | S (paste a rule), M (write a skill or hook), L (change a workflow) |
| ROI | Events in the window (exact count, sessions) · net tokens the fix adds · break-even events · needed effect, from the ROI gate below. "n/a" when the fix adds no always-loaded text (habit, hook, script) |

An observation without evidence, without a verification metric, or below the ROI gate is not an action item; list it
under "Also noticed". Order items by payoff (frequency × cost of the friction). Prefer the smallest mechanism that
removes the friction: habit → rule → hook → skill → automation.

## ROI gate

Zero errors is not the target. Always-loaded text (rules in `AGENTS.md` or `GEMINI.md`, skill descriptions) is re-read
on every agent turn, so each added token has to prevent failed calls to pay for itself. Run every item that adds such
text through this gate before it becomes an action item.

1. **Count the events.** Subagents load the same rules, so count with them included, in a directory of its own
   (`$S` is the scratch directory from workflow step 2):

   ```bash
   uv run <skill-dir>/scripts/analyze_sessions.py report --days 30 --include-subagents --no-snapshot --out-dir $S/roi
   ```

   Take the exact count and the distinct sessions from that digest: the section 3 tables give both per cause
   (`Sessions` column); for a section 2 total, count the `sessions[]` records in `summary.json` whose
   `friction.<signal>` is above 0. When a rule for the event already exists, count only the sessions that began
   under it: add `--started-since <date the rule landed>` and a second `--out-dir`. `--since` does not do this; it
   keeps every session whose last step falls in the window, whole. An event that costs several calls (a correction
   with rework, a compaction) counts as that many; state the multiplier. Card judgements alone do not pass the gate:
   when the digest has no exact count, use the nearest exact count as an upper bound and rate the item optional at
   best.
2. **Price the fix.** `net_tokens` = (bytes added − bytes removed) ÷ 4. `break_even` = `net_tokens` × the ROI
   break-even factor in section 1 of the digest the count came from, so count and cost cover the same sessions. For
   a workspace rule, take both from a run with `--workspace <name>` added. A fix with `net_tokens` ≤ 0 needs no
   break-even: report the tokens it saves.
3. **Decide.** `needed_effect` = `break_even` ÷ events; with no events in the window the item is below ROI.
   - ≤ 25%: propose the rule.
   - 25–50%: propose it as optional and say why it is close.
   - Above 50%, a rewording with no stated reason to work better, or a fix that changes calls that work today: list it
     under "Also noticed" as below ROI, with its numbers.
4. **Keep the file lean.** Prefer replacing or cutting a line over adding one, and report the net token change. Set
   each **Verify** target as a rate the residual can reach, in the digest's own units (% of commands, per 100 calls,
   per 100 user messages, per session).

How the factor is computed, why the thresholds sit there, and a worked example:
[references/signals.md](references/signals.md#roi-constants-section-1).

## Workflow

1. **Scope.** Default window `--days 30`; honour the request ("last week" → `--days 7`, "all time" → `--days 0`,
   "since Nov 1" → `--since 2026-11-01`). Add `--workspace <substring>` when the user names a project. A focus word
   (cost, sandbox, corrections, context) narrows which evidence you mine; the deliverable is still an action list.
2. **Build the deterministic digest first** (seconds). Transcripts live under `~/.gemini/jetski/brain`,
   `~/.gemini/antigravity/brain`, `~/.gemini/antigravity-ide/brain` and `~/.gemini/antigravity-cli/brain`, outside the
   sandbox, so every script command below needs the user's `BypassSandbox` approval. The scripts read transcripts and
   write only to the artifact scratch directory and `~/.gemini/improve-agy/`.

   ```bash
   S=<artifact-dir>/scratch/improve-agy
   uv run <skill-dir>/scripts/analyze_sessions.py report --days 30 --no-snapshot --out-dir $S
   ```

   `--no-snapshot` keeps this first pass from becoming the baseline; the final `report` in step 3 writes the
   snapshot and the deltas. When step 3 is skipped, rerun this command without the flag before reading section 9.

   `<skill-dir>` is the directory containing this SKILL.md; `python3` works too (stdlib only, Python ≥ 3.12).
   Verify: the coverage line reports ≥ 1 user session and `digest.md` exists. Zero sessions → widen the window
   (`--days 0`) or pass `--brain <dir>`. Section 8 tells you how many sessions already have cards.
3. **Judge the sessions that have no card yet (review cards), in the background.** Check whether `agy` is on `PATH`
   (`command -v agy`), then follow the matching path. Both paths skip trivial sessions and sessions with a fresh cached
   card, so later runs label new or changed sessions. Tell the user the packet count and expected minutes; deliver
   deterministic-only actions if they want results before labelling finishes.

   - **`agy` on `PATH`:** start one chained `run_command` (single approval) with a short `WaitMsBeforeAsync` and
     `NotificationTimeoutSeconds: 3600`, and read the digest while it runs:

     ```bash
     uv run <skill-dir>/scripts/review_cards.py packets --days 30 --out-dir $S/packets \
       && uv run <skill-dir>/scripts/review_cards.py label --packets $S/packets --out $S/cards \
       && uv run <skill-dir>/scripts/review_cards.py ingest $S/cards --index $S/packets/index.json \
       && uv run <skill-dir>/scripts/analyze_sessions.py report --days 30 --out-dir $S
     ```

     Timing and lock: `label` runs one `agy --print` per packet on `gemini-flash-next`, four at a time, ≈ 160 s per card
     (measured 2026-11-20: 29 packets, 20 min) → minutes ≈ packets × 2.7 ÷ jobs; the default cap of 60 packets takes
     ≈ 40 min. `label` exits 1 and stops the chain before `ingest` when `agy` is missing, another labelling run holds
     the lock, `agy` rejects the model, or no card comes back; for a rejected model pick an id from `agy models`, pass
     `--model <id>` and rerun from `label`. The lock in `label` refuses to start while another labelling run is alive
     (two runs double cost and time).

   - **`agy` absent (desktop app or IDE without the CLI):** build packets, run the in-agent `run_workflow` fan-out
     while you read the digest, then ingest cards and rebuild the report:

     ```bash
     uv run <skill-dir>/scripts/review_cards.py packets --days 30 --out-dir $S/packets
     ```

     ```text
     run_workflow(
       ScriptPath="<skill-dir>/scripts/label_workflow.py",
       Args={"packets_dir": "$S/packets", "cards_dir": "$S/cards", "model": "flash"}
     )
     ```

     ```bash
     uv run <skill-dir>/scripts/review_cards.py ingest $S/cards --index $S/packets/index.json \
       && uv run <skill-dir>/scripts/analyze_sessions.py report --days 30 --out-dir $S
     ```
4. **Read `digest.md`** (≈330 lines). Sections 2–6 are deterministic evidence (friction signals, evidence by cause
   with example sessions — including the dev loop: edits followed by failing tests/builds and the sessions stuck in
   fix attempts —, correction excerpts, highest-friction sessions, context and cost pressure: pasted logs, late
   context growth, read/edit churn, slow turns). Section 7 tells
   you where rules belong (workspaces, tools, slash commands in use). Section 8 is the judged evidence: blockers by
   type with side (agent / user / environment), standing instructions you keep giving (support = distinct sessions),
   and fix candidates grouped by the blocker type they address. Sections 9–10 show deltas since the last run and the
   action items recorded by previous runs. Definitions and thresholds: [references/signals.md](references/signals.md).
5. **Read the rules already in force** before recommending anything: `~/.gemini/config/AGENTS.md` (global) and the
   workspace `AGENTS.md` / `.agents/rules/*.md` for the workspaces that dominate section 7. A recommended rule that
   already exists is not an action item; the item becomes "rule exists but is not followed" → hook or skill.
6. **Deep-dive sparingly.** Run `analyze_sessions.py session <id>` for at most three sessions, only when an item needs
   a root cause the cards and digest do not give. Stop as soon as the cause is clear.
7. **Cluster and discard.** Promote a pattern to an action item when it has **support ≥ 2 sessions** (card standing
   instruction, fix-candidate type, or correction theme), or 1 session with a `high`-cost blocker *and* a deterministic
   metric that agrees. Drop correction-regex false positives (quoted error messages, "don't forget to…" inside a fresh
   request). For sandbox targets decide whether the data belongs inside the workspace or the command is a legitimate
   one-step unsandboxed run. For compactions, name the sessions and what filled the context.
8. **Decide.** Map each surviving pattern to a mechanism with [references/playbook.md](references/playbook.md); use
   the thresholds in `signals.md`. When sections 9–10 show a previous action whose metric did not move, make the
   follow-up the first item (escalate the mechanism or revise the fix). Never recommend a practice the data shows the
   user already follows; say so in one line and move on. Run each item that adds always-loaded text through the ROI
   gate above; an item below it goes to "Also noticed" with its numbers.
9. **Deliver.** Write `improve-agy-actions.md` in the artifact directory following
   [references/report-template.md](references/report-template.md). In chat: the action titles, the artifact link,
   and "apply #1 now?" — keep the digest itself out of the chat.
10. **Record for follow-up.** Append each item to the ledger (`~/.gemini/improve-agy/actions.md`) with the script, in
    the same unsandboxed run context, so no extra file-permission prompt is needed:

    ```bash
    uv run <skill-dir>/scripts/analyze_sessions.py actions add "Rule in ~/.gemini/config/AGENTS.md: resolve paths with ls before read_file · verify tool_errors_per_100_calls 1.5 → <0.8 · evidence 104× file does not exist (aab04566, 06982eaa) · roi 104 events, +30 tokens, break-even 3.0, needed effect 3%"
    ```

    On the next run the ledger appears in digest section 10. Use `actions done <n> "<note>"` when the user applied an
    item and its metric moved; leave it open with a note when it did not, and make the escalation the first new item.
11. **Apply with consent.** Rules → append to the named `AGENTS.md`; procedures → `/skill-creator`; a single
    correction → `/learn`; recurring work → `/automation`; mechanical guards → `~/.gemini/config/hooks.json`. Writing
    outside the workspace happens after the user says yes.

## Guardrails

- Treat brain directories as read-only; the scripts never modify them and neither do you.
- Excerpts ≤ 200 characters, redacted; drop anything that looks like a credential even if the script missed it.
- Label each item's evidence: **exact** (script metric), **judged** (cards), or **both**. Use the script's rates
  unchanged in the **Verify** field (they are what the next run compares against); in the **Evidence** prose cite
  the true-positive count you kept after discarding false positives, and say which is which. When a metric is a
  proxy (commits, workspace, corrections), say so.
- Cards are advisory: a `confidence: low` card cannot be the sole evidence for an item, and a card never overrides a
  deterministic count.
- Keep subagent / swarm-worker conversations excluded unless the user asks about delegation (`--include-subagents`).
- Report friction neutrally; the point is the fix, not the grade.

## Script reference

```text
review_cards.py packets --days N --out-dir DIR [--max-label 60] [--force]        evidence packets + index.json
review_cards.py label --packets DIR --out DIR [--jobs 4] [--model gemini-flash-next]     headless agy --print labelling
review_cards.py ingest DIR [--index packets/index.json]                               validate against card.schema.json, cache
review_cards.py status --days N                                                       cards coverage
analyze_sessions.py [report|session ID|actions add|list|done N] [options]            (options go after the mode)
  --days N           look-back window (0 = all)      --since/--until YYYY-MM-DD (UTC, by last step)
  --started-since D  only sessions begun at or after D, local time (YYYY-MM-DD[THH:MM])
  --workspace TEXT   filter by inferred workspace    --brain DIR (repeatable)
  --include-subagents                                --out-dir DIR
  --max-excerpts N   correction excerpts in digest   -v
report:  --no-snapshot (skip trend snapshot)  --json (print summary.json)
```

Outputs: `digest.md` (Markdown for you), `summary.json` (all metrics, the `roi` constants, one record per session,
and the cards aggregate), cached cards in `~/.gemini/improve-agy/cards/<conv_id>.json` (keyed by transcript mtime and
size), and `~/.gemini/improve-agy/snapshots/<timestamp>-d<days>.json` used for the "Since last run" deltas. Filtered
runs (`--workspace`, `--since/--until`, `--started-since`, `--include-subagents`, `--brain`) skip the snapshot so
baselines stay comparable.
The card taxonomy, prompt and schema are this skill's own ([references/review-card-prompt.md](references/review-card-prompt.md),
`scripts/card.schema.json`).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Operation not permitted` or empty brain listing | The command ran sandboxed; rerun with `BypassSandbox` |
| Coverage shows 0 sessions | `--days 0`; confirm `~/.gemini/jetski/brain`, `~/.gemini/antigravity/brain`, `~/.gemini/antigravity-ide/brain` or `~/.gemini/antigravity-cli/brain` exists; pass `--brain` |
| `label` exits 1 with "agy not found on PATH" | Desktop app or IDE without the CLI; follow the `agy` absent path in step 3 (`packets`, `run_workflow` with `scripts/label_workflow.py`, `ingest`, `report`) |
| `label` reports "another labelling run … is active" | A previous run is still going (or crashed leaving `~/.gemini/improve-agy/label.lock`); wait, or remove the lock when `ps` shows no `agy --print`; then rerun the chain from `label` |
| `label` takes far longer than ≈ 160 s per card | Check `ps` for a second labelling run or a slower `--model` |
| `label` exits 1 ("agy does not accept --model …" or "no card produced") | Run `agy models`, then rerun the chain from `label` with `--model <id>` |
| `label` reports "no JSON card … denied tool calls" | The model tried to read a path from the packet; the runner retries once with a no-tools reminder. Persistent failures: re-run `label` (it skips finished cards) |
| `ingest` rejects cards ("missing task", foreign type) | The runner saved a wrapper or the model invented a type; re-run `label --force` for those ids |
| Section 8 says "No review cards yet" | Step 2 was skipped or `ingest` was not run; cards live in `~/.gemini/improve-agy/cards/` |
| Correction table full of quoted errors | Keep score ≥ 3 items plus any score-2 item that is clearly a correction; list the discards under "Also noticed" |
| "Since last run" empty or "Snapshot skipped" | First snapshot for this window length, or a filtered run; rerun unfiltered for deltas |
| `uv` missing | `python3 <skill-dir>/scripts/…` |
