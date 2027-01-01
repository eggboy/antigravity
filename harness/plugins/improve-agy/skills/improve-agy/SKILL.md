---
name: improve-agy
description: Run a workflow to mine local Antigravity and Jetski transcripts for friction and cost patterns, ROI-gate candidate fixes, and produce verified action items (rule, skill, hook, automation, or habit). Use for /improve-agy, questions about what to improve when working with the agent, checking whether earlier actions moved their metrics, or turning past sessions into an action list. DO NOT use for code review, debugging the current task, or saving a single correction (use /learn).
compatibility: Requires local Antigravity or Jetski transcripts (~/.gemini/*/brain) and Python >=3.12 (uv optional; agy CLI optional for headless labelling).
metadata:
  version: 0.5.0
---

# improve-agy

Turn local transcript evidence into a short list of improvement actions the user can apply now, then check on the next
run whether each metric moved. `scripts/analyze_sessions.py` counts; you cluster, decide, write the actions, and record
them for follow-up. All analysis runs locally.

Substitute concrete paths and flags for these placeholders in every command and JSON `Args` object (shell variables do
not persist across `run_command` calls, and JSON `Args` do not expand shell variables):

- `<skill-dir>`: directory containing this `SKILL.md`.
- `<scratch-dir>`: `<artifact-dir>/scratch/improve-agy`.
- `<scope-flags>`: Step 1 window and filter flags (default `--days 30`).

## Overview

1. **Scope & digest (Steps 1–2):** Set `<scope-flags>` and build the deterministic digest.
2. **Review cards (Step 3):** Label uncached sessions in the background (`agy` CLI chain or `run_workflow`) and rebuild
   the digest.
3. **Inspect context (Steps 4–6):** Read `digest.md`, inspect active rules files, and deep-dive at most three sessions.
4. **Cluster, gate & decide (Steps 7–8):** Filter noise, map patterns to fixes, and run always-loaded text through the
   ROI gate.
5. **Deliver, record & apply (Steps 9–11):** Write `improve-agy-actions.md`, log items in the ledger, and apply only
   after consent.

## Workflow

1. **Scope.** Default `<scope-flags>` to `--days 30`; honour the request ("last week" → `--days 7`, "all time" →
   `--days 0`, "since Nov 1" → `--since 2026-11-01`). Add `--workspace <substring>` for a named project or
   `--brain <dir>` for a specific brain. A focus word (cost, sandbox, corrections, context) narrows which evidence you
   mine; the deliverable remains an action list.

2. **Build the deterministic digest first** (seconds). Transcripts live in the default brain directories outside the
   sandbox ([references/signals.md](references/signals.md#source-data)), so every script command below needs the user's
   `BypassSandbox` approval. Scripts write only to `<scratch-dir>` and `~/.gemini/improve-agy/`.

   ```bash
   uv run <skill-dir>/scripts/analyze_sessions.py report <scope-flags> --no-snapshot --out-dir <scratch-dir>
   ```

   `--no-snapshot` keeps this pass from becoming the baseline; the final `report` in Step 3 writes the snapshot and
   deltas. When Step 3 is skipped, rerun without `--no-snapshot` before reading section 9.

   **Verify:** the coverage line reports ≥ 1 user session and `<scratch-dir>/digest.md` exists. Zero sessions → widen
   the window (`--days 0`) or pass `--brain <dir>`. Section 8 reports how many sessions already have cards.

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

   **Verify:** after `ingest` and the rebuilt `report` finish, digest section 8 reports labelled card counts (and
   section 9 shows deltas on unfiltered runs).

4. **Read `digest.md`** (≈ 350 lines). Sections 1–6 cover overview/ROI constants, deterministic friction signals,
   evidence by cause (including the dev loop), correction excerpts, highest-friction sessions, and context/cost
   pressure (`### Cost levers` L1–L7). Section 7 gives placement context (workspaces, `Rules file`, tools, slash
   commands); section 8 holds judged review-card evidence; sections 9–10 show deltas and previous actions. Definitions
   and thresholds: [references/signals.md](references/signals.md).

5. **Read active rules** before recommending changes: `~/.gemini/config/AGENTS.md` (global) and `AGENTS.md` /
   `.agents/rules/*.md` in workspaces dominating section 7. When a recommended rule already exists, reframe it as
   "rule exists but is not followed" → hook or skill. For a dominant workspace with `Rules file` = `no`, check the
   workspace-bootstrap pattern in [references/playbook.md](references/playbook.md#pattern--fix-table).

6. **Deep-dive sparingly.** Run `analyze_sessions.py session <id>` for at most three sessions, only when an item needs
   a root cause absent from the cards and digest. Stop once the cause is clear.

7. **Cluster and discard.** Promote a pattern with **support ≥ 2 sessions** (card standing instruction, fix-candidate
   type, or correction theme), or 1 session with a `high`-cost blocker *and* an agreeing deterministic metric. Drop
   correction-regex false positives (quoted errors, "don't forget to…" in a fresh request). When section 2 notes
   non-English follow-ups, use `card_corrections_per_100_user_msgs` instead of the English regex row. For sandbox
   targets, decide whether data belongs inside the workspace or needs a one-step unsandboxed run. For compactions, name
   the sessions and what filled context.

8. **Decide.** Map each surviving pattern to a mechanism with [references/playbook.md](references/playbook.md) and the
   thresholds in [references/signals.md](references/signals.md). When sections 9–10 show a previous action whose metric
   did not move, make its follow-up item #1 (escalate the mechanism or revise the fix). Skip practices the data shows
   the user already follows; note them in one line under "What is working". Run every item that adds always-loaded text
   through `## ROI gate` below; list items below the gate under "Also noticed" with their numbers.

   For **cost items** from section 6's `### Cost levers` table:
   - Propose at most **three** cost items (within the 3–7 item total). Pick only levers where `Triggered` is `yes` and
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
     contributing sessions (`conv_id[:8]`) from the table.
   - When no cost lever triggers and overall cache ratio is ≥ 85%, affirm what is working under "What is working" using
     the cache ratio and model mix numbers.

9. **Deliver.** Write `improve-agy-actions.md` in the artifact directory following
   [references/report-template.md](references/report-template.md) and `## Output contract` below. In chat, post only
   the action titles, the artifact link, and "apply #1 now?" (keep the digest out of chat).

   **Verify:** confirm `<artifact-dir>/improve-agy-actions.md` exists and every action item includes all six
   output-contract fields.

10. **Record for follow-up.** Append each item to `~/.gemini/improve-agy/actions.md` via
    `analyze_sessions.py actions add` rather than editing the file directly. Chain all `actions add` calls for this run
    into one unsandboxed `run_command`:

    ```bash
    uv run <skill-dir>/scripts/analyze_sessions.py actions add "Rule in ~/.gemini/config/AGENTS.md: resolve paths with ls before read_file · verify tool_errors_per_100_calls 1.5 → <0.8 · evidence 104× file does not exist (aab04566, 06982eaa) · roi 104 events, +30 tokens, break-even 3.0, needed effect 3%"
    ```

    **Verify:** confirm each call prints `recorded as item N`.

    On the next run the ledger appears in section 10. Run `actions done <n> "<note>"` when an applied item's metric
    moved; leave it open with a note when it did not, and make the escalation item #1.

11. **Apply with consent.** Rules → append to the named `AGENTS.md`; procedures → `/skill-creator`; a single
    correction → `/learn`; recurring work → `/automation`; mechanical guards → `~/.gemini/config/hooks.json`. Write
    outside the workspace only after the user says yes.

## Output contract

Deliver **3–7 action items** (fewer when the ROI gate leaves fewer, and say so). Every item includes all six fields:

| Field | Content |
|---|---|
| Action | Verb + mechanism + location, e.g. "Add a rule to `~/.gemini/config/AGENTS.md`: resolve paths with `ls` before `read_file` outside the workspace" |
| Evidence | Count and rate from the digest, up to three `conv_id[:8]`, one excerpt ≤ 200 chars, precision label |
| Fix | Paste-ready snippet (rule text, hook JSON, skill outline) or exact command to run |
| Verify | Digest metric and next-run rate target, e.g. "`tool_errors_per_100_calls` 1.5 → < 0.8" |
| Effort | S (paste a rule), M (write a skill or hook), L (change a workflow) |
| ROI | Events (exact count, sessions) · net tokens added · break-even events · needed effect (`n/a` when adding no always-loaded text) |

Promote an observation to an action item only when it has evidence, a verification metric, and passes the ROI gate;
list all others under "Also noticed". Order by payoff (frequency × cost). Prefer the smallest effective mechanism:
habit → rule → hook → skill → automation.

## ROI gate

Always-loaded text (`AGENTS.md`, `GEMINI.md`, skill descriptions) is re-read on every turn, so added tokens must avoid
enough failed calls to pay back. Run every item adding always-loaded text through this gate:

1. **Count events with subagents included** (subagents load the same rules):

   ```bash
   uv run <skill-dir>/scripts/analyze_sessions.py report <scope-flags> --include-subagents --no-snapshot --out-dir <scratch-dir>/roi
   ```

   Take the exact event count and distinct sessions from that digest. For existing rules (`--started-since`),
   multi-call multipliers, card-only caps, and workspace-scoped runs, see
   [references/signals.md](references/signals.md#roi-constants-section-1).
2. **Price the fix.** `net_tokens` = (bytes added − bytes removed) ÷ 4; `break_even` = `net_tokens` × section 1's ROI
   break-even factor from that same digest. A fix with `net_tokens ≤ 0` needs no break-even; report the tokens saved
   and still apply the rejection rules in step 3.
3. **Decide.** `needed_effect` = `break_even` ÷ events (zero events fails):
   - ≤ 25%: propose the rule.
   - 25–50%: propose as optional and explain why it is close.
   - Above 50%, a rewording with no stated reason to work better, or a fix that changes calls that succeed today:
     place under "Also noticed" with its numbers.
4. **Keep rules lean.** Prefer replacing or cutting lines over adding them; report net tokens and set **Verify** in the
   digest's own rate units.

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
  count.
- Exclude subagent / swarm-worker sessions unless the user asks about delegation (`--include-subagents`).
- Exclude `antigravity-cli` sessions (`~/.gemini/antigravity-cli/brain`, including headless `agy --print` runs) by
  default unless `--include-cli` is passed.
- Report friction neutrally; the goal is the fix, not a grade.

## References and troubleshooting

- Signal definitions, default brain directories, and ROI derivation:
  [references/signals.md](references/signals.md)
- Mechanism selection, cost-lever fixes, and escalation rules:
  [references/playbook.md](references/playbook.md)
- Output report layout: [references/report-template.md](references/report-template.md)
- Review-card prompt and schema: [references/review-card-prompt.md](references/review-card-prompt.md) and
  `scripts/card.schema.json`
- Full CLI flags (including `--include-subagents` on `packets`, `--started-since` on `analyze_sessions.py`, and
  `python3` fallback) plus error recovery (sandbox denials, 0 sessions, `agy` locks/models, rejected cards, empty
  section 8/9): [references/troubleshooting.md](references/troubleshooting.md)
