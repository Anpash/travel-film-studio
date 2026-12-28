"""Local helpers for travel films. Python 3.10+ and local executables."""
import argparse
import csv
import html
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote

MAC = sys.platform == "darwin"
HOME = (Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else
        Path.home() / "Library/Application Support") / "AnpashStories"
VIDEO = set(".mp4 .m4v .mkv .mov .avi .webm .mts .m2ts .mpg .mpeg .wmv .3gp .vob .ts .mod .m2v .flv .dv .mxf .insv .lrv".split())
AUDIO = set(".wav .mp3 .aac .flac .m4a .aif .aiff .ogg .opus .wma".split())
PHOTO = set(".jpg .jpeg .heic .heif .png .webp .tif .tiff .dng .cr2 .cr3 .arw .nef".split())


def tool(name):
    if os.name == "nt":
        candidates = {"ffmpeg": list(HOME.glob("venv/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg*.exe")),
                      "ffprobe": [HOME / "video-tools/node_modules/@ffprobe-installer/win32-x64/ffprobe.exe"],
                      "whisper-cli": [HOME / "engine/Release/whisper-cli.exe"]}[name]
    elif MAC:
        candidates = [Path(p) / folder / name for p in ("/opt/homebrew", "/usr/local")
                      for folder in ("opt/ffmpeg-full/bin", "bin")]
    else:
        candidates = []
    for path in candidates:
        if path.is_file():
            return str(path)
    if found := shutil.which(name):
        return found
    raise FileNotFoundError(f"Не найден {name}. Проверь установку или PATH.")


def probe(path):
    command = [tool("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", path]
    return json.loads(subprocess.check_output(command, timeout=90))


def safe_field(value):
    return "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value


def inventory(args):
    tool("ffprobe")
    base = args.source.resolve(strict=True)
    if not base.is_dir() or args.output.resolve().is_relative_to(base):
        raise ValueError("Нужна папка оригиналов и новая таблица вне неё.")
    keys = "id path type bytes date duration width height fps rotation transfer range audio_streams status".split()
    with args.output.open("x", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, keys, delimiter=";")
        writer.writeheader()
        for i, path in enumerate(sorted(p for p in base.rglob("*") if p.is_file()), 1):
            ext = path.suffix.lower()
            row = dict(id=i, path=str(path), type="other", status="Проверить формат")
            if ext in VIDEO | AUDIO | PHOTO:
                row["type"] = "photo" if ext in PHOTO else ("audio" if ext in AUDIO else "video")
                try:
                    row["bytes"] = path.stat().st_size
                    data = probe(path)
                    fmt, streams = data["format"], data["streams"]
                    v = next((s for s in streams if s["codec_type"] == "video"
                              and not s.get("disposition", {}).get("attached_pic")), {})
                    audio = [str(s["index"]) for s in streams if s["codec_type"] == "audio"]
                    row.update(date=fmt.get("tags", {}).get("creation_time") or v.get("tags", {}).get("creation_time"),
                               duration=fmt.get("duration") or v.get("duration"), width=v.get("width"),
                               height=v.get("height"), fps=v.get("avg_frame_rate"),
                               rotation=next((x["rotation"] for x in v.get("side_data_list", []) if "rotation" in x),
                                             v.get("tags", {}).get("rotate", 0)),
                               transfer=v.get("color_transfer"), range=v.get("color_range"),
                               audio_streams=",".join(audio),
                               status="Метаданные" if v or audio else "Проверить потоки")
                except (OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
                    row["status"] = f"Проверить вручную ({type(err).__name__})"
            writer.writerow({k: safe_field(v) for k, v in row.items()})
    print(args.output)


def stamp(seconds):
    m, ms = divmod(round(seconds * 1000), 60000)
    return f"{m // 60:02}:{m % 60:02}:{ms // 1000:02}.{ms % 1000:03}"


def cards(args):
    cues = json.loads(args.cues.read_text("utf-8-sig"))
    if not isinstance(cues, list) or not cues:
        raise ValueError("Нужен непустой список фрагментов.")
    attr = ""
    if args.movie:
        movie = args.movie.resolve(strict=True)
        if not movie.is_file() or movie.parent != args.output.resolve().parent or movie.suffix.lower() != ".mp4":
            raise ValueError("Страница и MP4 должны лежать рядом.")
        attr = 'src="' + html.escape(quote(movie.name)) + '"'
    data, lines, cursor = [], [], 0
    for i, cue in enumerate(cues, 1):
        a, b = float(cue["start"]), float(cue["end"])
        title, text = cue["title"].strip(), cue["text"].strip()
        if not (math.isfinite(b) and cursor <= a < b and b - a >= .001 and title and text):
            raise ValueError(f"Проверь окно {i} и порядок реплик.")
        cursor = b
        data.append(dict(i=f"{i:02}", title=title, text=text, begin=stamp(a), end=stamp(b),
                         length=round(b - a, 3)))
        lines.append(f"{i:02}   {title}    {stamp(a)} – {stamp(b)}\n{text}\n")
    if args.movie:
        try:
            metadata = probe(movie)
        except FileNotFoundError:
            print("Нет FFprobe. Сверьте последнее окно с концом видео вручную.", file=sys.stderr)
        else:
            video = next((s for s in metadata["streams"] if s["codec_type"] == "video"
                          and not s.get("disposition", {}).get("attached_pic")), None)
            if not video:
                raise ValueError("MP4 не содержит видеоряда.")
            duration = float(video.get("duration") or metadata["format"]["duration"])
            if cursor > duration + .001:
                raise ValueError(f"Последнее окно {stamp(cursor)} выходит за конец видео {stamp(duration)}.")
    if args.output.suffix.lower() != ".html" or args.output.with_suffix(".txt").exists():
        raise ValueError("Укажи новое имя HTML и TXT.")
    template = Path(__file__).resolve().parents[1] / "assets/reader.html"
    page = template.read_text("utf8").replace(
        "REHEARSAL_HINT", "Для репетиции оставь MP4 рядом с этой страницей." if attr else ""
    ).replace("DATA_JSON", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")).replace(
        "controls FILM_ATTR", "controls " + attr, 1)
    with args.output.open("x", encoding="utf8") as out:
        out.write(page)
    with args.output.with_suffix(".txt").open("x", encoding="utf-8-sig") as out:
        out.write("\n".join(lines))
    print(args.output)


def speech(args):
    ff, cli = tool("ffmpeg"), tool("whisper-cli")
    if not args.model.is_file():
        raise FileNotFoundError("Нужна локальная модель Whisper. Укажи --model.")
    src = args.source.resolve(strict=True)
    streams = [s for s in probe(src)["streams"] if s["codec_type"] == "audio"]
    if not streams:
        raise ValueError("В файле нет обнаруженных аудиопотоков.")
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "Реплики.txt").open("x", encoding="utf8") as notes:
        print(src, file=notes)
        for stream in streams:
            idx = stream["index"]
            prefix = args.output / f"audio-{idx}"
            print(f"Поток {idx}, начало потока {stream.get('start_time', '?')} с", file=notes)
            with tempfile.TemporaryDirectory(dir=args.output) as tmp:
                wav = Path(tmp) / "mono.wav"
                filters = ["-af", "highpass=f=150,lowpass=f=6800,dynaudnorm=f=120:g=5:m=18"] if args.quiet else []
                subprocess.run([ff, "-nostdin", "-v", "error", "-xerror", "-i", src, "-map", f"0:{idx}",
                                *filters, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav], check=True)
                subprocess.run([cli, "-m", args.model, "-l", args.language, "-f", wav, "-oj", "-of", prefix],
                               check=True, stdout=subprocess.DEVNULL)
            rows = json.loads(prefix.with_suffix(".json").read_text("utf8"))["transcription"]
            if not rows:
                print("Нет текста. Перепроверь звук вручную.", file=notes)
            for row in rows:
                times = row["offsets"]
                print(stamp(times["from"] / 1000), stamp(times["to"] / 1000), row["text"].strip(), file=notes)
    print(args.output / "Реплики.txt")


def check(args):
    path = args.source.resolve(strict=True)
    data = probe(path)
    fields = "index codec_type codec_name width height avg_frame_rate nb_frames color_space color_transfer sample_rate channels start_time duration".split()
    streams = [s for s in data["streams"] if s["codec_type"] in ("audio", "video")
               and not s.get("disposition", {}).get("attached_pic")]
    if not any(s["codec_type"] == "video" for s in streams):
        raise ValueError("Видеоряд не найден.")
    audio = any(s["codec_type"] == "audio" for s in streams)
    report = {"file": str(path), "streams": [{k: s[k] for k in fields if k in s} for s in streams],
              "audio": audio, "decoded": False}
    args.output.mkdir(parents=True, exist_ok=False)
    ff = tool("ffmpeg")
    with (args.output / "decode.log").open("xb") as log:
        proc = subprocess.run([ff, "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:V",
                               "-map", "0:a?", "-f", "null", "-"], stderr=log)
        report["decoded"] = proc.returncode == 0
    if audio and report["decoded"]:
        with (args.output / "levels.log").open("xb") as log:
            proc = subprocess.run([ff, "-nostdin", "-hide_banner", "-nostats", "-xerror", "-i", path,
                                   "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"], stderr=log)
        summary = (args.output / "levels.log").read_text("utf8", errors="replace").rpartition("Summary:")[2]
        report["first_audio_ebur128"] = summary.strip() if not proc.returncode else ""
    result = json.dumps(report, ensure_ascii=False, indent=2)
    (args.output / "check.json").write_text(result, "utf8")
    print(result)
    if not report["decoded"] or (audio and not report["first_audio_ebur128"]):
        raise SystemExit(1)


def render(args):
    if not (HOME / "story_video.py").is_file():
        raise FileNotFoundError("Установи «Рассказы» и запусти скрипт через Python студии.")
    sys.path.insert(0, str(HOME))
    import threading
    import story_video as studio
    project = json.loads(args.source.read_text("utf-8-sig"))
    if project.get("version") != 1 or project.get("fps") not in (25, 30, 50, 60):
        raise ValueError("Ожидается проект студии версии 1 с частотой 25, 30, 50 или 60.")
    if project.get("source_audio") and project["source_audio"]["cuts"] != project["cuts"]:
        raise ValueError("После изменения планов требуется заново свести звук.")
    for cut in project["cuts"]:
        path = Path(cut["file"])
        if not path.is_absolute() or not (0 <= cut["in"] < cut["out"] and cut["speed"] > 0):
            raise ValueError(f"Проверь границы и путь {path}.")
        info = studio.probe(path)
        if not info["photo"] and info["duration"] and cut["out"] > info["duration"] + 1:
            raise ValueError(f"План выходит за конец исходника {path}.")
    output, count = studio.render(args.source.resolve().parent, project,
                                  lambda s, p: print(f"{p:.1f}% {s}"), threading.Event())
    print(output, f"Использовано реплик {count} из {len(project.get('voices', []))}")
    if project["narrate"] and not count:
        raise ValueError("Включена озвучка, но ни одна реплика не привязана.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    for name, func, help_text in [("scan", inventory, "Опись папки в CSV"),
                                   ("check", check, "Декодирование и замер звука"),
                                   ("cards", cards, "HTML и TXT для начитки"),
                                   ("speech", speech, "Локальный Whisper для одного файла"),
                                   ("render", render, "Экспорт закрытого проекта через студию")]:
        p = commands.add_parser(name, help=help_text)
        p.add_argument("cues" if func == cards else "source", type=Path)
        if func != render:
            p.add_argument("output", type=Path)
        if func == cards:
            p.add_argument("--movie", type=Path)
        if func == speech:
            p.add_argument("--language", default="ru")
            p.add_argument("--model", type=Path, default=HOME / "model.bin")
            p.add_argument("--quiet", action="store_true", help="Обработать тихую запись перед распознаванием")
        p.set_defaults(run=func)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
