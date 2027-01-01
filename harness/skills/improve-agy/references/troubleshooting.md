# CLI reference and troubleshooting

Load this file when a script command fails, returns zero sessions, or needs flags beyond the core workflow. Both CLI
scripts are stdlib-only (Python ≥ 3.12); run `python3 <skill-dir>/scripts/…` if `uv` is unavailable, and pass `--help`
for full option descriptions.

## CLI summary

```text
review_cards.py packets <scope-flags> --out-dir DIR [--max-label 60] [--force]
review_cards.py label --packets DIR --out DIR [--jobs 4] [--model gemini-flash-next] [--effort LEVEL] [--force]
review_cards.py ingest DIR [--index packets/index.json] [--model NAME] [--brain DIR]
review_cards.py status <scope-flags>

analyze_sessions.py report <scope-flags> [--out-dir DIR] [--max-excerpts N] [--no-snapshot] [--json] [-v]
analyze_sessions.py session ID <scope-flags>           (all time by default; finds any kind, ignores exclusions)
analyze_sessions.py events <scope-flags> <selectors> [--kind user|subagent|automated] [--event-since WHEN]
                           [--context N] [--limit N] [--json]
analyze_sessions.py rules --grep REGEX [--root DIR] [--json]
analyze_sessions.py actions add TEXT | list | done N [NOTE] | note N TEXT | applied N [WHERE] | withdraw N REASON
analyze_sessions.py brains add DIR | list
  <scope-flags>:   --days N (0 = all) | --since/--until YYYY-MM-DD (local, by last step)
                   --started-since YYYY-MM-DD[THH:MM] (local, by first step)
                   --workspace TEXT | --brain DIR (repeatable) | --exclude-session ID (repeatable)
                   --include-subagents | --include-cli | --include-automated
  <selectors>:     --tool REGEX | --arg KEY=REGEX (repeatable) | --command REGEX     base calls
                   --error REGEX | --output REGEX | --failed | --repeat               events among them
```

`events` needs at least one selector. `--event-since` takes the `--started-since` format and filters by event time.
`actions`, `brains` and `rules` take no scope flags.

## Outputs and state files

- `<scratch-dir>/digest.md`: Markdown evidence digest read in Step 4.
- `<scratch-dir>/summary.json`: structured metrics, `coverage` (left-out counts, `brains[]`, `warnings[]`), `roi`
  constants, `roles[]`, `cost` profile and levers, per-session records, and aggregated review cards.
- `~/.gemini/improve-agy/cards/<conv_id>.json`: cached review cards keyed by transcript mtime, size and packet
  version.
- `~/.gemini/improve-agy/snapshots/<timestamp>-d<days>-<scope key>.json`: baselines for section 9 deltas, one chain
  per scope (brain set, `--workspace`, `--include-subagents`, `--include-automated`). Runs with `--since`, `--until`
  or `--started-since` write none. Files without a scope key date from before 0.6.0 and are not compared.
- `~/.gemini/improve-agy/actions.md`: follow-up ledger shown in digest section 10. `- [ ]` open, `- [x]` done,
  `- [-]` withdrawn; `note`, `applied` and `withdrawn` suffixes carry their dates.
- `~/.gemini/improve-agy/brains.txt`: brains registered with `brains add`, one absolute path per line.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Operation not permitted` or empty brain listing | Command ran sandboxed; rerun with `BypassSandbox` |
| Coverage shows 0 sessions | Try `--days 0`; confirm default brain directories exist ([signals.md](signals.md#source-data)) or pass `--brain` |
| `Coverage warning: … not scanned, N transcripts changed in this window` | Recent work sits in a brain this pass skipped. Run it as a separate pass with the flag the warning names, plus `--include-automated` for CLI and agmod brains |
| `Coverage warning: … scanned, no sessions in this window` | The brain you named is empty for this window; widen `--days` or check the path |
| A session is missing from the digest | `session <id>` finds it whatever its kind. The header's "Left out" sentence and `sessions[].original_kind` show whether it was automated or excluded |
| Unfinished rate looks high on a CLI or agmod pass | Read `sessions[].outcome`. `completed (finish tool)` counts as finished; `ended on a harness nudge` means the agent stopped calling tools and never answered the nudge |
| `events` prints `0 events` | Run the base selectors alone to check the denominator; automated sessions need `--kind automated`; long arguments and outputs are cut in compact transcripts, so `--arg` and `--output` can miss |
| `label` exits 1 with "agy not found on PATH" | Desktop app or IDE without the CLI; follow the `agy` absent path in `SKILL.md` Step 3 (`packets`, `run_workflow` with `scripts/label_workflow.py`, `ingest`, `report`) |
| `label` reports "another labelling run … is active" | A prior run is active or crashed leaving `~/.gemini/improve-agy/label.lock`; wait, or remove the lock once `ps` shows no `agy --print`, then rerun from `label` |
| `label` takes far longer than ≈ 160 s per card | Check `ps` for a second labelling run or a slower `--model` |
| `label` exits 1 ("agy does not accept --model …" or "no card produced") | Run `agy models`, then rerun from `label` with `--model <id>` |
| `label` reports "no JSON card … denied tool calls" | The model tried to open a path from the packet; the runner retries once with a no-tools reminder. For persistent failures rerun `label` (it skips finished cards) |
| `ingest` rejects cards ("missing task", foreign type) | The runner saved a wrapper or the model invented a type; rerun `label --force` for those ids |
| Section 8 says "No review cards yet" | Step 3 was skipped or `ingest` was not run; cards live in `~/.gemini/improve-agy/cards/` |
| Section 8 counts every card as stale after an upgrade | The packet version changed; each labelling pass relabels up to `--max-label` sessions |
| Correction table full of quoted errors | Keep score ≥ 3 items plus clear score-2 corrections; list discards under "Also noticed" |
| "No earlier snapshot (schema 2) for scope …" | First run for this scope; deltas appear on the next run with the same brains and flags |
| "Snapshot skipped" | The run used `--since`, `--until`, `--started-since` or `--no-snapshot`; rerun with `--days` for deltas |
| `uv` missing | Run with `python3 <skill-dir>/scripts/…` |
