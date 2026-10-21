"""Cut lecture audio into pieces at measured pauses, and time words inside them.

Every piece starts and ends in silence. When a reply has no word timings, they
come from the audio itself: inside a piece the words are spread over the
measured speech stretches (never over the pauses between them) in proportion to
their length. Long silences inside a
piece are shortened before upload, because transcription is billed per second
of audio sent.
"""
import math
import re
import unicodedata
from dataclasses import dataclass, field

from lecture_trimmer.models import Segment, Word

SENTENCE_END = re.compile(r"[.!?।॥][\"'”’)]*$")


@dataclass
class Piece:
    """One upload. `ranges` are the source stretches sent back to back; `speech`
    are the measured speech stretches inside them (source seconds)."""
    ranges: list = field(default_factory=list)
    speech: list = field(default_factory=list)

    @property
    def start(self):
        return self.ranges[0][0]

    @property
    def end(self):
        return self.ranges[-1][1]

    @property
    def sent_seconds(self):
        return sum(b - a for a, b in self.ranges)

    def to_source(self, t):
        """Seconds into the uploaded audio -> seconds in the lecture."""
        offset = 0.0
        for a, b in self.ranges:
            if t <= offset + (b - a) + 1e-6:
                return a + max(0.0, t - offset)
            offset += b - a
        return self.ranges[-1][1]


def speech_stretches(silences, duration):
    """Complement of the measured silences: where someone (or something) is audible."""
    stretches, cursor = [], 0.0
    for start, end in sorted(silences):
        if start > cursor + 0.05:
            stretches.append((cursor, min(start, duration)))
        cursor = max(cursor, end)
    if duration > cursor + 0.05:
        stretches.append((cursor, duration))
    return [(a, b) for a, b in stretches if b > a]


def plan_pieces(silences, duration, *, target=30.0, longest=45.0, squeeze=1.0, keep=0.3, pad=0.15):
    """Group speech into pieces of about `target` seconds of sent audio.

    A piece closes at the longest pause once it holds `target` seconds and never
    exceeds `longest` (a stretch without any pause is split hard). Inside a piece,
    silences longer than `squeeze` are shortened to `keep` seconds.
    """
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Audio duration must be positive")
    stretches = []
    for a, b in speech_stretches(silences, duration):
        while b - a > longest:
            stretches.append((a, a + longest))
            a += longest
        stretches.append((a, b))
    pieces, group = [], []

    def sent(group):
        total = group[-1][1] - group[0][0]
        for (_, end), (start, _) in zip(group, group[1:]):
            total -= max(0.0, (start - end) - keep) if start - end > squeeze else 0.0
        return total

    def close(group):
        piece = Piece(speech=list(group))
        start = max(0.0, group[0][0] - pad)
        for (_, end), (nxt, _) in zip(group, group[1:]):
            if nxt - end > squeeze:
                piece.ranges.append((start, end + keep / 2))
                start = nxt - keep / 2
        piece.ranges.append((start, min(duration, group[-1][1] + pad)))
        pieces.append(piece)

    index = 0
    while index < len(stretches):
        group = [stretches[index]]
        index += 1
        while index < len(stretches) and sent(group + [stretches[index]]) <= longest:
            group.append(stretches[index])
            index += 1
            if sent(group) >= target:
                break
        if index < len(stretches) and sent(group) >= target and len(group) > 1:
            # Prefer closing at the longest pause in the last third of the piece.
            floor = group[0][0] + (group[-1][1] - group[0][0]) * 2 / 3
            gaps = [(group[i + 1][0] - group[i][1], i) for i in range(len(group) - 1) if group[i][1] >= floor]
            if gaps:
                best = max(gaps)[1]
                index -= len(group) - best - 1
                group = group[:best + 1]
        close(group)
    # Pad must not reach into the neighbouring piece's speech.
    for left, right in zip(pieces, pieces[1:]):
        if left.ranges[-1][1] > right.ranges[0][0]:
            middle = (left.speech[-1][1] + right.speech[0][0]) / 2
            left.ranges[-1] = (left.ranges[-1][0], middle)
            right.ranges[0] = (middle, right.ranges[0][1])
    return pieces


def split_piece(piece, duration, *, target, longest, squeeze=1.0):
    """The same speech as smaller pieces, for a reply that left most of it out."""
    edges = [(0.0, piece.speech[0][0]), *((a[1], b[0]) for a, b in zip(piece.speech, piece.speech[1:])),
             (piece.speech[-1][1], duration)]
    return plan_pieces([(a, b) for a, b in edges if b > a], duration, target=target, longest=longest, squeeze=squeeze)


def _weight(token):
    return max(1, sum(1 for ch in unicodedata.normalize("NFKC", token) if unicodedata.category(ch)[0] in "LNMS"))


def place_words(text, piece):
    """Spread the piece's words over its speech stretches by spoken length."""
    tokens = text.split()
    if not tokens:
        return []
    weights = [_weight(t) for t in tokens]
    total_weight = sum(weights)
    spans = [(a, b) for a, b in piece.speech if b > a] or [(piece.start, piece.end)]
    lengths = [b - a for a, b in spans]
    total_time = sum(lengths)

    def locate(fraction):
        """Fraction of speech time -> (stretch index, source time)."""
        remaining = fraction * total_time
        for i, ((a, b), length) in enumerate(zip(spans, lengths)):
            if remaining <= length + 1e-9 or i == len(spans) - 1:
                return i, a + min(length, max(0.0, remaining))
            remaining -= length
        return len(spans) - 1, spans[-1][1]

    words, done = [], 0
    for token, weight in zip(tokens, weights):
        i, start = locate(done / total_weight)
        j, end = locate((done + weight) / total_weight)
        if j != i:
            # A word never spans a pause: keep it in the stretch holding most of it.
            if spans[i][1] - start >= end - spans[j][0]:
                end = spans[i][1]
            else:
                start = spans[j][0]
        if end <= start:
            end = start + 0.01
        words.append(Word(start=round(start, 3), end=round(end, 3), text=token))
        done += weight
    return words


def words_to_segments(words, *, longest=15.0, pause=0.5):
    """Sentences for the transcript: split at sentence punctuation or a real pause."""
    segments, current = [], []
    for word in words:
        if current and (word.start - current[-1].end >= pause or word.end - current[0].start > longest):
            segments.append(current)
            current = []
        current.append(word)
        if SENTENCE_END.search(word.text):
            segments.append(current)
            current = []
    if current:
        segments.append(current)
    return [Segment(start=s[0].start, end=s[-1].end, text=" ".join(w.text for w in s)) for s in segments]


def stretch_pieces(piece, duration, *, longest):
    """One piece per speech stretch of the piece (a stretch longer than `longest` is cut hard)."""
    return [part for a, b in piece.speech
            for part in plan_pieces([(0.0, a), (b, duration)], duration, target=longest, longest=longest)]
