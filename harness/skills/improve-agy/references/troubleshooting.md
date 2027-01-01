# CLI reference and troubleshooting

Load this file when a script command fails, returns zero sessions, or needs flags beyond the core workflow. Both CLI
scripts are stdlib-only (Python ≥ 3.12); run `python3 <skill-dir>/scripts/…` if `uv` is unavailable, and pass `--help`
for full option descriptions.

## CLI summary

```text
review_cards.py packets <scope-flags> --out-dir DIR [--include-subagents] [--include-cli] [--max-label 60] [--force]
review_cards.py label --packets DIR --out DIR [--jobs 4] [--model gemini-flash-next] [--effort LEVEL] [--force]
review_cards.py ingest DIR [--index packets/index.json] [--model NAME] [--brain DIR]
review_cards.py status <scope-flags> [--include-subagents] [--include-cli]

analyze_sessions.py report <scope-flags> [common options] [--no-snapshot] [--json]
analyze_sessions.py session ID <scope-flags> [common options]        (all time by default)
analyze_sessions.py actions add TEXT | list | done N [NOTE]          (no scope flags or options)
  <scope-flags>:   --days N (0 = all) | --since/--until YYYY-MM-DD (UTC, by last step)
                   --workspace TEXT | --brain DIR (repeatable)
  common options:  --started-since YYYY-MM-DD[THH:MM] (local) | --include-subagents | --include-cli
                   --out-dir DIR | --max-excerpts N | -v
```

`--started-since` applies to `analyze_sessions.py` only; `review_cards.py` accepts `<scope-flags>`,
`--include-subagents`, and `--include-cli`.

## Outputs and state files

- `<scratch-dir>/digest.md`: Markdown evidence digest read in Step 4.
- `<scratch-dir>/summary.json`: structured metrics, `roi` constants, `cost` profile and levers, per-session records,
  and aggregated review cards.
- `~/.gemini/improve-agy/cards/<conv_id>.json`: cached review cards keyed by transcript mtime and size.
- `~/.gemini/improve-agy/snapshots/<timestamp>-d<days>.json`: baselines for section 9 deltas. Filtered runs
  (`--workspace`, `--since`/`--until`, `--started-since`, `--include-subagents`, `--include-cli`, `--brain`) skip
  snapshots so baselines stay comparable.
- `~/.gemini/improve-agy/actions.md`: follow-up ledger shown in digest section 10.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Operation not permitted` or empty brain listing | Command ran sandboxed; rerun with `BypassSandbox` |
| Coverage shows 0 sessions | Try `--days 0`; confirm default brain directories exist ([signals.md](signals.md#source-data)) or pass `--brain` |
| `label` exits 1 with "agy not found on PATH" | Desktop app or IDE without the CLI; follow the `agy` absent path in `SKILL.md` Step 3 (`packets`, `run_workflow` with `scripts/label_workflow.py`, `ingest`, `report`) |
| `label` reports "another labelling run … is active" | A prior run is active or crashed leaving `~/.gemini/improve-agy/label.lock`; wait, or remove the lock once `ps` shows no `agy --print`, then rerun from `label` |
| `label` takes far longer than ≈ 160 s per card | Check `ps` for a second labelling run or a slower `--model` |
| `label` exits 1 ("agy does not accept --model …" or "no card produced") | Run `agy models`, then rerun from `label` with `--model <id>` |
| `label` reports "no JSON card … denied tool calls" | The model tried to open a path from the packet; the runner retries once with a no-tools reminder. For persistent failures rerun `label` (it skips finished cards) |
| `ingest` rejects cards ("missing task", foreign type) | The runner saved a wrapper or the model invented a type; rerun `label --force` for those ids |
| Section 8 says "No review cards yet" | Step 3 was skipped or `ingest` was not run; cards live in `~/.gemini/improve-agy/cards/` |
| Correction table full of quoted errors | Keep score ≥ 3 items plus clear score-2 corrections; list discards under "Also noticed" |
| "Since last run" empty or "Snapshot skipped" | First snapshot for this window length, or a filtered run; rerun unfiltered for deltas |
| `uv` missing | Run with `python3 <skill-dir>/scripts/…` |
