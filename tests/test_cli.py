"""Subprocess tests for the command line interface (non-interactive modes)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from tests.helpers import FakeProcfs, repo_root

REPO = repo_root()
UTF8_ENV = {"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8"}


def run_cli(args, env=None, cwd=None, timeout=20, use_launcher=False):
    child_env = os.environ.copy()
    child_env.pop("NO_COLOR", None)
    child_env.pop("PYTHONIOENCODING", None)
    if env:
        child_env.update(env)
    if use_launcher:
        command = [os.path.join(REPO, "bin", "procmon")] + list(args)
    else:
        command = [sys.executable, "-m", "procmon"] + list(args)
    return subprocess.run(
        command,
        cwd=cwd or REPO,
        env=child_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


class CliOnceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeProcfs(
            mem_total_kb=4 * 1024 * 1024,
            mem_available_kb=3 * 1024 * 1024,
            loadavg="0.52 0.41 0.38 1/234 5678\n",
            uptime="12345.67 98765.43\n",
        )
        self.addCleanup(self.fake.cleanup)
        self.fake.add_process(
            1,
            comm="init",
            ppid=0,
            uid=0,
            threads=1,
            rss_kb=1000,
            vsize_kb=4096,
            starttime=10,
            cmdline=("/sbin/init",),
            exe="/sbin/init",
            cwd="/",
        )
        self.fake.add_process(
            2,
            comm="kthreadd",
            ppid=0,
            uid=0,
            threads=1,
            rss_kb=0,
            vsize_kb=0,
            starttime=15,
            cmdline=None,
            write_status=True,
        )
        self.fake.add_process(
            10,
            comm="sshd",
            ppid=1,
            uid=0,
            threads=2,
            rss_kb=2048,
            vsize_kb=8192,
            starttime=20,
            cmdline=("/usr/sbin/sshd", "-D"),
        )
        self.fake.add_process(
            11,
            comm="worker",
            ppid=10,
            uid=0,
            threads=3,
            rss_kb=512000,
            vsize_kb=100000,
            state="R",
            starttime=30,
            utime=10,
            cmdline=("python3", "-m", "alpha", "--flag"),
            exe="/usr/bin/python3",
            cwd="/srv/app",
            io={"read_bytes": 4096, "write_bytes": 8192},
        )
        self.fake.add_process(
            12,
            comm="alpha-helper",
            ppid=10,
            uid=0,
            threads=1,
            rss_kb=1024,
            vsize_kb=4096,
            starttime=40,
            cmdline=("/bin/sh", "-c", "sleep 100"),
        )
        self.fake.add_process(
            13,
            comm="kthread",
            ppid=999,  # orphan: parent not in the fixture
            uid=0,
            threads=1,
            rss_kb=0,
            vsize_kb=0,
            state="I",
            starttime=50,
            cmdline=None,
        )
        self.fake.add_process(
            20,
            comm="cron",
            ppid=1,
            uid=0,
            threads=1,
            rss_kb=512,
            vsize_kb=2048,
            starttime=60,
            cmdline=("/usr/sbin/cron", "-f"),
        )
        self.base = ["--once", "--warmup", "0", "--proc-root", self.fake.proc_root]

    def _row_lines(self, stdout: str):
        lines = stdout.splitlines()
        return lines[2:]  # line 0 summary, line 1 table header

    def _row_pids(self, stdout: str):
        return [int(line.split()[0]) for line in self._row_lines(stdout)]

    def test_once_table_mem_sort(self) -> None:
        result = run_cli(self.base + ["--sort", "mem", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("\x1b", result.stdout)
        lines = result.stdout.splitlines()
        self.assertEqual(
            lines[0],
            "procmon 0.1.0 | load 0.52 0.41 0.38 | uptime 03:25:45 | "
            "tasks 7 (10 threads) | mem 1.00G / 4.00G (25.0%)",
        )
        self.assertEqual(
            lines[1].split(),
            ["PID", "USER", "CPU%", "MEM%", "RSS", "STATE", "COMMAND"],
        )
        self.assertEqual(self._row_pids(result.stdout), [11, 10, 12, 1, 20, 2, 13])
        self.assertIn("python3 -m alpha --flag", result.stdout)
        self.assertIn("/usr/sbin/sshd -D", result.stdout)
        self.assertIn("[kthreadd]", result.stdout)
        self.assertIn("[kthread]", result.stdout)
        # RSS is right-aligned human size; worker is 500 MiB.
        worker = self._row_lines(result.stdout)[0]
        self.assertEqual(worker.split()[4:6], ["500M", "R"])
        self.assertTrue(worker.endswith("python3 -m alpha --flag"))

    def test_once_table_default_cpu_sort_ties_by_pid(self) -> None:
        result = run_cli(self.base + ["--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._row_pids(result.stdout), [1, 2, 10, 11, 12, 13, 20])

    def test_once_name_and_pid_sort(self) -> None:
        result = run_cli(self.base + ["--sort", "name", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        # alpha-helper, cron, init, kthread, kthreadd, sshd, worker
        self.assertEqual(self._row_pids(result.stdout), [12, 20, 1, 13, 2, 10, 11])

        result = run_cli(self.base + ["--sort", "pid", "--ascii"], env=UTF8_ENV)
        self.assertEqual(self._row_pids(result.stdout), [1, 2, 10, 11, 12, 13, 20])

    def test_once_filter_matches_name_user_and_cmdline(self) -> None:
        result = run_cli(self.base + ["--filter", "ALPHA", "--sort", "pid", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._row_pids(result.stdout), [11, 12])
        self.assertIn("| shown 2", result.stdout.splitlines()[0])

        result = run_cli(self.base + ["--filter", "root", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._row_pids(result.stdout), [1, 2, 10, 11, 12, 13, 20])
        self.assertNotIn("shown", result.stdout.splitlines()[0])

        result = run_cli(self.base + ["--filter", "workers", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._row_lines(result.stdout), [])
        self.assertIn("| shown 0", result.stdout.splitlines()[0])
        self.assertIn("COMMAND", result.stdout)

    def test_once_filter_matches_pid_and_cmdline(self) -> None:
        result = run_cli(self.base + ["--filter", "sleep 100", "--ascii"], env=UTF8_ENV)
        self.assertEqual(self._row_pids(result.stdout), [12])

        result = run_cli(self.base + ["--filter", "13", "--sort", "pid", "--ascii"], env=UTF8_ENV)
        self.assertEqual(self._row_pids(result.stdout), [13])

    def test_once_pid_filter(self) -> None:
        result = run_cli(self.base + ["--pid", "13", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._row_pids(result.stdout), [13])
        self.assertIn("[kthread]", result.stdout)
        self.assertIn("| shown 1", result.stdout)

        result = run_cli(self.base + ["--pid", "13", "--filter", "alpha", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._row_lines(result.stdout), [])
        self.assertIn("| shown 0", result.stdout)

    def test_once_tree_ascii(self) -> None:
        result = run_cli(
            self.base + ["--tree", "--sort", "pid", "--ascii", "--filter", "alpha"],
            env=UTF8_ENV,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\x1b", result.stdout)
        self.assertEqual(self._row_pids(result.stdout), [1, 10, 11, 12])
        self.assertEqual(len(result.stdout.splitlines()), 2 + 4)
        self.assertIn("| shown 4", result.stdout.splitlines()[0])
        rows = self._row_lines(result.stdout)
        self.assertIn("`- ", rows[1])  # only child of init (among visible)
        self.assertIn("   |- ", rows[2])
        self.assertIn("   `- ", rows[3])
        self.assertTrue(all(ord(ch) < 128 for ch in result.stdout))

    def test_once_tree_unicode_and_structuring(self) -> None:
        result = run_cli(
            self.base + ["--tree", "--sort", "pid", "--filter", "alpha"],
            env=UTF8_ENV,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = self._row_lines(result.stdout)
        self.assertIn("\u2514\u2500 ", rows[1])
        self.assertIn("   \u251c\u2500 ", rows[2])
        self.assertIn("   \u2514\u2500 ", rows[3])

        # Full tree, including roots, siblings, and an orphan root.
        result = run_cli(self.base + ["--tree", "--sort", "pid", "--ascii"], env=UTF8_ENV)
        self.assertEqual(self._row_pids(result.stdout), [1, 10, 11, 12, 20, 2, 13])
        rows = self._row_lines(result.stdout)
        self.assertIn("|- ", rows[1])
        self.assertIn("|  |- ", rows[2])
        self.assertIn("|  `- ", rows[3])
        self.assertIn("`- ", rows[4])  # cron is init's last child
        self.assertNotIn("|- ", rows[5])  # kthreadd is a root
        self.assertIn("[kthread]", result.stdout)

    def test_once_json_schema_and_sorting(self) -> None:
        result = run_cli(self.base + ["--json", "--sort", "mem"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("\x1b", result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["tool"], "procmon")
        self.assertEqual(payload["version"], "0.1.0")
        self.assertEqual(payload["proc_root"], self.fake.proc_root)
        self.assertEqual(payload["sort"], "mem")
        self.assertFalse(payload["tree"])
        self.assertEqual(payload["filter"], "")
        self.assertIsNone(payload["pid"])
        self.assertEqual(payload["counts"], {"total": 7, "shown": 7})
        self.assertEqual(payload["summary"]["loadavg"], [0.52, 0.41, 0.38])
        self.assertEqual(payload["summary"]["mem_total_kb"], 4 * 1024 * 1024)
        self.assertEqual(payload["summary"]["mem_used_kb"], 1024 * 1024)
        self.assertEqual(payload["summary"]["mem_used_percent"], 25.0)
        self.assertEqual(payload["summary"]["process_count"], 7)
        self.assertEqual(payload["summary"]["thread_count"], 10)
        pids = [p["pid"] for p in payload["processes"]]
        self.assertEqual(pids, [11, 10, 12, 1, 20, 2, 13])
        by_pid = {p["pid"]: p for p in payload["processes"]}
        worker = by_pid[11]
        self.assertEqual(worker["ppid"], 10)
        self.assertEqual(worker["comm"], "worker")
        self.assertEqual(worker["state"], "R")
        self.assertEqual(worker["uid"], 0)
        self.assertEqual(worker["user"], "root")
        self.assertEqual(worker["rss_kb"], 512000)
        self.assertEqual(worker["vsize_kb"], 100000)
        self.assertEqual(worker["threads"], 3)
        self.assertEqual(worker["cmdline"], ["python3", "-m", "alpha", "--flag"])
        self.assertEqual(worker["exe"], "/usr/bin/python3")
        self.assertEqual(worker["cwd"], "/srv/app")
        self.assertEqual(worker["cpu_percent"], 0.0)
        self.assertEqual(worker["mem_percent"], 12.21)
        self.assertEqual(worker["depth"], 0)
        self.assertEqual(by_pid[13]["cmdline"], [])
        self.assertIsNone(by_pid[13]["exe"])
        self.assertIsNone(by_pid[13]["cwd"])

    def test_once_json_tree_filter_and_pid(self) -> None:
        result = run_cli(
            self.base + ["--json", "--tree", "--filter", "alpha", "--sort", "pid"],
            env=UTF8_ENV,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["tree"])
        self.assertEqual(payload["filter"], "alpha")
        self.assertEqual(payload["counts"], {"total": 7, "shown": 4})
        self.assertEqual([p["pid"] for p in payload["processes"]], [1, 10, 11, 12])
        self.assertEqual([p["depth"] for p in payload["processes"]], [0, 1, 2, 2])

        result = run_cli(self.base + ["--json", "--pid", "11"], env=UTF8_ENV)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["pid"], 11)
        self.assertEqual(payload["counts"], {"total": 7, "shown": 1})
        self.assertEqual([p["pid"] for p in payload["processes"]], [11])

        result = run_cli(self.base + ["--json", "--pid", "10", "--filter", "alpha"], env=UTF8_ENV)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["counts"], {"total": 7, "shown": 0})
        self.assertEqual(payload["processes"], [])

    def test_once_warmup_takes_two_samples(self) -> None:
        result = run_cli(
            ["--once", "--warmup", "0.05", "--proc-root", self.fake.proc_root, "--json"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["counts"]["total"], 7)

    def test_once_large_cmdline_is_not_truncated_in_pipe(self) -> None:
        self.fake.add_process(
            30,
            comm="longcmd",
            cmdline=("tool", "--option=" + "x" * 300),
        )
        result = run_cli(self.base + ["--pid", "30", "--ascii"], env=UTF8_ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--option=" + "x" * 300, result.stdout)

    def test_launcher_script(self) -> None:
        result = run_cli(["--version"], use_launcher=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "procmon 0.1.0")
        result = run_cli(
            ["--once", "--warmup", "0", "--proc-root", self.fake.proc_root, "--json"],
            use_launcher=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["counts"]["total"], 7)


class CliErrorAndHelpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeProcfs()
        self.addCleanup(self.fake.cleanup)

    def test_json_requires_once(self) -> None:
        result = run_cli(["--json", "--proc-root", self.fake.proc_root])
        self.assertEqual(result.returncode, 2)
        self.assertIn("--json requires --once", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_invalid_proc_root_exits_cleanly(self) -> None:
        missing = os.path.join(self.fake.proc_root, "no-such-root")
        result = run_cli(["--once", "--warmup", "0", "--proc-root", missing])
        self.assertEqual(result.returncode, 1)
        self.assertIn("procmon:", result.stderr)
        self.assertIn("cannot read procfs root", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.stdout, "")

        result = run_cli(["--once", "--warmup", "0", "--proc-root", self.fake.root / "loadavg"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot read procfs root", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_invalid_arguments_exit_2(self) -> None:
        bad_cases = [
            (["--sort", "bogus", "--once"], "invalid choice"),
            (["--interval", "0"], "greater than 0"),
            (["--interval", "-1"], "greater than 0"),
            (["--interval", "nan"], "greater than 0"),
            (["--interval", "abc"], "not a number"),
            (["--warmup", "-1", "--once"], ">= 0"),
            (["--pid", "0", "--once"], "positive integer"),
            (["--pid", "abc", "--once"], "not an integer"),
        ]
        for args, message in bad_cases:
            with self.subTest(args=args):
                result = run_cli(args)
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_version(self) -> None:
        result = run_cli(["--version"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "procmon 0.1.0\n")
        self.assertEqual(result.stderr, "")

    def test_help_lists_modes_and_keys(self) -> None:
        result = run_cli(["--help"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        for needle in (
            "--proc-root",
            "--interval",
            "--sort",
            "--tree",
            "--filter",
            "--pid",
            "--once",
            "--json",
            "--no-color",
            "--ascii",
            "--warmup",
            "--version",
            "interactive keys",
            "SIGTERM",
            "SIGKILL",
            "pause",
        ):
            self.assertIn(needle, result.stdout)

    def test_interactive_mode_requires_a_terminal(self) -> None:
        result = run_cli(["--proc-root", self.fake.proc_root])
        self.assertEqual(result.returncode, 2)
        self.assertIn("requires a terminal", result.stderr)
        self.assertIn("--once", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
