"""Join finished "Revision one-shot" videos into one MP4 with a chapter per lecture.

    python tools/join_revision.py revision_orders/optics.json --out "output/Optics one-shot.mp4"

The order file lists the lectures in teaching order:
    {"title": "Optics one-shot", "lectures": [{"url": "...", "chapter": "...", "date": "..."}, ...]}
Each lecture is found by its link's file name (e.g. 45219cfb-..._720p.mp4) in the
analysis reports of this project and of the installed app. Nothing is re-encoded
when all parts share the same format, so joining takes a few minutes.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def report_dirs():
    dirs = [ROOT / "output"]
    local = os.getenv("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "LectureTrimmer" / "output")
    return [d for d in dirs if d.is_dir()]


def find_revisions():
    """Video file name -> newest ready revision video path."""
    found = {}
    for folder in report_dirs():
        for report_path in folder.glob("*/analysis.json"):
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            item = (report.get("outputs") or {}).get("revision") or {}
            path = Path(item.get("path") or "")
            if item.get("status") != "ready" or not path.is_file():
                continue
            name = report.get("video") or ""
            mtime = path.stat().st_mtime
            if name not in found or found[name][0] < mtime:
                found[name] = (mtime, path, report)
    return {k: (v[1], v[2]) for k, v in found.items()}


def probe(path: Path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    streams = tuple(sorted((s.get("codec_type"), s.get("codec_name"), s.get("width"), s.get("height"),
                            s.get("r_frame_rate"), s.get("sample_rate"), s.get("channels"))
                           for s in data["streams"]))
    return streams, float(data["format"]["duration"])


def clock(seconds):
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("order", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--allow-missing", action="store_true", help="join the lectures that are ready, skip the rest")
    args = ap.parse_args()
    plan = json.loads(args.order.read_text(encoding="utf-8"))
    ready = find_revisions()
    parts, missing = [], []
    for number, lecture in enumerate(plan["lectures"], 1):
        name = Path(urlsplit(lecture["url"]).path).name
        if name in ready:
            parts.append((number, lecture, *ready[name]))
        else:
            missing.append(f"{number}. {lecture.get('chapter', '')} {lecture.get('date', '')} ({name})")
    if missing:
        print("No finished revision video yet for:\n  " + "\n  ".join(missing))
        if not args.allow_missing or not parts:
            return 1
    formats = {}
    chapters, start = [], 0.0
    for number, lecture, path, _report in parts:
        streams, length = probe(path)
        formats.setdefault(streams, []).append(number)
        chapters.append((start, start + length, f"Lecture {number}: {lecture.get('chapter', '')} ({lecture.get('date', '')})"))
        start += length
    if len(formats) > 1:
        print("The revision videos have different formats, so they cannot be joined without re-encoding:")
        for streams, numbers in formats.items():
            print("  lectures", numbers, streams)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        listing = Path(tmp) / "parts.txt"
        listing.write_text("".join("file '" + str(p[2]).replace("'", "'\\''") + "'\n" for p in parts), encoding="utf-8")
        meta = Path(tmp) / "chapters.txt"
        lines = [";FFMETADATA1", f"title={plan.get('title', 'Revision one-shot')}"]
        for begin, end, title in chapters:
            lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(begin * 1000)}", f"END={int(end * 1000)}",
                      "title=" + title.replace("=", "\\=").replace(";", "\\;").replace("#", "\\#")]
        meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
        partial = args.out.with_suffix(".partial.mp4")
        cmd = ["ffmpeg", "-v", "error", "-stats", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
               "-i", str(meta), "-map", "0", "-map_metadata", "1", "-map_chapters", "1",
               "-c", "copy", "-movflags", "+faststart", str(partial)]
        print(f"Joining {len(parts)} lectures, {clock(start)} in total…")
        subprocess.run(cmd, check=True)
    _streams, joined = probe(partial)
    if abs(joined - start) > max(2.0, 0.002 * start):
        print(f"Joined length {clock(joined)} differs from the parts ({clock(start)}); kept as {partial}")
        return 1
    partial.replace(args.out)
    index = args.out.with_suffix(".chapters.txt")
    index.write_text("\n".join(f"{clock(b)} {t}" for b, _e, t in chapters) + "\n", encoding="utf-8")
    print(f"Done: {args.out} ({clock(joined)})\nChapter list: {index}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
