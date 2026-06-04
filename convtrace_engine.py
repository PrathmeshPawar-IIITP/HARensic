"""
ConvTrace — Extraction Engine
==============================
Wraps HARensic's validated extraction pipeline verbatim.
Nothing in this file reimplements HAR parsing, platform detection,
SSE decoding, chunk reconstruction, or attribution logic.

Pipeline (all from HARensic — authoritative):
  1. load_har()          parsers/loader.py        — HAR file loader
  2. get_entries()       parsers/loader.py        — HAR entry list
  3. detect_platform()   parsers/detection.py     — multi-platform detection
  4. run_analysis()      parsers/router.py        — full extraction + attribution
     ├─ parse_chatgpt()  parsers/chatgpt.py       — ChatGPT SSE + request parsing
     ├─ parse_claude()   parsers/claude.py        — Claude SSE stream parsing
     └─ parse_gemini()   parsers/gemini.py        — Gemini chunked-RPC parsing

ConvTrace then filters B_prompt artifacts to:
  user_prompt  + ai_response / ai_generated_response
and pairs them into (User, AI) turn rows with timestamps.

Output schema:
  seq, timestamp_utc, platform, conversation_id, turn_id, actor, content
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timezone, timedelta
from typing import Optional

# ── Wire HARensic path ───────────────────────────────────────────────────────
_HERE     = os.path.dirname(os.path.abspath(__file__))
_HARENSIC = os.path.join(_HERE, "HARensic")
if _HARENSIC not in sys.path:
    sys.path.insert(0, _HARENSIC)

# ── Import HARensic components (DO NOT reimplement) ──────────────────────────
from parsers.loader     import load_har, get_entries   # HAR loader
from parsers.detection  import detect_platform         # platform detection
from parsers.router     import run_analysis            # full pipeline


# ── ConvTrace output schema ───────────────────────────────────────────────────
FIELDNAMES = [
    "seq", "timestamp_utc", "platform",
    "conversation_id", "turn_id", "actor", "content",
]

# Artifacts retained from HARensic B_prompt section
_CONV_ARTIFACTS = {
    "user_prompt",
    "ai_response",
    "ai_generated_response",
    "generation_timing",   # kept for timestamp derivation only; not in output
}


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _platform_label(pid: str) -> str:
    """Map HARensic platform_id to human display name."""
    return {
        "chatgpt":           "ChatGPT",
        "claude":            "Claude",
        "gemini":            "Gemini",
        "anthropic_console": "Claude",
        "openai_playground": "ChatGPT",
        "google_ai_studio":  "Gemini",
    }.get(pid, pid.replace("_", " ").title())


def _entry_ts(entries: list, idx: Optional[int]) -> str:
    """Return startedDateTime for HAR entry at idx, or ''."""
    if idx is None or idx < 0 or idx >= len(entries):
        return ""
    return entries[idx].get("startedDateTime", "")


def _add_ms(ts: str, ms: float) -> str:
    """Add milliseconds to an ISO 8601 timestamp."""
    if not ts or not ms:
        return ts
    ts_clean = ts.rstrip("Z").replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(ts_clean, fmt).replace(tzinfo=timezone.utc)
            dt2 = dt + timedelta(milliseconds=ms)
            return dt2.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt2.microsecond // 1000:03d}Z"
        except ValueError:
            continue
    return ts


def _entry_idx(har_location: str) -> Optional[int]:
    """
    Extract HAR entry index from a HARensic har_location string.
    Handles:
      'SSE delta stream (HAR entry #59)'
      'POST Body Entry #5'
      'SSE Stream Entry #5'
      'Response Entry #49'
      'POST StreamGenerate Entry #9'
    """
    m = re.search(r"(?:entry\s*#?|Entry\s*#?)(\d+)", har_location, re.IGNORECASE)
    return int(m.group(1)) if m else None


def _conv_id(results: dict) -> str:
    """Pull the primary conversation_id from A_identity."""
    for row in results.get("A_identity", []):
        if row.get("artifact") == "conversation_id":
            val = row.get("value", "")
            # strip trailing ' ("title")' annotation HARensic appends
            val = re.sub(r'\s+\(["\'].*["\']\)\s*$', '', val)
            val = re.sub(r'\s+\(.*\)\s*$', '', val).strip()
            if val:
                return val
    return ""


# ─────────────────────────────────────────────────────────────────────────────
# Platform-specific turn reconstructors
# These operate purely on HARensic B_prompt artifacts — no re-parsing.
# ─────────────────────────────────────────────────────────────────────────────

def _reconstruct_claude(artifacts: list, entries: list,
                         conv_id: str, platform: str) -> list:
    """
    Claude B_prompt ordering (from HARensic parsers/claude.py):
      user_prompt → ai_response → generation_timing → stop_reason → … (per turn)

    Timestamp sources:
      User : startedDateTime of the completion entry (har_location 'POST Body Entry #N')
      AI   : content_block start_timestamp from generation_timing value
    """
    turns = []
    cur_prompt = cur_response = cur_timing = cur_idx = None

    for art in artifacts:
        name = art.get("artifact", "")
        val  = art.get("value", "")
        loc  = art.get("har_location", "")

        if name == "user_prompt":
            if cur_prompt is not None and cur_response is not None:
                turns.append((cur_prompt, cur_response, cur_timing, cur_idx))
            cur_prompt   = val
            cur_response = None
            cur_timing   = None
            cur_idx      = _entry_idx(loc)

        elif name in ("ai_response", "ai_generated_response"):
            cur_response = val
            if cur_idx is None:
                cur_idx = _entry_idx(loc)

        elif name == "generation_timing":
            cur_timing = val

    if cur_prompt is not None and cur_response is not None:
        turns.append((cur_prompt, cur_response, cur_timing, cur_idx))

    rows = []
    seq  = 1
    for turn_num, (prompt, response, timing, idx) in enumerate(turns, 1):
        turn_id  = f"T{turn_num}"
        user_ts  = _entry_ts(entries, idx) or ""

        # AI timestamp: extract start_timestamp from HARensic generation_timing value
        # format: "start=2026-05-06T10:33:10.155837Z  stop=…  duration=…"
        ai_ts = ""
        if timing:
            m = re.search(r"start=(\S+?)(?:\s|$)", timing)
            if m:
                ai_ts = m.group(1).rstrip(",")
                if not ai_ts.endswith("Z"):
                    ai_ts += "Z"

        rows += [
            {"seq": seq,   "timestamp_utc": user_ts,        "platform": platform,
             "conversation_id": conv_id, "turn_id": turn_id,
             "actor": "User", "content": prompt},
            {"seq": seq+1, "timestamp_utc": ai_ts or user_ts, "platform": platform,
             "conversation_id": conv_id, "turn_id": turn_id,
             "actor": "AI",   "content": response},
        ]
        seq += 2

    return rows


def _reconstruct_chatgpt(artifacts: list, entries: list,
                          conv_id: str, platform: str) -> list:
    """
    ChatGPT B_prompt ordering (from HARensic parsers/chatgpt.py):
      user_prompt rows come from request bodies (no entry index in har_location)
      ai_generated_response rows come from SSE delta stream (HAR entry #N)

    Strategy: pair user_prompt[i] with ai_generated_response[i] by position.
    Timestamp: HAR entry startedDateTime for User; +entry.time(ms) for AI.
    """
    user_rows = [a for a in artifacts if a.get("artifact") == "user_prompt"]
    ai_rows   = [a for a in artifacts if a.get("artifact") == "ai_generated_response"]

    rows = []
    seq  = 1
    for turn_num, (up, ai) in enumerate(zip(user_rows, ai_rows), 1):
        turn_id   = f"T{turn_num}"
        ai_loc    = ai.get("har_location", "")
        idx       = _entry_idx(ai_loc)
        user_ts   = _entry_ts(entries, idx)
        ai_ts     = _add_ms(user_ts, entries[idx].get("time", 0) if idx is not None and idx < len(entries) else 0)

        rows += [
            {"seq": seq,   "timestamp_utc": user_ts, "platform": platform,
             "conversation_id": conv_id, "turn_id": turn_id,
             "actor": "User", "content": up.get("value", "")},
            {"seq": seq+1, "timestamp_utc": ai_ts or user_ts, "platform": platform,
             "conversation_id": conv_id, "turn_id": turn_id,
             "actor": "AI",   "content": ai.get("value", "")},
        ]
        seq += 2

    return rows


def _reconstruct_gemini(artifacts: list, entries: list,
                         conv_id: str, platform: str) -> list:
    """
    Gemini B_prompt ordering (from HARensic parsers/gemini.py):
      user_prompt (har_location: 'POST StreamGenerate Entry #N')
      ai_response  (har_location: 'Response Entry #N')
    They appear in interleaved pairs.

    Timestamp: entry startedDateTime for User; +entry.time(ms) for AI.
    """
    rows     = []
    seq      = 1
    turn_num = 0
    cur_prompt = cur_prompt_ts = None

    for art in artifacts:
        name = art.get("artifact", "")
        val  = art.get("value", "")
        loc  = art.get("har_location", "")

        if name == "user_prompt":
            cur_prompt    = val
            idx           = _entry_idx(loc)
            cur_prompt_ts = _entry_ts(entries, idx) or ""

        elif name in ("ai_response", "ai_generated_response") and cur_prompt is not None:
            turn_num += 1
            turn_id = f"T{turn_num}"

            idx        = _entry_idx(loc)
            ai_entry_ts = _entry_ts(entries, idx) or cur_prompt_ts
            ai_ts      = _add_ms(
                ai_entry_ts,
                entries[idx].get("time", 0) if idx is not None and idx < len(entries) else 0,
            )

            rows += [
                {"seq": seq,   "timestamp_utc": cur_prompt_ts, "platform": platform,
                 "conversation_id": conv_id, "turn_id": turn_id,
                 "actor": "User", "content": cur_prompt},
                {"seq": seq+1, "timestamp_utc": ai_ts or ai_entry_ts, "platform": platform,
                 "conversation_id": conv_id, "turn_id": turn_id,
                 "actor": "AI",   "content": val},
            ]
            seq += 2
            cur_prompt = cur_prompt_ts = None

    return rows


def _reconstruct_generic(artifacts: list, entries: list,
                          conv_id: str, platform: str) -> list:
    """Fallback: interleave user/AI pairs in document order."""
    return _reconstruct_gemini(artifacts, entries, conv_id, platform)


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────

class ConvTraceResult:
    """Holds the output of one HAR extraction."""

    def __init__(
        self,
        platform_id:     str,
        platform_name:   str,
        conversation_id: str,
        rows:            list,
        entries_count:   int,
        elapsed_ms:      float,
    ):
        self.platform_id     = platform_id
        self.platform_name   = platform_name
        self.conversation_id = conversation_id
        self.rows            = rows
        self.entries_count   = entries_count
        self.elapsed_ms      = elapsed_ms

    @property
    def user_rows(self) -> list:
        return [r for r in self.rows if r["actor"] == "User"]

    @property
    def ai_rows(self) -> list:
        return [r for r in self.rows if r["actor"] == "AI"]

    @property
    def turn_count(self) -> int:
        return len(set(r["turn_id"] for r in self.rows))

    @property
    def conversation_ids(self) -> list:
        return sorted(set(r["conversation_id"] for r in self.rows if r["conversation_id"]))


def run_extraction(har_path: str) -> ConvTraceResult:
    """
    Full ConvTrace extraction pipeline for one HAR file.

    1. load_har()       — HARensic loader (parsers/loader.py)
    2. get_entries()    — HARensic entry extractor
    3. detect_platform()— HARensic detection engine
    4. run_analysis()   — HARensic full pipeline (chatgpt/claude/gemini parsers)
    5. Filter B_prompt  — retain user_prompt + ai_response artifacts only
    6. Pair + timestamp — reconstruct conversation turn rows
    """
    import time
    t0 = time.perf_counter()

    # ── Steps 1–4: HARensic pipeline ────────────────────────────────────────
    har         = load_har(har_path)                       # HARensic
    entries     = get_entries(har)                         # HARensic
    platform_id = detect_platform(entries)                 # HARensic
    results     = run_analysis(har, platform_id)           # HARensic

    elapsed_ms = (time.perf_counter() - t0) * 1000

    platform_name = _platform_label(platform_id)
    cid           = _conv_id(results)
    b_prompt      = results.get("B_prompt", [])

    # ── Step 5: Filter to conversation artifacts only ────────────────────────
    conv_artifacts = [r for r in b_prompt if r.get("artifact") in _CONV_ARTIFACTS]

    # ── Step 6: Platform-specific turn reconstruction ────────────────────────
    pid = platform_id.lower()
    if pid in ("claude", "anthropic_console"):
        rows = _reconstruct_claude(conv_artifacts, entries, cid, platform_name)
    elif pid in ("chatgpt", "openai_playground"):
        rows = _reconstruct_chatgpt(conv_artifacts, entries, cid, platform_name)
    elif pid in ("gemini", "google_ai_studio"):
        rows = _reconstruct_gemini(conv_artifacts, entries, cid, platform_name)
    else:
        rows = _reconstruct_generic(conv_artifacts, entries, cid, platform_name)

    # Renumber seq
    for i, row in enumerate(rows, 1):
        row["seq"] = i

    return ConvTraceResult(
        platform_id     = platform_id,
        platform_name   = platform_name,
        conversation_id = cid,
        rows            = rows,
        entries_count   = len(entries),
        elapsed_ms      = elapsed_ms,
    )
