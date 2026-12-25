"""Tests for sorting, filtering and ancestor expansion."""

from __future__ import annotations

import unittest

from procmon.ordering import (
    SORT_KEYS,
    filter_processes,
    process_matches,
    sort_key_function,
    sort_processes,
    with_ancestors,
)
from tests.helpers import make_process


class SortingTests(unittest.TestCase):
    def test_sort_keys_tuple(self) -> None:
        self.assertEqual(SORT_KEYS, ("cpu", "mem", "pid", "name"))

    def test_sort_by_cpu_descending_with_pid_tiebreak(self) -> None:
        procs = [
            make_process(30, cpu_percent=50.0),
            make_process(10, cpu_percent=50.0),
            make_process(20, cpu_percent=90.0),
            make_process(40, cpu_percent=0.0),
            make_process(50, cpu_percent=12.5),
        ]
        original = list(procs)
        result = sort_processes(procs, "cpu")
        self.assertEqual([p.pid for p in result], [20, 10, 30, 50, 40])
        self.assertEqual(procs, original, "input list must not be mutated")

    def test_sort_by_memory_descending_with_pid_tiebreak(self) -> None:
        procs = [
            make_process(5, rss_kb=100),
            make_process(6, rss_kb=300),
            make_process(2, rss_kb=300),
            make_process(9, rss_kb=50),
        ]
        self.assertEqual([p.pid for p in sort_processes(procs, "mem")], [2, 6, 5, 9])

    def test_sort_by_pid_ascending(self) -> None:
        procs = [make_process(300), make_process(1), make_process(42), make_process(7)]
        self.assertEqual([p.pid for p in sort_processes(procs, "pid")], [1, 7, 42, 300])

    def test_sort_by_name_case_insensitive_with_pid_tiebreak(self) -> None:
        procs = [
            make_process(5, comm="Zsh"),
            make_process(9, comm="bash"),
            make_process(2, comm="Bash"),
            make_process(1, comm="bash"),
            make_process(3, comm="Apache"),
        ]
        expected = [3, 1, 2, 9, 5]
        self.assertEqual([p.pid for p in sort_processes(procs, "name")], expected)
        # Already-sorted input stays stable.
        by_pid = {p.pid: p for p in procs}
        ordered = [by_pid[pid] for pid in expected]
        self.assertEqual([p.pid for p in sort_processes(ordered, "name")], expected)

    def test_nan_and_infinite_cpu_sort_last_as_zero(self) -> None:
        procs = [
            make_process(1, cpu_percent=float("nan")),
            make_process(2, cpu_percent=float("inf")),
            make_process(3, cpu_percent=5.0),
            make_process(4, cpu_percent=20.0),
        ]
        self.assertEqual([p.pid for p in sort_processes(procs, "cpu")], [4, 3, 1, 2])

    def test_unknown_sort_key_raises(self) -> None:
        with self.assertRaises(ValueError):
            sort_key_function("bogus")
        with self.assertRaises(ValueError):
            sort_processes([make_process(1)], "bogus")

    def test_fractional_cpu_sort(self) -> None:
        procs = [
            make_process(1, cpu_percent=12.34),
            make_process(2, cpu_percent=12.35),
            make_process(3, cpu_percent=300.0),
        ]
        self.assertEqual([p.pid for p in sort_processes(procs, "cpu")], [3, 2, 1])


class FilteringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.procs = [
            make_process(
                1234,
                comm="WebServer",
                user="alice",
                cmdline=("/usr/bin/python3", "-m", "app.py"),
            ),
            make_process(
                5678,
                comm="worker",
                user="bob",
                cmdline=("sleep", "100"),
            ),
            make_process(999, comm="root-thing", user="root", cmdline=()),
        ]

    def pids(self, query: str, pid_filter=None):
        return [p.pid for p in filter_processes(self.procs, query, pid_filter)]

    def test_matches_pid_name_user_and_cmdline_case_insensitively(self) -> None:
        self.assertEqual(self.pids("1234"), [1234])
        self.assertEqual(self.pids("webserver"), [1234])
        self.assertEqual(self.pids("ALICE"), [1234])
        self.assertEqual(self.pids("app.py"), [1234])
        self.assertEqual(self.pids("SLEEP 100"), [5678])
        self.assertEqual(self.pids("bob"), [5678])
        self.assertEqual(self.pids("root"), [999])
        self.assertEqual(self.pids("no-such-thing"), [])

    def test_pid_substring_can_match_multiple(self) -> None:
        procs = [make_process(101), make_process(210), make_process(311), make_process(555)]
        self.assertEqual([p.pid for p in filter_processes(procs, "1")], [101, 210, 311])

    def test_empty_and_whitespace_query_returns_all_in_order(self) -> None:
        self.assertEqual(self.pids(""), [1234, 5678, 999])
        self.assertEqual(self.pids("   \t "), [1234, 5678, 999])

    def test_pid_filter_combines_with_text(self) -> None:
        self.assertEqual(self.pids("", pid_filter=5678), [5678])
        self.assertEqual(self.pids("alice", pid_filter=5678), [])
        self.assertEqual(self.pids("alice", pid_filter=1234), [1234])
        self.assertEqual(self.pids("", pid_filter=424242), [])

    def test_unicode_casefold(self) -> None:
        proc = make_process(1, comm="Stra\u00dfe", user="j\u00fcrgen", cmdline=("caf\u00e9",))
        self.assertTrue(process_matches(proc, "STRASSE"))
        self.assertTrue(process_matches(proc, "J\u00dcRGEN"))
        self.assertTrue(process_matches(proc, "CAF\u00c9"))
        self.assertFalse(process_matches(proc, "strase"))

    def test_command_line_join_allows_spaces_between_args(self) -> None:
        proc = make_process(1, cmdline=("echo", "hello", "world"))
        self.assertTrue(process_matches(proc, "hello world"))
        self.assertTrue(process_matches(proc, "echo hello"))
        self.assertFalse(process_matches(proc, "helloworld"))

    def test_missing_cmdline_falls_back_to_other_fields(self) -> None:
        proc = make_process(77, comm="[kworker/0:1]", user="root", cmdline=())
        self.assertTrue(process_matches(proc, "kworker"))
        self.assertTrue(process_matches(proc, "root"))
        self.assertTrue(process_matches(proc, "77"))


class AncestorExpansionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.procs = [
            make_process(4, ppid=3),
            make_process(1, ppid=0),
            make_process(2, ppid=1),
            make_process(6, ppid=99),  # orphan
            make_process(3, ppid=2),
            make_process(5, ppid=1),
            make_process(7, ppid=5),
        ]

    def test_keeps_matches_and_ancestors_in_input_order(self) -> None:
        matches = [p for p in self.procs if p.pid in (4,)]
        kept = with_ancestors(self.procs, matches)
        self.assertEqual([p.pid for p in kept], [4, 1, 2, 3])

    def test_multiple_matches_merge_ancestors(self) -> None:
        matches = [p for p in self.procs if p.pid in (4, 7)]
        kept = with_ancestors(self.procs, matches)
        self.assertEqual([p.pid for p in kept], [4, 1, 2, 3, 5, 7])

    def test_orphan_has_no_extra_ancestors(self) -> None:
        matches = [p for p in self.procs if p.pid == 6]
        self.assertEqual([p.pid for p in with_ancestors(self.procs, matches)], [6])

    def test_empty_matches_returns_empty(self) -> None:
        self.assertEqual(with_ancestors(self.procs, []), [])

    def test_cycles_are_safe(self) -> None:
        cycle = [
            make_process(10, ppid=12),
            make_process(11, ppid=10),
            make_process(12, ppid=11),
        ]
        kept = with_ancestors(cycle, [cycle[1]])
        self.assertEqual(sorted(p.pid for p in kept), [10, 11, 12])
        self.assertEqual(len(kept), 3)

        self_parent = [make_process(20, ppid=20)]
        self.assertEqual([p.pid for p in with_ancestors(self_parent, self_parent)], [20])

    def test_self_parent_cycle_with_child(self) -> None:
        procs = [
            make_process(20, ppid=20),
            make_process(21, ppid=20),
            make_process(22, ppid=21),
        ]
        kept = with_ancestors(procs, [procs[2]])
        self.assertEqual([p.pid for p in kept], [20, 21, 22])


if __name__ == "__main__":
    unittest.main()
