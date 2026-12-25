"""Readers and parsers for Linux ``/proc``.

The collector is deliberately forgiving: processes exit while they are being
inspected, files may be unreadable because of permissions, and kernel threads
have no ``exe`` link or command line.  None of these conditions should raise;
callers get whatever information was available at the time.
"""

from __future__ import annotations

import os
import pwd
import signal
import time
from typing import Callable, Dict, List, Optional, Tuple

from .model import (
    FdInfo,
    ProcessDetails,
    ProcessInfo,
    ProcessStat,
    Snapshot,
    SystemSummary,
)

# /proc/<pid>/stat field indices minus 3 (the fields after "(comm) "):
# state(3) ppid(4) ... utime(14) stime(15) ... nice(19) num_threads(20)
# ... starttime(22) vsize(23) rss(24)
_STAT_STATE = 0
_STAT_PPID = 1
_STAT_UTIME = 11
_STAT_STIME = 12
_STAT_NICE = 16
_STAT_NUM_THREADS = 17
_STAT_STARTTIME = 19
_STAT_VSIZE = 20
_STAT_RSS = 21
_STAT_MIN_AFTER_COMM = 22  # fields 3..24 inclusive


class ProcfsError(OSError):
    """Raised when the procfs root itself cannot be listed."""


class StatParseError(ValueError):
    """Raised when a ``/proc/<pid>/stat`` line cannot be parsed."""


def default_clk_tck() -> int:
    """Return ``USER_HZ`` (clock ticks per second); 100 on virtually all Linux."""

    try:
        value = int(os.sysconf("SC_CLK_TCK"))
        if value > 0:
            return value
    except (ValueError, OSError, AttributeError):
        pass
    return 100


def default_page_size() -> int:
    try:
        value = int(os.sysconf("SC_PAGE_SIZE"))
        if value > 0:
            return value
    except (ValueError, OSError, AttributeError):
        pass
    return 4096


def parse_stat(text: str) -> ProcessStat:
    """Parse a ``/proc/<pid>/stat`` line.

    The comm field is enclosed in parentheses and may itself contain spaces
    and parentheses, so the delimiters are the *first* ``(`` and the *last*
    ``)``, never a plain ``split()``.
    """

    if not isinstance(text, str) or not text:
        raise StatParseError("empty stat content")
    lpar = text.find("(")
    rpar = text.rfind(")")
    if lpar <= 0 or rpar < lpar + 1:
        raise StatParseError("missing comm delimiters")
    try:
        pid = int(text[:lpar].strip())
    except ValueError as exc:
        raise StatParseError("invalid pid") from exc
    if pid <= 0:
        raise StatParseError("non-positive pid")
    comm = text[lpar + 1 : rpar]
    rest = text[rpar + 1 :].split()
    if len(rest) < _STAT_MIN_AFTER_COMM:
        raise StatParseError("too few fields")
    state = rest[_STAT_STATE]
    if len(state) != 1:
        raise StatParseError("invalid state field")
    try:
        ppid = int(rest[_STAT_PPID])
        utime = int(rest[_STAT_UTIME])
        stime = int(rest[_STAT_STIME])
        nice = int(rest[_STAT_NICE])
        num_threads = int(rest[_STAT_NUM_THREADS])
        starttime = int(rest[_STAT_STARTTIME])
        vsize = int(rest[_STAT_VSIZE])
        rss = int(rest[_STAT_RSS])
    except ValueError as exc:
        raise StatParseError("non-numeric stat field") from exc
    # Kernel threads can report a negative RSS/VmSize in stat; clamp those.
    if vsize < 0:
        vsize = 0
    if rss < 0:
        rss = 0
    if utime < 0:
        utime = 0
    if stime < 0:
        stime = 0
    return ProcessStat(
        pid=pid,
        comm=comm,
        state=state,
        ppid=ppid,
        utime_ticks=utime,
        stime_ticks=stime,
        nice=nice,
        num_threads=num_threads,
        starttime=starttime,
        vsize_bytes=vsize,
        rss_pages=rss,
    )


def parse_status(text: str) -> Dict[str, str]:
    """Parse a ``/proc/<pid>/status`` file into a key -> value mapping."""

    fields: Dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        if key:
            fields[key] = value.strip()
    return fields


def status_first_int(status: Dict[str, str], key: str) -> Optional[int]:
    """Return the first integer of a status value, or ``None``."""

    value = status.get(key)
    if value is None:
        return None
    parts = value.split()
    if not parts:
        return None
    try:
        return int(parts[0])
    except ValueError:
        return None


def parse_meminfo(text: str) -> Dict[str, int]:
    """Parse the numeric (kB) entries of ``/proc/meminfo``."""

    result: Dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        parts = value.split()
        if not parts:
            continue
        try:
            result[key.strip()] = int(parts[0])
        except ValueError:
            continue
    return result


def calculate_memory(meminfo: Dict[str, int]) -> Tuple[int, int, int, float]:
    """Return ``(total_kb, available_kb, used_kb, used_percent)``.

    Uses ``MemAvailable`` when the kernel provides it and falls back to
    ``MemFree + Buffers + Cached`` otherwise.  All values are clamped to sane
    bounds so malformed fixtures cannot produce negative usage.
    """

    total = meminfo.get("MemTotal", 0)
    if total <= 0:
        return 0, 0, 0, 0.0
    if "MemAvailable" in meminfo:
        available = meminfo.get("MemAvailable", 0)
    else:
        available = (
            meminfo.get("MemFree", 0)
            + meminfo.get("Buffers", 0)
            + meminfo.get("Cached", 0)
        )
    available = max(0, min(available, total))
    used = total - available
    percent = used / total * 100.0
    return total, available, used, percent


def parse_loadavg(text: str) -> Tuple[float, float, float]:
    """Parse the three load averages; malformed input yields zeros."""

    parts = text.split()
    if len(parts) < 3:
        return 0.0, 0.0, 0.0
    try:
        return float(parts[0]), float(parts[1]), float(parts[2])
    except ValueError:
        return 0.0, 0.0, 0.0


def parse_uptime(text: str) -> float:
    parts = text.split()
    if not parts:
        return 0.0
    try:
        return max(0.0, float(parts[0]))
    except ValueError:
        return 0.0


def parse_io(text: str) -> Dict[str, int]:
    """Parse integer counters from ``/proc/<pid>/io``."""

    result: Dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        tokens = value.split()
        if not tokens:
            continue
        try:
            result[key.strip()] = int(tokens[0])
        except ValueError:
            continue
    return result


class ProcfsCollector:
    """Read process and system information from a procfs root.

    ``proc_root`` defaults to ``/proc`` but can point at a fixture tree, which
    makes the whole package testable without touching the real process table.
    """

    def __init__(
        self,
        proc_root: str = "/proc",
        clk_tck: Optional[int] = None,
        page_size: Optional[int] = None,
        user_resolver: Optional[Callable[[int], str]] = None,
    ) -> None:
        self.proc_root = os.fspath(proc_root)
        self.clk_tck = int(clk_tck) if clk_tck else default_clk_tck()
        self.page_size = int(page_size) if page_size else default_page_size()
        self._user_resolver = user_resolver
        self._user_cache: Dict[int, str] = {}

    # -- low level helpers -------------------------------------------------

    def _path(self, *parts: str) -> str:
        return os.path.join(self.proc_root, *parts)

    @staticmethod
    def _read_bytes(path: str) -> Optional[bytes]:
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except (OSError, ValueError):
            return None

    @classmethod
    def _read_text(cls, path: str) -> Optional[str]:
        raw = cls._read_bytes(path)
        if raw is None:
            return None
        return raw.decode("utf-8", "replace")

    @staticmethod
    def _readlink(path: str) -> Optional[str]:
        try:
            return os.readlink(path)
        except (OSError, ValueError):
            return None

    # -- system-wide files -------------------------------------------------

    def list_pids(self) -> List[int]:
        """Return the numeric PID entries of the procfs root, sorted."""

        try:
            entries = os.listdir(self.proc_root)
        except OSError as exc:
            raise ProcfsError(
                f"cannot read procfs root {self.proc_root!r}: {exc}"
            ) from exc
        pids: List[int] = []
        for name in entries:
            if not (name.isascii() and name.isdigit()):
                continue
            pid = int(name)
            if pid > 0:
                pids.append(pid)
        pids.sort()
        return pids

    def read_summary(self) -> SystemSummary:
        summary = SystemSummary()

        load_text = self._read_text(self._path("loadavg"))
        if load_text is not None:
            summary.load1, summary.load5, summary.load15 = parse_loadavg(load_text)

        uptime_text = self._read_text(self._path("uptime"))
        if uptime_text is not None:
            summary.uptime_s = parse_uptime(uptime_text)

        mem_text = self._read_text(self._path("meminfo"))
        if mem_text is not None:
            meminfo = parse_meminfo(mem_text)
            (
                summary.mem_total_kb,
                summary.mem_available_kb,
                summary.mem_used_kb,
                summary.mem_used_percent,
            ) = calculate_memory(meminfo)
        return summary

    # -- per-process files -------------------------------------------------

    def read_stat(self, pid: int) -> Optional[ProcessStat]:
        text = self._read_text(self._path(str(pid), "stat"))
        if text is None:
            return None
        try:
            return parse_stat(text)
        except StatParseError:
            return None

    def read_status(self, pid: int) -> Dict[str, str]:
        text = self._read_text(self._path(str(pid), "status"))
        if text is None:
            return {}
        return parse_status(text)

    def read_cmdline(self, pid: int) -> Tuple[str, ...]:
        raw = self._read_bytes(self._path(str(pid), "cmdline"))
        if not raw:
            return ()
        parts = raw.split(b"\0")
        if parts and parts[-1] == b"":
            parts.pop()
        return tuple(part.decode("utf-8", "replace") for part in parts)

    def read_exe(self, pid: int) -> Optional[str]:
        return self._readlink(self._path(str(pid), "exe"))

    def read_cwd(self, pid: int) -> Optional[str]:
        return self._readlink(self._path(str(pid), "cwd"))

    def read_fds(self, pid: int) -> Tuple[Tuple[FdInfo, ...], Optional[str]]:
        """Return ``(fds, error)`` for ``/proc/<pid>/fd``."""

        fd_dir = self._path(str(pid), "fd")
        try:
            names = os.listdir(fd_dir)
        except PermissionError:
            return (), "permission denied"
        except OSError:
            return (), "unavailable"
        entries: List[FdInfo] = []
        for name in names:
            if not name.isdigit():
                continue
            try:
                target = os.readlink(os.path.join(fd_dir, name))
            except OSError:
                target = "<unreadable>"
            entries.append(FdInfo(fd=int(name), target=target))
        entries.sort(key=lambda item: item.fd)
        return tuple(entries), None

    def read_io(self, pid: int) -> Dict[str, int]:
        text = self._read_text(self._path(str(pid), "io"))
        if text is None:
            return {}
        return parse_io(text)

    def resolve_user(self, uid: Optional[int]) -> str:
        if uid is None:
            return "?"
        if self._user_resolver is not None:
            try:
                return self._user_resolver(uid)
            except (KeyError, OverflowError, OSError, ValueError):
                return str(uid)
        cached = self._user_cache.get(uid)
        if cached is not None:
            return cached
        try:
            name = pwd.getpwuid(uid).pw_name
        except (KeyError, OverflowError, OSError):
            name = str(uid)
        self._user_cache[uid] = name
        return name

    def read_process(self, pid: int, mem_total_kb: int = 0) -> Optional[ProcessInfo]:
        """Build a :class:`ProcessInfo` for one PID, or ``None`` if it is gone."""

        stat = self.read_stat(pid)
        if stat is None:
            return None
        status = self.read_status(pid)
        uid = status_first_int(status, "Uid")

        comm = stat.comm
        if not comm:
            comm = status.get("Name", "") or "?"

        threads = status_first_int(status, "Threads")
        if threads is None or threads < 0:
            threads = stat.num_threads

        rss_kb = status_first_int(status, "VmRSS")
        if rss_kb is None or rss_kb < 0:
            rss_kb = stat.rss_pages * self.page_size // 1024

        vsize_kb = status_first_int(status, "VmSize")
        if vsize_kb is None or vsize_kb < 0:
            vsize_kb = stat.vsize_bytes // 1024

        rss_kb = max(0, rss_kb)
        vsize_kb = max(0, vsize_kb)
        mem_percent = (rss_kb / mem_total_kb * 100.0) if mem_total_kb > 0 else 0.0

        return ProcessInfo(
            pid=stat.pid,
            ppid=stat.ppid,
            comm=comm,
            state=stat.state,
            uid=uid,
            user=self.resolve_user(uid),
            threads=threads,
            rss_kb=rss_kb,
            vsize_kb=vsize_kb,
            cpu_percent=0.0,
            mem_percent=mem_percent,
            cmdline=self.read_cmdline(pid),
            exe=self.read_exe(pid),
            cwd=self.read_cwd(pid),
            starttime=stat.starttime,
            utime_ticks=stat.utime_ticks,
            stime_ticks=stat.stime_ticks,
            nice=stat.nice,
        )

    def read_details(self, pid: int) -> Optional[ProcessDetails]:
        """Read everything shown in the detail pane, or ``None`` if gone."""

        stat = self.read_stat(pid)
        if stat is None:
            return None
        status = self.read_status(pid)
        fds, fds_error = self.read_fds(pid)
        return ProcessDetails(
            pid=pid,
            starttime=stat.starttime,
            stat=stat,
            status=status,
            exe=self.read_exe(pid),
            cwd=self.read_cwd(pid),
            cmdline=self.read_cmdline(pid),
            fds=fds,
            fds_error=fds_error,
            io=self.read_io(pid),
        )

    def collect(self) -> Snapshot:
        """Collect a system summary and all readable processes."""

        summary = self.read_summary()
        pids = self.list_pids()
        processes: List[ProcessInfo] = []
        for pid in pids:
            info = self.read_process(pid, summary.mem_total_kb)
            if info is not None:
                processes.append(info)
        summary.process_count = len(processes)
        summary.thread_count = sum(max(0, proc.threads) for proc in processes)
        return Snapshot(
            wall_time=time.time(),
            summary=summary,
            processes=processes,
        )


def _is_live_proc_root(proc_root: str) -> bool:
    try:
        return os.path.realpath(proc_root) == os.path.realpath("/proc")
    except OSError:
        return False


def _live_proc_starttime(pid: int) -> Optional[int]:
    """Start time of ``pid`` in the real ``/proc``, or ``None``."""

    stat = ProcfsCollector("/proc").read_stat(pid)
    return None if stat is None else stat.starttime


def send_signal(
    proc_root: str,
    pid: int,
    expected_starttime: Optional[int],
    sig: int,
    kill: Optional[Callable[[int, int], None]] = None,
    self_pid: Optional[int] = None,
    verify_live: bool = True,
) -> Tuple[bool, str]:
    """Safely signal a process after re-validating its identity.

    The start time from ``/proc/<pid>/stat`` is compared with the snapshot's
    start time so a recycled PID is never signalled.  PID 1 and procmon's own
    process are always refused.  When ``proc_root`` is not the live ``/proc``
    (a test fixture or alternate mount), the PID and start time must also
    match the live process table, so fixture data can never signal an
    unrelated real process.  Returns ``(ok, message)``.
    """

    if pid <= 1:
        return False, f"Refusing to signal PID {pid}."
    own = os.getpid() if self_pid is None else self_pid
    if pid == own:
        return False, "Refusing to signal procmon itself."

    killer = kill if kill is not None else os.kill
    collector = ProcfsCollector(proc_root)
    stat = collector.read_stat(pid)
    if stat is None:
        return False, f"Process {pid} no longer exists."
    if expected_starttime is not None and stat.starttime != expected_starttime:
        return False, f"PID {pid} was reused by another process; refusing to signal."
    if verify_live and not _is_live_proc_root(proc_root):
        live_start = _live_proc_starttime(pid)
        if live_start is None:
            return False, (
                f"Process {pid} is not in the live process table; refusing to signal."
            )
        if live_start != stat.starttime:
            return False, (
                f"PID {pid} does not match the live process table; refusing to signal."
            )
    try:
        sig_name = signal.Signals(sig).name
    except ValueError:
        sig_name = str(sig)
    try:
        killer(pid, sig)
    except ProcessLookupError:
        return False, f"Process {pid} already exited."
    except PermissionError:
        return False, f"Permission denied signalling PID {pid}."
    except OSError as exc:
        return False, f"Could not signal PID {pid}: {exc.strerror or exc}"
    return True, f"Sent {sig_name} to PID {pid}."
