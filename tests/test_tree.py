"""Tests for tree building and the shared display-row pipeline."""

from __future__ import annotations

import unittest

from procmon.tree import build_display_rows, flatten_tree
from tests.helpers import make_process


def _rows_summary(rows):
    return [(row.process.pid, row.depth, row.prefix) for row in rows]


class FlattenTreeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.procs = [
            make_process(4, ppid=2, comm="bash", rss_kb=30, cpu_percent=20.0),
            make_process(8, ppid=4, comm="python", rss_kb=80, cpu_percent=90.0),
            make_process(1, ppid=0, comm="init", rss_kb=100, cpu_percent=1.0),
            make_process(3, ppid=1, comm="cron", rss_kb=10, cpu_percent=2.0),
            make_process(5, ppid=3, comm="cron-child", rss_kb=5, cpu_percent=0.0),
            make_process(2, ppid=1, comm="sshd", rss_kb=50, cpu_percent=5.0),
            make_process(7, ppid=0, comm="kthreadd", rss_kb=500, cpu_percent=0.0),
        ]

    def test_unicode_tree_structure_and_prefixes(self) -> None:
        rows = flatten_tree(self.procs, sort_key="pid", unicode=True)
        expected = [
            (1, 0, ""),
            (2, 1, "\u251c\u2500 "),  # ├─
            (4, 2, "\u2502  \u2514\u2500 "),  # │  └─
            (8, 3, "\u2502     \u2514\u2500 "),  # │     └─
            (3, 1, "\u2514\u2500 "),  # └─
            (5, 2, "   \u2514\u2500 "),  #    └─
            (7, 0, ""),
        ]
        self.assertEqual(_rows_summary(rows), expected)

    def test_ascii_tree_prefixes(self) -> None:
        rows = flatten_tree(self.procs, sort_key="pid", unicode=False)
        expected = [
            (1, 0, ""),
            (2, 1, "|- "),
            (4, 2, "|  `- "),
            (8, 3, "|     `- "),
            (3, 1, "`- "),
            (5, 2, "   `- "),
            (7, 0, ""),
        ]
        self.assertEqual(_rows_summary(rows), expected)

    def test_siblings_and_roots_sorted_by_memory(self) -> None:
        # Roots: 7 (500) before 1 (100). Children of 1: 2 (50) before 3 (10).
        # Only child 4 (30) of 2; only child 8 (80) of 4; only child 5 of 3.
        rows = flatten_tree(self.procs, sort_key="mem", unicode=True)
        self.assertEqual([r.process.pid for r in rows], [7, 1, 2, 4, 8, 3, 5])
        by_pid = {r.process.pid: r for r in rows}
        self.assertEqual(by_pid[7].prefix, "")
        self.assertEqual(by_pid[1].prefix, "")
        self.assertTrue(by_pid[2].prefix.startswith("\u251c\u2500"))
        self.assertTrue(by_pid[3].prefix.startswith("\u2514\u2500"))

    def test_sibling_order_cpu_and_name(self) -> None:
        procs = [
            make_process(1, ppid=0, comm="root"),
            make_process(10, ppid=1, comm="zeta", cpu_percent=5.0),
            make_process(11, ppid=1, comm="Alpha", cpu_percent=50.0),
            make_process(12, ppid=1, comm="alpha", cpu_percent=50.0),
        ]
        cpu_rows = flatten_tree(procs, "cpu")
        self.assertEqual(
            [r.process.pid for r in cpu_rows],
            [1, 11, 12, 10],  # CPU desc, PID tiebreak
        )
        name_rows = flatten_tree(procs, "name")
        self.assertEqual(
            [r.process.pid for r in name_rows],
            [1, 11, 12, 10],  # case-insensitive name, PID tiebreak
        )
        for row in cpu_rows[1:]:
            self.assertEqual(row.depth, 1)

    def test_orphans_become_roots(self) -> None:
        procs = [
            make_process(5, ppid=999, comm="orphan"),
            make_process(1, ppid=0, comm="init"),
            make_process(6, ppid=5, comm="orphan-child"),
        ]
        rows = flatten_tree(procs, "pid")
        self.assertEqual(
            _rows_summary(rows),
            [(1, 0, ""), (5, 0, ""), (6, 1, "\u2514\u2500 ")],
        )

    def test_self_parent_is_a_root(self) -> None:
        procs = [
            make_process(10, ppid=10, comm="selfie"),
            make_process(11, ppid=10, comm="child"),
        ]
        rows = flatten_tree(procs, "pid")
        self.assertEqual(
            _rows_summary(rows),
            [(10, 0, ""), (11, 1, "\u2514\u2500 ")],
        )

    def test_two_node_cycle_breaks_at_lowest_pid(self) -> None:
        procs = [
            make_process(21, ppid=20, comm="b", cpu_percent=99.0),
            make_process(20, ppid=21, comm="a", cpu_percent=1.0),
        ]
        rows = flatten_tree(procs, "cpu")
        self.assertEqual(
            _rows_summary(rows),
            [(20, 0, ""), (21, 1, "\u2514\u2500 ")],
        )

    def test_three_node_cycle_with_branch_is_complete_and_unique(self) -> None:
        procs = [
            make_process(30, ppid=32, comm="a"),
            make_process(31, ppid=30, comm="b"),
            make_process(32, ppid=31, comm="c"),
            make_process(33, ppid=31, comm="c-child"),
        ]
        rows = flatten_tree(procs, "pid")
        pids = [r.process.pid for r in rows]
        self.assertEqual(len(pids), len(set(pids)))
        self.assertEqual(set(pids), {30, 31, 32, 33})
        self.assertEqual(pids[0], 30)
        self.assertEqual(rows[0].prefix, "")
        self.assertEqual(rows[0].depth, 0)
        by_pid = {r.process.pid: r for r in rows}
        self.assertEqual(by_pid[31].depth, 1)
        self.assertEqual(by_pid[32].depth, 2)
        self.assertEqual(by_pid[33].depth, 2)
        self.assertIn("`- ", by_pid[33].prefix.replace("\u2514\u2500 ", "`- "))

    def test_cycle_plus_real_root_and_tail(self) -> None:
        procs = [
            make_process(1, ppid=0, comm="init"),
            make_process(2, ppid=1, comm="child"),
            make_process(50, ppid=51, comm="cycle-a"),
            make_process(51, ppid=50, comm="cycle-b"),
            make_process(40, ppid=50, comm="tail-of-cycle"),
        ]
        rows = flatten_tree(procs, "pid")
        pids = [r.process.pid for r in rows]
        self.assertEqual(len(pids), 5)
        self.assertEqual(set(pids), {1, 2, 40, 50, 51})
        # The real root's subtree comes first.
        self.assertEqual(pids[:2], [1, 2])
        # Cycle nodes and their tail are all present without duplicates.
        self.assertEqual(pids.count(50), 1)
        self.assertEqual(pids.count(51), 1)
        self.assertEqual(pids.count(40), 1)

    def test_duplicate_pids_are_deduplicated(self) -> None:
        procs = [
            make_process(1, ppid=0, comm="first"),
            make_process(1, ppid=0, comm="second"),
        ]
        rows = flatten_tree(procs)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].process.comm, "first")

    def test_empty_input(self) -> None:
        self.assertEqual(flatten_tree([]), [])

    def test_deep_chain_beyond_recursion_limit(self) -> None:
        depth = 1200
        procs = [make_process(1, ppid=0, comm="root")]
        for pid in range(2, depth + 1):
            procs.append(make_process(pid, ppid=pid - 1, comm=f"p{pid}"))
        rows = flatten_tree(procs, "pid")
        self.assertEqual(len(rows), depth)
        self.assertEqual(rows[0].process.pid, 1)
        self.assertEqual(rows[-1].process.pid, depth)
        self.assertEqual(rows[-1].depth, depth - 1)
        self.assertTrue(rows[-1].prefix.endswith("\u2514\u2500 "))


class BuildDisplayRowsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.procs = [
            make_process(1, ppid=0, comm="init", user="root", rss_kb=100, cpu_percent=1.0),
            make_process(
                2,
                ppid=1,
                comm="sshd",
                user="root",
                rss_kb=50,
                cpu_percent=5.0,
                cmdline=("/usr/sbin/sshd", "-D"),
            ),
            make_process(
                4,
                ppid=2,
                comm="bash",
                user="alice",
                rss_kb=30,
                cpu_percent=20.0,
                cmdline=("/usr/bin/bash",),
            ),
            make_process(8, ppid=4, comm="python", user="alice", rss_kb=80, cpu_percent=90.0),
            make_process(3, ppid=1, comm="cron", user="root", rss_kb=10, cpu_percent=2.0),
            make_process(5, ppid=3, comm="cron-job", user="alice", rss_kb=5, cpu_percent=0.0),
        ]

    def test_flat_view_sorts_all_matches(self) -> None:
        rows = build_display_rows(self.procs, sort_key="cpu")
        self.assertEqual([r.process.pid for r in rows], [8, 4, 2, 3, 1, 5])
        self.assertTrue(all(r.prefix == "" and r.depth == 0 for r in rows))

    def test_flat_view_filter(self) -> None:
        rows = build_display_rows(self.procs, sort_key="pid", query="alice")
        self.assertEqual([r.process.pid for r in rows], [4, 5, 8])

    def test_flat_view_pid_filter(self) -> None:
        rows = build_display_rows(self.procs, sort_key="cpu", pid_filter=2)
        self.assertEqual([r.process.pid for r in rows], [2])
        self.assertEqual(build_display_rows(self.procs, pid_filter=999), [])

    def test_tree_view_all_processes(self) -> None:
        rows = build_display_rows(self.procs, sort_key="pid", tree=True)
        self.assertEqual([r.process.pid for r in rows], [1, 2, 4, 8, 3, 5])
        self.assertEqual([r.depth for r in rows], [0, 1, 2, 3, 1, 2])

    def test_tree_view_filter_keeps_ancestors(self) -> None:
        rows = build_display_rows(self.procs, sort_key="pid", tree=True, query="python")
        self.assertEqual([r.process.pid for r in rows], [1, 2, 4, 8])
        self.assertEqual([r.depth for r in rows], [0, 1, 2, 3])
        rows = build_display_rows(self.procs, sort_key="pid", tree=True, query="alice")
        # Matches 4, 8, 5; ancestors 1, 2, 3 are included to keep the hierarchy.
        self.assertEqual([r.process.pid for r in rows], [1, 2, 4, 8, 3, 5])

    def test_tree_view_pid_filter_keeps_ancestors(self) -> None:
        rows = build_display_rows(self.procs, sort_key="pid", tree=True, pid_filter=8)
        self.assertEqual([r.process.pid for r in rows], [1, 2, 4, 8])

    def test_tree_view_no_matches_is_empty(self) -> None:
        self.assertEqual(
            build_display_rows(self.procs, tree=True, query="zzz-not-here"), []
        )

    def test_ascii_flag_changes_tree_glyphs(self) -> None:
        rows = build_display_rows(self.procs, sort_key="pid", tree=True, unicode=False)
        prefixes = [r.prefix for r in rows]
        self.assertIn("|- ", prefixes)
        self.assertIn("`- ", prefixes)
        for prefix in prefixes:
            self.assertTrue(all(ord(ch) < 128 for ch in prefix))

    def test_invalid_sort_key_raises_even_when_empty(self) -> None:
        with self.assertRaises(ValueError):
            build_display_rows([], sort_key="nope")
        with self.assertRaises(ValueError):
            build_display_rows(self.procs, sort_key="nope", tree=True)


if __name__ == "__main__":
    unittest.main()
