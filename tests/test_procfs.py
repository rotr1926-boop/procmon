"""Unit tests for procfs parsing, collection, details and signalling."""

from __future__ import annotations

import errno
import os
import signal
import unittest
from unittest import mock

from procmon.procfs import (
    ProcfsCollector,
    ProcfsError,
    StatParseError,
    _is_live_proc_root,
    _live_proc_starttime,
    calculate_memory,
    parse_io,
    parse_loadavg,
    parse_meminfo,
    parse_stat,
    parse_status,
    parse_uptime,
    send_signal,
    status_first_int,
)
from tests.helpers import FakeProcfs, build_stat_line


def _replace_stat_field(line: str, token_index: int, value: str) -> str:
    """Replace a field after ``(comm) ``; index 0 is the state field."""

    head, tail = line.split(") ", 1)
    tokens = tail.split()
    tokens[token_index] = value
    return head + ") " + " ".join(tokens) + "\n"


class StatParsingTests(unittest.TestCase):
    def test_parses_a_realistic_line(self) -> None:
        line = build_stat_line(
            4242,
            "python3",
            state="R",
            ppid=17,
            utime=120,
            stime=35,
            nice=-5,
            threads=4,
            starttime=987654,
            vsize_bytes=123456789,
            rss_pages=500,
        )
        stat = parse_stat(line)
        self.assertEqual(stat.pid, 4242)
        self.assertEqual(stat.comm, "python3")
        self.assertEqual(stat.state, "R")
        self.assertEqual(stat.ppid, 17)
        self.assertEqual(stat.utime_ticks, 120)
        self.assertEqual(stat.stime_ticks, 35)
        self.assertEqual(stat.total_ticks, 155)
        self.assertEqual(stat.nice, -5)
        self.assertEqual(stat.num_threads, 4)
        self.assertEqual(stat.starttime, 987654)
        self.assertEqual(stat.vsize_bytes, 123456789)
        self.assertEqual(stat.rss_pages, 500)

    def test_comm_with_spaces_and_parentheses(self) -> None:
        names = [
            "foo (bar)",
            "Web Content",
            "a)b(c",
            "weird ) name ( x",
            ")))",
            "(",
            "two  spaces",
            "name) S 1 2 3",
        ]
        for index, comm in enumerate(names):
            with self.subTest(comm=comm):
                line = build_stat_line(100 + index, comm, state="S", ppid=7)
                stat = parse_stat(line)
                self.assertEqual(stat.comm, comm)
                self.assertEqual(stat.pid, 100 + index)
                self.assertEqual(stat.ppid, 7)

    def test_comm_with_control_characters_is_kept_raw(self) -> None:
        # Parsing preserves raw bytes/characters; sanitizing is display-only.
        stat = parse_stat(build_stat_line(12, "evil\nname\t(x)"))
        self.assertEqual(stat.comm, "evil\nname\t(x)")

    def test_negative_kernel_rss_and_vsize_are_clamped(self) -> None:
        line = build_stat_line(12, "kthread", vsize_bytes=0, rss_pages=0)
        head, tail = line.split(") ", 1)
        tokens = tail.split()
        tokens[20] = "-1"  # vsize field (stat field 23)
        tokens[21] = "-5"  # rss field (stat field 24)
        stat = parse_stat(head + ") " + " ".join(tokens) + "\n")
        self.assertEqual(stat.vsize_bytes, 0)
        self.assertEqual(stat.rss_pages, 0)

    def test_malformed_lines_raise_stat_parse_error(self) -> None:
        valid = build_stat_line(12, "x")
        cases = {
            "empty": "",
            "no parens": "12 x S 1 2 3\n",
            "missing close": "12 (x S 1 2 3\n",
            "missing open": "12 x) S 1 2 3\n",
            "empty comm": "12 () S 1 2 3\n",
            "non-numeric pid": "abc (x) S 1 2 3\n",
            "zero pid": "0 (x) S 1 2 3\n",
            "negative pid": "-5 (x) S 1 2 3\n",
            "too few fields": "12 (x) S 1 0 0 0\n",
            "multi-char state": _replace_stat_field(valid, 0, "SS"),
            "bad ppid": _replace_stat_field(valid, 1, "x"),
            "bad utime": _replace_stat_field(valid, 11, "1.5"),
            "bad starttime": _replace_stat_field(valid, 19, "nope"),
            "bad rss": _replace_stat_field(valid, 21, "many"),
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(StatParseError):
                    parse_stat(text)

    def test_malformed_input_types(self) -> None:
        for bad in ("", None, b"12 (x) S"):
            with self.subTest(bad=bad):
                with self.assertRaises(StatParseError):
                    parse_stat(bad)  # type: ignore[arg-type]


class SystemFileParsingTests(unittest.TestCase):
    def test_parse_status(self) -> None:
        status = parse_status(
            "Name:\tworker\n"
            "State:\tS (sleeping)\n"
            "Uid:\t1000\t1001\t1002\t1003\n"
            "VmRSS:\t   2048 kB\n"
            "\n"
            "malformed line without colon\n"
            "Name: duplicate: value\n"
            "Empty:\n"
        )
        self.assertEqual(status["Name"], "duplicate: value")
        self.assertEqual(status["State"], "S (sleeping)")
        self.assertEqual(status["VmRSS"], "2048 kB")
        self.assertEqual(status["Empty"], "")
        self.assertNotIn("malformed line without colon", status)

    def test_status_first_int(self) -> None:
        status = {"Uid": "1000\t1000\t1000\t1000", "VmRSS": "2048 kB", "Bad": "x", "Nil": ""}
        self.assertEqual(status_first_int(status, "Uid"), 1000)
        self.assertEqual(status_first_int(status, "VmRSS"), 2048)
        self.assertIsNone(status_first_int(status, "Bad"))
        self.assertIsNone(status_first_int(status, "Nil"))
        self.assertIsNone(status_first_int(status, "Missing"))

    def test_parse_meminfo(self) -> None:
        info = parse_meminfo(
            "MemTotal:       16384000 kB\n"
            "MemFree:         1000000 kB\n"
            "MemAvailable:    8000000 kB\n"
            "HugePages_Total:       0\n"
            "Bad: nope\n"
            "NoColonLine\n"
            "Empty:\n"
        )
        self.assertEqual(info["MemTotal"], 16384000)
        self.assertEqual(info["HugePages_Total"], 0)
        self.assertNotIn("Bad", info)
        self.assertNotIn("NoColonLine", info)

    def test_calculate_memory_prefers_memavailable(self) -> None:
        total, available, used, percent = calculate_memory(
            {"MemTotal": 1000, "MemFree": 100, "MemAvailable": 600}
        )
        self.assertEqual((total, available, used), (1000, 600, 400))
        self.assertAlmostEqual(percent, 40.0)

    def test_calculate_memory_fallback_and_clamping(self) -> None:
        total, available, used, percent = calculate_memory(
            {"MemTotal": 1000, "MemFree": 200, "Buffers": 100, "Cached": 300}
        )
        self.assertEqual((total, available, used), (1000, 600, 400))
        self.assertAlmostEqual(percent, 40.0)

        total, available, used, percent = calculate_memory(
            {"MemTotal": 1000, "MemFree": 900, "Buffers": 100, "Cached": 300}
        )
        self.assertEqual((available, used, percent), (1000, 0, 0.0))

        self.assertEqual(calculate_memory({}), (0, 0, 0, 0.0))
        self.assertEqual(calculate_memory({"MemTotal": 0, "MemAvailable": 5}), (0, 0, 0, 0.0))
        self.assertEqual(
            calculate_memory({"MemTotal": 100, "MemAvailable": 500}),
            (100, 100, 0, 0.0),
        )

    def test_loadavg_and_uptime(self) -> None:
        self.assertEqual(parse_loadavg("0.52 0.41 0.38 1/234 5678\n"), (0.52, 0.41, 0.38))
        self.assertEqual(parse_loadavg("bad"), (0.0, 0.0, 0.0))
        self.assertEqual(parse_loadavg("a b c"), (0.0, 0.0, 0.0))
        self.assertEqual(parse_loadavg("1.0 2.0"), (0.0, 0.0, 0.0))
        self.assertAlmostEqual(parse_uptime("12345.67 98765.43\n"), 12345.67)
        self.assertEqual(parse_uptime(""), 0.0)
        self.assertEqual(parse_uptime("nope"), 0.0)
        self.assertEqual(parse_uptime("-5"), 0.0)

    def test_parse_io(self) -> None:
        io = parse_io(
            "rchar: 100\n"
            "wchar: 200\n"
            "read_bytes: 300\n"
            "write_bytes: 400\n"
            "bad: nope\n"
            "ignored line\n"
            "empty:\n"
        )
        self.assertEqual(io, {"rchar": 100, "wchar": 200, "read_bytes": 300, "write_bytes": 400})


class CollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeProcfs()
        self.addCleanup(self.fake.cleanup)

    def test_collect_full_process_and_summary(self) -> None:
        self.fake.add_process(
            100,
            comm="worker (one)",
            state="R",
            ppid=1,
            uid=1000,
            threads=3,
            rss_kb=2048,
            vsize_kb=8192,
            nice=5,
            utime=10,
            stime=20,
            starttime=555,
            cmdline=("python3", "-m", "svc", "arg with space"),
            exe="/usr/bin/python3",
            cwd="/srv/app",
            io={"read_bytes": 4096, "write_bytes": 8192},
        )
        # Entries that must be ignored by the PID scan.
        (self.fake.root / "self").symlink_to(self.fake.root)
        (self.fake.root / "123abc").mkdir()
        (self.fake.root / "0").mkdir()
        (self.fake.root / "\u0661\u0662").mkdir()  # Arabic-Indic digits

        collector = self.fake.collector()
        snapshot = collector.collect()
        self.assertAlmostEqual(snapshot.wall_time, __import__("time").time(), delta=5.0)

        summary = snapshot.summary
        self.assertEqual(summary.load1, 0.52)
        self.assertEqual(summary.load5, 0.41)
        self.assertEqual(summary.load15, 0.38)
        self.assertAlmostEqual(summary.uptime_s, 12345.67)
        self.assertEqual(summary.mem_total_kb, 4 * 1024 * 1024)
        self.assertEqual(summary.mem_available_kb, 3 * 1024 * 1024)
        self.assertEqual(summary.mem_used_kb, 1024 * 1024)
        self.assertAlmostEqual(summary.mem_used_percent, 25.0)
        self.assertEqual(summary.process_count, 1)
        self.assertEqual(summary.thread_count, 3)

        self.assertEqual(len(snapshot.processes), 1)
        proc = snapshot.processes[0]
        self.assertEqual(proc.pid, 100)
        self.assertEqual(proc.ppid, 1)
        self.assertEqual(proc.comm, "worker (one)")
        self.assertEqual(proc.state, "R")
        self.assertEqual(proc.uid, 1000)
        self.assertEqual(proc.user, "alice")
        self.assertEqual(proc.threads, 3)
        self.assertEqual(proc.rss_kb, 2048)
        self.assertEqual(proc.vsize_kb, 8192)
        self.assertEqual(proc.nice, 5)
        self.assertEqual(proc.starttime, 555)
        self.assertEqual((proc.utime_ticks, proc.stime_ticks), (10, 20))
        self.assertEqual(proc.cmdline, ("python3", "-m", "svc", "arg with space"))
        self.assertEqual(proc.exe, "/usr/bin/python3")
        self.assertEqual(proc.cwd, "/srv/app")
        self.assertEqual(proc.cpu_percent, 0.0)
        self.assertAlmostEqual(proc.mem_percent, 2048 / (4 * 1024 * 1024) * 100.0)

    def test_summary_counts_threads_and_meminfo_fallback(self) -> None:
        self.fake.write_meminfo(
            total_kb=1000,
            include_available=False,
            free_kb=200,
            buffers_kb=100,
            cached_kb=300,
        )
        self.fake.add_process(101, threads=2, rss_kb=0)
        self.fake.add_process(102, threads=4, rss_kb=0)
        snapshot = self.fake.collector().collect()
        self.assertEqual(snapshot.summary.mem_total_kb, 1000)
        self.assertEqual(snapshot.summary.mem_used_kb, 400)
        self.assertAlmostEqual(snapshot.summary.mem_used_percent, 40.0)
        self.assertEqual(snapshot.summary.process_count, 2)
        self.assertEqual(snapshot.summary.thread_count, 6)
        self.assertEqual([p.pid for p in snapshot.processes], [101, 102])

    def test_missing_status_falls_back_to_stat_fields(self) -> None:
        self.fake.add_process(
            200,
            comm="kthreadd",
            uid=None,
            threads=7,
            rss_kb=1024,
            write_status=False,
            starttime=321,
        )
        # rss page count 256 in the default stat -> 256 * 4096 / 1024 = 1024 KiB
        # vsize_bytes default 4 MiB -> 4096 KiB
        collector = self.fake.collector()
        proc = collector.read_process(200, 4 * 1024 * 1024)
        self.assertIsNotNone(proc)
        assert proc is not None
        self.assertEqual(proc.comm, "kthreadd")
        self.assertEqual(proc.uid, None)
        self.assertEqual(proc.user, "?")
        self.assertEqual(proc.threads, 7)
        self.assertEqual(proc.rss_kb, 1024)
        self.assertEqual(proc.vsize_kb, 4096)
        self.assertAlmostEqual(proc.mem_percent, 1024 / (4 * 1024 * 1024) * 100.0)

    def test_unreadable_status_file_is_tolerated(self) -> None:
        self.fake.add_process(201, comm="dir-status", uid=1000, threads=1, write_status=False)
        # A directory in place of status raises IsADirectoryError on open,
        # independent of whether the test runs as root.
        (self.fake.root / "201" / "status").mkdir()
        proc = self.fake.collector().read_process(201)
        self.assertIsNotNone(proc)
        assert proc is not None
        self.assertEqual(proc.uid, None)
        self.assertEqual(proc.user, "?")
        self.assertEqual(proc.threads, 1)  # from stat
        self.assertEqual(proc.rss_kb, 1024)  # 256 pages * 4096 bytes / 1024
        self.assertEqual(proc.vsize_kb, 4096)  # 4 MiB from stat

    def test_every_field_of_status_can_be_missing_or_garbage(self) -> None:
        self.fake.add_process(202, comm="weird", write_status=False)
        self.fake.write_text("202/status", "garbage\nThreads: many\nVmRSS: nope kB\n")
        proc = self.fake.collector().read_process(202)
        self.assertIsNotNone(proc)
        assert proc is not None
        self.assertEqual(proc.uid, None)
        self.assertEqual(proc.threads, 1)
        self.assertEqual(proc.rss_kb, 1024)

    def test_malformed_or_missing_stat_is_skipped(self) -> None:
        self.fake.add_process(203, comm="bad-stat", write_stat=False)
        self.fake.write_text("203/stat", "203 (bad-stat) S 1 2\n")
        self.fake.add_process(204, comm="stat-is-dir", write_stat=False)
        (self.fake.root / "204" / "stat").mkdir()
        self.fake.add_process(205, comm="good")
        snapshot = self.fake.collector().collect()
        self.assertEqual([p.pid for p in snapshot.processes], [205])

    def test_disappearing_process_returns_none(self) -> None:
        self.fake.add_process(206, comm="gone")
        collector = self.fake.collector()
        self.fake.remove_process(206)
        self.assertIsNone(collector.read_process(206))
        self.assertIsNone(collector.read_details(206))

    def test_empty_comm_falls_back_to_status_name(self) -> None:
        self.fake.add_process(207, comm="", status_fields={"Name": "from-status"})
        proc = self.fake.collector().read_process(207)
        assert proc is not None
        self.assertEqual(proc.comm, "from-status")

    def test_exe_cwd_symlink_errors_are_tolerated(self) -> None:
        self.fake.add_process(208, comm="nosymlinks")
        # A regular file where a symlink is expected makes readlink fail.
        (self.fake.root / "208" / "exe").write_text("not a link", encoding="utf-8")
        proc = self.fake.collector().read_process(208)
        assert proc is not None
        self.assertIsNone(proc.exe)
        self.assertIsNone(proc.cwd)

    def test_cmdline_decoding_and_edge_cases(self) -> None:
        self.fake.add_process(210, cmdline=("python3", "script.py", ""))
        self.fake.add_process(211, cmdline=None)  # file absent (kernel thread)
        self.fake.add_process(212, cmdline=b"")
        self.fake.add_process(213, cmdline=b"foo\xff.py\0bar\0")
        self.fake.add_process(214, cmdline=b"arg1\0arg2")  # no trailing NUL
        self.fake.add_process(215, cmdline=b"\0\0")
        collector = self.fake.collector()
        self.assertEqual(collector.read_cmdline(210), ("python3", "script.py", ""))
        self.assertEqual(collector.read_cmdline(211), ())
        self.assertEqual(collector.read_cmdline(212), ())
        self.assertEqual(collector.read_cmdline(213), ("foo\ufffd.py", "bar"))
        self.assertEqual(collector.read_cmdline(214), ("arg1", "arg2"))
        self.assertEqual(collector.read_cmdline(215), ("", ""))

    def test_global_files_malformed_does_not_crash(self) -> None:
        self.fake.write_text("loadavg", "garbage\n")
        self.fake.write_text("uptime", "\n")
        self.fake.write_text("meminfo", "MemTotal: zero kB\nMemAvailable: nope\n")
        snapshot = self.fake.collector().collect()
        self.assertEqual(snapshot.processes, [])
        self.assertEqual(snapshot.summary.load1, 0.0)
        self.assertEqual(snapshot.summary.uptime_s, 0.0)
        self.assertEqual(snapshot.summary.mem_total_kb, 0)
        self.assertEqual(snapshot.summary.process_count, 0)

    def test_missing_global_files_is_tolerated(self) -> None:
        self.fake.write_bytes("x", b"")  # no-op; remove the three globals
        for name in ("loadavg", "uptime", "meminfo"):
            (self.fake.root / name).unlink()
        snapshot = self.fake.collector().collect()
        self.assertEqual(snapshot.summary.mem_total_kb, 0)
        self.assertEqual(snapshot.summary.load1, 0.0)

    def test_empty_proc_root(self) -> None:
        snapshot = self.fake.collector().collect()
        self.assertEqual(snapshot.processes, [])
        self.assertEqual(snapshot.summary.process_count, 0)
        self.assertEqual(snapshot.summary.thread_count, 0)

    def test_invalid_proc_root_raises_procfs_error(self) -> None:
        collector = ProcfsCollector(os.path.join(self.fake.proc_root, "does-not-exist"))
        with self.assertRaises(ProcfsError):
            collector.collect()
        with self.assertRaises(OSError):
            collector.collect()

    def test_user_resolver_fallback_and_cache(self) -> None:
        self.fake.add_process(220, uid=12345)
        self.fake.add_process(221, uid=12345)
        calls = []

        def resolver(uid: int) -> str:
            calls.append(uid)
            raise KeyError(uid)

        collector = self.fake.collector(user_resolver=resolver)
        snapshot = collector.collect()
        self.assertEqual([p.user for p in snapshot.processes], ["12345", "12345"])
        self.assertEqual(calls, [12345, 12345])  # custom resolver called per process

        cached = self.fake.collector(user_resolver=None)
        proc1 = cached.read_process(220)
        proc2 = cached.read_process(221)
        assert proc1 is not None and proc2 is not None
        self.assertEqual(proc1.user, "12345")
        self.assertEqual(proc2.user, "12345")
        self.assertIn(12345, cached._user_cache)

        mapped = self.fake.collector(user_resolver=lambda uid: "custom")
        proc = mapped.read_process(220)
        assert proc is not None
        self.assertEqual(proc.user, "custom")

    def test_fds_are_sorted_and_readlink_errors_become_markers(self) -> None:
        self.fake.add_process(300, comm="fds", cmdline=("alpha", "--flag"))
        self.fake.add_fd(300, 3, "socket:[456]")
        self.fake.add_fd(300, 0, "/dev/null")
        self.fake.add_fd(300, 1, "pipe:[123]")
        # A directory where a symlink should be makes readlink fail (EINVAL).
        (self.fake.root / "300" / "fd" / "4").mkdir()
        (self.fake.root / "300" / "fd" / "not-an-fd").write_text("", encoding="utf-8")
        collector = self.fake.collector()
        fds, error = collector.read_fds(300)
        self.assertIsNone(error)
        self.assertEqual(
            [(item.fd, item.target) for item in fds],
            [(0, "/dev/null"), (1, "pipe:[123]"), (3, "socket:[456]"), (4, "<unreadable>")],
        )

    def test_fd_errors_missing_and_permission(self) -> None:
        self.fake.add_process(301, comm="nofds")
        collector = self.fake.collector()
        fds, error = collector.read_fds(301)
        self.assertEqual(fds, ())
        self.assertEqual(error, "unavailable")

        (self.fake.root / "301" / "fd").write_text("not a directory", encoding="utf-8")
        fds, error = collector.read_fds(301)
        self.assertEqual(fds, ())
        self.assertEqual(error, "unavailable")

        with mock.patch("procmon.procfs.os.listdir", side_effect=PermissionError("denied")):
            fds, error = collector.read_fds(301)
        self.assertEqual(fds, ())
        self.assertEqual(error, "permission denied")

    def test_read_details(self) -> None:
        self.fake.add_process(
            310,
            comm="detailed",
            state="S",
            ppid=7,
            uid=1000,
            threads=2,
            rss_kb=2048,
            vsize_kb=8192,
            nice=3,
            utime=50,
            stime=25,
            starttime=8888,
            cmdline=("python3", "-m", "svc"),
            exe="/usr/bin/python3",
            cwd="/home/alice",
            io={"rchar": 10, "wchar": 20, "read_bytes": 4096, "write_bytes": 8192},
        )
        self.fake.add_fd(310, 1, "/dev/pts/1")
        self.fake.add_fd(310, 0, "/dev/null")
        collector = self.fake.collector()
        details = collector.read_details(310)
        self.assertIsNotNone(details)
        assert details is not None
        self.assertEqual(details.pid, 310)
        self.assertEqual(details.starttime, 8888)
        self.assertEqual(details.exe, "/usr/bin/python3")
        self.assertEqual(details.cwd, "/home/alice")
        self.assertEqual(details.cmdline, ("python3", "-m", "svc"))
        self.assertEqual(details.status["Name"], "detailed")
        self.assertEqual(details.status["VmRSS"], "2048 kB")
        self.assertEqual(details.status["VmPeak"], "8192 kB")
        self.assertEqual(details.status["Threads"], "2")
        self.assertEqual([f.fd for f in details.fds], [0, 1])
        self.assertEqual([f.target for f in details.fds], ["/dev/null", "/dev/pts/1"])
        self.assertIsNone(details.fds_error)
        self.assertEqual(details.io["read_bytes"], 4096)
        self.assertEqual(details.io["write_bytes"], 8192)
        self.assertEqual(details.stat.total_ticks, 75)

    def test_read_details_fd_permission_error_is_reported_not_raised(self) -> None:
        self.fake.add_process(311, comm="secret")
        collector = self.fake.collector()
        with mock.patch(
            "procmon.procfs.os.listdir",
            side_effect=PermissionError(errno.EACCES, "denied"),
        ):
            details = collector.read_details(311)
        self.assertIsNotNone(details)
        assert details is not None
        self.assertEqual(details.fds, ())
        self.assertEqual(details.fds_error, "permission denied")
        self.assertEqual(details.status["Name"], "secret")

    def test_read_details_without_io_file(self) -> None:
        self.fake.add_process(312, comm="noio")
        details = self.fake.collector().read_details(312)
        assert details is not None
        self.assertEqual(details.io, {})


class SendSignalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeProcfs()
        self.addCleanup(self.fake.cleanup)
        self.fake.add_process(400, comm="victim", starttime=777)
        self.calls = []

    def _kill(self, pid: int, sig: int) -> None:
        self.calls.append((pid, sig))

    def _send(self, pid=400, starttime=777, sig=signal.SIGTERM, kill=None, **kwargs):
        kwargs.setdefault("kill", self._kill if kill is None else kill)
        kwargs.setdefault("self_pid", 999)
        kwargs.setdefault("verify_live", False)
        return send_signal(self.fake.proc_root, pid, starttime, sig, **kwargs)

    def test_sends_after_starttime_matches(self) -> None:
        ok, message = self._send()
        self.assertTrue(ok)
        self.assertIn("SIGTERM", message)
        self.assertEqual(self.calls, [(400, signal.SIGTERM)])

        ok, message = self._send(sig=signal.SIGKILL)
        self.assertTrue(ok)
        self.assertIn("SIGKILL", message)
        self.assertEqual(self.calls[-1], (400, signal.SIGKILL))

    def test_pid_reuse_is_refused(self) -> None:
        ok, message = self._send(starttime=123)
        self.assertFalse(ok)
        self.assertIn("reused", message)
        self.assertEqual(self.calls, [])

    def test_missing_process_is_refused(self) -> None:
        self.fake.remove_process(400)
        ok, message = self._send()
        self.assertFalse(ok)
        self.assertIn("no longer exists", message)
        self.assertEqual(self.calls, [])

    def test_pid_one_and_self_are_refused(self) -> None:
        ok, message = self._send(pid=1, starttime=None)
        self.assertFalse(ok)
        self.assertIn("Refusing", message)

        self.fake.add_process(401, comm="self", starttime=5)
        ok, message = self._send(pid=401, starttime=5, sig=signal.SIGKILL, self_pid=401)
        self.assertFalse(ok)
        self.assertIn("itself", message)
        self.assertEqual(self.calls, [])

    def test_os_errors_are_reported(self) -> None:
        def deny(pid: int, sig: int) -> None:
            raise PermissionError(errno.EPERM, "Operation not permitted")

        ok, message = self._send(kill=deny)
        self.assertFalse(ok)
        self.assertIn("Permission denied", message)

        def gone(pid: int, sig: int) -> None:
            raise ProcessLookupError(errno.ESRCH, "No such process")

        ok, message = self._send(kill=gone)
        self.assertFalse(ok)
        self.assertIn("already exited", message)

        def other(pid: int, sig: int) -> None:
            raise OSError(errno.EINVAL, "Invalid argument")

        ok, message = self._send(kill=other)
        self.assertFalse(ok)
        self.assertIn("Invalid argument", message)

    def test_custom_proc_root_must_match_live_proc(self) -> None:
        # Fixture PID missing from the live process table -> refused.
        with mock.patch("procmon.procfs._live_proc_starttime", return_value=None):
            ok, message = self._send(verify_live=True)
        self.assertFalse(ok)
        self.assertIn("not in the live process table", message)
        self.assertEqual(self.calls, [])

        # Same PID exists live but belongs to a different process -> refused.
        with mock.patch("procmon.procfs._live_proc_starttime", return_value=999999):
            ok, message = self._send(verify_live=True)
        self.assertFalse(ok)
        self.assertIn("does not match the live process table", message)
        self.assertEqual(self.calls, [])

        # Identical PID and starttime in live /proc -> allowed.
        with mock.patch("procmon.procfs._live_proc_starttime", return_value=777):
            ok, message = self._send(verify_live=True)
        self.assertTrue(ok)
        self.assertEqual(self.calls, [(400, signal.SIGTERM)])

    def test_live_proc_root_skips_extra_live_lookup(self) -> None:
        with mock.patch("procmon.procfs._is_live_proc_root", return_value=True), mock.patch(
            "procmon.procfs._live_proc_starttime", side_effect=AssertionError("should not run")
        ) as live:
            ok, message = self._send(verify_live=True)
        self.assertTrue(ok)
        live.assert_not_called()
        self.assertEqual(self.calls, [(400, signal.SIGTERM)])

    def test_live_helpers(self) -> None:
        self.assertFalse(_is_live_proc_root(self.fake.proc_root))
        if os.path.isdir("/proc"):
            self.assertTrue(_is_live_proc_root("/proc"))
            self.assertTrue(_is_live_proc_root("/proc/"))
            self.assertIsNotNone(_live_proc_starttime(os.getpid()))
            self.assertIsNone(_live_proc_starttime(2**30))


if __name__ == "__main__":
    unittest.main()
