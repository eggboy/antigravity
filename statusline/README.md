# statusline

A custom status line for the Antigravity CLI (`agy`). The CLI pipes its session state to `statusline.sh` as JSON, and the script prints the agent state, model quota, context usage, running work, and the current directory.

On a terminal 100 columns or wider:

```text
 ⚙  WORKING [PLAN] │ Gemini Pro (High) (95%) [reset 236m] │ 🪟 10.42% │ Tasks: 2 │ Subagents: 1 (swe) │ Artifacts: 1 │ 📁 demo > main*
```

On a narrower terminal:

```text
╭─ ⚙  WORKING [PLAN] │ Gemini Pro (High) (95%) [reset 236m]
╰─ 🪟 10.42% │ Tasks: 2 │ Subagents: 1 (swe) │ Artifacts: 1
 📁 demo > main*
```

## Requirements

- Antigravity CLI. This guide was checked against version 1.5.24. Run `agy --version` to see yours.
- `bash` and `jq` on your `PATH`.

## Set up with /statusline

1. Put `statusline.sh` in a directory you plan to keep, then make it executable:

   ```bash
   chmod +x /absolute/path/to/statusline.sh
   ```

2. Test the script before you connect it to the CLI:

   ```bash
   echo '{"agent_state":"working","terminal_width":120,"model":{"id":"gemini-pro","display_name":"Gemini Pro"},"context_window":{"used_percentage":10.4},"quota":{"gemini-pro":{"remaining_fraction":0.95,"reset_in_seconds":14200}},"workspace":{"current_dir":"/tmp/demo"},"vcs":{"branch":"main","dirty":true}}' | /absolute/path/to/statusline.sh
   ```

   Expected output:

   ```text
    ⚙  WORKING │ Gemini Pro (95%) [reset 236m] │ 🪟 10.40% │ Tasks: 0 │ Subagents: 0 │ Artifacts: 0 │ 📁 demo > main*
   ```

3. Start an interactive session:

   ```bash
   agy
   ```

4. At the prompt, pass the absolute path of the script to `/statusline`:

   ```text
   /statusline /absolute/path/to/statusline.sh
   ```

The CLI replaces its built-in status line with the script output. It saves the command in `~/.gemini/antigravity-cli/settings.json`, so later sessions use the script too.

## Control it from the prompt

| Command                 | Effect                                                                               |
| ----------------------- | ------------------------------------------------------------------------------------ |
| `/statusline <command>` | Use `<command>` as the status line.                                                  |
| `/statusline`           | Switch the custom status line on or off.                                             |
| `/statusline on`        | Switch it on. `enable` does the same.                                                |
| `/statusline off`       | Show the built-in status line and keep the saved command. `disable` does the same.   |
| `/statusline delete`    | Remove the saved command. `reset` does the same.                                     |
| `/statusline help`      | Show usage.                                                                          |

`/statusline` works in interactive sessions only. Print mode (`agy -p`) rejects the command and does not run status line scripts.

## Edit settings.json instead

`/statusline` writes a `statusLine` object to `~/.gemini/antigravity-cli/settings.json`. You can write the same object by hand:

```json
{
  "statusLine": {
    "type": "command",
    "command": "/absolute/path/to/statusline.sh"
  }
}
```

Add `"stack_with_default": true` to show the built-in status line and this one together.

## What the status line shows

| Segment         | Payload fields                        | Notes                                                                   |
| --------------- | ------------------------------------- | ----------------------------------------------------------------------- |
| State           | `agent_state`                         | `idle` shows as READY.                                                  |
| Mode            | `cycle_mode`                          | Hidden when the mode is `default`.                                      |
| Model and quota | `model`, `quota`                      | Remaining percent, remaining amount, and time until the quota resets.   |
| Context         | `context_window.used_percentage`      | Share of the context window in use.                                     |
| Tasks           | `task_count`                          | Background tasks.                                                       |
| Subagents       | `subagents`                           | Count and names of subagents with status `running`.                     |
| Artifacts       | `artifact_count`                      | Artifacts in the conversation.                                          |
| Directory       | `workspace.current_dir`, `vcs`        | Folder name and branch. `*` marks uncommitted changes.                  |

The script picks the quota bucket whose name matches the model ID. Without a match it uses `gemini-pro`, then the first bucket that starts with `gemini-`.

## Troubleshooting

- **The line shows `● READY`, no model name, and does not change.** `jq` is missing or could not parse the payload, so the script printed its defaults. Run the test command from step 2.
- **Nothing changes after `/statusline <command>`.** Run `/statusline on`, then confirm the path is absolute and the script is executable.
- **The branch is missing.** The script hides branch names that contain your `$USER` name or the word `host`.
