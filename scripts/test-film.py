"""Exercise the transferable workflow on generated media in a fresh directory."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import story_video as studio

ROOT = Path(__file__).resolve().parents[1]
SKILL = Path("skills/pashkevich-travel-film")
flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run(*args, expected=0, **kwargs):
    result = subprocess.run(args, creationflags=flags, **kwargs)
    assert result.returncode == expected, (args, result.returncode)


with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    py = sys.executable
    install = [py, "-B", ROOT / "install-skill.py"]
    env = dict(os.environ, CODEX_HOME=str(root / "Codex"))
    for _ in range(2):
        run(*install, env=env)
    cmd = [py, "-B", root / "Codex" / SKILL / "scripts/film.py"]
    original = root / "Камера 1" / "день"
    original.mkdir(parents=True)
    src = original / "видео #1.mp4"
    run(studio.FF, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=480x270:rate=30",
        "-f", "lavfi", "-i", "anullsrc", "-t", "2", "-c:v", "libx264", "-c:a", "aac", src)
    run(*cmd, "scan", original.parent, root / "scan.csv")
    with (root / "scan.csv").open(encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file, delimiter=";"))
    assert len(rows) == 1 and rows[0]["width"] == "480" and rows[0]["audio_streams"] == "1"
    plan = {"version": 1, "files": [str(src)], "size": "Черновик", "fps": 30, "rate": 48000,
            "cuts": [{"file": str(src), "in": 0, "out": 1550, "speed": 1, "volume": 1,
                      "crop": False, "title": "Проверка", "grade": "lama-b"}],
            "narrate": False, "voices": []}
    studio.save(root / "project.json", plan)
    run(*cmd, "render", root / "project.json")
    film = next(root.glob("*/assembly.mp4"))
    run(*cmd, "check", film, root / "check")
    report = json.loads((root / "check/check.json").read_text("utf8"))
    assert report["decoded"] and report["first_audio_ebur128"] and report["streams"][0]["width"] == 960
    if "--speech" in sys.argv:
        run(*cmd, "speech", film, root / "words", "--quiet")
        assert (root / "words/Реплики.txt").is_file()
    cue = dict(start=.1, end=1.3, title="Эпизод", text="Берег </script> & снег")
    cues = root / "cues.json"
    page = film.parent / "Репетиция.html"
    studio.save(cues, [cue])
    run(*cmd, "cards", cues, page, "--movie", film)
    result = page.read_text("utf8")
    assert result.count("</script>") == 1 and 'src="assembly.mp4"' in result
    assert "00:00:00.100" in result and cue["text"] in page.with_suffix(".txt").read_text("utf-8-sig")
    studio.save(cues, [cue, cue])
    run(*cmd, "cards", cues, root / "bad.html", expected=1, stderr=subprocess.DEVNULL)
    assert not (root / "bad.html").exists()
    studio.save(cues, [dict(cue, end=50)])
    run(*cmd, "cards", cues, page.with_name("long.html"), "--movie", film,
        expected=1, stderr=subprocess.DEVNULL)
    assert not page.with_name("long.html").exists()
    run(*cmd, "cards", cues, root / "text.html")
    assert "Для репетиции оставь MP4" not in (root / "text.html").read_text("utf8")
    print("Travel film skill OK")
