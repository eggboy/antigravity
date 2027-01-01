# Signal definitions and thresholds

How `scripts/analyze_sessions.py` computes each number in `digest.md`, and the default thresholds for deciding
whether a signal deserves an action item. Thresholds are starting points; once two or more snapshots exist, prefer
the trend in digest section 9 over absolute values.

## Contents

- [Source data](#source-data)
- [Session classification](#session-classification)
- [Friction signals (digest sections 2–3)](#friction-signals-digest-sections-23)
- [Correction excerpts (section 4)](#correction-excerpts-section-4)
- [Friction score and deep-dive candidates (section 5)](#friction-score-and-deep-dive-candidates-section-5)
- [Context and cost pressure (section 6)](#context-and-cost-pressure-section-6)
- [Placement context (section 7)](#placement-context-section-7)
- [Judged evidence: review cards (section 8)](#judged-evidence-review-cards-section-8)
- [Event queries (`events`)](#event-queries-events)
- [Instruction surfaces (`rules`)](#instruction-surfaces-rules)
- [ROI constants (section 1)](#roi-constants-section-1)
- [Known blind spots](#known-blind-spots)

## Source data

- One session = one `<brain>/<conversation-id>/.system_generated/logs/transcript.jsonl` (compact transcript).
  Brains scanned by default: `~/.gemini/jetski/brain`, `~/.gemini/antigravity/brain`, and
  `~/.gemini/antigravity-ide/brain`. `~/.gemini/antigravity-cli/brain` (agy CLI sessions, including headless
  `agy --print` runs; improve-agy's own labelling runs land here and are excluded as `tooling` by their first line) is
  excluded by default and requires `--include-cli` (or an explicit `--brain`). When the same conversation id appears in
  more than one brain, the copy with the newest mtime wins (ties go to the earlier brain in the default list).
- Known brains are the scanned brains, the default list, the CLI brain, every `~/.gemini/*/brain`, and the paths in
  `~/.gemini/improve-agy/brains.txt` (one absolute path per line; add one with `brains add <dir>`). A registered
  brain is reported and not scanned by default. The digest header prints one row per known brain: status (`scanned`,
  `not scanned`, `missing`), sessions by original kind, user sessions with a single turn and no tool call (headless
  runs that carry no marker), transcripts changed in the window, and newest activity. `summary.json` holds the rows
  under `coverage.brains[]`; session counts are `null` for a brain that was not scanned.
- Coverage warnings (`coverage.warnings[]`, printed under the table): `not scanned, N transcripts changed in this
  window (pass <flag>)` for a known brain the pass skipped, and `scanned, no sessions in this window` for a brain
  named by `--brain` or added by `--include-cli`.
- Step types used: `USER_INPUT` (user turn), `PLANNER_RESPONSE` (agent turn; carries `tool_calls`,
  `input_tokens` / `output_tokens` / `cache_read_tokens` and, since 2026-11-17, `model`), `GENERIC` from source
  `MODEL` (tool output; newer transcripts add `exit_code` on shell results), `CHECKPOINT` (context compaction),
  `ERROR_MESSAGE` (API error; some carry `error_code`, the HTTP status number), `SYSTEM_MESSAGE` (inter-agent
  messages).
- Structured fields win when present: `exit_code` over the `Command exited with code N` text, `error_code` over the
  `code N` text. `coverage.structured_exit_code_pct` in `summary.json` is the share of shell results that carried
  the field; the text fallback can go once it reads 100.
- `model` carries the effort tier as a suffix (`claude-opus-5-5-high`, `gemini-4-neon-xhigh`); it is split into base
  model and effort (`minimal`, `low`, `medium`, `high`, `xhigh`, `max`) per agent turn. Per-session counts are in
  `summary.json` under `sessions[].models`.
- Tool outputs are paired with tool calls by order within the same agent turn (the queue resets every turn, so a
  background task or a missing output cannot shift later pairings).
- Timezone comes from `The current local time is: …+08:00` in the first user turn; UTC if absent.
- Window: a session is in the window when its **last** step falls inside `--days` / `--since`; a long session that
  started earlier is included whole. `--since` and `--until` are local calendar dates (`--since` starts at local
  midnight; `--until` ends at local midnight of the next day). `--started-since` (local time) keeps only
  sessions whose first step is at or after it; use it to count what happened under a rule.
- `--exclude-session <id>` (full id or prefix, repeatable) removes a session and every session below it. `report` and
  `packets` also exclude the conversation whose directory holds `--out-dir`, so a run never analyses itself.
  `coverage.excluded_sessions` counts what was removed.

## Session classification

| Kind | Rule | Treatment |
|---|---|---|
| `user` | Has at least one `USER_INPUT` and matches neither `tooling` nor `automated` | Analyzed |
| `subagent` | First step is a `SYSTEM_MESSAGE` with `[Message] … sender=<conversation-id>` and no user turn | Excluded from stats, counted under "Subagent tokens"; `--include-subagents` promotes them |
| `tooling` | First user turn starts with `Review card for session` (improve-agy's own labelling runs) | Dropped (excluded from stats and cost) |
| `automated` | Opens with a user turn and carries a marker: a `finish` tool call, a harness nudge turn, or a first request that ends with `When you are done, call the finish tool with your result.` | Left out of stats and cost together with the sessions below it; counted in the header's "Left out" sentence (`coverage.automated_sessions`, `automated_subagent_sessions`, `automated_context_tokens`); `--include-automated` promotes it to `user`, and the header then prints an `Included:` sentence (`coverage.automated_included`) |
| `empty` | No steps | Dropped |

The first matching rule wins, in the order `empty`, `tooling`, `subagent`, `automated`, `user`.

- A harness nudge is the fixed turn `You did not call any tools. You should continue calling tools until you've
  completed your task. If you have completed your task call the finish tool.` It is not a user message: it adds to
  `friction.nudges` and never counts as a user turn, a correction or a rapid follow-up. Every later user turn in an
  automated session is a scripted prompt, so none of them counts as a correction or a rapid follow-up either.
- A subagent belongs to the session at the top of its parent chain, at any depth. `--exclude-session`, `--workspace`
  and the automated filter all follow that chain.
- `sessions[]` records carry `original_kind` (the kind before any promotion), `role` and `worker`
  ([Event queries](#event-queries-events)).

## Friction signals (digest sections 2–3)

| Signal | Detection | Threshold for an action item | Typical cause → mechanism |
|---|---|---|---|
| User correction (English regex) | English user turn (not the first) scoring ≥ 2: strong pattern = 3 (`no,` `wrong` `that's not` `I said/asked/meant` `don't` `stop` `undo` `revert` `you didn't/broke/ignored` `still failing` `didn't work`…); medium cues (`instead` `actually` `rather than` `too verbose` `I already` `as I said` `try again`…) add 2 when short (< 300 chars) or with two cues, else 1. System wake-ups are ignored. When non-English follow-up turns exist (`coverage.non_english_followups`), use the review-card row (`card_corrections_per_100_user_msgs`) for multilingual counts | > 10 per 100 user messages, or one theme in ≥ 3 sessions | Unpersisted preference → rule or `/learn`; re-explained procedure → skill |
| Rapid repeat | Rapid follow-up (< 120 chars, < 90 s after previous reply) that scores as a correction or repeats the previous user message (token-set Jaccard ≥ 0.5 after lowercasing and stripping punctuation, using character bigrams for unspaced CJK/Kana runs; short approvals like `go`/`yes`/`ok`/`네`/`好的`/`はい` and single digits excluded) | > 15% of user turns | Underspecified requests → `/plan`, `ask_question` rule |
| Rapid follow-up after cancel/error | Rapid follow-up whose immediately preceding step has status `CANCELED` or `ERROR` | Clustered in specific sessions | Interrupted or failed tool runs → read why the user stopped the run |
| Rapid re-prompt (informational) | Any short user turn (< 120 chars) sent < 90 s after the previous reply; mostly normal steering, kept one release for continuity | None (informational) | See rapid repeat and rapid after cancel/error above |
| Retry | Tool call identical (name + args) to the previous call with no message in between. A user turn, a harness nudge or a system message resets it; an agent turn without tool calls does not. Broken down by tool in section 3 | Any `edit_file`/`write_file` retry; > 2 per 100 calls | Stale target text → re-read before editing |
| Re-check after wake-up (informational) | Tool call identical to the previous call with a system message in between (task finished, new board message, subagent result). Outside retries, their rate and the friction score; by tool in `rechecks_by_tool` | None (informational) | Expected behaviour: the agent re-reads state after a notification |
| Polling | `manage_task` status/list | > 5 per session | Manual waiting → `NotificationTimeoutSeconds`, `schedule` with `TimerCondition` |
| Board calls (informational) | `read_board` and `swarm_wait` calls, plus `read_board` results with an empty `messages` array (`friction.board_calls`, `friction.board_reads_empty`) | None (informational) | Normal swarm coordination; a high empty share means reads without a wake-up |
| Harness nudge (automated runs) | A nudge turn: the agent answered without a tool call and the harness told it to continue (`friction.nudges`; the row appears when the count is above 0) | Clustered in specific sessions | The agent stalls or waits on something it cannot get → read the session, then fix the prompt or the blocked tool |
| Failed command | `run_command` result with exit code N ≠ 0, from the `exit_code` field or else the `Command exited with code N` text (shell results only). Exit 1 from `grep`, `rg`, `diff`, `cmp`, `test` or `[` is a no-match answer and does not count. Grouped by `binary [subcommand]` after unwrapping `cd`, `env`, `VAR=`, `uv run`, `uv tool run` | > 12% of commands; any key failing ≥ 2× in one session | Guessed paths / flags / env → workspace rule with the working invocation |
| Tool error | Tool result step with an `error` field | > 2 per 100 calls | `file does not exist` → list before reading; `target content not found` → smaller edit targets |
| Sandbox / permission block | `error` containing `permission check failed` / `Permission denied for read_file|write_file`, or a **failed shell** result whose output contains `Operation not permitted`; grouped by target command or tool | Same target in ≥ 3 sessions | Data outside the workspace → move it in, or document the one-step unsandboxed pattern; blocked binary → allowed alternative |
| Compaction | `CHECKPOINT` step ("Resuming from a compaction") | ≥ 1 per session on average, or any session with ≥ 3 | Oversized tool outputs → `head`/`tail`/`grep`, scratch files, research subagents, `/compact` at milestones |
| API error | `ERROR_MESSAGE` with an error or `error_code`; grouped by status name and HTTP code, e.g. `UNAVAILABLE (503)`, `RESOURCE_EXHAUSTED (429)`, then stream timeouts by normalized text | Clustered in specific sessions or during fan-out | Quota pressure → fewer parallel subagents, lighter models for research, retry later |
| Unfinished session | Last step is a user turn, a harness nudge, a `RUNNING` tool, an `ask_question`, or a tool error. A session whose last step is a `finish` call that returned without error counts as finished | > 25% of sessions | Abandoned runs → `/goal` for long tasks, `Stop` hook while tests run; cancelled runs → read why |
| Edit→fail cycle (dev loop) | One or more edits (`edit_file`, `write_file`, …) followed, before the next user turn, by a failing verification command (`go test`, `pytest`, `ruff`, `mvn`, `make test`, `npm run build`, `terraform validate`, `dotnet test`, `agmod task-check`, …; see `CHECK_KEYS` / `is_check_command`). Checks the sandbox refused to run are ignored. `max_fix_attempts` = longest run of consecutive failing checks with edits in between; `ended_red` = the session's last executed check failed | > 8 cycles per 100 edits; any session with ≥ 3 consecutive failing fixes | Guess-and-check loop → rule: read the failing assertion or compiler line before the next edit; workspace rule with the exact test command; after two red runs, stop and report |
| Pasted-log user turn | User turn longer than 4,000 characters | > 5% of user turns, or in the heaviest sessions | Attach a file or a scratch path instead of pasting; rule to summarize logs with `grep`/`tail` first |
| Late context growth | Median context (input + cache-read tokens per agent turn) of the last quarter of turns ÷ first quarter, sessions ≥ 20 turns and peak context ≥ 200k tokens | ratio ≥ 3 | Long tool outputs accumulating → `head`/`tail`/scratch files, research subagents, `/compact` at milestones, split the task |
| Read / edit churn | Same file read ≥ 3× or edited ≥ 4× in one session | Any file in ≥ 2 sessions | Read with line ranges once and keep notes in scratch; for edit churn, plan the change before editing or use one larger edit |
| Slow turns | Agent turn time = seconds from a planner step to the tool step that follows it (thinking + generation; tool execution, waits for system messages and user turns excluded) | p90 ≥ 120 s in a session | Heavy effort tier on mechanical work → lighter model or lower effort for bulk edits/searches |

Rates reported: corrections per 100 user messages (English regex plus `card_corrections_per_100_user_msgs` across
all languages once review cards exist), rapid repeats % and rapid re-prompts % (informational) of user messages, failed commands % of commands, tool errors and retries per 100 calls, sandbox blocks / polls / compactions
per session, unfinished sessions %, edit→fail cycles per 100 edits, pasted-log turns % of user messages, p90 turn
seconds, late-growth session count, plus four cost metrics (`idle_reentry_uncached_pct`, `multi_day_sessions`,
`top2_context_share_pct`, `routine_top_effort_share_pct`). All of them are tracked in the snapshot deltas (section
9). Each scope keeps its own snapshot chain. The scope is the brain set (`default`, `default+cli`, or the `--brain`
paths), `--workspace`, `--include-subagents` and `--include-automated`; the file name carries its key
(`<stamp>-d<days>-<key>.json`) and section 9 names the scope when no earlier snapshot exists. Runs with `--since`,
`--until` or `--started-since` write no snapshot. Snapshots written before 0.6.0 stay on disk and are not compared,
because the population and two counters changed.

Section 3 opens with the dev-loop line (edits, verification runs, failures, cycles, sessions that ended red), the
failing verification commands with example sessions, and the sessions that needed ≥ 3 consecutive fix attempts.
Section 6 ends with the pressure signals (pasted-log turns, peak context, turn latency, late-growth sessions, read
and edit churn by file, slow sessions) followed by the **Cost levers** subsection (`### Cost levers`, keeping
sections 7–10 numbered the same).

Every table in section 3 gives the distinct sessions per cause (the `Sessions` column, `session_count` in
`summary.json`) and up to three example sessions; quote them in the Evidence field and use `session <id>` only when
the cause is still unclear.

## Correction excerpts (section 4)

The regex is deliberately loose. Read every excerpt, cluster by theme, and discard false positives before counting:
a user quoting an error message ("You must enable …"), "don't forget to…" inside a fresh request, or a design opinion
("Plan is not to mimic…") are not corrections of the agent. Score 3+ items are usually real; score 2 items need
judgement.

## Friction score and deep-dive candidates (section 5)

`friction_score = 3·corrections + 2·retries + failed_commands + tool_errors + sandbox_blocks + compactions + rapid_repeats + edit_fail_cycles`.
It only ranks sessions for deep dives (`session <id>`); never present it as a quality grade. The breakdown column
tells you which signal dominates before you open the session.

## Context and cost pressure (section 6)

| Metric | Reading |
|---|---|
| Prompt cache hit ratio `cache_read / (input + cache_read)` | < 60% suggests churned system context (rules edited mid-session, many fresh conversations for tiny tasks) |
| Compactions per session | Context pressure; the heaviest sessions table shows where |
| Subagent tokens vs main-session tokens | A high share with little merged output suggests over-delegation or oversized swarms |
| Max autonomous streak | Long streaks are fine when the task was well specified; combined with many failed commands they mean the agent kept guessing |

### Cost profile metrics (`summary.json` → `cost`)

All cost numbers are computed across loaded user and subagent sessions. "Context" means `input_tokens + cache_read_tokens`; "uncached" means `input_tokens`. No dollar or credit figures are computed.

| Key | Computation | Precision |
|---|---|---|
| `model_mix` | Per `(model, effort)` row: `turns`, `context_share_pct`, `output_share_pct`, `cache_ratio_pct`, sorted by context share | exact |
| `cache_ratio_pct` | Overall cache reads ÷ overall context tokens | exact |
| `autonomous_context_share_pct` | Context tokens on turns with `after_user == False` ÷ all context tokens | exact |
| `subagent_context_share_pct` | Subagent sessions' context tokens ÷ all context tokens (subagents are always loaded for cost accounting) | exact |
| `idle_reentry_turns`, `idle_reentry_uncached_pct`, `idle_reentry_large_turns` | Agent turns with `after_user == True` and `gap_seconds > 300`; their share of all uncached input; count at context ≥ 200k. Tracked in section 9 (`idle_reentry_uncached_pct`) | proxy (300 s TTL assumed) |
| `idle_wait_turns` | Agent turns with `after_user == False` and `gap_seconds > 300` (long tool runs or waits; reported for clarity, no lever) | proxy |
| `multi_day_sessions` | User sessions whose agent turns span ≥ 2 local calendar days or contain a gap ≥ 4 h. Tracked in section 9 | proxy (mixed-task) |
| `top2_context_share_pct` | Context share of the two largest sessions. Tracked in section 9 | exact |
| `routine_top_effort_share_pct` | Context share of user sessions whose card `task.kind` is `operate`, `chat`, `learn`, or `configure` and whose dominant effort is the highest seen in the window (`null` without cards). Tracked in section 9 | mixed (needs cards) |
| `turns_without_model` | Agent turns missing `PLANNER_RESPONSE.model` (transcripts before 2026-11-17) | exact |

### Cost levers (`### Cost levers` in digest section 6)

Each lever has a deterministic trigger, a guardrail, a precision label, and a turn-level `addressed_uncached_pct` (the share of all uncached input spent on the specific turns that lever addresses, not whole sessions). Proposable levers (`triggered` is `yes` and `guardrail` does not fire) are ranked by `addressed_uncached_pct`, and each lever's top-2 `sessions` list is ordered by those attributed turns.

Guardrail states: `fires` (not proposable), `clear` (proposable), `unchecked (needs review cards)` (cards missing; still ranked), or `judge: ...` (confirm from session context before proposing).

| # | Lever | Trigger | Guardrail | Attributed turns (`addressed_uncached_pct`) | Precision |
|---|---|---|---|---|---|
| L1 | Start a new conversation for an unrelated task; return to a large one only to continue it | `idle_reentry_uncached_pct` ≥ 10% and `idle_reentry_large_turns` ≥ 3 | Judge: skip when re-entered sessions stayed on the same task (resuming was right) | Idle re-entry turns (`after_user`, gap > 300 s) | proxy |
| L2 | One conversation per task, not per day of work | ≥ 1 multi-day session with ≥ 1 compaction or peak context ≥ 200k | Every such session has a card with `task.kind == build` and outcome `delivered` | Post-boundary turns of heavy multi-day sessions (from the first ≥ 4 h gap or local date change onward) | proxy |
| L3 | Compact before switching subtask inside a long conversation | ≥ 2 late-growth sessions and < 1 compaction per session | Compactions per session ≥ 1 (section 6's compaction item covers it) | Bloated turns (context ≥ 200k) of late-growth sessions | exact |
| L4 | Lower the effort tier for routine task kinds | `routine_top_effort_share_pct` ≥ 30% | Fewer than 5 carded sessions in the bucket, or any ended `partial`/`abandoned` with an agent-side blocker | Turns running at the highest effort seen inside routine sessions | mixed |
| L5 | Cheaper model for subagents and swarm workers (`invoke_subagent` `Model` / `swarm` `model`) | `subagent_context_share_pct` ≥ 30% | Any subagent card shows quality blockers (`output_mismatch` or `unverified_path`); `unchecked` without subagent cards (`review_cards.py packets --include-subagents`), `clear` when all subagent cards have neither | All turns of subagent sessions | exact |
| L6 | Pass a file path instead of pasting a log | `large_user_messages_pct` > 5.0% | Judge: skip when the pasted text is not on disk (chat or web copy) | Agent turns directly answering a user message > 4,000 chars | exact |
| L7 | Narrow the working set: read line ranges, not whole files | ≥ 1 file churned in ≥ 2 sessions and `autonomous_context_share_pct` ≥ 70% | Judge: skip when churn is a few files the task genuinely needs | Agent turns immediately following a `read`/`edit` call on a cross-session churned file | exact |

The **Limitations** line under the table records the 300 s cache assumption, any turns missing `model`, missing user review cards (L4 unavailable, L2 guardrail unchecked), missing subagent review cards (L5 guardrail unchecked until `review_cards.py packets --include-subagents` labels workers), and `"proposable levers overlap on some turns; shares are not additive"` whenever two or more proposable levers share a `(conv_id, step)` turn.

## Placement context (section 7)

Workspaces are inferred from paths in tool args (nearest ancestor with `.git`, `AGENTS.md`, `GEMINI.md`, `go.mod`,
`pyproject.toml`, `package.json`, `Makefile` or `pom.xml`; fallback `~/<a>/<b>`). Use the per-workspace correction
and friction counts to decide between a global rule (`~/.gemini/config/AGENTS.md`) and a workspace `AGENTS.md`.
The `Rules file` column (`by_workspace[w].rules_file` in `summary.json`) checks the inferred workspace root with a
read-only `stat`: `yes` when `AGENTS.md`, `GEMINI.md`, or `.agents/rules/` exists; `no` when the workspace directory
exists without any of them; `-` (`null`) for `(no files touched)`, `$HOME`, or directories absent on this host.
Slash commands and user-invoked skills show which mechanisms the user already reaches for; a missing `/plan`,
`/learn` or `/automation` despite matching friction is itself an action item.

## Judged evidence: review cards (section 8)

A card is one light-model judgement over an **evidence packet** (request, later user turns with timing, failures
with output tails, repeats, pressure, ending — never the full transcript; `review_cards.py packets`). The model fills
a fixed schema (`scripts/card.schema.json`); the script validates, caches by transcript mtime + size + packet version,
and counts. Packets carry no retry or polling counters (packet version 2); a card labelled from an older packet reads
as stale and the next labelling pass replaces it.
Sessions with ≤ 1 user turn and < 3 active minutes are tagged trivial and never labelled. When eligible sessions
exceed `--max-label`, packet selection reserves at least 25% of slots (`ceil(max_label / 4)` for `max_label >= 2`)
for sessions with non-English follow-up turns so verbal-only non-English sessions are not starved behind English
regex friction.

| Card field | Counted as | Threshold for an action item |
|---|---|---|
| `blockers[].type` with `cost` | Count and weighted cost (low 1, medium 2, high 3) per type; side = agent / user / environment | Type present in ≥ 2 sessions, or one `high`-cost blocker confirmed by a deterministic metric |
| `standing_instructions[].text` | Clustered by content-word overlap (Jaccard ≥ 0.5, containment counts as a match; ASCII identifiers, CJK/Kana character bigrams, and non-ASCII words); support = distinct sessions, mentions = total | **Support ≥ 2** = the user had to say it twice: prime rule candidate. Support 1 with scope `workspace` = candidate for that workspace's `AGENTS.md` only if the deterministic evidence agrees |
| `fix_candidates[]` | Grouped by the blocker type they address; support = sessions proposing a fix for that type; mechanisms tallied | Use the candidate text as the starting point of the item's **Fix**; pick the smallest mechanism that recurs |
| `outcome`, `task.kind`, `user_effort` | Distributions | Context only; `abandoned` sessions are deep-dive candidates |
| `confidence` | Counted; `low` cards are excluded from instruction clustering | A `low` card never carries an item alone |

Blocker taxonomy and default fixes:

| Type | Side | Default mechanism |
|---|---|---|
| `unverified_path` | agent | habit → rule: list or grep before reading/running outside the workspace |
| `repeat_without_change` | agent | rule: after two identical failures change approach or ask |
| `scope_creep` | agent | rule: confirm scope when the request names no files; hook on `git commit` / `git push` |
| `missed_standing_instruction` | agent | rule if absent; hook or skill when the rule exists and was ignored |
| `thin_request` | user | rule: `ask_question` when acceptance criteria are missing; habit: `/plan` for multi-file work |
| `environment_wall` | environment | documented one-step workaround, allowlist, retry policy, fewer parallel workers |
| `context_overflow` | agent | habit: scratch files, `head`/`tail`, research subagents, `/compact` at milestones |
| `output_mismatch` | agent | style rule (global or workspace) |
| `external_fault` | environment | note only |

Reading the two layers together: deterministic counts say *how often*; cards say *why* and *what the user already
asked for*. A card confirms a count only when its blocker cites a step from the packet's User turns or Failures; a
blocker that restates a packet number is the same measurement a second time. Every item needs a deterministic count
and the event check in `SKILL.md` Step 9. A confirming card adds the reason; it does not replace the check.

## Event queries (`events`)

`analyze_sessions.py events` answers what a digest count cannot: which calls failed, in which role and model, when,
and what surrounded them. It reads the sessions `report` reads plus the sessions below them, and reports every session
under its original kind.

| Selector | Picks |
|---|---|
| `--tool REGEX`, `--arg KEY=REGEX`, `--command REGEX` | Base calls: the denominator of every rate |
| `--error REGEX` | Calls whose error text, or failed-command output, matches |
| `--output REGEX` | Calls whose result text matches, success or failure |
| `--failed` | Tool errors, failed commands and sandbox blocks |
| `--repeat` | Calls identical to the previous call in the session |

All given selectors must hold, and regexes are case-insensitive. With no outcome selector every base call is an event.
`--kind user|subagent|automated` filters by original kind (`automated` implies `--include-automated`), and
`--event-since` drops calls before a local date or datetime. Classification runs over the whole session first, so a
filter never hides the read, the message or the next step that a class depends on.

| Block | Classes |
|---|---|
| `between` (with `--repeat`) | The strongest message between the two identical calls: `user turn`, `harness nudge`, `system message`, `nothing`. Over the same sessions (`--kind user`), `nothing` equals the digest's retries and `system message` its re-checks |
| `before` (read and edit tools), first match wins | `never read` (no earlier read or own edit of the file), `own write, no read`, `compaction since read`, `formatter since read`, `own edit since read`, `fresh read` |
| `after` (any outcome selector), by precedence | `same call again`, `same tool, same target`, `read the target`, `other call`, `none`. It looks at the first later agent step with tool calls, before any user turn; calls issued in the event's own step do not count |

- A read or an own edit counts only when it returned without error. A formatter counts only in write mode
  (`ruff format`, `ruff check --fix`, `black`, `prettier --write`, `gofmt -w`, `go fmt`, `cargo fmt`, `terraform fmt`,
  `dotnet format`, `eslint --fix`, `spotless:apply`); a check mode such as `--check` leaves the file alone.
- `By role` uses `role`: `main` for user sessions, `automated` for automated ones, the swarm name up to the first `-`
  for swarm workers (`swe-licence` → `swe`), the `TypeName` for `invoke_subagent` workers, else `subagent`. `worker`
  keeps the full swarm name or the `Role` argument. `summary.json` carries both per session.
- `By week` keys each week by the local date of its Monday; `last 7 days` counts back from the run.
- Go-live day of an instruction in a file that agents open with `read_file` (agent definitions, conditional rules,
  skills): the first event of
  `events --tool '^(read_file|view_file)$' --arg 'Path=<file>$' --output '<phrase from the line>'`. For a file the
  harness loads (`AGENTS.md`), use the ledger's `applied` date, else the file's modification time as an upper bound.

## Instruction surfaces (`rules`)

`analyze_sessions.py rules --grep REGEX [--root DIR]` searches every place an instruction can live, line by line and
case-insensitive. It follows symlinks and lists each file once.

| Surface | Files | `loaded_by` |
|---|---|---|
| `always-loaded` | `~/.gemini/config/AGENTS.md`, `~/.gemini/config/GEMINI.md`, `~/.gemini/GEMINI.md`, `~/.gemini/AGENTS.md` | `every session` |
| `conditional` | `~/.gemini/config/rules/*.md` | The file's front-matter `description`, else `trigger` |
| `agent` | `~/.gemini/config/agents/*.md` | `agent <name>` |
| `hook` | `~/.gemini/config/hooks.json` | `hook` |
| `skill` | `SKILL.md` under `~/.gemini/config/skills/*`, `~/.gemini/skills/*`, `~/.agents/skills/*`, `~/.gemini/*/builtin/skills/*` | `skill <name>, after it loads` |
| `workspace` (per `--root`) | `AGENTS.md`, `GEMINI.md`, `.agents/rules/*.md`, `_agents/rules/*.md`, `.agents/agents/*.md`, `.agents/skills/*/SKILL.md` | `sessions in <root>` |

Each match prints `path:line`, the surface, `loaded_by`, the file's modification time and the nearest heading above.
The modification time is the file's last change: an upper bound for the day a line went live, not the day itself.

## ROI constants (section 1)

Section 1 prints what the ROI gate in SKILL.md needs; `summary.json` carries the same numbers under `roi` and `roles`.

| Row | Computation |
|---|---|
| Agent turns, main + subagent | `PLANNER_RESPONSE` steps of the window's user sessions and subagent sessions |
| Context tokens per main-session turn | (input + cache-read tokens) ÷ agent turns, user sessions |
| ROI break-even factor | (main + subagent turns) ÷ context tokens per main-session turn |
| Always-loaded rules | Each global rules file found: bytes, tokens ≈ bytes ÷ 4, share of all context tokens read, break-even events = tokens × factor |
| By role (`roles[]`) | Per role over the loaded sessions: sessions, agent turns, context tokens, uncached tokens and their share, context tokens per turn, and break-even factor = role turns ÷ role context tokens per turn. The digest prints the 12 roles with the most context tokens and sums the rest in an `other` row; `roles[]` holds all of them |

Reading: one added token is re-read on every turn of the window, and one avoided failed call saves one turn's
context. The factor is the number of failed calls a rule has to avoid, per added token, over a window of the same
length. Subagents load the same rules, so their turns are on the cost side, but the default digest leaves their
events out. The gate therefore takes its counts and its factor from an `--include-subagents` run: every session
counts as main there (the row reads `N + 0`) and the context average covers all of them. A line in a file that one
role loads (an agent definition) is re-read only on that role's turns, so its gate uses that role's factor from the
`By role` table. The same table gives a role's own share of uncached tokens for cost items that change one role.

Counting edge cases for the ROI gate:

- **Distinct sessions:** take the event count and distinct sessions from the `events` totals of the addressable class.
  Section 3's `Sessions` column gives both for a whole cause.
- **Existing rule already landed:** split the events at the day the rule went live with `events --event-since <date>`
  (event time). `--started-since <date>` on `report` counts only sessions that started under it (`--since` filters by
  last step, keeping older sessions whole).
- **Multi-call events:** when one event costs several calls (a correction with rework, a compaction), multiply by that
  call count and state the multiplier.
- **Card-only patterns:** card judgements alone do not pass the gate. When the digest has no exact count, use the
  nearest exact count as an upper bound and rate the item optional at best.
- **Workspace rules:** add `--workspace <name>` to the `--include-subagents` run so both event count and break-even
  factor cover that workspace's sessions.

Thresholds: in the 2026-11 cohort scan, target events fell 42–91% after new specific rules landed in the global file
(paths 83–91%, sandbox blocks 79–82%, failed commands 54–62%, polling 42–51%; a before/after comparison, so the work
mix moved too). A rule that needs ≤ 25% keeps a margin of 1.7× or more against the weakest of those. A rewording of
an existing rule has no measured effect yet.

Worked example (30 days to 2026-11-20, `--include-subagents`, factor 0.1069): a 216-byte line is +54 tokens,
break-even 5.8 events. Its target event occurred 127 times in 69 sessions, so the needed effect is 5%: propose. A
55-byte bypass entry for `git -C` (+14 tokens, break-even 1.5, 8 events) passes the arithmetic and still fails the
gate: the sandbox blocks only 8 of the 144 sandboxed `git -C` runs, and the entry would send the other 136 to
approval prompts.

The gate does not price output tokens, latency or approval prompts saved, nor the attention a longer file costs.

## Known blind spots

- Latency per model call and dollar cost are absent from transcripts; reason in tokens only. Model names exist only
  from 2026-11-17 (`PLANNER_RESPONSE.model`); older transcripts have none, so their turns are missing from
  `sessions[].models`.
- Cache expiry is not in the data. Any "idle re-entry" reading (an agent turn more than 300 s after the previous
  one) assumes a 300 s cache lifetime; treat it as a proxy, and check `after_user` before blaming the user: a long
  tool run produces the same gap.
- `exit_code` and `error_code` exist only in newer transcripts; older ones rely on the text fallback.
- Model-triggered skills and rules are invisible; only user slash invocations are counted.
- Older tool names (`view_file`, `webview_browser`) appear in historical sessions under their own names.
- Tool-output content in `transcript.jsonl` can be truncated (`truncated_fields`); exit codes still parse because
  the structured field and the header lines survive truncation.
- Commits and pushes are approximated from successful `git commit` / `git push` commands.
- Cards see packets, not transcripts: a blocker that left no failure, user turn or pressure signal is invisible to
  them. Headless labelling sessions are stored in `~/.gemini/antigravity-cli/brain` and excluded as `tooling`; the
  in-agent workflow labellers are excluded the same way.
- The deterministic correction regex matches English only. Non-English corrections (Korean, Chinese, Japanese, and
  other languages) are counted once review cards run (`card_corrections_per_100_user_msgs`); section 2 prints a note
  whenever non-English follow-up turns are present.
- Automated runs are recognised by three markers (a `finish` call, the harness nudge text, the finish instruction). A
  headless run that answers in one turn without tools carries none and counts as a user session; the coverage table's
  `1-turn no-tool` column shows how many a brain holds. A harness that changes the nudge wording needs a new constant.
- `events` reads compact transcripts. Long arguments and outputs are cut, so `--arg` and `--output` can miss and a
  batched `Edits` argument is unreadable. A file viewed only through shell commands counts as `never read`, and a
  formatter inside a wrapper script or a hook is invisible.
- The day a line went live in a harness-loaded file is not in the transcripts. The ledger's `applied` date records it
  for fixes this skill proposed.
