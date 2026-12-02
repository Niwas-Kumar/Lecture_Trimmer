"""Revision one-shot: key-question choice and program safety rules (AI mocked)."""
import unittest
from unittest.mock import patch

from lecture_trimmer.media.pauses import Pause
from lecture_trimmer.models import ActivityKind, ActivityRole, KeepRange
from lecture_trimmer.processing import revision
from lecture_trimmer.processing.lesson_planner import plan_activities
import lecture_trimmer.analysis.lesson_classifier as lessons
from test_lessons import activity, edit, intervals, units


def lecture():
    # 0-1 recap, 2-5 concept, 6-8 task A, 9-11 task B (same type), 12-13 concept,
    # 14-15 short task inside theory, 16-17 concept
    acts = [activity(0, 1, role=ActivityRole.RECAP),
            activity(2, 5),
            activity(6, 8, ActivityKind.QUESTIONS),
            activity(9, 11, ActivityKind.QUESTIONS),
            activity(12, 13),
            activity(14, 15, ActivityKind.QUESTIONS),
            activity(16, 17)]
    return units(18), acts


def answer(labels):
    """labels: {activity_id: (category, importance)}"""
    return revision.RevisionPicks(picks=[
        revision.RevisionPick(activity_id=k, category=c, importance=i, question_type=f"type {k}", reason="test")
        for k, (c, i) in labels.items()])


class RevisionTests(unittest.TestCase):
    def pick(self, acts, source, reply=None, error=None):
        with patch.object(revision, "_client", return_value=(object(), "gemini")),              patch.object(revision, "_ask", side_effect=error, return_value=reply):
            warnings = []
            keep, report = revision.pick_revision_activities(source, acts, warnings=warnings)
        return keep, report, warnings

    def test_few_key_questions_and_no_previous_class_recap(self):
        source, acts = lecture()
        keep, report, _ = self.pick(acts, source, answer({
            0: ("previous_class_recap", 3), 6: ("new_formula", 4), 9: ("repeat", 3), 14: ("new_formula", 2)}))
        # 80 s of theory allows one question; the 20 s question between two theory passages is added back.
        self.assertEqual(keep, {2, 6, 12, 14, 16})
        self.assertEqual(report["questions_kept_seconds"], 50.0)
        plans, _ = plan_activities(source, lessons.make_labels(source, acts, [edit(a.first_id) for a in acts]),
                                   180, padding=0, bridge_seconds=0, revision_ids=keep)
        self.assertEqual(intervals(plans["revision"]), [(20, 90), (120, 180)])
        self.assertEqual(intervals(plans["combined"]), [(0, 180)])  # other videos unchanged (recap stays there)

    def test_budget_keeps_only_the_most_important(self):
        source, acts = lecture()
        keep, report, _ = self.pick(acts, source, answer({
            0: ("chapter_summary", 3), 6: ("new_type", 4), 9: ("explains_theory", 5), 14: ("quiz_poll", 3)}))
        self.assertIn(9, keep)
        self.assertNotIn(6, keep)
        self.assertNotIn(14, keep)  # a quiz is never added back, even inside theory
        self.assertIn(0, keep)      # chapter summary recap kept
        self.assertEqual(next(p for p in report["picks"] if p["activity_id"] == 6)["reason"],
                         "over this lecture's question budget")

    def test_second_essential_question_added_slightly_over_time_share(self):
        source, acts = lecture()
        labels = answer({0: ("previous_class_recap", 3), 6: ("new_type", 4), 9: ("new_formula", 4),
                         14: ("quiz_poll", 3)})
        # 80 s of theory, budget of two questions; 15% (12 s) blocks the second 30 s question.
        with patch.object(revision, "THEORY_SECONDS_PER_QUESTION", 40):
            with patch.object(revision, "SECOND_QUESTION_SHARE", 0.8):   # 64 s: 60 s fits
                keep, report, _ = self.pick(acts, source, labels)
            self.assertTrue({6, 9} <= keep)
            self.assertIn("second essential", next(p for p in report["picks"] if p["activity_id"] == 9)["reason"])
            with patch.object(revision, "SECOND_QUESTION_SHARE", 0.5):   # 40 s: does not fit
                keep, _, _ = self.pick(acts, source, labels)
            self.assertIn(6, keep)
            self.assertNotIn(9, keep)
        # A one-question budget never gets a second question.
        with patch.object(revision, "SECOND_QUESTION_SHARE", 0.8):
            keep, _, _ = self.pick(acts, source, labels)
        self.assertNotIn(9, keep)

    def test_homework_dpp_assignment_never_kept(self):
        source, acts = lecture()
        acts[2].title = "DPP 3 Question 4"
        keep, _, _ = self.pick(acts, source, answer({
            0: ("previous_class_recap", 1), 6: ("new_formula", 5), 9: ("homework_dpp_assignment", 5),
            14: ("pyq_practice", 2)}))
        self.assertFalse({6, 9, 14} & keep)

    def test_failed_choice_keeps_every_question(self):
        source, acts = lecture()
        keep, report, warnings = self.pick(acts, source, error=RuntimeError("down"))
        self.assertEqual(keep, {0, 2, 6, 9, 12, 14, 16})
        self.assertEqual(report["source"], "fallback_keep_all")
        self.assertTrue(warnings)

    def test_question_needed_by_kept_theory_comes_back(self):
        source, acts = lecture()
        acts[6].depends_on = [9]
        keep, report, _ = self.pick(acts, source, answer({
            0: ("previous_class_recap", 1), 6: ("new_formula", 4), 9: ("repeat", 2), 14: ("new_formula", 2)}))
        self.assertIn(9, keep)
        self.assertIn("needed by", next(p for p in report["picks"] if p["activity_id"] == 9)["reason"])

    def test_other_chapter_homework_session_is_left_out(self):
        source, acts = lecture()
        reply = answer({0: ("previous_class_recap", 1), 6: ("new_formula", 5), 9: ("repeat", 2),
                        14: ("new_formula", 2)})
        reply.outside_scope = [2, 6]   # earlier chapter's homework discussion, theory included
        keep, report, _ = self.pick(acts, source, reply)
        self.assertFalse({2, 6} & keep)
        self.assertEqual(report["outside_scope_ids"], [2, 6])
        self.assertIn(12, keep)

    def test_unknown_outside_scope_id_is_rejected(self):
        source, acts = lecture()
        reply = answer({0: ("previous_class_recap", 1), 6: ("new_formula", 4), 9: ("repeat", 2),
                        14: ("new_formula", 2)})
        reply.outside_scope = [99]
        validate = {}
        def capture(client, backend, contents, system, schema, key, check):
            validate["check"] = check
            return reply
        with patch.object(revision, "_client", return_value=(object(), "gemini")), \
             patch.object(revision, "_ask", side_effect=capture):
            revision.pick_revision_activities(source, acts)
        with self.assertRaises(ValueError):
            validate["check"](reply)

    def test_short_fragments_join_their_nearer_neighbour(self):
        ranges = [KeepRange(start=0, end=30), KeepRange(start=33, end=34.5), KeepRange(start=50, end=80),
                  KeepRange(start=100, end=101)]
        joined, seconds = revision.join_short_fragments(ranges, 2.0, 8.0)
        self.assertEqual([(r.start, r.end) for r in joined], [(0, 34.5), (50, 80), (100, 101)])
        self.assertEqual(seconds, 3)

    def test_without_revision_no_revision_plan(self):
        source, acts = lecture()
        plans, _ = plan_activities(source, lessons.make_labels(source, acts, [edit(a.first_id) for a in acts]),
                                   180, padding=0)
        self.assertNotIn("revision", plans)

    def test_candidate_pauses_are_inside_kept_ranges(self):
        pauses = [Pause(10, 20), Pause(30, 32), Pause(95, 105)]
        found = revision.candidate_pauses([KeepRange(start=0, end=50)], pauses, 5)
        self.assertEqual(found, [Pause(10, 20)])


if __name__ == "__main__":
    unittest.main()
