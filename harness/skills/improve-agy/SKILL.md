---
name: improve-agy
description: Run a workflow to mine local Antigravity and Jetski transcripts for friction and cost patterns, check each candidate fix against the events it would change, ROI-gate it, and produce verified action items (rule, skill, hook, automation, or habit). Use for /improve-agy, questions about what to improve when working with the agent, checking whether earlier actions moved their metrics, or turning past sessions into an action list. DO NOT use for code review, debugging the current task, or saving a single correction (use /learn).
compatibility: Requires local Antigravity or Jetski transcripts (~/.gemini/*/brain) and Python >=3.12 (uv optional; agy CLI optional for headless labelling).
metadata:
  version: 0.6.1
---

# improve-agy

Turn local transcript evidence into a short list of improvement actions the user can apply now, then check on the next
run whether each metric moved. `scripts/analyze_sessions.py` counts and queries; you cluster, decide, check each
candidate against its events, write the actions, and record them for follow-up. All analysis runs locally.

Substitute concrete paths and flags for these placeholders in every command and JSON `Args` object (shell variables do
not persist across `run_command` calls, and JSON `Args` do not expand shell variables):

- `<skill-dir>`: directory containing this `SKILL.md`.
- `<scratch-dir>`: `<artifact-dir>/scratch/improve-agy`.
- `<conversation-id>`: id of this conversation (the last component of `<artifact-dir>`).
- `<scope-flags>`: Step 1 window and filter flags (default `--days 30 --exclude-session <conversation-id>`).

## Overview

1. **Scope & digest (Steps 1–2):** Set `<scope-flags>`, build the deterministic digest, and read its coverage table.
2. **Review cards (Step 3):** Label uncached sessions in the background (`agy` CLI chain or `run_workflow`) and rebuild
   the digest.
3. **Inspect context (Steps 4–6):** Read `digest.md`, search every instruction surface, and deep-dive sessions whose
   cause is unclear.
4. **Cluster, decide & verify (Steps 7–9):** Filter noise, map patterns to fixes, and check each candidate against the
   events it would change.
5. **Deliver, record & apply (Steps 10–12):** Write `improve-agy-actions.md`, log items in the ledger, report, and
   apply only after consent.

## Workflow

1. **Scope.** Default `<scope-flags>` to `--days 30 --exclude-session <conversation-id>`, so the running conversation
   stays out of its own analysis. Honour the request ("last week" → `--days 7`, "all time" → `--days 0`,
   "since Nov 1" → `--since 2026-11-01`). Add `--workspace <substring>` for a named project. A focus word (cost,
   sandbox, corrections, context) narrows which evidence you mine; the deliverable remains an action list.

   The default brains hold interactive sessions. The CLI brain and brains outside `~/.gemini` hold mostly automated
   runs (sessions that call `finish`), which the default pass leaves out. When the request covers one of them, run it
   as its own pass with `--brain <dir> --include-automated` and a separate `--out-dir`, and report it under its own
   heading. Register a brain outside `~/.gemini` once so coverage reports it on every run:
   `analyze_sessions.py brains add <dir>`.

2. **Build the deterministic digest first** (seconds). Transcripts live in the default brain directories outside the
   sandbox ([references/signals.md](references/signals.md#source-data)), so every script command below needs the user's
   `BypassSandbox` approval. Scripts write only to `<scratch-dir>` and `~/.gemini/improve-agy/`.

   ```bash
   uv run <skill-dir>/scripts/analyze_sessions.py report <scope-flags> --no-snapshot --out-dir <scratch-dir>
   ```

   `--no-snapshot` keeps this pass from becoming the baseline; the final `report` in Step 3 writes the snapshot and
   deltas. When Step 3 is skipped, rerun without `--no-snapshot` before reading section 9.

   **Verify:** `<scratch-dir>/digest.md` exists and the coverage table under its header shows ≥ 1 user session in a
   scanned brain. Zero sessions → widen the window (`--days 0`) or pass `--brain <dir>`. Then read each
   `Coverage warning` line. `not scanned, N transcripts changed` means recent work sits in a brain this pass skipped:
   tell the user in one line, and run that brain as a separate pass when the request covers it. `scanned, no sessions`
   means a brain you named is empty for this window. Section 8 reports how many sessions already have cards.

3. **Judge sessions without a fresh card (review cards), in the background.** Check `command -v agy`, then follow the
   matching path. Both paths skip trivial sessions and fresh cached cards. Deliver deterministic-only actions if the
   user wants results before labelling finishes.

   - **`agy` on `PATH`:** start one chained `run_command` (single approval) with a short `WaitMsBeforeAsync` and
     `NotificationTimeoutSeconds: 3600`, then read the digest while it runs:

     ```bash
     uv run <skill-dir>/scripts/review_cards.py packets <scope-flags> --out-dir <scratch-dir>/packets \
       && uv run <skill-dir>/scripts/review_cards.py label --packets <scratch-dir>/packets --out <scratch-dir>/cards \
       && uv run <skill-dir>/scripts/review_cards.py ingest <scratch-dir>/cards --index <scratch-dir>/packets/index.json \
       && uv run <skill-dir>/scripts/analyze_sessions.py report <scope-flags> --out-dir <scratch-dir>
     ```

     Tell the user the packet count and expected minutes (`minutes ≈ packets × 2.7 ÷ jobs`; default cap 60 packets ≈
     40 min at 4 jobs on `gemini-flash-next`). When section 8 lists coverage, use `min(eligible − labelled, 60)` (a
     slight undercount: sessions whose transcript changed after carding get relabelled); when section 8 says "No review
     cards yet", quote the upper bound `min(sessions, 60)` or read `<scratch-dir>/packets/index.json` once `packets`
     finishes. `label` exits 1 before `ingest` on missing `agy`, an
     active lock, a rejected model, or zero cards produced (see
     [references/troubleshooting.md](references/troubleshooting.md)).

   - **`agy` absent (desktop app or IDE without the CLI):** build packets first, report the packet count and the
     worst-case time (`label_workflow.py` labels 4 packets at a time with a 300 s limit each, so at most
     `ceil(packets ÷ 4) × 5` minutes), run `run_workflow` while reading the digest, then ingest and rebuild:

     ```bash
     uv run <skill-dir>/scripts/review_cards.py packets <scope-flags> --out-dir <scratch-dir>/packets
     ```

     ```text
     run_workflow(
       ScriptPath="<skill-dir>/scripts/label_workflow.py",
       Description="Label improve-agy evidence packets with review cards",
       Args={"packets_dir": "<scratch-dir>/packets", "cards_dir": "<scratch-dir>/cards", "model": "flash"}
     )
     ```

     ```bash
     uv run <skill-dir>/scripts/review_cards.py ingest <scratch-dir>/cards --index <scratch-dir>/packets/index.json \
       && uv run <skill-dir>/scripts/analyze_sessions.py report <scope-flags> --out-dir <scratch-dir>
     ```

   **Verify:** after `ingest` and the rebuilt `report` finish, digest section 8 reports labelled card counts, and
   section 9 shows deltas against the previous snapshot of the same scope (or names the scope when none exists yet).

4. **Read `digest.md`** (≈ 380 lines). The header carries coverage: sessions left out, one row per known brain, and
   coverage warnings. Sections 1–6 cover overview/ROI constants (including tokens by role), deterministic friction
   signals, evidence by cause (including the dev loop), correction excerpts, highest-friction sessions, and
   context/cost pressure (`### Cost levers` L1–L7). Section 7 gives placement context (workspaces, `Rules file`,
   tools, slash commands); section 8 holds judged review-card evidence; section 9 shows deltas; section 10 shows the
   ledger and earlier improve-agy runs in the window. Open the artifact (or `session <id>`) of an earlier run flagged
   `no ledger lines` before proposing anything: it delivered items that nobody recorded. Definitions and thresholds:
   [references/signals.md](references/signals.md).

5. **Search every instruction surface** before drafting a rule. One command covers global rules, conditional rules,
   agent definitions, hooks, user and built-in skills, and (with `--root`) a workspace's own files:

   ```bash
   uv run <skill-dir>/scripts/analyze_sessions.py rules --grep '<words the rule would contain>' --root <workspace>
   ```

   Each hit names the file, the line, who loads it (`loaded_by`) and the file's modification time. A hit changes the
   question from "should this rule exist" to "who loads it, since when, and did it work" (Step 9, check 5). For a
   dominant workspace with `Rules file` = `no`, check the workspace-bootstrap pattern in
   [references/playbook.md](references/playbook.md#pattern--fix-table).

6. **Deep-dive where the cause is unclear.** Run `analyze_sessions.py session <id>` when an item needs a root cause
   that the cards, the digest and `events` do not show. Stop once the cause is clear.

7. **Cluster and discard.** Promote a pattern with **support ≥ 2 sessions** (card standing instruction, fix-candidate
   type, or correction theme), or 1 session with a `high`-cost blocker *and* an agreeing deterministic metric. Drop
   correction-regex false positives (quoted errors, "don't forget to…" in a fresh request). When section 2 notes
   non-English follow-ups, use `card_corrections_per_100_user_msgs` instead of the English regex row. Treat the rows
   marked informational (re-checks after wake-up, board calls) as context: they record expected behaviour. For
   sandbox targets, decide whether data belongs inside the workspace or needs a one-step unsandboxed run. For
   compactions, name the sessions and what filled context.

8. **Decide.** Map each surviving pattern to a mechanism with [references/playbook.md](references/playbook.md) and the
   thresholds in [references/signals.md](references/signals.md). When sections 9–10 show a previous action whose metric
   did not move, make its follow-up item #1 (escalate the mechanism or revise the fix). Skip practices the data shows
   the user already follows; note them in one line under "What is working".

   For **cost items** from section 6's `### Cost levers` table:
   - Propose at most **three** cost items (within the 7-item cap). Pick only levers where `Triggered` is `yes` and
     `Guardrail` does not fire (confirm `judge:` guardrails yourself against the listed sessions).
   - Name only slash commands that exist (seen in digest section 7 or listed in the playbook); never invent one.
   - Rank cost items by the table's **Rank** column (turn-level uncached tokens addressed; shares overlap across levers
     and are not additive). Place a cost item ahead of a friction item only when its primary trigger metric is ≥ 2× its
     threshold (with any secondary condition met).
   - When autonomous turns dominate (`autonomous_context_share_pct` high), prefer set-once levers (effort tier, model
     choice, rules) over per-prompt habits.
   - Set **ROI** to `n/a` for cost habits and settings; run any cost rule adding always-loaded text through the ROI
     gate below.
   - In **Evidence**, cite the precision label (`exact`, `proxy`, or `mixed`), the lever's reading, and the top two
     contributing sessions (`conv_id[:8]`) from the table. When the fix changes one role (a worker's model, a
     monitor), also cite that role's own `Uncached share` from section 1's role table; the lever's share covers every
     role it touches.
   - When no cost lever triggers and overall cache ratio is ≥ 85%, affirm what is working under "What is working" using
     the cache ratio and model mix numbers.

9. **Verify each candidate against its events.** A digest count says how often something happened; it does not say
   the fix would change it. Query the events behind each candidate and fill its **Check** field:

   ```bash
   uv run <skill-dir>/scripts/analyze_sessions.py events <scope-flags> \
     --tool '^edit_file$' --error 'target content not found' --context 2
   ```

   `--tool`, `--arg KEY=REGEX` and `--command` select the base calls (the denominator); `--error`, `--output`,
   `--failed` and `--repeat` select the events among them. The output splits events by kind, role, model and week, and
   classifies what came `before` a file call (was the file read, and what happened since), what lay `between` two
   identical calls, and what the agent did `after`. Class definitions:
   [references/signals.md](references/signals.md#event-queries-events).

   Work through six checks per candidate:
   1. **Trigger.** State the condition under which the fix acts.
   2. **Addressable events.** Count the events where the trigger holds and the fix would change the outcome. Events
      that show correct behaviour count as zero: a re-check after a wake-up (`between` = `system message`), or an edit
      that failed right after a `fresh read` when the fix says "re-read first".
   3. **Recency.** Read `last 7 days` and `By week`. Put a class with no event in the last 7 days under
      "Also noticed".
   4. **Who.** `By role` and `By model` name the file to change. A class that sits in one worker role belongs in that
      agent's definition, and a class that follows one model points at the model choice.
   5. **Existing instruction.** Take the Step 5 result. When the failing sessions already load a matching
      instruction, find the day it went live and compare the rate before and after with `--event-since <date>`
      ([references/playbook.md](references/playbook.md#when-the-rule-already-exists)).
   6. **Verify target.** Confirm the promised metric value is reachable once every addressable event is gone.

   Move a candidate with zero addressable events to "Dropped after verification" with its numbers. Cost-lever items
   take their Check from the lever's attributed turns and guardrail (Step 8); say so in the field.

   **Verify:** every surviving item carries a Check that names its `events` command and its addressable count.

10. **Deliver.** Write `improve-agy-actions.md` in the artifact directory following
    [references/report-template.md](references/report-template.md) and `## Output contract` below. Zero items is a
    valid result: say what you checked and why nothing passed.

    **Verify:** confirm `<artifact-dir>/improve-agy-actions.md` exists and every action item includes all seven
    output-contract fields.

11. **Record, then report.** Append each item to `~/.gemini/improve-agy/actions.md` via
    `analyze_sessions.py actions add` before you post in chat, so an interrupted run still leaves a trace. Chain all
    `actions add` calls for this run into one unsandboxed `run_command`:

    ```bash
    uv run <skill-dir>/scripts/analyze_sessions.py actions add "Rule in ~/.gemini/config/AGENTS.md: resolve paths with ls before read_file · verify tool_errors_per_100_calls 1.5 → <0.8 · evidence 104× file does not exist (aab04566, 06982eaa) · check 96 of 104 addressable, 31 in last 7 days · roi 96 events, +30 tokens, break-even 3.0, needed effect 3%"
    ```

    **Verify:** confirm each call prints `recorded as item N`.

    Record the items when the user asked for suggestions only: the ledger is this skill's own state and changes no
    rule. When the user forbids every write, put the `actions add` commands in the artifact and say the items are
    unrecorded. Then post in chat only the action titles, the artifact link, and "apply #1 now?" (keep the digest out
    of chat).

    On later runs the ledger appears in section 10. Keep it current with one verb per case:

    | Case | Command |
    |---|---|
    | An applied item's metric moved | `actions done <n> "<note>"` |
    | The metric did not move | `actions note <n> "<what you saw>"`, and make the escalation item #1 |
    | A later check overturns the item | `actions withdraw <n> "<reason>"` |

12. **Apply with consent.** Rules → append to the named `AGENTS.md` or agent definition; procedures →
    `/skill-creator`; a single correction → `/learn`; recurring work → `/automation`; mechanical guards →
    `~/.gemini/config/hooks.json`. Write outside the workspace only after the user says yes. After each change, run
    `actions applied <n> "<file changed>"`: the ledger then holds the day the instruction went live.

## Output contract

Deliver up to **7 action items**. Zero is valid when no candidate passes Step 9 and the ROI gate. Every item includes
all seven fields:

| Field | Content |
|---|---|
| Action | Verb + mechanism + location, e.g. "Add a rule to `~/.gemini/config/AGENTS.md`: resolve paths with `ls` before `read_file` outside the workspace" |
| Evidence | Count and rate from the digest, up to three `conv_id[:8]`, one excerpt ≤ 200 chars, precision label |
| Check | Trigger · addressable events out of all events, with the `events` command · events in the last 7 days · role and model that carry them · existing instruction (`path:line`, live since, or none) |
| Fix | Paste-ready snippet (rule text, hook JSON, skill outline) or exact command to run |
| Verify | Digest metric and next-run rate target that the addressable events can reach, e.g. "`tool_errors_per_100_calls` 1.5 → < 0.8" |
| Effort | S (paste a rule), M (write a skill or hook), L (change a workflow) |
| ROI | Addressable events (exact count, sessions) · net tokens added · break-even events · needed effect (`n/a` when adding no always-loaded text) |

Promote an observation to an action item only when it has evidence, a Check with addressable events, a verification
metric, and passes the ROI gate. List candidates that Step 9 removed under "Dropped after verification" and all other
observations under "Also noticed". Order by payoff (frequency × cost). Prefer the smallest effective mechanism:
habit → rule → hook → skill → automation.

## ROI gate

Always-loaded text (`AGENTS.md`, `GEMINI.md`, agent definitions, skill descriptions) is re-read on every turn of the
sessions that load it, so added tokens must avoid enough failed calls to pay back. Run every item adding always-loaded
text through this gate:

1. **Take the events from Step 9.** Use the addressable events and their distinct sessions. `events` already covers
   main sessions and the subagents below them.
2. **Take the factor for the file you change.** For a rule that every session loads, run the digest with subagents
   counted as sessions and read section 1's ROI break-even factor (add `--workspace <name>` for a workspace rule):

   ```bash
   uv run <skill-dir>/scripts/analyze_sessions.py report <scope-flags> --include-subagents --no-snapshot --out-dir <scratch-dir>/roi
   ```

   For a file that one role loads (an agent definition), read that role's `Break-even factor` from the role table in
   section 1 of the Step 2 digest.
3. **Price the fix.** `net_tokens` = (bytes added − bytes removed) ÷ 4; `break_even` = `net_tokens` × the factor from
   step 2. A fix with `net_tokens ≤ 0` needs no break-even; report the tokens saved and still apply the rejection
   rules in step 4.
4. **Decide.** `needed_effect` = `break_even` ÷ addressable events (zero events fails):
   - ≤ 25%: propose the rule.
   - 25–50%: propose as optional and explain why it is close.
   - Above 50%, a rewording with no stated reason to work better, or a fix that changes calls that succeed today:
     place under "Also noticed" with its numbers.
5. **Keep rules lean.** Prefer replacing or cutting lines over adding them; report net tokens and set **Verify** in the
   digest's own rate units.

Multi-call multipliers, card-only caps and the derivation of both factors:
[references/signals.md](references/signals.md#roi-constants-section-1).

## Guardrails

- Treat brain directories as read-only; the scripts never modify them and neither do you.
- Keep excerpts ≤ 200 characters.
- Label each item's precision: **exact** (script metric), **judged** (cards), **both**, **proxy** (e.g. 300 s cache TTL
  or multi-day sessions), or **mixed** (exact turns + card judgements, e.g. L4). Keep the script's rate unchanged in
  **Verify**; cite the post-discard true-positive count in **Evidence**. Say so when a metric is a proxy: commits,
  workspace, regex corrections, idle re-entry, and multi-day sessions all are.
- Never quote dollar, credit, or price-tier figures (no price data exists locally). Reason in uncached tokens, context
  share, and cache ratio, and name only models seen in the digest or listed by `agy models`.
- Cards are advisory: a `confidence: low` card cannot be sole evidence, and a card never overrides a deterministic
  count. A card confirms a count only when its blocker cites a user turn or a failure step; a card that restates a
  packet number is the same measurement.
- Exclude subagent / swarm-worker sessions unless the user asks about delegation (`--include-subagents`).
- Keep automated runs (sessions that call `finish`) and `antigravity-cli` sessions
  (`~/.gemini/antigravity-cli/brain`) out of the interactive pass. Analyse them as a separate pass with
  `--include-automated` (and `--include-cli` or `--brain <dir>`), and report their numbers under their own heading.
- Keep the running conversation out with `--exclude-session <conversation-id>`.
- Report friction neutrally; the goal is the fix, not a grade.

## References and troubleshooting

- Signal definitions, session kinds, known brains, `events` classes, `rules` surfaces and ROI derivation:
  [references/signals.md](references/signals.md)
- Mechanism selection, the "rule already exists" path, cost-lever fixes and escalation rules:
  [references/playbook.md](references/playbook.md)
- Output report layout: [references/report-template.md](references/report-template.md)
- Review-card prompt and schema: [references/review-card-prompt.md](references/review-card-prompt.md) and
  `scripts/card.schema.json`
- Full CLI flags for every subcommand (including `--include-subagents` on `packets`, `--started-since`, `--kind` and
  `--event-since` on `events`, and the `python3` fallback) plus error recovery (sandbox denials, 0 sessions, coverage
  warnings, `agy` locks/models, rejected cards, empty section 8/9):
  [references/troubleshooting.md](references/troubleshooting.md)
