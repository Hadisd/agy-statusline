#!/usr/bin/env bash
# ============================================================================
# Antigravity CLI Awesome Statusline - MEDIUM (3-Line)
# ============================================================================
DIR="$(cd "$(dirname "$0")" && pwd)"
exec python3 -I "$DIR/statusline_engine.py" --size medium "$@"
