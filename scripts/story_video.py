"""Локальный проект видеорассказа. Время в миллисекундах, дорожка микрофона mono PCM16."""

import json
import math
import subprocess
import tempfile
import wave
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import shutil
from PIL import Image, ImageDraw, ImageFont, ImageOps

from stories import HOME, CLI, MAC, stamp

def video_project_directory(home):
    """Путь к видеопроектам для этой установки, независимо от фотосеансов."""
    config = home / "video-projects.txt"
    try:
        folder = Path(config.read_text(encoding="utf-8-sig").strip())
    except FileNotFoundError:
        return home / "Video"
    if not folder.is_absolute():
        raise ValueError(f"В файле {config} укажите полный путь к папке видеопроектов.")
    return folder


PROJECTS = video_project_directory(HOME)
if MAC:
    brew_bin = next((p / "opt/ffmpeg-full/bin" for p in (Path("/opt/homebrew"), Path("/usr/local"))
                     if (p / "opt/ffmpeg-full/bin/ffmpeg").is_file()), None)
    FF = str(brew_bin / "ffmpeg") if brew_bin else shutil.which("ffmpeg") or "ffmpeg"
    PROBE = brew_bin / "ffprobe" if brew_bin else Path(shutil.which("ffprobe") or "ffprobe")
else:
    import imageio_ffmpeg
    FF = imageio_ffmpeg.get_ffmpeg_exe()
    PROBE = HOME / "video-tools/node_modules/@ffprobe-installer/win32-x64/ffprobe.exe"
VIDEO = set(
    ".mp4 .m4v .mkv .mov .avi .webm .mts .m2ts .mpg .mpeg .wmv .3gp .vob .ts .mod .m2v .flv .dv".split()
)
PHOTO = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}
SIZES = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "4K": (3840, 2160),
    "Черновик": (960, 540),
    "Черновик 9:16": (540, 960),
}
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def clock(ms):
    return stamp(int(ms)) + f".{int(ms) % 1000:03d}"


def save(file, value):
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf8")
    tmp.replace(file)


def execute(cmd, timeout=None):
    run = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=FLAGS,
        timeout=timeout,
    )
    if run.returncode:
        raise RuntimeError(
            run.stderr.decode("utf8", "replace")[-700:] or str(run.returncode)
        )
    return run.stdout


def probe(path):
    if Path(path).suffix.lower() in PHOTO:
        return dict(photo=True, audio=False, duration=5000, fps=1)
    info = json.loads(
        execute(
            [
                PROBE,
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                path,
            ],
            45,
        )
    )
    video = next(
        (
            s
            for s in info["streams"]
            if s["codec_type"] == "video"
            and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if not video:
        raise ValueError("Нет видео в файле " + str(path))
    fmt = info["format"]
    try:
        fps = float(Fraction(video["avg_frame_rate"])) or 30
    except (ValueError, KeyError, ZeroDivisionError):
        fps = 30
    tags = fmt.get("tags", {})
    date = tags.get("creation_time") or video.get("tags", {}).get("creation_time", "")
    return dict(
        photo=False,
        audio=any(s["codec_type"] == "audio" for s in info["streams"]),
        duration=int(float(fmt.get("duration") or video.get("duration") or 0) * 1000),
        fps=fps,
        width=video["width"],
        height=video["height"],
        rotation=next((round(float(x["rotation"])) for x in video.get("side_data_list", [])
                       if "rotation" in x), int(video.get("tags", {}).get("rotate") or 0)),
        codec=video["codec_name"],
        date=date.replace("T", " ").split(".")[0]
        + (" UTC" if date.endswith("Z") else ""),
        hdr=video.get("color_transfer") in ("smpte2084", "arib-std-b67"),
    )


def takes(events, end):
    """Только явные интервалы записи. Не склеиваем через паузу или смену роли."""
    active = None
    for e in events + [dict(action="stop", ms=end)]:
        if e["action"] not in ("record", "resume", "role", "pause", "stop"):
            continue
        if active and e["ms"] > active["ms"]:
            yield active, min(end, e["ms"])
        active = e if e.get("recording") else None


def write_audio(raw, rate, a, b, target):
    with raw.open("rb") as src, wave.open(str(target), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "NONE"))
        start, stop = math.ceil(a * rate / 1000), int(b * rate / 1000)
        src.seek(2 * start)
        left = 2 * (stop - start)
        while left > 0:
            data = src.read(min(left, 1048576))
            if not data:
                raise ValueError("Неполная запись микрофона")
            w.writeframesraw(data)
            left -= len(data)


def recognize(folder, report):
    raw = folder / "mic.pcm"
    rate = json.loads((folder / "project.json").read_text("utf8"))["rate"]
    events = [
        json.loads(x)
        for x in (folder / "events.jsonl").read_text("utf8").splitlines()
        if x
    ]
    end = raw.stat().st_size * 500 // rate
    spans = list(takes(events, end))
    if not spans:
        raise ValueError("В проекте пока нет записи")
    lines = [
        "# Комментарии к видео",
        "Время микрофона | роль | исходник и позиция | текст",
    ]
    tracks = []
    for index, (e, b) in enumerate(spans, 1):
        a = e["ms"]
        if b - a < 50:
            continue
        role = e["role"]
        label = "Рассказчик" if role == "voice" else "Режиссёр"
        prefix = folder / f"{role}-{index:03}"
        wav = prefix.with_suffix(".wav")
        write_audio(raw, rate, a, b, wav)
        report(f"{label}  ·  {index} / {len(spans)}", 100 * a / end)
        parts = []
        if b - a >= 500:
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                audio = Path(temp) / "input.wav"
                execute([FF, "-v", "error", "-i", wav, "-ar", "16000", audio])
                with subprocess.Popen(
                    [
                        CLI,
                        "-m",
                        HOME / "model.bin",
                        "-l",
                        "ru",
                        "-t",
                        "8",
                        "-f",
                        audio,
                        "-oj",
                        "-of",
                        prefix,
                        "-ng",
                        "-pp",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    creationflags=FLAGS,
                ) as proc:
                    import re

                    for line in proc.stdout:
                        m = re.search(rb"progress\s*=\s*(\d+)%", line)
                        if m:
                            report(
                                f"{label}  ·  {index} / {len(spans)}",
                                (100 * a + (b - a) * int(m[1])) / end,
                            )
                    if proc.wait():
                        raise RuntimeError("Whisper не смог обработать " + wav.name)
                parts = json.loads(prefix.with_suffix(".json").read_text("utf8"))[
                    "transcription"
                ]
        changes = [
            v
            for v in events
            if a <= v["ms"] < b and v.get("recording") and v["role"] == role
        ]
        j = 0
        for part in parts:
            t = a + part["offsets"]["from"]
            stop = min(b, a + part["offsets"]["to"])
            if stop <= t:
                continue
            while j + 1 < len(changes) and changes[j + 1]["ms"] <= t:
                j += 1
            v = changes[j] if changes else e
            k = j
            while k + 1 < len(changes) and changes[k + 1]["ms"] < stop:
                k += 1
            last = changes[k] if changes else v
            text = part["text"].strip()
            context = f"{v['file']} {clock(v['pos'])} → {Path(last['file']).name} {clock(last['pos'])}"
            lines.append(f"{clock(t)} | {label} | {context} | {text}")
        if role == "voice":
            tracks.append(
                dict(
                    wav=wav.name,
                    file=e["file"],
                    pos=e["pos"],
                    duration=b - a,
                    segments=parts,
                    offset=None,
                )
            )
    lines += ["", "## Метки и команды"]
    for e in events:
        if e["action"] in ("mark", "in", "out", "add", "delete", "seek", "role"):
            lines.append(
                f"{clock(e['ms'])} | {e['action']} | {e['file']} {clock(e['pos'])}"
            )
    (folder / "notes.md").write_text("\n".join(lines), "utf8")
    save(folder / "voice.json", tracks)
    return tracks


def drone_lut(directory, grade):
    """Approved Lama B, display-referred Rec.709. One cube per lighting variant."""
    import numpy as np

    black, mid = {"lama-b": (0, .038), "lama-b-shadow": (.014, .064),
                  "lama-b-haze": (.048, .038)}[grade]
    path = directory / (grade + ".cube")
    if path.exists():
        return path
    b, g, r = np.mgrid[0:1:49j, 0:1:49j, 0:1:49j]
    rgb = np.stack([r, g, b], axis=-1)
    y = rgb @ np.array([.2126, .7152, .0722])
    green = np.clip((g-b)*8, 0, 1) * np.clip((g-r+.02)*12, 0, 1)
    x = np.clip((y-black)/(1-black), 0, 1)
    light = x + 4*x*(1-x)*(mid + .14*(x-.5))
    delta = (rgb-y[..., None]) * (1.26 + green*.17)[..., None]
    bound = np.minimum(light/np.maximum(-delta.min(-1), 1e-8),
                       (1-light)/np.maximum(delta.max(-1), 1e-8))
    result = light[..., None] + delta*np.minimum(1, bound)[..., None]
    np.savetxt(path, result.reshape(-1, 3), fmt="%.6f", header="LUT_3D_SIZE 49", comments="")
    return path


def video_filter(width, height, fps, cut, info):
    scale = "increase" if cut["crop"] else "decrease"
    filters = ["setpts=(PTS-STARTPTS)/" + str(cut["speed"])]
    if info.get("hdr"):
        filters.extend(
            [
                "zscale=t=linear:npl=100",
                "format=gbrpf32le",
                "zscale=p=bt709",
                "tonemap=mobius",
                "zscale=t=bt709:m=bt709:r=tv",
            ]
        )
    filters += [
        f"fps={fps}",
        f"scale={width}:{height}:force_original_aspect_ratio={scale}:force_divisible_by=2",
    ]
    if cut["crop"]:
        filters.append(f"crop={width}:{height}")
    else:
        filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2")
    if cut.get("grade") and not info.get("hdr") and not info.get("photo"):
        filters.extend([
            "scale=in_color_matrix=bt709:in_range=tv:out_range=full",
            "format=gbrp16le",
            f"lut3d=file={cut['grade']}.cube:interp=tetrahedral",
            "scale=out_color_matrix=bt709:out_range=tv",
        ])
    return ",".join(filters + ["setsar=1", "format=yuv420p"])


def save_project(folder, project):
    path = folder / "project.json"
    if path.exists():
        old = json.loads(path.read_text("utf8"))
        if any(
            old.get(k) != project.get(k)
            for k in (
                "cuts",
                "voices",
                "size",
                "fps",
                "narrate",
                "review",
                "source_audio",
            )
        ):
            versions = folder / "Versions"
            versions.mkdir(exist_ok=True)
            save(versions / datetime.now().strftime("%Y%m%d-%H%M%S-%f.json"), old)
    save(path, project)


def original_plan(movie):
    seen = set()
    while movie not in seen:
        seen.add(movie)
        plan = movie.with_suffix(".project.json")
        if not plan.exists() and movie.name in ("assembly.mp4", "film.mp4"):
            plan = movie.parent / "timeline.json"
        if not plan.exists():
            return None
        review = json.loads(plan.read_text("utf8")).get("review")
        if not review:
            return plan
        movie = Path(review)
    raise ValueError("Циклическая ссылка в плане монтажа")


def render(folder, project, report, cancel):
    cuts = project["cuts"]
    review = project.get("review")
    if not cuts and not review:
        raise ValueError("Сначала добавь отрезки клавишей Enter")
    if review and cuts:
        raise ValueError("Для перемонтажа открой исходный проект.")
    for c in cuts:
        source = Path(c["file"])
        if not source.is_file():
            raise ValueError("Недоступен исходник " + str(source))
        if original_plan(source):
            raise ValueError(
                "Это готовый монтаж. Открой исходный проект или «Разбор MP4»."
            )
    width, height = SIZES[project["size"]]
    fps = project["fps"]
    output = folder / datetime.now().strftime("Монтаж-%Y%m%d-%H%M%S-%f")
    output.mkdir()

    def ff(*args):
        with (
            (output / "render.log").open("ab") as log,
            subprocess.Popen(
                [FF, "-nostdin", "-v", "error", "-y", *args],
                cwd=output,
                stdout=log,
                stderr=log,
                creationflags=FLAGS,
            ) as worker,
        ):
            while worker.poll() is None:
                if cancel.wait(0.2):
                    worker.kill()
                    raise ValueError(
                        "Экспорт остановлен. Уже готовые файлы оставлены в папке."
                    )
            if worker.returncode:
                raise RuntimeError(
                    (output / "render.log").read_text("utf8", "replace")[-600:]
                )

    save(output / "timeline.json", project)
    if review:
        movie = Path(review)
        info = probe(movie)
        if not project.get("narrate") or not project.get("voices"):
            raise ValueError(
                "Запиши и распознай голос Рассказчика, затем включи его в монтаж."
            )
        duration = info["duration"]
        report("Копирую видеопоток без перекодирования", 25)
        audio = (
            []
            if info["audio"]
            else ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest"]
        )
        ff(
            "-i",
            movie,
            *audio,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0" if info["audio"] else "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "copy" if info["audio"] else "aac",
            "assembly.mp4",
        )
        cuts = [{"file": review, "in": 0, "out": duration, "speed": 1}]
        return mix_voice(
            folder, project, report, output, ff, cuts, [0], duration / 1000
        )
    total = 0
    positions = []
    playlist = []
    for i, cut in enumerate(cuts):
        report(f"Фрагмент {i + 1} из {len(cuts)}", 80 * i / len(cuts))
        path = Path(cut["file"])
        info = probe(path)
        graded = cut.get("grade") and not info.get("hdr") and not info.get("photo")
        if graded:
            drone_lut(output, cut["grade"])
        start = cut["in"] / 1000
        seconds = (cut["out"] - cut["in"]) / 1000
        speed = cut["speed"]
        duration = round(seconds * fps / speed) / fps
        if duration <= 0 or (
            not info["photo"] and info["duration"] and start >= info["duration"] / 1000
        ):
            raise ValueError("Проверь границы " + path.name)
        positions.append(round(total * 1000))
        total += duration
        if info["photo"]:
            with Image.open(path) as im:
                ImageOps.exif_transpose(im).convert("RGB").save(output / "still.png")
            inputs = ["-loop", "1", "-framerate", str(fps), "-i", "still.png"]
        else:
            inputs = ["-ss", str(start), "-t", str(seconds), "-i", path]
        graph = (
            "[0:v:0]"
            + video_filter(width, height, fps, cut, info)
            + ",tpad=stop_mode=clone:stop_duration=1[base]"
        )
        if cut.get("title"):
            banner = Image.new("RGBA", (width, height))
            fonts = ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
                     "/System/Library/Fonts/Supplemental/Verdana.ttf") if MAC else ("C:/Windows/Fonts/segoeui.ttf",)
            font = ImageFont.truetype(next(f for f in fonts if Path(f).is_file()), int(width / 28))
            ImageDraw.Draw(banner).text(
                (width // 2, int(height * 0.84)),
                cut["title"],
                font=font,
                anchor="mm",
                fill="white",
                stroke_width=2,
                stroke_fill="black",
            )
            banner.save(output / "title.png")
            inputs += ["-i", "title.png"]
            graph += ";[base][1:v]overlay[v]"
        else:
            graph += ";[base]null[v]"
        if info["audio"] and cut["volume"]:
            graph += f";[0:a:0]aresample=48000,asetpts=PTS-STARTPTS,atempo={speed},volume={cut['volume']},apad[a]"
        else:
            graph += ";anullsrc=r=48000:cl=stereo[a]"
        name = f"clip-{i + 1:03}.mp4"
        ff(
            *inputs,
            "-filter_complex",
            graph,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-t",
            str(duration),
            "-c:v",
            "libx264",
            *(["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"] if graded else []),
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            name,
        )
        playlist.append("file '" + name + "'\nduration " + str(duration))
    for tmp in ("still.png", "title.png"):
        (output / tmp).unlink(missing_ok=True)
    (output / "clips.txt").write_text("\n".join(playlist), "ascii")
    report("Собираю монтаж", 82)
    mix = project.get("source_audio")
    reuse = mix and mix["cuts"] == cuts
    ff(
        "-f",
        "concat",
        "-safe",
        "1",
        "-i",
        "clips.txt",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "picture.mp4" if reuse else "assembly.mp4",
    )
    if reuse:
        ff(
            "-i",
            "picture.mp4",
            "-i",
            mix["path"],
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            "assembly.mp4",
        )
        (output / "picture.mp4").unlink()
    return mix_voice(folder, project, report, output, ff, cuts, positions, total)


def mix_voice(folder, project, report, output, ff, cuts, positions, total):
    srt, offsets, used = [], [], []
    if project["narrate"]:
        for track in project.get("voices", []):
            if (
                not track["wav"].startswith("voice-")
                or Path(track["wav"]).name != track["wav"]
            ):
                raise ValueError("Недопустимая дорожка")
            offset = track.get("offset")
            if offset is None:
                for i, c in enumerate(cuts):
                    if (
                        c["file"] == track["file"]
                        and c["in"] <= track["pos"] < c["out"]
                    ):
                        offset = positions[i] + round(
                            (track["pos"] - c["in"]) / c["speed"]
                        )
                        break
            if offset is None or offset < 0:
                continue
            used.append((offset, track))
    if project.get("review") and not used:
        raise ValueError("Нет привязанных реплик. Проверь «Привязку голоса».")
    cursor = 0
    if used:
        report("Голос и субтитры", 90)
        with wave.open(str(output / "narration.wav"), "wb") as out:
            rate = project["rate"]
            out.setparams((1, 2, rate, 0, "NONE", "NONE"))
            for offset, track in sorted(used, key=lambda x: x[0]):
                frame = round(offset * rate / 1000)
                if frame < cursor or offset + track["duration"] > total * 1000 + 5:
                    raise ValueError(
                        "Голос выходит за границы монтажа или пересекается. Клипы и assembly.mp4 готовы. Измени привязку голоса."
                    )
                with wave.open(str(folder / track["wav"])) as src:
                    while cursor < frame:
                        gap = min(rate, frame - cursor)
                        out.writeframesraw(bytes(gap * 2))
                        cursor += gap
                    while data := src.readframes(rate):
                        out.writeframesraw(data)
                        cursor += len(data) // 2
                offsets.append((track["wav"], offset))
                for seg in track["segments"]:
                    t = seg["offsets"]
                    a, b = t["from"], min(t["to"], track["duration"])
                    if b > a:
                        timing = (
                            clock(a + offset) + " --> " + clock(b + offset)
                        ).replace(".", ",")
                        srt.append(f"{len(srt) + 1}\n{timing}\n{seg['text'].strip()}\n")
        (output / "captions.srt").write_text("\n".join(srt), "utf-8-sig")
        save(output / "voice-map.json", offsets)
        ff(
            "-i",
            "assembly.mp4",
            "-i",
            "narration.wav",
            "-filter_complex",
            "[0:a]volume=0.25[bed];[bed][1:a]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.96[m]",
            "-map",
            "0:v",
            "-map",
            "[m]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            "film.mp4",
        )
    return output, len(used)
