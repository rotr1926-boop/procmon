"""Data models shared by the procfs reader, sampler, formatters and TUI."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ProcessInfo:
    """A single process snapshot.

    ``cpu_percent`` and ``mem_percent`` are filled in by the sampler.  A CPU
    value of 100.0 means one fully busy logical CPU; a multithreaded process
    can therefore exceed 100.0.  ``rss_kb`` and ``vsize_kb`` are in KiB.
    """

    pid: int
    ppid: int
    comm: str
    state: str
    uid: Optional[int]
    user: str
    threads: int
    rss_kb: int
    vsize_kb: int
    cpu_percent: float = 0.0
    mem_percent: float = 0.0
    cmdline: Tuple[str, ...] = ()
    exe: Optional[str] = None
    cwd: Optional[str] = None
    starttime: int = 0
    utime_ticks: int = 0
    stime_ticks: int = 0
    nice: int = 0

    @property
    def total_ticks(self) -> int:
        """Total CPU time in clock ticks (user + system)."""

        return self.utime_ticks + self.stime_ticks


@dataclass
class SystemSummary:
    """System-wide counters read once per snapshot."""

    load1: float = 0.0
    load5: float = 0.0
    load15: float = 0.0
    uptime_s: float = 0.0
    mem_total_kb: int = 0
    mem_available_kb: int = 0
    mem_used_kb: int = 0
    mem_used_percent: float = 0.0
    process_count: int = 0
    thread_count: int = 0


@dataclass
class Snapshot:
    """One point-in-time view of the system."""

    wall_time: float
    summary: SystemSummary
    processes: List[ProcessInfo] = field(default_factory=list)


@dataclass(frozen=True)
class ProcessStat:
    """The parsed subset of ``/proc/<pid>/stat`` that procmon uses."""

    pid: int
    comm: str
    state: str
    ppid: int
    utime_ticks: int = 0
    stime_ticks: int = 0
    nice: int = 0
    num_threads: int = 0
    starttime: int = 0
    vsize_bytes: int = 0
    rss_pages: int = 0

    @property
    def total_ticks(self) -> int:
        return self.utime_ticks + self.stime_ticks


@dataclass(frozen=True)
class FdInfo:
    """One entry from ``/proc/<pid>/fd``."""

    fd: int
    target: str


@dataclass
class ProcessDetails:
    """Extra information shown in the detail pane for the selected process."""

    pid: int
    starttime: Optional[int] = None
    stat: Optional[ProcessStat] = None
    status: Dict[str, str] = field(default_factory=dict)
    exe: Optional[str] = None
    cwd: Optional[str] = None
    cmdline: Tuple[str, ...] = ()
    fds: Tuple[FdInfo, ...] = ()
    fds_error: Optional[str] = None
    io: Dict[str, int] = field(default_factory=dict)
    error: Optional[str] = None


@dataclass(frozen=True)
class DisplayRow:
    """A process ready to be rendered, optionally with a tree prefix."""

    process: ProcessInfo
    prefix: str = ""
    depth: int = 0
