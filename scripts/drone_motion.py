"""Оценка движения по устойчивым точкам фона. Сами кадры на диск не пишем."""

import hashlib
import sys
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np
from story_video import FF, FLAGS, HOME, probe, save

HZ = 12
W, H = 320, 180
CACHE = HOME / "MotionCache"
cv2.setNumThreads(1)


def motion(a, b):
    pts = cv2.goodFeaturesToTrack(a, 180, 0.009, 9, blockSize=5)
    if pts is None or len(pts) < 12:
        return [0] * 6
    q, st, err = cv2.calcOpticalFlowPyrLK(
        a,
        b,
        pts,
        None,
        winSize=(19, 19),
        maxLevel=2,
        criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 12, 0.02),
    )
    valid = (st.ravel() > 0) & (err.ravel() < 26)
    p = pts[valid].reshape(-1, 2)
    q = q[valid].reshape(-1, 2)
    if len(p) < 10:
        return [0] * 6
    mat, mask = cv2.estimateAffinePartial2D(
        p, q, method=cv2.RANSAC, ransacReprojThreshold=1.35, maxIters=100
    )
    if mat is None or mask.sum() < 9:
        return [0] * 6
    support = p[mask.ravel() > 0]
    span = np.ptp(support, axis=0)
    conf = (
        float(mask.sum() / len(pts))
        * min(1, len(support) / 35)
        * min(1, span[0] / 160)
        * min(1, span[1] / 80)
    )
    center = np.array([W / 2, H / 2])
    dx, dy = mat[:, :2] @ center + mat[:, 2] - center
    return [
        float(dx),
        float(dy),
        float(mat[1, 0] * 130),
        float((np.hypot(*mat[0, :2]) - 1) * 130),
        conf,
        float(cv2.Laplacian(b, cv2.CV_32F).var()),
    ]


def analyze(path, cancel, notify=lambda *_: None):
    path = Path(path)
    stat = path.stat()
    key = hashlib.sha256(
        f"v1|{path}|{stat.st_size}|{stat.st_mtime_ns}|{HZ}".encode()
    ).hexdigest()
    CACHE.mkdir(parents=True, exist_ok=True)
    file = CACHE / (key + ".json")
    if file.exists():
        import json

        return json.loads(file.read_text("utf8"))
    info = probe(path)
    hw = []
    if sys.platform == "win32" and info["codec"] in ("hevc", "h264") and info["width"] >= 1920:
        hw = ["-c:v", info["codec"] + "_cuvid", "-resize", f"{W}x{H}"]
    for opts in [hw, []] if hw else [[]]:
        rows = []
        cmd = [
            FF,
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            *opts,
            "-i",
            path,
            "-map",
            "0:v:0",
            "-vf",
            f"fps={HZ},scale={W}:{H}:flags=fast_bilinear,format=gray",
            "-f",
            "rawvideo",
            "-",
        ]
        with (
            tempfile.TemporaryFile() as log,
            subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=log, creationflags=FLAGS
            ) as p,
        ):
            try:
                prev = None
                data = b""
                while True:
                    if cancel.is_set():
                        raise InterruptedError("Остановлено")
                    data = p.stdout.read(W * H)
                    if len(data) != W * H:
                        break
                    frame = np.frombuffer(data, dtype=np.uint8).reshape(H, W)
                    if prev is not None:
                        rows.append([round(float(x), 5) for x in motion(prev, frame)])
                    prev = frame
                    if len(rows) % (HZ * 3) == 0:
                        notify(len(rows) / HZ, info["duration"] / 1000)
            finally:
                if p.poll() is None and (cancel.is_set() or len(data) == W * H):
                    p.kill()
            code = p.wait()
            log.seek(0)
            error = log.read(450).decode("utf8", "replace")
        if not code and rows and (len(rows) + 1) / HZ >= info["duration"] / 1000 - 0.6:
            result = {
                "file": str(path),
                "info": info,
                "hz": HZ,
                "rows": rows,
                "key": key,
                "decoder": "NVDEC" if opts else "CPU",
            }
            save(file, result)
            return result
    raise RuntimeError(error or "Неполное декодирование " + path.name)


def assess(data, seconds=10, limit=1.0):
    """Half-second bins, with a one-second margin around rejected motion."""
    rows = np.asarray(data["rows"], dtype=float)
    n = len(rows) // 6
    v = rows[:, :4]

    def norm(a):
        return np.linalg.norm(a, axis=1)

    def bins(a):
        return a[: n * 6].reshape(n, 6)

    vel = np.median(
        np.lib.stride_tricks.sliding_window_view(
            np.pad(v, ((2, 2), (0, 0)), mode="edge"), 5, axis=0
        ),
        axis=-1,
    )
    speed = np.median(bins(norm(vel)), axis=1)
    jerk = bins(norm(vel - np.roll(vel, 3, axis=0))).max(axis=1)
    jitter = bins(norm(v - vel)).max(axis=1)
    weak = bins(rows[:, 4]).min(axis=1) < 0.45
    risk = np.maximum(jerk / 0.22, jitter / 0.18) / limit
    labels = np.select(
        [weak, risk > 1, speed > 3.5, speed < 0.065], [4, 3, 2, 1], default=0
    )
    quality = 100 - 30 * risk - 6 * np.abs(speed - 0.8)
    width = seconds * 2
    picks = []
    for i in range(2, n - width - 1):
        region = slice(i, i + width)
        if (
            labels[i - 2 : i + width + 2].max() >= 2
            or (labels[region] == 1).mean() > 0.15
        ):
            continue
        score = round(
            float(0.7 * quality[region].mean() + 0.3 * quality[region].min()), 1
        )
        picks.append({"start": i * 500, "end": (i + width) * 500, "score": score})
    chosen = []
    for p in sorted(picks, key=lambda p: -p["score"]):
        if all(abs(p["start"] - q["start"]) >= seconds * 1000 for q in chosen):
            chosen.append(p)
    return {
        "file": data["file"],
        "duration": data["info"]["duration"],
        "labels": labels.tolist(),
        "picks": chosen,
    }


def cut(row, p):
    return {
        "file": row["file"],
        "in": p["start"],
        "out": p["end"],
        "volume": 0,
        "speed": 1,
        "crop": False,
    }


def write_report(folder, results, errors, cuts=()):
    import html

    def stamp(ms):
        return f"{ms // 60000:02}:{ms % 60000 / 1000:04.1f}"

    colors = ["#21816a", "#88939c", "#c68419", "#d64940", "#8652b0"]
    names = ["ровно", "зависание", "быстро", "рывок / дрожание", "мало опорных точек"]
    out = [
        "<!doctype html><meta charset=utf-8><title>Пролёты</title><style>body{font:16px system-ui;max-width:1060px;margin:3em auto;background:#10181f;color:white;padding:1em}a{color:#8fdbca;text-decoration:none}h2{font-size:18px;margin:2em 0 .4em}div{display:flex;height:24px;margin:8px 0}i{flex:1}i:hover{outline:2px solid white}span{margin-right:1em}</style><h1>Плавность полёта</h1>",
        f"{len(results)} видео · {sum(len(r['picks']) for r in results)} фрагментов · ошибок {len(errors)}<p>Полоса показывает весь файл с шагом 0,5 с. Наведи мышь для времени. Ниже — лучшие интервалы и оценка из 100.</p>",
        "".join(
            f'<span><b style="color:{c}">■</b> {name}</span>'
            for c, name in zip(colors, names)
        ),
    ]
    selected = {}
    for c in cuts:
        selected.setdefault(c["file"], []).append(c)
    if cuts:
        out.append(
            f"<p>Выбрано планов — {len(cuts)}. Границы приведены по исходникам на момент сборки.</p>"
        )
    for r in results:
        path = Path(r["file"])
        out.append(
            f'<h2><a href="{html.escape(path.as_uri())}">{html.escape(path.parent.name + "/" + path.name)}</a> · {stamp(r["duration"])}</h2><div>'
        )
        out.extend(
            f'<i style="background:{colors[x]}" title="{stamp(i * 500)} · {names[x]}"></i>'
            for i, x in enumerate(r["labels"])
        )
        out.append("</div>")
        for c in selected.get(r["file"], []):
            out.append(
                f'<p style="color:#ffda8b">В монтаже · {stamp(c["in"])}–{stamp(c["out"])}'
                f" · ×{c['speed']} · {(c['out'] - c['in']) / 1000 / c['speed']:g} с</p>"
            )
        out.append(
            " &nbsp; · &nbsp; ".join(
                f'<a href="{html.escape(path.as_uri())}#t={p["start"] / 1000},{p["end"] / 1000}">'
                f"{stamp(p['start'])}–{stamp(p['end'])} ({p['score']})</a>"
                for p in r["picks"]
            )
            or "Нет подходящих интервалов"
        )
    out.extend(f"<p>{html.escape(e)}</p>" for e in errors)
    (folder / "flights.html").write_text("".join(out), encoding="utf8")
    save(folder / "flights.json", {"results": results, "errors": errors})


def build(paths, folder, seconds, count, report, cancel, limit=1.0, slow=False, grade=True):
    from story_video import save_project

    results = []
    errors = []
    for i, path in enumerate(paths):
        if cancel.is_set():
            raise InterruptedError("Анализ остановлен. Готовые измерения сохранены.")

        def progress(pos, total, i=i, path=path):
            report(
                f"Пролёты {i + 1}/{len(paths)} · {Path(path).name} · {pos:.0f} с",
                100 * (i + min(pos / max(total, 1), 1)) / len(paths),
            )

        progress(0, 1)
        try:
            data = analyze(path, cancel, progress)
            row = assess(data, seconds, limit)
            row["fps"] = data["info"].get("fps", 30)
            results.append(row)
        except InterruptedError:
            raise
        except (
            RuntimeError,
            ValueError,
            OSError,
            subprocess.SubprocessError,
            cv2.error,
            KeyError,
        ) as e:
            errors.append(f"{path}: {e}")
    if cancel.is_set():
        raise InterruptedError("Анализ остановлен")
    folder.mkdir(parents=True, exist_ok=True)
    if not results:
        write_report(folder, results, errors)
        raise ValueError(f"Нет обработанных файлов. {errors[:1]} Отчёт в {folder}")
    best = sorted(
        (r for r in results if r["picks"]), key=lambda r: -r["picks"][0]["score"]
    )[:count]
    cuts = [cut(r, r["picks"][0]) for r in results if r in best]
    if grade:
        for c in cuts:
            c["grade"] = "lama-b"
    if slow:
        rates = {r["file"]: r["fps"] for r in results}
        for c in cuts:
            if 59.9 <= rates[c["file"]] <= 60.1:
                c["speed"] = 0.5
    project = {
        "version": 1,
        "drone_grade": bool(grade),
        "files": [r["file"] for r in results],
        "cuts": cuts,
        "voices": [],
        "rate": 48000,
        "size": "16:9",
        "fps": 30,
        "narrate": False,
    }
    write_report(folder, results, errors, cuts)
    save_project(folder, project)
    return folder, project, len(errors)
