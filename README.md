# Lecture Trimmer

**Turn long recorded live classes into short, focused study videos — automatically.**

A 2–3 hour live class is mostly not teaching: attendance, waiting for answers in chat,
audio checks, motivation talk, repeated questions. Lecture Trimmer listens to the whole
lecture, understands what the teacher is doing at every moment, and cuts it into clean
videos a student can actually revise from — without losing a single formula, step or answer.

> **Real result:** a full 21-lecture Optics course (47 h 25 min of live classes) became one
> chaptered revision video of **23 h 33 min — 50.4 % shorter**, with no manual editing.

---

## What it makes

From one lecture you choose any of these outputs:

| Output | What's inside |
|---|---|
| **Theory** | Concepts, definitions, derivations, explanatory examples, concept doubts, exam tips |
| **Questions** | Every solved question from statement to final answer, plus doubts about it |
| **Theory + Questions** | Both, in original order, with chatter and interruptions removed |
| **Revision one-shot** | Theory + only the *key* questions (new formula, new type, traps). Many lectures can be joined into one video with a chapter per lecture |

## Features

- **Understands teaching, not just silence.** An AI editor labels every section (concept,
  question, doubt, recap, logistics, waiting, off-topic…). The program, not the model,
  decides which video each part goes to, and verifies the model's claims against the transcript.
- **Safe by design.** When unsure, it keeps. Question statements, answers, corrections,
  signs and units are never cut. Cuts land only between full sentences and inside silences.
- **Smooth to watch.** Short gaps are bridged instead of creating jump cuts, cut density is
  limited, and long pauses are shortened (less in board-heavy subjects so students can copy).
- **Hindi, English and Hinglish** lectures, with subject packs for physics, chemistry,
  maths, biology, commerce, languages and more.
- **Batch studio.** Drop in many videos, paste video links, or import a whole course from a
  Google Sheet in class order. Lectures move through an assembly line (prepare → transcribe
  → analyse → render) in parallel, survive restarts, and retry without paying twice.
- **Review every decision.** A timeline of the original lecture shows what went where and
  why; click any section to watch it. Flagged sections are highlighted for a human check.
- **Fast rendering.** GPU encoding (NVIDIA NVENC / Intel Quick Sync) with a software
  fallback; shared sections are encoded once for all outputs; results are checksum-verified.
- **Cost-aware.** Shows the estimated AI cost before starting and the real cost per lecture.
- **Desktop app.** A Windows installer with Google sign-in, signed auto-updates and a
  one-click support report — no Python needed for users.

## How it works

```text
 video ─► audio ─► speech-to-text ─► AI section map ─► editing rules ─► render ─► MP4s + report
                   (word timings)     (what is the      (what to keep,   (FFmpeg,
                                       teacher doing?)   where to cut)    GPU)
```

1. **Transcribe** — Gemini Transcribe or Groq Whisper, in pieces split at real pauses, with word timings.
2. **Map the lecture** — the AI marks complete learning activities and quotes each question
   it finds; quotes that don't exist in the transcript are sent back for correction.
3. **Edit** — remove unrelated passages, then tighten filler and waiting inside teaching,
   under strict limits (never more than about a third of a section).
4. **Render** — cut on silences, join, check audio/video sync frame by frame.

Full details: [How it works](docs/HOW_IT_WORKS.md) · [Cutting rules (PDF)](docs/Lecture_Trimmer_Cutting_Rules.pdf) · [Architecture](docs/ARCHITECTURE.md)

## Tech stack

**Python 3.11** · FastAPI · **React + TypeScript** (Vite) · FFmpeg · Google Gemini
(structured outputs) · Groq Whisper · Google OAuth · PyInstaller + Inno Setup · 280+ offline tests

## Quick start

Requires Python 3.11+ and `ffmpeg` / `ffprobe` on PATH.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env     # add GROQ_API_KEY and GOOGLE_API_KEY (or ANTHROPIC_API_KEY)
python app.py                   # opens the studio in your browser
```

Or from the command line:

```powershell
python main.py lecture.mp4
python main.py lecture.mp4 --outputs questions --context "Class 12 Physics, Electrostatics"
python main.py lecture.mp4 --mode aggressive --language Hindi
```

### Ways to run it

| Mode | For | Guide |
|---|---|---|
| Local (default) | Yourself, with your own API keys | this README |
| Desktop | A team: Google sign-in, AI through your own gateway, no keys on user PCs | [DESKTOP_SETUP.md](docs/DESKTOP_SETUP.md) |
| Hosted | A server behind HTTPS with a private Google Sheet allowlist | [AUTH_SETUP.md](docs/AUTH_SETUP.md) |

## Project structure

```text
lecture_trimmer/
    analysis/       AI prompts, section mapping, subject packs
    processing/     pipeline, cut planning, revision one-shot, joining
    media/          audio, transcription, pauses, FFmpeg rendering
    server/         FastAPI API, job queue, link and sheet import
    auth/           Google sign-in (desktop and hosted)
    integrations/   AI gateway client, usage accounting
frontend/           React studio (built into lecture_trimmer/web/dist)
tools/              desktop build, installer, release and evaluation tools
tests/              offline regression tests, including real FFmpeg exports
```

## Tests

```powershell
python -m unittest discover -s tests
```

The suite makes no paid API calls. `tools/evaluate_runs.py` measures run-to-run agreement
and must-keep recall on hand-checked lectures, so prompt changes are judged by numbers.

## Author

Built by [Niwas Kumar](https://github.com/Niwas-Kumar).
