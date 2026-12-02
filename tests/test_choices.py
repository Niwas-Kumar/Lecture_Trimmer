"""The owner's section choices on the result page (no AI request, no rendering here)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lecture_trimmer.processing import choices as edit


def unit(i, start, end):
    return {"id": i, "start": start, "end": end, "text": f"unit {i}"}


def report():
    """Four sections over 0-400 s: theory with one inner cut, a removed chat,
    a question, and theory again. Videos: theory, questions, combined."""
    units = [unit(1, 0, 50), unit(2, 50, 60), unit(3, 60, 100), unit(4, 100, 150),
             unit(5, 150, 250), unit(6, 250, 400)]
    activities = [
        {"first_id": 1, "last_id": 3, "kind": "theory", "title": "Concept"},
        {"first_id": 4, "last_id": 4, "kind": "nonacademic", "title": "Chat"},
        {"first_id": 5, "last_id": 5, "kind": "questions", "title": "Question"},
        {"first_id": 6, "last_id": 6, "kind": "theory", "title": "Concept 2"},
    ]
    edits = [{"activity_id": 1, "cuts": [{"first_id": 2, "last_id": 2, "category": "nonacademic"}]},
             {"activity_id": 4, "cuts": [{"first_id": 4, "last_id": 4, "category": "nonacademic"}]}]
    keep = lambda *spans: [{"start": a, "end": b} for a, b in spans]
    return {"duration": 400, "mode": "balanced", "cut_style": "smooth", "units": units,
            "activities": activities, "passage_edits": edits,
            "outputs": {"theory": {"keep": keep((0, 50), (60, 100), (250, 400)), "status": "ready"},
                        "questions": {"keep": keep((150, 250)), "status": "ready"},
                        "combined": {"keep": keep((0, 50), (60, 100), (150, 400)), "status": "ready"}}}


def spans(plan):
    return {k: [(r.start, r.end) for r in v] for k, v in plan.items()}


class ChoiceTests(unittest.TestCase):
    def plan(self, raw, rep=None):
        rep = rep or report()
        return spans(edit.apply_choices(rep, edit.clean_choices(rep, raw)))

    def test_no_choices_is_exactly_the_ai_plan(self):
        rep = report()
        self.assertEqual(self.plan({}), {k: [(r["start"], r["end"]) for r in v["keep"]] for k, v in rep["outputs"].items()})

    def test_remove_takes_the_section_out_of_every_video(self):
        plan = self.plan({"sections": {"5": "remove"}})
        self.assertEqual(plan["questions"], [])
        self.assertEqual(plan["combined"], [(0, 50), (60, 100), (250, 400)])
        self.assertEqual(plan["theory"], [(0, 50), (60, 100), (250, 400)])

    def test_adding_a_removed_section_brings_all_of_it(self):
        plan = self.plan({"sections": {"4": "theory"}})
        self.assertEqual(plan["theory"], [(0, 50), (60, 150), (250, 400)])
        self.assertEqual(plan["combined"], [(0, 50), (60, 400)])
        self.assertEqual(plan["questions"], [(150, 250)])

    def test_moving_a_section_keeps_its_inner_cuts(self):
        plan = self.plan({"sections": {"1": "questions"}})
        self.assertEqual(plan["questions"], [(0, 50), (60, 100), (150, 250)])
        self.assertEqual(plan["theory"], [(250, 400)])
        self.assertEqual(plan["combined"], [(0, 50), (60, 100), (150, 400)])

    def test_put_back_a_cut_inside_a_kept_section(self):
        plan = self.plan({"restored_cuts": [[1, 0]]})
        self.assertEqual(plan["theory"], [(0, 100), (250, 400)])
        self.assertEqual(plan["combined"], [(0, 100), (150, 400)])
        self.assertEqual(plan["questions"], [(150, 250)])

    def test_put_back_follows_a_moved_section_and_is_ignored_for_a_removed_one(self):
        plan = self.plan({"sections": {"1": "questions"}, "restored_cuts": [[1, 0]]})
        self.assertEqual(plan["questions"], [(0, 100), (150, 250)])
        cleaned = edit.clean_choices(report(), {"sections": {"1": "remove"}, "restored_cuts": [[1, 0]]})
        self.assertEqual(cleaned["restored_cuts"], [])

    def test_choices_come_from_this_lecture_only(self):
        rep = report()
        for bad in ({"sections": {"99": "remove"}}, {"sections": {"1": "delete"}}, {"sections": {"x": "remove"}},
                    {"restored_cuts": [[1, 5]]}, {"restored_cuts": [["a"]]}):
            with self.assertRaises(ValueError, msg=bad):
                edit.clean_choices(rep, bad)
        del rep["outputs"]["theory"], rep["outputs"]["combined"]
        with self.assertRaisesRegex(ValueError, "no theory video"):
            edit.clean_choices(rep, {"sections": {"4": "theory"}})

    def test_added_speech_gets_the_same_dead_air_shortening(self):
        from lecture_trimmer.media.pauses import Pause
        plan = self.plan({"sections": {"4": "questions"}})
        self.assertEqual(plan["questions"], [(100, 250)])
        with patch.object(edit.config, "TIGHTEN_PAUSES", True):
            rep = report()
            shortened = spans(edit.apply_choices(rep, edit.clean_choices(rep, {"sections": {"4": "questions"}}),
                                                 [Pause(110, 130)]))
        self.assertLess(sum(b - a for a, b in shortened["questions"]), 150)


class RemakeTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        self.video = root / "source.mp4"
        self.video.write_bytes(b"video")
        self.rep = report()
        self.rep.update(source=str(self.video), video="Lecture 1.mp4")
        for kind, item in self.rep["outputs"].items():
            item["path"] = str(root / f"Lecture 1_{kind}.mp4")
            Path(item["path"]).write_bytes(b"old")
        self.path = root / "analysis.json"
        self.path.write_text(json.dumps(self.rep), encoding="utf-8")

    def tearDown(self):
        self.dir.cleanup()

    def remake(self, raw):
        made = []
        def fake_export(video, ranges, out, **kw):
            made.append((out.name.split("_")[1], [(r.start, r.end) for r in ranges]))
            out.write_bytes(b"new")
            return {"path": str(out), "duration": sum(r.end - r.start for r in ranges), "status": "ready"}
        with patch("lecture_trimmer.processing.pipeline.export_output", fake_export), \
             patch("lecture_trimmer.media.cutter.select_encoder", return_value="libx264"), \
             patch("lecture_trimmer.media.pauses.detect_pauses", return_value=([], -30)):
            result = edit.remake_videos(self.path, raw)
        return result, made

    def test_only_changed_videos_are_made_and_the_ai_plan_is_kept(self):
        result, made = self.remake({"sections": {"5": "remove"}})
        self.assertEqual(sorted(kind for kind, _ in made), ["combined"])  # theory unchanged, questions now empty
        self.assertEqual(result["outputs"]["questions"]["status"], "no_matching_content")
        self.assertEqual(result["outputs"]["theory"]["path"], self.rep["outputs"]["theory"]["path"])
        self.assertEqual(result["ai_keep"]["questions"], [{"start": 150, "end": 250}])
        self.assertEqual(result["user_choices"]["sections"], {"5": "remove"})
        self.assertFalse(Path(self.rep["outputs"]["combined"]["path"]).exists())  # replaced, old file removed
        # Undo all: the AI plan comes back from the saved copy.
        result, made = self.remake({})
        self.assertEqual(sorted(kind for kind, _ in made), ["combined", "questions"])
        self.assertEqual(result["outputs"]["questions"]["keep"], [{"start": 150.0, "end": 250.0}])
        self.assertEqual(len(result["user_edits"]), 2)

    def test_missing_source_is_refused_before_any_work(self):
        self.video.unlink()
        with self.assertRaisesRegex(ValueError, "no longer saved"):
            self.remake({"sections": {"5": "remove"}})


if __name__ == "__main__":
    unittest.main()
