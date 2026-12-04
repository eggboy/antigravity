#!/bin/bash
set -euo pipefail

# Read JSON payload from stdin
DATA="$(cat)"

# Extract fields using jq with optional chaining and @sh escaping for safety
eval "$(echo "$DATA" | jq -r '
  .model?.id as $model_id |
  (if $model_id != null and $model_id != "" then
    ($model_id | split("-")) as $model_parts |
    (.quota // {} | to_entries | map(.key as $key | ($key | split("-")) as $key_parts | select(($key_parts - $model_parts) | length == 0)) | .[0]?.value)
   else null end) as $matched_quota |
  (if $matched_quota != null then $matched_quota
   elif .quota?["gemini-pro"] != null then .quota["gemini-pro"]
   else (.quota // {} | to_entries | map(select(.key | startswith("gemini-"))) | .[0]?.value)
   end) as $final_quota |
  @sh "STATE=\(.agent_state // "idle")
CWD=\(.workspace?.current_dir // .cwd // "")
USED_PCT=\(.context_window?.used_percentage // 0)
VCS_BRANCH=\(.vcs?.branch // "")
VCS_CLIENT=\(.vcs?.client // "")
VCS_DIRTY=\(.vcs?.dirty // false)
TASKS_COUNT=\(.task_count // 0)
SUBAGENTS_COUNT=\(.subagents // [] | map(select(.status == "running")) | length)
SUBAGENTS_NAMES=\(.subagents // [] | map(select(.status == "running")) | map(.name) | join(", "))
ARTIFACTS_COUNT=\(.artifact_count // 0)
MODEL_NAME=\(.model?.display_name // "")
MODEL_ID=\(.model?.id // "")
CYCLE_MODE=\(.cycle_mode // "")
QUOTA_PCT=\(if $final_quota?.remaining_fraction != null then ($final_quota.remaining_fraction * 100 | floor) else "" end)
QUOTA_AMT=\($final_quota?.remaining_amount // "")
QUOTA_RESET=\($final_quota?.reset_in_seconds // "")
COLS=\(.terminal_width // 80)"
' 2>/dev/null || echo "STATE='idle' CWD='' USED_PCT=0 VCS_BRANCH='' VCS_CLIENT='' VCS_DIRTY=false TASKS_COUNT=0 SUBAGENTS_COUNT=0 SUBAGENTS_NAMES='' ARTIFACTS_COUNT=0 MODEL_NAME='' MODEL_ID='' CYCLE_MODE='' QUOTA_PCT='' QUOTA_AMT='' QUOTA_RESET='' COLS=80")"

USED_PCT_FMT="$(printf "%.2f" "$USED_PCT")"

# Format agent state with ANSI colors
case "$STATE" in
  idle)           STATE_FMT="\033[1;32m● READY\033[0m" ;;
  thinking)       STATE_FMT="\033[1;33m◆ THINKING\033[0m" ;;
  working)        STATE_FMT="\033[1;36m⚙  WORKING\033[0m" ;;
  tool_use)       STATE_FMT="\033[1;35m🛠  TOOL USE\033[0m" ;;
  reviewing)      STATE_FMT="\033[1;35m👀  REVIEWING\033[0m" ;;
  authenticating) STATE_FMT="\033[1;33m🔐  AUTHENTICATING\033[0m" ;;
  initializing)   STATE_FMT="\033[1;34m⏳  INITIALIZING\033[0m" ;;
  error)          STATE_FMT="\033[1;31m❌  ERROR\033[0m" ;;
  *)              STATE_FMT="\033[1;37m⏳  ${STATE}\033[0m" ;;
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
    QUOTA_FMT="${QUOTA_FMT} [reset ${QUOTA_RESET}s]"
  else
    QUOTA_RESET_MIN=$((QUOTA_RESET / 60))
    QUOTA_FMT="${QUOTA_FMT} [reset ${QUOTA_RESET_MIN}m]"
  fi
fi

# Format Cycle Mode
MODE_FMT=""
if [[ -n "$CYCLE_MODE" && "$CYCLE_MODE" != "default" ]]; then
  # Uppercase the mode for display
  MODE_UPPER="$(echo "$CYCLE_MODE" | tr '[:lower:]' '[:upper:]')"
  MODE_FMT=" [\033[1;33m${MODE_UPPER}\033[0m]"
fi

# Format Workspace / Folder Directory & Branch details
CWD_BASE="${CWD##*/}"
BRANCH_DISPLAY="${VCS_BRANCH:-$VCS_CLIENT}"

# Filter out internal tracking patterns
if [[ ( -n "${USER:-}" && "$BRANCH_DISPLAY" == *"${USER}"* ) || "$BRANCH_DISPLAY" == *host* ]]; then
  BRANCH_DISPLAY=""
fi

if [[ "$VCS_DIRTY" == "true" && -n "$BRANCH_DISPLAY" ]]; then
  BRANCH_DISPLAY="${BRANCH_DISPLAY}*"
fi

DIR_FMT=""
if [[ -n "$CWD_BASE" && -n "$BRANCH_DISPLAY" ]]; then
  DIR_FMT="📁 \033[36m$CWD_BASE\033[0m \033[90m>\033[0m \033[34m$BRANCH_DISPLAY\033[0m"
elif [[ -n "$CWD_BASE" ]]; then
  DIR_FMT="📁 \033[36m$CWD_BASE\033[0m"
fi

# Format Subagents
SUBAGENTS_FMT="Subagents: \033[36m$SUBAGENTS_COUNT\033[0m"
if [[ "$SUBAGENTS_COUNT" -gt 0 && -n "$SUBAGENTS_NAMES" ]]; then
  SUBAGENTS_FMT="Subagents: \033[36m$SUBAGENTS_COUNT ($SUBAGENTS_NAMES)\033[0m"
fi

# Format and adapt display to current terminal width (COLS)
if [[ "${COLS:-80}" -ge 100 ]]; then
  # Wide screen: All-in-one unified single line layout
  if [[ -n "$DIR_FMT" ]]; then
    echo -e " $STATE_FMT$MODE_FMT \033[90m│\033[0m \033[35m$MODEL_NAME$QUOTA_FMT\033[0m \033[90m│\033[0m \033[33m🪟 ${USED_PCT_FMT}%\033[0m \033[90m│\033[0m Tasks: \033[36m$TASKS_COUNT\033[0m \033[90m│\033[0m ${SUBAGENTS_FMT} \033[90m│\033[0m Artifacts: \033[35m$ARTIFACTS_COUNT\033[0m \033[90m│\033[0m $DIR_FMT"
  else
    echo -e " $STATE_FMT$MODE_FMT \033[90m│\033[0m \033[35m$MODEL_NAME$QUOTA_FMT\033[0m \033[90m│\033[0m \033[33m🪟 ${USED_PCT_FMT}%\033[0m \033[90m│\033[0m Tasks: \033[36m$TASKS_COUNT\033[0m \033[90m│\033[0m ${SUBAGENTS_FMT} \033[90m│\033[0m Artifacts: \033[35m$ARTIFACTS_COUNT\033[0m"
  fi
else
  # Narrow screen: Multi-line responsive layout
  echo -e "\033[90m╭─\033[0m $STATE_FMT$MODE_FMT \033[90m│\033[0m \033[35m$MODEL_NAME$QUOTA_FMT\033[0m"
  echo -e "\033[90m╰─\033[0m \033[33m🪟 ${USED_PCT_FMT}%\033[0m \033[90m│\033[0m Tasks: \033[36m$TASKS_COUNT\033[0m \033[90m│\033[0m ${SUBAGENTS_FMT} \033[90m│\033[0m Artifacts: \033[35m$ARTIFACTS_COUNT\033[0m"
  if [[ -n "$DIR_FMT" ]]; then
    echo -e " $DIR_FMT"
  fi
fi
