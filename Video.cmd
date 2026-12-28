@echo off
cd /d "%LOCALAPPDATA%\AnpashStories" || exit /b 1
start "" "venv\Scripts\pythonw.exe" -B video_studio.py
