"""Joining revision videos into one MP4 with chapters (real FFmpeg on tiny clips)."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from lecture_trimmer.processing import oneshot

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def clip(path: Path, seconds: float, size="320x240"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", str(seconds),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", str(path)], check=True)


class PlanTests(unittest.TestCase):
    def test_parts_follow_sheet_order_and_report_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp, "a.mp4"); a.write_bytes(b"x")
            c = Path(tmp, "c.mp4"); c.write_bytes(b"x")
            plan = {"lectures": [{"url": "https://cdn.example/x/A_720p.mp4", "chapter": "Ray", "date": "1 Feb"},
                                 {"url": "https://cdn.example/x/B_720p.mp4", "chapter": "Ray"},
                                 {"url": "https://cdn.example/x/C_720p.mp4?sig=1", "chapter": "Wave"}]}
            parts, missing = oneshot.plan_parts(plan, {"A_720p.mp4": a, "C_720p.mp4": c})
            self.assertEqual([(n, label) for n, label, _p in parts],
                             [(1, "Lecture 1: Ray (1 Feb)"), (3, "Lecture 3: Wave")])
            self.assertEqual(missing, ["Lecture 2: Ray"])

    def test_bad_order_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "o.json"); path.write_text(json.dumps({"lectures": []}))
            with self.assertRaises(oneshot.JoinError):
                oneshot.read_order(path)

    def test_safe_title(self):
        self.assertEqual(oneshot.safe_title('Ray: Optics / "Wave"?'), "Ray Optics Wave")


@unittest.skipUnless(HAVE_FFMPEG, "FFmpeg not installed")
class JoinTests(unittest.TestCase):
    def test_join_with_chapters(self):
        with tempfile.TemporaryDirectory() as tmp:
            one, two = Path(tmp, "1.mp4"), Path(tmp, "2.mp4")
            clip(one, 2); clip(two, 3)
            out = Path(tmp, "out", "Optics one-shot.mp4")
            seen = []
            result = oneshot.join([(1, "Lecture 1: Ray; part=1", one), (2, "Lecture 2: Wave", two)], out,
                                  "Optics", progress=seen.append)
            self.assertTrue(out.is_file())
            self.assertAlmostEqual(result["duration"], 5, delta=0.3)
            data = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(out)],
                                             capture_output=True, text=True, check=True).stdout)
            titles = [c["tags"]["title"] for c in data["chapters"]]
            self.assertEqual(titles, ["Lecture 1: Ray; part=1", "Lecture 2: Wave"])
            self.assertAlmostEqual(float(data["chapters"][1]["start_time"]), 2, delta=0.2)
            self.assertTrue(out.with_suffix(".chapters.txt").read_text(encoding="utf-8").startswith("0:00:00 Lecture 1"))
            self.assertFalse(list(out.parent.glob("*.partial.mp4")))

    def test_different_formats_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            one, two = Path(tmp, "1.mp4"), Path(tmp, "2.mp4")
            clip(one, 1); clip(two, 1, size="640x480")
            with self.assertRaises(oneshot.JoinError):
                oneshot.join([(1, "a", one), (2, "b", two)], Path(tmp, "o.mp4"), "t")


if __name__ == "__main__":
    unittest.main()
