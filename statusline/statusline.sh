#!/bin/bash
set -euo pipefail

# Settings
# Token counts beside the context percentage: on or off.
# Override per run with the STATUSLINE_SHOW_TOKENS environment variable.
SHOW_TOKENS="${STATUSLINE_SHOW_TOKENS:-off}"
# Payload capture for troubleshooting: on or off.
# Override per run with the STATUSLINE_DEBUG environment variable.
# Each payload is written to latest.json and <model>.json in DEBUG_DIR.
DEBUG="${STATUSLINE_DEBUG:-off}"
DEBUG_DIR="${STATUSLINE_DEBUG_DIR:-/tmp/agy-statusline}"

# Read JSON payload from stdin
DATA="$(cat)"

case "$DEBUG" in
  [Oo][Ff][Ff]|0|[Ff][Aa][Ll][Ss][Ee]|[Nn][Oo]) ;;
  *)
    {
      mkdir -p "$DEBUG_DIR"
      DEBUG_MODEL="$(printf '%s' "$DATA" | jq -r '.model?.id // .model?.display_name // "unknown"' 2>/dev/null || echo unknown)"
      DEBUG_MODEL="$(printf '%s' "$DEBUG_MODEL" | tr -c 'A-Za-z0-9._-' '_')"
      printf '%s\n' "$DATA" > "$DEBUG_DIR/latest.json"
      printf '%s\n' "$DATA" > "$DEBUG_DIR/${DEBUG_MODEL:-unknown}.json"
    } 2>/dev/null || true
    ;;
esac

# Extract fields using jq with optional chaining and @sh escaping for safety
eval "$(echo "$DATA" | jq -r '
  (if (.model?.id? // null | type) == "string" then .model.id else "" end) as $model_id |
  (if (.model?.display_name? // null | type) == "string" and (.model.display_name | length) > 0 then .model.display_name else $model_id end) as $model_name |
  ($model_name | ascii_downcase | gsub("[-_]"; " ")) as $model_lower |
  (if (.quota? // null | type) == "object" then .quota else {} end) as $quota |
  # Mirrors the groups in agy -p "/usage" --output-format json; needs an edit when model names change.
  [
    ["claude", "3p-wtu-daily"],
    ["gpt", "3p-wtu-daily"],
    ["gemini 4 neon", "gemini-google-teamfood-wtu-v2"],
    ["gemini neon next", "gemini-google-teamfood-wtu-v2"],
    ["gemini neon", "gemini-google-teamfood-wtu-v2"],
    ["gemini helium", "gemini-google-teamfood-wtu-v2"],
    ["gemini 4 hydrogen", "gemini-google-teamfood-wtu-v2"],
    ["gemini 3.5 flash lite", "gemini-2.5-flash-lite"],
    ["gemini flash next", "gemini-flash-next"],
    ["gemini pro next", "gemini-next-v2"],
    ["gemini pro orchestrator", "gemini-next-v2"],
    ["claude", "3p-5h"],
    ["claude", "3p-weekly"],
    ["gpt", "3p-5h"],
    ["gpt", "3p-weekly"],
    ["orchestrator (claude", "3p-5h"],
    ["orchestrator (claude", "3p-weekly"],
    ["orchestrator (opus", "3p-5h"],
    ["orchestrator (opus", "3p-weekly"],
    ["orchestrator (sonnet", "3p-5h"],
    ["orchestrator (sonnet", "3p-weekly"],
    ["gemini 4 neon", "gemini-5h"],
    ["gemini 4 neon", "gemini-weekly"],
    ["gemini neon next", "gemini-5h"],
    ["gemini neon next", "gemini-weekly"],
    ["gemini helium", "gemini-5h"],
    ["gemini helium", "gemini-weekly"],
    ["gemini 4 carbon", "gemini-5h"],
    ["gemini 4 carbon", "gemini-weekly"],
    ["gemini 4 hydrogen", "gemini-5h"],
    ["gemini 4 hydrogen", "gemini-weekly"],
    ["gemini 4 argon", "gemini-5h"],
    ["gemini 4 argon", "gemini-weekly"],
    ["gemini 3.8 flash", "gemini-5h"],
    ["gemini 3.8 flash", "gemini-weekly"],
    ["gemini 3.7 flash", "gemini-5h"],
    ["gemini 3.7 flash", "gemini-weekly"],
    ["gemini 3.6 flash", "gemini-5h"],
    ["gemini 3.6 flash", "gemini-weekly"],
    ["gemini 3.1 pro", "gemini-5h"],
    ["gemini 3.1 pro", "gemini-weekly"],
    ["gemini pro orchestrator", "gemini-5h"],
    ["gemini pro orchestrator", "gemini-weekly"],
    ["orchestrator", "gemini-5h"],
    ["orchestrator", "gemini-weekly"],
    # Family fallbacks: picker labels drop or change the version ("Gemini Neon (XHigh)").
    ["gemini", "gemini-5h"],
    ["gemini", "gemini-weekly"]
  ] as $quota_table |
  ([$quota_table[] | . as $entry | select($model_lower | startswith($entry[0])) | $entry[1]]) as $table_buckets |
  ([$table_buckets[] | . as $bucket | select(($quota | has($bucket)) and $quota[$bucket] != null and ($quota[$bucket]?.disabled? != true)) | $quota[$bucket]] | .[0]) as $table_quota |
  (if $model_id != "" and ($quota | has($model_id)) and $quota[$model_id] != null then
    $quota[$model_id]
   elif ($table_buckets | length) > 0 then
    $table_quota
   elif $model_name != "" and ($quota | length) == 1 then
    ($quota | to_entries[0].value)
   else
    null
   end) as $final_quota |
  @sh "STATE=\(.agent_state // "idle")
CWD=\(.workspace?.current_dir // .cwd // "")
USED_PCT=\(.context_window?.used_percentage // 0)
IN_TOKENS=\(if (.context_window?.total_input_tokens? // null | type) == "number" then (.context_window.total_input_tokens | floor) else "" end)
OUT_TOKENS=\(if (.context_window?.total_output_tokens? // null | type) == "number" then (.context_window.total_output_tokens | floor) else "" end)
VCS_BRANCH=\(.vcs?.branch // "")
VCS_CLIENT=\(.vcs?.client // "")
VCS_DIRTY=\(.vcs?.dirty // false)
MODEL_NAME=\(.model?.display_name // "")
MODEL_ID=\(.model?.id // "")
CYCLE_MODE=\(.cycle_mode // "")
QUOTA_PCT=\(if ($final_quota?.remaining_fraction? // null | type) == "number" then ($final_quota.remaining_fraction * 100 | round) else "" end)
QUOTA_AMT=\($final_quota?.remaining_amount // "")
QUOTA_RESET=\($final_quota?.reset_in_seconds // "")
ARTIFACTS_COUNT=\(if (.artifact_count? // null | type) == "number" then (.artifact_count | floor) else "" end)
COLS=\(.terminal_width // 80)"
' 2>/dev/null || echo "STATE='idle' CWD='' USED_PCT=0 IN_TOKENS='' OUT_TOKENS='' VCS_BRANCH='' VCS_CLIENT='' VCS_DIRTY=false MODEL_NAME='' MODEL_ID='' CYCLE_MODE='' QUOTA_PCT='' QUOTA_AMT='' QUOTA_RESET='' ARTIFACTS_COUNT='' COLS=80")"

USED_PCT_FMT="$(printf "%.2f" "$USED_PCT")"

# Format agent state with ANSI colors
case "$STATE" in
  idle)           STATE_FMT="\033[1;32m● Ready\033[0m" ;;
  thinking)       STATE_FMT="\033[1;33m🤔 Thinking\033[0m" ;;
  working)        STATE_FMT="\033[1;36m🔄 Working\033[0m" ;;
  tool_use)       STATE_FMT="\033[1;35m🛠  Tool Use\033[0m" ;;
  reviewing)      STATE_FMT="\033[1;35m👀 Reviewing\033[0m" ;;
  authenticating) STATE_FMT="\033[1;33m🔐 Authenticating\033[0m" ;;
  initializing)   STATE_FMT="\033[1;34m⏳ Initializing\033[0m" ;;
  error)          STATE_FMT="\033[1;31m❌ Error\033[0m" ;;
  *)
    STATE_LABEL="$(printf '%s' "$STATE" | tr '_' ' ' | awk '{for (i=1; i<=NF; i++) $i = toupper(substr($i,1,1)) tolower(substr($i,2)); print}')"
    STATE_FMT="\033[1;37m⏳  ${STATE_LABEL}\033[0m"
    ;;
esac

# Format Quota
QUOTA_FMT=""
if [[ -n "$QUOTA_PCT" && -n "$QUOTA_AMT" ]]; then
  QUOTA_FMT=" (${QUOTA_PCT}% / ${QUOTA_AMT} remaining)"
elif [[ -n "$QUOTA_PCT" ]]; then
  QUOTA_FMT=" (${QUOTA_PCT}%)"
elif [[ -n "$QUOTA_AMT" ]]; then
  QUOTA_FMT=" (${QUOTA_AMT} remaining)"
fi

if [[ -n "$QUOTA_RESET" && "$QUOTA_RESET" =~ ^[0-9]+$ && "$QUOTA_RESET" -gt 0 ]]; then
  if [[ "$QUOTA_RESET" -lt 120 ]]; then
    QUOTA_FMT="${QUOTA_FMT} [Reset ${QUOTA_RESET}s]"
  else
    QUOTA_RESET_MIN=$((QUOTA_RESET / 60))
    QUOTA_FMT="${QUOTA_FMT} [Reset ${QUOTA_RESET_MIN}m]"
  fi
fi

# Format Cycle Mode
MODE_FMT=""
if [[ -n "$CYCLE_MODE" ]]; then
  MODE_LOWER="$(printf '%s' "$CYCLE_MODE" | tr '[:upper:]' '[:lower:]')"
  case "$MODE_LOWER" in
    default) ;;
    accept-edits) MODE_FMT=" [\033[32mAccept-Edits\033[0m]" ;;
    auto)         MODE_FMT=" [\033[33mAuto\033[0m]" ;;
    plan)         MODE_FMT=" [\033[35mPlan\033[0m]" ;;
    best-of-n|bestn|best-n|bestofn|best_of_n) MODE_FMT=" [\033[35mBest-of-N\033[0m]" ;;
    *)
      MODE_LABEL="$(printf '%s' "$MODE_LOWER" | awk -F'-' -v OFS='-' '{for (i=1; i<=NF; i++) if (length($i) > 0) $i = toupper(substr($i,1,1)) substr($i,2); print}')"
      MODE_FMT=" [\033[33m${MODE_LABEL}\033[0m]"
      ;;
  esac
fi

# Format Workspace / Folder Directory & Branch details
CWD_DISPLAY="$CWD"
HOME_DIR="${HOME:-}"
HOME_DIR="${HOME_DIR%/}"
if [[ -n "$HOME_DIR" ]]; then
  if [[ "$CWD" == "$HOME_DIR" ]]; then
    CWD_DISPLAY="~"
  elif [[ "$CWD" == "$HOME_DIR"/* ]]; then
    CWD_DISPLAY="~${CWD#"$HOME_DIR"}"
  fi
fi

BRANCH_DISPLAY="${VCS_BRANCH:-$VCS_CLIENT}"

# Filter out internal tracking patterns
if [[ ( -n "${USER:-}" && "$BRANCH_DISPLAY" == *"${USER}"* ) || "$BRANCH_DISPLAY" == *host* ]]; then
  BRANCH_DISPLAY=""
fi

# Fall back to git when the payload omits branch/client info
if [[ -z "$BRANCH_DISPLAY" && -n "$CWD" && -d "$CWD" ]] && command -v git >/dev/null 2>&1; then
  BRANCH_DISPLAY="$(git -C "$CWD" symbolic-ref --short -q HEAD 2>/dev/null || true)"
  if [[ -z "$BRANCH_DISPLAY" ]]; then
    BRANCH_DISPLAY="$(git -C "$CWD" rev-parse --short HEAD 2>/dev/null || true)"
  fi
fi

if [[ "$VCS_DIRTY" == "true" && -n "$BRANCH_DISPLAY" ]]; then
  BRANCH_DISPLAY="${BRANCH_DISPLAY}*"
fi

DIR_FMT=""
if [[ -n "$CWD_DISPLAY" && -n "$BRANCH_DISPLAY" ]]; then
  DIR_FMT="\033[37m$CWD_DISPLAY\033[0m \033[37m[⎇ $BRANCH_DISPLAY]\033[0m"
elif [[ -n "$CWD_DISPLAY" ]]; then
  DIR_FMT="\033[37m$CWD_DISPLAY\033[0m"
fi

if [[ -n "$ARTIFACTS_COUNT" && "$ARTIFACTS_COUNT" =~ ^[0-9]+$ && "$ARTIFACTS_COUNT" -gt 0 ]]; then
  if [[ -n "$DIR_FMT" ]]; then
    DIR_FMT="${DIR_FMT} \033[32m+${ARTIFACTS_COUNT}\033[0m"
  else
    DIR_FMT="\033[32m+${ARTIFACTS_COUNT}\033[0m"
  fi
fi

# Format token count with compact k/M suffix using integer arithmetic
format_tokens() {
  local n=$((10#$1))
  local tenths whole frac unit
  if (( n < 1000 )); then
    printf '%d' "$n"
    return
  elif (( n < 999950 )); then
    tenths=$(( (n + 50) / 100 ))
    unit="k"
  else
    tenths=$(( (n + 50000) / 100000 ))
    unit="M"
  fi
  whole=$(( tenths / 10 ))
  frac=$(( tenths % 10 ))
  if (( frac == 0 )); then
    printf '%d%s' "$whole" "$unit"
  else
    printf '%d.%d%s' "$whole" "$frac" "$unit"
  fi
}

CTX_TEXT="📜 ${USED_PCT_FMT}%"
case "$SHOW_TOKENS" in
  [Oo][Ff][Ff]|0|[Ff][Aa][Ll][Ss][Ee]|[Nn][Oo]) ;;
  *)
    if [[ "$IN_TOKENS" =~ ^[0-9]+$ && "$OUT_TOKENS" =~ ^[0-9]+$ ]]; then
      CTX_TEXT="${CTX_TEXT} in: $(format_tokens "$IN_TOKENS"), out: $(format_tokens "$OUT_TOKENS")"
    fi
    ;;
esac
CTX_FMT="\033[33m${CTX_TEXT}\033[0m"

# Format and adapt display to current terminal width (COLS)
if [[ "${COLS:-80}" -ge 100 ]]; then
  # Wide screen: All-in-one unified single line layout
  if [[ -n "$DIR_FMT" ]]; then
    echo -e " $STATE_FMT$MODE_FMT \033[90m│\033[0m \033[35m$MODEL_NAME$QUOTA_FMT\033[0m \033[90m│\033[0m $CTX_FMT \033[90m│\033[0m $DIR_FMT"
  else
    echo -e " $STATE_FMT$MODE_FMT \033[90m│\033[0m \033[35m$MODEL_NAME$QUOTA_FMT\033[0m \033[90m│\033[0m $CTX_FMT"
  fi
else
  # Narrow screen: Multi-line responsive layout
  echo -e "\033[90m╭─\033[0m $STATE_FMT$MODE_FMT \033[90m│\033[0m \033[35m$MODEL_NAME$QUOTA_FMT\033[0m"
  echo -e "\033[90m╰─\033[0m $CTX_FMT"
  if [[ -n "$DIR_FMT" ]]; then
    echo -e " $DIR_FMT"
  fi
fi
