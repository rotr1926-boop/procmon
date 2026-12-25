# procmon

[![CI](https://github.com/rotr1926-boop/procmon/actions/workflows/ci.yml/badge.svg)](https://github.com/rotr1926-boop/procmon/actions/workflows/ci.yml)

`procmon` is a small, htop-style process monitor for Linux with an interactive
curses UI and scriptable one-shot output. It reads `/proc` directly, uses only
the Python standard library, and has no runtime dependencies — no `ps`, no
`psutil`, no compiled extension modules.

It is meant to be the "just enough" process monitor: quick to start, nice to
look at, safe around hostile or disappearing processes, and fully testable
against fixture procfs trees instead of the live system.

```text
procmon 0.1.0 | load 0.42 0.38 0.31 | up 2d 03:05:42 | tasks 13 (72 thr)
Mem [█████████░░░░░░░░░░░] 7.00G/16.0G (43.8%)
 PID USER CPU% MEM%   RSS STATE COMMAND                       │PID 1188  python3
1920 dev  26.5 11.3 1.80G S     /usr/lib/firefox/firefox      │User: dev (1000)  Gid: 1000
1188 dev  79.5  2.9  471M R     /usr/bin/python3 -m procmon -…│State: R (running)  Threads: 4  Nice: 0
1510 root 13.3  0.8  128M S     /usr/lib/postgresql/16/bin/po…│PPID: 1  Elapsed: 2d 03:04:09
2288 dev  19.9  0.6 96.0M R     nvim procmon/tui.py           │CPU: 79.5%  MEM: 2.9%
 412 root  6.6  0.2 37.5M S     /usr/lib/systemd/systemd-jour…│RSS: 471M  VSIZE: 794M
 834 root  0.0  0.1 24.0M S     /usr/lib/NetworkManager       │VmPeak: 812560 kB  VmHWM: 482304 kB
1512 root  0.0  0.1 24.0M S     postgres: checkpointer        │VmSwap: 0 kB  IO: read 180K write 48K
1513 root  0.0  0.1 18.0M S     postgres: background writer   │Cmd: /usr/bin/python3 -m procmon --interval 1.0
1042 dev   0.0  0.1 15.5M S     /usr/bin/pipewire             │Exe: /usr/bin/python3
   1 root  0.0  0.1 11.6M S     /sbin/init                    │Cwd: /home/dev/projects/procmon
 615 root  0.0  0.1 9.00M S     sshd: /usr/bin/sshd -D [liste…│Open files (5):
2211 dev   0.0  0.0 6.00M S     -bash                         │  0 -> /dev/null
2401 root  0.0  0.0    0B I     [kworker/0:1]                 │  1 -> /dev/pts/4
                                                              │  2 -> /dev/pts/4
                                                              │  3 -> socket:[201712]
                                                              │  7 -> /home/dev/projects/procmon/procmon/tui.py
Sort: mem | View: flat | Shown: 13/13
q quit  c CPU  m mem  p PID  n name  t tree  / filter  Space pause  k TERM  K KILL  ? help
```

*(Actual screen capture with Unicode enabled and `--no-color`; the default
uses restrained colors for state, high CPU, and headers. The file descriptors
shown belong to the selected `python3` process.)*

## Features

- **Interactive curses UI**
  - process table with `PID`, `USER`, `CPU%`, `MEM%`, `RSS`, `STATE`, `COMMAND`
  - modeless-enough keys: sort by CPU/memory/PID/name, toggle a process tree,
    incremental filter, pause/resume, help overlay, quit
  - selection is kept by PID across refreshes, sorting and tree toggles
  - right-hand detail pane on wide terminals; stacked below the table on
    narrower ones, with an adaptive minimum
  - details: user/uid/gid, state, threads, nice, CPU%, MEM%, RSS, VSIZE,
    VmPeak, VmHWM, VmSwap, elapsed time, IO bytes, command line, executable,
    working directory, and the selected process's open file descriptors
  - safe signal sending: `k` = SIGTERM, `K` = SIGKILL, always asking `[y/N]`
- **Tree view**
  - built from `ppid`; orphans and self-parented processes become roots
  - cycles are broken deterministically, every process appears exactly once
  - Unicode box-drawing connectors, with an ASCII fallback (`--ascii`)
  - in tree mode, a filter keeps the ancestors of matches so the hierarchy
    stays intact
- **Scriptable output**
  - `--once` prints a summary header plus a process table
  - `--once --json` prints a stable, machine-readable snapshot (schema below)
  - `--sort`, `--filter TEXT`, `--pid PID`, `--tree`, `--ascii`, `--no-color`
- **Procfs data collection**
  - parsers for `/proc/<pid>/stat` (including comm names containing spaces and
    parentheses), `status`, `cmdline`, `exe`, `cwd`, `fd`, `io`, plus
    `/proc/meminfo`, `loadavg`, and `uptime`
  - CPU% from CPU-tick deltas over monotonic elapsed time, normalized like
    `top` (100% = one full core; multithreaded processes can exceed 100%)
  - PID reuse detection via the `starttime` field
  - non-fatal handling of vanished processes, permission errors, malformed
    files, invalid UTF-8, and processes with no cmdline/exe/cwd
- **Testability**
  - `--proc-root DIR` points every reader at a fake procfs fixture
  - 178 standard-library `unittest` tests, including real-PTY TUI tests and
    real `/proc` integration tests; see [Testing](#testing)

## Requirements

- Linux (procfs)
- Python **3.9+** with the standard `curses` module (present in normal CPython
  builds on Linux)
- No third-party packages

## Installation and running

From a checkout, no installation is required:

```bash
cd procmon
python3 -m procmon                  # interactive TUI
python3 -m procmon --once           # one-shot table
./bin/procmon                       # launcher script for source checkouts
```

Optional installation as a command:

```bash
python3 -m pip install .            # installs the `procmon` console script
procmon
```

`pyproject.toml` exposes the console entry point `procmon = procmon.cli:main`.
The source launcher `bin/procmon` works without installing anything. If you
use `pipx`, `pipx install .` works too.

Interactive mode needs a real terminal on stdin and stdout. When stdout/stdin
are pipes or files, `procmon` exits with code 2 and suggests `--once` instead
of drawing garbage into the pipe.

## Interactive TUI

The header shows load averages, uptime, task/thread counts, a memory bar, and
a `PAUSED` badge when frozen. On terminals at least 100 columns wide, the
process table is on the left and the selected process's details are on the
right; narrower terminals stack the detail pane below the table (the filter,
help overlay, and detail lines adapt to the available size). Terminals below
50x12 show a "Terminal too small" message instead of crashing, and recover as
soon as the window grows.

| Key | Action |
| --- | --- |
| `Up` / `Down` | move selection by one row |
| `PgUp` / `PgDn` | move selection by one page |
| `Home` / `End` | jump to first / last row |
| `c` | sort by CPU% (descending; ties by PID) |
| `m` | sort by memory / RSS (descending; ties by PID) |
| `p` | sort by PID (ascending) |
| `n` | sort by process name (case-insensitive; ties by PID) |
| `t` | toggle tree view (siblings keep the current sort order) |
| `/` | edit the filter: typing applies incrementally; `Enter` confirms, `Esc` cancels the edit and restores the previous filter, `Backspace` deletes, `Ctrl-U` clears the line |
| `Esc` | in normal mode, clear the active filter (also clears a `--pid` filter) |
| `Space` or `P` | pause / resume sampling; the snapshot freezes while paused |
| `k` | ask to send `SIGTERM` to the selected process; `y` confirms, anything else cancels |
| `K` | ask to send `SIGKILL` to the selected process; `y` confirms, anything else cancels |
| `?` | show the help overlay; any key closes it without quitting |
| `q` or `Q` | quit (Ctrl-C also exits cleanly) |

Notes:

- The first TUI frame has no previous sample, so CPU% starts at `0.0` and
  becomes meaningful on the next refresh (`--interval`, default 1.0 s).
- On resume, the sampler baseline is reset so the displayed CPU% reflects the
  current interval rather than averaging over the pause.
- While paused, all navigation, sorting, filtering and help still operate on
  the frozen snapshot.
- In tree view, sorting applies to roots and to siblings at every depth.
- Selection is preserved by PID when possible; if the selected process exits
  or is filtered out, selection falls back to the nearest row (or the first
  row when filtering).
- Terminal resizing (`KEY_RESIZE`), colourless terminals, `--no-color`, the
  `NO_COLOR` environment variable, and `--ascii` are supported. Without colour,
  monochrome attributes (reverse video, bold, dim) are used.
- In the filter prompt, `q` and other keys are text input until you press
  `Enter` or `Esc`.

## Command line reference

```text
python3 -m procmon [options]
```

| Option | Description |
| --- | --- |
| `--proc-root DIR` | procfs root to read (default: `/proc`); useful for fixtures and tests |
| `--interval SEC` | TUI refresh interval in seconds (default: `1.0`; must be > 0) |
| `--sort {cpu,mem,pid,name}` | sort mode for TUI and `--once` (default: `cpu`) |
| `--tree` | start in tree view / print tree rows in `--once` mode |
| `--filter TEXT` | case-insensitive substring filter on PID, name, user, or cmdline |
| `--pid PID` | show only this PID (combines with `--filter`) |
| `--once` | print one snapshot table to stdout and exit |
| `--json` | with `--once`, print JSON instead of a table (requires `--once`) |
| `--warmup SEC` | in `--once`, wait between the baseline and reported sample so CPU% is meaningful (default: `0.2`; `0` disables) |
| `--no-color` | disable colors (also disabled when `NO_COLOR` is present in the environment or the terminal lacks color support) |
| `--ascii` | ASCII-only output: no Unicode tree glyphs, bars, or ellipsis |
| `--version` | print `procmon 0.1.0` |
| `-h`, `--help` | full help text with keybindings and examples |

Invalid values (`--interval 0`, `--pid abc`, an unknown `--sort`, `--json`
without `--once`, ...) exit with code 2 and an argparse error message.

### One-shot table (`--once`)

```bash
python3 -m procmon --once
python3 -m procmon --once --sort mem --tree --filter python
python3 -m procmon --once --pid 1 --ascii --no-color
python3 -m procmon --once --proc-root /path/to/fixture/proc --json
```

Real output from this machine:

```text
$ python3 -m procmon --once --warmup 0.15 --pid 1 --ascii --no-color
procmon 0.1.0 | load 4.23 7.32 8.34 | uptime 1d 05:21:31 | tasks 619 (3663 threads) | mem 26.1G / 31.2G (83.7%) | shown 1
PID USER CPU% MEM%   RSS STATE COMMAND
  1 root  0.0  0.0 12.8M S     /sbin/init
```

`--once` prints the full command line in the `COMMAND` column; it does not
truncate to the terminal width when output is piped. Use the TUI when you want
width-aware truncation.

The reported CPU% is the average over the warmup interval (0.2 s by default),
using the same delta math as the TUI. With `--warmup 0` you get a single
instantaneous sample and every CPU% is `0.0`. On a static fixture that never
changes, CPU% stays `0.0` even with a warmup.

### Filtering and sorting semantics

- Text filtering is a case-insensitive substring test (`str.casefold`)
  against the decimal PID string, the process name (`comm`), the resolved
  user name (or numeric UID fallback), and the cmdline arguments joined with
  single spaces. Surrounding whitespace in the query is ignored; a
  whitespace-only query matches everything.
- `--pid` is an exact integer match. If both `--pid` and `--filter` are given,
  both must match.
- In flat mode only matching processes are shown. In tree mode, matching
  processes plus all of their present ancestors are shown, and the result is
  flattened in depth-first tree order. This applies to `--pid` in tree mode as
  well as `--filter`.
- Sorting always has a deterministic PID tie-break: CPU% and RSS descending,
  PID ascending, name case-insensitively ascending with PID as tie-break.

### JSON output (`--once --json`)

`--json` emits a single JSON object. Strings are sanitized (control characters
and lone surrogates replaced with `?`), non-finite floats become `0.0`, and
CPU/memory percentages are rounded to two decimals. `json.dumps` is called
with `allow_nan=False`, so the output is always valid strict JSON. Output is
ASCII-escaped by default, so it is safe regardless of locale.

Abridged example (`python3 -m procmon --once --json --pid 1`, reformatted for
width; real output is pretty-printed with two-space indentation):

```json
{
  "tool": "procmon",
  "version": "0.1.0",
  "timestamp": 1798205691.353257,
  "proc_root": "/proc",
  "sort": "cpu",
  "tree": false,
  "filter": "",
  "pid": 1,
  "summary": {
    "loadavg": [4.23, 7.32, 8.34],
    "uptime_seconds": 105692.37,
    "mem_total_kb": 32753960,
    "mem_available_kb": 5315904,
    "mem_used_kb": 27438056,
    "mem_used_percent": 83.77,
    "process_count": 618,
    "thread_count": 3661
  },
  "counts": {"total": 618, "shown": 1},
  "processes": [
    {
      "pid": 1,
      "ppid": 0,
      "comm": "systemd",
      "state": "S",
      "uid": 0,
      "user": "root",
      "cpu_percent": 0.0,
      "mem_percent": 0.04,
      "rss_kb": 13128,
      "vsize_kb": 22012,
      "threads": 1,
      "nice": 0,
      "starttime": 15,
      "utime_ticks": 511,
      "stime_ticks": 261,
      "cmdline": ["/sbin/init"],
      "exe": null,
      "cwd": null,
      "depth": 0
    }
  ]
}
```

Schema:

- Top level: `tool`, `version`, `timestamp` (Unix epoch seconds of the
  reported sample), `proc_root`, `sort`, `tree`, `filter`, `pid` (the echo of
  `--pid`, or `null`), `summary`, `counts`, `processes`.
- `summary`: `loadavg` (three floats), `uptime_seconds`, `mem_total_kb`,
  `mem_available_kb`, `mem_used_kb`, `mem_used_percent`, `process_count` and
  `thread_count` (for the whole system, not just filtered processes).
- `counts`: `total` = all collected processes, `shown` = rows in
  `processes` after filtering.
- Each process: `pid`, `ppid`, `comm`, `state` (single letter), `uid` (or
  `null` if status was unreadable), `user`, `cpu_percent`, `mem_percent`,
  `rss_kb`, `vsize_kb`, `threads`, `nice`, `starttime` (ticks since boot),
  `utime_ticks`, `stime_ticks`, `cmdline` (array of arguments; empty for
  kernel threads/zombies), `exe` (string or `null`), `cwd` (string or
  `null`), `depth` (tree depth, `0` in flat mode).
- `processes` is in the same order as the table would be: sorted order in
  flat mode, depth-first pre-order in tree mode (with matching ancestors kept
  when a filter is active).

## How it works

`procmon` reads these procfs files for each snapshot:

| Path | Used for |
| --- | --- |
| `/proc/<pid>/stat` | PID, comm, state, PPID, utime, stime, nice, thread count, starttime, vsize, rss |
| `/proc/<pid>/status` | Uid, Gid, Threads, VmRSS, VmSize, VmPeak, VmHWM, VmSwap (raw fields for the detail pane) |
| `/proc/<pid>/cmdline` | NUL-separated command line, decoded as UTF-8 with replacement |
| `/proc/<pid>/exe`, `/proc/<pid>/cwd` | `readlink` targets |
| `/proc/<pid>/fd` | open file descriptors for the selected process only |
| `/proc/<pid>/io` | optional `read_bytes`/`write_bytes` and related counters |
| `/proc/meminfo` | `MemTotal`, `MemAvailable` (fallback: `MemFree + Buffers + Cached`) |
| `/proc/loadavg`, `/proc/uptime` | load averages, uptime, and detail-pane elapsed time |

**Parsing `stat`.** The comm field is wrapped in parentheses and may itself
contain spaces and parentheses (`foo (bar)`), so it is extracted from the
first `(` to the **last** `)`, never with `split()`. The remaining fields are
parsed by index; malformed or truncated lines are rejected and that process
is skipped for the snapshot.

**Fallbacks and tolerance.** `status` supplies UID, threads and memory
figures; if it is missing, unreadable, or has garbage values, `procmon` falls
back to `stat` (thread count, RSS pages × page size, vsize bytes) and a UID of
`?`. Missing cmdline yields the empty tuple, displayed as `[comm]`. Unreadable
`exe`/`cwd` links become `null`/`-`. A PID that vanishes between directory
listing and file reads is silently skipped. Permission errors on an `fd`
directory are shown as a note in the detail pane, not raised.

**CPU percentage.** Between consecutive samples, for each `(pid, starttime)`:

```text
cpu_percent = ((utime + stime)_now - (utime + stime)_prev) / CLK_TCK
              ------------------------------------------------ × 100
                       monotonic_now - monotonic_prev
```

`CLK_TCK` comes from `os.sysconf("SC_CLK_TCK")` (fallback 100). A value of
`100.0` means one logical CPU fully busy, so a multithreaded process can show
`250.0` or more, just like `top`. Because the identity includes `starttime`,
a recycled PID starts again from `0.0` instead of subtracting stale counters.
A negative or non-advancing delta/clock yields `0.0`. Processes missing from a
sample are dropped from the baseline table.

**Memory percentage.** `mem_percent = rss_kb / mem_total_kb × 100`; the
system memory bar and summary use `MemTotal - MemAvailable` when available.

**Tree construction.** Processes are grouped by `ppid` and the traversal is
iterative (an explicit stack), so deeply nested trees cannot hit Python's
recursion limit. Orphans whose parent is absent and self-parented processes
are roots. After emitting all real roots, any still-unvisited component is a
cycle; it is entered at its lowest PID and visited nodes are skipped, so
every input process is emitted exactly once. Roots and each sibling list are
sorted with the active sort key.

**TUI loop.** `curses.wrapper` owns terminal setup/teardown. The UI samples on
the configured interval, recomputes filtered/sorted/tree rows, and reads
details only for the selected process. Input is read with a timeout equal to
the time until the next refresh, so keys are responsive without busy-waiting.
Transient `curses.error`s from resize races are ignored and the next frame
redraws. `SIGTERM`/`SIGHUP` raise an internal exception caught outside the
wrapper, and `SIGINT`/Ctrl-C raises `KeyboardInterrupt`; both paths restore
the terminal and exit with status 0. The once-mode output catches
`BrokenPipeError` (for example `| head`) and exits quietly.

## Security and safety

- **Read-mostly operation.** `procmon` only reads procfs and symlinks; it
  never uses `ptrace`, never loads kernel modules, and makes no network calls
  or external commands. The only write-like action is sending a signal via
  `os.kill`, and only after explicit confirmation.
- **Permissions.** No root privileges are required. Unreadable status/fd/exe/
  cwd/io files are tolerated with fallbacks; unknown UIDs are displayed as
  their numeric ID. With a custom `--proc-root`, signals are additionally
  checked against the live `/proc` PID + starttime so fixture processes cannot
  accidentally signal an unrelated real process.
- **Signal safety.** `k` and `K` always prompt `Send SIG... to PID ...? [y/N]`
  with `N` as the default. Only `y`/`Y` proceeds. PID 1 and procmon's own PID
  are always refused. Immediately before `os.kill`, the current `starttime`
  is re-read from `/proc/<pid>/stat` and compared with the snapshot's
  `starttime`; if the PID was reused, the signal is refused. `PermissionError`,
  `ProcessLookupError`, and other `OSError`s are reported in the status line.
- **Terminal-injection safety.** Process names, cmdlines, users, paths, fd
  targets, filter strings and error messages can contain escape sequences,
  newlines or lone surrogates. Before display they are sanitized: control
  characters (including ESC) and non-printable/surrogate code points become
  `?` (tabs/newlines become spaces), and `--ascii`/non-UTF-8 output replaces
  all non-ASCII characters. Curses writes are clipped to the window with
  exceptions caught, so a hostile process cannot move the cursor, change
  colours, or crash the renderer. JSON strings go through the same sanitizer.
- **Terminal restoration.** Setup/teardown uses `curses.wrapper`; signal
  handlers are installed and restored in a `try/finally`. The test suite
  verifies alternate-screen exit and cursor restoration on `SIGTERM` and
  Ctrl-C, clean exit status 0, and no tracebacks.

## Testing

Run the whole suite from the repository root:

```bash
python3 -m unittest discover -s tests -v
# warnings treated as errors, as in CI:
python3 -W error -m unittest discover -s tests
```

At the time of writing there are **178 tests**, passing in about 12 seconds on
Python 3.14 / Arch Linux. CI runs the same suite on Ubuntu with Python 3.11,
3.12, and 3.13 (`.github/workflows/ci.yml`).

What is covered:

- **`tests/test_procfs.py`** — `stat` parsing (parens/spaces in comm,
  malformed lines, field clamping, negative kernel RSS), status/meminfo/
  loadavg/uptime/io parsers, full collector on fake procfs, fallbacks for
  missing/unreadable status and symlinks, invalid UTF-8 and unusual cmdlines,
  fd sorting and permission errors, detail reading, and `send_signal`
  (starttime mismatch, PID 1, self, OS errors, custom-root live verification).
- **`tests/test_sampler.py`** — CPU% delta math against a fake monotonic
  clock, multicore values >100%, new processes, vanished processes, PID reuse
  via `starttime`, backwards/non-advancing clocks, counter resets, reset on
  resume, memory percentage.
- **`tests/test_ordering.py`, `tests/test_tree.py`** — sort keys and
  tie-breaks, case-insensitive filtering across PID/name/user/cmdline,
  Unicode casefolding, ancestor expansion, tree prefixes (Unicode and ASCII),
  orphans, self-parent, cycles, duplicate PIDs, a 1200-deep chain above the
  recursion limit, tree filtering.
- **`tests/test_formatting.py`** — human sizes, percentages, durations,
  memory bars, command fallback, display sanitization, table alignment and
  colour stripping, summary lines, JSON schema and hostile values.
- **`tests/test_cli.py`** — subprocess runs of `--once` table/JSON with fake
  procfs: sorting, filtering, PID filter, tree with ancestors, JSON fields,
  launcher script, error exits (missing proc root, bad arguments, `--json`
  without `--once`, interactive mode without a TTY), `--help`, `--version`.
- **`tests/test_tui.py`** — detail-pane line builder, TUI state machine
  (sorting, tree toggling, selection, filter editing/confirm/cancel,
  pause/resume, help, kill confirmation) and real PTY tests driving curses in
  a pseudo-terminal. The PTY tests reconstruct the visible screen from escape
  sequences, exercise sort/tree/filter/help/pause/arrow/kill-cancel, resize
  through stacked, tiny (5×20), and wide layouts, verify `--ascii`/
  `--no-color`, check signal cleanup, and assert exit code 0 with no
  traceback.
- **`tests/test_integration.py`** — real `/proc` snapshots (`--once --json`,
  `--once --pid`, direct collector) that skip automatically when `/proc` is
  unavailable, plus a 320-process fake procfs performance sanity check.

`tests/helpers.py` contains the fake procfs builder (`FakeProcfs`), realistic
52-field `stat` generator, `ProcessInfo` factory, PTY session driver, and a
small virtual screen model used by the TUI tests.

## Project structure

```text
procmon/
├── procmon/
│   ├── __init__.py        version
│   ├── __main__.py        python -m procmon entry point
│   ├── cli.py             argparse CLI, --once table/JSON output
│   ├── formatting.py      sizes, tables, tree prefixes, ANSI, JSON payload
│   ├── model.py           dataclasses shared across modules
│   ├── ordering.py        sorting, filtering, ancestor expansion
│   ├── procfs.py          parsers, ProcfsCollector, process details, signals
│   ├── sampler.py         CPU% deltas and PID reuse handling
│   ├── tree.py            cycle-safe process tree and display-row builder
│   └── tui.py             curses UI, layout, key handling, terminal lifecycle
├── tests/                 unittest suite and fake procfs/PTY helpers
├── bin/procmon            source-checkout launcher
├── .github/workflows/ci.yml
├── pyproject.toml
├── LICENSE                MIT
└── README.md
```

## Limitations and roadmap

Limitations:

- Linux-only; it depends on Linux procfs layout and semantics. It will not run
  on macOS, BSD, or Windows.
- It is an observation tool, not a tracer: no `ptrace`, syscall tracing,
  stack sampling, or kernel-level metrics.
- Details are read only for the selected process, and the fd list is clipped to
  the detail pane (`... and N more`); there is no scrolling detail pane.
- No per-thread view, per-core CPU breakdown, historical graphs, network
  socket attribution, cgroup/namespace tree, or GPU metrics.
- TUI input is limited to single-byte printable characters in the filter;
  Unicode filtering works via `--filter`/`--once`.
- The help overlay is static and fits the common 24-row case; on very small
  terminals later help lines are clipped until the window is enlarged.
- One-shot CPU% is an average over a short warmup (default 0.2 s) and is
  intentionally noisy at very short intervals; the first TUI frame is
  always 0.0.
- No configuration file, themes, mouse support, or remote/multi-host mode.

Possible next steps: a scrollable detail pane, per-thread expansion, memory
and CPU history sparklines, configurable colors/columns, sort direction
toggles, and a `maps`/`environ` viewer for the selected process.

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 rotr1926-boop.
