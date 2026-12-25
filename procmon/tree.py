"""Process tree construction and the shared display-row builder."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from .model import DisplayRow, ProcessInfo
from .ordering import (
    filter_processes,
    sort_key_function,
    sort_processes,
    with_ancestors,
)


def _connectors(unicode: bool) -> Dict[str, str]:
    if unicode:
        return {
            "mid": "\u251c\u2500 ",  # "├─ "
            "last": "\u2514\u2500 ",  # "└─ "
            "vertical": "\u2502  ",  # "│  "
            "space": "   ",
        }
    return {"mid": "|- ", "last": "`- ", "vertical": "|  ", "space": "   "}


def flatten_tree(
    processes: Sequence[ProcessInfo],
    sort_key: str = "pid",
    unicode: bool = True,
) -> List[DisplayRow]:
    """Flatten a process forest into indented display rows.

    * Children are taken from ``ppid`` and sorted with the same key as roots.
    * Processes whose parent is missing (orphans) become roots.
    * Self-parented processes become roots.
    * Cycles are broken deterministically: after all real roots are emitted,
      each still-unvisited component starts at its lowest PID.  Every input
      process appears exactly once.
    * The traversal is iterative, so arbitrarily deep chains cannot hit
      Python's recursion limit.
    """

    key_func = sort_key_function(sort_key)
    glyphs = _connectors(unicode)

    by_pid: Dict[int, ProcessInfo] = {}
    for proc in processes:
        if proc.pid not in by_pid:
            by_pid[proc.pid] = proc

    children: Dict[int, List[ProcessInfo]] = {}
    roots: List[ProcessInfo] = []
    for proc in by_pid.values():
        parent = by_pid.get(proc.ppid)
        if parent is not None and parent.pid != proc.pid:
            children.setdefault(parent.pid, []).append(proc)
        else:
            roots.append(proc)

    for kids in children.values():
        kids.sort(key=key_func)
    roots.sort(key=key_func)

    rows: List[DisplayRow] = []
    visited = set()

    def walk(root_nodes: Sequence[ProcessInfo]) -> None:
        # Stack items: (process, depth, is_last_sibling, base_indent)
        stack = [
            (node, 0, True, "") for node in reversed(list(root_nodes))
        ]
        while stack:
            proc, depth, is_last, base = stack.pop()
            if proc.pid in visited:
                continue
            visited.add(proc.pid)
            if depth == 0:
                prefix = ""
                child_base = ""
            else:
                prefix = base + (glyphs["last"] if is_last else glyphs["mid"])
                child_base = base + (
                    glyphs["space"] if is_last else glyphs["vertical"]
                )
            rows.append(DisplayRow(process=proc, prefix=prefix, depth=depth))
            kids = children.get(proc.pid, [])
            for index in range(len(kids) - 1, -1, -1):
                kid = kids[index]
                if kid.pid in visited:
                    continue
                stack.append((kid, depth + 1, index == len(kids) - 1, child_base))

    walk(roots)

    # Anything left belongs to a cycle (or hangs off one): start at lowest PID.
    remaining = sorted(
        (proc for proc in by_pid.values() if proc.pid not in visited),
        key=lambda proc: proc.pid,
    )
    for candidate in remaining:
        if candidate.pid not in visited:
            walk([candidate])

    return rows


def build_display_rows(
    processes: Sequence[ProcessInfo],
    sort_key: str = "cpu",
    tree: bool = False,
    query: str = "",
    pid_filter: Optional[int] = None,
    unicode: bool = True,
) -> List[DisplayRow]:
    """Filter, sort and (optionally) tree-flatten processes for display.

    This is the single selection pipeline used by both ``--once`` and the TUI.
    In tree mode, ancestors of matching processes are kept so matches stay
    reachable from a root.
    """

    # Validate the sort key even when the result is empty.
    sort_key_function(sort_key)
    matches = filter_processes(processes, query=query, pid_filter=pid_filter)
    if tree:
        visible = with_ancestors(processes, matches)
        return flatten_tree(visible, sort_key=sort_key, unicode=unicode)
    return [
        DisplayRow(process=proc, prefix="", depth=0)
        for proc in sort_processes(matches, sort_key=sort_key)
    ]
