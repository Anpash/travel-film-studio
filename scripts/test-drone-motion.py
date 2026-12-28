"""Синтетические проверки локального анализа без сети и медиатеки."""

import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import numpy as np
from drone_motion import assess, build, motion


def sample(dx=0.7, conf=1):
    return {
        "file": "a.mp4",
        "info": {"duration": 30000},
        "rows": [[dx, 0, 0, 0, conf, 50] for _ in range(360)],
    }


assert not assess(sample(0))["picks"]
assert not assess(sample(conf=0.1))["picks"]
assert not assess(sample(5))["picks"]
assert not assess(dict(sample(), rows=[[0] * 6]))["picks"]
smooth = sample()
assert len(assess(smooth)["picks"]) == 2
smooth["rows"][180][0] = 4
r = assess(smooth)
assert r["labels"][30] == 3 and len(r["picks"]) == 2
assert all(p["end"] <= 14000 or p["start"] >= 16000 for p in r["picks"])
frame = np.random.default_rng(42).integers(0, 255, (180, 320), dtype=np.uint8)
x, y, _, _, conf, _ = motion(frame, np.roll(frame, 2, axis=1))
assert abs(x - 2) < 0.1 and abs(y) < 0.1 and conf > 0.5
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    a, b = [str(root / name) for name in ("one.mp4", "two.mp4")]
    with patch(
        "drone_motion.analyze",
        side_effect=[
            dict(sample(), file=a, info={"duration": 30000, "fps": 60}),
            ValueError("bad"),
            dict(sample(), file=b),
        ],
    ):
        folder, j, errors = build(
            [a, "bad", b], root, 10, 2, lambda *_: None, threading.Event(), slow=True
        )
        assert [c["speed"] for c in j["cuts"]] == [0.5, 1]
        assert j["drone_grade"] and all(c["grade"] == "lama-b" for c in j["cuts"])
        assert errors == 1 and [c["file"] for c in j["cuts"]] == [a, b]
        assert all(
            (folder / name).exists()
            for name in ["flights.html", "flights.json", "project.json"]
        )
print("Drone tests OK")
