"""Tests for CPU%/memory annotation in the sampler."""

from __future__ import annotations

import unittest

from procmon.sampler import Sampler
from tests.helpers import FakeProcfs


class SamplerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeProcfs()
        self.addCleanup(self.fake.cleanup)
        self.now = [1000.0]
        self.sampler = Sampler(
            self.fake.proc_root,
            clk_tck=100,
            clock=lambda: self.now[0],
            wall_clock=lambda: 1234567890.0,
        )

    def _by_pid(self, snapshot):
        return {proc.pid: proc for proc in snapshot.processes}

    def test_first_sample_has_zero_cpu_and_wall_time(self) -> None:
        self.fake.add_process(100, utime=500, stime=500)
        snapshot = self.sampler.sample()
        self.assertEqual(snapshot.wall_time, 1234567890.0)
        self.assertEqual(len(snapshot.processes), 1)
        self.assertEqual(snapshot.processes[0].cpu_percent, 0.0)

    def test_delta_cpu_math_against_fake_clock(self) -> None:
        self.fake.add_process(100, utime=10, stime=5)
        self.fake.add_process(101, utime=100, stime=100)
        first = self._by_pid(self.sampler.sample())
        self.assertEqual(first[100].cpu_percent, 0.0)
        self.assertEqual(first[101].cpu_percent, 0.0)

        self.now[0] = 1000.5
        self.fake.rewrite_stat(100, utime=40, stime=20)  # +45 ticks in 0.5 s
        second = self._by_pid(self.sampler.sample())
        self.assertAlmostEqual(second[100].cpu_percent, 90.0)
        self.assertEqual(second[101].cpu_percent, 0.0)

        self.now[0] = 1001.5
        self.fake.rewrite_stat(100, utime=60, stime=30)  # +30 ticks in 1.0 s
        third = self._by_pid(self.sampler.sample())
        self.assertAlmostEqual(third[100].cpu_percent, 30.0)

    def test_multithreaded_process_can_exceed_100_percent(self) -> None:
        self.fake.add_process(120, utime=0, stime=0)
        self.sampler.sample()
        self.now[0] = 1000.5
        self.fake.rewrite_stat(120, utime=100, stime=50)  # 150 ticks / 0.5 s
        snap = self.sampler.sample()
        self.assertAlmostEqual(snap.processes[0].cpu_percent, 300.0)

    def test_new_process_second_sample_starts_at_zero(self) -> None:
        self.fake.add_process(100, utime=0)
        self.sampler.sample()
        self.fake.add_process(102, utime=5000, stime=5000, starttime=500)
        self.now[0] = 1001.0
        snap = self._by_pid(self.sampler.sample())
        self.assertEqual(snap[102].cpu_percent, 0.0)
        self.now[0] = 1001.5
        self.fake.rewrite_stat(102, utime=5050, stime=5050)
        snap = self._by_pid(self.sampler.sample())
        self.assertAlmostEqual(snap[102].cpu_percent, 200.0)

    def test_disappeared_process_is_removed(self) -> None:
        self.fake.add_process(100, utime=0)
        self.fake.add_process(101, utime=0)
        self.assertEqual(set(self._by_pid(self.sampler.sample())), {100, 101})
        self.fake.remove_process(100)
        self.now[0] = 1001.0
        self.assertEqual(set(self._by_pid(self.sampler.sample())), {101})
        self.assertNotIn(100, self.sampler._previous)

    def test_pid_reuse_detected_via_starttime(self) -> None:
        self.fake.add_process(300, utime=10, stime=0, starttime=100)
        self.sampler.sample()

        # Same PID, new starttime, huge counters: must NOT be treated as a delta.
        self.now[0] = 1000.5
        self.fake.rewrite_stat(300, starttime=200, utime=9999, stime=0)
        reused = self.sampler.sample()
        self.assertEqual(reused.processes[0].cpu_percent, 0.0)

        # The new baseline is used for the following sample.
        self.now[0] = 1001.0
        self.fake.rewrite_stat(300, starttime=200, utime=10049, stime=0)
        after = self.sampler.sample()
        self.assertAlmostEqual(after.processes[0].cpu_percent, 100.0)

    def test_same_pid_with_same_starttime_is_normal(self) -> None:
        self.fake.add_process(301, utime=10, starttime=100)
        self.sampler.sample()
        self.now[0] = 1002.0
        self.fake.rewrite_stat(301, utime=60, starttime=100)
        snap = self.sampler.sample()
        self.assertAlmostEqual(snap.processes[0].cpu_percent, 25.0)

    def test_clock_not_advancing_or_backwards_yields_zero(self) -> None:
        self.fake.add_process(100, utime=0)
        self.sampler.sample()
        self.fake.rewrite_stat(100, utime=1000)
        self.now[0] = 1000.0  # equal
        self.assertEqual(self.sampler.sample().processes[0].cpu_percent, 0.0)
        self.fake.rewrite_stat(100, utime=2000)
        self.now[0] = 999.0  # backwards
        self.assertEqual(self.sampler.sample().processes[0].cpu_percent, 0.0)

    def test_decreasing_ticks_yield_zero(self) -> None:
        self.fake.add_process(100, utime=500, stime=500)
        self.sampler.sample()
        self.now[0] = 1001.0
        self.fake.rewrite_stat(100, utime=100, stime=100)
        self.assertEqual(self.sampler.sample().processes[0].cpu_percent, 0.0)

    def test_reset_forgets_baseline(self) -> None:
        self.fake.add_process(100, utime=10)
        self.sampler.sample()
        self.now[0] = 1001.0
        self.fake.rewrite_stat(100, utime=110)
        self.sampler.reset()
        self.assertEqual(self.sampler.sample().processes[0].cpu_percent, 0.0)
        self.now[0] = 1002.0
        self.fake.rewrite_stat(100, utime=210)
        self.assertAlmostEqual(self.sampler.sample().processes[0].cpu_percent, 100.0)

    def test_memory_percent_and_summary_are_preserved(self) -> None:
        # 1 GiB used of 4 GiB = 25%; process RSS 2048 KiB of 4 GiB.
        self.fake.add_process(100, rss_kb=2048)
        snapshot = self.sampler.sample()
        summary = snapshot.summary
        self.assertEqual(summary.mem_total_kb, 4 * 1024 * 1024)
        self.assertEqual(summary.mem_used_kb, 1024 * 1024)
        self.assertAlmostEqual(summary.mem_used_percent, 25.0)
        self.assertEqual(summary.process_count, 1)
        self.assertAlmostEqual(
            snapshot.processes[0].mem_percent, 2048 / (4 * 1024 * 1024) * 100.0
        )

    def test_invalid_clk_tck_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Sampler(self.fake.proc_root, clk_tck=0)
        with self.assertRaises(ValueError):
            Sampler(self.fake.proc_root, clk_tck=-10)

    def test_default_collector_and_clk_tck(self) -> None:
        self.fake.add_process(100, utime=0)
        sampler = Sampler(self.fake.proc_root, clk_tck=100)
        self.assertEqual(sampler.clk_tck, 100)
        self.assertEqual(sampler.collector.proc_root, self.fake.proc_root)
        self.assertEqual(sampler.sample().summary.process_count, 1)

    def test_fractional_seconds_and_large_counters(self) -> None:
        self.fake.add_process(100, utime=10**9, stime=10**9)
        self.sampler.sample()
        self.now[0] = 1000.25
        # 25 ticks in 0.25 s = 100% (one core)
        self.fake.rewrite_stat(100, utime=10**9 + 20, stime=10**9 + 5)
        snap = self.sampler.sample()
        self.assertAlmostEqual(snap.processes[0].cpu_percent, 100.0)


if __name__ == "__main__":
    unittest.main()
