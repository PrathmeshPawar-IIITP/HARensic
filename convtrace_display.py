"""
ConvTrace — ASCII banner and ANSI colour helpers.
Stdlib-only. Mirrors HARensic's cli/banner.py aesthetic.
"""

import os
import sys

RESET          = "\033[0m"
BOLD           = "\033[1m"
DIM            = "\033[2m"
BRIGHT_CYAN    = "\033[96m"
BRIGHT_GREEN   = "\033[92m"
BRIGHT_YELLOW  = "\033[93m"
BRIGHT_RED     = "\033[91m"
BRIGHT_MAGENTA = "\033[95m"
BRIGHT_BLUE    = "\033[94m"
BRIGHT_WHITE   = "\033[97m"


def _no_color() -> bool:
    return (
        not sys.stdout.isatty()
        or bool(os.environ.get("NO_COLOR"))
        or os.environ.get("TERM") == "dumb"
    )


def _c(code: str, text: str) -> str:
    return text if _no_color() else f"{code}{text}{RESET}"


def bold(t: str) -> str:    return _c(BOLD, t)
def dim(t: str) -> str:     return _c(DIM, t)
def cyan(t: str) -> str:    return _c(BRIGHT_CYAN, t)
def green(t: str) -> str:   return _c(BRIGHT_GREEN, t)
def red(t: str) -> str:     return _c(BRIGHT_RED, t)
def yellow(t: str) -> str:  return _c(BRIGHT_YELLOW, t)
def magenta(t: str) -> str: return _c(BRIGHT_MAGENTA, t)
def blue(t: str) -> str:    return _c(BRIGHT_BLUE, t)
def white(t: str) -> str:   return _c(BRIGHT_WHITE, t)


BANNER = r"""
   ____                  _____
  / ___|  ___  _ __ __  |_   _| _ __  __ _  ___  ___
 | |     / _ \| '_ \ \ / /| |  | '__|/ _` |/ __|/ _ \
 | |___ | (_) | | | \ V / | |  | |  | (_| | (__|  __/
  \____| \___/|_| |_|\_/  |_|  |_|   \__,_|\___|\___| 

            C O N V E R S A T I O N   T I M E L I N E   E X T R A C T O R
"""


def print_banner() -> None:
    sep = dim("  " + "=" * 62)
    print()
    print(_c(BRIGHT_CYAN, BANNER))
    print(sep)
    print(dim("  Conversation Forensics  |  HAR Analysis  |  AI Timeline"))
    print(dim("  Extraction engine: HARensic  |  Platforms: ChatGPT · Claude · Gemini"))
    print(sep)
    print()


def print_stage(msg: str, kind: str = "info") -> None:
    """Print a stage line matching HARensic's [+] / [OK] / [!] / [X] style."""
    prefixes = {
        "info":    cyan("[+]"),
        "success": green("[OK]"),
        "warn":    yellow("[!]"),
        "error":   red("[X]"),
        "detect":  magenta("[>>]"),
        "export":  blue("[>]"),
    }
    prefix = prefixes.get(kind, cyan("[+]"))
    print(f"  {prefix}  {msg}")


def print_rule(char: str = "-", width: int = 66, color_fn=None) -> None:
    fn = color_fn or dim
    print(fn("  " + char * width))


def print_section_header(title: str) -> None:
    print()
    print_rule("─", 66, cyan)
    print(f"  {cyan('>>>')}  {bold(title)}")
    print_rule("─", 66, cyan)
