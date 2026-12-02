"""Gateway Gemini Transcribe: pieces cut at pauses, words timed from them; no real AI requests."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import lecture_trimmer.config as config
import lecture_trimmer.media.transcriber as transcriber
from lecture_trimmer.media.speech_pieces import Piece, place_words, plan_pieces, speech_stretches, words_to_segments
from lecture_trimmer.models import Transcript


class PiecePlanTests(unittest.TestCase):
    def test_pieces_start_and_end_in_silence_and_cover_all_speech_once(self):
        # Speech 0-5, 6-14, 14.4-30, 33-40, 41-70 (no pause inside the last 29 s).
        silences = [(5, 6), (14, 14.4), (30, 33), (40, 41)]
        pieces = plan_pieces(silences, 70, target=12, longest=20)
        covered = [s for p in pieces for s in p.speech]
        self.assertEqual(sorted(covered), sorted(covered, key=lambda s: s[0]))
        self.assertAlmostEqual(sum(b - a for a, b in covered), sum(b - a for a, b in speech_stretches(silences, 70)))
        for piece in pieces:
            self.assertLessEqual(piece.sent_seconds, 20 + 2 * .15 + .01)
        for left, right in zip(pieces, pieces[1:]):
            self.assertLessEqual(left.end, right.start + 1e-9)

    def test_long_silence_inside_a_piece_is_shortened_and_mapped_back(self):
        pieces = plan_pieces([(4, 9)], 12, target=30, longest=45, squeeze=1.0, keep=0.3, pad=0)
        self.assertEqual(len(pieces), 1)
        piece = pieces[0]
        self.assertEqual(piece.ranges, [(0, 4.15), (8.85, 12)])
        self.assertAlmostEqual(piece.sent_seconds, 7.3)
        self.assertAlmostEqual(piece.to_source(2.0), 2.0)
        self.assertAlmostEqual(piece.to_source(5.0), 8.85 + (5.0 - 4.15))

    def test_words_follow_measured_speech_and_never_sit_in_a_pause(self):
        piece = Piece(ranges=[(0, 10)], speech=[(0, 4), (6, 10)])
        words = place_words("aaaa bbbb cccc dddd", piece)
        self.assertEqual([w.text for w in words], ["aaaa", "bbbb", "cccc", "dddd"])
        self.assertEqual((words[0].start, words[1].end), (0, 4))
        self.assertEqual((words[2].start, words[3].end), (6, 10))
        self.assertTrue(all(not (4 < w.start < 6) for w in words))
        segments = words_to_segments(words)
        self.assertEqual([(s.start, s.end) for s in segments], [(0, 4), (6, 10)])

    def test_sentence_punctuation_ends_a_segment(self):
        piece = Piece(ranges=[(0, 6)], speech=[(0, 6)])
        segments = words_to_segments(place_words("देखो। यही लगाना है", piece))
        self.assertEqual([s.text for s in segments], ["देखो।", "यही लगाना है"])


def reply(text, words=None):
    part = {"text": text}
    if words is not None:
        part["audioTranscription"] = {"text": text, "words": words}
    return {"ok": True, "result": {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}]},
            "usage": {"tokens_in": 100, "tokens_out": 10}, "cost_inr": 0.05}


class FakeSession:
    def __init__(self, answer):
        self.answer, self.requests = answer, []

    def generate(self, *, model, request, native=False):
        assert native, "speech must use the gateway's native Gemini endpoint to keep word timings"
        self.requests.append((model, request))
        return self.answer(request)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class TranscribeGatewayTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=config.TEMP_DIR)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        # Tone 0-3 s, silence 3-8 s, tone 8-11 s.
        self.wav = self.root / "lecture.wav"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                        "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=16000:duration=3",
                        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=5",
                        "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=16000:duration=3",
                        "-filter_complex", "[0][1][2]concat=n=3:v=0:a=1", "-ac", "1", "-ar", "16000",
                        "-c:a", "pcm_s16le", str(self.wav)], check=True, timeout=30)

    def test_one_request_per_piece_timed_from_pauses_and_saved_for_retries(self):
        session = FakeSession(lambda request: reply("पहला वाक्य। दूसरा वाक्य"))
        with patch.object(config, "GATEWAY_ASR_PIECE_SECONDS", 30.0), patch.object(config, "GATEWAY_ASR_SPARSE_MIN_SECONDS", 1e9):
            transcript = transcriber.transcribe_gateway(self.wav, "hi", provider_session=session, cache_dir=self.root / "saved")
        self.assertEqual(len(session.requests), 1)
        model, request = session.requests[0]
        self.assertEqual(model, config.GATEWAY_ASR_MODEL)
        self.assertEqual(request["generationConfig"]["audioTranscriptionConfig"]["languageCodes"], ["hi-IN", "en-IN"])
        self.assertEqual(request["contents"][0]["parts"][0]["inline_data"]["mime_type"], "audio/ogg")
        self.assertEqual(" ".join(s.text for s in transcript.segments), "पहला वाक्य। दूसरा वाक्य")
        # No word is placed in the 5 s of silence, and the first sentence stays in the first tone.
        self.assertTrue(all(w.end <= 3.3 or w.start >= 7.7 for w in transcript.words))
        self.assertLess(transcript.segments[0].end, 3.3)
        again = FakeSession(lambda request: self.fail("saved pieces must not be sent again"))
        with patch.object(config, "GATEWAY_ASR_PIECE_SECONDS", 30.0), patch.object(config, "GATEWAY_ASR_SPARSE_MIN_SECONDS", 1e9):
            reused = transcriber.transcribe_gateway(self.wav, "hi", provider_session=again, cache_dir=self.root / "saved")
        self.assertEqual(reused.segments, transcript.segments)

    def test_native_word_timings_are_used_when_the_gateway_passes_them_through(self):
        words = [{"word": "first", "startOffset": "0.5s", "endOffset": "1s"},
                 {"word": "second", "startOffset": "3.6s", "endOffset": "4s"}]
        session = FakeSession(lambda request: reply("first second", words))
        with patch.object(config, "GATEWAY_ASR_PIECE_SECONDS", 30.0), patch.object(config, "GATEWAY_ASR_SPARSE_MIN_SECONDS", 1e9):
            transcript = transcriber.transcribe_gateway(self.wav, None, provider_session=session)
        self.assertNotIn("languageCodes", session.requests[0][1]["generationConfig"]["audioTranscriptionConfig"])
        first, second = transcript.words
        self.assertAlmostEqual(first.start, 0.5, places=2)
        # 3.6 s into the upload lies after the shortened silence, i.e. in the second tone.
        self.assertGreater(second.start, 7.5)

    def test_a_sparse_reply_is_sent_again_as_its_speech_stretches(self):
        # Transcribe sometimes keeps a piece's opening words and drops the rest; the same
        # speech cut at its pauses comes back complete.
        answers = iter([reply("Yes."), reply("पहला वाक्य यहाँ है"), reply("दूसरा वाक्य यहाँ है")])
        session = FakeSession(lambda request: next(answers))
        with patch.object(config, "GATEWAY_ASR_PIECE_SECONDS", 30.0), patch.object(config, "GATEWAY_ASR_SPARSE_MIN_SECONDS", 1.0), patch.object(config, "GATEWAY_ASR_PARALLEL_REQUESTS", 1):
            transcript = transcriber.transcribe_gateway(self.wav, None, provider_session=session)
        self.assertEqual(len(session.requests), 3)
        self.assertEqual(" ".join(w.text for w in transcript.words), "पहला वाक्य यहाँ है दूसरा वाक्य यहाँ है")
        self.assertTrue(all(w.end <= 3.3 for w in transcript.words[:4]))
        self.assertTrue(all(w.start >= 7.7 for w in transcript.words[4:]))

    def test_a_stretch_that_cannot_be_cut_further_keeps_its_sparse_reply(self):
        answers = iter([reply("Yes."), reply("x"), reply("y")])
        session = FakeSession(lambda request: next(answers))
        with patch.object(config, "GATEWAY_ASR_PIECE_SECONDS", 30.0), patch.object(config, "GATEWAY_ASR_SPARSE_MIN_SECONDS", 1.0), patch.object(config, "GATEWAY_ASR_PARALLEL_REQUESTS", 1):
            transcript = transcriber.transcribe_gateway(self.wav, None, provider_session=session)
        self.assertEqual(len(session.requests), 3)
        self.assertEqual([w.text for w in transcript.words], ["x", "y"])

    def test_an_unreadable_piece_becomes_a_gap_instead_of_failing(self):
        def answer(request):
            return {"ok": True, "result": {"candidates": [{"content": {"parts": []}, "finishReason": "RECITATION"}]}}
        with (patch.object(config, "GATEWAY_ASR_PIECE_SECONDS", 2.0), patch.object(config, "GATEWAY_ASR_PIECE_MAX_SECONDS", 4.0)):
            calls = []
            def mixed(request):
                calls.append(1)
                return answer(request) if len(calls) == 1 else reply("ठीक है")
            transcript = transcriber.transcribe_gateway(self.wav, None, provider_session=FakeSession(mixed))
        self.assertEqual(len(calls), 2)
        self.assertEqual([s.text for s in transcript.segments], ["ठीक है"])

    def test_engine_choice_needs_a_gateway_session(self):
        with patch.object(config, "SPEECH_ENGINE", "gateway-transcribe"):
            self.assertEqual(transcriber.speech_engine(object()), "gateway-transcribe")
            self.assertEqual(transcriber.speech_engine(None), "groq")
        with patch.object(config, "SPEECH_ENGINE", "groq"):
            self.assertEqual(transcriber.speech_engine(object()), "groq")


class SavedTranscriptTests(unittest.TestCase):
    def test_an_earlier_groq_transcript_is_reused_instead_of_paying_again(self):
        import lecture_trimmer.processing.pipeline as pipeline
        with tempfile.TemporaryDirectory(dir=config.TEMP_DIR) as folder:
            video = Path(folder) / "lecture.mp4"
            video.write_bytes(b"video")
            groq_path = pipeline.transcript_cache(video, "hi", "groq")
            self.assertNotEqual(groq_path, pipeline.transcript_cache(video, "hi", "gateway-transcribe"))
            saved = Transcript(language="hi", duration=10, segments=[{"start": 0, "end": 2, "text": "saved"}])
            groq_path.write_text(saved.model_dump_json(), encoding="utf-8")
            try:
                with (patch.object(config, "SPEECH_ENGINE", "gateway-transcribe"),
                      patch.object(pipeline, "transcribe", side_effect=AssertionError("must not transcribe"))):
                    result = pipeline.get_transcript(video, "hi", False, provider_session=object())
                self.assertEqual(result.segments[0].text, "saved")
            finally:
                groq_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
