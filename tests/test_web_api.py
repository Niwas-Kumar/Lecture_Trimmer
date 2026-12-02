"""Batch job engine and web API (no AI calls; a fake pipeline exercises the stages)."""
import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import lecture_trimmer.config as config
from lecture_trimmer.processing.job_control import check_cancelled
from lecture_trimmer.server.api import mount_web
from lecture_trimmer.server.jobs import JobStore, Scheduler


class FakePipeline:
    """Walks through every stage like process_video and records stage overlap."""

    def __init__(self, video, seconds=0.15, fail=False):
        self.video, self.seconds, self.fail = video, seconds, fail
        self.active = {stage: 0 for stage in ("prepare", "transcribe", "analyse", "render")}
        self.peak = dict(self.active)
        self.lock = threading.Lock()
        self.calls = 0

    def __call__(self, path, *, stage_gate, progress, on_result, owner_id, **options):
        with self.lock:
            self.calls += 1
        for stage in self.active:
            with stage_gate(stage):
                with self.lock:
                    self.active[stage] += 1
                    self.peak[stage] = max(self.peak[stage], self.active[stage])
                try:
                    for _ in range(3):
                        check_cancelled()
                        time.sleep(self.seconds / 3)
                    progress(0.5, f"{stage} half way")
                finally:
                    with self.lock:
                        self.active[stage] -= 1
        if self.fail:
            raise RuntimeError("boom")
        report = {"status": "complete", "duration": 3600, "report_path": None, "source": None,
                  "outputs": {"questions": {"status": "ready", "duration": 60, "path": str(self.video)}},
                  "ai_usage": {"reported_cost_inr": "20.0"}}
        on_result(report)
        return report


def wait_until(predicate, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.video = self.root / "lecture.mp4"
        self.video.write_bytes(b"video")

    def tearDown(self):
        self.dir.cleanup()

    def test_lectures_run_as_an_assembly_line_with_one_render_at_a_time(self):
        fake = FakePipeline(self.video)
        scheduler = Scheduler(JobStore(self.root / "jobs"), runner=fake,
                              limits={"prepare": 2, "transcribe": 2, "analyse": 3, "render": 1})
        jobs = [scheduler.submit("me", self.video, f"l{i}.mp4", {}) for i in range(4)]
        self.assertTrue(wait_until(lambda: all(j.status == "complete" for j in jobs)), [j.status for j in jobs])
        self.assertEqual(fake.peak["render"], 1)
        self.assertGreaterEqual(fake.peak["analyse"], 2)  # Analyses overlapped.
        self.assertLessEqual(fake.peak["transcribe"], 2)
        self.assertEqual(jobs[0].cost_inr, "20.0")
        saved = json.loads((self.root / "jobs" / f"{jobs[0].id}.json").read_text())
        self.assertEqual(saved["status"], "complete")
        scheduler.shutdown()

    def test_interrupted_jobs_resume_when_their_owner_returns(self):
        store = JobStore(self.root / "jobs")
        first = Scheduler(store, runner=FakePipeline(self.video, seconds=5))
        job = first.submit("me", self.video, "l.mp4", {})
        self.assertTrue(wait_until(lambda: job.status == "running"))
        first.shutdown()  # App closed mid-lecture.
        fake = FakePipeline(self.video)
        second = Scheduler(JobStore(self.root / "jobs"), runner=fake)
        restored = second.get("me", job.id)
        self.assertEqual(restored.status, "waiting")
        self.assertIsNone(second.get("other", job.id))
        second.attach_owner("me")
        self.assertTrue(wait_until(lambda: restored.status == "complete"))
        second.shutdown()

    def test_cancel_and_retry_and_failure_are_per_lecture(self):
        slow = FakePipeline(self.video, seconds=3)
        scheduler = Scheduler(JobStore(self.root / "jobs"), runner=slow)
        job = scheduler.submit("me", self.video, "l.mp4", {})
        self.assertTrue(wait_until(lambda: job.status == "running"))
        scheduler.cancel("me", job.id)
        self.assertTrue(wait_until(lambda: job.status == "cancelled"))
        scheduler.runner = FakePipeline(self.video, fail=True, seconds=0.01)
        scheduler.retry("me", job.id)
        self.assertTrue(wait_until(lambda: job.status == "failed"))
        self.assertTrue(job.error_reference)
        self.assertTrue(scheduler.remove("me", job.id))
        self.assertEqual(scheduler.list("me"), [])
        scheduler.shutdown()

    def test_a_video_added_again_reruns_its_one_job_and_replaces_its_videos(self):
        output = self.root / "output"
        output.mkdir()
        runs = []
        def runner(path, *, progress, on_result, stage_gate, owner_id, **options):
            folder = output / ("%032x" % (len(runs) + 1))
            folder.mkdir()
            runs.append(folder)
            report = {"status": "complete", "report_path": str(folder / "analysis.json"),
                      "outputs": {"revision": {"status": "ready", "duration": 60, "path": str(folder / "r.mp4")}}}
            on_result(report)
            return report
        size = self.video.stat().st_size
        with patch.object(config, "OUTPUT_DIR", output):
            scheduler = Scheduler(JobStore(self.root / "jobs"), runner=runner)
            job = scheduler.submit("me", self.video, "l.mp4", {"mode": "balanced"}, size=size)
            self.assertTrue(wait_until(lambda: job.status == "complete"))
            self.assertIs(scheduler.same_video("me", "l.mp4", size), job)
            self.assertIsNone(scheduler.same_video("me", "l.mp4", size + 1))  # another video, same name
            self.assertIsNone(scheduler.same_video("other", "l.mp4", size))
            self.assertIs(scheduler.rerun(job, self.video, {"mode": "revision"}, size), job)
            self.assertTrue(wait_until(lambda: job.status == "complete" and len(runs) == 2))
            self.assertEqual(len(scheduler.list("me")), 1)
            self.assertEqual(job.options["mode"], "revision")
            self.assertFalse(runs[0].exists())  # the earlier run's videos were replaced
            self.assertTrue(runs[1].exists())
            scheduler.shutdown()

    def test_failed_rerun_keeps_the_earlier_videos(self):
        output = self.root / "output"
        earlier = output / ("ab" * 16)
        earlier.mkdir(parents=True)
        with patch.object(config, "OUTPUT_DIR", output):
            scheduler = Scheduler(JobStore(self.root / "jobs"), runner=FakePipeline(self.video, fail=True, seconds=0.01))
            job = scheduler.submit("me", self.video, "l.mp4", {}, size=5)
            self.assertTrue(wait_until(lambda: job.status == "failed"))
            job.report_path = str(earlier / "analysis.json")
            scheduler.retry("me", job.id)
            self.assertTrue(wait_until(lambda: job.status == "failed" and job.finished))
            self.assertTrue(earlier.exists())
            scheduler.shutdown()

    def test_lectures_listed_twice_before_are_merged_into_their_best_run(self):
        from lecture_trimmer.server.jobs import Job
        store = JobStore(self.root / "jobs")
        video = self.root / "r.mp4"
        video.write_bytes(b"x")
        good = {"revision": {"status": "ready", "duration": 60, "path": str(video)}}
        old = Job(id="a" * 32, owner="me", filename="l.mp4", input_path=str(self.video), options={},
                  status="complete", outputs=good, finished=100)
        failed = Job(id="b" * 32, owner="me", filename="l.mp4", input_path=str(self.video), options={},
                     status="failed", finished=200)
        other = Job(id="c" * 32, owner="me", filename="m.mp4", input_path=str(self.video), options={},
                    status="complete", finished=50)
        for job in (old, failed, other):
            store.save(job)
        scheduler = Scheduler(JobStore(self.root / "jobs"), runner=FakePipeline(self.video))
        self.assertEqual(sorted(j.id for j in scheduler.list("me")), ["a" * 32, "c" * 32])
        self.assertFalse((self.root / "jobs" / f"{'b' * 32}.json").exists())
        self.assertTrue(video.exists())
        scheduler.shutdown()

    def test_a_retried_lectures_earlier_run_is_not_listed_again_at_start(self):
        # 18 Nov 2026 desktop: 21 lectures listed as 26 after restarts; each extra was the
        # earlier run folder of a retried lecture, named after the saved copy.
        from lecture_trimmer.server.jobs import Job
        output = self.root / "output"
        sha = "f" * 64 + ".mp4"
        snapshot = self.root / sha
        snapshot.write_bytes(b"video")
        def run_folder(name):
            folder = output / name
            folder.mkdir(parents=True)
            video = folder / "lecture_revision.mp4"
            video.write_bytes(b"v")
            (folder / "analysis.json").write_text(json.dumps({
                "video": sha, "source": str(snapshot), "owner_id": "me", "status": "complete", "duration": 3600,
                "outputs": {"revision": {"status": "ready", "duration": 60, "path": str(video)}}}), encoding="utf-8")
            return folder, video
        earlier, _ = run_folder("1" * 32)
        current, video = run_folder("2" * 32)
        real = Job(id="a" * 32, owner="me", filename="uuid_720p.mp4", input_path=str(snapshot), options={},
                   status="complete", report_path=str((current / "analysis.json").resolve()), duration=3600,
                   outputs={"revision": {"status": "ready", "duration": 60, "path": str(video)}})
        with patch.object(config, "OUTPUT_DIR", output):
            store = JobStore(self.root / "jobs")
            store.save(real)
            first = Scheduler(store, runner=FakePipeline(self.video))
            self.assertEqual(first.import_reports(output), 0)  # the earlier run is not a new lecture
            self.assertEqual(len(first.list("me")), 1)
            first.shutdown()
            # A list from 1.2.9 already holds the ghost: it is merged and its old videos removed.
            ghost = Job(id="b" * 32, owner="me", filename=sha, input_path=str(snapshot), options={},
                        status="complete", report_path=str((earlier / "analysis.json").resolve()), duration=3600,
                        outputs={"revision": {"status": "ready", "duration": 60, "path": str(earlier / "x.mp4")}})
            store.save(ghost)
            second = Scheduler(JobStore(self.root / "jobs"), runner=FakePipeline(self.video))
            self.assertEqual([j.id for j in second.list("me")], ["a" * 32])
            self.assertFalse(earlier.exists())
            self.assertTrue(current.exists())
            self.assertEqual(second.import_reports(output), 0)
            second.shutdown()

    def test_doubles_whose_saved_sources_are_gone_are_merged_by_length(self):
        from lecture_trimmer.server.jobs import Job
        store = JobStore(self.root / "jobs")
        video = self.root / "r.mp4"
        video.write_bytes(b"x")
        good = {"revision": {"status": "ready", "duration": 60, "path": str(video)}}
        gone = str(self.root / "deleted.mp4")
        records = [
            Job(id="a" * 32, owner="me", filename="l.mp4", input_path=gone, options={}, status="complete",
                outputs=good, duration=3600.2, finished=300),
            Job(id="b" * 32, owner="me", filename="l.mp4", input_path=gone, options={}, status="complete",
                outputs=good, duration=3600.0, finished=100),
            # Failed at the disk-full copy: no length, no source, no videos.
            Job(id="c" * 32, owner="me", filename="l.mp4", input_path=gone, options={}, status="failed", finished=50),
            # Same file name but a different length: another video, kept.
            Job(id="d" * 32, owner="me", filename="l.mp4", input_path=gone, options={}, status="complete",
                outputs=good, duration=1800, finished=200),
        ]
        for job in records:
            store.save(job)
        scheduler = Scheduler(JobStore(self.root / "jobs"), runner=FakePipeline(self.video))
        self.assertEqual(sorted(j.id for j in scheduler.list("me")), ["a" * 32, "d" * 32])
        self.assertIs(scheduler.same_video("me", "l.mp4", 999, 3600.4), scheduler.get("me", "a" * 32))
        self.assertEqual(len(scheduler.summary("me")), 2)
        self.assertNotIn("l.mp4", json.dumps(scheduler.summary("me")))
        scheduler.shutdown()

    def test_new_videos_from_choices_use_only_the_render_slot_and_no_ai(self):
        calls = []
        def editor(report_path, choices, *, progress, on_result, owner_id, stage_gate):
            with stage_gate("render"):
                calls.append((report_path, choices))
                progress(0.5, "making")
            return {"status": "complete", "outputs": {"theory": {"status": "ready", "duration": 50, "path": "x"}}}
        fake = FakePipeline(self.video, seconds=0.01)
        sessions = []
        scheduler = Scheduler(JobStore(self.root / "jobs"), runner=fake, editor=editor)
        scheduler.attach_owner("me", lambda: sessions.append(1))
        job = scheduler.submit("me", self.video, "l.mp4", {})
        self.assertTrue(wait_until(lambda: job.status == "complete"))
        self.assertIsNone(scheduler.remake("me", job.id, {"sections": {}}))  # no analysis report yet
        job.report_path = str(self.root / "analysis.json")
        opened = len(sessions)
        self.assertIsNone(scheduler.remake("other", job.id, {}))
        self.assertTrue(scheduler.remake("me", job.id, {"sections": {"5": "remove"}}))
        self.assertTrue(wait_until(lambda: job.status == "complete" and calls))
        self.assertEqual(calls, [(job.report_path, {"sections": {"5": "remove"}})])
        self.assertEqual((fake.calls, len(sessions)), (1, opened))  # no new analysis, no gateway session
        self.assertEqual(job.outputs["theory"]["duration"], 50)
        # Stopping new videos keeps the lecture finished with its earlier videos.
        def slow_editor(report_path, choices, *, progress, on_result, owner_id, stage_gate):
            with stage_gate("render"):
                for _ in range(300):
                    check_cancelled()
                    time.sleep(0.01)
        scheduler.editor = slow_editor
        scheduler.remake("me", job.id, {})
        self.assertIsNone(job.started)  # the timer restarts for this run
        self.assertTrue(wait_until(lambda: job.status == "running"))
        scheduler.cancel("me", job.id)
        self.assertTrue(wait_until(lambda: job.status == "complete" and job.finished))
        self.assertIn("earlier videos are kept", job.message)
        self.assertEqual(job.outputs["theory"]["duration"], 50)
        # App closed while new videos were being made: reopening continues the edit, not a full run.
        scheduler.editor = slow_editor
        scheduler.remake("me", job.id, {"sections": {"5": "remove"}})
        self.assertTrue(wait_until(lambda: job.status == "running"))
        scheduler.shutdown()
        calls.clear()
        reopened = Scheduler(JobStore(self.root / "jobs"), runner=fake, editor=editor)
        again = reopened.get("me", job.id)
        self.assertEqual(again.status, "waiting")
        reopened.attach_owner("me")
        self.assertTrue(wait_until(lambda: again.status == "complete" and calls))
        self.assertEqual((calls[0][1], fake.calls), ({"sections": {"5": "remove"}}, 1))
        scheduler, job = reopened, again
        scheduler.retry("me", job.id)  # a retry starts again from the AI's plan
        self.assertNotIn("choices", job.options)
        self.assertTrue(wait_until(lambda: job.status == "complete" and fake.calls == 2))
        scheduler.shutdown()


def make_video(path, seconds=4):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=size=160x90:rate=25:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)], check=True)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.patches = [patch.object(config, "DATA_ROOT", self.root), patch.object(config, "OUTPUT_DIR", self.root)]
        for p in self.patches:
            p.start()
        self.video = self.root / "result.mp4"
        make_video(self.video)
        self.fake = FakePipeline(self.video, seconds=0.03)
        self.scheduler = Scheduler(JobStore(self.root / "jobs"), runner=self.fake)
        self.who = {"owner": "me"}
        server = FastAPI()
        mount_web(server, self.scheduler, resolve_user=lambda request: (self.who["owner"], None),
                  base_url="http://app.test")
        self.client = TestClient(server, base_url="http://app.test")
        self.origin = {"Origin": "http://app.test"}

    def tearDown(self):
        # Let fake lectures finish writing before the temporary folder is removed (Windows locks).
        wait_until(lambda: all(j.status not in {"queued", "waiting", "running"}
                               for j in self.scheduler.list(self.who["owner"] or "me")))
        self.scheduler.shutdown()
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def upload(self, data, name="lecture.mp4"):
        started = self.client.post("/api/uploads", json={"filename": name, "size": len(data)}, headers=self.origin)
        self.assertEqual(started.status_code, 200, started.text)
        upload_id = started.json()["upload_id"]
        half = len(data) // 2
        self.assertEqual(self.client.put(f"/api/uploads/{upload_id}?offset=0", content=data[:half],
                                         headers=self.origin).json()["received"], half)
        # A resumed browser that guesses the wrong offset is told where to continue.
        wrong = self.client.put(f"/api/uploads/{upload_id}?offset=0", content=data[half:], headers=self.origin)
        self.assertEqual((wrong.status_code, wrong.json()["received"]), (409, half))
        self.client.put(f"/api/uploads/{upload_id}?offset={half}", content=data[half:], headers=self.origin)
        done = self.client.post(f"/api/uploads/{upload_id}/complete", headers=self.origin)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertAlmostEqual(done.json()["duration"], 4, delta=0.3)
        return upload_id

    def test_batch_upload_process_stream_and_seek(self):
        data = self.video.read_bytes()
        ids = [self.upload(data, f"l{i}.mp4") for i in range(2)]
        created = self.client.post("/api/jobs", headers=self.origin, json={
            "lectures": [{"upload_id": i, "context": "Physics"} for i in ids], "options": {"outputs": ["questions"]}})
        self.assertEqual(created.status_code, 200, created.text)
        job_ids = [j["id"] for j in created.json()["jobs"]]
        self.assertTrue(wait_until(lambda: all(
            self.client.get(f"/api/jobs/{j}").json()["status"] == "complete" for j in job_ids)))
        listed = self.client.get("/api/jobs").json()["jobs"]
        self.assertEqual(len(listed), 2)
        self.assertNotIn("input_path", listed[0])  # No server paths reach the browser.
        media = self.client.get(f"/api/jobs/{job_ids[0]}/media/questions", headers={"Range": "bytes=0-99"})
        self.assertEqual((media.status_code, len(media.content)), (206, 100))
        download = self.client.get(f"/api/jobs/{job_ids[0]}/media/questions?download=1")
        self.assertIn("attachment", download.headers["content-disposition"])
        self.assertIn("l0_questions.mp4", download.headers["content-disposition"])
        with patch.object(config, "SPEECH_ENGINE", "groq"):
            estimate = self.client.get("/api/estimate?seconds=7200").json()
        self.assertEqual(estimate["inr"], 40.0)  # Learned from the two finished lectures (₹20/hour).
        with patch.object(config, "SPEECH_ENGINE", "gateway-transcribe"):
            estimate = self.client.get("/api/estimate?seconds=7200").json()
        self.assertEqual(estimate["inr"], 96.0)  # Plus gateway speech at the measured ₹28/hour.

    def test_the_same_video_added_again_keeps_one_entry(self):
        data = self.video.read_bytes()
        first = self.client.post("/api/jobs", headers=self.origin, json={
            "lectures": [{"upload_id": self.upload(data, "l0.mp4")}], "options": {"outputs": ["questions"]}})
        job_id = first.json()["jobs"][0]["id"]
        self.assertTrue(wait_until(lambda: self.client.get(f"/api/jobs/{job_id}").json()["status"] == "complete"))
        again_upload = self.upload(data, "l0.mp4")
        again = self.client.post("/api/jobs", headers=self.origin, json={
            "lectures": [{"upload_id": again_upload}], "options": {"outputs": ["questions"]}})
        self.assertEqual(again.json()["jobs"][0]["id"], job_id)
        self.assertTrue(wait_until(lambda: self.fake.calls == 2 and
                                   self.client.get(f"/api/jobs/{job_id}").json()["status"] == "complete"))
        self.assertEqual(len(self.client.get("/api/jobs").json()["jobs"]), 1)
        self.assertFalse((self.root / "uploads" / again_upload).exists())  # the saved copy is reused

    def test_owner_choices_are_checked_then_queued(self):
        from lecture_trimmer.server.jobs import Job
        from tests.test_choices import report
        folder = self.root / "output" / "done"
        folder.mkdir(parents=True)
        (folder / "analysis.json").write_text(json.dumps({**report(), "source": str(self.video)}), encoding="utf-8")
        job = Job(id="d" * 32, owner="me", filename="done.mp4", input_path=str(self.video), options={},
                  status="complete", report_path=str(folder / "analysis.json"))
        self.scheduler.jobs[job.id] = job
        review = self.client.get(f"/api/jobs/{job.id}/review").json()
        self.assertTrue(review["editable"])
        self.assertEqual(review["choices"], {"sections": {}, "restored_cuts": []})
        url = f"/api/jobs/{job.id}/choices"
        self.assertEqual(self.client.post(url, json={"choices": {}}).status_code, 403)  # other sites
        bad = self.client.post(url, json={"choices": {"sections": {"99": "remove"}}}, headers=self.origin)
        self.assertEqual(bad.status_code, 400)
        made = []
        self.scheduler.editor = lambda path, choices, **kw: made.append(choices) or {"status": "complete", "outputs": {}}
        ok = self.client.post(url, json={"choices": {"sections": {"4": "theory"}, "restored_cuts": [[1, 0]]}},
                              headers=self.origin)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertTrue(wait_until(lambda: made))
        self.assertEqual(made, [{"sections": {"4": "theory"}, "restored_cuts": [[1, 0]]}])
        self.assertEqual(self.fake.calls, 0)  # the full pipeline never ran
        self.who["owner"] = "someone else"
        self.assertEqual(self.client.post(url, json={"choices": {}}, headers=self.origin).status_code, 404)
        self.who["owner"] = "me"

    def test_transcript_files_are_listed_before_the_ai_analysis_finishes(self):
        from lecture_trimmer.server.jobs import Job
        folder = self.root / "output" / "early"
        folder.mkdir(parents=True)
        (folder / "analysis.json").write_text(json.dumps({"duration": 5, "outputs": {}, "status": "analysing"}), encoding="utf-8")
        (folder / "transcript.txt").write_text("00:00 hello", encoding="utf-8")
        job = Job(id="e" * 32, owner="me", filename="early.mp4", input_path="", options={}, status="running",
                  stage="analyse", report_path=str(folder / "analysis.json"))
        self.scheduler.jobs[job.id] = job
        review = self.client.get(f"/api/jobs/{job.id}/review").json()
        self.assertEqual((review["sections"], review["files"]), ([], ["analysis.json", "transcript.txt"]))
        self.assertEqual(self.client.get(f"/api/jobs/{job.id}/files/transcript.txt").text, "00:00 hello")

    def test_lectures_from_the_classic_page_are_listed_once_and_stay_removed(self):
        old = self.root / "output" / ("a" * 32)
        old.mkdir(parents=True)
        video = old / "old_questions.mp4"
        video.write_bytes(b"video")
        (old / "analysis.json").write_text(json.dumps({
            "video": "old.mp4", "owner_id": "me", "status": "complete", "duration": 3600, "elapsed": 600,
            "outputs": {"questions": {"status": "ready", "duration": 60, "path": str(video)},
                        "theory": {"status": "ready", "duration": 90, "path": str(old / "deleted.mp4")}},
            "ai_usage": {"reported_cost_inr": "41.5"}}), encoding="utf-8")
        foreign = self.root / "output" / ("b" * 32)
        foreign.mkdir()
        (foreign / "analysis.json").write_text(json.dumps({"video": "x.mp4", "owner_id": "someone-else",
                                                           "outputs": {"questions": {"status": "ready"}}}), encoding="utf-8")
        self.assertEqual(self.scheduler.import_reports(self.root / "output", owner=None), 2)
        jobs = self.client.get("/api/jobs").json()["jobs"]
        self.assertEqual([j["filename"] for j in jobs], ["old.mp4"])  # only this person's own lectures
        job = jobs[0]
        self.assertEqual((job["status"], job["cost_inr"], job["outputs"]["theory"]["status"]), ("complete", "41.5", "failed"))
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/media/questions").content, b"video")
        self.assertEqual(self.scheduler.import_reports(self.root / "output"), 0)  # never twice
        self.assertEqual(self.client.delete(f"/api/jobs/{job['id']}", headers=self.origin).status_code, 200)
        self.assertEqual(self.scheduler.import_reports(self.root / "output"), 0)  # removed stays removed
        self.assertEqual(self.client.get("/api/jobs").json()["jobs"], [])

    def test_updates_and_support_report(self):
        status = self.client.get("/api/update").json()
        self.assertEqual((status["installed"], status["pending"]), (False, None))  # tests run from source
        self.assertNotIn("link_saved", status)
        checked = self.client.post("/api/update/check", headers=self.origin).json()
        self.assertIn("runs from source", checked["message"])
        self.assertEqual(self.client.post("/api/update/check", json={}).status_code, 403)  # other sites
        with patch.object(self.scheduler, "busy", return_value=True):
            self.assertIn("Finish or stop", self.client.post("/api/update/restart", headers=self.origin).json()["message"])
            self.assertIn("Finish or stop", self.client.post("/api/update/check", json={}, headers=self.origin).json()["message"])
        report = self.root / "support.zip"
        report.write_bytes(b"PK zip")
        with patch("lecture_trimmer.runtime.diagnostics.export_support", return_value=report) as export:
            saved = self.client.post("/api/support", headers=self.origin)
        self.assertEqual((saved.status_code, saved.content), (200, b"PK zip"))
        export.assert_called_once_with("me", [])  # only this person's own error records
        self.assertIn("attachment", saved.headers["content-disposition"])

    def test_other_people_and_other_sites_get_nothing(self):
        upload_id = self.upload(self.video.read_bytes())
        self.assertEqual(self.client.post("/api/uploads", json={"filename": "x.mp4", "size": 10}).status_code, 403)
        self.assertEqual(self.client.post("/api/uploads", json={"filename": "x.txt", "size": 10},
                                          headers=self.origin).status_code, 400)
        job = self.client.post("/api/jobs", headers=self.origin,
                               json={"lectures": [{"upload_id": upload_id}]}).json()["jobs"][0]
        self.who["owner"] = "someone-else"
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/media/questions").status_code, 404)
        self.assertEqual(self.client.get(f"/api/uploads/{upload_id}").status_code, 404)
        self.assertEqual(self.client.get("/api/jobs").json()["jobs"], [])
        self.who["owner"] = None
        self.assertEqual(self.client.get("/api/jobs").status_code, 401)

    def test_live_events_stream_job_updates(self):
        upload_id = self.upload(self.video.read_bytes())
        self.client.post("/api/jobs", headers=self.origin, json={"lectures": [{"upload_id": upload_id}]})
        with self.client.stream("GET", "/api/events?once=1") as stream:
            for line in stream.iter_lines():
                if line.startswith("data:"):
                    jobs = json.loads(line[5:])["jobs"]
                    self.assertEqual(len(jobs), 1)
                    break


if __name__ == "__main__":
    unittest.main()
