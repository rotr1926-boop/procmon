"""Text formatting helpers: sizes, tables, tree prefixes, ANSI and JSON."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from . import __version__
from .model import DisplayRow, ProcessInfo, Snapshot

# ANSI SGR codes used only for --once on a colour-capable terminal.
ANSI_RESET = "\x1b[0m"
ANSI_BOLD = "\x1b[1m"
ANSI_DIM = "\x1b[2m"
ANSI_CYAN = "\x1b[36m"
ANSI_GREEN = "\x1b[32m"
ANSI_RED = "\x1b[31m"
ANSI_YELLOW = "\x1b[33m"
ANSI_MAGENTA = "\x1b[35m"

TABLE_HEADERS = ("PID", "USER", "CPU%", "MEM%", "RSS", "STATE", "COMMAND")

STATE_NAMES: Dict[str, str] = {
    "R": "running",
    "S": "sleeping",
    "D": "disk sleep",
    "Z": "zombie",
    "T": "stopped",
    "t": "tracing stop",
    "I": "idle",
    "X": "dead",
    "x": "dead",
    "W": "waking",
    "P": "parked",
    "K": "wakekill",
}


def sanitize_text(
    text: object, ascii_only: bool = False, max_len: Optional[int] = None
) -> str:
    """Make arbitrary process-provided text safe for a terminal.

    Control characters (including ESC and newlines) and lone surrogates are
    replaced, so a hostile process name or cmdline cannot inject escape
    sequences or break table layout.  Tabs and newlines become spaces; other
    non-printable characters become ``?``.  With ``ascii_only`` every
    non-ASCII character is replaced by ``?`` as well.
    """

    raw = "" if text is None else str(text)
    if max_len is not None and max_len <= 0:
        return ""
    chars: List[str] = []
    for ch in raw:
        code = ord(ch)
        if ch in "\t\n\r":
            chars.append(" ")
        elif code < 0x20 or 0x7F <= code <= 0x9F or 0xD800 <= code <= 0xDFFF or not ch.isprintable():
            chars.append("?")
        elif ascii_only and code > 0x7E:
            chars.append("?")
        else:
            chars.append(ch)
        if max_len is not None and len(chars) >= max_len:
            break
    return "".join(chars)


def display_command(proc: ProcessInfo, ascii_only: bool = False) -> str:
    """Command line for display, falling back to ``[comm]`` for kernel threads."""

    if proc.cmdline:
        joined = " ".join(proc.cmdline).strip()
        if joined:
            return sanitize_text(joined, ascii_only=ascii_only)
    return "[" + sanitize_text(proc.comm, ascii_only=ascii_only) + "]"


def truncate_text(text: str, width: int, ascii_only: bool = False) -> str:
    """Clip ``text`` to ``width`` columns, adding ``~``/``…`` if clipped."""

    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    ellipsis = "~" if ascii_only else "\u2026"
    if width == 1:
        return ellipsis
    return text[: width - 1] + ellipsis


def human_size(kb: float) -> str:
    """Format a size given in KiB using binary units (B, K, M, G, T, P, E)."""

    try:
        value = float(kb)
    except (TypeError, ValueError):
        return "0B"
    if value != value or value <= 0 or value == float("inf"):
        return "0B"
    if value < 1.0:
        return f"{int(round(value * 1024))}B"
    units = ("K", "M", "G", "T", "P", "E")
    for index, unit in enumerate(units):
        if value < 1024.0 or index == len(units) - 1:
            if index == 0:
                value = value  # already in K
            if value >= 100 or index == 0:
                return f"{value:.0f}{unit}"
            if value >= 10:
                return f"{value:.1f}{unit}"
            return f"{value:.2f}{unit}"
        value /= 1024.0
    return f"{value:.0f}E"  # pragma: no cover - loop always returns


def human_bytes(count: float) -> str:
    """Format a byte count using :func:`human_size`."""

    try:
        return human_size(float(count) / 1024.0)
    except (TypeError, ValueError):
        return "0B"


def format_percent(value: float) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0.0"
    if number != number or number in (float("inf"), float("-inf")):
        return "0.0"
    return f"{number:.1f}"


def format_uptime(seconds: float) -> str:
    """Format a duration as ``DDd HH:MM:SS`` (or ``HH:MM:SS`` under a day)."""

    try:
        total = int(max(0.0, float(seconds)))
    except (TypeError, ValueError):
        total = 0
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def memory_bar(percent: float, width: int, unicode: bool = True) -> str:
    """Render a fixed-width usage bar."""

    if width <= 0:
        return ""
    try:
        clamped = min(100.0, max(0.0, float(percent)))
    except (TypeError, ValueError):
        clamped = 0.0
    filled = int(round(clamped / 100.0 * width))
    filled = max(0, min(width, filled))
    on, off = ("\u2588", "\u2591") if unicode else ("#", "-")
    return on * filled + off * (width - filled)


def state_text(state: str) -> str:
    """Human readable state plus its single-letter code, e.g. ``S (sleeping)``."""

    if state in STATE_NAMES:
        return f"{state} ({STATE_NAMES[state]})"
    return f"{state} (unknown)"


def state_ansi(state: str) -> str:
    if state == "R":
        return ANSI_BOLD + ANSI_GREEN
    if state == "Z":
        return ANSI_BOLD + ANSI_RED
    if state == "D":
        return ANSI_YELLOW
    if state in ("T", "t"):
        return ANSI_CYAN
    if state in ("I", "X", "x"):
        return ANSI_DIM
    return ""


def _finite(value: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in (float("inf"), float("-inf")):
        return 0.0
    return number


def _table_cells(
    row: DisplayRow, ascii_only: bool
) -> List[str]:
    proc = row.process
    command = sanitize_text(row.prefix, ascii_only=ascii_only) + display_command(
        proc, ascii_only=ascii_only
    )
    return [
        str(proc.pid),
        sanitize_text(proc.user, ascii_only=ascii_only),
        format_percent(proc.cpu_percent),
        format_percent(proc.mem_percent),
        human_size(proc.rss_kb),
        sanitize_text(proc.state, ascii_only=ascii_only) or "?",
        command,
    ]


def format_table(
    rows: Sequence[DisplayRow],
    ascii_only: bool = False,
    color: bool = False,
) -> str:
    """Render the process table used by ``--once``.

    The command column is never truncated here because piped output is meant
    for scripts; use the TUI for an interactive, width-aware table.
    """

    cells = [_table_cells(row, ascii_only) for row in rows]
    widths = [len(header) for header in TABLE_HEADERS]
    for line in cells:
        for index in range(6):  # command column is intentionally unbounded
            widths[index] = max(widths[index], len(line[index]))

    header = (
        f"{TABLE_HEADERS[0]:>{widths[0]}} "
        f"{TABLE_HEADERS[1]:<{widths[1]}} "
        f"{TABLE_HEADERS[2]:>{widths[2]}} "
        f"{TABLE_HEADERS[3]:>{widths[3]}} "
        f"{TABLE_HEADERS[4]:>{widths[4]}} "
        f"{TABLE_HEADERS[5]:<{widths[5]}} "
        f"{TABLE_HEADERS[6]}"
    )
    lines: List[str] = []
    if color:
        lines.append(f"{ANSI_BOLD}{header}{ANSI_RESET}")
    else:
        lines.append(header)

    for row, line in zip(rows, cells):
        pid, user, cpu, mem, rss, state, command = line
        state_field = f"{state:<{widths[5]}}"
        state_code = state_ansi(row.process.state) if color else ""
        if state_code:
            state_field = f"{state_code}{state_field}{ANSI_RESET}"
        text = (
            f"{pid:>{widths[0]}} "
            f"{user:<{widths[1]}} "
            f"{cpu:>{widths[2]}} "
            f"{mem:>{widths[3]}} "
            f"{rss:>{widths[4]}} "
            f"{state_field} "
            f"{command}"
        )
        lines.append(text)
    return "\n".join(lines)


def format_summary_line(
    snapshot: Snapshot,
    color: bool = False,
    shown: Optional[int] = None,
) -> str:
    summary = snapshot.summary
    title = f"procmon {__version__}"
    if color:
        title = f"{ANSI_BOLD}{ANSI_CYAN}{title}{ANSI_RESET}"
    parts = [
        title,
        f"load {summary.load1:.2f} {summary.load5:.2f} {summary.load15:.2f}",
        f"uptime {format_uptime(summary.uptime_s)}",
        f"tasks {summary.process_count} ({summary.thread_count} threads)",
        (
            f"mem {human_size(summary.mem_used_kb)} / {human_size(summary.mem_total_kb)}"
            f" ({format_percent(summary.mem_used_percent)}%)"
        ),
    ]
    if shown is not None and shown != summary.process_count:
        parts.append(f"shown {shown}")
    return " | ".join(parts)


def render_once(
    snapshot: Snapshot,
    rows: Sequence[DisplayRow],
    color: bool = False,
    ascii_only: bool = False,
    filtered: bool = False,
) -> str:
    """Complete ``--once`` table output (summary line, header, rows)."""

    shown = len(rows) if filtered else None
    lines = [format_summary_line(snapshot, color=color, shown=shown)]
    lines.append(format_table(rows, ascii_only=ascii_only, color=color))
    return "\n".join(lines) + "\n"


def snapshot_to_dict(
    snapshot: Snapshot,
    rows: Sequence[DisplayRow],
    proc_root: str = "/proc",
    sort_key: str = "cpu",
    tree: bool = False,
    query: str = "",
    pid_filter: Optional[int] = None,
) -> dict:
    """Build the JSON payload used by ``--once --json``.

    All strings are sanitized (control characters and surrogates replaced) and
    all floats are finite, so ``json.dumps(..., allow_nan=False)`` is safe.
    """

    summary = snapshot.summary
    processes = []
    for row in rows:
        proc = row.process
        processes.append(
            {
                "pid": proc.pid,
                "ppid": proc.ppid,
                "comm": sanitize_text(proc.comm),
                "state": sanitize_text(proc.state),
                "uid": proc.uid,
                "user": sanitize_text(proc.user),
                "cpu_percent": round(_finite(proc.cpu_percent), 2),
                "mem_percent": round(_finite(proc.mem_percent), 2),
                "rss_kb": proc.rss_kb,
                "vsize_kb": proc.vsize_kb,
                "threads": proc.threads,
                "nice": proc.nice,
                "starttime": proc.starttime,
                "utime_ticks": proc.utime_ticks,
                "stime_ticks": proc.stime_ticks,
                "cmdline": [sanitize_text(arg) for arg in proc.cmdline],
                "exe": None if proc.exe is None else sanitize_text(proc.exe),
                "cwd": None if proc.cwd is None else sanitize_text(proc.cwd),
                "depth": row.depth,
            }
        )
    return {
        "tool": "procmon",
        "version": __version__,
        "timestamp": _finite(snapshot.wall_time),
        "proc_root": sanitize_text(proc_root),
        "sort": sort_key,
        "tree": bool(tree),
        "filter": sanitize_text(query),
        "pid": pid_filter,
        "summary": {
            "loadavg": [
                _finite(summary.load1),
                _finite(summary.load5),
                _finite(summary.load15),
            ],
            "uptime_seconds": _finite(summary.uptime_s),
            "mem_total_kb": summary.mem_total_kb,
            "mem_available_kb": summary.mem_available_kb,
            "mem_used_kb": summary.mem_used_kb,
            "mem_used_percent": round(_finite(summary.mem_used_percent), 2),
            "process_count": summary.process_count,
            "thread_count": summary.thread_count,
        },
        "counts": {
            "total": summary.process_count,
            "shown": len(processes),
        },
        "processes": processes,
    }
