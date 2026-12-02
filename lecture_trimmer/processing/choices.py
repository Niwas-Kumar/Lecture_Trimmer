"""The user's own choices on the result page: move, remove or add whole sections and
put back cuts, then make the videos again from the saved analysis.

No transcription or AI request is repeated, so a change costs nothing but render
time. The AI's original plan is kept in the report (`ai_keep`); every set of
choices is applied to that plan, so "undo all" is simply an empty set of choices.
"""
import json
import logging
import time
from pathlib import Path

import lecture_trimmer.config as config
from lecture_trimmer.models import KeepRange
from lecture_trimmer.processing.editor import _merge, exclude_ranges

logger = logging.getLogger("trimmer")
TARGETS = ("remove", "theory", "questions")
MIN_PART_SECONDS = 0.3  # removing a section must not leave a flicker of its neighbour's padding


def _ranges(items):
    return [KeepRange(start=float(r["start"]), end=float(r["end"])) for r in items]


def _overlap(start, end, ranges):
    return sum(max(0.0, min(end, r.end) - max(start, r.start)) for r in ranges)


def ai_keep(report):
    """The AI's own plan per video, saved before the first change."""
    return {kind: _ranges(keep) for kind, keep in
            (report.get("ai_keep") or {k: v.get("keep", []) for k, v in report.get("outputs", {}).items()}).items()}


def section_spans(report):
    """Section id -> (start, end, [(cut start, cut end), ...]) from the saved analysis."""
    units = {u["id"]: u for u in report.get("units", [])}
    edits = {e["activity_id"]: e for e in report.get("passage_edits") or []}
    spans = {}
    for a in report.get("activities") or []:
        first, last = units.get(a["first_id"]), units.get(a["last_id"])
        if not first or not last:
            continue
        cuts = []
        for cut in edits.get(a["first_id"], {}).get("cuts", []):
            c0, c1 = units.get(cut["first_id"]), units.get(cut["last_id"])
            if c0 and c1:
                cuts.append((c0["start"], c1["end"]))
        spans[a["first_id"]] = (first["start"], last["end"], cuts)
    return spans


def clean_choices(report, raw):
    """Validate choices sent by the browser against this lecture's own sections.

    `{"sections": {"<id>": "remove" | "theory" | "questions"}, "restored_cuts": [[id, cut index], ...]}`
    Times always come from the saved analysis, never from the browser.
    """
    raw = raw if isinstance(raw, dict) else {}
    spans = section_spans(report)
    outputs = set(report.get("outputs", {}))
    sections = {}
    for key, target in (raw.get("sections") or {}).items():
        try:
            sid = int(key)
        except (TypeError, ValueError):
            raise ValueError("Unknown section") from None
        if sid not in spans or target not in TARGETS:
            raise ValueError("Unknown section or choice")
        if target != "remove" and not ({target, "combined"} & outputs):
            raise ValueError(f"This lecture has no {target} video to add the section to.")
        sections[str(sid)] = target
    restored = set()
    for item in raw.get("restored_cuts") or []:
        try:
            sid, index = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError):
            raise ValueError("Unknown cut") from None
        if sid not in spans or not 0 <= index < len(spans[sid][2]):
            raise ValueError("Unknown cut")
        if sections.get(str(sid)) != "remove":  # a removed section has nothing to put back into
            restored.add((sid, index))
    return {"sections": dict(sorted(sections.items(), key=lambda kv: int(kv[0]))),
            "restored_cuts": [list(x) for x in sorted(restored)]}


def apply_choices(report, choices, pauses=()):
    """New keep ranges per video: the AI plan with the user's choices applied.

    Added speech gets the same dead-air shortening as the AI plan, so an added
    section looks like the rest of the video.
    """
    base = ai_keep(report)
    spans = section_spans(report)
    tighten = None
    if pauses and config.TIGHTEN_PAUSES and report.get("cut_style", "smooth") == "smooth":
        from lecture_trimmer.media.pauses import snap_to_pauses, tighten_pauses
        rule = config.pause_settings(report.get("mode", "balanced"), report.get("subject"))
        def tighten(ranges):
            ranges = snap_to_pauses(ranges, pauses)
            return tighten_pauses(ranges, pauses, min_pause=rule["pause_min"], keep=rule["pause_keep"])[0]
    finish = tighten or (lambda ranges: ranges)
    kinds = {a["first_id"]: a.get("kind") for a in report.get("activities") or []}
    chosen = {int(k): v for k, v in choices.get("sections", {}).items()}
    restored = {}
    for sid, index in choices.get("restored_cuts", []):
        restored.setdefault(sid, set()).add(index)
    planned = {}
    for kind, keep in base.items():
        wanted = (lambda target: target == kind or (kind == "combined" and target in ("theory", "questions")))
        for sid, target in chosen.items():
            start, end, cuts = spans[sid]
            keep = exclude_ranges(keep, [KeepRange(start=start, end=end)])
            if target != "remove" and wanted(target):
                # A teaching section keeps the AI's cuts inside it unless the user put them back.
                # A removed section is one cut over its whole length: adding it brings all of it.
                inner = [] if kinds.get(sid) in ("nonacademic", "uncertain") else [
                    KeepRange(start=a, end=b) for i, (a, b) in enumerate(cuts) if i not in restored.get(sid, ())]
                keep = _merge(keep + finish(exclude_ranges([KeepRange(start=start, end=end)], inner)))
        for sid, indexes in restored.items():
            start, end, cuts = spans[sid]
            target = chosen.get(sid)
            inside = wanted(target) if target else _overlap(start, end, base[kind]) > 0.05 * max(end - start, 1e-6)
            if inside:
                keep = _merge(keep + finish([KeepRange(start=cuts[i][0], end=cuts[i][1]) for i in sorted(indexes)]))
        duration = report.get("duration") or float("inf")
        planned[kind] = [KeepRange(start=max(0.0, r.start), end=min(duration, r.end)) for r in keep
                         if min(duration, r.end) - max(0.0, r.start) >= MIN_PART_SECONDS]
    return planned


def _same(a, b):
    return [(round(r.start, 3), round(r.end, 3)) for r in a] == [(round(r.start, 3), round(r.end, 3)) for r in b]


def remake_videos(report_path, choices, *, progress=None, on_result=None, owner_id=None, stage_gate=None):
    """Apply `choices` to a finished lecture and render only the videos that change."""
    from contextlib import nullcontext
    from lecture_trimmer.media.audio import probe_duration
    from lecture_trimmer.media.cutter import keyframe_times, partition_plans, select_encoder, snap_to_keyframes
    from lecture_trimmer.media.pauses import detect_pauses
    from lecture_trimmer.processing.job_control import check_cancelled
    from lecture_trimmer.processing.pipeline import OUTPUT_TITLES, export_output

    gate = stage_gate or (lambda name: nullcontext())
    callback = progress or (lambda fraction, desc: logger.info(desc))
    def notify(fraction, desc):
        check_cancelled()
        callback(fraction, desc)
    report_path = Path(report_path)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    video = Path(report.get("source") or "")
    if report.get("analysis_only") or not report.get("activities") or not report.get("outputs"):
        raise ValueError("This lecture has no section decisions to change. Retry it first.")
    if not video.is_file():
        raise ValueError("The original lecture video is no longer saved, so new videos cannot be made.")
    choices = clean_choices(report, choices)
    report.setdefault("ai_keep", {k: v.get("keep", []) for k, v in report["outputs"].items()})
    job_dir = report_path.parent
    def save():
        staging = report_path.with_suffix(".partial")
        staging.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        staging.replace(report_path)
        if on_result:
            on_result({**report, "report_path": str(report_path.resolve())})

    notify(0.02, "Applying your choices…")
    duration = report.get("duration") or probe_duration(video)
    try:
        pauses = detect_pauses(video, duration)[0]  # cached from the first run
    except Exception:
        logger.warning("Pause detection unavailable for the edit", exc_info=True)
        pauses = []
    planned = apply_choices(report, choices, pauses)
    cut_style = report.get("cut_style", "smooth")
    if cut_style == "fast":
        keyframes = keyframe_times(video)
        snapped = {k: snap_to_keyframes(r, video, keyframes=keyframes, duration=duration) for k, r in planned.items()}
        if any(exclude_ranges(snapped[k], planned[k]) for k in planned):
            cut_style = "smooth"  # same rule as the first run: never bring back removed speech
        else:
            planned = snapped
    changed = [k for k in planned
               if not _same(planned[k], _ranges(report["outputs"][k].get("keep", [])))
               or report["outputs"][k].get("status") != "ready"
               or not Path(report["outputs"][k].get("path") or "").is_file()]
    stem = Path(report.get("video") or "lecture").stem
    started = time.perf_counter()
    with gate("render"):
        render_plans = partition_plans(planned) if cut_style == "smooth" else planned
        encoder = select_encoder() if cut_style == "smooth" else None
        render_cache = config.TEMP_DIR / "render_cache" / video.stem
        completed_cache = config.TEMP_DIR / "completed_exports" / video.stem
        def drop(old, keep=None):
            if old.is_file() and old != keep and old.parent.resolve() == job_dir.resolve():
                try:
                    old.unlink()
                except OSError:
                    logger.info("Previous video still in use; left in place: %s", old.name)
        for i, kind in enumerate(changed):
            item = report["outputs"][kind]
            old = Path(item.get("path") or "")
            item["keep"] = [r.model_dump() for r in planned[kind]]
            if not planned[kind]:
                item.update(status="no_matching_content", path=None, duration=0)
                drop(old)
                save()
                continue
            notify(0.05 + 0.9 * i / len(changed), f"Making the new {OUTPUT_TITLES[kind]} video…")
            # A new name each time: the old video may still be playing in the browser.
            out = job_dir / f"{stem}_{kind}_edit{int(time.time())}.mp4"
            def export_progress(fraction, desc):
                notify(0.05 + 0.9 * (i + fraction) / len(changed), f"{OUTPUT_TITLES[kind]} — {desc}")
            try:
                result = export_output(video, render_plans[kind], out, cut_style=cut_style, encoder=encoder,
                                       progress=export_progress, render_cache=render_cache,
                                       completed_cache=completed_cache,
                                       dissolve=config.REVISION_DISSOLVE_SECONDS if kind == "revision" else 0.0)
                item.update(result, error=None, error_reference=None)
                drop(old, keep=out)
            except Exception as exc:
                from lecture_trimmer.runtime.diagnostics import record_error
                reference = record_error(exc, stage=f"edit-{kind}", owner=owner_id)
                item.update(status="failed", error="Video export failed", error_reference=reference)
            save()
    report["user_choices"] = choices
    report.setdefault("user_edits", []).append({"time": time.time(), "choices": choices, "videos": changed,
                                                "render_seconds": round(time.perf_counter() - started, 1)})
    failed = sum(item.get("status") == "failed" for item in report["outputs"].values())
    report["status"] = ("failed" if failed == len(report["outputs"]) else "partial") if failed else "complete"
    try:
        from lecture_trimmer.ui.review import write_review_page
        write_review_page(report, job_dir / "review.html")
    except Exception:
        logger.warning("Could not refresh the review page", exc_info=True)
    save()
    notify(1.0, "New videos are ready" if changed else "Nothing changed; the videos are already up to date")
    return {**report, "report_path": str(report_path.resolve())}
