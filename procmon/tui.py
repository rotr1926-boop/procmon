"""Curses terminal UI for procmon."""

from __future__ import annotations

import curses
import locale
import os
import signal
import sys
import time
from typing import Dict, List, Optional, Tuple

from . import __version__
from .formatting import (
    display_command,
    format_percent,
    format_uptime,
    human_bytes,
    human_size,
    memory_bar,
    sanitize_text,
    state_text,
    truncate_text,
)
from .model import DisplayRow, ProcessDetails, ProcessInfo, Snapshot
from .procfs import ProcfsCollector, ProcfsError, default_clk_tck, send_signal
from .sampler import Sampler
from .tree import build_display_rows

MIN_WIDTH = 50
MIN_HEIGHT = 12
SIDE_BY_SIDE_WIDTH = 100


class _Terminate(Exception):
    """Raised from a signal handler so curses.wrapper can restore the tty."""


def _terminal_supports_unicode() -> bool:
    encodings = [
        getattr(sys.stdout, "encoding", "") or "",
        locale.getpreferredencoding(False) or "",
    ]
    return any("utf" in enc.lower() for enc in encodings)


def _safe_addstr(
    win: "curses.window",
    y: int,
    x: int,
    text: str,
    width: Optional[int] = None,
    attr: int = 0,
) -> None:
    """Write clipped text to a curses window without ever raising."""

    if not text:
        return
    try:
        max_y, max_x = win.getmaxyx()
    except curses.error:
        return
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return
    available = max_x - x if width is None else min(width, max_x - x)
    if available <= 0:
        return
    out = text[:available]
    if not out:
        return
    try:
        win.addstr(y, x, out, attr)
    except (curses.error, UnicodeEncodeError, ValueError):
        return


def build_detail_lines(
    proc: ProcessInfo,
    details: Optional[ProcessDetails],
    uptime_s: float,
    clk_tck: int,
    width: int,
    max_lines: int,
    compact: bool = False,
    ascii_only: bool = False,
) -> List[str]:
    """Build the lines shown in the detail pane for one selected process.

    ``compact`` is used when the detail pane is stacked below the table (wide
    but short): fields are combined onto fewer lines so open file descriptors
    still get room.  In the tall side pane fields are split for readability.
    """

    if width <= 0 or max_lines <= 0:
        return []

    def clean(value: object) -> str:
        return sanitize_text(value, ascii_only=ascii_only)

    status = details.status if details is not None else {}
    gid = None
    if "Gid" in status:
        tokens = status.get("Gid", "").split()
        if tokens:
            try:
                gid = int(tokens[0])
            except ValueError:
                gid = None
    gid_text = str(gid) if gid is not None else "?"
    uid_text = str(proc.uid) if proc.uid is not None else "?"
    user_text = clean(proc.user)

    elapsed = 0.0
    if uptime_s > 0 and clk_tck > 0:
        elapsed = max(0.0, uptime_s - proc.starttime / float(clk_tck))
    elapsed_text = format_uptime(elapsed) if uptime_s > 0 else "?"

    io = details.io if details is not None else {}
    if io:
        io_text = (
            f"read {human_bytes(io.get('read_bytes', 0))} "
            f"write {human_bytes(io.get('write_bytes', 0))}"
        )
    else:
        io_text = "-"

    vmpeak = clean(status.get("VmPeak", "-"))
    vmhwm = clean(status.get("VmHWM", "-"))
    vmswap = clean(status.get("VmSwap", "-"))

    exe_value = details.exe if details is not None and details.exe is not None else proc.exe
    cwd_value = details.cwd if details is not None and details.cwd is not None else proc.cwd
    exe_text = clean(exe_value) if exe_value else "-"
    cwd_text = clean(cwd_value) if cwd_value else "-"
    cmd_text = display_command(proc, ascii_only=ascii_only)

    base: List[str] = [f"PID {proc.pid}  {clean(proc.comm)}"]
    if compact:
        base.append(
            f"User: {user_text} ({uid_text})  Gid: {gid_text}  "
            f"State: {state_text(proc.state)}  Threads: {proc.threads}"
        )
        base.append(
            f"Nice: {proc.nice}  PPID: {proc.ppid}  Elapsed: {elapsed_text}  IO: {io_text}"
        )
        base.append(
            f"CPU: {format_percent(proc.cpu_percent)}%  "
            f"MEM: {format_percent(proc.mem_percent)}%  "
            f"RSS: {human_size(proc.rss_kb)}  VSIZE: {human_size(proc.vsize_kb)}"
        )
        base.append(f"VmPeak: {vmpeak}  VmHWM: {vmhwm}  VmSwap: {vmswap}")
        base.append(f"Cmd: {cmd_text}")
        base.append(f"Exe: {exe_text}  Cwd: {cwd_text}")
    else:
        base.append(f"User: {user_text} ({uid_text})  Gid: {gid_text}")
        base.append(
            f"State: {state_text(proc.state)}  Threads: {proc.threads}  Nice: {proc.nice}"
        )
        base.append(f"PPID: {proc.ppid}  Elapsed: {elapsed_text}")
        base.append(
            f"CPU: {format_percent(proc.cpu_percent)}%  "
            f"MEM: {format_percent(proc.mem_percent)}%"
        )
        base.append(
            f"RSS: {human_size(proc.rss_kb)}  VSIZE: {human_size(proc.vsize_kb)}"
        )
        base.append(f"VmPeak: {vmpeak}  VmHWM: {vmhwm}")
        base.append(f"VmSwap: {vmswap}  IO: {io_text}")
        base.append(f"Cmd: {cmd_text}")
        base.append(f"Exe: {exe_text}")
        base.append(f"Cwd: {cwd_text}")

    lines = base[:max_lines]
    if len(base) >= max_lines:
        return [
            truncate_text(line, width, ascii_only=ascii_only) for line in lines
        ]

    # Open file descriptors fill whatever vertical space is left.
    if details is None:
        lines.append("Open files: (details unavailable)")
    elif details.fds_error:
        lines.append(f"Open files: {clean(details.fds_error)}")
    elif not details.fds:
        lines.append("Open files: none")
    else:
        fds = details.fds
        remaining = max_lines - len(lines)
        if remaining == 1:
            lines.append(f"Open files: {len(fds)} (expand terminal to list)")
        elif remaining >= 2:
            lines.append(f"Open files ({len(fds)}):")
            space = max_lines - len(lines)
            if len(fds) <= space:
                for info in fds:
                    lines.append(f"  {info.fd} -> {clean(info.target)}")
            else:
                show = space - 1
                for info in fds[:show]:
                    lines.append(f"  {info.fd} -> {clean(info.target)}")
                hidden = len(fds) - show
                lines.append(f"  ... and {hidden} more")

    return [
        truncate_text(line, width, ascii_only=ascii_only)
        for line in lines[:max_lines]
    ]


class ProcmonTUI:
    """State and rendering for the interactive process monitor."""

    def __init__(
        self,
        args: object,
        sampler: Sampler,
        snapshot: Snapshot,
        ascii_mode: bool,
    ) -> None:
        self.args = args
        self.proc_root = str(getattr(args, "proc_root", "/proc"))
        self.sampler = sampler
        self.snapshot = snapshot
        collector = getattr(sampler, "collector", None)
        if not isinstance(collector, ProcfsCollector):
            collector = ProcfsCollector(self.proc_root)
        self.collector: ProcfsCollector = collector
        self.clk_tck = getattr(self.collector, "clk_tck", None) or default_clk_tck()

        self.interval = float(getattr(args, "interval", 1.0))
        self.sort_key = str(getattr(args, "sort", "cpu"))
        self.tree = bool(getattr(args, "tree", False))
        self.filter_text = str(getattr(args, "filter", "") or "")
        self.pid_filter: Optional[int] = getattr(args, "pid", None)
        self.paused = False
        self.ascii = ascii_mode
        self.color_wanted = (
            not bool(getattr(args, "no_color", False))
            and os.environ.get("NO_COLOR") is None
        )
        self.use_color = False

        self.rows: List[DisplayRow] = []
        self.selected_index = 0
        self.selected_pid: Optional[int] = None
        self.scroll_top = 0
        self.page_size = 10

        self.mode = "normal"  # normal | filter | confirm_kill | help
        self.filter_before_edit = ""
        self.pending_kill: Optional[Tuple[int, int, int, str, str]] = None

        self.details: Optional[ProcessDetails] = None
        self.details_key: Optional[Tuple[int, int]] = None

        self.message = ""
        self.message_until = 0.0
        self._next_refresh = time.monotonic() + self.interval
        self._stdscr: Optional["curses.window"] = None

        self._rebuild_rows(preserve=False)

    # -- small helpers -----------------------------------------------------

    def _cp(self, pair: int, extra: int = 0) -> int:
        if self.use_color:
            return curses.color_pair(pair) | extra
        return extra

    @property
    def _vchar(self) -> str:
        return "|" if self.ascii else "\u2502"

    @property
    def _hchar(self) -> str:
        return "-" if self.ascii else "\u2500"

    def _state_attr(self, state: str) -> int:
        if self.use_color:
            if state == "R":
                return self._cp(2, curses.A_BOLD)
            if state == "Z":
                return self._cp(3, curses.A_BOLD)
            if state == "D":
                return self._cp(4)
            if state in ("T", "t"):
                return self._cp(5)
            if state in ("I", "X", "x"):
                return curses.A_DIM
            return 0
        if state in ("R", "Z"):
            return curses.A_BOLD
        if state in ("I", "X", "x"):
            return curses.A_DIM
        return 0

    def _cpu_attr(self, cpu: float) -> int:
        if cpu != cpu:
            return 0
        if self.use_color:
            if cpu >= 80.0:
                return self._cp(3, curses.A_BOLD)
            if cpu >= 30.0:
                return self._cp(4)
            return 0
        if cpu >= 80.0:
            return curses.A_BOLD
        return 0

    def _set_message(self, text: str, duration: float = 3.0) -> None:
        self.message = text
        self.message_until = time.monotonic() + duration

    def _selected(self) -> Optional[ProcessInfo]:
        if not self.rows or self.selected_index < 0 or self.selected_index >= len(self.rows):
            return None
        return self.rows[self.selected_index].process

    # -- state updates -----------------------------------------------------

    def _refresh_details(self, force: bool = False) -> None:
        proc = self._selected()
        if proc is None:
            self.details = None
            self.details_key = None
            return
        key = (proc.pid, proc.starttime)
        if not force and key == self.details_key:
            return
        details: Optional[ProcessDetails] = None
        try:
            details = self.collector.read_details(proc.pid)
        except (OSError, ValueError):
            details = None
        if (
            details is not None
            and details.starttime is not None
            and details.starttime != proc.starttime
        ):
            # PID was recycled between the snapshot and the details read.
            details = None
        self.details = details
        self.details_key = key

    def _rebuild_rows(self, preserve: bool = True) -> None:
        old_pid = self.selected_pid
        old_index = self.selected_index
        try:
            rows = build_display_rows(
                self.snapshot.processes,
                sort_key=self.sort_key,
                tree=self.tree,
                query=self.filter_text,
                pid_filter=self.pid_filter,
                unicode=not self.ascii,
            )
        except ValueError:
            rows = []
        self.rows = rows
        if not rows:
            self.selected_index = 0
            self.selected_pid = None
            self.scroll_top = 0
            self._refresh_details(force=False)
            return
        if preserve and old_pid is not None:
            index = None
            for i, row in enumerate(rows):
                if row.process.pid == old_pid:
                    index = i
                    break
            if index is None:
                index = min(max(old_index, 0), len(rows) - 1)
        elif preserve:
            index = min(max(old_index, 0), len(rows) - 1)
        else:
            index = 0
        self.selected_index = index
        self.selected_pid = rows[index].process.pid
        self._refresh_details(force=False)

    def _move_to(self, index: int) -> None:
        if not self.rows:
            return
        new_index = max(0, min(len(self.rows) - 1, index))
        if new_index != self.selected_index:
            self.selected_index = new_index
            self.selected_pid = self.rows[new_index].process.pid
            self._refresh_details(force=False)

    def _move(self, delta: int) -> None:
        self._move_to(self.selected_index + delta)

    def _set_sort(self, key: str) -> None:
        labels = {"cpu": "CPU%", "mem": "memory", "pid": "PID", "name": "name"}
        self.sort_key = key
        self._rebuild_rows(preserve=True)
        self._set_message(f"Sorted by {labels.get(key, key)}")

    def _sample(self) -> None:
        try:
            snapshot = self.sampler.sample()
        except (ProcfsError, OSError) as exc:
            self._set_message(f"procmon: {exc}", duration=5.0)
            return
        self.snapshot = snapshot
        self._rebuild_rows(preserve=True)
        self._refresh_details(force=True)

    def _ask_kill(self, sig: int, label: str) -> None:
        proc = self._selected()
        if proc is None:
            return
        self.pending_kill = (proc.pid, proc.starttime, sig, label, proc.comm)
        self.mode = "confirm_kill"

    def _execute_kill(self) -> None:
        pending = self.pending_kill
        self.pending_kill = None
        self.mode = "normal"
        if pending is None:
            return
        pid, starttime, sig, label, comm = pending
        ok, message = send_signal(self.proc_root, pid, starttime, sig)
        self._set_message(message, duration=4.0 if ok else 5.0)
        if ok and not self.paused:
            self._next_refresh = time.monotonic()

    # -- key handling ------------------------------------------------------

    def _handle_key(self, ch: int) -> bool:
        """Handle one key code; return True when the application should quit."""

        if self.mode == "help":
            self.mode = "normal"
            return False

        if self.mode == "confirm_kill":
            if ch in (ord("y"), ord("Y")):
                self._execute_kill()
            else:
                self.mode = "normal"
                self.pending_kill = None
                self._set_message("Kill cancelled.")
            return False

        if self.mode == "filter":
            if ch in (10, 13, curses.KEY_ENTER):
                self.mode = "normal"
                return False
            if ch == 27:  # Esc: revert edits made during this filter session
                self.filter_text = self.filter_before_edit
                self.mode = "normal"
                self._rebuild_rows(preserve=False)
                return False
            if ch in (curses.KEY_BACKSPACE, 127, 8):
                if self.filter_text:
                    self.filter_text = self.filter_text[:-1]
                    self._rebuild_rows(preserve=False)
                return False
            if ch == 21:  # Ctrl-U clears the line
                if self.filter_text:
                    self.filter_text = ""
                    self._rebuild_rows(preserve=False)
                return False
            if 32 <= ch <= 126 and len(self.filter_text) < 200:
                self.filter_text += chr(ch)
                self._rebuild_rows(preserve=False)
            return False

        # Normal mode.
        if ch in (ord("q"), ord("Q"), 3):
            return True
        if ch == ord("c"):
            self._set_sort("cpu")
        elif ch == ord("m"):
            self._set_sort("mem")
        elif ch == ord("p"):
            self._set_sort("pid")
        elif ch == ord("n"):
            self._set_sort("name")
        elif ch == ord("t"):
            self.tree = not self.tree
            self._rebuild_rows(preserve=True)
            self._set_message(f"Tree view {'on' if self.tree else 'off'}")
        elif ch == ord("/"):
            self.mode = "filter"
            self.filter_before_edit = self.filter_text
        elif ch == 27:
            if self.filter_text or self.pid_filter is not None:
                self.filter_text = ""
                self.pid_filter = None
                self._rebuild_rows(preserve=False)
                self._set_message("Filter cleared")
        elif ch in (32, ord("P")):
            if self.paused:
                self.paused = False
                self.sampler.reset()
                self._next_refresh = time.monotonic()
                self._set_message("Resumed")
            else:
                self.paused = True
                self._set_message("Paused")
        elif ch == ord("k"):
            self._ask_kill(int(signal.SIGTERM), "SIGTERM")
        elif ch == ord("K"):
            self._ask_kill(int(signal.SIGKILL), "SIGKILL")
        elif ch == ord("?"):
            self.mode = "help"
        elif ch == curses.KEY_UP:
            self._move(-1)
        elif ch == curses.KEY_DOWN:
            self._move(1)
        elif ch == curses.KEY_PPAGE:
            self._move(-self.page_size)
        elif ch == curses.KEY_NPAGE:
            self._move(self.page_size)
        elif ch == curses.KEY_HOME:
            self._move_to(0)
        elif ch == curses.KEY_END:
            self._move_to(len(self.rows) - 1)
        return False

    # -- curses lifecycle --------------------------------------------------

    def _init_screen(self, stdscr: "curses.window") -> None:
        self._stdscr = stdscr
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        try:
            stdscr.keypad(True)
        except curses.error:
            pass

        self.use_color = False
        if not self.color_wanted:
            return
        try:
            if not curses.has_colors():
                return
            curses.start_color()
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            curses.init_pair(1, curses.COLOR_CYAN, background)
            curses.init_pair(2, curses.COLOR_GREEN, background)
            curses.init_pair(3, curses.COLOR_RED, background)
            curses.init_pair(4, curses.COLOR_YELLOW, background)
            curses.init_pair(5, curses.COLOR_MAGENTA, background)
            self.use_color = True
        except curses.error:
            self.use_color = False

    def run(self, stdscr: "curses.window") -> None:
        self._init_screen(stdscr)
        self._next_refresh = time.monotonic() + self.interval
        while True:
            now = time.monotonic()
            if not self.paused and now >= self._next_refresh:
                self._sample()
                self._next_refresh = time.monotonic() + self.interval
            try:
                self._draw(stdscr)
            except curses.error:
                # Transient resize races are normal; the next iteration redraws.
                pass
            if self.paused:
                timeout_ms = 200
            else:
                remaining = self._next_refresh - time.monotonic()
                if remaining <= 0:
                    timeout_ms = 0
                else:
                    timeout_ms = max(1, min(1000, int(remaining * 1000)))
            stdscr.timeout(timeout_ms)
            try:
                ch = stdscr.getch()
            except curses.error:
                ch = -1
            if ch == -1:
                continue
            if ch == curses.KEY_RESIZE:
                continue
            if self._handle_key(ch):
                break

    # -- drawing -----------------------------------------------------------

    def _draw(self, stdscr: "curses.window") -> None:
        height, width = stdscr.getmaxyx()
        try:
            stdscr.erase()
        except curses.error:
            pass
        if height < MIN_HEIGHT or width < MIN_WIDTH:
            self._draw_too_small(stdscr, height, width)
            try:
                stdscr.refresh()
            except curses.error:
                pass
            return

        self._draw_header(stdscr, width)
        content_top = 2
        footer_top = height - 2
        content_h = footer_top - content_top

        if width >= SIDE_BY_SIDE_WIDTH:
            table_w = max(58, int(width * 0.56))
            table_w = min(table_w, width - 31)
            table_h = content_h
            detail_x = table_w + 1
            detail_w = width - detail_x
            detail_y = content_top
            detail_h = content_h
            compact_details = False
            separator_attr = self._cp(1, curses.A_DIM) if self.use_color else curses.A_DIM
            for row in range(content_h):
                _safe_addstr(
                    stdscr, content_top + row, table_w, self._vchar, 1, separator_attr
                )
        else:
            detail_h = max(4, (content_h * 55) // 100)
            detail_h = min(detail_h, max(1, content_h - 4))
            table_h = content_h - detail_h - 1
            if table_h < 1:
                table_h = 1
                detail_h = max(0, content_h - table_h - 1)
            table_w = width
            sep_y = content_top + table_h
            sep_attr = self._cp(1, curses.A_DIM) if self.use_color else curses.A_DIM
            _safe_addstr(stdscr, sep_y, 0, self._hchar * width, width, sep_attr)
            detail_y = sep_y + 1
            if detail_y >= footer_top:
                detail_y = footer_top - 1
            detail_h = max(0, footer_top - detail_y)
            detail_x = 0
            detail_w = width
            compact_details = True

        self._draw_table(stdscr, content_top, 0, table_w, table_h)
        self._draw_details(
            stdscr, detail_y, detail_x, detail_w, detail_h, compact=compact_details
        )
        self._draw_footer(stdscr, height, width)
        if self.mode == "help":
            self._draw_help(stdscr, height, width)
        try:
            stdscr.refresh()
        except curses.error:
            pass

    def _draw_too_small(
        self, stdscr: "curses.window", height: int, width: int
    ) -> None:
        lines = [
            f"Terminal too small ({width}x{height}); need {MIN_WIDTH}x{MIN_HEIGHT}.",
            "Resize the window or press q to quit.",
        ]
        for i, line in enumerate(lines):
            if i >= height:
                break
            text = truncate_text(line, width, ascii_only=self.ascii)
            _safe_addstr(stdscr, i, 0, text, width, self._cp(4, curses.A_BOLD))

    def _draw_header(self, stdscr: "curses.window", width: int) -> None:
        summary = self.snapshot.summary
        title = f"procmon {__version__}"
        _safe_addstr(stdscr, 0, 0, title, width, self._cp(1, curses.A_BOLD))
        x = len(title)
        rest = (
            f" | load {summary.load1:.2f} {summary.load5:.2f} {summary.load15:.2f}"
            f" | up {format_uptime(summary.uptime_s)}"
            f" | tasks {summary.process_count} ({summary.thread_count} thr)"
        )
        _safe_addstr(stdscr, 0, x, rest, width - x, 0)

        bar_width = max(8, min(20, width // 5))
        bar = memory_bar(summary.mem_used_percent, bar_width, unicode=not self.ascii)
        mem_line = (
            f"Mem [{bar}] {human_size(summary.mem_used_kb)}"
            f"/{human_size(summary.mem_total_kb)} ({format_percent(summary.mem_used_percent)}%)"
        )
        _safe_addstr(stdscr, 1, 0, mem_line, width, 0)

        if self.paused:
            badge = " PAUSED "
            if width > len(badge) + 1:
                _safe_addstr(
                    stdscr,
                    0,
                    width - len(badge),
                    badge,
                    len(badge),
                    self._cp(4, curses.A_REVERSE | curses.A_BOLD),
                )

    def _columns(self, table_w: int) -> Dict[str, int]:
        def widest(values: List[str], minimum: int) -> int:
            return max([minimum] + [len(v) for v in values])

        rows = self.rows
        w_pid = widest([str(r.process.pid) for r in rows], len("PID"))
        w_cpu = widest(
            [format_percent(r.process.cpu_percent) for r in rows], len("CPU%")
        )
        w_mem = widest(
            [format_percent(r.process.mem_percent) for r in rows], len("MEM%")
        )
        w_rss = widest([human_size(r.process.rss_kb) for r in rows], len("RSS"))
        w_state = len("STATE")
        user_values = [
            sanitize_text(r.process.user, ascii_only=self.ascii) for r in rows
        ]
        w_user_wanted = min(10, widest(user_values, len("USER")))

        # 6 single-space separators between 7 columns.
        base_no_user = w_pid + w_cpu + w_mem + w_rss + w_state + 6
        user_room = table_w - base_no_user - 8
        w_user = max(4, min(w_user_wanted, max(4, user_room)))
        w_cmd = table_w - (base_no_user + w_user)
        if w_cmd < 1:
            # Extremely narrow terminals: shrink user first, then clamp command.
            w_user = max(1, w_user + w_cmd - 1)
            w_cmd = max(1, table_w - (base_no_user + w_user))

        x_pid = 0
        x_user = x_pid + w_pid + 1
        x_cpu = x_user + w_user + 1
        x_mem = x_cpu + w_cpu + 1
        x_rss = x_mem + w_mem + 1
        x_state = x_rss + w_rss + 1
        x_cmd = x_state + w_state + 1
        return {
            "pid": w_pid,
            "user": w_user,
            "cpu": w_cpu,
            "mem": w_mem,
            "rss": w_rss,
            "state": w_state,
            "cmd": w_cmd,
            "x_pid": x_pid,
            "x_user": x_user,
            "x_cpu": x_cpu,
            "x_mem": x_mem,
            "x_rss": x_rss,
            "x_state": x_state,
            "x_cmd": x_cmd,
        }

    def _draw_table_header(
        self, stdscr: "curses.window", y: int, x: int, cols: Dict[str, int], table_w: int
    ) -> None:
        active_key = {"cpu": "cpu", "mem": "mem", "pid": "pid", "name": "cmd"}.get(
            self.sort_key, "cpu"
        )
        header_attr = self._cp(1, curses.A_BOLD)
        active_attr = header_attr | curses.A_UNDERLINE
        segments = [
            ("pid", f"{'PID':>{cols['pid']}}", cols["x_pid"]),
            ("user", f"{'USER':<{cols['user']}}", cols["x_user"]),
            ("cpu", f"{'CPU%':>{cols['cpu']}}", cols["x_cpu"]),
            ("mem", f"{'MEM%':>{cols['mem']}}", cols["x_mem"]),
            ("rss", f"{'RSS':>{cols['rss']}}", cols["x_rss"]),
            ("state", f"{'STATE':<{cols['state']}}", cols["x_state"]),
            ("cmd", f"{'COMMAND':<{cols['cmd']}}", cols["x_cmd"]),
        ]
        for key, text, offset in segments:
            text = text[: cols[key]]
            attr = active_attr if key == active_key else header_attr
            _safe_addstr(stdscr, y, x + offset, text, len(text), attr)

    def _draw_table_row(
        self,
        stdscr: "curses.window",
        y: int,
        x: int,
        cols: Dict[str, int],
        table_w: int,
        index: int,
    ) -> None:
        row = self.rows[index]
        proc = row.process
        pid_s = f"{proc.pid:>{cols['pid']}}"[: cols["pid"]]
        user_s = truncate_text(
            sanitize_text(proc.user, ascii_only=self.ascii),
            cols["user"],
            ascii_only=self.ascii,
        ).ljust(cols["user"])
        cpu_s = f"{format_percent(proc.cpu_percent):>{cols['cpu']}}"[: cols["cpu"]]
        mem_s = f"{format_percent(proc.mem_percent):>{cols['mem']}}"[: cols["mem"]]
        rss_s = f"{human_size(proc.rss_kb):>{cols['rss']}}"[: cols["rss"]]
        state_s = f"{sanitize_text(proc.state, ascii_only=self.ascii) or '?':<{cols['state']}}"
        state_s = state_s[: cols["state"]]
        command = sanitize_text(row.prefix, ascii_only=self.ascii) + display_command(
            proc, ascii_only=self.ascii
        )
        cmd_s = truncate_text(command, cols["cmd"], ascii_only=self.ascii).ljust(
            cols["cmd"]
        )

        if index == self.selected_index:
            line = (
                f"{pid_s} {user_s} {cpu_s} {mem_s} {rss_s} {state_s} {cmd_s}"
            )
            _safe_addstr(stdscr, y, x, line, table_w, curses.A_REVERSE)
            return

        _safe_addstr(stdscr, y, x + cols["x_pid"], pid_s, len(pid_s), 0)
        _safe_addstr(stdscr, y, x + cols["x_user"], user_s, len(user_s), 0)
        _safe_addstr(
            stdscr, y, x + cols["x_cpu"], cpu_s, len(cpu_s), self._cpu_attr(proc.cpu_percent)
        )
        _safe_addstr(stdscr, y, x + cols["x_mem"], mem_s, len(mem_s), 0)
        _safe_addstr(stdscr, y, x + cols["x_rss"], rss_s, len(rss_s), 0)
        _safe_addstr(
            stdscr, y, x + cols["x_state"], state_s, len(state_s), self._state_attr(proc.state)
        )
        _safe_addstr(stdscr, y, x + cols["x_cmd"], cmd_s, len(cmd_s), 0)

    def _draw_table(
        self, stdscr: "curses.window", top: int, x: int, width: int, height: int
    ) -> None:
        if width <= 0 or height <= 0:
            return
        cols = self._columns(width)
        self._draw_table_header(stdscr, top, x, cols, width)
        data_rows = height - 1
        if data_rows <= 0:
            return
        self.page_size = max(1, data_rows - 1)

        if self.selected_index < self.scroll_top:
            self.scroll_top = self.selected_index
        if self.selected_index >= self.scroll_top + data_rows:
            self.scroll_top = self.selected_index - data_rows + 1
        max_scroll = max(0, len(self.rows) - data_rows)
        self.scroll_top = max(0, min(self.scroll_top, max_scroll))

        if not self.rows:
            filtered = bool(self.filter_text.strip() or self.pid_filter is not None)
            message = "No matching processes." if filtered else "No processes."
            _safe_addstr(
                stdscr,
                top + 1,
                x + 1,
                truncate_text(message, max(0, width - 1), ascii_only=self.ascii),
                max(0, width - 1),
                curses.A_DIM,
            )
            return

        for offset in range(data_rows):
            index = self.scroll_top + offset
            if index >= len(self.rows):
                break
            self._draw_table_row(stdscr, top + 1 + offset, x, cols, width, index)

    def _draw_details(
        self,
        stdscr: "curses.window",
        top: int,
        x: int,
        width: int,
        height: int,
        compact: bool,
    ) -> None:
        if width <= 0 or height <= 0:
            return
        proc = self._selected()
        if proc is None:
            _safe_addstr(
                stdscr,
                top,
                x,
                truncate_text("(no process selected)", width, ascii_only=self.ascii),
                width,
                curses.A_DIM,
            )
            return
        lines = build_detail_lines(
            proc,
            self.details,
            self.snapshot.summary.uptime_s,
            self.clk_tck,
            width,
            height,
            compact=compact,
            ascii_only=self.ascii,
        )
        for i, line in enumerate(lines[:height]):
            attr = self._cp(1, curses.A_BOLD) if i == 0 else 0
            _safe_addstr(stdscr, top + i, x, line, width, attr)

    def _draw_footer(self, stdscr: "curses.window", height: int, width: int) -> None:
        status_y = height - 2
        hints_y = height - 1

        status_text: str
        status_attr: int
        if self.mode == "filter":
            safe_filter = sanitize_text(self.filter_text, ascii_only=self.ascii)
            status_text = (
                f"/{safe_filter}_  (Enter: apply, Esc: cancel, Backspace: erase)"
            )
            status_attr = self._cp(4, curses.A_BOLD)
        elif self.mode == "confirm_kill" and self.pending_kill is not None:
            pid, _start, _sig, label, comm = self.pending_kill
            safe_comm = sanitize_text(comm, ascii_only=self.ascii)
            status_text = f"Send {label} to PID {pid} ({safe_comm})? [y/N]"
            status_attr = self._cp(3, curses.A_BOLD)
        elif self.message and time.monotonic() < self.message_until:
            status_text = sanitize_text(self.message, ascii_only=self.ascii)
            status_attr = self._cp(4)
        else:
            parts = [
                f"Sort: {self.sort_key}",
                f"View: {'tree' if self.tree else 'flat'}",
                f"Shown: {len(self.rows)}/{self.snapshot.summary.process_count}",
            ]
            if self.filter_text:
                parts.append(
                    f"Filter: {sanitize_text(self.filter_text, ascii_only=self.ascii)}"
                )
            if self.pid_filter is not None:
                parts.append(f"PID: {self.pid_filter}")
            if self.paused:
                parts.append("PAUSED")
            status_text = " | ".join(parts)
            status_attr = 0
        _safe_addstr(
            stdscr,
            status_y,
            0,
            truncate_text(status_text, width, ascii_only=self.ascii),
            width,
            status_attr,
        )

        if width >= 86:
            hints = (
                "q quit  c CPU  m mem  p PID  n name  t tree  / filter  "
                "Space pause  k TERM  K KILL  ? help"
            )
        else:
            hints = (
                "q quit  c/m/p/n sort  t tree  / filter  Space pause  "
                "k/K kill  ? help"
            )
        _safe_addstr(
            stdscr,
            hints_y,
            0,
            truncate_text(hints, width, ascii_only=self.ascii),
            width,
            curses.A_DIM,
        )

    def _draw_help(self, stdscr: "curses.window", height: int, width: int) -> None:
        lines = [
            "procmon keys",
            "",
            "  Up/Down, PgUp/PgDn, Home/End  move selection",
            "  c / m / p / n                 sort by CPU% / memory / PID / name",
            "  t                             toggle tree view",
            "  /                             edit filter (Enter apply, Esc cancel, Backspace erase)",
            "  Esc                           clear active filter",
            "  Space or P                    pause / resume sampling",
            "  k                             SIGTERM selected process (asks y/N)",
            "  K                             SIGKILL selected process (asks y/N)",
            "  ?                             this help",
            "  q                             quit",
            "",
            "procmon reads /proc; permission errors and exiting processes are tolerated.",
            "Press any key to close this help.",
        ]
        box_w = max(4, min(width - 2, 80))
        box_h = max(3, min(height - 2, len(lines) + 2))
        x0 = max(0, (width - box_w) // 2)
        y0 = max(0, (height - box_h) // 2)
        border_attr = self._cp(1, curses.A_BOLD)

        if self.ascii:
            top_line = "+" + "-" * (box_w - 2) + "+"
            bottom_line = top_line
            side = "|"
        else:
            top_line = "\u250c" + "\u2500" * (box_w - 2) + "\u2510"
            bottom_line = "\u2514" + "\u2500" * (box_w - 2) + "\u2518"
            side = "\u2502"

        _safe_addstr(stdscr, y0, x0, top_line, box_w, border_attr)
        for i in range(1, box_h - 1):
            _safe_addstr(stdscr, y0 + i, x0, " " * box_w, box_w, 0)
            _safe_addstr(stdscr, y0 + i, x0, side, 1, border_attr)
            _safe_addstr(stdscr, y0 + i, x0 + box_w - 1, side, 1, border_attr)
            text_index = i - 1
            if text_index < len(lines):
                text = truncate_text(
                    lines[text_index], max(0, box_w - 4), ascii_only=self.ascii
                )
                attr = self._cp(1, curses.A_BOLD) if text_index == 0 else 0
                _safe_addstr(stdscr, y0 + i, x0 + 2, text, box_w - 4, attr)
        _safe_addstr(stdscr, y0 + box_h - 1, x0, bottom_line, box_w, border_attr)


def _signals_to_catch() -> List[int]:
    result: List[int] = []
    for name in ("SIGTERM", "SIGHUP"):
        value = getattr(signal, name, None)
        if value is not None:
            result.append(int(value))
    return result


def run_tui(args: object) -> int:
    """Start the curses UI, returning a process exit code."""

    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(
                "procmon: interactive mode requires a terminal (use --once for snapshots)",
                file=sys.stderr,
            )
            return 2
    except (OSError, ValueError, AttributeError):
        print(
            "procmon: interactive mode requires a terminal (use --once for snapshots)",
            file=sys.stderr,
        )
        return 2

    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    proc_root = str(getattr(args, "proc_root", "/proc"))
    try:
        sampler = Sampler(proc_root)
        snapshot = sampler.sample()
    except (ProcfsError, OSError) as exc:
        print(f"procmon: {exc}", file=sys.stderr)
        return 1

    ascii_mode = bool(getattr(args, "ascii", False)) or not _terminal_supports_unicode()
    app = ProcmonTUI(args, sampler, snapshot, ascii_mode)

    def _terminate(signum: int, frame: object) -> None:
        raise _Terminate()

    old_handlers: Dict[int, object] = {}
    for sig in _signals_to_catch():
        try:
            old_handlers[sig] = signal.signal(sig, _terminate)
        except (ValueError, OSError):
            pass

    exit_code = 0
    try:
        try:
            curses.wrapper(app.run)
        except (_Terminate, KeyboardInterrupt):
            exit_code = 0
        except curses.error as exc:
            print(f"procmon: terminal error: {exc}", file=sys.stderr)
            exit_code = 1
    finally:
        for sig, previous in old_handlers.items():
            try:
                signal.signal(sig, previous)  # type: ignore[arg-type]
            except (ValueError, OSError, TypeError):
                pass
    return exit_code
