"""Лента исходников и монтажа. Все позиции плеера — в мс исходного файла."""

import bisect
import math
import queue
import threading
import tkinter as tk
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk

from PIL import Image, ImageTk

from stories import BG, GREEN, LIGHT, PANEL
from story_video import FF, PHOTO, clock, execute, probe

W, H = 96, 54
TOP = 23


@dataclass(frozen=True)
class Clip:
    file: str
    start: int = 0
    end: int = 0  # Длину целого исходника узнаём при просмотре.
    speed: float = 1
    volume: float = 1

    @classmethod
    def from_cut(cls, cut):
        return cls(cut["file"], cut["in"], cut["out"], cut["speed"], cut["volume"])

    @property
    def duration(self):
        return (self.end - self.start) / self.speed

    def position(self, fraction, length=0):
        end = self.end or length
        return max(self.start, min(end - 1, self.start + int((end - self.start) * fraction)))


def locate(edges, value):
    """На стыке выбираем следующий отрезок, на правом краю — конец последнего."""
    value = max(0, min(value, edges[-1]))
    i = min(len(edges) - 2, bisect.bisect_right(edges, value) - 1)
    return i, (value - edges[i]) / max(1, edges[i + 1] - edges[i])


def thumbnail(path, ms):
    args = [FF, "-v", "error", "-nostdin", "-threads", "2"]
    if ms and Path(path).suffix.lower() not in PHOTO:
        args += ["-ss", f"{ms / 1000:.3f}"]
    data = execute(args + [
        "-i", path, "-map", "0:V:0", "-frames:v", "1",
        "-vf", f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ], timeout=15)
    return Image.frombytes("RGB", (W, H), data)


def read_frame(results, generation, key, length):
    path, start, end, cell, count, width = key
    try:
        if not end and length is None:
            length = probe(path)["duration"]
        span = (end or length) - start
        ms = start + int(span * (cell + 0.5) / count)
        image = thumbnail(path, ms)
        left = (W - width) // 2
        image = image.crop((left, 0, left + width, H))
    except Exception:
        image = None
    results.put((generation, key, length or 0, image))


class Timeline:
    def __init__(self, parent, switch, seek):
        self.seek = seek
        self.clips = []
        self.edit = False
        self.index = self.offset = self.pos = self.generation = 0
        self.zoom = 1
        self.dragging = self.loading = False
        self.preview = None
        self.lengths = {}
        self.cache = OrderedDict()
        self.visible = {}
        self.results = queue.Queue()

        area = tk.Frame(parent, bg=BG)
        area.pack(fill="x", padx=8, pady=(3, 0))
        left = tk.Frame(area, bg=BG)
        left.pack(side="left", padx=(0, 5))

        def button(frame, text, cmd):
            b = tk.Button(frame, text=text, command=cmd, bg=PANEL, fg=LIGHT,
                          activebackground=GREEN, activeforeground=BG,
                          font=("Segoe UI", 9), relief="flat", bd=0, takefocus=False,
                          padx=6, pady=2)
            b.pack(side="left" if frame != left else "top", fill="x", expand=True,
                   padx=1, pady=1)
            return b

        self.sources = button(left, "Исходники", lambda: switch(False))
        self.cuts = button(left, "Монтаж", lambda: switch(True))
        tools = tk.Frame(left, bg=BG)
        tools.pack(fill="x")
        button(tools, "−", lambda: self.scale(0.5))
        button(tools, "К точке", self.center)
        button(tools, "+", lambda: self.scale(2))
        self.canvas = c = tk.Canvas(area, bg=PANEL, height=TOP + H + 2,
                                    highlightthickness=0, cursor="hand2", takefocus=False)
        c.pack(fill="both", expand=True)
        self.scroll = ttk.Scrollbar(area, orient="horizontal", command=self.scroll_to,
                                    takefocus=False)
        self.scroll.pack(fill="x")
        c.bind("<Configure>", lambda _: self.layout())
        c.bind("<MouseWheel>", self.wheel)
        c.bind("<ButtonPress-1>", self.press)
        c.bind("<B1-Motion>", self.motion)
        c.bind("<ButtonRelease-1>", self.release)
        c.bind("<Motion>", self.hover)
        c.bind("<Leave>", lambda _: c.delete("hover"))
        self.set_track([], False, 0)

    def reset(self):
        self.generation += 1
        self.lengths.clear()
        self.cache.clear()
        self.zoom = 1

    def cut_count(self, count):
        self.cuts.config(text=f"Монтаж  ·  {count}", state="normal" if count else "disabled")

    def set_track(self, clips, edit, count, index=0):
        self.clips, self.edit, self.index = clips, edit, index
        self.offset = self.pos = 0
        self.times = [0]
        if edit:
            for clip in clips:
                self.times.append(self.times[-1] + clip.duration)
        self.cut_count(count)
        for b, active in ((self.sources, not edit), (self.cuts, edit)):
            b.config(bg=GREEN if active else PANEL, fg=BG if active else LIGHT)
        self.layout()

    def layout(self):
        self.width = max(1, self.canvas.winfo_width())
        self.edges = [0]
        if self.clips:
            # В папке ширина стабильна, даже пока неизвестны длины дальних файлов.
            unit = max(3 * W, self.width / len(self.clips))
            scale = max(W / 4000, self.width / max(1, self.times[-1]))
            for clip in self.clips:
                size = clip.duration * scale if self.edit else unit
                self.edges.append(self.edges[-1] + max(W, round(size * self.zoom)))
        self.center()

    def scale(self, factor):
        self.zoom = min(32, max(0.25, self.zoom * factor))
        self.layout()

    def x(self):
        i = self.index
        clip = self.clips[i]
        length = clip.end or self.lengths.get(clip.file, 0)
        fraction = (self.pos - clip.start) / max(1, length - clip.start)
        return self.edges[i] + round((self.edges[i+1] - self.edges[i] - 1)
                                     * min(1, max(0, fraction)))

    def center(self):
        self.pan(self.x() - self.width // 2 if self.clips else 0)

    def scroll_to(self, action, amount, unit=None):
        if action == "moveto":
            self.pan(float(amount) * self.edges[-1])
        else:
            self.pan(self.offset + int(amount) * (self.width * 0.85 if unit == "pages" else W))

    def wheel(self, e):
        if e.state & 4:
            self.scale(2 if e.delta > 0 else 0.5)
        else:
            self.pan(self.offset - (1 if e.delta > 0 else -1) * 2 * W)
        return "break"

    def pan(self, offset):
        self.offset = max(0, min(round(offset), self.edges[-1] - self.width))
        self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        self.visible.clear()
        total = max(self.width, self.edges[-1])
        self.scroll.set(self.offset / total, (self.offset + self.width) / total)
        if not self.clips:
            c.create_text(self.width // 2, (TOP + H) // 2, fill=LIGHT,
                          text="Открой папку с видео, проект или MP4")
            return
        first = locate(self.edges, self.offset)[0]
        for i in range(first, len(self.clips)):
            x = self.edges[i] - self.offset
            if x >= self.width:
                break
            clip = self.clips[i]
            w = self.edges[i + 1] - self.edges[i]
            accent = GREEN if i == self.index else "#40515b"
            c.create_rectangle(x, 0, x+w-1, TOP+H+1, fill=BG, outline=accent, width=2)
            count = math.ceil((w - 4) / W)
            step = (w - 4) / count
            for j in range(max(0, int(-x / step)), count):
                left = x + 2 + round(j * step)
                if left >= self.width:
                    break
                width = round((j + 1) * step) - round(j * step)
                key = (clip.file, clip.start, clip.end, j, count, width)
                if Path(clip.file).suffix.lower() in PHOTO:
                    key = (clip.file, 0, 1, 0, 1, width)
                item = c.create_image(left, TOP, anchor="nw")
                self.visible.setdefault(key, []).append(item)
                if key in self.cache:
                    self.cache.move_to_end(key)
                    self.paint(key, item)
                else:
                    c.create_rectangle(left, TOP, left+width-1, TOP+H-1, outline="",
                                       fill="#273239", tags=f"wait{item}")
            available = x + w - max(x, 0) - 12
            if available > 30:
                title = f"{i+1}   {Path(clip.file).name}"
                if self.edit:
                    stamp = clock(self.times[i])[:8]
                    title = f"{i+1}   {stamp}   {Path(clip.file).name}"
                    if available < 145:
                        title = f"{i+1}   {stamp.removeprefix('00:')}"
                text = title if len(title)*7 <= available else title[:max(1, available//7-1)] + "…"
                c.create_text(max(0, x)+6, TOP//2, anchor="w", fill=accent if i == self.index else LIGHT,
                              text=text, font=("Segoe UI", -13))
        self.marker(self.x() - self.offset)
        self.request()

    def paint(self, key, item):
        c = self.canvas
        c.delete(f"wait{item}")
        image = self.cache[key]
        if image is None:
            x, y = c.coords(item)
            c.create_text(x + key[-1]//2, y + H//2, text="—", fill="#87949c")
        else:
            c.itemconfigure(item, image=image)

    def request(self):
        # Одна задача в работе. При прокрутке сразу переходим к новой области.
        if self.loading:
            return
        for key in self.visible:
            if key not in self.cache:
                self.loading = True
                threading.Thread(target=read_frame, daemon=True, args=(
                    self.results, self.generation, key, self.lengths.get(key[0])
                )).start()
                self.canvas.after(40, self.collect)
                break

    def collect(self):
        try:
            gen, key, length, image = self.results.get_nowait()
        except queue.Empty:
            self.canvas.after(40, self.collect)
            return
        self.loading = False
        if gen == self.generation:
            if not key[2]:
                self.lengths.setdefault(key[0], length)
            self.cache[key] = ImageTk.PhotoImage(image) if image is not None else None
            if len(self.cache) > 192:
                self.cache.popitem(last=False)
            for item in self.visible.get(key, ()):
                self.paint(key, item)
        self.request()

    def marker(self, x):
        c = self.canvas
        c.delete("head")
        if 0 <= x < self.width:
            c.create_line(x, 0, x, TOP+H+2, fill=BG, width=4, tags="head")
            c.create_line(x, 0, x, TOP+H+2, fill=GREEN, width=2, tags="head")
            c.create_polygon(x-6, 0, x+6, 0, x+6, 6, x, 12, x-6, 6, fill=GREEN, tags="head")

    def show(self, index, pos, length, follow=False):
        if not self.clips or self.dragging:
            return
        if length and not self.edit:
            self.lengths[self.clips[index].file] = length
        previous = self.x()
        changed = index != self.index
        self.index, self.pos = index, pos
        x = self.x()
        on_screen = self.offset <= previous < self.offset + self.width
        if (changed or follow or on_screen) and not self.offset <= x < self.offset + self.width:
            self.pan(x - self.width // 5)
        elif changed:
            self.draw()
        elif x != previous or follow:
            self.marker(x - self.offset)

    def point(self, x):
        return locate(self.edges, self.offset + max(0, min(self.width - 1, x)))

    def hover(self, e):
        if not self.clips:
            return
        c = self.canvas
        c.delete("hover")
        i, fraction = self.point(e.x)
        clip = self.clips[i]
        length = clip.end or self.lengths.get(clip.file)
        text = clock(clip.position(fraction, length)) if length else f"{fraction:.0%}"
        if self.edit:
            text = clock(self.times[i] + clip.duration * fraction) + "   ·   " + text
        size = 244 if self.edit else 108
        x = min(max(0, e.x + 8), self.width - size)
        c.create_rectangle(x, 0, x+size, TOP, fill=GREEN, outline="", tags="hover")
        c.create_text(x+5, TOP//2, text=text, fill=BG, anchor="w",
                      font=("Consolas", -13, "bold"), tags="hover")

    def press(self, e):
        if self.clips:
            self.dragging = True
            self.motion(e)

    def motion(self, e):
        if not self.dragging:
            return
        self.drag_x = e.x
        self.marker(min(self.width - 1, max(0, e.x)))
        self.hover(e)
        if self.preview is None:
            self.preview = self.canvas.after(90, self.scrub)

    def scrub(self):
        self.preview = None
        # За краем окна протягиваем ленту дальше, пока кнопка мыши нажата.
        x = self.drag_x
        if x < 0 or x >= self.width:
            old = self.offset
            self.pan(old + (-W if x < 0 else W))
            self.marker(0 if x < 0 else self.width - 1)
            if old != self.offset:
                self.preview = self.canvas.after(120, self.scrub)
        self.seek(*self.point(x), False)

    def release(self, e):
        if not self.dragging:
            return
        self.dragging = False
        if self.preview is not None:
            self.canvas.after_cancel(self.preview)
            self.preview = None
        self.canvas.delete("hover")
        self.seek(*self.point(e.x), True)
