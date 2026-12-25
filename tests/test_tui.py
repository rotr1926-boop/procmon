"""Tests for TUI state logic, detail-pane formatting, and PTY smoke tests."""

from __future__ import annotations

import os
import signal
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from procmon.formatting import human_size
from procmon.model import FdInfo, ProcessDetails, ProcessStat
from procmon.sampler import Sampler
from procmon.tui import ProcmonTUI, build_detail_lines
from tests.helpers import FakeProcfs, PtySession, make_process


def _args(fake: FakeProcfs, **overrides):
    values = {
        "proc_root": fake.proc_root,
        "interval": 1.0,
        "sort": "cpu",
        "tree": False,
        "filter": "",
        "pid": None,
        "no_color": True,
        "ascii": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class DetailLinesTests(unittest.TestCase):
    def _proc_and_details(self):
        proc = make_process(
            11,
            comm="worker",
            ppid=10,
            state="R",
            uid=1000,
            user="alice",
            threads=3,
            rss_kb=1536,
            vsize_kb=1024 * 1024,
            cpu_percent=12.3,
            mem_percent=25.0,
            cmdline=("python3", "-m", "alpha", "--flag"),
            exe="/usr/bin/python3",
            cwd="/srv/app",
            starttime=100,
            nice=5,
        )
        details = ProcessDetails(
            pid=11,
            starttime=100,
            stat=ProcessStat(pid=11, comm="worker", state="R", ppid=10, starttime=100),
            status={
                "Name": "worker",
                "Uid": "1000\t1000\t1000\t1000",
                "Gid": "1000\t1000\t1000\t1000",
                "Threads": "3",
                "VmPeak": "2048 kB",
                "VmSize": "1024 kB",
                "VmHWM": "1500 kB",
                "VmRSS": "1536 kB",
                "VmSwap": "64 kB",
            },
            exe="/usr/bin/python3",
            cwd="/srv/app",
            cmdline=("python3", "-m", "alpha", "--flag"),
            fds=(
                FdInfo(0, "/dev/null"),
                FdInfo(1, "pipe:[123]"),
                FdInfo(3, "socket:[456]"),
            ),
            io={"read_bytes": 4096, "write_bytes": 8192},
        )
        return proc, details

    def test_compact_layout_contains_fields_and_fds(self) -> None:
        proc, details = self._proc_and_details()
        lines = build_detail_lines(
            proc, details, uptime_s=12345.67, clk_tck=100, width=120, max_lines=15, compact=True
        )
        self.assertEqual(lines[0], "PID 11  worker")
        self.assertIn("User: alice (1000)  Gid: 1000  State: R (running)  Threads: 3", lines[1])
        self.assertIn("Nice: 5  PPID: 10  Elapsed: 03:25:44  IO: read 4K write 8K", lines[2])
        self.assertIn("CPU: 12.3%  MEM: 25.0%", lines[3])
        self.assertIn(f"RSS: {human_size(1536)}", lines[3])
        self.assertIn("VSIZE: 1.00G", lines[3])
        self.assertIn("VmPeak: 2048 kB  VmHWM: 1500 kB  VmSwap: 64 kB", lines[4])
        self.assertEqual(lines[5], "Cmd: python3 -m alpha --flag")
        self.assertEqual(lines[6], "Exe: /usr/bin/python3  Cwd: /srv/app")
        self.assertEqual(lines[7], "Open files (3):")
        self.assertEqual(
            lines[8:],
            ["  0 -> /dev/null", "  1 -> pipe:[123]", "  3 -> socket:[456]"],
        )
        self.assertTrue(all(len(line) <= 120 for line in lines))

    def test_full_layout_contains_all_fields(self) -> None:
        proc, details = self._proc_and_details()
        lines = build_detail_lines(
            proc, details, uptime_s=12345.67, clk_tck=100, width=80, max_lines=25, compact=False
        )
        self.assertEqual(lines[0], "PID 11  worker")
        joined = "\n".join(lines)
        for expected in (
            "User: alice (1000)  Gid: 1000",
            "State: R (running)  Threads: 3  Nice: 5",
            "PPID: 10  Elapsed: 03:25:44",
            "CPU: 12.3%  MEM: 25.0%",
            "RSS: 1.50M  VSIZE: 1.00G",
            "VmPeak: 2048 kB  VmHWM: 1500 kB",
            "VmSwap: 64 kB  IO: read 4K write 8K",
            "Cmd: python3 -m alpha --flag",
            "Exe: /usr/bin/python3",
            "Cwd: /srv/app",
            "Open files (3):",
            "  0 -> /dev/null",
            "  1 -> pipe:[123]",
            "  3 -> socket:[456]",
        ):
            self.assertIn(expected, joined)
        self.assertTrue(all(len(line) <= 80 for line in lines))

    def test_fd_list_is_truncated_with_more_marker(self) -> None:
        proc, details = self._proc_and_details()
        details.fds = tuple(FdInfo(i, f"/dev/fd{i}") for i in range(1, 6))
        lines = build_detail_lines(
            proc, details, uptime_s=100.0, clk_tck=100, width=80, max_lines=10, compact=True
        )
        self.assertEqual(len(lines), 10)
        self.assertEqual(lines[7], "Open files (5):")
        self.assertEqual(lines[8], "  1 -> /dev/fd1")
        self.assertEqual(lines[9], "  ... and 4 more")

    def test_single_remaining_line_uses_count_message(self) -> None:
        proc, details = self._proc_and_details()
        lines = build_detail_lines(
            proc, details, uptime_s=100.0, clk_tck=100, width=80, max_lines=8, compact=True
        )
        self.assertEqual(lines[-1], "Open files: 3 (expand terminal to list)")

    def test_no_fds_and_fd_error(self) -> None:
        proc, details = self._proc_and_details()
        details.fds = ()
        lines = build_detail_lines(
            proc, details, uptime_s=100.0, clk_tck=100, width=80, max_lines=20, compact=True
        )
        self.assertIn("Open files: none", lines)

        details.fds = ()
        details.fds_error = "permission denied"
        lines = build_detail_lines(
            proc, details, uptime_s=100.0, clk_tck=100, width=80, max_lines=20, compact=True
        )
        self.assertIn("Open files: permission denied", lines)

    def test_details_none_falls_back_to_process_info(self) -> None:
        proc, _details = self._proc_and_details()
        lines = build_detail_lines(
            proc, None, uptime_s=100.0, clk_tck=100, width=80, max_lines=20, compact=True
        )
        joined = "\n".join(lines)
        self.assertIn("Exe: /usr/bin/python3  Cwd: /srv/app", joined)
        self.assertIn("Open files: (details unavailable)", joined)
        self.assertIn("VmPeak: -  VmHWM: -  VmSwap: -", joined)

    def test_tiny_pane_limits_and_zero_sizes(self) -> None:
        proc, details = self._proc_and_details()
        self.assertEqual(
            build_detail_lines(proc, details, 100.0, 100, 80, 0, compact=True), []
        )
        self.assertEqual(
            build_detail_lines(proc, details, 100.0, 100, 0, 10, compact=True), []
        )
        lines = build_detail_lines(
            proc, details, 100.0, 100, 80, 2, compact=True
        )
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], "PID 11  worker")

    def test_elapsed_unknown_without_uptime(self) -> None:
        proc, details = self._proc_and_details()
        lines = build_detail_lines(
            proc, details, uptime_s=0.0, clk_tck=100, width=80, max_lines=20, compact=True
        )
        self.assertIn("Elapsed: ?", lines[2])

    def test_control_characters_are_sanitized_and_lines_truncated(self) -> None:
        proc, details = self._proc_and_details()
        proc = make_process(
            99,
            comm="evil\x1b[2Jname",
            cmdline=("echo", "\x1b[31mred", "x" * 200),
            exe="/tmp/x\x1b",
            cwd="/a\nb",
        )
        details = ProcessDetails(
            pid=99,
            starttime=100,
            status={"Gid": "not-a-number"},
            exe="/tmp/x\x1b",
            cwd="/a\nb",
            fds=(FdInfo(5, "/tmp/\x1b[0m"),),
        )
        lines = build_detail_lines(
            proc, details, uptime_s=100.0, clk_tck=100, width=40, max_lines=20, compact=True
        )
        joined = "\n".join(lines)
        self.assertNotIn("\x1b", joined)
        self.assertNotIn("\n", lines[0])
        self.assertIn("PID 99  evil?[2Jname", lines[0])
        self.assertEqual(lines[1].split("Gid: ")[1].split()[0], "?")
        self.assertIn("?[31mred", joined)
        self.assertIn("?[0m", joined)
        self.assertTrue(all(len(line) <= 40 for line in lines))
        self.assertTrue(lines[5].endswith("\u2026") or lines[5].endswith("~"))
        self.assertIn("/a b", joined)

    def test_ascii_mode_uses_tilde_ellipsis_and_replaces_unicode(self) -> None:
        proc, details = self._proc_and_details()
        proc = make_process(
            99,
            comm="caf\u00e9",
            cmdline=("caf\u00e9", "x" * 200),
            exe="/tmp/caf\u00e9",
            cwd="/",
        )
        lines = build_detail_lines(
            proc,
            details,
            uptime_s=100.0,
            clk_tck=100,
            width=30,
            max_lines=20,
            compact=True,
            ascii_only=True,
        )
        joined = "\n".join(lines)
        self.assertIn("caf?", joined)
        self.assertNotIn("\u00e9", joined)
        self.assertNotIn("\u2026", joined)
        self.assertTrue(any(line.endswith("~") for line in lines if line.startswith("Cmd:")))


class TuiStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeProcfs()
        self.addCleanup(self.fake.cleanup)
        self.fake.add_process(
            1,
            comm="init",
            ppid=0,
            uid=0,
            threads=1,
            rss_kb=1000,
            state="S",
            starttime=100,
            cmdline=("/sbin/init",),
            exe="/sbin/init",
            cwd="/",
        )
        for fd, target in ((0, "/dev/null"), (1, "/dev/null"), (2, "/dev/null")):
            self.fake.add_fd(1, fd, target)
        self.fake.add_process(
            2, comm="kthreadd", ppid=0, uid=0, threads=1, rss_kb=0, starttime=110, cmdline=None
        )
        self.fake.add_process(
            10,
            comm="sshd",
            ppid=1,
            uid=0,
            threads=2,
            rss_kb=2048,
            starttime=120,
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
            starttime=130,
            utime=10,
            cmdline=("python3", "-m", "alpha", "--flag"),
            exe="/usr/bin/python3",
            cwd="/srv/app",
            io={"read_bytes": 4096, "write_bytes": 8192},
        )
        for fd, target in ((0, "/dev/null"), (1, "pipe:[1]"), (3, "socket:[2]")):
            self.fake.add_fd(11, fd, target)
        self.fake.add_process(
            12,
            comm="alpha-helper",
            ppid=10,
            uid=0,
            threads=1,
            rss_kb=1024,
            starttime=140,
            cmdline=("/bin/sh", "-c", "sleep 100"),
        )
        self.fake.add_process(
            13,
            comm="kthread",
            ppid=999,
            uid=0,
            threads=1,
            rss_kb=0,
            vsize_kb=0,
            state="I",
            starttime=150,
            cmdline=None,
        )
        self.fake.add_process(
            20,
            comm="cron",
            ppid=1,
            uid=0,
            threads=1,
            rss_kb=512,
            starttime=160,
            cmdline=("/usr/sbin/cron", "-f"),
        )

    def make_app(self, **overrides) -> ProcmonTUI:
        sampler = Sampler(self.fake.proc_root, clk_tck=100)
        snapshot = sampler.sample()
        return ProcmonTUI(_args(self.fake, **overrides), sampler, snapshot, ascii_mode=True)

    @staticmethod
    def pids(app: ProcmonTUI):
        return [row.process.pid for row in app.rows]

    def test_initial_state_and_details(self) -> None:
        app = self.make_app()
        self.assertEqual(self.pids(app), [1, 2, 10, 11, 12, 13, 20])
        self.assertEqual(app.selected_pid, 1)
        self.assertEqual(app.sort_key, "cpu")
        self.assertFalse(app.tree)
        self.assertEqual(app.mode, "normal")
        self.assertIsNotNone(app.details)
        assert app.details is not None
        self.assertEqual(app.details.pid, 1)
        self.assertEqual([fd.fd for fd in app.details.fds], [0, 1, 2])

    def test_sort_keys_and_selection_preservation(self) -> None:
        app = self.make_app()
        self.assertFalse(app._handle_key(ord("m")))
        self.assertEqual(app.sort_key, "mem")
        self.assertEqual(self.pids(app), [11, 10, 12, 1, 20, 2, 13])
        self.assertEqual(app.selected_pid, 1)
        self.assertEqual(app.message, "Sorted by memory")

        app._handle_key(ord("p"))
        self.assertEqual(self.pids(app), [1, 2, 10, 11, 12, 13, 20])
        self.assertEqual(app.selected_pid, 1)

        app._handle_key(ord("n"))
        self.assertEqual(self.pids(app), [12, 20, 1, 13, 2, 10, 11])
        self.assertEqual(app.selected_pid, 1)
        self.assertEqual(app.selected_index, 2)
        self.assertEqual(app.message, "Sorted by name")

        app._handle_key(ord("c"))
        self.assertEqual(app.sort_key, "cpu")
        self.assertEqual(self.pids(app), [1, 2, 10, 11, 12, 13, 20])
        self.assertEqual(app.selected_pid, 1)
        self.assertEqual(app.message, "Sorted by CPU%")

    def test_tree_toggle_and_prefixes(self) -> None:
        app = self.make_app()
        app._handle_key(ord("t"))
        self.assertTrue(app.tree)
        self.assertEqual(self.pids(app), [1, 10, 11, 12, 20, 2, 13])
        self.assertEqual(
            [row.prefix for row in app.rows],
            ["", "|- ", "|  |- ", "|  `- ", "`- ", "", ""],
        )
        self.assertEqual(app.selected_pid, 1)
        self.assertEqual(app.message, "Tree view on")
        app._handle_key(ord("t"))
        self.assertFalse(app.tree)
        self.assertEqual(self.pids(app), [1, 2, 10, 11, 12, 13, 20])
        self.assertEqual(app.message, "Tree view off")

    def test_tree_toggle_preserves_selected_pid(self) -> None:
        app = self.make_app(sort="pid")
        app._move_to(3)  # PID 11
        self.assertEqual(app.selected_pid, 11)
        app._handle_key(ord("t"))
        self.assertEqual(app.selected_pid, 11)
        self.assertEqual(app.rows[app.selected_index].process.pid, 11)
        self.assertEqual(app.rows[app.selected_index].prefix, "|  |- ")

    def test_selection_navigation_and_detail_refresh(self) -> None:
        app = self.make_app()
        app._handle_key(ord("p"))
        import curses

        app._handle_key(curses.KEY_END)
        self.assertEqual(app.selected_pid, 20)
        assert app.details is not None
        self.assertEqual(app.details.pid, 20)

        app._handle_key(curses.KEY_UP)
        self.assertEqual(app.selected_pid, 13)
        app._handle_key(curses.KEY_DOWN)
        self.assertEqual(app.selected_pid, 20)
        app._handle_key(curses.KEY_HOME)
        self.assertEqual(app.selected_pid, 1)
        app._handle_key(curses.KEY_NPAGE)
        self.assertEqual(app.selected_pid, 20)  # clamped to last row
        app._handle_key(curses.KEY_PPAGE)
        self.assertEqual(app.selected_pid, 1)  # clamped to first row

        app._handle_key(curses.KEY_DOWN)
        app._handle_key(curses.KEY_DOWN)
        app._handle_key(curses.KEY_DOWN)
        self.assertEqual(app.selected_pid, 11)
        assert app.details is not None
        self.assertEqual(app.details.pid, 11)
        self.assertEqual([fd.fd for fd in app.details.fds], [0, 1, 3])
        self.assertEqual(app.details.io["read_bytes"], 4096)

    def test_filter_incremental_confirm_edit_backspace_and_cancel(self) -> None:
        app = self.make_app()
        app._handle_key(ord("/"))
        self.assertEqual(app.mode, "filter")
        self.assertEqual(app.filter_before_edit, "")
        for ch in "ALPHA":
            app._handle_key(ord(ch))
        self.assertEqual(app.filter_text, "ALPHA")
        self.assertEqual(self.pids(app), [11, 12])
        self.assertEqual(app.selected_pid, 11)
        assert app.details is not None
        self.assertEqual(app.details.pid, 11)

        app._handle_key(127)  # Backspace
        self.assertEqual(app.filter_text, "ALPH")
        self.assertEqual(self.pids(app), [11, 12])
        self.assertEqual(app.mode, "filter")
        app._handle_key(10)  # Enter confirms
        self.assertEqual(app.mode, "normal")
        self.assertEqual(app.filter_text, "ALPH")

        # A second edit starts from the confirmed filter.
        app._handle_key(ord("/"))
        self.assertEqual(app.filter_before_edit, "ALPH")
        app._handle_key(ord("x"))
        self.assertEqual(app.filter_text, "ALPHx")
        self.assertEqual(self.pids(app), [])
        self.assertIsNone(app.selected_pid)
        self.assertIsNone(app.details)
        app._handle_key(27)  # Esc cancels and restores the previous filter
        self.assertEqual(app.mode, "normal")
        self.assertEqual(app.filter_text, "ALPH")
        self.assertEqual(self.pids(app), [11, 12])

        # Ctrl-U clears the in-progress filter; Esc then restores "ALPH".
        app._handle_key(ord("/"))
        app._handle_key(21)
        self.assertEqual(app.filter_text, "")
        self.assertEqual(len(app.rows), 7)
        app._handle_key(27)
        self.assertEqual(app.filter_text, "ALPH")
        self.assertEqual(self.pids(app), [11, 12])

        # Esc in normal mode clears a confirmed filter.
        app._handle_key(13)  # KEY_ENTER via Enter bytes
        self.assertEqual(app.mode, "normal")
        app._handle_key(27)
        self.assertEqual(app.filter_text, "")
        self.assertEqual(len(app.rows), 7)
        self.assertEqual(app.message, "Filter cleared")

    def test_filter_edit_with_enter_variants(self) -> None:
        for confirm_key in (10, 13):
            with self.subTest(confirm_key=confirm_key):
                app = self.make_app()
                app._handle_key(ord("/"))
                for ch in "cronz":
                    app._handle_key(ord(ch))
                self.assertEqual(app.filter_text, "cronz")
                app._handle_key(confirm_key)
                self.assertEqual(app.mode, "normal")
                self.assertEqual(self.pids(app), [])

    def test_filter_ignores_non_printable_keys(self) -> None:
        app = self.make_app()
        app._handle_key(ord("/"))
        before = app.filter_text
        for key in (ord("q"), 1, 200, 300, 0):
            app._handle_key(key)
            self.assertEqual(app.mode, "filter")  # 'q' is typed, not quit
        self.assertEqual(app.filter_text, before + "q")

    def test_escape_clears_pid_filter_from_cli(self) -> None:
        app = self.make_app(pid=11)
        self.assertEqual(self.pids(app), [11])
        self.assertEqual(app.selected_pid, 11)
        app._handle_key(27)
        self.assertIsNone(app.pid_filter)
        self.assertEqual(len(app.rows), 7)
        self.assertEqual(app.message, "Filter cleared")

    def test_tree_filter_keeps_ancestors(self) -> None:
        app = self.make_app(tree=True)
        self.assertEqual(self.pids(app), [1, 10, 11, 12, 20, 2, 13])
        app._handle_key(ord("/"))
        for ch in "alpha":
            app._handle_key(ord(ch))
        self.assertEqual(self.pids(app), [1, 10, 11, 12])
        self.assertEqual(app.tree, True)
        self.assertEqual(app.mode, "filter")

    def test_pause_and_resume(self) -> None:
        app = self.make_app()
        self.assertIn(1, app.sampler._previous)
        before = time.monotonic()
        app._handle_key(32)  # space pauses
        self.assertTrue(app.paused)
        self.assertEqual(app.message, "Paused")
        self.assertIn(1, app.sampler._previous, "pausing must not reset baseline")
        app._handle_key(32)  # space resumes
        self.assertFalse(app.paused)
        self.assertNotIn(1, app.sampler._previous, "resuming resets baseline")
        self.assertGreaterEqual(app._next_refresh, before)
        self.assertLessEqual(app._next_refresh, time.monotonic())
        self.assertEqual(app.message, "Resumed")

        app._handle_key(ord("P"))
        self.assertTrue(app.paused)
        app._handle_key(ord("P"))
        self.assertFalse(app.paused)

    def test_help_overlay_takes_any_key_without_quitting(self) -> None:
        app = self.make_app()
        self.assertFalse(app._handle_key(ord("?")))
        self.assertEqual(app.mode, "help")
        self.assertFalse(app._handle_key(ord("q")))
        self.assertEqual(app.mode, "normal")
        self.assertTrue(app._handle_key(ord("q")))
        self.assertTrue(app._handle_key(ord("Q")))
        self.assertTrue(app._handle_key(3))

    def test_kill_confirmation_cancel_and_execute(self) -> None:
        app = self.make_app()
        self.assertFalse(app._handle_key(ord("k")))
        self.assertEqual(app.mode, "confirm_kill")
        self.assertIsNotNone(app.pending_kill)
        assert app.pending_kill is not None
        self.assertEqual(app.pending_kill[:4], (1, 100, int(signal.SIGTERM), "SIGTERM"))
        self.assertFalse(app._handle_key(ord("n")))
        self.assertEqual(app.mode, "normal")
        self.assertIsNone(app.pending_kill)
        self.assertEqual(app.message, "Kill cancelled.")

        self.assertFalse(app._handle_key(ord("K")))
        self.assertEqual(app.mode, "confirm_kill")
        self.assertEqual(app.pending_kill[2], int(signal.SIGKILL))
        self.assertEqual(app.pending_kill[3], "SIGKILL")
        with mock.patch(
            "procmon.tui.send_signal", return_value=(True, "Sent SIGKILL to PID 1.")
        ) as send:
            self.assertFalse(app._handle_key(ord("y")))
            send.assert_called_once_with(self.fake.proc_root, 1, 100, int(signal.SIGKILL))
        self.assertEqual(app.mode, "normal")
        self.assertIsNone(app.pending_kill)
        self.assertEqual(app.message, "Sent SIGKILL to PID 1.")
        self.assertLessEqual(app._next_refresh, time.monotonic())

        # Non-'y' keys always cancel, including 'Y' is confirmation and other keys cancel.
        with mock.patch(
            "procmon.tui.send_signal", return_value=(True, "Sent SIGTERM to PID 1.")
        ) as send:
            app._handle_key(ord("k"))
            app._handle_key(ord("Y"))
            send.assert_called_once()
        with mock.patch("procmon.tui.send_signal") as send:
            app._handle_key(ord("k"))
            app._handle_key(ord("x"))
            send.assert_not_called()
            self.assertEqual(app.message, "Kill cancelled.")

    def test_kill_failure_message_and_no_selection(self) -> None:
        app = self.make_app()
        app._handle_key(ord("k"))
        with mock.patch(
            "procmon.tui.send_signal", return_value=(False, "Permission denied signalling PID 1.")
        ):
            app._handle_key(ord("y"))
        self.assertEqual(app.message, "Permission denied signalling PID 1.")
        self.assertEqual(app.mode, "normal")

        app.filter_text = "no-such-process"
        app._rebuild_rows(preserve=False)
        self.assertEqual(app.rows, [])
        self.assertFalse(app._handle_key(ord("k")))
        self.assertEqual(app.mode, "normal")
        self.assertIsNone(app.pending_kill)

    def test_unknown_keys_do_not_crash(self) -> None:
        app = self.make_app()
        for key in (-2, 0, ord("x"), ord("z"), 42, 1000):
            with self.subTest(key=key):
                self.assertFalse(app._handle_key(key))
        self.assertEqual(app.mode, "normal")
        self.assertEqual(self.pids(app), [1, 2, 10, 11, 12, 13, 20])

    def test_sample_error_keeps_previous_snapshot_and_sets_message(self) -> None:
        app = self.make_app()
        app.paused = False
        with mock.patch.object(app.sampler, "sample", side_effect=OSError("proc gone")):
            app._sample()
        self.assertEqual(len(app.rows), 7)
        self.assertIn("proc gone", app.message)
        self.assertEqual(app.selected_pid, 1)

    def test_sample_updates_rows_and_details(self) -> None:
        app = self.make_app()
        self.fake.rewrite_stat(11, utime=50)
        self.fake.add_process(30, comm="newproc", ppid=1, uid=0, cmdline=("new", "proc"))
        app._sample()
        self.assertEqual(len(app.rows), 8)
        self.assertIn(30, self.pids(app))
        self.assertEqual(app.selected_pid, 1)
        self.assertIsNotNone(app.details)


class TuiPtyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeProcfs()
        self.addCleanup(self.fake.cleanup)
        self.fake.add_process(
            1,
            comm="init",
            ppid=0,
            uid=0,
            threads=1,
            rss_kb=1000,
            state="S",
            starttime=100,
            cmdline=("/sbin/init",),
            exe="/sbin/init",
            cwd="/",
        )
        for fd, target in ((0, "/dev/null"), (1, "/dev/null"), (2, "/dev/null")):
            self.fake.add_fd(1, fd, target)
        self.fake.add_process(
            10,
            comm="sshd",
            ppid=1,
            uid=0,
            threads=2,
            rss_kb=2048,
            starttime=120,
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
            starttime=130,
            utime=10,
            cmdline=("python3", "-m", "alpha", "--flag"),
            exe="/usr/bin/python3",
            cwd="/srv/app",
            io={"read_bytes": 4096, "write_bytes": 8192},
        )
        for fd, target in ((0, "/dev/null"), (1, "pipe:[1]"), (3, "socket:[2]")):
            self.fake.add_fd(11, fd, target)
        self.fake.add_process(
            12,
            comm="alpha-helper",
            ppid=10,
            uid=0,
            threads=1,
            rss_kb=1024,
            starttime=140,
            cmdline=("/bin/sh", "-c", "sleep 100"),
        )
        self.fake.add_process(
            13,
            comm="kthread",
            ppid=999,
            uid=0,
            threads=1,
            rss_kb=0,
            vsize_kb=0,
            state="I",
            starttime=150,
            cmdline=None,
        )
        self.fake.add_process(
            20,
            comm="cron",
            ppid=1,
            uid=0,
            threads=1,
            rss_kb=512,
            starttime=160,
            cmdline=("/usr/sbin/cron", "-f"),
        )

    def spawn(self, *extra: str, rows: int = 24, cols: int = 100) -> PtySession:
        session = PtySession(
            ["--proc-root", self.fake.proc_root, "--interval", "0.15", *extra],
            rows=rows,
            cols=cols,
        )
        self.addCleanup(session.close)
        return session

    def wait_for(self, session: PtySession, needle: str, timeout: float = 8.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            session.pump(0.1)
            if needle in session.screen_text():
                return
            if session.proc.poll() is not None:
                # One more pump to collect trailing output/tracebacks.
                session.pump(0.1)
                self.fail(
                    f"TUI exited early with {session.proc.returncode} while waiting for "
                    f"{needle!r}; screen:\n{session.screen_text()}\n"
                    f"output tail:\n{session.text()[-3000:]}"
                )
        self.fail(
            f"timed out waiting for {needle!r}; screen:\n{session.screen_text()}\n"
            f"output tail:\n{session.text()[-3000:]}"
        )

    def wait_gone(self, session: PtySession, needle: str, timeout: float = 8.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            session.pump(0.1)
            if needle not in session.screen_text():
                return
            if session.proc.poll() is not None:
                self.fail(
                    f"TUI exited early with {session.proc.returncode} while waiting for "
                    f"{needle!r} to disappear; screen:\n{session.screen_text()}"
                )
        self.fail(
            f"timed out waiting for {needle!r} to disappear; screen:\n{session.screen_text()}"
        )

    def test_pty_interactions_resize_and_clean_exit(self) -> None:
        session = self.spawn()
        self.wait_for(session, "procmon")
        self.wait_for(session, "PID 1  init")
        self.wait_for(session, "Open files (3)")
        screen = session.screen_text()
        self.assertIn("python3 -m alpha --flag", screen)
        self.assertIn("/sbin/init", screen)
        self.assertIn("0 -> /dev/null", screen)
        self.assertIsNone(session.proc.poll())

        # Sort by memory, toggle tree, filter incrementally and confirm.
        session.send("m")
        self.wait_for(session, "Sorted by memory")
        session.send("t")
        self.wait_for(session, "Tree view on")
        screen = session.screen_text()
        self.assertIn("|  |- ", screen.replace("\u2502", "|").replace("\u251c", "|").replace("\u2514", "`").replace("\u2500", "-"))
        session.send("/")
        self.wait_for(session, "/_")
        session.send("alpha")
        self.wait_for(session, "/alpha_")
        screen = session.screen_text()
        # The live tree-filtered view keeps init, sshd and both matching processes.
        self.assertIn("PID 1  init", screen)
        session.send("\r")
        self.wait_for(session, "Filter: alpha")
        self.assertNotIn("Enter: apply", session.screen_text())

        # Help overlay opens, and any key closes it without quitting.
        session.send("?")
        self.wait_for(session, "procmon keys")
        self.wait_for(session, "Press any key to close")
        session.send("\r")
        self.wait_gone(session, "procmon keys")
        self.assertIsNone(session.proc.poll(), "help overlay key should not quit")

        # Pause and resume sampling.
        session.send(" ")
        self.wait_for(session, "PAUSED")
        session.send(" ")
        self.wait_gone(session, "PAUSED")
        self.wait_for(session, "Resumed")

        # Resize through a stacked layout, a tiny terminal, and back again.
        session.resize(16, 70)
        session.pump(0.4)
        self.wait_for(session, "procmon")
        self.assertIsNone(session.proc.poll())
        session.resize(5, 20)
        self.wait_for(session, "Terminal too small")
        session.resize(24, 120)
        session.pump(0.5)
        self.wait_for(session, "procmon")
        self.wait_for(session, "Filter: alpha")
        self.assertIsNone(session.proc.poll())

        # Arrow down (application-cursor sequence sent while keypad mode is on),
        # then open the kill confirmation for PID 10 and cancel it.
        session.send("\x1bOB")
        session.pump(0.25)
        session.send("k")
        self.wait_for(session, "Send SIGTERM to PID 10")
        self.assertIn("(sshd)", session.screen_text())
        self.assertIn("[y/N]", session.screen_text())
        session.send("n")
        self.wait_for(session, "Kill cancelled.")
        self.assertIsNone(session.proc.poll())

        session.send("q")
        code = session.wait(10.0)
        text = session.text()
        self.assertEqual(code, 0, text[-3000:])
        self.assertNotIn("Traceback", text)
        self.assertNotIn("terminal error", text)

    def test_pty_filter_escape_help_and_quit(self) -> None:
        session = self.spawn("--no-color", rows=30, cols=90)
        self.wait_for(session, "procmon")
        self.wait_for(session, "PID 1  init")
        self.wait_for(session, "Open files (3)")

        session.send("/")
        self.wait_for(session, "/_")
        session.send("zzz-no-match")
        self.wait_for(session, "/zzz-no-match_")
        self.wait_for(session, "No matching processes.")
        self.assertIn("(no process selected)", session.screen_text())
        session.send("\x1b")  # Esc cancels the filter edit
        self.wait_gone(session, "No matching processes.")
        self.wait_gone(session, "zzz-no-match")
        self.wait_for(session, "PID 1  init")
        self.assertIsNone(session.proc.poll())

        session.send("?")
        self.wait_for(session, "procmon keys")
        session.send(" ")  # any key closes help (does not toggle pause)
        self.wait_gone(session, "procmon keys")
        self.assertIsNone(session.proc.poll())

        session.send("q")
        code = session.wait(10.0)
        text = session.text()
        self.assertEqual(code, 0, text[-3000:])
        self.assertNotIn("Traceback", text)
        self.assertNotIn("terminal error", text)
        # --no-color must not emit the SGR colour sequences procmon uses.
        for code_seq in ("\x1b[31m", "\x1b[32m", "\x1b[33m", "\x1b[35m", "\x1b[36m"):
            self.assertNotIn(code_seq, text)

    def test_pty_signals_restore_terminal_and_exit_zero(self) -> None:
        for how in ("sigterm", "ctrl-c"):
            with self.subTest(how=how):
                session = self.spawn()
                self.wait_for(session, "procmon")
                if how == "sigterm":
                    os.kill(session.proc.pid, signal.SIGTERM)
                else:
                    session.send(b"\x03")  # Ctrl-C generates SIGINT on the pty
                code = session.wait(8.0)
                raw = session.text()
                self.assertEqual(code, 0, raw[-2000:])
                self.assertNotIn("Traceback", raw)
                # curses.wrapper left the alternate screen, restored the cursor
                # and disabled application keypad mode.
                self.assertIn("\x1b[?1049l", raw)
                self.assertIn("\x1b[?25h", raw)

    def test_pty_ascii_help_and_minimum_size(self) -> None:
        session = self.spawn("--ascii", "--no-color", rows=12, cols=50)
        self.wait_for(session, "procmon")
        self.wait_for(session, "PID 1  init")
        screen = session.screen_text()
        for glyph in ("\u251c", "\u2514", "\u2502", "\u2500", "\u2026", "\u2588"):
            self.assertNotIn(glyph, screen)
        self.assertIsNone(session.proc.poll())
        session.send("?")
        self.wait_for(session, "procmon keys")
        session.send("\r")
        self.wait_gone(session, "procmon keys")
        session.pump(0.2)
        self.assertIsNone(session.proc.poll())
        session.send("q")
        code = session.wait(10.0)
        text = session.text()
        self.assertEqual(code, 0, text[-3000:])
        self.assertNotIn("Traceback", text)


if __name__ == "__main__":
    unittest.main()
