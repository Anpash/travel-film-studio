"""Локальный фотодневник. Сеанс хранит только ссылки на снимки."""
import array
import json
import os
import queue
import re
import subprocess
import sys
import shutil
import threading
import wave
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from tkinter import filedialog, messagebox

import sounddevice as sd
from pillow_heif import register_heif_opener
from PIL import Image, ImageOps, ImageTk

register_heif_opener()
HEIF = {".heic", ".heif"}

APP_DIR = Path(__file__).resolve().parent
MAC = sys.platform == "darwin"
DATA = Path.home() / "Library/Application Support" if MAC else Path(os.environ["LOCALAPPDATA"])
HOME = APP_DIR if (APP_DIR / "portable.flag").exists() else DATA / "AnpashStories"
SESSIONS = HOME / "Sessions"
CLI = (shutil.which("whisper-cli") or "whisper-cli") if MAC else HOME / "engine/Release/whisper-cli.exe"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
INPUT_APIS = ("Core Audio", "CoreAudio") if MAC else ("MME", "Windows WASAPI")
RATE = 16000
BG, PANEL, LIGHT, GREEN = "#101417", "#20272d", "#eff3f5", "#8ce1be"


def open_folder(folder):
    if MAC:
        subprocess.Popen(["open", str(folder)])
    else:
        os.startfile(folder)


def export_jpeg(paths, destination, report):
    """Локальный экспорт на Mac без Photoshop. Кодирование JPEG через Pillow."""
    destination.mkdir(parents=True, exist_ok=False)
    for i, path in enumerate(paths, 1):
        target = destination / (path.stem + ".jpg")
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
            profile = image.info.get("icc_profile")
            image.info.clear()
            with target.open("xb") as out:
                image.save(out, "JPEG", quality=94, icc_profile=profile)
        report(i, len(paths))


def photos(folder):
    def key(p):
        return [int(s) if s.isdigit() else s.casefold() for s in re.split(r"(\d+)", p.name)]
    return sorted((p for p in folder.iterdir() if p.suffix.lower() in
                   {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", *HEIF} and p.is_file()), key=key)


def stamp(ms):
    seconds = ms // 1000
    return f"{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}"


def export(folder, segments):
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text("utf8").splitlines() if line]
    chosen = {}
    views = []
    cover = None
    for ms, action, name in events:
        if action == "show":
            views.append((ms, name))
        elif action == "add":
            chosen[name] = True
        elif action == "remove":
            chosen.pop(name, None)
            if name == cover:
                cover = None
        elif action == "cover":
            cover = name
    lines = ["# Рассказ", "Папка фотографий — " + events[0][2],
             "Обложка — " + (cover or "не задана"), "", "## Отбор автора в порядке добавления",
             *chosen, "", "## Расшифровка и кадры на экране (просмотр не означает отбор)"]
    i = 0
    for s in segments:
        a, b = s["offsets"]["from"], s["offsets"]["to"]
        while i+1 < len(views) and views[i+1][0] <= a:
            i += 1
        j = i
        while j+1 < len(views) and views[j+1][0] < b:
            j += 1
        lines += ["", f"[{stamp(a)}–{stamp(b)}] " + " → ".join(v[1] for v in views[i:j+1]),
                  s["text"].strip()]
    if not segments:
        lines.append("Речь не распознана.")
    tmp = folder / "story.tmp"
    tmp.write_text("\n".join(lines), encoding="utf8")
    tmp.replace(folder / "story.md")


def photo_details(im, path):
    date = "Дата съёмки не указана"
    try:
        exif = im.getexif()
        raw = exif.get_ifd(34665).get(36867) or exif.get(36867)
        if raw:
            date = datetime.strptime(raw.strip(), "%Y:%m:%d %H:%M:%S").strftime("%d.%m.%Y   %H:%M:%S")
    except Exception:
        pass
    return f"{date}      ·      {im.width} × {im.height} пикс.      ·      {path.stat().st_size/1048576:.2f} МБ"


def web_metadata(path):
    # Удаляем EXIF, XMP, IPTC и комментарии до первого скана, сохраняя ICC и JPEG-данные.
    data = path.read_bytes()
    if data[:2] != b"\xff\xd8":
        raise ValueError("Ожидался JPEG")
    out = bytearray(data[:2])
    i = 2
    while data[i:i+2] != b"\xff\xda":
        n = int.from_bytes(data[i+2:i+4], "big")
        if data[i:i+1] != b"\xff" or n < 2:
            raise ValueError("Неизвестный формат JPEG")
        if data[i+1] not in (0xe1, 0xed, 0xfe):
            out.extend(data[i:i+2+n])
        i += n+2
    path.write_bytes(out + data[i:])


def prepare_heif(path, target):
    # Photoshop получает уже повёрнутый TIFF без зависимости от кодеков Windows.
    with Image.open(path) as im:
        photo = ImageOps.exif_transpose(im)
        photo.save(target, format="TIFF", icc_profile=im.info.get("icc_profile"))


def photoshop_export(paths, destination, report):
    import shutil
    import tempfile
    destination.mkdir(parents=True, exist_ok=False)
    names = [p.stem + ".jpg" for p in paths]
    if len(set(n.casefold() for n in names)) != len(paths):
        raise ValueError("Совпадают имена файлов без расширения.")
    # Автоматизация открывает только временные копии, даже если исходник уже открыт.
    jsx = """
    (function(src, dst) {
        var old = app.displayDialogs, doc;
        try {
            app.displayDialogs = DialogModes.NO;
            doc = app.open(new File(src));
            var w = doc.width.as('px'), h = doc.height.as('px');
            if (Math.max(w,h)>2560) {
                var side = UnitValue(2560,'px');
                doc.resizeImage(w>=h ? side : null, h>w ? side : null,
                                null, ResampleMethod.BICUBICSHARPER);
            }
            if(doc.mode != DocumentMode.RGB) doc.changeMode(ChangeMode.RGB);
            if(doc.bitsPerChannel != BitsPerChannelType.EIGHT)
                doc.bitsPerChannel = BitsPerChannelType.EIGHT;
            var options = new JPEGSaveOptions();
            options.quality = 10;
            options.embedColorProfile = true;
            options.formatOptions = FormatOptions.STANDARDBASELINE;
            doc.saveAs(new File(dst), options, true, Extension.LOWERCASE);
        } finally {
            try { if(doc) doc.close(SaveOptions.DONOTSAVECHANGES); }
            finally { app.displayDialogs = old; }
        }
        return 'OK';
    })
    """
    ps = """$ErrorActionPreference='Stop'
    try {
      $app=New-Object -ComObject Photoshop.Application
      while (($line=[Console]::ReadLine()) -ne $null) {
        $result=$app.DoJavaScript([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)))
        [Console]::WriteLine($result)
      }
    } catch { [Console]::WriteLine($_.Exception.Message); exit 1 }
    """
    import base64
    with tempfile.TemporaryDirectory(dir=destination) as tmp, subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=FLAGS) as proc:
        try:
            for i, (path, name) in enumerate(zip(paths, names), 1):
                source = Path(tmp) / ("input" + path.suffix)
                output = Path(tmp) / "output.jpg"
                if path.suffix.lower() in HEIF:
                    source = source.with_suffix(".tif")
                    prepare_heif(path, source)
                else:
                    shutil.copyfile(path, source)
                args = ",".join(json.dumps(p.as_posix()) for p in (source, output))
                script = jsx.strip() + "(" + args + ");"
                proc.stdin.write(base64.b64encode(script.encode()) + b"\n")
                proc.stdin.flush()
                result = proc.stdout.readline().strip()
                if result != b"OK":
                    raise RuntimeError("Photoshop: " + result.decode("mbcs", "replace"))
                web_metadata(output)
                with Image.open(output) as im, Image.open(path) as original:
                    if im.format != "JPEG" or max(im.size) != min(2560, max(original.size)):
                        raise ValueError("Проверь размеры " + name)
                    im.load()
                output.rename(destination / name)
                source.unlink()
                report(i, len(paths))
        finally:
            proc.stdin.close()


def transcribe(folder, progress=lambda pct: None):
    raw = folder / "voice.pcm"
    if raw.stat().st_size < RATE:
        raise ValueError("Меньше полусекунды звука. Начните новую запись.")
    signal = False
    with raw.open("rb") as src, wave.open(str(folder / "voice.wav"), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", "NONE"))
        while block := src.read(1048576):
            signal = signal or any(block)
            w.writeframesraw(block)
    if not signal:
        raise ValueError("Микрофон передал только тишину. Проверь вход и разрешение микрофона.")
    with (folder / "whisper.log").open("wb") as log:
        with subprocess.Popen([CLI, "-m", HOME / "model.bin", "-l", "ru", "-t", "8",
                              "-f", "voice.wav", "-oj", "-of", "result", "-ng", "-pp"],
                              cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              creationflags=FLAGS) as proc:
            for line in proc.stdout:
                log.write(line)
                match = re.search(rb"progress\s*=\s*(\d+)%", line)
                if match:
                    progress(min(99, int(match[1])))
            if proc.wait():
                raise RuntimeError(f"Ошибка Whisper. См. {folder / 'whisper.log'}")
    segments = json.loads((folder / "result.json").read_text("utf8"))["transcription"]
    export(folder, segments)
    return len(segments)



class Stories:
    def __init__(self, root):
        self.root = root
        root.title("Рассказы  ·  Фотодневник")
        root.configure(bg=BG)
        root.geometry("1140x760")
        root.minsize(1000, 580)
        if not MAC:
            root.state("zoomed")
        self.files, self.selected = [], {}
        self.index = self.generation = self.samples = self.peak = 0
        self.visible = self.folder = self.cover = self.stream = None
        self.busy = self.paused = self.testing = False
        self.warning = ""
        self.results = queue.Queue()
        self.requests = queue.Queue()
        threading.Thread(target=self.loader, daemon=True).start()
        SESSIONS.mkdir(parents=True, exist_ok=True)

        def bar(side):
            frame = tk.Frame(root, bg=BG)
            frame.pack(side=side, fill="x", padx=18, pady=10)
            return frame

        def button(frame, title, command, accent=False):
            b = tk.Button(frame, text=title, command=command, font=("Segoe UI", 11),
                          bg=GREEN if accent else PANEL, fg=BG if accent else LIGHT,
                          activebackground="#bee7db", relief="flat", padx=12, pady=7, cursor="hand2")
            b.pack(side="left", padx=4)
            return b

        top = bar("top")
        tk.Label(top, text="Рассказы", font=("Segoe UI", 18, "bold"), bg=BG, fg=LIGHT).pack(side="left", padx=10)
        self.open = button(top, "Открыть папку", self.choose)
        if Path(__file__).with_name("video_studio.py").exists():
            button(top, "Видео", self.open_video)
        button(top, "Сеансы", lambda: open_folder(SESSIONS))
        self.retry = button(top, "Расшифровать снова", self.recover)
        self.info = tk.Label(top, bg=BG, fg=GREEN, font=("Segoe UI", 11))
        self.info.pack(side="right")
        self.status = tk.Label(root, bg=PANEL, fg=LIGHT, font=("Segoe UI", 11), pady=8)
        self.status.pack(side="bottom", fill="x")
        bottom = bar("bottom")
        button(bottom, "←", lambda: self.move(-1))
        button(bottom, "→", lambda: self.move(1))
        self.pick = button(bottom, "В отбор  ·  Enter", self.toggle)
        self.star = button(bottom, "★ Обложка  ·  3", self.set_cover)
        self.record = button(bottom, "● Запись  ·  Пробел", self.start_pause, True)
        self.stop = button(bottom, "Завершить и расшифровать", self.finish)
        mic = bar("bottom")
        tk.Label(mic, text="Микрофон", bg=BG, fg=LIGHT, font=("Segoe UI", 11)).pack(side="left", padx=5)
        self.device = ttk.Combobox(mic, state="readonly", width=39, font=("Segoe UI", 10))
        self.device.pack(side="left", padx=6)
        self.device.bind("<<ComboboxSelected>>", lambda e: root.focus_set())
        self.reload_inputs = button(mic, "Обновить", self.devices)
        self.test = button(mic, "Тест входа", self.mic_test)
        self.clock = tk.Label(mic, bg=BG, fg=LIGHT, font=("Consolas", 12))
        self.clock.pack(side="right")
        meta = bar("bottom")
        self.export_btn = button(meta, "JPEG  ·  2560" if MAC else "Photoshop  ·  2560  ·  JPEG 10", self.export_selected)
        self.details = tk.Label(meta, bg=BG, fg=LIGHT, font=("Segoe UI", 12), pady=4)
        self.details.pack(side="right")
        self.progress = ttk.Progressbar(root, maximum=100)
        self.screen = tk.Label(root, bg="#080b0c", fg=LIGHT, font=("Segoe UI", 17),
                               text="Открой папку с фотографиями\n\n←  →   Листать        Enter   Выбрать кадр        Пробел   Начать запись")
        self.screen.pack(expand=True, fill="both", padx=20)
        self.resize = None
        self.screen.bind("<Configure>", self.resized)
        for key, fn in {"Left": lambda: self.move(-1), "Right": lambda: self.move(1),
                        "Return": self.toggle, "3": self.set_cover, "space": self.start_pause}.items():
            root.bind("<"+key+">", lambda e, f=fn: (f(), "break")[1])
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.note("Выбери папку. Исходные фотографии останутся без изменений.")
        self.devices()
        self.tick()

    def open_video(self):
        import sys
        if self.stream or self.busy:
            return self.note("Сначала заверши запись и обработку фотографий.")
        subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("video_studio.py"))],
                         cwd=HOME, creationflags=FLAGS)

    def note(self, text):
        self.status.config(text=text)

    def event(self, action, name=""):
        if self.stream and not self.testing:
            self.log.write(json.dumps([self.samples*1000//RATE, action, name], ensure_ascii=False)+"\n")

    def refresh(self):
        locked = bool(self.stream or self.busy)
        self.device.config(state="disabled" if locked else "readonly")
        self.reload_inputs.config(state="disabled" if locked else "normal")
        self.test.config(text="Стоп теста" if self.testing else "Тест входа",
                         state="normal" if self.testing or (self.inputs and not locked) else "disabled")
        ready = bool(self.visible and not self.busy)
        self.open.config(state="disabled" if self.stream or self.busy else "normal")
        self.retry.config(state=self.open["state"])
        self.export_btn.config(state="normal" if self.selected and not self.stream and not self.busy else "disabled")
        self.pick.config(text="✓ Убрать  ·  Enter" if self.visible in self.selected else "В отбор  ·  Enter")
        self.star.config(text="★ Обложка  ·  3" if ready and self.visible == self.cover else "☆ Обложка  ·  3")
        for b in (self.pick, self.star):
            b.config(state="normal" if ready else "disabled")
        self.record.config(state="normal" if self.inputs and (ready or (self.stream and not self.testing)) else "disabled",
                           text=("Продолжить" if self.paused else "Ⅱ Пауза") + "  ·  Пробел" if self.stream and not self.testing else "● Запись  ·  Пробел")
        self.stop.config(state="normal" if self.stream and not self.testing else "disabled")
        if self.files:
            self.info.config(text=f"{self.index+1} / {len(self.files)}    {self.visible or '…'}    ·    Выбрано {len(self.selected)}")

    def choose(self):
        path = filedialog.askdirectory()
        if not path:
            return
        try:
            files = photos(Path(path))
        except OSError as err:
            return messagebox.showerror("Папка", str(err))
        if not files:
            return self.note("В этой папке нет HEIC, HEIF, JPEG, PNG, WebP или TIFF.")
        self.files, self.selected, self.cover, self.index = files, {}, None, 0
        self.note("Enter добавляет и убирает снимок. Выбор сохраняется с записью. Пробел — запись или пауза.")
        self.move(0)

    def resized(self, event):
        if self.resize:
            self.root.after_cancel(self.resize)
        self.resize = self.root.after(180, lambda: self.move(0))

    def move(self, delta):
        if not self.files or self.busy:
            return
        self.index = max(0, min(len(self.files)-1, self.index+delta))
        self.generation += 1
        self.visible = None
        self.refresh()
        self.requests.put((self.generation, self.files[self.index],
                           (self.screen.winfo_width(), self.screen.winfo_height())))

    def loader(self):
        while True:
            gen, path, size = self.requests.get()
            if gen != self.generation:
                continue
            try:
                with Image.open(path) as im:
                    details = photo_details(im, path)
                    im.draft("RGB", size)
                    pic = ImageOps.exif_transpose(im)
                    pic.thumbnail(size, Image.Resampling.LANCZOS)
                    self.results.put(("photo", gen, path.name, pic, details))
            except Exception as err:
                self.results.put(("photo", gen, str(err), None))

    def display(self, gen, name, pic, details=""):
        if gen != self.generation:
            return
        self.image = ImageTk.PhotoImage(pic) if pic else None
        self.screen.config(image=self.image or "", text="" if pic else name)
        self.visible = name if pic else None
        self.details.config(text=details)
        self.event("show", self.visible or "—")
        self.refresh()

    def toggle(self):
        if not self.visible or self.busy:
            return
        if self.visible in self.selected:
            del self.selected[self.visible]
            if self.cover == self.visible:
                self.cover = None
            self.event("remove", self.visible)
        else:
            self.selected[self.visible] = True
            self.event("add", self.visible)
        self.refresh()

    def set_cover(self):
        if self.visible and not self.busy:
            if self.visible not in self.selected:
                self.toggle()
            self.cover = self.visible
            self.event("cover", self.cover)
            self.refresh()

    def devices(self):
        if self.stream or self.busy:
            return
        old = self.device.get()
        self.inputs = {}
        try:
            if hasattr(self, "inputs_refreshed"):
                sd._terminate()
                sd._initialize()
            self.inputs_refreshed = True
            hosts = sd.query_hostapis()
            for i, d in enumerate(sd.query_devices()):
                api = hosts[d["hostapi"]]["name"]
                if d["max_input_channels"] and api in INPUT_APIS:
                    self.inputs[f"{d['name']} · {api} [{i}]"] = (i, api)
            default = next((k for k, (i, _) in self.inputs.items() if i == sd.default.device[0]),
                           next(iter(self.inputs), "Нет микрофона"))
        except Exception as err:
            self.inputs.clear()
            default = "Нет микрофона"
            self.note(str(err))
        self.device.config(values=list(self.inputs))
        self.device.set(old if old in self.inputs else default)
        self.root.focus_set()
        self.refresh()

    def input_stream(self):
        device, api = self.inputs[self.device.get()]
        # Keep the existing 16 kHz session format even for 48 kHz WASAPI inputs.
        settings = sd.WasapiSettings(auto_convert=True) if api == "Windows WASAPI" else None
        return sd.RawInputStream(device=device, channels=1, samplerate=RATE, blocksize=1600,
                                 dtype="int16", callback=self.capture, extra_settings=settings)

    def mic_test(self):
        if self.testing:
            self.release()
            self.note("Тест окончен. Звук не сохранялся.")
        elif not self.stream and not self.busy and self.inputs:
            self.testing, self.warning, self.peak = True, "", 0
            try:
                self.stream = self.input_stream()
                self.stream.start()
                self.note("Говори в микрофон. Тест без записи на диск.")
            except Exception as err:
                self.release()
                messagebox.showerror("Микрофон", str(err))
        self.refresh()

    def capture(self, data, frames, timing, status):
        if self.testing:
            self.peak = max(self.peak, max(map(abs, array.array("h", bytes(data))), default=0))
            return
        if self.paused:
            return
        if status:
            self.warning = "Возможны пропуски звука"
        try:
            self.audio.write(bytes(data))
            self.samples += frames
            self.peak = max(self.peak, max(map(abs, array.array("h", bytes(data)))))
        except OSError as err:
            self.warning = str(err)
            raise sd.CallbackAbort

    def start_pause(self):
        if self.busy or not self.inputs:
            return
        if self.testing:
            if not self.visible:
                return
            self.release()
        if self.stream:
            self.paused = not self.paused
            self.event("pause" if self.paused else "resume")
            self.note("Пауза. Пробел — продолжить." if self.paused else "Идёт запись с микрофона")
        elif self.visible:
            self.samples, self.warning, self.paused = 0, "", False
            self.folder = SESSIONS / datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
            try:
                self.folder.mkdir()
                self.audio = (self.folder / "voice.pcm").open("wb", buffering=0)
                self.log = (self.folder / "events.jsonl").open("w", encoding="utf8", buffering=1)
                self.stream = self.input_stream()
                self.event("folder", str(self.files[0].parent))
                self.event("show", self.visible)
                for name in self.selected:
                    self.event("add", name)
                if self.cover:
                    self.event("cover", self.cover)
                self.stream.start()
                self.note("Запись  ·  " + self.device.get() + "    Проверь движение индикатора справа.")
            except Exception as err:
                self.release()
                messagebox.showerror("Не удалось начать запись", str(err))
        self.refresh()

    def release(self):
        if self.stream:
            self.stream.close()
        self.stream = None
        self.testing, self.peak = False, 0
        for f in ("audio", "log"):
            if hasattr(self, f):
                getattr(self, f).close()

    def finish(self):
        if self.stream and not self.testing:
            self.paused = True
            self.event("stop")
            self.release()
            self.process(self.folder)

    def recover(self):
        path = filedialog.askdirectory(initialdir=str(SESSIONS), title="Выберите папку сеанса")
        if path and (Path(path)/"events.jsonl").exists():
            self.process(Path(path))

    def export_selected(self):
        paths = [self.files[0].parent / name for name in self.selected]
        target = HOME / "Export" / datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
        self.busy = True
        self.refresh()
        self.progress["value"] = 0
        self.progress.pack(before=self.screen, fill="x", padx=20)
        self.note(f"Готовлю JPEG для {len(paths)} фото. Дождись окончания экспорта.")

        def run():
            try:
                exporter = export_jpeg if MAC else photoshop_export
                exporter(paths, target, lambda i,n: self.results.put(("jpeg", i,n)))
                self.results.put(("exported", target, len(paths)))
            except Exception as err:
                self.results.put(("export_error", target, str(err)))
        threading.Thread(target=run).start()

    def process(self, folder):
        self.busy = True
        self.refresh()
        self.progress["value"] = 0
        self.progress.pack(before=self.screen, fill="x", padx=20)
        self.note("Подготовка записи и загрузка модели…   0%")
        def run():
            try:
                count = transcribe(folder, lambda pct: self.results.put(("progress", pct)))
                self.results.put(("done", folder, f"Фрагментов речи — {count}. Путь к story.md скопирован." ))
            except Exception as err:
                self.results.put(("error", folder, str(err)))
        threading.Thread(target=run).start()

    def tick(self):
        self.root.after(100, self.tick)
        if self.stream and not self.stream.active:
            testing = self.testing
            self.release()
            self.refresh()
            messagebox.showerror("Тест прервался" if testing else "Запись прервалась",
                                 self.warning or "Проверь подключение микрофона и обнови список.")
        if self.stream and self.warning:
            self.note(self.warning)
        level = min(8, int((self.peak / 32768)**0.5*12))
        self.peak = 0
        self.clock.config(text=("Тест" if self.testing else stamp(self.samples*1000//RATE))+" "+"▮"*level+"·"*(8-level),
                          fg=GREEN if self.testing else "#ff8979" if self.stream and not self.paused else LIGHT)
        while not self.results.empty():
            kind, *args = self.results.get()
            if kind == "jpeg":
                i, n = args
                self.progress["value"] = 100*i/n
                self.note(f"JPEG   ·   {i} из {n}")
                continue
            if kind == "progress":
                self.progress["value"] = args[0]
                self.note(f"Распознаю речь на компьютере…   {args[0]}%")
                continue
            if kind == "photo":
                self.display(*args)
                continue
            folder, msg = args
            self.progress.pack_forget()
            self.busy = False
            self.refresh()
            if kind == "exported":
                self.note(f"Готово {msg} фото. Путь к папке скопирован.")
                self.root.clipboard_clear()
                self.root.clipboard_append(str(folder))
                open_folder(folder)
            elif kind == "export_error":
                self.note("Экспорт остановлен. Исходные файлы сохранены.")
                messagebox.showerror("Экспорт JPEG", msg)
            elif kind == "done":
                self.root.clipboard_clear()
                self.root.clipboard_append(str(folder / "story.md"))
                self.note("Готово  ·  100%     " + msg)
                open_folder(folder)
            else:
                self.note("Сеанс сохранён. Можно повторить расшифровку.")
                messagebox.showerror("Расшифровка", msg)

    def close(self):
        if self.testing:
            self.release()
        if self.busy:
            return self.note("Дождись завершения обработки.")
        if self.stream:
            if messagebox.askyesno("Идёт запись", "Завершить и расшифровать?"):
                self.finish()
            return
        self.root.destroy()


if __name__ == "__main__":
    import ctypes
    if not MAC:
        ctypes.windll.user32.SetProcessDPIAware()
    window = tk.Tk()
    Stories(window)
    window.mainloop()
