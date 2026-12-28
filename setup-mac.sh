#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[[ "$(uname -s)" == Darwin ]] || { echo "Для Windows используй setup.ps1"; exit 1; }
case "${1:-}" in
  ""|--skip-speech) ;;
  *) echo "bash setup-mac.sh [--skip-speech]"; exit 2 ;;
esac
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
command -v brew >/dev/null || { echo "Сначала установи Homebrew с https://brew.sh/"; exit 1; }
base="$HOME/Library/Application Support/AnpashStories"
brew install python@3.13 python-tk@3.13 ffmpeg-full
if [[ ! -f /Applications/VLC.app/Contents/MacOS/lib/libvlc.dylib ]]; then
    brew install --cask vlc
fi
export PATH="$(brew --prefix ffmpeg-full)/bin:$PATH"
py="$(brew --prefix python@3.13)/bin/python3.13"
"$py" -c 'import tkinter'
mkdir -p "$base"
if [[ ! -x "$base/venv/bin/python" ]]; then "$py" -m venv "$base/venv"; fi
venv="$base/venv/bin/python"
"$venv" -m pip install --only-binary=:all: -r requirements-mac.txt
if [[ "${1:-}" != --skip-speech ]]; then
    brew install whisper.cpp
    command -v whisper-cli >/dev/null
    model="$base/model.bin"
    sha=394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2
    if [[ ! -f "$model" ]]; then
        part="$(mktemp "$base/model.partial.XXXXXXXX")"
        curl --fail --location --retry 2 -o "$part" 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin'
        echo "$sha  $part" | shasum -a 256 -c -
        mv -n "$part" "$model"
    fi
    echo "$sha  $model" | shasum -a 256 -c -
fi
"$venv" -B scripts/test-stories.py
"$venv" -B scripts/test-video-studio.py
"$venv" -B scripts/test-drone-motion.py
backup="$base/backup-$(date +%Y%m%d-%H%M%S)-$$"
for f in scripts/{stories,story_video,video_studio,video_timeline,drone_motion}.py docs/{stories,video-studio}.md Start.command Video.command Руководство.html; do
    if [[ -f "$base/${f##*/}" ]]; then
        mkdir -p "$backup"
        cp "$base/${f##*/}" "$backup/"
    fi
    cp "$f" "$base/"
done
chmod u+x "$base/Start.command" "$base/Video.command"
echo "Готово. Запусти bash Video.command или bash Start.command"
