#!/bin/bash
set -eu
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$HOME/Library/Application Support/AnpashStories" || exit 1
exec ./venv/bin/python -B video_studio.py
