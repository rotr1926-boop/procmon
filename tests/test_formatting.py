"""Tests for display formatting, sanitization, tables and JSON payloads."""

from __future__ import annotations

import json
import math
import re
import unittest

from procmon import __version__
from procmon.formatting import (
    display_command,
    format_percent,
    format_summary_line,
    format_table,
    format_uptime,
    human_bytes,
    human_size,
    memory_bar,
    render_once,
    sanitize_text,
    snapshot_to_dict,
    state_text,
    truncate_text,
)
from procmon.model import DisplayRow, Snapshot, SystemSummary
from procmon.tree import build_display_rows
from tests.helpers import make_process

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _snapshot(processes=(), **summary_kwargs) -> Snapshot:
    summary = SystemSummary(
        **{
            "load1": 0.5,
            "load5": 0.25,
            "load15": 0.3,
            "uptime_s": 90061.0,
            "mem_total_kb": 4 * 1024 * 1024,
            "mem_available_kb": 3 * 1024 * 1024,
            "mem_used_kb": 1 * 1024 * 1024,
            "mem_used_percent": 25.0,
            "process_count": len(processes),
            "thread_count": sum(p.threads for p in processes),
            **summary_kwargs,
        }
    )
    return Snapshot(wall_time=1700000000.0, summary=summary, processes=list(processes))


class SanitizeTests(unittest.TestCase):
    def test_plain_text_and_spaces_preserved(self) -> None:
        self.assertEqual(sanitize_text("hello world"), "hello world")
        self.assertEqual(sanitize_text("caf\u00e9 \u2603"), "caf\u00e9 \u2603")
        self.assertEqual(sanitize_text(None), "")
        self.assertEqual(sanitize_text(12345), "12345")

    def test_control_characters_and_escape_sequences_are_neutralized(self) -> None:
        hostile = "a\x1b[31mred\nline\tcol\r\x7f\x9b\udcff"
        cleaned = sanitize_text(hostile)
        self.assertEqual(cleaned, "a?[31mred line col ???")
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertTrue(all(ch.isprintable() for ch in cleaned))

    def test_ascii_only_replaces_non_ascii(self) -> None:
        self.assertEqual(sanitize_text("caf\u00e9 \u2603 x", ascii_only=True), "caf? ? x")
        self.assertEqual(sanitize_text("plain", ascii_only=True), "plain")

    def test_max_len_truncates_after_sanitizing(self) -> None:
        self.assertEqual(sanitize_text("abcdef", max_len=3), "abc")
        self.assertEqual(sanitize_text("a\tb\nc", max_len=4), "a b ")
        self.assertEqual(sanitize_text("a\tb\nc", max_len=5), "a b c")
        self.assertEqual(sanitize_text("abc", max_len=0), "")

    def test_truncate_text(self) -> None:
        self.assertEqual(truncate_text("hello", 5), "hello")
        self.assertEqual(truncate_text("hello", 10), "hello")
        self.assertEqual(truncate_text("hello world", 8), "hello w\u2026")
        self.assertEqual(truncate_text("hello world", 8, ascii_only=True), "hello w~")
        self.assertEqual(truncate_text("hello", 1), "\u2026")
        self.assertEqual(truncate_text("hello", 1, ascii_only=True), "~")
        self.assertEqual(truncate_text("hello", 0), "")


class SizeAndTimeFormattingTests(unittest.TestCase):
    def test_human_size(self) -> None:
        cases = {
            0: "0B",
            0.5: "512B",
            1: "1K",
            512: "512K",
            1023: "1023K",
            1024: "1.00M",
            1536: "1.50M",
            10 * 1024: "10.0M",
            100 * 1024: "100M",
            1024 * 1024: "1.00G",
            1024 * 1024 * 1024: "1.00T",
            1024 ** 4: "1.00P",
            1024 ** 5: "1.00E",
            -5: "0B",
            float("nan"): "0B",
            float("inf"): "0B",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(human_size(value), expected)

    def test_human_size_bad_input(self) -> None:
        self.assertEqual(human_size("oops"), "0B")  # type: ignore[arg-type]
        self.assertEqual(human_size(None), "0B")  # type: ignore[arg-type]

    def test_human_bytes(self) -> None:
        self.assertEqual(human_bytes(0), "0B")
        self.assertEqual(human_bytes(512), "512B")
        self.assertEqual(human_bytes(1024), "1K")
        self.assertEqual(human_bytes(4096), "4K")
        self.assertEqual(human_bytes(1536 * 1024), "1.50M")
        self.assertEqual(human_bytes("bad"), "0B")  # type: ignore[arg-type]

    def test_format_percent(self) -> None:
        self.assertEqual(format_percent(0), "0.0")
        self.assertEqual(format_percent(12.36), "12.4")
        self.assertEqual(format_percent(100), "100.0")
        self.assertEqual(format_percent(1234.56), "1234.6")
        self.assertEqual(format_percent(float("nan")), "0.0")
        self.assertEqual(format_percent(float("inf")), "0.0")
        self.assertEqual(format_percent("bad"), "0.0")  # type: ignore[arg-type]

    def test_format_uptime(self) -> None:
        cases = {
            0: "00:00:00",
            59: "00:00:59",
            60: "00:01:00",
            3600: "01:00:00",
            86399: "23:59:59",
            86400: "1d 00:00:00",
            90061: "1d 01:01:01",
            900000: "10d 10:00:00",
            -10: "00:00:00",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(format_uptime(value), expected)
        self.assertEqual(format_uptime("bad"), "00:00:00")  # type: ignore[arg-type]

    def test_memory_bar(self) -> None:
        self.assertEqual(memory_bar(0, 10), "\u2591" * 10)
        self.assertEqual(memory_bar(50, 10), "\u2588" * 5 + "\u2591" * 5)
        self.assertEqual(memory_bar(100, 10), "\u2588" * 10)
        self.assertEqual(memory_bar(150, 10), "\u2588" * 10)
        self.assertEqual(memory_bar(-5, 10), "\u2591" * 10)
        self.assertEqual(memory_bar(50, 6, unicode=False), "###---")
        self.assertEqual(memory_bar(50, 0), "")
        self.assertEqual(memory_bar(33.3, 10), "\u2588" * 3 + "\u2591" * 7)
        self.assertEqual(memory_bar("bad", 4), "\u2591" * 4)  # type: ignore[arg-type]


class CommandAndStateTests(unittest.TestCase):
    def test_display_command_cmdline(self) -> None:
        proc = make_process(1, comm="python3", cmdline=("/usr/bin/python3", "-m", "svc"))
        self.assertEqual(display_command(proc), "/usr/bin/python3 -m svc")

    def test_display_command_fallback_for_kernel_threads(self) -> None:
        proc = make_process(2, comm="kworker/0:1", cmdline=())
        self.assertEqual(display_command(proc), "[kworker/0:1]")

    def test_display_command_fallback_when_cmdline_is_blank(self) -> None:
        proc = make_process(3, comm="empty", cmdline=("",))
        self.assertEqual(display_command(proc), "[empty]")
        proc = make_process(4, comm="spaces", cmdline=("   ",))
        self.assertEqual(display_command(proc), "[spaces]")

    def test_display_command_sanitizes_and_ascii_mode(self) -> None:
        proc = make_process(5, comm="x", cmdline=("echo", "\x1b[31mred", "caf\u00e9"))
        self.assertEqual(display_command(proc), "echo ?[31mred caf\u00e9")
        self.assertEqual(display_command(proc, ascii_only=True), "echo ?[31mred caf?")

    def test_state_text(self) -> None:
        self.assertEqual(state_text("R"), "R (running)")
        self.assertEqual(state_text("Z"), "Z (zombie)")
        self.assertEqual(state_text("S"), "S (sleeping)")
        self.assertEqual(state_text("?"), "? (unknown)")


class TableAndSummaryTests(unittest.TestCase):
    def _rows(self):
        p1 = make_process(
            42,
            comm="init",
            user="root",
            state="R",
            cpu_percent=12.34,
            mem_percent=2.5,
            rss_kb=1536,
            cmdline=("/sbin/init", "--foo"),
        )
        p2 = make_process(
            100,
            comm="worker",
            user="alice",
            state="S",
            cpu_percent=0.0,
            mem_percent=10.0,
            rss_kb=512 * 1024,
            cmdline=("python3", "app.py"),
        )
        return [
            DisplayRow(process=p1, prefix="", depth=0),
            DisplayRow(process=p2, prefix="`- ", depth=1),
        ]

    def test_format_table_columns_and_alignment(self) -> None:
        rows = self._rows()
        text = format_table(rows, ascii_only=True, color=False)
        self.assertNotIn("\x1b", text)
        lines = text.splitlines()
        self.assertEqual(len(lines), 3)
        header, row1, row2 = lines
        self.assertEqual(header.split(), ["PID", "USER", "CPU%", "MEM%", "RSS", "STATE", "COMMAND"])
        self.assertEqual(row1.split(), ["42", "root", "12.3", "2.5", "1.50M", "R", "/sbin/init", "--foo"])
        self.assertEqual(row2.split(), ["100", "alice", "0.0", "10.0", "512M", "S", "`-", "python3", "app.py"])
        # Column edges line up with the header: PID right-aligned, others left.
        self.assertEqual(
            header.index("PID") + len("PID"), lines[1].index("42") + len("42")
        )
        for token, value in (("USER", "root"), ("STATE", "R"), ("COMMAND", "/sbin/init")):
            self.assertEqual(header.index(token), lines[1].index(value))
        self.assertTrue(row1.endswith("/sbin/init --foo"))
        self.assertIn("`- python3 app.py", row2)

    def test_format_table_color_only_adds_ansi(self) -> None:
        rows = self._rows()
        plain = format_table(rows, ascii_only=True, color=False)
        colored = format_table(rows, ascii_only=True, color=True)
        self.assertIn("\x1b[", colored)
        self.assertEqual(ANSI_RE.sub("", colored), plain)

    def test_format_table_empty_rows_has_header_only(self) -> None:
        lines = format_table([]).splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("PID", lines[0])
        self.assertIn("COMMAND", lines[0])

    def test_format_table_unicode_tree_prefix(self) -> None:
        row = DisplayRow(process=make_process(7, comm="child", cmdline=("child",)), prefix="\u2514\u2500 ", depth=1)
        text = format_table([row], ascii_only=False)
        self.assertIn("\u2514\u2500 child", text)

    def test_format_summary_line(self) -> None:
        snapshot = _snapshot(processes=[make_process(1, threads=2), make_process(2, threads=3)])
        line = format_summary_line(snapshot)
        self.assertEqual(
            line,
            f"procmon {__version__} | load 0.50 0.25 0.30 | uptime 1d 01:01:01 | "
            "tasks 2 (5 threads) | mem 1.00G / 4.00G (25.0%)",
        )
        self.assertNotIn("\x1b", line)

    def test_format_summary_line_shown_and_color(self) -> None:
        snapshot = _snapshot(process_count=10, thread_count=20)
        self.assertIn("| shown 3", format_summary_line(snapshot, shown=3))
        self.assertNotIn("shown 10", format_summary_line(snapshot, shown=10))
        colored = format_summary_line(snapshot, color=True)
        self.assertIn("\x1b[", colored)
        self.assertEqual(ANSI_RE.sub("", colored), format_summary_line(snapshot))

    def test_render_once(self) -> None:
        procs = [make_process(1, comm="init", threads=2, cmdline=("/sbin/init",))]
        snapshot = _snapshot(processes=procs, process_count=5, thread_count=9)
        rows = build_display_rows(procs)
        output = render_once(snapshot, rows)
        self.assertTrue(output.endswith("\n"))
        self.assertIn(f"procmon {__version__}", output)
        self.assertIn("/sbin/init", output)
        self.assertNotIn("shown", output)
        filtered = render_once(snapshot, rows, filtered=True)
        self.assertIn("shown 1", filtered)


class JsonPayloadTests(unittest.TestCase):
    def test_schema_and_values(self) -> None:
        procs = [
            make_process(
                42,
                comm="init",
                ppid=0,
                user="root",
                uid=0,
                threads=2,
                rss_kb=1536,
                vsize_kb=8192,
                cpu_percent=12.346,
                mem_percent=2.5,
                cmdline=("/sbin/init",),
                exe="/sbin/init",
                cwd="/",
                starttime=5,
                utime_ticks=10,
                stime_ticks=20,
                nice=-1,
            ),
            make_process(
                43,
                ppid=42,
                comm="child",
                user="alice",
                uid=1000,
                threads=1,
                rss_kb=512,
                vsize_kb=4096,
                cpu_percent=0.0,
                mem_percent=0.01,
                cmdline=("child",),
            ),
        ]
        snapshot = _snapshot(processes=procs, process_count=2, thread_count=3)
        rows = build_display_rows(procs, sort_key="cpu", tree=True)
        payload = snapshot_to_dict(
            snapshot,
            rows,
            proc_root="/proc",
            sort_key="cpu",
            tree=True,
            query="",
            pid_filter=None,
        )
        self.assertEqual(
            set(payload),
            {
                "tool",
                "version",
                "timestamp",
                "proc_root",
                "sort",
                "tree",
                "filter",
                "pid",
                "summary",
                "counts",
                "processes",
            },
        )
        self.assertEqual(payload["tool"], "procmon")
        self.assertEqual(payload["version"], __version__)
        self.assertEqual(payload["timestamp"], 1700000000.0)
        self.assertEqual(payload["sort"], "cpu")
        self.assertTrue(payload["tree"])
        self.assertEqual(payload["counts"], {"total": 2, "shown": 2})

        summary = payload["summary"]
        self.assertEqual(
            set(summary),
            {
                "loadavg",
                "uptime_seconds",
                "mem_total_kb",
                "mem_available_kb",
                "mem_used_kb",
                "mem_used_percent",
                "process_count",
                "thread_count",
            },
        )
        self.assertEqual(summary["loadavg"], [0.5, 0.25, 0.3])
        self.assertEqual(summary["process_count"], 2)
        self.assertEqual(summary["thread_count"], 3)

        self.assertEqual([p["pid"] for p in payload["processes"]], [42, 43])
        self.assertEqual([p["depth"] for p in payload["processes"]], [0, 1])
        first = payload["processes"][0]
        self.assertEqual(
            set(first),
            {
                "pid",
                "ppid",
                "comm",
                "state",
                "uid",
                "user",
                "cpu_percent",
                "mem_percent",
                "rss_kb",
                "vsize_kb",
                "threads",
                "nice",
                "starttime",
                "utime_ticks",
                "stime_ticks",
                "cmdline",
                "exe",
                "cwd",
                "depth",
            },
        )
        self.assertEqual(first["ppid"], 0)
        self.assertEqual(first["comm"], "init")
        self.assertEqual(first["uid"], 0)
        self.assertEqual(first["user"], "root")
        self.assertEqual(first["cpu_percent"], 12.35)
        self.assertEqual(first["mem_percent"], 2.5)
        self.assertEqual(first["rss_kb"], 1536)
        self.assertEqual(first["vsize_kb"], 8192)
        self.assertEqual(first["threads"], 2)
        self.assertEqual(first["nice"], -1)
        self.assertEqual(first["starttime"], 5)
        self.assertEqual(first["utime_ticks"], 10)
        self.assertEqual(first["stime_ticks"], 20)
        self.assertEqual(first["cmdline"], ["/sbin/init"])
        self.assertEqual(first["exe"], "/sbin/init")
        self.assertEqual(first["cwd"], "/")
        self.assertIsNone(payload["processes"][1]["exe"])

    def test_non_finite_and_hostile_values_are_made_safe(self) -> None:
        proc = make_process(
            9,
            comm="bad\x1b[2Jname\udcff",
            user="u\nser",
            cmdline=("run", "\x1b[31mred"),
            exe="/tmp/x\x1b",
            cwd=None,
            cpu_percent=float("nan"),
            mem_percent=float("inf"),
            starttime=1,
        )
        snapshot = _snapshot(
            processes=[proc],
            load1=float("nan"),
            load5=float("inf"),
            load15=-float("inf"),
            uptime_s=float("nan"),
            mem_used_percent=float("nan"),
        )
        payload = snapshot_to_dict(
            snapshot,
            [DisplayRow(process=proc)],
            proc_root="/proc",
            query="a\x1b[0m",
        )
        text = json.dumps(payload, allow_nan=False)
        parsed = json.loads(text)
        self.assertIsInstance(text, str)
        self.assertEqual(parsed["summary"]["loadavg"], [0.0, 0.0, 0.0])
        self.assertEqual(parsed["summary"]["uptime_seconds"], 0.0)
        self.assertEqual(parsed["summary"]["mem_used_percent"], 0.0)
        process = parsed["processes"][0]
        self.assertEqual(process["cpu_percent"], 0.0)
        self.assertEqual(process["mem_percent"], 0.0)
        self.assertEqual(process["comm"], "bad?[2Jname?")
        self.assertEqual(process["user"], "u ser")
        self.assertEqual(process["cmdline"], ["run", "?[31mred"])
        self.assertEqual(process["exe"], "/tmp/x?")
        self.assertIsNone(process["cwd"])
        self.assertEqual(parsed["filter"], "a?[0m")
        for value in (process["comm"], process["user"], process["exe"]):
            self.assertNotIn("\x1b", value)
            self.assertTrue(all(ch.isprintable() for ch in value))
        self.assertTrue(math.isfinite(parsed["timestamp"]))


if __name__ == "__main__":
    unittest.main()
