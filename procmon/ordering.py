"""Sorting and filtering helpers for process lists."""

from __future__ import annotations

from typing import Callable, Iterable, List, Optional, Sequence, Tuple

from .model import ProcessInfo

SORT_KEYS: Tuple[str, ...] = ("cpu", "mem", "pid", "name")


def _finite(value: float) -> float:
    if value != value or value in (float("inf"), float("-inf")):
        return 0.0
    return float(value)


def sort_key_function(sort_key: str) -> Callable[[ProcessInfo], Tuple]:
    """Return the deterministic sort key for a named sort mode.

    Ties are always broken by PID ascending, so repeated snapshots with equal
    values keep a stable order.  CPU and memory sort descending (biggest
    first); PID and name sort ascending.
    """

    if sort_key == "cpu":
        return lambda proc: (-_finite(proc.cpu_percent), proc.pid)
    if sort_key == "mem":
        return lambda proc: (-_finite(proc.rss_kb), proc.pid)
    if sort_key == "pid":
        return lambda proc: (proc.pid,)
    if sort_key == "name":
        return lambda proc: (proc.comm.casefold(), proc.pid)
    raise ValueError(f"unknown sort key: {sort_key!r}")


def sort_processes(
    processes: Iterable[ProcessInfo], sort_key: str = "cpu"
) -> List[ProcessInfo]:
    """Return a new list sorted according to ``sort_key``."""

    key = sort_key_function(sort_key)
    return sorted(processes, key=key)


def process_matches(proc: ProcessInfo, query: str) -> bool:
    """Case-insensitive substring match against pid, name, user, cmdline."""

    needle = query.strip().casefold()
    if not needle:
        return True
    if needle in str(proc.pid):
        return True
    if needle in proc.comm.casefold():
        return True
    if needle in proc.user.casefold():
        return True
    if needle in " ".join(proc.cmdline).casefold():
        return True
    return False


def filter_processes(
    processes: Sequence[ProcessInfo],
    query: str = "",
    pid_filter: Optional[int] = None,
) -> List[ProcessInfo]:
    """Return processes matching an optional PID and text query."""

    result: List[ProcessInfo] = []
    for proc in processes:
        if pid_filter is not None and proc.pid != pid_filter:
            continue
        if process_matches(proc, query):
            result.append(proc)
    return result


def with_ancestors(
    processes: Sequence[ProcessInfo], matches: Sequence[ProcessInfo]
) -> List[ProcessInfo]:
    """Keep matches plus all of their present ancestors, cycle-safely.

    Used in tree view so a deeply nested match remains reachable from its
    root.  The relative order of ``processes`` is preserved.
    """

    if not matches:
        return []
    by_pid = {proc.pid: proc for proc in processes}
    keep = {proc.pid for proc in matches}
    stack = list(matches)
    while stack:
        proc = stack.pop()
        parent = by_pid.get(proc.ppid)
        if parent is None or parent.pid == proc.pid or parent.pid in keep:
            continue
        keep.add(parent.pid)
        stack.append(parent)
    return [proc for proc in processes if proc.pid in keep]
