import tempfile
import unittest
from unittest.mock import patch
from stories import *


class TestStories(unittest.TestCase):
    def test_jpeg_without_photoshop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = root / "вид.jpg"
            exif = Image.Exif()
            exif[274] = 6
            Image.new("RGB", (3000, 1500), "blue").save(img, exif=exif)
            original = img.read_bytes()
            export_jpeg([img], root / "out", lambda *args: None)
            with Image.open(root / "out" / img.name) as im:
                self.assertEqual(im.size, (1280, 2560))
                self.assertFalse(im.getexif())
            self.assertEqual(original, img.read_bytes())

    def test_heif(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("1.HEIC", "2.heif"):
                Image.new("RGB", (96, 128), "red").save(folder / name, format="HEIF")
            self.assertEqual([p.name for p in photos(folder)], ["1.HEIC", "2.heif"])
            for p in photos(folder):
                prepare_heif(p, folder / "export.tif")
                with Image.open(folder / "export.tif") as im:
                    self.assertEqual(im.size, (96, 128))
                    self.assertGreater(im.getpixel((0, 0))[0], 200)

    def test_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for n in range(5000):
                (base / f"{n}.jpg").touch()
            files = photos(base)
            self.assertEqual(len(files), 5000)
            self.assertEqual(files[10].name, "10.jpg")
            root = tk.Tk()
            self.addCleanup(root.destroy)
            app = Stories(root)
            root.update()
            app.files = files
            app.visible = "0.jpg"
            with patch("stories.SESSIONS", base), patch("stories.sd.RawInputStream"), patch("stories.sd.query_devices", return_value={"name":"Test"}):
                app.inputs = {"Test": (7, "MME")}
                app.device.set("Test")
                app.mic_test()
                app.capture(array.array("h", [1024, -8192]), 2, None, None)
                self.assertEqual(app.peak, 8192)
                self.assertIsNone(app.folder)
                self.assertEqual(app.samples, 0)
                self.assertEqual(sd.RawInputStream.call_args.kwargs["device"], 7)
                app.mic_test()
                self.assertFalse(app.testing)
                app.mic_test()
                app.start_pause()
                self.assertFalse(app.testing)
                self.assertEqual(sd.RawInputStream.call_args.kwargs["device"], 7)
                app.toggle()
                app.capture(bytes(32000), RATE, None, None)
                app.start_pause()
                app.capture(bytes(32000), RATE, None, None)
                app.start_pause()
                app.display(app.generation, "1.jpg", Image.new("RGB",(10,10)))
                app.set_cover()
                app.capture(bytes(32000), RATE, None, None)
                app.release()
            self.assertEqual(app.samples, RATE * 2)
            export(app.folder, [{"offsets":{"from":100,"to":1500},"text":"Вуокса"}])
            result = (app.folder/"story.md").read_text("utf8")
            self.assertIn("0.jpg → 1.jpg", result)
            self.assertIn("Обложка — 1.jpg", result)
            with self.assertRaises(ValueError):
                transcribe(app.folder)


if __name__ == "__main__":
    unittest.main()
