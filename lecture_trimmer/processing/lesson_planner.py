"""Keep coherent activities and required context in each independently useful export."""
import re

import lecture_trimmer.config as config
from lecture_trimmer.models import ActivityKind, ActivityRole, KeepRange
from lecture_trimmer.processing.editor import exclude_ranges


def _union(ranges):
    ordered = sorted(ranges, key=lambda r: (r.start, r.end))
    merged = []
    for r in ordered:
        if merged and r.start <= merged[-1].end + .001:
            merged[-1].end = max(merged[-1].end, r.end)
        elif r.end > r.start:
            merged.append(KeepRange(start=r.start, end=r.end))
    return merged


def bridge_short_gaps(ranges, bridge_seconds):
    """Keep a removable stretch of `bridge_seconds` or less that sits between kept teaching.

    A cut that short saves nothing and costs a visible jump, often mid-gesture; it is
    also where the model is least reliable. Returns the ranges and the seconds restored.
    """
    if bridge_seconds <= 0 or len(ranges) < 2:
        return ranges, 0.0
    bridged, restored = [KeepRange(start=ranges[0].start, end=ranges[0].end)], 0.0
    for r in ranges[1:]:
        gap = r.start - bridged[-1].end
        if 0 <= gap <= bridge_seconds:
            bridged[-1].end = max(bridged[-1].end, r.end)
            restored += gap
        else:
            bridged.append(KeepRange(start=r.start, end=r.end))
    return bridged, restored


def limit_cut_density(ranges, intervals, *, per_10_min=None, minimum=None):
    """Restore the smallest cuts inside an activity that has too many of them."""
    per_10_min = config.MAX_CUTS_PER_10_MIN if per_10_min is None else per_10_min
    minimum = config.MIN_CUTS_PER_ACTIVITY if minimum is None else minimum
    if len(ranges) < 2:
        return ranges, 0.0
    fill = set()
    for interval in intervals:
        inside = [i for i in range(len(ranges) - 1)
                  if ranges[i].end >= interval.start and ranges[i + 1].start <= interval.end]
        allowed = max(minimum, -(-per_10_min * (interval.end - interval.start) // 600))
        if len(inside) > allowed:
            smallest = sorted(inside, key=lambda i: ranges[i + 1].start - ranges[i].end)
            fill.update(smallest[:len(inside) - int(allowed)])
    if not fill:
        return ranges, 0.0
    out, restored = [KeepRange(start=ranges[0].start, end=ranges[0].end)], 0.0
    for i, r in enumerate(ranges[1:]):
        if i in fill:
            restored += r.start - out[-1].end
            out[-1].end = max(out[-1].end, r.end)
        else:
            out.append(KeepRange(start=r.start, end=r.end))
    return out, restored


SENTENCE_END = re.compile(r"[.!?।॥][\"'”’)\]]*$")


def fit_cut_to_sentences(start, end, words, *, fit_start=True, fit_end=True, limit=None):
    """Shrink a removed stretch so both kept sides are whole sentences, using word timings.

    `words` are the activity's words in time order. The end moves back to the last
    sentence end inside the cut when speech after it is a partial sentence; the start
    moves forward past the first sentence end when the kept speech before the cut
    stopped mid-sentence. Each edge moves at most `limit` seconds, otherwise it is
    left where the editor put it. Returns None when nothing would be left to remove.
    """
    limit = config.SENTENCE_FIT_SECONDS if limit is None else limit
    # A word belongs to the side it starts on; a word straddling an edge stays with the
    # side that began it, so neither side is judged by a word it only half contains.
    inside = [w for w in words if start - .05 <= w.start < end - .05]
    if not inside:
        return start, end
    ends = [w for w in inside if SENTENCE_END.search(w.text.strip())]
    new_start, new_end = start, end
    if fit_end and ends and inside[-1] is not ends[-1] and end - ends[-1].end <= limit:
        new_end = min(end, ends[-1].end)
    if fit_start:
        before = [w for w in words if w.start < start - .05]
        if before and not SENTENCE_END.search(before[-1].text.strip()) and ends and ends[0].end - start <= limit:
            new_start = max(start, ends[0].end)
    if new_end - new_start < .5:  # Nothing worth a visible jump is left.
        return None
    return new_start, new_end


def plan_activities(units, labels, duration, padding=.15, combined_labels=None, bridge_seconds=None, words=None,
                    revision_ids=None):
    bridge_seconds = config.MODES["balanced"]["bridge_seconds"] if bridge_seconds is None else bridge_seconds
    by_id = {u.id: u for u in units}
    activities = {a.first_id: a for a in labels.activities}
    edits = {e.activity_id: e for e in labels.edits}
    ordered = labels.activities
    from lecture_trimmer.analysis.lesson_classifier import StudyReviewRequired
    if any(a.kind == ActivityKind.UNCERTAIN or (
            a.kind == ActivityKind.NONACADEMIC and any(labels[uid].keep for uid in range(a.first_id, a.last_id + 1)))
           for a in ordered):
        raise StudyReviewRequired("Resolve uncertain or uncut nonacademic activities before planning study exports.")
    intervals = {}
    for i, a in enumerate(ordered):
        start, end = by_id[a.first_id].start, by_id[a.last_id].end
        # Own continuous board work BETWEEN utterances of the same activity.
        # At activity transitions split only the silence, never neighbouring speech.
        previous_end = by_id[ordered[i-1].last_id].end if i else 0
        next_start = by_id[ordered[i+1].first_id].start if i+1 < len(ordered) else duration
        start = max(0, min(start, max(previous_end, start-padding)))
        end = min(duration, max(end, min(next_start, end+padding)))
        intervals[a.first_id] = KeepRange(start=start, end=end)
    outputs, context_report = {}, {}
    kinds = ("questions", "theory", "combined") + (("revision",) if revision_ids is not None else ())
    for kind in kinds:
        desired = {ActivityKind.QUESTIONS} if kind == "questions" else {ActivityKind.THEORY}
        if kind == "combined":
            desired = {ActivityKind.THEORY, ActivityKind.QUESTIONS}
            if combined_labels is not None:
                desired = set()
                if set(combined_labels) & {"worked_example", "doubt_solving"}:
                    desired.add(ActivityKind.QUESTIONS)
                if set(combined_labels) & {"core_teaching", "low_density_teaching"}:
                    desired.add(ActivityKind.THEORY)
        selected = {a.first_id for a in ordered if a.kind in desired}
        if kind == "revision":
            # Theory plus the chosen key questions; recaps only when chosen.
            selected = {a.first_id for a in ordered if a.first_id in revision_ids and a.kind != ActivityKind.NONACADEMIC}
        if kind == "questions" and config.ILLUSTRATIONS_IN_QUESTIONS:
            selected |= {a.first_id for a in ordered if a.role == ActivityRole.ILLUSTRATION}
        initial = set(selected)
        pending = list(selected)
        skipped = set()
        while pending:
            activity = activities[pending.pop()]
            for dependency in activity.depends_on:
                required = activities[dependency]
                if required.kind == ActivityKind.NONACADEMIC:
                    raise ValueError("An output depends on a removed nonacademic activity")
                if dependency not in selected:
                    length = by_id[required.last_id].end - by_id[required.first_id].start
                    if required.kind not in desired and length > config.MAX_CONTEXT_SECONDS:
                        # Long background belongs to its own video, not copied in here.
                        skipped.add(dependency)
                        continue
                    selected.add(dependency)
                    pending.append(dependency)
        kept, sentence_kept = [], 0.0
        for aid in sorted(selected):
            activity = activities[aid]
            cuts = []
            spoken = [w for w in words if intervals[aid].start <= w.start and w.end <= intervals[aid].end] if words else []
            for cut in edits[aid].cuts:
                start, end = by_id[cut.first_id].start, by_id[cut.last_id].end
                # Leading/trailing interruptions include the edge padding as well.
                leading, trailing = cut.first_id == activity.first_id, cut.last_id == activity.last_id
                if leading:
                    start = intervals[aid].start
                if trailing:
                    end = intervals[aid].end
                if spoken:
                    # Whole sentences on both kept sides; an edge at the activity's own
                    # boundary already sits between utterances.
                    fitted = fit_cut_to_sentences(start, end, spoken, fit_start=not leading, fit_end=not trailing)
                    sentence_kept += (end - start) - ((fitted[1] - fitted[0]) if fitted else 0)
                    if fitted is None:
                        continue
                    start, end = fitted
                cuts.append(KeepRange(start=start, end=end))
            kept.extend(exclude_ranges([intervals[aid]], cuts))
        ranges, bridged = bridge_short_gaps(_union(kept), bridge_seconds)
        ranges, restored = limit_cut_density(ranges, [intervals[aid] for aid in sorted(selected)])
        outputs[kind] = ranges
        context_report[kind] = {
            "required_context_activity_ids": sorted(selected-initial),
            "skipped_context_activity_ids": sorted(skipped-selected),
            "uncertain_activity_ids": [],
            "activity_ids": sorted(selected),
            "bridged_seconds": round(bridged, 1),
            "density_restored_seconds": round(restored, 1),
            "sentence_kept_seconds": round(sentence_kept, 1),
        }
    return outputs, context_report
