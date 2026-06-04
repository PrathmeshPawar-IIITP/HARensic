#!/usr/bin/env python3
"""
ConvTrace
==========
Forensic conversation timeline extractor for ChatGPT, Claude, and Gemini HAR files.
Leverages HARensic's validated extraction pipeline for platform detection,
message extraction, AI response decoding, and conversation reconstruction.

Usage
-----
    python convtrace.py trace session.har
    python convtrace.py trace session.har --output /path/to/exports/
    python convtrace.py trace session.har --verbose
    python convtrace.py batch ./har_files/
    python convtrace.py validate session.har
    python convtrace.py stats session.har

    # Short form (trace is the default command):
    python convtrace.py session.har
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
import time
from typing import List, Optional

# ── Package root on path ─────────────────────────────────────────────────────
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# ── ConvTrace modules ─────────────────────────────────────────────────────────
from convtrace_display import (
    print_banner, print_stage, print_rule, print_section_header,
    cyan, green, red, yellow, magenta, dim, bold, white,
)
from convtrace_engine import run_extraction, ConvTraceResult, FIELDNAMES
from convtrace_export import EXPORTS_DIR, export_platform, export_master


# ─────────────────────────────────────────────────────────────────────────────
#  DISPLAY HELPERS
# ─────────────────────────────────────────────────────────────────────────────

_PLATFORM_COLORS = {
    "ChatGPT": green,
    "Claude":  magenta,
    "Gemini":  cyan,
}

def _pc(platform: str, text: str) -> str:
    fn = _PLATFORM_COLORS.get(platform, white)
    return fn(text)


def _print_timeline_preview(result: ConvTraceResult, max_rows: int = 8) -> None:
    """Print a formatted preview of the conversation timeline."""
    print()
    print_section_header(f"CONVERSATION TIMELINE  —  {result.platform_name}")

    rows     = result.rows
    total    = len(rows)
    preview  = rows[:max_rows]
    col_w    = 58  # content column width

    header = (
        f"  {dim('SEQ'):>6}  "
        f"{dim('TIMESTAMP UTC'):22}  "
        f"{dim('TURN'):6}  "
        f"{dim('ACTOR'):6}  "
        f"{dim('CONTENT')}"
    )
    print(header)
    print_rule("·", 72, dim)

    last_turn = None
    for row in preview:
        seq        = str(row.get("seq", "")).rjust(3)
        ts         = (row.get("timestamp_utc") or "")[:22].ljust(22)
        turn_id    = row.get("turn_id", "")
        actor      = row.get("actor", "")
        content    = (row.get("content") or "").replace("\n", " ").strip()
        content    = content[:col_w] + ("…" if len(content) > col_w else "")

        # Turn separator
        if last_turn is not None and turn_id != last_turn:
            print(dim(f"  {'·' * 70}"))
        last_turn = turn_id

        actor_col = green(f"{'User':6}") if actor == "User" else yellow(f"{'AI':6}")
        turn_col  = dim(turn_id.ljust(6))
        ts_col    = dim(ts)

        print(f"  {cyan(seq):>6}  {ts_col}  {turn_col}  {actor_col}  {content}")

    if total > max_rows:
        remaining = total - max_rows
        print(dim(f"\n  … {remaining} more event(s) not shown. See exported CSV for full timeline."))

    print()


def _print_stats_block(result: ConvTraceResult, har_file: str) -> None:
    """Print the summary statistics block for one extraction."""
    print()
    print_rule("═", 66, cyan)
    print(f"  {cyan('>>>')}  {bold('EXTRACTION SUMMARY')}")
    print_rule("═", 66, cyan)

    rows      = result.rows
    turns     = result.turn_count
    user_cnt  = len(result.user_rows)
    ai_cnt    = len(result.ai_rows)
    conv_ids  = result.conversation_ids

    # Session span
    timestamps = sorted(r["timestamp_utc"] for r in rows if r.get("timestamp_utc"))
    span_str   = "N/A"
    if len(timestamps) >= 2:
        from datetime import datetime, timezone
        def _p(s):
            s = s.rstrip("Z")
            for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
                try:    return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
                except: pass
            return None
        t0, t1 = _p(timestamps[0]), _p(timestamps[-1])
        if t0 and t1:
            d = (t1 - t0).total_seconds()
            mins, secs = divmod(int(d), 60)
            span_str = f"{mins}m {secs}s" if mins else f"{secs}s"

    rows_data = [
        ("HAR file",          os.path.basename(har_file)),
        ("Platform",          _pc(result.platform_name, result.platform_name)),
        ("Platform ID",       result.platform_id),
        ("HAR entries",       str(result.entries_count)),
        ("Conversation ID",   result.conversation_id or "(not found)"),
        ("Turns reconstructed", str(turns)),
        ("User prompts",      green(str(user_cnt))),
        ("AI responses",      yellow(str(ai_cnt))),
        ("Timeline events",   str(len(rows))),
        ("Session span",      span_str),
        ("Extraction time",   f"{result.elapsed_ms:.0f}ms"),
    ]

    col1 = max(len(label) for label, _ in rows_data) + 2
    for label, value in rows_data:
        print(f"  {dim(label.ljust(col1))} {value}")

    print_rule("─", 66, dim)

    if conv_ids:
        print(f"  {dim('Conversation IDs:')}")
        for cid in conv_ids:
            print(f"    {dim('·')} {cyan(cid)}")

    print()


# ─────────────────────────────────────────────────────────────────────────────
#  CORE PIPELINE
# ─────────────────────────────────────────────────────────────────────────────

def run_trace(
    har_path:   str,
    output_dir: str  = EXPORTS_DIR,
    verbose:    bool = False,
    quiet:      bool = False,
    no_preview: bool = False,
) -> ConvTraceResult:
    """
    Full ConvTrace pipeline for one HAR file.

    Calls HARensic's extraction functions, then filters and reconstructs
    the conversation timeline. Produces per-platform and master CSVs.
    """
    def stage(msg: str, kind: str = "info") -> None:
        if not quiet:
            print_stage(msg, kind)

    # ── 1. Load ───────────────────────────────────────────────────────────
    stage(f"Loading HAR file: {os.path.basename(har_path)}")

    # ── 2–4. HARensic pipeline ────────────────────────────────────────────
    # (detection, extraction, attribution — all inside run_extraction())
    stage("Detecting platform  (HARensic detection engine)")
    stage("Running extraction pipeline  (HARensic parsers)")

    try:
        result = run_extraction(har_path)
    except RuntimeError as e:
        raise

    platform_str = _pc(result.platform_name, result.platform_name)
    stage(f"Platform detected: {platform_str}", "detect")
    stage(f"HAR entries parsed: {result.entries_count}", "info")

    # ── 5. Conversation reconstruction ────────────────────────────────────
    stage("Reconstructing conversation timeline")
    stage(f"User prompts found: {green(str(len(result.user_rows)))}", "info")
    stage(f"AI responses found: {yellow(str(len(result.ai_rows)))}", "info")
    stage(f"Turns reconstructed: {str(result.turn_count)}", "info")
    if result.conversation_id:
        stage(f"Conversation ID: {dim(result.conversation_id)}", "info")

    # ── 6. Export ─────────────────────────────────────────────────────────
    stage("Exporting CSV", "export")
    os.makedirs(output_dir, exist_ok=True)

    plat_path   = export_platform(result, output_dir)
    master_path = export_master([result], output_dir)

    stage(f"Saved: {plat_path}", "success")
    stage(f"Saved: {master_path}", "success")

    # ── 7. Display ────────────────────────────────────────────────────────
    if not quiet and not no_preview:
        max_rows = 999 if verbose else 8
        _print_timeline_preview(result, max_rows=max_rows)
        _print_stats_block(result, har_path)

    return result


# ─────────────────────────────────────────────────────────────────────────────
#  SUBCOMMAND HANDLERS
# ─────────────────────────────────────────────────────────────────────────────

def cmd_trace(args: argparse.Namespace) -> None:
    """Handle: convtrace trace <file> [options]"""
    har_path = args.har_file
    if not os.path.isfile(har_path):
        print_stage(f"File not found: {har_path}", "error")
        sys.exit(1)

    print_banner()

    try:
        run_trace(
            har_path   = har_path,
            output_dir = args.output,
            verbose    = args.verbose,
            no_preview = getattr(args, "no_preview", False),
        )
    except RuntimeError as e:
        print_stage(f"Extraction failed: {e}", "error")
        sys.exit(1)
    except Exception as e:
        print_stage(f"Unexpected error: {e}", "error")
        import traceback; traceback.print_exc()
        sys.exit(1)


def cmd_batch(args: argparse.Namespace) -> None:
    """
    Handle: convtrace batch <folder> [options]

    Processes every .har file in the folder recursively.
    Produces per-platform CSVs for each file, plus a combined master CSV
    containing all conversations chronologically.
    """
    folder = args.folder
    if not os.path.isdir(folder):
        print_stage(f"Directory not found: {folder}", "error")
        sys.exit(1)

    print_banner()

    har_files = sorted(glob.glob(os.path.join(folder, "**", "*.har"), recursive=True))
    if not har_files:
        print_stage(f"No .har files found in: {folder}", "warn")
        sys.exit(0)

    print_stage(f"Found {len(har_files)} HAR file(s) for batch processing", "info")
    output_dir = args.output or EXPORTS_DIR
    os.makedirs(output_dir, exist_ok=True)

    all_results: List[ConvTraceResult] = []
    batch_log   = []

    for idx, har_path in enumerate(har_files, 1):
        fname = os.path.basename(har_path)
        print()
        print(cyan(f"  ── [{idx}/{len(har_files)}]  {fname}"))

        try:
            result = run_trace(
                har_path   = har_path,
                output_dir = output_dir,
                quiet      = True,
                no_preview = True,
            )
            all_results.append(result)
            turns   = result.turn_count
            prompts = len(result.user_rows)
            print_stage(
                f"{fname}  →  {_pc(result.platform_name, result.platform_name)}"
                f"  |  {green(str(prompts))} prompts  |  {str(turns)} turns",
                "success",
            )
            batch_log.append({
                "file": fname, "platform": result.platform_name,
                "turns": turns, "prompts": prompts,
                "conversation_id": result.conversation_id,
                "status": "OK",
            })
        except Exception as e:
            print_stage(f"{fname}  →  FAILED: {e}", "error")
            batch_log.append({"file": fname, "platform": "unknown", "status": f"ERROR: {e}"})

    # Write combined master CSV across all HAR files
    if all_results:
        print()
        print_stage("Building combined master timeline…", "export")
        master_path = export_master(all_results, output_dir)
        print_stage(f"Saved: {master_path}", "success")

    # Batch summary
    print()
    print_rule("═", 66, cyan)
    print(f"  {cyan('>>>')}  {bold('BATCH SUMMARY')}")
    print_rule("═", 66, cyan)

    ok    = [b for b in batch_log if b.get("status") == "OK"]
    errs  = [b for b in batch_log if b.get("status", "").startswith("ERROR")]

    print(f"  {dim('Files processed:'):24} {len(har_files)}")
    print(f"  {dim('Succeeded:'):24} {green(str(len(ok)))}")
    print(f"  {dim('Failed:'):24} {red(str(len(errs))) if errs else dim('0')}")

    if ok:
        total_turns   = sum(b.get("turns", 0)   for b in ok)
        total_prompts = sum(b.get("prompts", 0) for b in ok)
        platforms     = sorted(set(b["platform"] for b in ok))
        print(f"  {dim('Platforms found:'):24} {', '.join(_pc(p,p) for p in platforms)}")
        print(f"  {dim('Total turns:'):24} {total_turns}")
        print(f"  {dim('Total prompts:'):24} {total_prompts}")

    print_rule("─", 66, dim)

    if errs:
        print(f"  {yellow('[!]  Failed files:')}")
        for b in errs:
            print(f"    {red('·')} {b['file']} — {b['status']}")

    print()


def cmd_validate(args: argparse.Namespace) -> None:
    """Handle: convtrace validate <file>"""
    har_path = args.har_file
    print_banner()
    print_stage(f"Validating: {os.path.basename(har_path)}")

    # Use HARensic's loader and detection directly
    import sys as _sys
    _HERE2 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "HARensic")
    if _HERE2 not in _sys.path:
        _sys.path.insert(0, _HERE2)
    from parsers.loader    import load_har, get_entries
    from parsers.detection import detect_platform_with_scores

    try:
        har     = load_har(har_path)
        entries = get_entries(har)
        platform, cg, gm, cl = detect_platform_with_scores(entries)

        print_stage("File is valid HAR format", "success")
        print_stage(f"Total HAR entries: {len(entries)}", "info")
        print_stage(f"Detected platform: {_pc(_platform_name(platform), platform.upper())}", "detect")

        print()
        _print_scores(cg, gm, cl)
        print()
        print(green("  [OK]  HAR file is valid and ready for ConvTrace extraction."))
        print()
    except Exception as e:
        print_stage(f"Validation failed: {e}", "error")
        sys.exit(1)


def cmd_stats(args: argparse.Namespace) -> None:
    """Handle: convtrace stats <file>"""
    har_path = args.har_file
    print_banner()
    print_stage(f"Analyzing: {os.path.basename(har_path)}")

    try:
        result = run_extraction(har_path)
        _print_stats_block(result, har_path)
    except Exception as e:
        print_stage(f"Stats failed: {e}", "error")
        sys.exit(1)


def _platform_name(pid: str) -> str:
    return {"chatgpt": "ChatGPT", "claude": "Claude", "gemini": "Gemini"}.get(pid, pid.title())


def _print_scores(cg: int, gm: int, cl: int) -> None:
    """Print platform detection scores (mirrors HARensic style)."""
    bars = [
        ("ChatGPT", cg, green),
        ("Claude",  cl, magenta),
        ("Gemini",  gm, cyan),
    ]
    print(f"  {dim('Platform detection scores:')}")
    for name, score, fn in bars:
        filled  = min(score, 40)
        bar     = "█" * filled + "░" * (40 - filled)
        pct_str = f"{min(score, 100):3d}%"
        print(f"    {name:10}  {fn(bar)}  {fn(pct_str)}")


# ─────────────────────────────────────────────────────────────────────────────
#  ARGUMENT PARSER  (mirrors HARensic's structure exactly)
# ─────────────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="convtrace",
        description=(
            "ConvTrace\n"
            "Forensic conversation timeline extractor for ChatGPT · Claude · Gemini HAR files.\n"
            "Extraction engine: HARensic\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python convtrace.py trace session.har
  python convtrace.py trace session.har --verbose
  python convtrace.py trace session.har --output /tmp/results/
  python convtrace.py batch ./har_files/
  python convtrace.py batch ./har_files/ --output /tmp/results/
  python convtrace.py validate session.har
  python convtrace.py stats session.har

  # Short form (positional .har file auto-dispatches to trace):
  python convtrace.py session.har
        """,
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # ── trace (primary command) ────────────────────────────────────────────
    trace_p = subparsers.add_parser(
        "trace",
        help="Extract and reconstruct the conversation timeline from a HAR file",
        description=(
            "Reconstruct the chronological conversation timeline from a HAR file.\n"
            "Uses HARensic's validated extraction pipeline for platform detection,\n"
            "message decoding, and conversation reconstruction.\n"
            "\n"
            "Exports:\n"
            "  convtrace_<platform>.csv   per-platform timeline\n"
            "  convtrace_master.csv       all events sorted chronologically\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    trace_p.add_argument("har_file", metavar="FILE", help="Path to .har file")
    trace_p.add_argument(
        "--output", "-o", metavar="DIR", default=EXPORTS_DIR,
        help=f"Export directory (default: {EXPORTS_DIR}/)",
    )
    trace_p.add_argument(
        "--verbose", "-v", action="store_true",
        help="Show full conversation content in terminal preview",
    )
    trace_p.add_argument(
        "--no-preview", action="store_true", dest="no_preview",
        help="Suppress terminal preview table (CSV is still written)",
    )
    trace_p.set_defaults(func=cmd_trace)

    # ── batch ──────────────────────────────────────────────────────────────
    batch_p = subparsers.add_parser(
        "batch",
        help="Process all HAR files in a directory recursively",
        description=(
            "Batch-extract conversation timelines from every .har file found\n"
            "recursively in a directory. Produces per-platform CSVs for each file\n"
            "and a combined convtrace_master.csv across all conversations.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    batch_p.add_argument("folder", metavar="DIR", help="Directory containing .har files")
    batch_p.add_argument(
        "--output", "-o", metavar="DIR", default=EXPORTS_DIR,
        help=f"Export directory (default: {EXPORTS_DIR}/)",
    )
    batch_p.set_defaults(func=cmd_batch)

    # ── validate ───────────────────────────────────────────────────────────
    validate_p = subparsers.add_parser(
        "validate",
        help="Validate a HAR file and detect its AI platform",
        description="Check HAR validity and run platform detection without full extraction.",
    )
    validate_p.add_argument("har_file", metavar="FILE", help="Path to .har file")
    validate_p.set_defaults(func=cmd_validate)

    # ── stats ──────────────────────────────────────────────────────────────
    stats_p = subparsers.add_parser(
        "stats",
        help="Show extraction statistics for a HAR file",
        description="Run extraction and display statistics without exporting.",
    )
    stats_p.add_argument("har_file", metavar="FILE", help="Path to .har file")
    stats_p.set_defaults(func=cmd_stats)

    return parser


def _is_har_path(s: str) -> bool:
    return s.endswith(".har") or (os.path.isfile(s) and not s.startswith("-"))


def main() -> None:
    # ── Short-form convenience: `convtrace session.har` ──────────────────
    # If the first argument looks like a .har file (no subcommand given),
    # silently inject "trace" so the user doesn't have to type it.
    if len(sys.argv) >= 2 and _is_har_path(sys.argv[1]):
        sys.argv.insert(1, "trace")

    parser = build_parser()
    args   = parser.parse_args()

    if not hasattr(args, "func"):
        parser.print_help()
        sys.exit(0)

    try:
        args.func(args)
    except KeyboardInterrupt:
        print()
        print(yellow("  [!]  Interrupted by user."))
        sys.exit(130)
    except Exception as e:
        print(red(f"  [X]  Unhandled error: {e}"))
        sys.exit(1)


if __name__ == "__main__":
    main()
