"""Integration tests: real /proc and large-fixture performance sanity."""

from __future__ import annotations

import json
import math
import os
import platform
import subprocess
import sys
import time
import unittest

from procmon.formatting import human_size
from procmon.procfs import ProcfsCollector
from procmon.tree import build_display_rows
from tests.helpers import FakeProcfs, repo_root

REPO = repo_root()
HAS_REAL_PROC = platform.system() == "Linux" and os.path.isdir("/proc") and os.path.exists(
    "/proc/self/stat"
)


def _run(args, timeout=20):
    env = os.environ.copy()
    env.pop("NO_COLOR", None)
    env.update({"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8"})
    return subprocess.run(
        [sys.executable, "-m", "procmon"] + list(args),
        cwd=REPO,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


@unittest.skipUnless(HAS_REAL_PROC, "requires a Linux /proc filesystem")
class RealProcIntegrationTests(unittest.TestCase):
    def test_once_json_on_real_proc(self) -> None:
        result = _run(["--once", "--json", "--warmup", "0.15"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        payload = json.loads(result.stdout)
        self.assertEqual(payload["tool"], "procmon")
        self.assertEqual(payload["proc_root"], "/proc")
        self.assertGreater(payload["timestamp"], 0)
        summary = payload["summary"]
        self.assertGreater(summary["mem_total_kb"], 0)
        self.assertGreaterEqual(summary["mem_used_kb"], 0)
        self.assertLessEqual(summary["mem_used_kb"], summary["mem_total_kb"])
        self.assertGreater(summary["uptime_seconds"], 0)
        self.assertGreaterEqual(summary["process_count"], 1)
        self.assertGreaterEqual(summary["thread_count"], 1)

        processes = payload["processes"]
        self.assertEqual(len(processes), payload["counts"]["shown"])
        self.assertEqual(payload["counts"]["total"], summary["process_count"])
        self.assertEqual(len(processes), summary["process_count"])
        pids = [p["pid"] for p in processes]
        self.assertEqual(len(pids), len(set(pids)), "PIDs must be unique")
        self.assertIn(os.getpid(), pids)
        for proc in processes:
            self.assertIsInstance(proc["pid"], int)
            self.assertGreater(proc["pid"], 0)
            self.assertIsInstance(proc["comm"], str)
            self.assertTrue(proc["state"])
            self.assertGreaterEqual(proc["cpu_percent"], 0.0)
            self.assertTrue(math.isfinite(proc["cpu_percent"]))
            self.assertGreaterEqual(proc["mem_percent"], 0.0)
            self.assertTrue(math.isfinite(proc["mem_percent"]))
            self.assertGreaterEqual(proc["rss_kb"], 0)
            self.assertGreaterEqual(proc["threads"], 1)
        # Default sort is CPU descending with PID tiebreak.
        keys = [(-p["cpu_percent"], p["pid"]) for p in processes]
        self.assertEqual(keys, sorted(keys))

    def test_once_json_pid_filter_on_real_proc(self) -> None:
        my_pid = os.getpid()
        result = _run(["--once", "--json", "--pid", str(my_pid), "--warmup", "0"])
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["pid"], my_pid)
        self.assertEqual(payload["counts"]["shown"], 1)
        self.assertEqual(len(payload["processes"]), 1)
        proc = payload["processes"][0]
        self.assertEqual(proc["pid"], my_pid)
        self.assertEqual(proc["ppid"], os.getppid())
        self.assertTrue(proc["comm"])
        self.assertGreaterEqual(proc["rss_kb"], 0)
        self.assertTrue(proc["cmdline"], "Python test runner should have a cmdline")

    def test_once_table_on_real_proc(self) -> None:
        my_pid = os.getpid()
        result = _run(["--once", "--pid", str(my_pid), "--ascii", "--no-color", "--warmup", "0"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("\x1b", result.stdout)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("procmon 0.1.0", lines[0])
        self.assertIn("tasks", lines[0])
        self.assertIn("mem", lines[0])
        self.assertEqual(
            lines[1].split(),
            ["PID", "USER", "CPU%", "MEM%", "RSS", "STATE", "COMMAND"],
        )
        self.assertEqual(int(lines[2].split()[0]), my_pid)
        self.assertIn("shown 1", lines[0])

    def test_real_collector_reads_own_process(self) -> None:
        collector = ProcfsCollector("/proc")
        snapshot = collector.collect()
        self.assertGreater(snapshot.summary.process_count, 1)
        mine = [p for p in snapshot.processes if p.pid == os.getpid()]
        self.assertEqual(len(mine), 1)
        proc = mine[0]
        self.assertGreater(proc.rss_kb, 0)
        self.assertGreater(proc.vsize_kb, 0)
        self.assertGreaterEqual(proc.threads, 1)
        self.assertEqual(proc.user, __import__("pwd").getpwuid(os.getuid()).pw_name)
        self.assertEqual(proc.cwd, os.getcwd())
        details = collector.read_details(os.getpid())
        self.assertIsNotNone(details)
        assert details is not None
        self.assertEqual(details.pid, os.getpid())
        self.assertEqual(details.starttime, proc.starttime)
        self.assertIn("Threads", details.status)
        self.assertGreaterEqual(len(details.fds), 0)


class LargeFixturePerformanceTests(unittest.TestCase):
    def test_large_fake_procfs_collect_and_build_rows(self) -> None:
        count = 320
        with FakeProcfs() as fake:
            for i in range(count):
                pid = 1000 + i
                fake.add_process(
                    pid,
                    comm=f"worker-{i:03d}",
                    ppid=1000 if i > 0 else 0,
                    uid=1000 if i % 2 else 0,
                    threads=1 + (i % 5),
                    rss_kb=1024 * (1 + (i % 37)),
                    vsize_kb=8192 + i,
                    state="R" if i % 7 == 0 else "S",
                    starttime=100 + i,
                    utime=i * 3,
                    stime=i,
                    cmdline=("worker", f"--index={i}", "--mode=bench"),
                    exe="/usr/bin/worker",
                    cwd=f"/srv/worker/{i % 11}",
                )
            # Add a few fds and io stats to selected processes.
            for i in range(0, count, 17):
                pid = 1000 + i
                fake.add_fd(pid, 0, "/dev/null")
                fake.add_fd(pid, 1, f"pipe:[{pid}]")
                fake.add_fd(pid, 2, "/dev/null")
                fake.set_io(pid, read_bytes=i * 4096, write_bytes=i * 1024)

            collector = fake.collector()
            started = time.perf_counter()
            snapshot = collector.collect()
            rows = build_display_rows(snapshot.processes, sort_key="cpu")
            tree_rows = build_display_rows(snapshot.processes, sort_key="mem", tree=True)
            tree_rows_ascii = build_display_rows(
                snapshot.processes, sort_key="pid", tree=True, unicode=False
            )
            filtered = build_display_rows(
                snapshot.processes, sort_key="pid", tree=True, query="worker-319"
            )
            elapsed = time.perf_counter() - started

            self.assertEqual(len(snapshot.processes), count)
            self.assertEqual(snapshot.summary.process_count, count)
            self.assertEqual(
                snapshot.summary.thread_count,
                sum(1 + (i % 5) for i in range(count)),
            )
            self.assertEqual(len(rows), count)
            self.assertEqual(len(tree_rows), count)
            self.assertEqual(len(tree_rows_ascii), count)
            filtered_pids = [r.process.pid for r in filtered]
            self.assertEqual(filtered_pids, [1000, 1319])
            self.assertEqual(len(set(r.process.pid for r in tree_rows)), count)
            self.assertLess(elapsed, 10.0, f"pipeline too slow: {elapsed:.2f}s")

            # Spot-check a few computed values.
            by_pid = {p.pid: p for p in snapshot.processes}
            sample = by_pid[1005]
            self.assertEqual(sample.comm, "worker-005")
            self.assertGreater(sample.rss_kb, 0)
            details = collector.read_details(1000)
            self.assertIsNotNone(details)
            assert details is not None
            self.assertEqual(len(details.fds), 3)
            self.assertEqual(len(by_pid), count)

    def test_human_size_used_by_table_handles_large_values(self) -> None:
        self.assertEqual(human_size(320 * 1024 * 1024), "320G")


if __name__ == "__main__":
    unittest.main()
