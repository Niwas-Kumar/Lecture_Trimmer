"""Read a lecture list from a Google Sheet: rows copied from Sheets, a CSV, or a
sheet link shared as "Anyone with the link".

Each row with a video link becomes one lecture, in sheet order. The chapter
(or subject/topic) column becomes the lecture's subject hint. The order is saved
so `tools/join_revision.py` can join the revision videos in the same order.
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
from pathlib import Path

URL = re.compile(r"^https?://\S+$", re.I)
SHEET = re.compile(r"^https://docs\.google\.com/spreadsheets/d/([\w-]{20,})", re.I)
MAX_LECTURES = 50
COLUMNS = {
    "chapter": ("chapter", "topic", "subject", "lecture name", "lecture_name", "title", "name"),
    "faculty": ("faculty", "teacher", "educator"),
    "date": ("lecture_starttime", "start", "date", "time"),
    "type": ("lecturetype", "lecture type", "type"),
}


class SheetError(ValueError):
    pass


def fetch_sheet(link: str) -> str:
    """CSV of a sheet shared as 'Anyone with the link'."""
    import requests
    match = SHEET.match(link.strip())
    if not match:
        raise SheetError("Paste a Google Sheets link (docs.google.com/spreadsheets/…) or the copied rows.")
    gid = re.search(r"[#&?]gid=(\d+)", link)
    url = f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?format=csv" + (f"&gid={gid.group(1)}" if gid else "")
    try:
        response = requests.get(url, timeout=20)
    except requests.RequestException:
        raise SheetError("Google Sheets could not be reached. Check the connection and try again.") from None
    private = (response.status_code in (401, 403) or "accounts.google.com" in response.url
               or "text/html" in response.headers.get("content-type", ""))
    if private:
        raise SheetError("This sheet is private, so the app cannot open it. Click \"Download it with my Chrome "
                         "login\" and choose the downloaded .csv file, or select the rows in Google Sheets (with the "
                         "header row), press Ctrl+C and paste them here.")
    if response.status_code != 200:
        raise SheetError(f"Google Sheets refused the link (HTTP {response.status_code}).")
    response.encoding = "utf-8"
    return response.text


def _cell(row, index):
    return row[index].strip() if index is not None and index < len(row) else ""


def parse_rows(text: str) -> list[dict]:
    """Lectures in sheet order: {url, chapter, faculty, date, type}."""
    text = text.replace("\r\n", "\n").strip("\n")
    if not text.strip():
        raise SheetError("Nothing was pasted.")
    first = text.split("\n", 1)[0]
    delimiter = "\t" if "\t" in first else ","
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
    width = max(len(r) for r in rows)
    counts = [sum(bool(URL.match(_cell(r, i))) for r in rows) for i in range(width)]
    if not max(counts, default=0):
        raise SheetError("No video links were found. Include the column with the video links.")
    link_col = counts.index(max(counts))
    header = rows[0] if not URL.match(_cell(rows[0], link_col)) else []
    names = [h.strip().lower() for h in header]
    columns = {}
    for key, words in COLUMNS.items():
        for word in words:  # earlier words win: 'chapter' beats 'subject' beats 'title'
            hit = next((i for i, n in enumerate(names) if word in n and i != link_col and i not in columns.values()), None)
            if hit is not None:
                columns[key] = hit
                break
    lectures = []
    for row in rows[1:] if header else rows:
        url = _cell(row, link_col)
        if not URL.match(url):
            continue
        lectures.append({"url": url, **{k: _cell(row, i) for k, i in columns.items()}})
    if not lectures:
        raise SheetError("No video links were found under the header row.")
    if len(lectures) > MAX_LECTURES:
        raise SheetError(f"Found {len(lectures)} lectures; add at most {MAX_LECTURES} at a time.")
    return lectures


def save_order(lectures: list[dict], folder: Path, name: str = "") -> Path:
    chapters = list(dict.fromkeys(l.get("chapter") for l in lectures if l.get("chapter")))
    faculty = list(dict.fromkeys(l.get("faculty") for l in lectures if l.get("faculty")))
    title = name.strip() or " + ".join(chapters[:3]) or "Revision one-shot"
    if faculty and not name.strip():
        title += f" ({', '.join(faculty[:2])})"
    slug = re.sub(r"[^\w-]+", "-", title.lower()).strip("-")[:60] or "lectures"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{slug}-{time.strftime('%Y%m%d-%H%M')}.json"
    path.write_text(json.dumps({"title": title, "lectures": lectures}, indent=1, ensure_ascii=False), encoding="utf-8")
    return path
