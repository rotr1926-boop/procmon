"""Command line interface for procmon."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import List, Optional

from . import __version__
from .formatting import render_once, snapshot_to_dict
from .model import Snapshot
from .procfs import ProcfsError
from .sampler import Sampler
from .tree import build_display_rows

_EPILOG = """interactive keys:
  Up/Down, PgUp/PgDn, Home/End   move selection
  c / m / p / n                  sort by CPU% / memory / PID / name
  t                              toggle tree view
  /                              filter (incremental; Enter confirms, Esc cancels)
  Esc                            clear an active filter
  Space or P                     pause / resume sampling
  k / K                          SIGTERM / SIGKILL selected process (asks y/N)
  ?                              help overlay
  q                              quit

examples:
  python3 -m procmon
  python3 -m procmon --once
  python3 -m procmon --once --json --pid 1
  python3 -m procmon --once --tree --sort mem --filter python
  python3 -m procmon --proc-root tests/fixtures/proc --once
"""


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from exc
    if not (number > 0) or number == float("inf"):
        raise argparse.ArgumentTypeError("must be a finite number greater than 0")
    return number


def non_negative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from exc
    if not (number >= 0) or number == float("inf"):
        raise argparse.ArgumentTypeError("must be a finite number >= 0")
    return number


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="procmon",
        description=(
            "A small htop-style terminal process monitor and procfs snapshot "
            "tool. Standard library only; Linux only."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--proc-root",
        default="/proc",
        metavar="DIR",
        help="procfs mount point to read (default: /proc; useful for fixtures)",
    )
    parser.add_argument(
        "--interval",
        type=positive_float,
        default=1.0,
        metavar="SEC",
        help="TUI refresh interval in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--sort",
        choices=("cpu", "mem", "pid", "name"),
        default="cpu",
        help="sort mode for the TUI and --once output (default: cpu)",
    )
    parser.add_argument(
        "--tree",
        action="store_true",
        help="start in tree view / print the process tree in --once mode",
    )
    parser.add_argument(
        "--filter",
        default="",
        metavar="TEXT",
        help="case-insensitive substring filter on PID, name, user, or cmdline",
    )
    parser.add_argument(
        "--pid",
        type=positive_int,
        default=None,
        metavar="PID",
        help="show only this PID (combined with --filter if both are given)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="print a single snapshot table to stdout and exit",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="with --once, print the snapshot as JSON instead of a table",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable colours (NO_COLOR in the environment also does this)",
    )
    parser.add_argument(
        "--ascii",
        action="store_true",
        help="use ASCII-only output (no tree box-drawing or Unicode bars)",
    )
    parser.add_argument(
        "--warmup",
        type=non_negative_float,
        default=0.2,
        metavar="SEC",
        help=(
            "seconds between the baseline and the reported sample in --once "
            "mode, so CPU%% is meaningful (default: 0.2; 0 disables)"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"procmon {__version__}",
    )
    return parser


def _stream_supports_unicode(stream: object) -> bool:
    encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
    return "utf" in encoding


def _color_allowed(args: argparse.Namespace, stream: object) -> bool:
    if args.no_color:
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except (OSError, ValueError):
        return False


def _write_output(text: str) -> int:
    """Write once-mode output, handling closed pipes quietly."""

    try:
        sys.stdout.write(text)
        sys.stdout.flush()
        return 0
    except BrokenPipeError:
        # Avoid a second BrokenPipeError when Python flushes stdout at exit.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.close(devnull)
        except OSError:
            pass
        return 0


def _take_once_snapshot(args: argparse.Namespace) -> Snapshot:
    sampler = Sampler(args.proc_root)
    snapshot = sampler.sample()
    if args.warmup > 0:
        time.sleep(args.warmup)
        snapshot = sampler.sample()
    return snapshot


def run_once(args: argparse.Namespace) -> int:
    try:
        snapshot = _take_once_snapshot(args)
    except (ProcfsError, OSError) as exc:
        print(f"procmon: {exc}", file=sys.stderr)
        return 1

    ascii_mode = bool(args.ascii or not _stream_supports_unicode(sys.stdout))

    try:
        rows = build_display_rows(
            snapshot.processes,
            sort_key=args.sort,
            tree=args.tree,
            query=args.filter,
            pid_filter=args.pid,
            unicode=not ascii_mode,
        )
    except ValueError as exc:  # defensive: argparse already validates --sort
        print(f"procmon: {exc}", file=sys.stderr)
        return 2

    if args.json:
        payload = snapshot_to_dict(
            snapshot,
            rows,
            proc_root=args.proc_root,
            sort_key=args.sort,
            tree=args.tree,
            query=args.filter,
            pid_filter=args.pid,
        )
        text = json.dumps(payload, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
        return _write_output(text)

    filtered = bool(args.filter.strip() or args.pid is not None)
    color = _color_allowed(args, sys.stdout)
    text = render_once(
        snapshot,
        rows,
        color=color,
        ascii_only=ascii_mode,
        filtered=filtered,
    )
    return _write_output(text)


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.json and not args.once:
        parser.error("--json requires --once")
    try:
        if args.once:
            return run_once(args)
        # Imported lazily so --once and --help work without a usable curses module.
        from .tui import run_tui

        return run_tui(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
