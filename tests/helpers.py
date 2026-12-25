"""Shared helpers: a fake procfs builder and a PTY driver for TUI tests."""

from __future__ import annotations

import codecs
import fcntl
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

from procmon.model import ProcessInfo
from procmon.procfs import ProcfsCollector


def repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build_stat_line(
    pid: int,
    comm: str,
    state: str = "S",
    ppid: int = 1,
    utime: int = 0,
    stime: int = 0,
    nice: int = 0,
    threads: int = 1,
    starttime: int = 100,
    vsize_bytes: int = 4 * 1024 * 1024,
    rss_pages: int = 256,
) -> str:
    """Build a realistic 52-field ``/proc/<pid>/stat`` line."""

    rest: List[str] = [
        state,  # 3
        str(ppid),  # 4
        "0",  # 5 pgrp
        "0",  # 6 session
        "0",  # 7 tty_nr
        "0",  # 8 tpgid
        "0",  # 9 flags
        "0",  # 10 minflt
        "0",  # 11 cminflt
        "0",  # 12 majflt
        "0",  # 13 cmajflt
        str(utime),  # 14
        str(stime),  # 15
        "0",  # 16 cutime
        "0",  # 17 cstime
        "20",  # 18 priority
        str(nice),  # 19
        str(threads),  # 20
        "0",  # 21 itrealvalue
        str(starttime),  # 22
        str(vsize_bytes),  # 23
        str(rss_pages),  # 24
    ]
    rest.extend(["0"] * (50 - len(rest)))  # fields 25..52
    return f"{pid} ({comm}) " + " ".join(rest) + "\n"


def make_process(
    pid: int,
    comm: Optional[str] = None,
    ppid: int = 1,
    state: str = "S",
    uid: Optional[int] = 1000,
    user: str = "alice",
    threads: int = 1,
    rss_kb: int = 1024,
    vsize_kb: int = 4096,
    cpu_percent: float = 0.0,
    mem_percent: float = 0.0,
    cmdline: Sequence[str] = (),
    exe: Optional[str] = None,
    cwd: Optional[str] = None,
    starttime: int = 100,
    utime_ticks: int = 0,
    stime_ticks: int = 0,
    nice: int = 0,
) -> ProcessInfo:
    if comm is None:
        comm = f"proc{pid}"
    return ProcessInfo(
        pid=pid,
        ppid=ppid,
        comm=comm,
        state=state,
        uid=uid,
        user=user,
        threads=threads,
        rss_kb=rss_kb,
        vsize_kb=vsize_kb,
        cpu_percent=cpu_percent,
        mem_percent=mem_percent,
        cmdline=tuple(cmdline),
        exe=exe,
        cwd=cwd,
        starttime=starttime,
        utime_ticks=utime_ticks,
        stime_ticks=stime_ticks,
        nice=nice,
    )


class FakeProcfs:
    """A temporary procfs tree that can be fed to the real collector/CLI."""

    def __init__(
        self,
        mem_total_kb: int = 4 * 1024 * 1024,
        mem_available_kb: int = 3 * 1024 * 1024,
        loadavg: str = "0.52 0.41 0.38 1/234 5678\n",
        uptime: str = "12345.67 98765.43\n",
    ) -> None:
        self._tempdir = tempfile.TemporaryDirectory(prefix="procmon-test-")
        self.root = Path(self._tempdir.name) / "proc"
        self.root.mkdir()
        self._stat_params: Dict[int, dict] = {}
        self.write_meminfo(total_kb=mem_total_kb, available_kb=mem_available_kb)
        self.write_text("loadavg", loadavg)
        self.write_text("uptime", uptime)

    # -- lifecycle ---------------------------------------------------------

    def cleanup(self) -> None:
        self._tempdir.cleanup()

    def __enter__(self) -> "FakeProcfs":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.cleanup()

    @property
    def proc_root(self) -> str:
        return str(self.root)

    # -- generic file helpers ---------------------------------------------

    def write_text(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            shutil.rmtree(path)
        path.write_text(text, encoding="utf-8")
        return path

    def write_bytes(self, relative: str, data: bytes) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            shutil.rmtree(path)
        path.write_bytes(data)
        return path

    def _symlink(self, relative: str, target: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.exists():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        os.symlink(target, path)
        return path

    def write_meminfo(
        self,
        total_kb: int = 4 * 1024 * 1024,
        available_kb: int = 3 * 1024 * 1024,
        include_available: bool = True,
        free_kb: int = 1024 * 1024,
        buffers_kb: int = 65536,
        cached_kb: int = 1024 * 1024,
        extra: Optional[Dict[str, int]] = None,
    ) -> None:
        lines = [
            f"MemTotal:       {total_kb:8d} kB",
            f"MemFree:        {free_kb:8d} kB",
        ]
        if include_available:
            lines.append(f"MemAvailable:   {available_kb:8d} kB")
        lines.append(f"Buffers:        {buffers_kb:8d} kB")
        lines.append(f"Cached:         {cached_kb:8d} kB")
        if extra:
            for key, value in extra.items():
                lines.append(f"{key}: {value} kB")
        self.write_text("meminfo", "\n".join(lines) + "\n")

    # -- processes ---------------------------------------------------------

    def _status_text(
        self,
        pid: int,
        comm: str,
        state: str,
        ppid: int,
        uid: Optional[int],
        threads: int,
        rss_kb: int,
        vsize_kb: int,
        extra: Optional[Dict[str, Optional[str]]],
    ) -> str:
        fields: List[Tuple[str, Optional[str]]] = [
            ("Name", comm),
            ("Umask", "0022"),
            ("State", f"{state} (test state)"),
            ("Tgid", str(pid)),
            ("Pid", str(pid)),
            ("PPid", str(ppid)),
        ]
        if uid is not None:
            fields.append(("Uid", f"{uid}\t{uid}\t{uid}\t{uid}"))
            fields.append(("Gid", f"{uid}\t{uid}\t{uid}\t{uid}"))
        fields.extend(
            [
                ("Threads", str(threads)),
                ("VmPeak", f"{vsize_kb} kB"),
                ("VmSize", f"{vsize_kb} kB"),
                ("VmHWM", f"{rss_kb} kB"),
                ("VmRSS", f"{rss_kb} kB"),
                ("VmSwap", "0 kB"),
            ]
        )
        if extra:
            by_name: Dict[str, Optional[str]] = {}
            ordered: List[str] = []
            for key, value in fields:
                by_name[key] = value
                ordered.append(key)
            for key, value in extra.items():
                if key not in by_name:
                    ordered.append(key)
                by_name[key] = value
            fields = [(key, by_name[key]) for key in ordered]
        lines = []
        for key, value in fields:
            if value is None:
                continue
            lines.append(f"{key}:\t{value}")
        return "\n".join(lines) + "\n"

    def add_process(
        self,
        pid: int,
        comm: Optional[str] = None,
        state: str = "S",
        ppid: int = 1,
        uid: Optional[int] = 1000,
        threads: int = 1,
        rss_kb: int = 1024,
        vsize_kb: int = 4096,
        nice: int = 0,
        utime: int = 0,
        stime: int = 0,
        starttime: int = 100,
        cmdline: Union[None, bytes, Sequence[str]] = (),
        exe: Optional[str] = None,
        cwd: Optional[str] = None,
        write_stat: bool = True,
        write_status: bool = True,
        stat_text: Optional[str] = None,
        status_text: Optional[str] = None,
        status_fields: Optional[Dict[str, Optional[str]]] = None,
        io: Optional[Dict[str, int]] = None,
    ) -> None:
        if comm is None:
            comm = f"proc{pid}"
        pid_dir = self.root / str(pid)
        pid_dir.mkdir(parents=True, exist_ok=True)

        params = {
            "pid": pid,
            "comm": comm,
            "state": state,
            "ppid": ppid,
            "utime": utime,
            "stime": stime,
            "nice": nice,
            "threads": threads,
            "starttime": starttime,
            "vsize_bytes": vsize_kb * 1024,
            "rss_pages": (rss_kb * 1024 + 4095) // 4096,
        }
        self._stat_params[pid] = params
        if write_stat:
            text = stat_text if stat_text is not None else build_stat_line(**params)
            self.write_text(f"{pid}/stat", text)

        if write_status:
            text = status_text
            if text is None:
                text = self._status_text(
                    pid, comm, state, ppid, uid, threads, rss_kb, vsize_kb, status_fields
                )
            self.write_text(f"{pid}/status", text)

        if cmdline is not None:
            if isinstance(cmdline, (bytes, bytearray)):
                data = bytes(cmdline)
            else:
                data = b"\0".join(part.encode("utf-8", "surrogateescape") for part in cmdline)
                if data:
                    data += b"\0"
            self.write_bytes(f"{pid}/cmdline", data)

        if exe is not None:
            self._symlink(f"{pid}/exe", exe)
        if cwd is not None:
            self._symlink(f"{pid}/cwd", cwd)
        if io is not None:
            self.set_io(pid, **io)

    def rewrite_stat(self, pid: int, **changes) -> None:
        params = dict(self._stat_params[pid])
        if "vsize_kb" in changes:
            params["vsize_bytes"] = changes.pop("vsize_kb") * 1024
        if "rss_kb" in changes:
            params["rss_pages"] = (changes.pop("rss_kb") * 1024 + 4095) // 4096
        params.update(changes)
        self._stat_params[pid] = params
        self.write_text(f"{pid}/stat", build_stat_line(**params))

    def set_io(self, pid: int, **counters: int) -> None:
        text = "".join(f"{key}: {value}\n" for key, value in counters.items())
        self.write_text(f"{pid}/io", text)

    def add_fd(self, pid: int, fd: int, target: str) -> None:
        fd_dir = self.root / str(pid) / "fd"
        fd_dir.mkdir(parents=True, exist_ok=True)
        self._symlink(f"{pid}/fd/{fd}", target)

    def remove_process(self, pid: int) -> None:
        shutil.rmtree(self.root / str(pid), ignore_errors=True)
        self._stat_params.pop(pid, None)

    # -- collector helper --------------------------------------------------

    def collector(self, **kwargs) -> ProcfsCollector:
        defaults = {
            "clk_tck": 100,
            "page_size": 4096,
            "user_resolver": lambda uid: {
                0: "root",
                1000: "alice",
                65534: "nobody",
            }.get(uid, str(uid)),
        }
        defaults.update(kwargs)
        return ProcfsCollector(self.proc_root, **defaults)


class VirtualScreen:
    """A tiny ANSI/VT screen model, just enough to decode curses output.

    Supports the cursor movement, erase, insert/delete and SGR sequences that
    ncurses emits for xterm-256color.  Attributes are ignored; tests assert on
    the visible text grid instead of fragile raw escape-sequence bytes.
    """

    def __init__(self, rows: int, cols: int) -> None:
        self.rows = max(1, int(rows))
        self.cols = max(1, int(cols))
        self.grid = [[" "] * self.cols for _ in range(self.rows)]
        self.y = 0
        self.x = 0
        self._pending = ""
        self._saved = (0, 0)

    def resize(self, rows: int, cols: int) -> None:
        self.__init__(rows, cols)  # type: ignore[misc]

    # -- public helpers ----------------------------------------------------

    def lines(self) -> List[str]:
        return ["".join(row).rstrip() for row in self.grid]

    def text(self) -> str:
        return "\n".join(self.lines())

    def contains(self, needle: str) -> bool:
        return needle in self.text()

    # -- input -------------------------------------------------------------

    def feed(self, text: str) -> None:
        data = self._pending + text
        self._pending = ""
        i = 0
        length = len(data)
        while i < length:
            ch = data[i]
            if ch == "\x1b":
                consumed = self._consume_escape(data, i)
                if consumed is None:
                    self._pending = data[i:]
                    return
                i = consumed
                continue
            i += 1
            self._put_char(ch)

    def _put_char(self, ch: str) -> None:
        code = ord(ch)
        if ch == "\r":
            self.x = 0
            return
        if ch == "\n":
            self._linefeed()
            return
        if ch == "\b":
            self.x = max(0, self.x - 1)
            return
        if ch == "\t":
            self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            return
        if code < 0x20 or code == 0x7F:
            return
        width = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if self.x + width > self.cols:
            self.x = 0
            self._linefeed()
        self.grid[self.y][self.x] = ch
        if width == 2 and self.x + 1 < self.cols:
            self.grid[self.y][self.x + 1] = ""
        self.x += width
        if self.x > self.cols:
            self.x = self.cols

    def _linefeed(self) -> None:
        self.y += 1
        if self.y >= self.rows:
            self.grid.pop(0)
            self.grid.append([" "] * self.cols)
            self.y = self.rows - 1

    def _reverse_index(self) -> None:
        self.y -= 1
        if self.y < 0:
            self.grid.pop()
            self.grid.insert(0, [" "] * self.cols)
            self.y = 0

    # -- escape sequences --------------------------------------------------

    def _consume_escape(self, data: str, start: int) -> Optional[int]:
        if start + 1 >= len(data):
            return None
        nxt = data[start + 1]
        if nxt == "[":
            j = start + 2
            while j < len(data):
                code = ord(data[j])
                if 0x40 <= code <= 0x7E:
                    self._csi(data[start + 2 : j], data[j])
                    return j + 1
                if not (0x20 <= code <= 0x3F):
                    return j  # malformed: resume at this character
                j += 1
            return None
        if nxt == "]":  # OSC ... BEL or ST
            j = start + 2
            while j < len(data):
                if data[j] == "\x07":
                    return j + 1
                if data[j] == "\x1b" and j + 1 < len(data) and data[j + 1] == "\\":
                    return j + 2
                j += 1
            return None
        if nxt in "()*+#":  # charset designation / DEC line attributes
            if start + 2 >= len(data):
                return None
            return start + 3
        if nxt == "7":
            self._saved = (self.y, self.x)
            return start + 2
        if nxt == "8":
            self.y, self.x = self._saved
            self.y = max(0, min(self.rows - 1, self.y))
            self.x = max(0, min(self.cols - 1, self.x))
            return start + 2
        if nxt == "M":
            self._reverse_index()
            return start + 2
        if nxt == "D":
            self._linefeed()
            return start + 2
        if nxt == "E":
            self.x = 0
            self._linefeed()
            return start + 2
        if nxt == "c":  # full reset
            self.grid = [[" "] * self.cols for _ in range(self.rows)]
            self.x = self.y = 0
            return start + 2
        # Two-character escape such as ESC =, ESC > or keypad modes.
        return start + 2

    def _csi(self, params_text: str, final: str) -> None:
        private = bool(params_text[:1]) and params_text[0] in "?>=!"
        body = params_text[1:] if private else params_text
        params: List[int] = []
        if body:
            for part in body.split(";"):
                params.append(int(part) if part.isdigit() else 0)

        def param(index: int, default: int = 0) -> int:
            if index < len(params):
                return params[index]
            return default

        def clamp_y(value: int) -> int:
            return max(0, min(self.rows - 1, value))

        def clamp_x(value: int) -> int:
            return max(0, min(self.cols - 1, value))

        if private:
            # Modes like ?25h/?1049h/?7l do not change the visible text grid.
            return
        if final in ("H", "f"):
            row = param(0, 1) or 1
            col = param(1, 1) or 1
            self.y = clamp_y(row - 1)
            self.x = clamp_x(col - 1)
        elif final == "A":
            self.y = clamp_y(self.y - (param(0, 1) or 1))
        elif final == "B":
            self.y = clamp_y(self.y + (param(0, 1) or 1))
        elif final == "C":
            self.x = clamp_x(self.x + (param(0, 1) or 1))
        elif final == "D":
            self.x = clamp_x(self.x - (param(0, 1) or 1))
        elif final == "E":
            self.y = clamp_y(self.y + (param(0, 1) or 1))
            self.x = 0
        elif final == "F":
            self.y = clamp_y(self.y - (param(0, 1) or 1))
            self.x = 0
        elif final == "G":
            col = param(0, 1) or 1
            self.x = clamp_x(col - 1)
        elif final == "d":
            row = param(0, 1) or 1
            self.y = clamp_y(row - 1)
        elif final == "J":
            self._erase_display(param(0, 0))
        elif final == "K":
            self._erase_line(param(0, 0))
        elif final == "X":
            count = param(0, 1) or 1
            for x in range(self.x, min(self.cols, self.x + count)):
                self.grid[self.y][x] = " "
        elif final == "P":
            count = param(0, 1) or 1
            row = self.grid[self.y]
            del row[self.x : self.x + count]
            row.extend([" "] * (self.cols - len(row)))
        elif final == "@":
            count = param(0, 1) or 1
            row = self.grid[self.y]
            for _ in range(count):
                row.insert(self.x, " ")
            del row[self.cols :]
        elif final == "L":
            count = param(0, 1) or 1
            for _ in range(count):
                self.grid.insert(self.y, [" "] * self.cols)
                self.grid.pop()
        elif final == "M":
            count = param(0, 1) or 1
            for _ in range(count):
                self.grid.pop(self.y)
                self.grid.append([" "] * self.cols)
        elif final == "S":
            count = param(0, 1) or 1
            for _ in range(count):
                self.grid.pop(0)
                self.grid.append([" "] * self.cols)
        elif final == "T":
            count = param(0, 1) or 1
            for _ in range(count):
                self.grid.pop()
                self.grid.insert(0, [" "] * self.cols)
        # SGR ('m'), scroll regions ('r'), modes ('h'/'l'), window ops ('t')
        # and the rest are intentionally ignored.

    def _erase_line(self, mode: int) -> None:
        row = self.grid[self.y]
        if mode == 0:
            for x in range(self.x, self.cols):
                row[x] = " "
        elif mode == 1:
            for x in range(0, min(self.x + 1, self.cols)):
                row[x] = " "
        elif mode == 2:
            for x in range(self.cols):
                row[x] = " "

    def _erase_display(self, mode: int) -> None:
        blank = [" "] * self.cols
        if mode == 0:
            self._erase_line(0)
            for y in range(self.y + 1, self.rows):
                self.grid[y] = list(blank)
        elif mode == 1:
            for y in range(0, self.y):
                self.grid[y] = list(blank)
            self._erase_line(1)
        elif mode == 2:
            for y in range(self.rows):
                self.grid[y] = list(blank)


class PtySession:
    """Run a command attached to a real PTY and collect its output."""

    def __init__(
        self,
        args: Sequence[str],
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        rows: int = 24,
        cols: int = 100,
        module: str = "procmon",
    ) -> None:
        master, slave = pty.openpty()
        try:
            fcntl.ioctl(
                slave,
                termios.TIOCSWINSZ,
                struct.pack("HHHH", rows, cols, 0, 0),
            )
        except OSError:
            pass

        child_env = os.environ.copy()
        for key in ("NO_COLOR", "PYTHONPATH"):
            child_env.pop(key, None)
        child_env.update(
            {
                "TERM": "xterm-256color",
                "LC_ALL": "C.UTF-8",
                "LANG": "C.UTF-8",
                "ESCDELAY": "25",
            }
        )
        if env:
            child_env.update(env)

        def _preexec() -> None:
            os.setsid()
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        command = [sys.executable, "-m", module] + list(args)
        try:
            self.proc = subprocess.Popen(
                command,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=cwd or repo_root(),
                env=child_env,
                preexec_fn=_preexec,
                close_fds=True,
            )
        finally:
            os.close(slave)

        self.master = master
        flags = fcntl.fcntl(master, fcntl.F_GETFL)
        fcntl.fcntl(master, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        self.output = bytearray()
        self.eof = False
        self.screen = VirtualScreen(rows, cols)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def _read_available(self) -> None:
        while True:
            try:
                chunk = os.read(self.master, 65536)
            except BlockingIOError:
                break
            except OSError:
                self.eof = True
                break
            if not chunk:
                self.eof = True
                break
            self.output.extend(chunk)
            self.screen.feed(self._decoder.decode(chunk))

    def pump(self, duration: float = 0.2) -> None:
        """Read output for up to ``duration`` seconds."""

        deadline = time.monotonic() + duration
        while not self.eof:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                ready, _, _ = select.select([self.master], [], [], min(0.05, remaining))
            except (OSError, ValueError):
                self.eof = True
                break
            if ready:
                self._read_available()
            if self.proc.poll() is not None:
                # Drain whatever the child wrote before exiting.
                self._read_available()
                break

    def send(self, data: Union[str, bytes]) -> None:
        payload = data.encode("utf-8") if isinstance(data, str) else data
        os.write(self.master, payload)

    def resize(self, rows: int, cols: int) -> None:
        fcntl.ioctl(
            self.master,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, cols, 0, 0),
        )
        # The application receives SIGWINCH and repaints; model a blank screen
        # of the new size from this point on.
        self.screen.resize(rows, cols)

    def wait(self, timeout: float = 10.0) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump(0.05)
            code = self.proc.poll()
            if code is not None:
                # Give the PTY a moment to deliver trailing output.
                settle = time.monotonic() + 0.3
                while time.monotonic() < settle and not self.eof:
                    self.pump(0.05)
                return code
        raise TimeoutError(
            "child did not exit within "
            f"{timeout}s; output tail: {self.text()[-500:]!r}"
        )

    def text(self) -> str:
        return self.output.decode("utf-8", "replace")

    def screen_text(self) -> str:
        """Visible terminal text reconstructed from escape sequences."""

        return self.screen.text()

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    self.proc.kill()
                except OSError:
                    pass
            try:
                self.proc.wait(timeout=2)
            except Exception:
                pass
        try:
            self.pump(0.05)
        except Exception:
            pass
        try:
            os.close(self.master)
        except OSError:
            pass
