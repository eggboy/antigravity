#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "$PLUGIN_DIR/../../skills/improve-agy" && pwd)"
DEST="$PLUGIN_DIR/skills/improve-agy"

mkdir -p "$DEST/references" "$DEST/scripts"

rsync -a "$SRC/SKILL.md" "$DEST/SKILL.md"

EXCLUDES=(
  --exclude '__pycache__/'
  --exclude '*.pyc'
  --exclude '.DS_Store'
  --exclude 'DESIGN-*.md'
  --exclude 'tests/'
)

rsync -a --delete "${EXCLUDES[@]}" "$SRC/references/" "$DEST/references/"
rsync -a --delete "${EXCLUDES[@]}" "$SRC/scripts/" "$DEST/scripts/"
