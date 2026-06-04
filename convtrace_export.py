"""
ConvTrace — Export Module
==========================
Writes per-platform CSVs and the chronological master CSV.

Output files:
  convtrace_chatgpt.csv
  convtrace_claude.csv
  convtrace_gemini.csv
  convtrace_master.csv
"""

from __future__ import annotations

import csv
import os
from typing import List

from convtrace_engine import FIELDNAMES, ConvTraceResult

# Default export directory (mirrors HARensic convention)
EXPORTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "exports")


def _platform_filename(platform_name: str) -> str:
    """Map platform display name to safe filename slug."""
    return platform_name.lower().replace(" ", "_").replace("-", "_")


def write_csv(rows: list, path: str) -> str:
    """Write rows to a CSV file, creating parent dirs as needed."""
    os.makedirs(os.path.dirname(path) if os.path.dirname(path) else ".", exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=FIELDNAMES,
            extrasaction="ignore",
            lineterminator="\r\n",
        )
        writer.writeheader()
        writer.writerows(rows)
    return path


def export_platform(result: ConvTraceResult, output_dir: str) -> str:
    """Write per-platform CSV. Returns the file path."""
    slug     = _platform_filename(result.platform_name)
    filename = f"convtrace_{slug}.csv"
    path     = os.path.join(output_dir, filename)
    return write_csv(result.rows, path)


def export_master(results: List[ConvTraceResult], output_dir: str) -> str:
    """
    Merge all platform rows, sort chronologically, write master CSV.
    Empty timestamps sort last.
    """
    all_rows: list = []
    for r in results:
        all_rows.extend(r.rows)

    # Chronological sort: empty timestamps go last
    all_rows.sort(key=lambda r: r.get("timestamp_utc") or "9999")

    # Renumber seq globally
    for i, row in enumerate(all_rows, 1):
        row["seq"] = i

    path = os.path.join(output_dir, "convtrace_master.csv")
    return write_csv(all_rows, path)
