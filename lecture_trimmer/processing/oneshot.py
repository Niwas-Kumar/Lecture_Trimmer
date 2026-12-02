"""Join finished "Revision one-shot" videos into one MP4 with a chapter per lecture.

The lecture order comes from a sheet import (saved under revision_orders/). Each
lecture is matched to the newest finished revision video whose source file name
is the link's file name (e.g. 45219cfb-..._720p.mp4). Nothing is re-encoded, so
joining takes minutes. Used by the app's "Join into one video" button and by
tools/join_revision.py.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit


class JoinError(RuntimeError):
    pass


def link_name(url: str) -> str:
    return Path(urlsplit(url).path).name


def clock(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def read_order(path: Path) -> dict:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise JoinError("The lecture order file could not be read.") from None
    if not isinstance(plan.get("lectures"), list) or not plan["lectures"]:
        raise JoinError("The lecture order file lists no lectures.")
    return plan


def plan_parts(plan: dict, ready: dict):
    """ready: link file name -> revision video path. Returns (parts, missing) in sheet order."""
    parts, missing = [], []
    for number, lecture in enumerate(plan["lectures"], 1):
        name = link_name(str(lecture.get("url") or ""))
        label = f"Lecture {number}: {lecture.get('chapter') or name}" + (
            f" ({lecture['date']})" if lecture.get("date") else "")
        path = ready.get(name)
        if path and Path(path).is_file():
            parts.append((number, label, Path(path)))
        else:
            missing.append(label)
    return parts, missing


def probe(path: Path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    data = json.loads(out)
    streams = tuple(sorted((s.get("codec_type"), s.get("codec_name"), s.get("width"), s.get("height"),
                            s.get("r_frame_rate"), s.get("sample_rate"), s.get("channels"))
                           for s in data["streams"]))
    return streams, float(data["format"]["duration"])


def safe_title(title: str) -> str:
    clean = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title))
    return clean.strip(" .")[:100] or "Revision one-shot"


def join(parts, out: Path, title: str, progress=None, cancelled: threading.Event | None = None) -> dict:
    """Join (number, label, path) parts into `out` with chapters. Returns {path, duration, chapters}."""
    if not parts:
        raise JoinError("No finished revision videos to join yet.")
    formats, chapters, start = {}, [], 0.0
    for number, label, path in parts:
        streams, length = probe(path)
        formats.setdefault(streams, []).append(number)
        chapters.append((start, start + length, label))
        start += length
    if len(formats) > 1:
        groups = "; ".join("lectures " + ", ".join(map(str, n)) for n in formats.values())
        raise JoinError("These revision videos have different video formats, so they cannot be joined "
                        f"without re-encoding ({groups}).")
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(out.stem + ".partial.mp4")
    with tempfile.TemporaryDirectory() as tmp:
        listing = Path(tmp) / "parts.txt"
        listing.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for _n, _l, p in parts),
                           encoding="utf-8")
        meta = Path(tmp) / "chapters.txt"
        lines = [";FFMETADATA1", "title=" + _escape(title)]
        for begin, end, label in chapters:
            lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(begin * 1000)}", f"END={int(end * 1000)}",
                      "title=" + _escape(label)]
        meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cmd = ["ffmpeg", "-v", "error", "-nostats", "-progress", "pipe:1", "-y", "-f", "concat", "-safe", "0",
               "-i", str(listing), "-i", str(meta), "-map", "0", "-map_metadata", "1", "-map_chapters", "1",
               "-c", "copy", "-movflags", "+faststart", str(partial)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            for line in proc.stdout:
                if cancelled is not None and cancelled.is_set():
                    proc.kill()
                    break
                if line.startswith("out_time_us=") and progress:
                    try:
                        progress(min(0.99, int(line.split("=", 1)[1]) / 1e6 / start))
                    except ValueError:
                        pass
            error = proc.stderr.read()
            code = proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
    if cancelled is not None and cancelled.is_set():
        partial.unlink(missing_ok=True)
        raise JoinError("Joining was stopped.")
    if code != 0:
        partial.unlink(missing_ok=True)
        raise JoinError("FFmpeg could not join the videos: " + (error.strip().splitlines() or ["unknown error"])[-1][:200])
    _streams, joined = probe(partial)
    if abs(joined - start) > max(2.0, 0.002 * start):
        raise JoinError(f"The joined video is {clock(joined)} long but the parts add up to {clock(start)}; "
                        f"it was kept as {partial.name} for checking.")
    partial.replace(out)
    index = out.with_suffix(".chapters.txt")
    index.write_text("\n".join(f"{clock(b)} {label}" for b, _e, label in chapters) + "\n", encoding="utf-8")
    return {"path": str(out), "duration": joined,
            "chapters": [{"start": round(b, 2), "title": label} for b, _e, label in chapters]}


def _escape(text: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", text)
