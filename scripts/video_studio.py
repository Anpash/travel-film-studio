"""Окно видеомонтажа «Рассказы» для Windows и macOS."""

import ctypes
import json
import os
import queue
import re
import threading
import time
import tkinter as tk
from array import array
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import sounddevice as sd

_vlc_dir = Path(__file__).resolve().parent / "vlc"
if (_vlc_dir / "libvlc.dll").is_file():
    _dll_dir = os.add_dll_directory(str(_vlc_dir))
    os.environ["PYTHON_VLC_LIB_PATH"] = str(_vlc_dir / "libvlc.dll")
    os.environ["PYTHON_VLC_MODULE_PATH"] = str(_vlc_dir / "plugins")
    os.environ["VLC_PLUGIN_PATH"] = str(_vlc_dir / "plugins")
import vlc
from story_video import (
    PROJECTS,
    PHOTO,
    VIDEO,
    SIZES,
    clock,
    probe,
    recognize,
    render,
    save_project,
    original_plan,
)
from stories import BG, GREEN, LIGHT, PANEL, MAC, INPUT_APIS, open_folder
from video_timeline import Clip, Timeline, locate


class Preview:
    """libVLC writes RGB frames. Only the Tk thread interacts with widgets."""
    w, h = 960, 544

    def __init__(self, player, screen, info):
        from PIL import Image, ImageTk
        self.memory = ctypes.create_string_buffer(self.w * self.h * 4 + 31)
        address = (ctypes.addressof(self.memory) + 31) & ~31
        self.frame = self.photo = None
        self.count = 0
        self.size = None
        self.label = tk.Label(screen, bg="black", borderwidth=0)
        self.label.place(relwidth=1, relheight=1)

        @vlc.CallbackDecorators.VideoLockCb
        def lock(opaque, planes):
            planes[0] = address
            return address

        @vlc.CallbackDecorators.VideoDisplayCb
        def display(opaque, picture):
            self.frame = ctypes.string_at(address, self.w * self.h * 4)
            self.count += 1

        self.callbacks = (lock, display)
        player.video_set_callbacks(lock, None, display, None)
        player.video_set_format("RV32", self.w, self.h, self.w * 4)

        def draw():
            frame = self.frame
            data = info()
            w, h = data.get("width", 16), data.get("height", 9)
            if data.get("rotation", 0) % 180:
                w, h = h, w
            ratio = min(screen.winfo_width() / w, screen.winfo_height() / h)
            size = max(1, round(w * ratio)), max(1, round(h * ratio))
            if frame is not None and (frame is not self.last or self.size != size):
                self.last, self.size = frame, size
                image = Image.frombytes("RGB", (self.w, self.h), frame, "raw", "BGRX")
                self.photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.BILINEAR))
                self.label.configure(image=self.photo)
            screen.after(32, draw)

        self.last = None
        draw()


def action_code(event):
    if not MAC:
        return event.keycode
    symbol = event.keysym.lower()
    return {"space": 32, "left": 37, "right": 39, "period": 190, "return": 13,
            "delete": 46, "backspace": 46, "tab": 9, "escape": 27, "i": 73,
            "o": 79, "m": 77, "r": 82}.get(symbol, {"ш": 73, "щ": 79,
            "ь": 77, "к": 82, "ю": 190}.get(event.char.lower()))


class Studio:
    def __init__(self, root):
        self.root = root
        root.title("Рассказы    /    Видеомонтаж")
        root.geometry("1220x780")
        if not MAC:
            root.state("zoomed")
        root.configure(bg=BG)
        root.minsize(1000, 620)
        PROJECTS.mkdir(parents=True, exist_ok=True)
        self.vlc = vlc.Instance(
            "--quiet", "--no-video-title-show", "--no-snapshot-preview", "--no-osd"
        )
        self.player = self.vlc.media_player_new()
        self.player.video_set_mouse_input(False)
        self.player.video_set_key_input(False)
        self.folder = self.stream = self.path = self.start = self.end = None
        self.project = {}
        self.files = []
        self.pending = queue.Queue()
        self.cancel = threading.Event()
        self.info = {}
        self.cut_index = self.target = self.scrub_paused = None
        self.editing = None
        self.level = self.samples = self.last = self.index = self.generation = 0
        self.busy = self.recording = self.testing = self.finished = False
        self.warning = ""
        self.role = "director"
        self.crop = tk.BooleanVar()
        self.narrate = tk.BooleanVar()
        self.auto = tk.BooleanVar()
        self.mute = tk.BooleanVar()
        self.deep = tk.BooleanVar()
        self.size = tk.StringVar(value="Черновик")
        self.fps = tk.IntVar(value=30)
        self.speed = tk.DoubleVar(value=1)
        self.volume = tk.DoubleVar(value=1)
        self.rate = tk.DoubleVar(value=1)

        def row(parent=root):
            frame = tk.Frame(parent, bg=BG)
            frame.pack(fill="x", padx=6, pady=2)
            return frame

        def button(frame, title, command, accent=False):
            b = tk.Button(
                frame,
                text=title,
                command=command,
                font=("Segoe UI", 10),
                takefocus=False,
                relief="flat",
                padx=8,
                pady=4,
                bg=GREEN if accent else PANEL,
                fg=BG if accent else LIGHT,
            )
            b.pack(side="left", padx=2)
            return b

        def label(frame, text, **kw):
            l = tk.Label(frame, text=text, bg=BG, fg=LIGHT, font=("Segoe UI", 10), **kw)
            l.pack(side="left", padx=5)
            return l

        def check(frame, title, var, cmd=None):
            widget = tk.Checkbutton(
                frame,
                text=title,
                variable=var,
                command=cmd,
                takefocus=False,
                bg=BG,
                fg=LIGHT,
                selectcolor=PANEL,
                activebackground=PANEL,
                activeforeground=LIGHT,
            )
            widget.pack(side="left")
            return widget

        def combo(frame, var, choices, width):
            w = ttk.Combobox(
                frame,
                state="readonly",
                values=choices,
                textvariable=var,
                width=width,
                takefocus=False,
            )
            w.pack(side="left", padx=3)
            w.bind("<<ComboboxSelected>>", lambda e: root.focus_set())
            return w

        top = row()
        button(top, "Новая папка", self.choose, True)
        check(top, "Подпапки", self.deep)
        button(top, "Открыть проект", self.load)
        button(top, "Пролёты", self.flights)
        button(top, "Разбор MP4", self.review)
        button(top, "Версии", self.versions)
        button(top, "Исходники", self.originals)
        button(top, "Файлы", lambda: open_folder(self.folder or PROJECTS))
        button(top, "Горячие клавиши", self.help)
        self.name = label(top, "Выбери папку с видео")
        self.name.configure(fg=GREEN)
        mic = row()
        self.device = combo(mic, None, [], 31)
        button(mic, "Обновить", self.devices)
        self.test = button(mic, "Тест входа", self.mic_test)
        self.role_btn = button(mic, "Режиссёр  ·  Tab", self.switch)
        self.rec = button(mic, "● Запись  R", self.record, True)
        self.meter = label(mic, "00:00:00  ········")
        button(mic, "Завершить и распознать", self.finish)
        self.devices()
        bottom = tk.Frame(root, bg=BG)
        bottom.pack(side="bottom", fill="x")
        self.timeline = Timeline(bottom, self.switch_track, self.scrub)
        nav = row(bottom)
        for text, cmd in [
            ("⏮", lambda: self.move(-1)),
            ("−5", lambda: self.jump(-5000)),
            ("▶ / Ⅱ", self.play),
            ("+5", lambda: self.jump(5000)),
            ("⏭", lambda: self.move(1)),
            ("Кадр ›", self.frame),
        ]:
            button(nav, text, cmd)
        self.readout = label(nav, "00:00:00.000 / 00:00:00.000")
        rate = combo(nav, self.rate, [0.25, 0.5, 1, 2, 4, 8], 4)
        rate.bind("<<ComboboxSelected>>", lambda e: self.change_rate(), add="+")
        check(nav, "Без звука", self.mute, self.sound)
        self.next_check = check(nav, "Следующее", self.auto)
        button(nav, "Метка M", lambda: self.event("mark"))
        cuts = row(bottom)
        button(cuts, "Начало I", lambda: self.boundary(True))
        button(cuts, "Конец O", lambda: self.boundary(False))
        self.range = label(cuts, "Весь ролик")
        label(cuts, "Темп")
        combo(cuts, self.speed, [0.5, 1, 1.5, 2, 4], 4)
        label(cuts, "Звук")
        combo(cuts, self.volume, [0, 0.15, 0.5, 1], 4)
        check(cuts, "Заполнить кадр", self.crop)
        button(cuts, "+ В монтаж  Enter", self.add, True)
        button(cuts, "+ Фото", self.still)
        out = row(bottom)
        combo(out, self.size, list(SIZES), 16)
        combo(out, self.fps, [25, 30, 50, 60], 4)
        label(out, "к/с")
        check(out, "Голос рассказчика", self.narrate)
        button(out, "Привязка голоса", self.voices)
        button(out, "Собрать MP4", self.export, True)
        button(out, "Остановить", self.cancel.set)
        self.total = label(out, "")
        self.progress = ttk.Progressbar(bottom, maximum=100)
        self.progress.pack(fill="x", padx=9)
        self.status = label(
            row(bottom),
            "R — микрофон    ·    Пробел — видео    ·    Для чистого голоса используй наушники",
        )
        self.status.configure(fg=GREEN)
        side = tk.Frame(root, bg=BG, width=270)
        side.pack(side="right", fill="y", padx=6)
        side.pack_propagate(False)
        label(row(side), "ИСТОЧНИКИ    ·    двойной щелчок")

        def listing():
            w = tk.Listbox(
                side,
                bg=PANEL,
                fg=LIGHT,
                highlightthickness=0,
                relief="flat",
                selectbackground=GREEN,
                selectforeground=BG,
                exportselection=False,
                font=("Segoe UI", 10),
                height=4,
            )
            w.pack(fill="both", expand=True)
            return w

        self.source = listing()
        self.source.bind("<Double-1>", lambda e: self.open_at(self.source.nearest(e.y)))
        self.meta = label(row(side), "", justify="left", wraplength=245)
        label(row(side), "МОНТАЖ    ·    дважды для правки")
        self.list = listing()
        self.list.bind("<Double-1>", lambda e: self.edit_cut())
        edit = row(side)
        button(edit, "↑", lambda: self.order(-1))
        button(edit, "↓", lambda: self.order(1))
        button(edit, "Титр", self.title)
        button(edit, "Убрать", lambda: self.order(0))
        self.screen = tk.Frame(root, bg="black")
        self.screen.pack(fill="both", expand=True, padx=6)
        root.update_idletasks()
        if MAC:
            self.preview = Preview(self.player, self.screen, lambda: self.info)
            self.preview.label.bind("<Button-1>", lambda e: self.play())
        else:
            self.player.set_hwnd(self.screen.winfo_id())
        self.screen.bind("<Button-1>", lambda e: self.play())
        root.bind("<KeyPress>", self.key)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.tick()

    def note(self, text):
        self.status.configure(text=str(text)[:160])

    def help(self):
        messagebox.showinfo(
            "Управление",
            "Пробел — видео, стрелки — ±5 с, Shift + стрелки — соседний ролик.\n"
            "Лента — щёлкни или перетащи указатель. Колесо листает, Ctrl + колесо меняет масштаб.\n"
            "«Монтаж» проигрывает отрезки по порядку. «К точке» возвращает текущий кадр на ленту.\n"
            "Точка — следующий кадр. I и O — границы, Enter — добавить. Delete — убрать выделенный отрезок.\n"
            "M — метка. R — запись или пауза микрофона. Tab — Режиссёр / Рассказчик.\n"
            "Темп, звук и заполнение кадра применяются при добавлении отрезка.\n"
            "Двойной щелчок по отрезку возвращает его границы для правки. Enter сохранит новую версию. Esc отменит правку.\n"
            "Запись голоса и воспроизведение независимы. Включай Рассказчика до начала фразы и возвращайся к Режиссёру после неё.",
        )

    def key(self, e):
        if e.widget.winfo_toplevel() != self.root or self.busy:
            return
        actions = {
            32: self.play,
            37: lambda: self.move(-1) if e.state & 1 else self.jump(-5000),
            39: lambda: self.move(1) if e.state & 1 else self.jump(5000),
            190: self.frame,
            73: lambda: self.boundary(True),
            79: lambda: self.boundary(False),
            13: self.add,
            46: lambda: self.order(0),
            77: lambda: self.event("mark"),
            82: self.record,
            9: self.switch,
            27: self.reset,
        }
        code = action_code(e)
        if code in actions:
            actions[code]()
            return "break"

    def devices(self):
        if self.stream or self.busy:
            return self.note("Сначала отключи тест или заверши запись")
        old = self.device.get()
        sd._terminate()
        sd._initialize()
        self.inputs = {
            f"{i} · {d['name']}": i
            for i, d in enumerate(sd.query_devices())
            if d["max_input_channels"]
            and sd.query_hostapis(d["hostapi"])["name"] in INPUT_APIS
        }
        self.device["values"] = list(self.inputs)
        self.device.set(
            old
            if old in self.inputs
            else next(
                (k for k, i in self.inputs.items() if i == sd.default.device[0]),
                next(iter(self.inputs), ""),
            )
        )

    def review(self):
        if self.busy or self.stream:
            return self.note("Сначала заверши запись или тест")
        name = filedialog.askopenfilename(
            initialdir=self.folder or PROJECTS,
            filetypes=[("Фильм", "*.mp4 *.mov *.mkv")],
        )
        if name:
            self.pending.put(("review", [name]))
            self.busy = True

    def versions(self):
        if self.busy or self.stream or not self.folder:
            return self.note("Открой проект и заверши запись")
        self.persist()
        directory = self.folder / "Versions"
        if not directory.exists():
            return self.note("Предыдущих версий пока нет")
        file = filedialog.askopenfilename(
            initialdir=directory, filetypes=[("Версии", "*.json")]
        )
        if file and Path(file).parent.resolve() == directory.resolve():
            old = json.loads(Path(file).read_text("utf8"))
            if old["files"] != self.files:
                return self.note("Эта версия относится к другим исходникам")
            for key in ("cuts", "voices", "size", "fps", "narrate", "index"):
                if key in old:
                    self.project[key] = old[key]
            self.size.set(old["size"])
            self.fps.set(old["fps"])
            self.narrate.set(old["narrate"])
            self.index = old.get("index", 0)
            self.activate(self.folder, self.project)
            self.note("Версия восстановлена. Предыдущий монтаж сохранён.")

    def originals(self):
        if self.busy or self.stream:
            return self.note("Сначала заверши запись")
        if not self.project.get("review"):
            return self.note("Исходники проекта находятся в списке справа.")
        plan = original_plan(Path(self.project["review"]))
        if not plan:
            return self.note(
                "План монтажа не найден. Выбери исходный project.json через «Открыть проект»."
            )
        data = json.loads(plan.read_text("utf8"))
        if data.get("review"):
            return self.note("Для этого разбора нужен план первого монтажа.")
        folder = plan.parent.parent if plan.name == "timeline.json" else plan.parent
        if not messagebox.askyesno(
            "Исходники",
            "Открыть сохранённый монтаж из оригиналов? Текущая версия останется в истории.",
        ):
            return
        self.activate(folder, data)

    def choose(self):
        if self.busy or self.stream:
            return self.note("Сначала заверши запись или тест")
        name = filedialog.askdirectory()
        if not name:
            return
        folder = Path(name)
        recursive = self.deep.get()
        self.busy = True
        self.note("Читаю список файлов…")

        def scan():
            try:
                items = folder.rglob("*") if recursive else folder.iterdir()
                paths = sorted(
                    (
                        str(p)
                        for p in items
                        if p.suffix.lower() in VIDEO and p.is_file()
                    ),
                    key=lambda x: [
                        int(z) if z.isdigit() else z.lower()
                        for z in re.split(r"(\d+)", x)
                    ],
                )
                if not paths:
                    raise ValueError(
                        "Видео не найдено. Проверь переключатель «Подпапки»."
                    )
                self.pending.put(("scan", paths))
            except Exception as err:
                self.pending.put(("error", str(err)))

        threading.Thread(target=scan, daemon=True).start()

    def load(self):
        if self.busy or self.stream:
            return
        file = filedialog.askopenfilename(
            initialdir=PROJECTS, filetypes=[("Проект", "project.json")]
        )
        if not file:
            return
        try:
            data = json.loads(Path(file).read_text("utf8"))
            if not data["files"] or data["version"] != 1:
                raise ValueError("Неизвестный формат")
            self.activate(Path(file).parent, data)
        except Exception as err:
            messagebox.showerror("Проект", str(err))

    def activate(self, folder, data):
        self.persist()
        self.last = 0
        self.progress["value"] = 0
        self.folder, self.project = folder, data
        self.files = data["files"]
        self.size.set(data.get("size", "Черновик"))
        self.fps.set(data.get("fps", 30))
        self.narrate.set(data.get("narrate", False))
        self.samples = (
            (folder / "mic.pcm").stat().st_size // 2
            if (folder / "mic.pcm").exists()
            else 0
        )
        self.source.delete(0, "end")
        for p in self.files:
            self.source.insert("end", Path(p).name)
        self.role = "director"
        self.role_btn.config(text="Режиссёр  ·  Tab", bg=PANEL, fg=LIGHT)
        self.note(f"Проект {folder.name}   ·   исходников {len(self.files)}")
        self.timeline.reset()
        self.cut_index = self.scrub_paused = None
        self.index = min(max(0, data.get("index", 0)), len(self.files) - 1)
        self.build_track()
        self.open_at(self.index)
        self.refresh()

    def persist(self):
        if not self.folder:
            return
        self.project.update(
            index=self.index,
            size=self.size.get(),
            fps=self.fps.get(),
            narrate=self.narrate.get(),
        )
        save_project(self.folder, self.project)

    def reset(self):
        self.editing = None
        self.start = self.end = None
        self.range.config(text="Весь ролик")

    def build_track(self):
        cuts = self.project["cuts"]
        edit = self.cut_index is not None
        clips = ([Clip.from_cut(c) for c in cuts] if edit
                 else [Clip(path) for path in self.files])
        self.timeline.set_track(clips, edit, len(cuts), self.cut_index if edit else self.index)
        self.next_check.config(state="disabled" if edit else "normal")

    def paused(self):
        if self.target is not None:
            return self.target[2]
        return self.player.get_state() == vlc.State.Paused

    def switch_track(self, edit):
        if self.busy or not self.files:
            return
        if edit == (self.cut_index is not None):
            return self.timeline.center()
        if edit:
            i = self.selected()
            self.open_at(i if i is not None else 0, cut=True, paused=self.paused())
            self.note("Просмотр монтажа по исходникам   ·   Для правки дважды щёлкни отрезок справа")
        else:
            pos = self.pos() if self.files[self.index] == self.path else 0
            self.open_at(self.index, pos=pos, paused=self.paused())

    def open_at(self, index, *, cut=False, pos=None, fraction=None, paused=False):
        items = self.project["cuts"] if cut else self.files
        if self.busy or not 0 <= index < len(items):
            return
        self.player.stop()
        self.reset()
        self.target = None
        self.seek_deadline = time.monotonic() + 3
        self.cut_index = index if cut else None
        self.clip = Clip.from_cut(items[index]) if cut else Clip(items[index])
        self.path = self.clip.file
        self.source.selection_clear(0, "end")
        if not cut or self.path in self.files:
            self.index = self.files.index(self.path) if cut else index
            self.source.selection_set(self.index)
            self.source.see(self.index)
        if cut:
            self.list.selection_clear(0, "end")
            self.list.selection_set(index)
            self.list.see(index)
            self.range.config(text=clock(self.clip.start) + " – " + clock(self.clip.end))
        if self.timeline.edit != cut:
            self.build_track()
            if not cut:
                self.note("Исходники   ·   Выбери границы клавишами I и O, затем нажми Enter")
        self.info = {}
        self.generation += 1
        self.finished = False
        length = self.timeline.lengths.get(self.path, 0)
        if fraction is not None and (length or cut):
            pos = self.clip.position(fraction, length)
            fraction = None
        if pos is None:
            pos = self.clip.start
        self.timeline.show(index, pos, length, follow=True)
        self.name.config(text=f"{index + 1} / {len(items)}   {Path(self.path).name}")
        self.meta.config(text="Читаю параметры…")
        self.event("open", pos)
        # Tk возвращает C:/... даже в Windows. libVLC 3 ожидает системные разделители.
        # Оставляем self.path без изменений для привязок сохранённых сеансов.
        media = self.vlc.media_new_path(os.path.normpath(self.path))
        if media is None:
            self.player.set_media(None)
            self.meta.config(text="Не удалось открыть источник")
            self.note(
                "VLC не принял путь. Проверь доступ к файлу и открой его повторно."
            )
            return
        if cut:
            media.add_option(f":stop-time={self.clip.end / 1000:.3f}")
            if Path(self.path).suffix.lower() in PHOTO:
                media.add_option(f":image-duration={self.clip.end / 1000:.3f}")
        if paused or pos or fraction is not None:
            # VLC игнорирует set_time во время открытия. Ждём готовности в tick.
            media.add_option(":start-paused")
            if pos:
                media.add_option(f":start-time={pos / 1000:.3f}")
            self.target = (pos, fraction, paused)
        self.player.set_media(media)
        media.release()
        if self.player.play() == -1:
            self.target = None
            self.meta.config(text="Ошибка воспроизведения")
            self.note("VLC не запустил видео. Проверь доступ к файлу.")
            return
        self.sound()
        self.change_rate()
        self.root.after(500, lambda: self.sound() if self.path else None)

        def inspect(path, gen):
            try:
                self.pending.put(("meta", gen, probe(path)))
            except Exception as err:
                self.pending.put(("meta", gen, dict(error=str(err))))

        threading.Thread(
            target=inspect, args=(self.path, self.generation), daemon=True
        ).start()
        self.persist()
        self.root.focus_set()

    def move(self, n):
        if self.cut_index is None:
            self.open_at(self.index + n)
        else:
            self.open_at(self.cut_index + n, cut=True, paused=self.paused())

    def pos(self):
        if self.target is not None:
            pos, fraction, _ = self.target
            if fraction is not None:
                return self.clip.position(fraction, self.length())
            return pos
        if self.finished:
            return self.clip.end or self.length()
        return max(self.clip.start, self.player.get_time())

    def length(self):
        if self.info.get("photo"):
            return self.clip.end
        return (self.info.get("duration") or max(0, self.player.get_length())
                or self.timeline.lengths.get(self.path, 0))

    def sound(self):
        self.player.audio_set_mute(self.mute.get())
        if self.path:
            self.player.audio_set_volume(round(100 * self.clip.volume))

    def change_rate(self):
        speed = self.clip.speed if self.path else 1
        if self.player.set_rate(self.rate.get() * speed) == -1:
            self.note("Плеер не поддерживает эту скорость")
        self.event("speed")

    def play(self):
        if not self.path or self.busy:
            return
        if self.target is not None:
            pos, fraction, paused = self.target
            self.target = (pos, fraction, not paused)
        elif self.finished or self.player.get_state() in (
            vlc.State.Ended,
            vlc.State.Error,
            vlc.State.Stopped,
            vlc.State.NothingSpecial,
        ):
            if self.cut_index is None:
                self.open_at(self.index)
            else:
                self.open_at(0 if self.finished else self.cut_index, cut=True)
        else:
            self.player.pause()
        self.event("play-pause")

    def film_pos(self):
        return self.timeline.times[self.cut_index] + (self.pos() - self.clip.start) / self.clip.speed

    def jump(self, delta):
        if not self.path or self.busy:
            return
        if self.cut_index is not None:
            self.scrub(*locate(self.timeline.times, self.film_pos() + delta), True)
        else:
            self.seek(self.pos() + delta, None, self.paused())

    def scrub(self, index, fraction, final):
        if self.busy or not self.path:
            return
        if self.scrub_paused is None:
            self.scrub_paused = self.paused()
        paused = self.scrub_paused if final else True
        if final:
            self.scrub_paused = None
        cut = self.cut_index is not None
        if index != (self.cut_index if cut else self.index) or self.finished:
            self.open_at(index, cut=cut, fraction=fraction, paused=paused)
        else:
            self.seek(0, fraction, paused)

    def seek(self, pos, fraction, paused):
        if self.player.get_state() in (vlc.State.Ended, vlc.State.Error, vlc.State.Stopped):
            cut = self.cut_index is not None
            return self.open_at(self.cut_index if cut else self.index, cut=cut,
                                pos=pos, fraction=fraction, paused=paused)
        self.target = (pos, fraction, paused)
        self.apply_seek()

    def apply_seek(self):
        if self.target is None:
            return
        state = self.player.get_state()
        if state in (vlc.State.Error, vlc.State.Ended):
            self.target = None
            return
        if state not in (vlc.State.Playing, vlc.State.Paused):
            return
        # При первой паузе VLC может ещё инициализировать видеовывод и сбросить время.
        if not self.player.has_vout() and time.monotonic() < self.seek_deadline:
            return
        pos, fraction, paused = self.target
        length = self.length()
        if fraction is not None:
            pos = self.clip.position(fraction, length)
        end = self.clip.end or length
        pos = max(self.clip.start, min(int(pos), end - 1))
        self.target = None
        self.finished = False
        if paused and state != vlc.State.Paused:
            self.player.set_pause(1)
        if not end and fraction is not None:
            self.player.set_position(fraction)
        else:
            self.player.set_time(pos)
        if not paused and state != vlc.State.Playing:
            self.player.set_pause(0)
        self.event("seek", pos)
        index = self.index if self.cut_index is None else self.cut_index
        self.timeline.show(index, pos, length, follow=True)

    def frame(self):
        if self.path and not self.busy:
            self.player.next_frame()
            self.event("frame")

    def event(self, action, pos=None):
        if not self.folder or self.busy:
            return
        e = dict(
            ms=self.samples * 1000 // self.project["rate"],
            file=self.path,
            pos=self.pos() if pos is None else pos,
            role=self.role,
            action=action,
            recording=self.recording,
            playing=bool(self.player.is_playing()),
            speed=self.rate.get() * self.clip.speed,
            time=datetime.now().isoformat(),
        )
        with (self.folder / "events.jsonl").open("a", encoding="utf8") as log:
            log.write(json.dumps(e, ensure_ascii=False) + "\n")
        if action == "mark":
            self.note("Метка   ·   " + Path(self.path).name + "   " + clock(e["pos"]))

    def boundary(self, first):
        if not self.path or self.busy:
            return
        if self.cut_index is not None:
            return self.note("Для правки границ дважды щёлкни отрезок в списке монтажа")
        if first:
            self.start = self.pos()
        else:
            self.end = self.pos()
        self.event("in" if first else "out")
        self.range.config(
            text=clock(self.start or 0)
            + " – "
            + clock(self.end if self.end is not None else self.length())
        )

    def add(self):
        if self.project.get("review"):
            return self.note("Для изменения видеоряда нажми «Исходники».")
        if not self.path or self.busy:
            return
        if self.cut_index is not None:
            return self.note("Выбери исходник или дважды щёлкни отрезок для правки")
        a = self.start or 0
        b = self.end if self.end is not None else self.length()
        if b <= a:
            return self.note("Конец должен быть позже начала")
        cut = {
            "file": self.path,
            "in": a,
            "out": b,
            "volume": self.volume.get(),
            "speed": self.speed.get(),
            "crop": self.crop.get(),
        }
        cuts = self.project["cuts"]
        if self.editing is None and self.project.get("drone_grade"):
            cut["grade"] = "lama-b"
        if self.editing is not None and cuts[self.editing].get("grade"):
            cut["grade"] = cuts[self.editing]["grade"]
        if self.editing is None:
            cuts.append(cut)
        else:
            cut["title"] = cuts[self.editing].get("title", "")
            cuts[self.editing] = cut
        self.event("add")
        self.reset()
        self.refresh()

    def still(self):
        if self.project.get("review"):
            return self.note("Для изменения видеоряда нажми «Исходники».")
        if not self.folder or self.busy:
            return
        name = filedialog.askopenfilename(
            filetypes=[("Фото", "*.jpg *.jpeg *.png *.webp *.tif *.tiff")]
        )
        if not name:
            return
        seconds = simpledialog.askinteger(
            "Фото",
            "Сколько секунд показывать?",
            initialvalue=5,
            minvalue=1,
            maxvalue=600,
        )
        if seconds:
            self.project["cuts"].append(
                {
                    "file": name,
                    "in": 0,
                    "out": seconds * 1000,
                    "volume": 0,
                    "speed": 1,
                    "crop": self.crop.get(),
                }
            )
            self.refresh()

    def refresh(self):
        self.list.delete(0, "end")
        t = 0
        for i, c in enumerate(self.project["cuts"], 1):
            self.list.insert("end", f"{i}   {clock(t)[:8]}   {Path(c['file']).name}")
            t += (c["out"] - c["in"]) / c["speed"]
        self.total.config(text=f"{len(self.project['cuts'])}   ·   {clock(t)}")
        if self.cut_index is None:
            self.timeline.cut_count(len(self.project["cuts"]))
        else:
            self.build_track()
            self.list.selection_set(self.cut_index)
            self.name.config(
                text=f"{self.cut_index + 1} / {len(self.project['cuts'])}   {Path(self.path).name}"
            )
        self.persist()

    def selected(self):
        if self.busy or not self.list.curselection():
            return None
        return self.list.curselection()[0]

    def edit_cut(self):
        i = self.selected()
        if i is None:
            return
        c = self.project["cuts"][i]
        if c["file"] not in self.files:
            return
        self.open_at(self.files.index(c["file"]), pos=c["in"])
        self.editing = i
        self.start, self.end = c["in"], c["out"]
        self.range.config(text=clock(self.start) + " – " + clock(self.end))
        self.speed.set(c["speed"])
        self.volume.set(c["volume"])
        self.crop.set(c["crop"])
        self.note(f"Правка № {i + 1}    ·    Enter сохранить    ·    Esc отменить")

    def order(self, delta):
        i = self.selected()
        if i is None:
            return
        cuts = self.project["cuts"]
        if not 0 <= i + delta < len(cuts):
            return
        self.reset()
        active = cuts[self.cut_index] if self.cut_index is not None else None
        paused = self.paused()
        c = cuts.pop(i)
        if delta:
            cuts.insert(i + delta, c)
        else:
            self.event("delete")
        if active is not None:
            self.cut_index = next((j for j, item in enumerate(cuts) if item is active), None)
            if self.cut_index is None:
                self.build_track()
                if cuts:
                    self.open_at(min(i, len(cuts)-1), cut=True, paused=paused)
                else:
                    self.open_at(self.index, paused=paused)
            else:
                self.range.config(text=clock(self.clip.start) + " – " + clock(self.clip.end))
        self.refresh()
        self.list.selection_clear(0, "end")
        if cuts:
            self.list.selection_set(min(i + delta, len(cuts) - 1))

    def title(self):
        i = self.selected()
        if i is None:
            return
        c = self.project["cuts"][i]
        text = simpledialog.askstring(
            "Титр", "Короткий текст на весь отрезок", initialvalue=c.get("title", "")
        )
        if text is not None:
            c["title"] = text
            self.persist()

    def voices(self):
        if not self.folder or self.busy:
            return
        tracks = self.project.get("voices", [])
        if not tracks:
            return self.note("Сначала запиши и распознай речь в режиме «Рассказчик»")
        win = tk.Toplevel(self.root)
        win.title("Голос рассказчика")
        win.transient(self.root)
        win.grab_set()
        tk.Label(
            win,
            text="Двойной щелчок — начало в секундах от начала фильма. Пусто — по исходнику. −1 — пропустить.",
        ).pack(padx=10, pady=10)
        box = tk.Listbox(win, width=100)
        box.pack(fill="both", expand=True)

        def refresh():
            box.delete(0, "end")
            for t in tracks:
                txt = " ".join(x["text"] for x in t["segments"])
                box.insert(
                    "end",
                    f"{t['wav']}   {clock(t['duration'])}   {t['offset'] / 1000 if t['offset'] is not None else 'авто'}   {txt[:55]}",
                )

        def change(e):
            t = tracks[box.nearest(e.y)]
            value = simpledialog.askstring(
                "Начало", "Секунд от начала фильма", parent=win
            )
            if value is None:
                return
            try:
                t["offset"] = (
                    round(float(value.replace(",", ".")) * 1000)
                    if value.strip()
                    else None
                )
            except ValueError:
                return
            self.persist()
            refresh()

        box.bind("<Double-1>", change)
        refresh()

    def capture(self, data, frames, timing, status):
        if status:
            self.warning = "Возможен пропуск звука: " + str(status)
        block = bytes(data)
        if self.channels == 2:
            block = array("h", block)[::2].tobytes()
        self.level = max(self.level, max(map(abs, array("h", block)), default=0))
        if self.recording:
            try:
                self.raw.write(block)
                self.samples += frames
            except OSError as err:
                self.warning = str(err)
                raise sd.CallbackAbort

    def connect(self, testing):
        if self.device.get() not in self.inputs:
            raise ValueError("Подключи микрофон и нажми «Обновить»")
        device = self.inputs[self.device.get()]
        rate = int(sd.query_devices(device)["default_samplerate"])
        if not testing and self.samples:
            rate = self.project["rate"]
        self.warning = ""
        try:
            sd.check_input_settings(
                device=device, channels=1, dtype="int16", samplerate=rate
            )
            self.channels = 1
        except sd.PortAudioError:
            self.channels = 2
        self.stream = sd.RawInputStream(
            device=device,
            channels=self.channels,
            dtype="int16",
            samplerate=rate,
            blocksize=rate // 50,
            callback=self.capture,
        )
        self.testing = testing
        self.device.config(state="disabled")
        if not testing:
            self.project.update(rate=rate, mic=self.device.get())
            self.persist()
            self.raw = (self.folder / "mic.pcm").open("ab", buffering=0)
        self.stream.start()

    def release(self):
        if self.stream:
            self.stream.close()
            self.stream = None
        if self.recording:
            self.recording = False
            self.event("stop")
        if hasattr(self, "raw") and not self.raw.closed:
            self.raw.close()
        self.testing = False
        self.device.config(state="readonly")
        self.test.config(text="Тест входа")
        self.rec.config(text="● Запись  R", bg=GREEN)

    def mic_test(self):
        if self.busy:
            return
        if self.testing:
            self.release()
            self.note("Тест окончен. Звук не сохранялся.")
        elif not self.stream:
            try:
                self.connect(True)
                self.test.config(text="Стоп теста")
                self.note("Говори в микрофон. Тест без записи на диск.")
            except Exception as err:
                self.release()
                messagebox.showerror("Вход", str(err))

    def switch(self):
        if self.busy:
            return
        voice = self.role == "director"
        self.role = "voice" if voice else "director"
        self.event("role")
        self.role_btn.config(
            text="Рассказчик  ·  Tab" if voice else "Режиссёр  ·  Tab",
            bg="#f8c271" if voice else PANEL,
            fg=BG if voice else LIGHT,
        )
        self.note(
            "Закадровая речь" if voice else "Монтажные указания — только для редактора"
        )

    def record(self):
        if self.busy or not self.folder:
            return self.note("Выбери папку с видео")
        if self.testing:
            self.release()
        new = not self.stream
        if new:
            try:
                self.connect(False)
            except Exception as err:
                self.release()
                return messagebox.showerror("Микрофон", str(err))
        self.recording = not self.recording
        self.event(("record" if new else "resume") if self.recording else "pause")
        self.rec.config(
            text="Ⅱ Пауза  R" if self.recording else "● Продолжить R",
            bg="#ff8479" if self.recording else GREEN,
        )
        self.note("Запись микрофона" if self.recording else "Микрофон на паузе")

    def report(self, label, value):
        self.pending.put(("progress", label, value))

    def flights(self):
        if self.busy or self.stream or self.testing:
            return
        name = filedialog.askdirectory(title="Коптер · поиск видео во всех подпапках")
        if not name:
            return

        def scan():
            paths = []
            for p in Path(name).rglob("*"):
                if self.cancel.is_set():
                    raise InterruptedError("Поиск остановлен")
                if p.suffix.lower() in VIDEO and p.is_file():
                    paths.append(p)
            if not paths:
                raise ValueError("Видео не найдено")
            return Path(name), sorted(paths, key=lambda p: [
                int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", str(p))
            ])

        self.task("flight_files", scan)

    def flight_options(self, base, paths):
        dialog = tk.Toplevel(self.root)
        dialog.title("Плавные пролёты")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=18)
        body.pack()
        names = [str(p.relative_to(base)) for p in paths]
        first, last = [ttk.Combobox(body, values=names, width=52, state="readonly")
                       for _ in range(2)]
        first.current(0)
        last.current(len(paths) - 1)
        seconds = tk.StringVar(value="6")
        count = tk.StringVar(value=str(len(paths)))
        slow = tk.BooleanVar(value=True)
        for i, (label, field) in enumerate([
            ("Первый файл", first), ("Последний включительно", last),
            ("Секунд из исходника", ttk.Entry(body, textvariable=seconds)),
            ("Максимум планов", ttk.Entry(body, textvariable=count)),
        ]):
            ttk.Label(body, text=label).grid(row=i, column=0, sticky="w", padx=6, pady=6)
            field.grid(row=i, column=1, sticky="ew")
        ttk.Checkbutton(body, text="Замедлить 60 к/с вдвое · экспорт 30 к/с",
                        variable=slow).grid(row=4, columnspan=2, sticky="w", pady=6)
        ttk.Label(body, text="По одному ровному фрагменту из каждого подходящего файла, по порядку."
                  ).grid(row=5, columnspan=2, sticky="w", pady=6)

        grade = tk.BooleanVar(value=True)
        ttk.Checkbutton(body, text="Цвет Б · обычное SDR-видео коптера (отключи для Log)",
                        variable=grade).grid(row=6, columnspan=2, sticky="w", pady=6)

        def start():
            a, b = first.current(), last.current()
            try:
                duration, maximum = int(seconds.get()), int(count.get())
                if b < a or not 3 <= duration <= 120 or maximum < 1:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Пролёты", "Проверь порядок файлов, длину от 3 до 120 с и число планов от 1.", parent=dialog)
                return
            half, color = slow.get(), grade.get()
            dialog.destroy()
            folder = PROJECTS / datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")

            def worker():
                from drone_motion import build

                return build(paths[a:b+1], folder, duration, maximum, self.report,
                             self.cancel, slow=half, grade=color)

            self.task("flights", worker)

        ttk.Button(body, text="Найти пролёты и создать проект", command=start).grid(
            row=7, columnspan=2, sticky="ew", pady=(10, 0)
        )
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.grab_set()
        self.note("Выбери границы сюжета")

    def task(self, action, worker):
        self.busy = True
        self.player.set_pause(1)
        self.cancel.clear()
        self.persist()
        self.progress["value"] = 0
        self.note("Подготовка…")

        def run():
            try:
                self.pending.put((action, worker()))
            except Exception as err:
                self.pending.put(("error", str(err)))

        threading.Thread(target=run).start()

    def finish(self):
        if self.busy or not self.folder:
            return
        self.release()
        if not self.samples:
            return self.note("Нет записи. Можно собрать видео без голоса.")
        self.task("notes", lambda: recognize(self.folder, self.report))

    def export(self):
        if self.busy or not self.folder:
            return
        if self.stream:
            return self.note("Останови тест или заверши запись")
        if not self.project["cuts"] and not self.project.get("review"):
            return self.note("Задай I и O, затем нажми Enter")
        mix = self.project.get("source_audio")
        if (
            mix
            and mix["cuts"] != self.project["cuts"]
            and not messagebox.askyesno(
                "Изменился монтаж",
                "Старая фонограмма привязана к прежним сценам. Собрать новую версию с исходным звуком фрагментов без старой фонограммы?",
            )
        ):
            return
        self.persist()
        snapshot = deepcopy(self.project)
        self.task(
            "film", lambda: render(self.folder, snapshot, self.report, self.cancel)
        )

    def tick(self):
        self.root.after(50, self.tick)
        if self.stream and not self.stream.active:
            self.release()
            self.note(self.warning or "Прерван вход микрофона. Проверь подключение.")
        if self.warning and self.stream:
            self.note(self.warning)
        level = min(8, int((self.level / 32768) ** 0.5 * 12))
        self.meter.config(
            text=clock(self.samples * 1000 // self.project.get("rate", 48000))[:8]
            + "  "
            + "▮" * level
            + "·" * (8 - level),
            fg="#ff8479" if self.recording else LIGHT,
        )
        self.level = 0
        if self.path and not self.busy:
            self.apply_seek()
            pos, duration = self.pos(), self.length()
            if self.cut_index is None:
                self.timeline.show(self.index, pos, duration)
                self.readout.config(text=clock(pos) + " / " + clock(duration))
            else:
                self.timeline.show(self.cut_index, pos, duration)
                self.readout.config(text=clock(self.film_pos()) + " / " + clock(self.timeline.times[-1]))
            if self.recording and self.samples - self.last >= self.project["rate"] // 4:
                self.event("view")
                self.last = self.samples
            ended = self.player.get_state() == vlc.State.Ended
            if self.cut_index is not None and pos >= self.clip.end and not self.target:
                ended = True
            if ended and not self.finished and not self.timeline.dragging:
                self.finished = True
                self.event("ended", self.clip.end or duration)
                if self.cut_index is not None or self.auto.get():
                    self.move(1)
            if self.player.get_state() == vlc.State.Error:
                self.note("VLC не открыл видео. Проверь путь и доступ к диску.")
        while not self.pending.empty():
            kind, *args = self.pending.get()
            if kind == "progress":
                self.note(f"{args[0]}    ·    {args[1]:.0f}%")
                self.progress["value"] = args[1]
                continue
            if kind == "meta":
                gen, info = args
                if gen == self.generation:
                    self.info = info
                    self.meta.config(
                        text=info.get("error", "")[:90]
                        if "error" in info
                        else "Фотография" if info.get("photo")
                        else f"{info['width']} × {info['height']}  ·  {info['fps']:.2f} к/с  ·  {info['codec']}\n"
                        + (info["date"] or "Дата не указана")
                        + ("  ·  HDR" if info["hdr"] else "")
                    )
                continue
            self.busy = False
            if kind == "flight_files":
                self.flight_options(*args[0])
            elif kind == "flights":
                folder, data, errors = args[0]
                self.activate(folder, data)
                self.progress["value"] = 100
                self.note(
                    f"Пролёты · планов {len(data['cuts'])} · пропущено из-за ошибок {errors}"
                    " · Файлы → flights.html"
                )
            elif kind in ("scan", "review"):
                folder = PROJECTS / datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
                folder.mkdir()
                data = dict(version=1, files=args[0], cuts=[], voices=[], rate=48000)
                if kind == "review":
                    data.update(review=args[0][0], narrate=True)
                self.activate(folder, data)
                if kind == "review" and self.player.get_media() is not None:
                    self.note(
                        "Разбор MP4 · Только голос без пережатия. Для изменения сцен нажми «Исходники»."
                    )
            elif kind == "error":
                self.note("Операция прервана. Проект сохранён.")
                messagebox.showerror("Рассказы", args[0])
            elif kind == "notes":
                offsets = {
                    t["wav"]: t["offset"] for t in self.project.get("voices", [])
                }
                for t in args[0]:
                    t["offset"] = offsets.get(t["wav"])
                self.project["voices"] = args[0]
                self.persist()
                self.progress["value"] = 100
                self.root.clipboard_clear()
                self.root.clipboard_append(str(self.folder / "notes.md"))
                self.note(
                    f"Путь к notes.md скопирован. Записей рассказчика — {len(args[0])}."
                )
                open_folder(self.folder)
            elif kind == "film":
                dest, count = args[0]
                self.progress["value"] = 100
                self.note(
                    f"Готово. Использовано фрагментов голоса {count} из {len(self.project['voices'])}."
                )
                open_folder(dest)

    def close(self):
        if self.busy:
            return self.note("Дождись завершения обработки или останови экспорт")
        if (
            self.stream
            and not self.testing
            and not messagebox.askyesno(
                "Запись", "Сохранить без расшифровки и закрыть?"
            )
        ):
            return
        self.release()
        self.persist()
        self.player.stop()
        self.player.release()
        self.vlc.release()
        self.root.destroy()


if __name__ == "__main__":
    if not MAC:
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    try:
        Studio(root)
    except Exception as exc:
        messagebox.showerror("Не удалось открыть видеорежим", str(exc))
        raise
    root.mainloop()
