# statusline

A custom status line for the Antigravity CLI (`agy`). The CLI pipes its session state to `statusline.sh` as JSON, and the script prints the agent state, model quota, context usage, running work, and the current directory.

![Antigravity Statusline](images/agy.png)

## Requirements

- Antigravity CLI. This guide was checked against version 1.5.24. Run `agy --version` to see yours.
- `bash` and `jq` on your `PATH`.

## Set up with /statusline

1. Put `statusline.sh` in a directory you plan to keep, then make it executable:

   ```bash
   chmod +x /absolute/path/to/statusline.sh
   ```

2. Start an interactive session:

   ```bash
   agy
   ```

3. At the prompt, pass the absolute path of the script to `/statusline`:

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

## Troubleshooting

- **The line shows `● READY`, no model name, and does not change.** `jq` is missing or could not parse the payload, so the script printed its defaults. Run the test command from step 2.
- **Nothing changes after `/statusline <command>`.** Run `/statusline on`, then confirm the path is absolute and the script is executable.
- **A model shows no quota or tokens.** Set `DEBUG="on"` near the top of the script, or export `STATUSLINE_DEBUG=on` before you start `agy`. The script then saves each payload to `/tmp/agy-statusline/latest.json` and `/tmp/agy-statusline/<model>.json`. To use another directory, set `STATUSLINE_DEBUG_DIR`. Compare `model.display_name` with the quota table in the script.
- **Token counts are missing.** They are off by default. Set `SHOW_TOKENS="on"`, or export `STATUSLINE_SHOW_TOKENS=on`.
- **The branch is missing.** The script hides branch names that contain your `$USER` name or the word `host`.
