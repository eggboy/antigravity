# improve-agy actions — {window, e.g. last 30 days} ({date})

Scope: {N} sessions, {first day} → {last day}, {brains}. Subagent conversations {excluded/included}. Left out:
{automated sessions and the subagents below them; sessions removed by `--exclude-session`}. Local data only. Evidence:
[digest.md]({path}) · [summary.json]({path}).

{One line per coverage warning the run did not resolve, e.g. "Not covered: ~/.gemini/antigravity-cli/brain, 212
transcripts changed in this window." Omit when there is none.}

## Action items

### 1. {Action: verb + mechanism + location}

| | |
|---|---|
| Evidence | {count} ({rate}) in `{conv}`, `{conv}`, `{conv}` — “{excerpt ≤ 200 chars}” · precision: exact / judged / both / proxy / mixed |
| Check | Trigger: {condition} · addressable {n} of {m} events (`events {selectors}`) · last 7 days {k} · carried by {role}, {model} · existing instruction: {path:line, live since {day}} or none |
| ROI | {addressable events} events in {sessions} sessions · {net tokens} tokens · break-even {n} events · needed effect {p}% (or n/a) |
| Fix | see snippet below |
| Verify | `{metric}` {now} → {target} on the next run |
| Effort | S / M / L |

```markdown
{paste-ready rule / hook JSON / skill outline / exact command}
```

### 2. …

(Up to 7 items ordered by payoff per `SKILL.md` step 8 and the output contract; unresolved previous-action follow-ups
come first. With zero items, replace the list with one paragraph: what you checked and why nothing passed.)

**Profile limitations** _(include when proposing cost items; omit otherwise)_: {copy the relevant `Limitations:`
clauses from digest section 6, e.g. 300 s cache lifetime proxy, missing review cards, overlapping lever turns.}

## Dropped after verification

| Candidate | Events | Addressable | Why it was dropped |
|---|---|---|---|
| {short title} | {m} | {n} | {e.g. "34 of 35 repeats follow a wake-up", "rule already in `agents/swe.md` since 12-23", "no event in the last 7 days"} |

(Candidates that `SKILL.md` step 9 removed. Omit the section when step 9 removed none.)

## {Brain or run type} (separate pass)

(Use one such section per separate pass over a CLI or registered brain, run with `--include-automated`. Repeat the
item layout above inside it and keep its counts apart from the interactive ones. Omit when there was no separate
pass.)

## What is working

One or two factual lines from the cards' `worked_well`, deterministic metrics, any existing instruction whose rate
fell after it went live, and any triggered cache/model-mix affirmation from `SKILL.md` step 8. Tells the reader what
to keep as-is.

## Where the friction sits

| Side | Weighted cost (cards) | Top blocker types | Deterministic signal that agrees |
|---|---|---|---|
| Agent | | | |
| User (thin requests, missing context) | | | |
| Environment (sandbox, Santa, quota, network) | | | |

## Previous actions

| Recorded | Action | Metric | Then → now | Status |
|---|---|---|---|---|
| {date} | {short title} | `{metric}` | {a} → {b} | applied / not applied / improved / no change / withdrawn |

(Omit the section on the first run. Name any earlier run that digest section 10 flags with `no ledger lines`, and
say whether its items are recorded now.)

## Evidence summary

| Signal | Count | Rate | Threshold | Above? |
|---|---|---|---|---|
| User corrections (English regex) | | | > 10 per 100 user msgs | |
| User corrections (review cards, all languages) | | | > 10 per 100 labelled user msgs (use when non-English turns exist) | |
| Failed shell commands | | | > 12% of commands | |
| Tool errors | | | > 2 per 100 calls | |
| Retries (identical calls, nothing in between) | | | any `edit_file`/`write_file` retry; > 2 per 100 calls | |
| Re-checks after wake-up | | | informational | |
| Sandbox / permission blocks | | | same target in ≥ 3 sessions | |
| Context compactions | | | ≥ 1 per session | |
| Edit→fail cycles | | | > 8 per 100 edits; any session with ≥ 3 consecutive failing fixes | |
| Pasted-log user turns | | | > 5% of user turns | |
| Late context growth / churn | | | ratio ≥ 3 with peak ≥ 200k; same file ≥ 3 reads or ≥ 4 edits | |
| Slow turns | | | p90 ≥ 120 s in a session | |
| Rapid repeats | | | > 15% of user turns | |
| Polling calls (`manage_task` status/list) | | | > 5 per session | |
| Board calls (`read_board`, `swarm_wait`) | | | informational | |
| Unfinished sessions | | | > 25% of sessions | |
| API errors | | | clustered | |

One line each on the top causes behind the signals that are above threshold (from digest section 3).

## Also noticed

Observations without a clear fix or without a verification metric, items below the ROI gate with their numbers,
classes with no event in the last 7 days, and the false positives you discarded (so the next run can tune the
heuristics).
