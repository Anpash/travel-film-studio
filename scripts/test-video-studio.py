"""Проверки разделения ролей и монтажа без обращения к микрофону."""

import json
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch
from PIL import Image
import story_video as v
from video_timeline import Clip, locate, thumbnail


class VideoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    @unittest.skipUnless(
        (Path("C:/Program Files/VideoLAN/VLC/libvlc.dll")).exists(), "Нужен VLC x64"
    )
    def test_windows_dialog_path(self):
        from video_studio import Studio

        app = MagicMock()
        app.busy = False
        path = "C:/Съёмки с камеры/Лама.mp4"
        app.files = [path]
        app.player.play.return_value = 0
        with patch("video_studio.threading.Thread"):
            Studio.open_at(app, 0)
        app.vlc.media_new_path.assert_called_once_with(str(Path(path)))
        app.player.play.assert_called_once()
        self.assertEqual(app.path, path)
        app.vlc.media_new_path.return_value = None
        Studio.open_at(app, 0)
        app.player.play.assert_called_once()
        app.player.set_media.assert_called_with(None)

    def test_video_project_directory(self):
        self.assertEqual(v.video_project_directory(self.folder), self.folder / "Video")
        config = self.folder / "video-projects.txt"
        custom = self.folder / "Диск с фильмами" / "Проекты"
        config.write_text(str(custom) + "\n", encoding="utf-8-sig")
        self.assertEqual(v.video_project_directory(self.folder), custom)
        self.assertFalse(custom.exists())
        for value in ("", "relative/path"):
            config.write_text(value, encoding="utf8")
            with self.assertRaises(ValueError):
                v.video_project_directory(self.folder)

    @unittest.skipUnless(v.MAC or Path("C:/Program Files/VideoLAN/VLC/libvlc.dll").exists(), "Нужен VLC")
    def test_video_window(self):
        import tkinter as tk
        from video_studio import Studio
        root = tk.Tk()
        root.withdraw()
        with patch("video_studio.PROJECTS", self.folder), patch("video_studio.sd.RawInputStream") as stream:
            app = Studio(root)
            root.update()
            self.assertFalse(app.recording)
            stream.assert_not_called()
            app.close()

    def test_timeline(self):
        slow = Clip("a.mp4", 1000, 4000, 0.5)
        fast = Clip("a.mp4", 7300, 8300, 2)
        times = [0, slow.duration, slow.duration + fast.duration]
        self.assertEqual(times, [0, 6000, 6500])
        self.assertEqual(locate(times, -500), (0, 0))
        self.assertEqual(locate(times, 6000), (1, 0))
        i, fraction = locate(times, 6125)
        self.assertEqual((slow, fast)[i].position(fraction), 7550)
        self.assertEqual(fast.position(locate(times, 6900)[1]), 8299)
        self.assertEqual(Clip("b.mp4").position(0.75, 12000), 9000)

    @unittest.skipUnless(
        v.MAC or Path("C:/Program Files/VideoLAN/VLC/libvlc.dll").exists(), "Нужен VLC"
    )
    def test_scrub_during_open(self):
        from video_studio import Studio, vlc

        app = Studio.__new__(Studio)
        app.path, app.index, app.cut_index = "а.mp4", 0, None
        app.busy = app.finished = False
        app.info = {"duration": 8000}
        app.target = app.scrub_paused = None
        app.player, app.timeline, app.event = MagicMock(), MagicMock(), MagicMock()
        app.clip = Clip(app.path)
        app.player.get_state.return_value = vlc.State.Opening
        app.scrub(0, 0.1, False)
        app.scrub(0, 0.6, True)
        app.player.set_time.assert_not_called()
        app.player.get_state.return_value = vlc.State.Paused
        app.seek_deadline = float("inf")
        app.player.has_vout.return_value = 0
        app.apply_seek()
        app.player.set_time.assert_not_called()
        app.player.has_vout.return_value = 1
        app.apply_seek()
        app.player.set_time.assert_called_once_with(4800)
        app.player.set_pause.assert_called_once_with(0)
        self.assertIsNone(app.target)
        app.open_at = MagicMock()
        app.scrub(1, 0.75, True)
        app.open_at.assert_called_once_with(1, cut=False, fraction=0.75, paused=True)

    def test_roles(self):
        p = self.folder
        v.save(p / "project.json", dict(rate=48000))
        events = []
        for ms, action, role in [
            (0, "record", "director"),
            (1000, "role", "voice"),
            (2000, "pause", "voice"),
            (2000, "role", "director"),
            (2000, "resume", "director"),
            (3000, "stop", "director"),
        ]:
            events.append(
                dict(
                    ms=ms,
                    action=action,
                    role=role,
                    file="A.mp4",
                    pos=123,
                    recording=action not in ("pause", "stop")
                    and ms != 2000
                    or action == "resume",
                )
            )
        (p / "events.jsonl").write_text("\n".join(map(json.dumps, events)), "utf8")
        (p / "mic.pcm").write_bytes(b"DD" * 48000 + b"VV" * 48000 + b"DD" * 48000)
        for n in ("director-001", "voice-002", "director-003"):
            v.save(
                p / (n + ".json"),
                dict(
                    transcription=[
                        dict(offsets=dict(**{"from": 0, "to": 1000}), text=n)
                    ]
                ),
            )
        with patch.object(v, "execute"), patch.object(v.subprocess, "Popen") as run:
            run.return_value.__enter__.return_value.wait.return_value = 0
            voices = v.recognize(p, lambda *_: None)
        self.assertEqual(len(voices), 1)
        with wave.open(str(p / voices[0]["wav"])) as handle:
            self.assertEqual(handle.readframes(50000), b"VV" * 48000)
        self.assertIn("Режиссёр", (p / "notes.md").read_text("utf8"))
        self.assertIn("Рассказчик", (p / "notes.md").read_text("utf8"))

    def test_render(self):
        p = self.folder
        img = p / "Проверка.jpg"
        Image.new("RGB", (300, 200), "#324754").save(img)
        clip = p / "input.mp4"
        v.execute(
            [
                v.FF,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=480x270:rate=30",
                "-f",
                "lavfi",
                "-i",
                "anullsrc",
                "-t",
                "2",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                clip,
            ]
        )
        self.assertEqual(thumbnail(str(img), 500).size, (96, 54))
        self.assertNotEqual(thumbnail(str(clip), 250).tobytes(),
                            thumbnail(str(clip), 1600).tobytes())
        cut = {
            "file": str(clip),
            "in": 200,
            "out": 1200,
            "volume": 0.5,
            "crop": True,
            "speed": 0.5,
            "title": "Титр",
        }
        still = dict(cut, file=str(img), speed=1, crop=False)
        (p / "mic.pcm").write_bytes(bytes(48000))
        v.write_audio(p / "mic.pcm", 48000, 0, 500, p / "voice-001.wav")
        voice = dict(
            wav="voice-001.wav",
            file=str(clip),
            pos=300,
            offset=None,
            duration=500,
            segments=[{"offsets": {"from": 0, "to": 500}, "text": "Проверка"}],
        )
        project = dict(
            size="Черновик 9:16",
            fps=30,
            rate=48000,
            cuts=[cut, still],
            voices=[voice],
            narrate=True,
        )
        out, count = v.render(p, project, lambda *_: None, threading.Event())
        self.assertEqual(count, 1)
        info = v.probe(out / "film.mp4")
        self.assertEqual(info["width"], 540)
        self.assertTrue(abs(info["duration"] - 3000) < 100)
        self.assertIn("00:00:00,200", (out / "captions.srt").read_text("utf-8-sig"))
        self.assertTrue((out / "assembly.mp4").exists())
        movie = out / "assembly.mp4"
        review = dict(
            project, review=str(movie), cuts=[], voices=[dict(voice, file=str(movie))]
        )
        v.save_project(p, project)
        v.save_project(p, review)
        old = next((p / "Versions").glob("*.json"))
        self.assertEqual(json.loads(old.read_text("utf8")), project)
        dubbed, n = v.render(p, review, lambda *_: None, threading.Event())
        self.assertEqual(n, 1)
        self.assertEqual(v.original_plan(dubbed / "film.mp4"), out / "timeline.json")

        def digest(path):
            return v.execute(
                [
                    v.FF,
                    "-v",
                    "error",
                    "-i",
                    path,
                    "-map",
                    "0:v:0",
                    "-c:v",
                    "copy",
                    "-f",
                    "hash",
                    "-hash",
                    "sha256",
                    "-",
                ]
            )

        self.assertEqual(digest(movie), digest(dubbed / "film.mp4"))
        if v.MAC or Path("C:/Program Files/VideoLAN/VLC/libvlc.dll").exists():
            import tkinter as tk
            from video_studio import Preview, vlc
            root = tk.Tk()
            root.withdraw()
            engine = vlc.Instance("--no-audio", "--quiet", "--no-video-title-show")
            player = engine.media_player_new()
            try:
                preview = Preview(player, root, lambda: dict(width=540, height=960))
                media = engine.media_new_path(str(movie))
                player.set_media(media)
                media.release()
                self.assertEqual(player.play(), 0)
                deadline = time.monotonic() + 10
                while (preview.count < 2 or not preview.photo) and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.025)
                self.assertGreaterEqual(preview.count, 2)
                self.assertIsNotNone(preview.photo)
            finally:
                player.stop()
                player.release()
                engine.release()
                root.destroy()
        with self.assertRaises(ValueError):
            v.render(
                p,
                dict(project, cuts=[dict(cut, file=str(movie))]),
                lambda *_: None,
                threading.Event(),
            )


if __name__ == "__main__":
    unittest.main()
