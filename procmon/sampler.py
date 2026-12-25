"""CPU% sampling based on deltas between two procfs snapshots."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Callable, Dict, Optional, Tuple

from .model import ProcessInfo, Snapshot
from .procfs import ProcfsCollector, default_clk_tck


class Sampler:
    """Turn successive procfs snapshots into CPU percentages.

    Each process is identified by ``(pid, starttime)`` where ``starttime`` is
    field 22 of ``/proc/<pid>/stat``.  If a PID is recycled for a different
    process its start time changes, so stale counters are never subtracted
    from the new process: it simply starts with CPU 0.0 again.

    ``cpu_percent`` is normalised like ``top``: 100.0 means one logical CPU
    fully utilized, so a process using four cores shows 400.0.
    """

    def __init__(
        self,
        proc_root: str = "/proc",
        clk_tck: Optional[int] = None,
        collector: Optional[ProcfsCollector] = None,
        clock: Optional[Callable[[], float]] = None,
        wall_clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.collector = collector if collector is not None else ProcfsCollector(proc_root)
        if clk_tck is None:
            clk_tck = getattr(self.collector, "clk_tck", None) or default_clk_tck()
        if clk_tck <= 0:
            raise ValueError("clk_tck must be positive")
        self.clk_tck = int(clk_tck)
        self._clock = clock if clock is not None else time.monotonic
        self._wall_clock = wall_clock if wall_clock is not None else time.time
        # pid -> (starttime, total_ticks, monotonic_time)
        self._previous: Dict[int, Tuple[int, int, float]] = {}

    def reset(self) -> None:
        """Forget the baseline, e.g. after the view was paused for a while."""

        self._previous.clear()

    def sample(self) -> Snapshot:
        """Collect a new snapshot and compute CPU% from the previous one."""

        now = self._clock()
        snapshot = self.collector.collect()
        previous = self._previous
        current: Dict[int, Tuple[int, int, float]] = {}
        processes = []

        for proc in snapshot.processes:
            cpu_percent = self._compute_cpu(proc, now, previous)
            current[proc.pid] = (proc.starttime, proc.total_ticks, now)
            processes.append(replace(proc, cpu_percent=cpu_percent))

        self._previous = current
        return Snapshot(
            wall_time=self._wall_clock(),
            summary=snapshot.summary,
            processes=processes,
        )

    def _compute_cpu(
        self,
        proc: ProcessInfo,
        now: float,
        previous: Dict[int, Tuple[int, int, float]],
    ) -> float:
        old = previous.get(proc.pid)
        if old is None:
            return 0.0
        old_starttime, old_ticks, old_time = old
        if old_starttime != proc.starttime:
            # PID reuse: the old counters belong to a different process.
            return 0.0
        elapsed = now - old_time
        if elapsed <= 0.0:
            return 0.0
        delta_ticks = proc.total_ticks - old_ticks
        if delta_ticks <= 0:
            return 0.0
        cpu = (delta_ticks / self.clk_tck) / elapsed * 100.0
        if cpu < 0.0 or cpu != cpu:  # defensive against NaN / weird clocks
            return 0.0
        return cpu
