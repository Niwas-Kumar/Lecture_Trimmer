"""Configuration for the lecture trimmer."""
import os
import shutil
from pathlib import Path

from dotenv import load_dotenv
from desktop_runtime.desktop_paths import DATA_ROOT, RESOURCE_ROOT, FROZEN
from lecture_trimmer.paths import APPLICATION_ROOT

if not FROZEN:
    load_dotenv(APPLICATION_ROOT / ".env")
_bundled_bin = RESOURCE_ROOT / "bin"
if _bundled_bin.is_dir():
    os.environ["PATH"] = str(_bundled_bin) + os.pathsep + os.environ.get("PATH", "")

# === Ensure FFmpeg is in PATH (winget installs to a non-standard location) ===
if not shutil.which("ffmpeg"):
    _winget = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    for _p in _winget.rglob("ffmpeg.exe"):
        os.environ["PATH"] = str(_p.parent) + os.pathsep + os.environ.get("PATH", "")
        break

# === Paths ===
PROJECT_ROOT = APPLICATION_ROOT
OUTPUT_DIR = DATA_ROOT / "output"
TEMP_DIR = DATA_ROOT / "temp"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)

# === API keys ===
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
# Installed copies fall back to the key the owner packaged into the installer.
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
if not GROQ_API_KEY and FROZEN:
    from lecture_trimmer.runtime.bundled_keys import read as _read_bundled_key
    GROQ_API_KEY = _read_bundled_key(RESOURCE_ROOT)
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "")

# === Audio ===
AUDIO_SAMPLE_RATE = 16000
ASR_CHUNK_SECONDS = 120  # bounded uploads; completed cloud chunks survive retries

# === Speech recognition ===
# "gateway-transcribe": Gemini Transcribe through the gateway (needs a gateway sign-in; paid per audio second).
# "groq": Groq Whisper with the owner's key (free allowance). Without a gateway session Groq is used.
SPEECH_ENGINE = os.getenv("TRIMMER_SPEECH_ENGINE", "gateway-transcribe").strip().lower()
# The gateway's native endpoint accepts only the vertex_ai/ name (the plain name gets HTTP 403).
GATEWAY_ASR_MODEL = os.getenv("GATEWAY_ASR_MODEL", "vertex_ai/gemini-3.5-transcribe-preview")
# Each upload is one stretch of speech between measured pauses. The gateway's native endpoint
# returns Google's word timings (2026-10-19: median 0.07 s from Groq's at every piece
# size), so pieces are sized for the fewest requests that transcribe reliably. On a
# 15-min sample, 60 s pieces plus the sparse-reply retry below missed 4.4% of Groq's
# words with 30 requests (12 s pieces: 6.4%, 70 requests) at the same cost. A reply
# without timings falls back to timing words from the pauses, which suits short pieces.
GATEWAY_ASR_PIECE_SECONDS = float(os.getenv("GATEWAY_ASR_PIECE_SECONDS", "60"))
GATEWAY_ASR_PIECE_MAX_SECONDS = float(os.getenv("GATEWAY_ASR_PIECE_MAX_SECONDS", "90"))
GATEWAY_ASR_PARALLEL_REQUESTS = max(1, int(os.getenv("GATEWAY_ASR_PARALLEL_REQUESTS", "8")))
# Silence inside a piece longer than this is shortened before upload (billing is per second sent).
GATEWAY_ASR_SQUEEZE_SECONDS = 1.0
# Transcribe sometimes locks onto the language of a piece's opening words and leaves
# the rest out (2026-10-19: such replies had under 1 word per second, normal ones about
# 3; the same audio always gets the same reply, but its speech cut at the pauses comes
# back complete). A sparse piece is re-sent as shorter pieces: ~12 s first when it is
# long, then one piece per speech stretch. Pieces under 6 s are not checked.
GATEWAY_ASR_MIN_WORDS_PER_SECOND = 1.0
GATEWAY_ASR_SPARSE_MIN_SECONDS = 6.0
GATEWAY_ASR_RETRY_SECONDS = 12.0
GATEWAY_ASR_RETRY_MAX_SECONDS = 20.0
GATEWAY_ASR_STRETCH_MAX_SECONDS = 8.0

# === Groq Whisper ===
GROQ_ASR_MODEL = "whisper-large-v3-turbo"
GROQ_PARALLEL_REQUESTS = 2          # avoid saturating slower upload connections
GROQ_MAX_RETRIES = 3               # explicit retries; SDK retries are disabled

# === Classification ===
# "auto" uses Claude if ANTHROPIC_API_KEY is set, otherwise Gemini if GOOGLE_API_KEY is set.
CLASSIFIER_BACKEND = os.getenv("CLASSIFIER_BACKEND", "auto")   # auto | claude | gemini

CLAUDE_MODEL = "claude-opus-5-5"

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")  # semantic quality; fewer whole-activity requests
GEMINI_FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()]
# Classification is structured extraction, not open reasoning. Unbounded thinking on a
# 2-hour transcript once spent the whole 65k output budget (reply cut off, ₹62 lost).
# Set to an empty string to let the model decide.
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "low").strip().lower()
# Edit passes judge what is chatter inside teaching, so they think more than the map. Unbounded
# thinking there was ~60k of a lecture's ~72k billed output tokens (₹51 of ₹76) for ~1k-token
# answers. Output costs ~6x input on the gateway (≈₹855 vs ₹142 per million tokens). Empty = model default.
GEMINI_EDIT_THINKING_LEVEL = os.getenv("GEMINI_EDIT_THINKING_LEVEL", "medium").strip().lower()
GEMINI_PARALLEL_REQUESTS = 3        # free tier is ~10-15 requests/min; backoff handles 429
GEMINI_MAX_RETRIES = 5
UNIT_SECONDS = 8           # evidence units; editing is on complete teaching activities
WINDOW_SECONDS = 600       # each API call sees a 10-minute window of units...
WINDOW_OVERLAP_SECONDS = 60  # ...overlapping the previous one so context isn't lost
CLASSIFY_PARALLEL_REQUESTS = 8
SPEECH_SNAP_SECONDS = 3.0  # move cut points up to this far to land on a sentence boundary

# === Trimming modes ===
# Both modes independently remove nonacademic speech, including inside exercises.
# Both protect academic reinforcement; concise mode permits shorter unrelated interruptions.
MODES = {
    "balanced": dict(
        # ~4 s evidence units: short enough that filler phrases are separate units.
        unit_seconds=4,
        keep_labels={"core_teaching", "worked_example", "doubt_solving", "low_density_teaching"},
        min_gap_to_cut=2.0, min_keep_island=0.0, edge_padding=0.15,
        # Dead air longer than pause_min is shortened to pause_keep seconds.
        pause_min=3.0, pause_keep=1.2,
        # A removable stretch this short between kept teaching is not worth a visible jump.
        bridge_seconds=10.0,
    ),
    "aggressive": dict(
        unit_seconds=4,
        keep_labels={"core_teaching", "worked_example", "doubt_solving"},
        min_gap_to_cut=1.0, min_keep_island=0.0, edge_padding=0.1,
        pause_min=2.0, pause_keep=0.8,
        bridge_seconds=6.0,
    ),
}
# Students copy the board in these subjects, so silences are shortened less.
BOARD_WORK_SUBJECTS = {"mathematics", "physics", "chemistry", "commerce", "aptitude"}
# Revision one-shot jobs: Study-essentials settings plus a stricter revision edit note.
MODES["revision"] = dict(MODES["aggressive"])
BOARD_WORK_PAUSES = {"balanced": dict(pause_min=5.0, pause_keep=3.0),
                     "aggressive": dict(pause_min=3.0, pause_keep=1.5),
                     "revision": dict(pause_min=3.0, pause_keep=1.5)}
# Many small cuts feel worse than a few seconds of extra speech: an activity keeps at
# most this many cuts per 10 minutes (never fewer than MIN_CUTS_PER_ACTIVITY).
MAX_CUTS_PER_10_MIN = 6
MIN_CUTS_PER_ACTIVITY = 3


def pause_settings(mode, subject=None):
    settings = MODES[mode]
    if subject in BOARD_WORK_SUBJECTS:
        return BOARD_WORK_PAUSES.get(mode, {"pause_min": settings["pause_min"], "pause_keep": settings["pause_keep"]})
    return {"pause_min": settings["pause_min"], "pause_keep": settings["pause_keep"]}
# Put teaching illustrations in the questions video as well as the theory video.
ILLUSTRATIONS_IN_QUESTIONS = os.getenv("TRIMMER_ILLUSTRATIONS_IN_QUESTIONS", "").lower() in {"1", "true", "yes"}
# Background from the other category (e.g. a derivation needed by a question) is
# copied into a single-category video only when it is at most this long; longer
# background stays in its own video and the review panel says where to find it.
MAX_CONTEXT_SECONDS = float(os.getenv("TRIMMER_MAX_CONTEXT_SECONDS", "180"))
# Batch processing: lectures analysed by the AI at the same time, and the total
# number of AI requests in flight across all of them (keeps the gateway within its limits).
# Revision video: check silent pauses for board writing before shortening them.
# Revision video: cross-dissolve at each cut (seconds) to hide jump cuts; 0 = hard cuts.
REVISION_DISSOLVE_SECONDS = float(os.getenv("TRIMMER_REVISION_DISSOLVE", "0.3"))
# Revision video: kept fragments shorter than this are joined to a neighbour when the gap is short.
REVISION_MIN_FRAGMENT_SECONDS = 2.0
REVISION_FRAGMENT_BRIDGE_SECONDS = 8.0
REVISION_BOARD_CHECK = os.getenv("TRIMMER_REVISION_BOARD_CHECK", "1").lower() not in {"0", "false", "no"}
PARALLEL_ANALYSES = max(1, int(os.getenv("TRIMMER_PARALLEL_ANALYSES", "3")))
AI_MAX_CONCURRENT_REQUESTS = max(1, int(os.getenv("TRIMMER_AI_MAX_CONCURRENT_REQUESTS", "6")))
# Set to 0 to keep every pause exactly as recorded.
TIGHTEN_PAUSES = os.getenv("TRIMMER_TIGHTEN_PAUSES", "1").lower() not in {"0", "false", "no"}
DEFAULT_MODE = os.getenv("TRIM_MODE", "balanced")

# Legacy helper defaults. The shared pipeline passes mode settings per run.
KEEP_LABELS = MODES[DEFAULT_MODE]["keep_labels"]

# A cut's edges are moved inward to sentence ends (from the word timings) so neither
# kept side starts or ends mid-sentence; each edge moves at most this far. Keeps more,
# never less: measured 2026-10-19, a cut ended on "...कोई दिक्कत नहीं है। इन जनरल कंपैरिजन"
# and clipped the first words of the explanation that followed.
SENTENCE_FIT_SECONDS = 8.0

# === Edit-list smoothing ===
MIN_GAP_TO_CUT = MODES[DEFAULT_MODE]["min_gap_to_cut"]    # removed stretches shorter than this are kept
MIN_KEEP_ISLAND = MODES[DEFAULT_MODE]["min_keep_island"]  # kept stretches shorter than this are dropped
EDGE_PADDING = MODES[DEFAULT_MODE]["edge_padding"]        # seconds added before/after every kept range
