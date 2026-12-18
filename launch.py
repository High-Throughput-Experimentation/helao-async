"""
This module provides functionality for managing and launching HELAO servers.
Classes:
    Pidd: Manages process IDs (PIDs) for HELAO servers, including loading, storing, and terminating processes.
Functions:
    validateConfig(PIDD, confDict, helao_repo_root): Validates the configuration dictionary for HELAO servers.
    wait_key(): Waits for a key press on the console and returns it.
    launcher(confArg, confDict, helao_repo_root, extraopt=""): Launches HELAO servers based on the provided configuration.
    main(): Main entry point for the HELAO launcher script.
Usage:
    This script is intended to be run as a standalone launcher for HELAO servers. It validates the configuration,
    launches the servers in a specified order, and provides options for restarting or terminating servers via
    keyboard input.
Example:
    To run the launcher, use the following command:
    python launch.py <config_file> [extra_option] [--restore] [--no-hot-reload]
                     [--reconnect | --force-relaunch]
    Where <config_file> is the path to the configuration file and [extra_option] is an optional argument for additional
    launch options. The optional --restore flag makes launched orchestrators
    import their previously exported queues (STATES/queues.pck) on startup.
    If servers from an earlier launch are still running, the launcher refuses to
    start (they hold the ports, so a new group would silently defer to them) and
    lists them; --reconnect attaches this monitor to that running group (how a
    CTRL-d disconnect is resumed), --force-relaunch shuts it down first. The
    hot-reload watcher (which watches the parent and nested deployment git repos
    and restarts idle servers whose loaded code changes on a pull) runs by
    default; pass --no-hot-reload (or set `hot_reload.enabled: false` in the
    config) to disable it. Flags may appear anywhere on the command line.
Note:
    This script requires the 'click', 'pyfiglet', 'colorama', 'psutil', and 'requests' libraries.
"""

__all__ = []

import atexit
import json

# ``logging`` below is helao's logging helper, NOT the stdlib module, so the
# stdlib gets an explicit alias for the handler/filter classes ConsoleMux needs.
import logging as pylogging
import os
import pickle
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from logging import Logger

import click
import colorama
import psutil
import requests
import zmq
from colorama import Fore, Style
from pyfiglet import figlet_format

from helao.ui.shared.discovery import reserved_addresses
from helao.core.version import get_hlo_version
from helao.helpers import group_scan
from helao.helpers import helao_logging as logging
from helao.helpers import win_job
from helao.helpers.config_loader import install_global_config, read_config
from helao.helpers.helao_dirs import helao_dirs
from helao.helpers.log_collector import LogCollector, log_endpoint, resolve_log_port
from helao.helpers.log_jsonl import LOG_ENDPOINT_ENV
from helao.helpers.parent_death import (
    DETACH_MARKER_ENV,
    PARENT_PID_ENV,
    clear_detach_marker,
    detach_marker_path,
    write_detach_marker,
)
from helao.helpers.reflex_urls import local_backend_url
from helao.helpers.time_utils import get_ntp_time
from helao.helpers.version_info import (
    discover_git_repos,
    fetch_loop,
    fetch_minutes,
)


def cprint(text, color, attrs=()):
    """Print ``text`` in a colorama foreground colour; ``attrs=["bold"]`` for bold."""
    bold = Style.BRIGHT if "bold" in attrs else ""
    fore = Fore.LIGHTWHITE_EX if color == "white" else getattr(Fore, color.upper())
    print(f"{bold}{fore}{text}{Style.RESET_ALL}")


# Upper bound (seconds) for a blocking POST /shutdown. The server's shutdown
# hook runs its driver shutdown (e.g. gamry disconnect + kill GamryCOM) before
# responding; this bounds the wait so a hung driver shutdown can't stall
# teardown. On timeout the server-side handler keeps running and kill_server
# reaps the process afterward.
SHUTDOWN_POST_TIMEOUT = 30

# API server launch priority (matches folders in root helao-dev/).
# The "operator" group is launched the same way as visualizers (a bokeh
# subprocess via bokeh_launcher.py, resolved from servers/operator/), but is
# ordered immediately after the orchestrator group so a standalone operator
# can connect to a live orchestrator as soon as it starts.
#
# Module-level so a cold start (:func:`launcher`) and the CTRL-r "R" full
# relaunch drive the same order from one definition.
LAUNCH_ORDER = ["action", "orchestrator", "operator", "visualizer"]

# Groups whose servers accept a graceful POST /shutdown before being signalled,
# in the order the request is sent. Orchestrators go first so they detach their
# subscribers (and export any non-empty queues) while the action servers they
# talk to are still up.
SHUTDOWN_POST_ORDER = ["orchestrator", "action"]

# ---------------------------------------------------------------------------
# Console multiplexer: child output pump + CTRL-r menu isolation
# ---------------------------------------------------------------------------
# Servers are spawned on pipes rather than inheriting the launcher's terminal,
# so the CTRL-r menu can be shown without being scrolled away -- roughly 96% of
# the terminal's lines come from the servers, not the launcher, so gating the
# launcher's own logging alone would not help.
#
# INVARIANT: reader threads drain their pipe UNCONDITIONALLY, whatever the menu
# is doing. A child writing to a full pipe blocks inside write(); for a helao
# server that means its asyncio loop stops serving HTTP, status websockets and
# driver polling *while the process stays alive and its PID stays valid*, so
# neither Pidd._pid_is_server nor server_is_idle would notice. Readers only read
# and enqueue into a bounded buffer (oldest lines dropped and counted); a single
# writer thread is the only code that ever blocks on the terminal, and it holds
# output while the display is gated (menu isolation) until resume.

# Launcher-side buffer holding output produced while the display is suppressed.
CONSOLE_BUFFER_MAX_BYTES = 1024 * 1024

# Target capacity for each child pipe. 16x the Linux default, so a stalled
# reader has ~8000 lines of slack before the child could block at all.
CHILD_PIPE_SIZE = 1024 * 1024
F_SETPIPE_SZ = 1031
F_GETPIPE_SZ = 1032

# Pipe occupancy that force-ends menu isolation. Linux pipes are grown to
# CHILD_PIPE_SIZE so half is a wide margin; on Windows the size is fixed by
# CreatePipe at spawn time and is not tunable from Python, so the available
# margin is smaller and the trigger is correspondingly tighter.
PIPE_HIGH_WATER = 0.25 if os.name == "nt" else 0.5

# Launcher-buffer occupancy that force-ends isolation, before lines get dropped.
CONSOLE_BUFFER_HIGH_WATER = 0.75

# Seconds between watchdog pressure checks while isolation is active.
CONSOLE_WATCHDOG_INTERVAL = 0.25

# DEC private mode 1049: switch to/from the alternate screen buffer. Used only
# when stdout is a tty -- colorama does not translate this sequence (its regex
# accepts only digits and semicolons before the final letter, and "?1049h" has a
# "?"), so on a redirected stream it would leak through as literal garbage.
ALT_SCREEN_ON = "\x1b[?1049h"
ALT_SCREEN_OFF = "\x1b[?1049l"


def _mux_log(level, message, **kwargs):
    """Log from :class:`ConsoleMux`, tolerating an unconfigured LAUNCH_LOGGER.

    LAUNCH_LOGGER is only populated by :func:`main`, so a caller that drives
    :func:`launcher` directly may leave it ``None``; the mux must not be what
    raises in that case. Resolved at call time because ``main()`` rebinds the
    global.
    """
    if LAUNCH_LOGGER is None:
        return
    getattr(LAUNCH_LOGGER, level)(message, **kwargs)


class ConsoleMux:
    """Pumps child-server output to the terminal, suppressible for the menu.

    Attributes:
        stream: Destination for forwarded output (the launcher's real stdout).
        active: True once :meth:`activate` has opted this process in to piping
            children. Off by default -- see :meth:`activate`.
        enabled: True once at least one child has been registered, i.e. children
            are on pipes and their output flows through here.
    """

    def __init__(self, stream=None):
        """Initialise an idle, inactive mux with the display enabled.

        Args:
            stream: Output stream to forward to. Defaults to ``sys.stdout``.
        """
        self.stream = stream if stream is not None else sys.stdout
        self.active = False
        self.enabled = False
        self._display = threading.Event()
        self._display.set()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._writer = None
        self._writing = False
        self._buffer = deque()
        self._buffered_bytes = 0
        self._dropped_lines = 0
        self._failed_lines = 0
        self._pipes = {}  # server_key -> binary pipe object being drained
        self._suppress_reason = None

    # -- child registration -------------------------------------------------

    def activate(self):
        """Opt this process in to piping child output through the mux.

        Off by default, and only ``main()`` turns it on, because piping is only
        safe for a launcher that outlives its children. A process that spawns
        servers and then exits closes the pipe read end on the way out, and the
        server is killed on its next console write -- verified directly: the
        child is reaped without finishing its writes. Any future fire-and-forget
        caller of :func:`launcher` must therefore leave this off and let its
        children inherit the terminal, which is what an inactive mux gives them.
        """
        self.active = True

    def spawn_kwargs(self) -> dict:
        """``Popen`` kwargs for a launched server.

        Routes the child's output into the mux when active; while inactive the
        child inherits this process's stdout and stderr exactly as it did before
        the mux existed.

        Always gives the child ``stdin=DEVNULL``: no server reads stdin, and on
        Windows it reduces how much a child can disturb the console input that
        the hotkey reader owns. It does not stop a child opening ``CONIN$``
        directly; :func:`read_menu_line` is what keeps the CTRL-r prompt usable.

        Also carries the Windows ``creationflags``, because every server is
        spawned through here and that is the only place the flag has to be
        added. The key is omitted entirely when the value is 0 rather than passed
        as ``creationflags=0``: POSIX ``Popen`` rejects a non-zero value, and
        leaving the key out keeps the Linux call byte-identical to what it was.
        """
        kwargs = {"stdin": subprocess.DEVNULL}
        if self.active:
            kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        creationflags = win_job.spawn_creationflags()
        if creationflags:
            kwargs["creationflags"] = creationflags
        return kwargs

    def child_env(self):
        """Environment for a spawned child, or ``None`` to inherit unchanged.

        ``HELAO_FORCE_COLOR`` tells the child to emit ANSI even though its own
        stdout is a pipe, because this launcher forwards it to a real terminal.
        Only set when that terminal actually exists, so a redirected launcher
        still produces clean, escape-free output. ``PYTHONUNBUFFERED`` keeps the
        child line-buffered; a non-tty stdout would otherwise block-buffer and
        arrive in delayed multi-kilobyte chunks.
        """
        if not self.active:
            return None
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        try:
            if sys.stdout.isatty():
                env["HELAO_FORCE_COLOR"] = "1"
        except Exception:
            pass
        return env

    def register(self, server_key, proc):
        """Start draining ``proc``'s output under ``server_key``.

        Grows the pipe to :data:`CHILD_PIPE_SIZE` where supported, then starts a
        daemon reader thread. Registration failure is logged and ignored: losing
        the terminal copy of a server's log is survivable (the per-server
        rotating file handler is unaffected), whereas raising here would abort a
        launch.
        """
        if proc.stdout is None:
            return
        try:
            self._grow_pipe(proc.stdout)
            self._pipes[server_key] = proc.stdout
            self.enabled = True
            self._start_writer()
            threading.Thread(
                target=self._reader,
                args=(server_key, proc.stdout),
                name=f"console_mux__{server_key}",
                daemon=True,
            ).start()
        except Exception:
            _mux_log(
                "error",
                f"Could not attach console mux to {server_key}; its output will "
                f"not reach the terminal (its records still reach LOGS/ through the log collector).",
                exc_info=True,
            )

    def unregister(self, server_key):
        """Forget ``server_key``'s pipe. The reader thread exits on EOF."""
        self._pipes.pop(server_key, None)

    def _grow_pipe(self, pipe):
        """Enlarge ``pipe``'s kernel buffer, where the platform allows it."""
        if os.name == "nt":
            # CreatePipe fixes the size at creation and subprocess does not
            # expose it, so there is nothing to grow.
            return
        try:
            import fcntl

            fcntl.fcntl(pipe.fileno(), F_SETPIPE_SZ, CHILD_PIPE_SIZE)
        except Exception:
            # Non-fatal: an ungrown pipe is the 64 KiB default, which the
            # always-draining reader keeps near empty anyway.
            pass

    # -- draining -----------------------------------------------------------

    def _reader(self, server_key, pipe):
        """Drain ``pipe`` line by line until EOF. Never gates on the display."""
        try:
            for raw in iter(pipe.readline, b""):
                self._emit(raw.decode("utf8", "replace"))
        except Exception:
            pass
        finally:
            self.unregister(server_key)
            # Close our read end at EOF so repeated restarts do not leak fds.
            try:
                pipe.close()
            except Exception:
                pass

    def _emit(self, text):
        """Queue ``text`` for the writer thread; never touches the terminal.

        The buffer is bounded: past :data:`CONSOLE_BUFFER_MAX_BYTES` the oldest
        lines are dropped and counted, so a blocked or paused terminal costs
        console lines (records still reach LOGS/) but never stops a reader from
        draining its pipe.
        """
        with self._cv:
            self._buffer.append(text)
            self._buffered_bytes += len(text)
            while self._buffered_bytes > CONSOLE_BUFFER_MAX_BYTES and self._buffer:
                self._buffered_bytes -= len(self._buffer.popleft())
                self._dropped_lines += 1
            self._cv.notify_all()

    def _start_writer(self):
        """Start the single terminal-writer thread, once."""
        with self._lock:
            if self._writer is not None:
                return
            self._writer = threading.Thread(
                target=self._write_loop, name="console_mux__writer", daemon=True
            )
        self._writer.start()

    def _write_loop(self):
        """Sole writer to the terminal; the only thread allowed to block on it.

        Holds output while the display is suppressed (menu isolation).
        """
        while True:
            with self._cv:
                while not (self._buffer and self._display.is_set()):
                    self._cv.wait()
                pending, dropped = list(self._buffer), self._dropped_lines
                failed, self._failed_lines = self._failed_lines, 0
                self._buffer.clear()
                self._buffered_bytes = 0
                self._dropped_lines = 0
                self._writing = True
            try:
                self._write_out(pending, dropped, failed)
            finally:
                with self._cv:
                    self._writing = False
                    self._cv.notify_all()

    def _write_out(self, pending, dropped, failed=0):
        """Write ``pending`` (and a dropped-lines note) to the stream, unlocked.

        A chunk that fails to write is counted as dropped, not allowed to take
        the rest of the batch with it. If isolation starts mid-batch the
        untaken remainder goes back to the front of the buffer.
        """
        try:
            if dropped:
                self.stream.write(
                    f"... {dropped} line(s) dropped: launcher console buffer "
                    f"({CONSOLE_BUFFER_MAX_BYTES // 1024} KiB) overflowed while "
                    f"the menu was open or the terminal was blocked; see the "
                    f"per-server logs under LOGS/.\n"
                )
            if failed:
                self.stream.write(
                    f"... {failed} line(s) lost: the terminal rejected the write "
                    f"(e.g. an encoding error); see the per-server logs under "
                    f"LOGS/.\n"
                )
        except Exception:
            pass
        failed = 0
        for i, chunk in enumerate(pending):
            if not self._display.is_set():
                with self._cv:
                    self._buffer.extendleft(reversed(pending[i:]))
                    self._buffered_bytes += sum(len(c) for c in pending[i:])
                break
            try:
                self.stream.write(chunk)
            except Exception:
                failed += 1
        if failed:
            with self._cv:
                self._failed_lines += failed
        try:
            self.stream.flush()
        except Exception:
            pass

    def drain(self, timeout=1.0):
        """Wait up to ``timeout`` s for queued output to reach the terminal.

        For exit paths only. Never waits past ``timeout``, so a blocked
        terminal cannot delay exit.
        """
        end = time.monotonic() + timeout
        with self._cv:
            while (self._buffer or self._writing) and self._display.is_set():
                left = end - time.monotonic()
                if left <= 0:
                    return
                self._cv.wait(left)

    # -- pressure -----------------------------------------------------------

    def pipe_pressure(self):
        """Return ``(server_key, occupied_fraction)`` for the fullest pipe.

        The fraction is how close that child is to blocking on a write. Returns
        ``(None, 0.0)`` when unmeasurable, which includes Windows -- there is no
        cheap equivalent of ``FIONREAD`` for an anonymous pipe, so the buffer
        pressure check below carries the load there.
        """
        if os.name == "nt":
            return None, 0.0
        worst_key, worst_frac = None, 0.0
        try:
            import fcntl
            import struct
            import termios
        except Exception:
            return None, 0.0
        for server_key, pipe in list(self._pipes.items()):
            try:
                fd = pipe.fileno()
                pending = struct.unpack(
                    "i", fcntl.ioctl(fd, termios.FIONREAD, b"\0" * 4)
                )[0]
                capacity = fcntl.fcntl(fd, F_GETPIPE_SZ)
                frac = pending / capacity if capacity else 0.0
            except Exception:
                continue
            if frac > worst_frac:
                worst_key, worst_frac = server_key, frac
        return worst_key, worst_frac

    def buffer_pressure(self) -> float:
        """Occupied fraction of the launcher-side buffer."""
        with self._lock:
            return self._buffered_bytes / CONSOLE_BUFFER_MAX_BYTES

    # -- isolation ----------------------------------------------------------

    def resume(self, reason=None):
        """End suppression: leave the alternate screen and wake the writer.

        The writer thread flushes the held output asynchronously; this returns
        before that has happened.

        Idempotent and safe to call from the watchdog thread while the menu's
        blocking menu read is still pending -- that intentionally restores the
        output flow around the live prompt rather than cancelling the prompt.

        Args:
            reason: When set, logged to explain an automatic resume so it does
                not look like a glitch.
        """
        with self._lock:
            if self._display.is_set():
                return
            alt = self._suppress_reason == "alt"
            self._suppress_reason = None
        if alt:
            try:
                self.stream.write(ALT_SCREEN_OFF)
                self.stream.flush()
            except Exception:
                pass
        with self._cv:
            self._display.set()
            self._cv.notify_all()
        if reason:
            _mux_log("warning", f"Menu isolation ended early: {reason}")

    @contextmanager
    def isolated(self):
        """Suppress child output for the duration of the block.

        Enters the alternate screen buffer when stdout is a tty so the menu never
        touches the scrollback. A watchdog thread ends isolation early if any
        child pipe or the launcher buffer crosses its high-water mark, so a burst
        of logging can never push a child toward a blocking write.
        """
        if not self.enabled:
            # Children were never piped (nothing launched yet); isolating would
            # suppress nothing and the alternate screen would just hide the menu
            # from a scrollback the caller can still read.
            yield
            return
        is_tty = False
        try:
            is_tty = self.stream.isatty()
        except Exception:
            pass
        with self._lock:
            self._display.clear()
            self._suppress_reason = "alt" if is_tty else "plain"
        if is_tty:
            try:
                self.stream.write(ALT_SCREEN_ON)
                self.stream.flush()
            except Exception:
                pass
        stop = threading.Event()
        threading.Thread(
            target=self._watchdog,
            args=(stop,),
            name="console_mux__watchdog",
            daemon=True,
        ).start()
        try:
            yield
        finally:
            stop.set()
            self.resume()

    def _watchdog(self, stop):
        """End isolation if child pipes or the buffer approach saturation."""
        while not stop.wait(CONSOLE_WATCHDOG_INTERVAL):
            if self._display.is_set():
                return
            key, frac = self.pipe_pressure()
            if frac >= PIPE_HIGH_WATER:
                self.resume(
                    f"{key} pipe at {frac:.0%} of capacity (limit "
                    f"{PIPE_HIGH_WATER:.0%}); resuming output so it cannot block"
                )
                return
            buffered = self.buffer_pressure()
            if buffered >= CONSOLE_BUFFER_HIGH_WATER:
                self.resume(
                    f"launcher console buffer at {buffered:.0%} of "
                    f"{CONSOLE_BUFFER_MAX_BYTES // 1024} KiB (limit "
                    f"{CONSOLE_BUFFER_HIGH_WATER:.0%}); resuming output so no "
                    f"lines are dropped"
                )
                return

    # -- launcher's own logging --------------------------------------------

    def install_log_gate(self, logger):
        """Suppress ``logger``'s console handlers while isolation is active.

        The launcher's own records are only ~4% of the terminal's lines, but they
        include the per-keypress hotkey hint, which would otherwise print over
        the menu.
        """
        mux = self

        class _Gate(pylogging.Filter):
            def filter(self, record):
                return mux._display.is_set()

        for handler in logger.handlers:
            if isinstance(handler, pylogging.StreamHandler) and not isinstance(
                handler, pylogging.FileHandler
            ):
                handler.addFilter(_Gate())


# Single mux shared by launcher(), launch_server_groups() and restart_server(),
# so every spawned child is drained by the same pump.
CONSOLE = ConsoleMux()

LAUNCH_LOGGER: Logger = None


class Pidd:
    """
    A class to manage process IDs (PIDs) for various servers.
    Attributes:
        PROC_NAMES (list): List of process names to check.
        pidFilePath (str): Path to the PID file.
        RETRIES (int): Number of retries for terminating a process.
        reqKeys (tuple): Required keys for the PID dictionary.
        codeKeys (tuple): Code keys for the PID dictionary.
        d (dict): Dictionary to store PID information.
    Methods:
        __init__(pidFile, pidPath, retries=3):
            Initializes the Pidd class with the given PID file, path, and retries.
        load_global():
            Loads the global PID dictionary from the PID file.
        write_global():
            Writes the global PID dictionary to the PID file.
        list_pids():
            Lists all stored PIDs with their host, port, and PID.
        store_pid(k, host, port, pid):
            Stores a PID with the given key, host, port, and PID.
        list_active():
            Lists all active PIDs that are currently running.
        kill_server(k):
            Terminates the server with the given key.
        close():
            Closes all active servers and removes the PID file.
    """

    # Launcher scripts a managed helao server can be running under. Used to
    # confirm a recorded PID really is one of ours; reflex servers are launched
    # the same way and must be listed here too, or list_active() silently omits
    # them and close() never kills them.
    LAUNCHER_SCRIPTS = group_scan.LAUNCHER_SCRIPTS

    def __init__(self, pidFile, pidPath, retries=3, configPrefix=None):
        """
        Initializes the class with the given parameters.

        Args:
            pidFile (str): The name of the PID file.
            pidPath (str): The path to the PID file.
            retries (int, optional): The number of retries. Defaults to 3.

        Attributes:
            PROC_NAMES (list): List of process names to check.
            pidFilePath (str): Full path to the PID file.
            RETRIES (int): Number of retries.
            reqKeys (tuple): Required keys for the configuration.
            codeKeys (tuple): Code keys for the configuration.
            d (dict): Dictionary to store configuration data.

        Raises:
            IOError: If the PID file does not exist.
            Exception: If there is an error loading the PID file.
        """
        self.PROC_NAMES = ["python.exe", "python"]
        self.pidFilePath = os.path.join(pidPath, pidFile)
        self.RETRIES = retries
        # Seconds to wait for a cooperative SIGTERM shutdown before escalating to
        # SIGKILL. Must exceed the servers' own graceful-shutdown floor: uvicorn's
        # timeout_graceful_shutdown (5s) plus Base.shutdown()'s detach_subscribers
        # sleep (1s). The old 3x0.5s=1.5s budget was shorter than that floor and
        # always timed out on Linux.
        self.GRACEFUL_WAIT = 7.0
        self.FORCE_WAIT = 3.0
        # server_key -> subprocess.Popen handle, populated by launcher(). Kept so
        # terminated children can be reaped; an unreaped child becomes a zombie
        # whose PID psutil.pid_exists() still reports as alive.
        self.procs = {}
        # Config prefix this pid file belongs to, when known. Tightens the PID
        # identity check by one more argv token, so a recycled PID that happens
        # to be another config's server with the same server key is not mistaken
        # for ours. None keeps the looser (launcher + server_key) check.
        self.configPrefix = configPrefix
        self.reqKeys = ("host", "port", "group")
        self.codeKeys = ("fast", "bokeh", "reflex")
        self.d = {}
        # Serializes pid-pickle access: every load_global/write_global takes it,
        # so no reader sees a half-written file, and kill_server/_forget hold it
        # across their read-modify-write. close() kills one group's servers
        # concurrently and each of them rewrites the pickle.
        self._state_lock = threading.RLock()
        try:
            self.load_global()
        except IOError:
            LAUNCH_LOGGER.info(
                f"'{self.pidFilePath}' does not exist, writing empty global dict."
            )
            self.write_global()
        except Exception:
            LAUNCH_LOGGER.info(
                f"Error loading '{self.pidFilePath}', writing empty global dict."
            )
            self.write_global()

    def load_global(self):
        """
        Loads global data from a pickle file specified by `self.pidFilePath`.

        This method opens the file in binary read mode, loads the data using the
        pickle module, and assigns it to `self.d`.

        Raises:
            FileNotFoundError: If the file specified by `self.pidFilePath` does not exist.
            pickle.UnpicklingError: If there is an error unpickling the file.
        """
        with self._state_lock, open(self.pidFilePath, "rb") as f:
            self.d = pickle.load(f)
            # print_message(LAUNCH_LOGGER, "launcher", f"Succesfully loaded '{self.pidFilePath}'.")

    def write_global(self):
        """
        Writes the global state to a file specified by `self.pidFilePath`.

        This method serializes the dictionary `self.d` using the `pickle` module
        and writes it to a file in binary mode.

        Raises:
            Exception: If there is an error during the file writing process.
        """
        with self._state_lock, open(self.pidFilePath, "wb") as f:
            pickle.dump(self.d, f)

    def list_pids(self):
        """
        Lists the process IDs (PIDs) along with their corresponding host and port information.

        Returns:
            list of tuple: A list of tuples where each tuple contains the key, host, port, and PID.
        """
        self.load_global()
        return [(k, d["host"], d["port"], d["pid"]) for k, d in self.d.items()]

    def store_pid(self, k, host, port, pid):
        """
        Stores process information in the dictionary and writes it to a global storage.

        Args:
            k (str): The key to store the process information under.
            host (str): The hostname of the process.
            port (int): The port number the process is using.
            pid (int): The process ID.

        Returns:
            None
        """
        self.d[k] = {"host": host, "port": port, "pid": pid}
        self.write_global()

    def list_active(self):
        """
        List active processes.

        This method retrieves a list of active processes by checking if the process IDs (PIDs)
        from the list returned by `list_pids` are currently running. It filters out the processes
        that are not running and returns a list of tuples representing the active processes.

        Returns:
            list: A list of tuples representing the active processes. Each tuple contains
                  information about a process, such as its PID, port, and host.
        """
        helaoPids = self.list_pids()
        # Only count a PID as active if it is a LIVE process that is actually
        # the launched helao server for that key. A stale pids_*.pck can hold a
        # PID that the OS has since reused for an unrelated process;
        # psutil.pid_exists() alone would then report it "running" and the
        # launcher would refuse to (re)start a server that is in fact NOT
        # running. _pid_is_server verifies process identity via cmdline.
        return [tup for tup in helaoPids if self._pid_is_server(tup[3], tup[0])]

    def _pid_is_server(self, pid, server_key):
        """Return True only if ``pid`` is a live, non-zombie process that is the
        launched helao server for ``server_key``.

        Guards against a stale ``pids_*.pck`` whose recorded PID has since been
        reused by an unrelated process: ``psutil.pid_exists`` returns True for
        the reused PID, which would make the launcher skip a server that is not
        actually running. Servers are spawned as
        ``python {fast,bokeh}_launcher.py <config> <server_key>`` (see
        :func:`launcher`), so requiring both the launcher script and the exact
        ``server_key`` argv token in the process cmdline confirms identity
        cross-platform, without needing socket/port permissions.

        Args:
            pid (int): PID recorded in the pids pickle.
            server_key (str): Server key the PID is expected to belong to.

        Returns:
            bool: True if the PID is the live launched server, else False
            (dead, a zombie, another user's reused PID, or an unrelated
            process).
        """
        if not psutil.pid_exists(pid):
            return False
        try:
            proc = psutil.Process(pid)
            if proc.status() == psutil.STATUS_ZOMBIE:
                return False
            cmdline = proc.cmdline()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            # gone, a zombie, or owned by another user (a reused PID) -> not ours
            return False
        # One matcher for launcher identity: launcher script, then config, then
        # the exact server_key token (helao/helpers/group_scan.py).
        hit = group_scan.parse_server_cmdline(cmdline)
        if not (hit and hit[1] == server_key):
            return False
        return self._cmdline_matches_config(cmdline)

    def _cmdline_matches_config(self, cmdline):
        """Whether ``cmdline`` names this Pidd's config prefix.

        The config is passed to each launcher as one argv token, either a bare
        prefix or a full path to the YAML, so the prefix is recovered the same
        way :func:`launcher` derives it: basename minus the final extension.

        Args:
            cmdline (list[str]): The candidate process's command line.

        Returns:
            bool: True when the prefix matches, or when no prefix is known
            (in which case the caller's launcher+server_key check stands alone).
        """
        if not self.configPrefix:
            return True
        return any(
            os.path.splitext(os.path.basename(arg))[0] == self.configPrefix
            for arg in cmdline
        )

    def _reap_child(self, k):
        """Reap the OS child for server ``k`` so a terminated process does not
        linger as an unwaited zombie. No-op if this launcher never spawned it,
        e.g. a ``Pidd`` that adopted pids from an existing pickle rather than
        launching them."""
        p = self.procs.get(k)
        if p is not None:
            try:
                p.wait(timeout=0)
            except Exception:
                pass

    def _wait_gone(self, proc, timeout, k):
        """Wait up to ``timeout`` seconds for ``proc`` to exit, reaping it so no
        zombie remains. Return True if the process is gone.

        ``psutil.Process.wait()`` reaps the process when it is a child of this
        process (which every launcher-spawned server is), preventing the zombie
        that would otherwise keep ``psutil.pid_exists()`` returning True forever.

        A process this launcher *adopted* rather than spawned (``--reconnect``,
        ``--force-relaunch``, or any Pidd built from an existing pickle) cannot
        be reaped here: it lingers as a zombie owned by its real parent, which
        ``wait()`` cannot tell from "still running" and so reports as a timeout.
        The timeout branch therefore re-checks for that, otherwise a server that
        had already exited cleanly was signalled again and then reported as
        "Failed to terminate even after SIGKILL" -- six spurious ERRORs (and, on
        a station, six alert emails) per teardown, plus ten wasted seconds each.
        """
        try:
            proc.wait(timeout=timeout)
        except psutil.TimeoutExpired:
            return self._already_dead(proc)
        except psutil.NoSuchProcess:
            pass
        # belt-and-suspenders: also reap via the Popen handle if we own it
        self._reap_child(k)
        return self._already_dead(proc)

    def _already_dead(self, proc) -> bool:
        """Whether ``proc`` has stopped running, reaped or not.

        Args:
            proc (psutil.Process): Process to inspect.

        Returns:
            bool: True when the pid is gone, or still present only as a zombie
            (i.e. it has exited and is merely awaiting its parent's wait()).
        """
        if not psutil.pid_exists(proc.pid):
            return True
        try:
            return proc.status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return True
        except psutil.Error:
            # Cannot tell (permissions, or a pid we may not inspect): assume it
            # is alive, which keeps the escalation path conservative.
            return False

    def _forget(self, k):
        """Drop ``k`` from the pid pickle.

        Reloads under the state lock first, so a removal another thread just
        wrote is never overwritten with this thread's stale copy of ``self.d``.
        """
        with self._state_lock:
            self.load_global()
            self.d.pop(k, None)
            self.write_global()

    def _kill_contained(self, k):
        """``kill_server`` for a teardown sweep: one server's failure is logged
        and must not stop the rest of the group, the later groups, or the
        "kill whats left" pass."""
        try:
            return self.kill_server(k)
        except Exception:
            LAUNCH_LOGGER.error(f"Error killing server '{k}'", exc_info=True)
            return False

    def kill_server(self, k):
        """
        Terminates a server process identified by the key `k`.

        This method attempts to terminate a server process by its PID. It first checks if the server
        exists in the global dictionary and if it is currently running. If the server is not running,
        it removes the server from the global dictionary. If the server is running, it sends SIGTERM
        and waits up to ``GRACEFUL_WAIT`` seconds for a cooperative shutdown, escalating to SIGKILL
        (waiting a further ``FORCE_WAIT`` seconds) if needed. Every terminating branch reaps the child
        so it does not linger as a zombie.

        Args:
            k (str): The key identifying the server to be terminated.

        Returns:
            bool: True if the server was successfully terminated or not found, False if the process
                survived even SIGKILL (in which case the pid entry is retained for recovery).
        """
        with self._state_lock:
            self.load_global()  # reload in case any servers were appended
            if k not in self.d:
                LAUNCH_LOGGER.info(f"Server '{k}' not found in pid dict.")
                return True

            active = self.list_active()
            if k not in [key for key, _, _, _ in active]:
                LAUNCH_LOGGER.info(
                    f"Server '{k}' is not running, removing from global dict."
                )
                self._reap_child(k)  # in case the child exited but was never waited on
                self._forget(k)
                return True

            pid = self.d[k]["pid"]
        try:
            p = psutil.Process(pid)
        except psutil.NoSuchProcess:
            LAUNCH_LOGGER.info(f"Server '{k}' (pid {pid}) already gone.")
            self._reap_child(k)
            self._forget(k)
            return True

        # Windows gets a cooperative step first, because it otherwise has none:
        # `p.terminate()` there is `TerminateProcess`, which stops the process
        # without running a single shutdown handler, so the GRACEFUL_WAIT below
        # is measuring a corpse. CTRL_BREAK is the nearest thing to a polite stop
        # and uvicorn handles it. A False return means no event was delivered, so
        # nothing is waited for and the ladder proceeds exactly as before.
        if win_job.supported() and win_job.ctrl_break(pid, LAUNCH_LOGGER):
            if self._wait_gone(p, self.GRACEFUL_WAIT, k):
                LAUNCH_LOGGER.info(
                    f"Successfully terminated server '{k}' (graceful, CTRL_BREAK)."
                )
                self._forget(k)
                return True
            LAUNCH_LOGGER.warning(
                f"Server '{k}' still alive {self.GRACEFUL_WAIT}s after CTRL_BREAK; "
                f"escalating."
            )

        # Send SIGTERM (an alias for kill() on Windows) and wait past the servers'
        # graceful-shutdown floor before escalating to SIGKILL. Every branch reaps
        # the child so it never lingers as a zombie.
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            self._reap_child(k)
            self._forget(k)
            return True
        except Exception:
            LAUNCH_LOGGER.error(f"Error signaling server '{k}'", exc_info=True)
            return False

        if self._wait_gone(p, self.GRACEFUL_WAIT, k):
            LAUNCH_LOGGER.info(f"Successfully terminated server '{k}' (graceful).")
            self._forget(k)
            return True

        LAUNCH_LOGGER.warning(
            f"Server '{k}' still alive after {self.GRACEFUL_WAIT}s SIGTERM; "
            f"escalating to SIGKILL."
        )
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
        except Exception:
            LAUNCH_LOGGER.error(f"Error killing server '{k}'", exc_info=True)

        if self._wait_gone(p, self.FORCE_WAIT, k):
            LAUNCH_LOGGER.info(f"Successfully killed server '{k}' (SIGKILL).")
            self._forget(k)
            return True

        LAUNCH_LOGGER.error(f"Failed to terminate server '{k}' even after SIGKILL.")
        return False

    def close(self):
        """
        Terminates all active servers in a specific order and removes the PID file.
        This method performs the following steps:
        1. Lists all active servers.
        2. Prints the list of active servers.
        3. Iterates through a predefined kill order (`KILL_ORDER`) and terminates servers in each group.
        4. Kills the servers of one group concurrently, then moves to the next.
        5. Kills any remaining active servers.
        6. Prints a message if any servers failed to terminate.
        7. Removes the PID file if all servers are successfully terminated.
        The method uses the following helper methods:
        - `list_active()`: Returns a list of active servers.
        - `print_message()`: Prints messages to the console.
        - `kill_server(server)`: Terminates the specified server.
        Raises:
            OSError: If there is an issue removing the PID file.
        """
        active = self.list_active()
        LAUNCH_LOGGER.info(f"active pidds: {active}")

        activeserver = [k for k, _, _, _ in active]
        # Groups go in order; the servers inside one go concurrently. They are
        # independent processes, each with its own CTRL_BREAK grace window, so
        # serially those windows (often uvicorn's whole 5 s graceful timeout)
        # added up across a group instead of overlapping.
        KILL_ORDER = ["operator", "visualizer", "action", "orchestrator"]
        for group in KILL_ORDER:
            targets = [s for s in self.servers.get(group, {}) if s in activeserver]
            if not targets:
                continue
            LAUNCH_LOGGER.info(f"Killing {group} group: {targets}")
            with ThreadPoolExecutor(max_workers=len(targets)) as pool:
                list(pool.map(self._kill_contained, targets))

        # kill whats left
        for k, _, _, _ in self.list_active():
            self._kill_contained(k)
        active = self.list_active()
        if active:
            LAUNCH_LOGGER.warning(
                f"Following servers failed to terminate: {active}. "
                f"Retaining '{self.pidFilePath}' for recovery."
            )
        else:
            LAUNCH_LOGGER.info(f"All servers terminated. Removing '{self.pidFilePath}'")
            if os.path.exists(self.pidFilePath):
                os.remove(self.pidFilePath)


class StaleGroupError(Exception):
    """A launch was attempted while a previous group is still serving.

    Carries the live members so the caller can print them; raised instead of
    launching because the alternative is the failure this guards against -- the
    new launch cannot bind the held ports, logs "already running" at INFO for
    every server, and leaves the *old* processes serving their original code
    while everything reports success.

    Attributes:
        members: ``[(server_key, host, port, pid), ...]`` still alive.
        pidFilePath: Pid pickle the members were recorded in.
    """

    def __init__(self, members, pidFilePath):
        self.members = members
        self.pidFilePath = pidFilePath
        super().__init__(self.report())

    def report(self) -> str:
        """Return the operator-facing explanation, listing every live member."""
        lines = [
            f"{len(self.members)} server(s) from an earlier launch are STILL "
            f"RUNNING and hold their ports:",
            "",
        ]
        for key, host, port, pid in self.members:
            lines.append(f"    {key:<16} pid {pid:<8} {host}:{port}")
        lines += [
            "",
            "Launching now would NOT start these servers -- the new group would",
            "fail to bind their ports and quietly defer to the old processes,",
            "which keep serving the code they were started with. Choose one:",
            "",
            "    --reconnect        attach this monitor to the running group",
            "                       (what a CTRL-d disconnect is resumed with)",
            "    --force-relaunch   shut the running group down, then launch",
            "",
            f"PIDs are recorded in {self.pidFilePath}.",
        ]
        return "\n".join(lines)


def group_map(confDict):
    """Return ``{group: {server_key: server_cfg}}`` for every launchable group.

    Args:
        confDict (dict): Loaded configuration.

    Returns:
        dict: Servers bucketed by :data:`LAUNCH_ORDER` group.
    """
    return {
        k: {sk: sv for sk, sv in confDict["servers"].items() if sv["group"] == k}
        for k in LAUNCH_ORDER
    }


def prune_dead_pids(pidd):
    """Drop pid entries whose processes are gone, silently.

    The common case: a group was shut down (or died) and the pickle still lists
    its PIDs. Nothing is wrong, so nothing is logged above debug -- the guard
    must not become noise on every ordinary launch.

    Args:
        pidd (Pidd): Registry to prune. Rewritten only if something changed.

    Returns:
        list: Server keys that were removed.
    """
    live = {k for k, _, _, _ in pidd.list_active()}
    dead = [k for k in list(pidd.d) if k not in live]
    for k in dead:
        del pidd.d[k]
    if dead:
        pidd.write_global()
        LAUNCH_LOGGER.debug(
            f"Cleared {len(dead)} stale pid entr{'y' if len(dead) == 1 else 'ies'} "
            f"for server(s) that are no longer running: {dead}"
        )
    return dead


def shutdown_live_members(pidd, confDict):
    """Tear down an already-running group through the normal teardown path.

    Sends the same ordered ``POST /shutdown`` sweep a CTRL-x teardown does, so
    drivers disconnect and orchestrators export their queues to
    ``STATES/queues.pck``, then hands over to :meth:`Pidd.close` for signalling
    and reaping. Used by ``--force-relaunch``, where the members were adopted
    from the pickle rather than spawned here, so ``pidd.procs`` is empty and
    ``close()`` does the signalling on PID alone.

    Args:
        pidd (Pidd): Registry holding the live members.
        confDict (dict): Loaded configuration, for each server's group.

    Returns:
        bool: True if nothing survived the teardown.
    """
    from helao.helpers.tls import http_url, requests_kwargs

    servers = confDict.get("servers", {})
    for group in SHUTDOWN_POST_ORDER:
        for key, host, port, _pid in pidd.list_active():
            if servers.get(key, {}).get("group") != group:
                continue
            LAUNCH_LOGGER.info(f"Shutting down stale {group}/{key} at {host}:{port}.")
            try:
                requests.post(
                    http_url(host, port, "/shutdown"),
                    timeout=SHUTDOWN_POST_TIMEOUT,
                    **requests_kwargs(),
                )
            except Exception:
                # Already dead, wedged, or a bokeh app with no /shutdown route.
                # close() below is what actually guarantees termination.
                LAUNCH_LOGGER.info(
                    f" ... no cooperative shutdown from {key}; will signal it."
                )
    # close() needs the group map it normally gets from launch_server_groups.
    pidd.servers = group_map(confDict)
    pidd.close()
    pidd.write_global()  # close() removes the pickle on success; recreate it
    survivors = pidd.list_active()
    if survivors:
        LAUNCH_LOGGER.error(
            f"Could not terminate {[k for k, _, _, _ in survivors]}; they still "
            f"hold their ports."
        )
        return False
    return True


def resolve_existing_group(pidd, confDict, reconnect=False, force_relaunch=False):
    """Decide what to do about servers left over from an earlier launch.

    Called before anything is launched. Dead pid entries are pruned silently;
    genuinely live ones are only accepted with an explicit flag, because
    deferring to them silently is the bug this exists to prevent.

    Args:
        pidd (Pidd): Registry loaded from the pid pickle.
        confDict (dict): Loaded configuration.
        reconnect (bool): Attach to the live group and proceed (the pre-existing
            behaviour, now opt-in).
        force_relaunch (bool): Tear the live group down, then proceed.

    Raises:
        StaleGroupError: Live members exist and neither flag was given.

    Returns:
        list: The live members found (empty when the pickle was merely stale).
    """
    prune_dead_pids(pidd)
    members = pidd.list_active()
    if not members:
        return []
    if force_relaunch:
        LAUNCH_LOGGER.warning(
            f"--force-relaunch: shutting down {len(members)} server(s) from an "
            f"earlier launch: {[k for k, _, _, _ in members]}"
        )
        if not shutdown_live_members(pidd, confDict):
            raise StaleGroupError(pidd.list_active(), pidd.pidFilePath)
        return members
    if reconnect:
        LAUNCH_LOGGER.warning(
            f"--reconnect: attaching to {len(members)} server(s) already running "
            f"from an earlier launch: {[k for k, _, _, _ in members]}. These keep "
            f"the code they were STARTED with -- this launch does not reload them."
        )
        return members
    raise StaleGroupError(members, pidd.pidFilePath)


def validateConfig(PIDD, confDict, helao_repo_root):
    """
    Validates the configuration dictionary for the servers.

    Args:
        PIDD (object): An object containing required keys (`reqKeys`) and code keys (`codeKeys`).
        confDict (dict): Configuration dictionary containing server details.
        helao_repo_root (str): Root directory path for the helao project.

    Returns:
        bool: True if the configuration is valid, False otherwise.

    The function performs the following checks:
    1. Ensures the 'servers' key is present in the configuration dictionary.
    2. Validates each server configuration:
        - Checks for the presence of required keys.
        - Ensures 'host' is a string.
        - Ensures 'port' is an integer.
        - Ensures 'group' is a string.
        - Validates code keys, ensuring only one is present and it is a string.
        - Checks if the server code file exists in the specified path.
    3. Ensures all server host:port combinations are unique.

    If any of these checks fail, an appropriate error message is printed and the function returns False.
    """
    if "servers" not in confDict:
        _mux_log("info", "'servers' key not defined in config dictionary.")
        return False
    for server in confDict["servers"]:
        serverDict = confDict["servers"][server]
        hasKeys = [k in serverDict for k in PIDD.reqKeys]
        hasCode = [k for k in serverDict if k in PIDD.codeKeys]
        if not all(hasKeys):
            _mux_log(
                "info",
                f"{server} config is missing {[k for k, b in zip(PIDD.reqKeys, hasKeys) if not b]}.",
            )
            return False
        if not isinstance(serverDict["host"], str):
            _mux_log("info", f"{server} server 'host' is not a string")
            return False
        if not isinstance(serverDict["port"], int):
            _mux_log("info", f"{server} server 'port' is not an integer")
            return False
        if not isinstance(serverDict["group"], str):
            _mux_log("info", f"{server} server 'group' is not a string")
            return False
        if hasCode:
            if len(hasCode) != 1:
                _mux_log(
                    "info",
                    f"{server} cannot have more than one code key {PIDD.codeKeys}",
                )
                return False
            if not isinstance(serverDict[hasCode[0]], str):
                _mux_log("info", f"{server} server '{hasCode[0]}' is not a string")
                return False
            # launchPath = os.path.join(
            #     "helao",
            #     "servers",
            #     serverDict["group"],
            #     serverDict[hasCode[0]] + ".py",
            # )
            # if not os.path.exists(os.path.join(helao_repo_root, launchPath)):
            #     LAUNCH_LOGGER.info(
            #         f"{server} server code helao/servers/{serverDict['group']}/{serverDict[hasCode[0]]+'.py'} does not exist."
            #     )
            #     return False
    serverAddrs = []
    for d in confDict["servers"].values():
        serverAddrs.extend(reserved_addresses(d))
    if len(serverAddrs) != len(set(serverAddrs)):
        _mux_log("info", "Server host:port locations are not unique.")
        return False
    # Single-owner sample-state guardrail: at most one server may declare
    # params.positions (the SAMPLE server after the archive hoist). Two owners
    # would race/clobber the shared archive-state JSON.
    positionsOwners = [
        server
        for server, d in confDict["servers"].items()
        if isinstance(d.get("params"), dict) and d["params"].get("positions")
    ]
    if len(positionsOwners) > 1:
        _mux_log(
            "info",
            f"More than one server declares 'params.positions': "
            f"{positionsOwners}. Exactly one sample-state owner is allowed.",
        )
        return False
    return True


def strip_tls_env() -> list[str]:
    """Remove every ``HELAO_TLS_*`` variable from this process's environment.

    Returns the removed names, sorted. :func:`main` calls it first, so neither
    the launcher's own TLS settings nor any child it spawns see them. Children
    inherit ``os.environ``, directly or through ``ConsoleMux.child_env``.
    Servers take TLS only from the config's ``tls:`` block, which
    :func:`abort_on_tls_errors` has checked. JupyterHub kernels that share this
    env keep the variables as clients.
    """
    names = sorted(k for k in os.environ if k.startswith("HELAO_TLS_"))
    for name in names:
        del os.environ[name]
    return names


def abort_on_tls_errors(config: dict) -> None:
    """Exit 1 before anything starts when the config's ``tls:`` block is unusable.

    Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md,
    "Launch checks". No ``tls:`` block: returns at once and TLS stays off.
    """
    if "tls" not in config:
        return
    from helao.helpers.tls import check_launch

    errors = check_launch(config)
    if errors:
        cprint(
            "\nTLS launch check failed:\n"
            + "\n".join(f"  - {e}" for e in errors)
            + "\n",
            "red",
            attrs=["bold"],
        )
        sys.exit(1)


def print_tls_banner(config: dict) -> str | None:
    """Banner lines for TLS mode: the tag, and the near-expiry warning.

    Returns the expiry warning (also printed) so :func:`main` can log it once
    ``LAUNCH_LOGGER`` exists; the banner is not in the log.
    """
    if "tls" not in config:
        return None
    from helao.helpers.tls import expiry_warning

    cprint("TLS: mTLS required on every server\n", "green", attrs=["bold"])
    warning = expiry_warning(config)
    if warning:
        cprint(f"WARNING: {warning}\n", "yellow", attrs=["bold"])
    return warning


def stdin_is_interactive() -> bool:
    """Whether stdin can be put in cbreak mode for the hotkey reader.

    False when the launcher is scripted, piped, or run from a harness: there
    is no terminal to read keys from. Checked rather than discovered by
    exception because ``termios.tcgetattr`` raises from inside the reader
    thread, which killed the thread with a traceback and no explanation.
    """
    try:
        return bool(sys.stdin) and sys.stdin.isatty()
    except (AttributeError, ValueError):
        # A closed or replaced stdin. Either way there is no terminal.
        return False


def _posix_getchar():
    """Read one character in cbreak mode (POSIX).

    click.getchar()/tty.setraw put the terminal in *raw* mode for the blocking
    read, which disables output post-processing (OPOST/ONLCR). Because the
    key-reader thread blocks in this read almost continuously, log lines
    emitted by other threads during that window get a bare '\\n' with no
    carriage return, so every line stair-steps further right across the
    terminal. cbreak leaves OPOST/ONLCR enabled (it only turns off canonical
    mode and echo), so '\\n' -> '\\r\\n' translation still happens and log
    lines stay left-aligned. Control keys (CTRL-r/x/d) arrive as single bytes
    either way. TCSANOW, not setcbreak's default TCSAFLUSH: the flush threw away
    unread input on every key, which ate pasted or fast-typed menu digits.
    """
    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        ch = os.read(fd, 1)
        if not ch:
            raise EOFError
        return ch.decode(errors="replace")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def wait_key():
    """
    Waits for a key press and returns the character of the key pressed.

    Handles different exceptions to return specific characters:
    - If a KeyboardInterrupt occurs, returns '\x03'.
    - If an EOFError occurs, returns '\x1a' for Windows ('nt') or '\x04' for other OS.

    Returns:
        str: The character of the key pressed or a specific character based on the exception.
    """
    if not stdin_is_interactive():
        # Same character EOF yields: the caller treats it as "disconnect the
        # monitor", which leaves the servers running. Anything else would tear
        # down a group merely because nobody is at a terminal.
        return "\x1a" if os.name == "nt" else "\x04"
    try:
        if os.name == "nt":
            keypress = click.getchar()
        else:
            keypress = _posix_getchar()
    except KeyboardInterrupt:
        keypress = "\x03"
    except EOFError:
        if os.name == "nt":
            keypress = "\x1a"
        else:
            keypress = "\x04"
    except Exception:
        # termios.error when stdin turns out not to be a terminal after all
        # (redirected between the check and the read). Uncaught, this killed
        # the reader thread with a bare traceback.
        #
        # LAUNCH_LOGGER is None until the launcher builds it, and this can run
        # before that: logging unconditionally would raise AttributeError from
        # inside the handler, replacing one crash with another.
        if LAUNCH_LOGGER is not None:
            LAUNCH_LOGGER.warning(
                "hotkey reader could not read from stdin; disconnecting the monitor"
            )
        keypress = "\x1a" if os.name == "nt" else "\x04"
    return keypress


def read_menu_line(prompt: str) -> str:
    """Read one line of menu input a key at a time, echoing it ourselves.

    ``input()`` needs the console in line mode with echo on, and on Windows that
    mode is shared with every attached process, so it cannot be trusted. Going
    through :func:`wait_key` depends on no mode. Enter returns the text; Esc and
    the interrupt/EOF/failure characters ``wait_key`` returns cancel with ``""``.
    ``click.getchar`` already folds a Windows special key (arrow, F-key) into one
    multi-character string, which is ignored here. On POSIX the same keys send
    an escape sequence whose leading ``\x1b`` cancels the prompt; cancelling is
    the safe direction, since nothing restarts.
    """
    sys.stdout.write(prompt)
    sys.stdout.flush()
    text = ""
    while True:
        key = wait_key()
        if key in ("\r", "\n"):
            sys.stdout.write("\n")
            sys.stdout.flush()
            return text
        if key in ("\x1b", "\x03", "\x04", "\x1a"):
            sys.stdout.write("\n")
            sys.stdout.flush()
            return ""
        if key in ("\x08", "\x7f"):
            if text:
                text = text[:-1]
                sys.stdout.write("\b \b")
                sys.stdout.flush()
        elif len(key) == 1 and key.isprintable():
            text += key
            sys.stdout.write(key)
            sys.stdout.flush()


def _kernel32():
    """The Windows ``kernel32`` handle; a seam so tests can fake it."""
    import ctypes

    k32 = win_job._kernel32()
    if k32 is not None:
        k32.GetStdHandle.restype = ctypes.c_void_p  # a HANDLE, not a C int
    return k32


def _check_console_input_mode() -> None:
    """Windows only: put the console back in line+echo mode if it is not.

    The input mode is shared by every process on the console. The CTRL-r prompt
    no longer depends on it (:func:`read_menu_line`), but a raw mode is worth a
    log line, and the shell gets its echo back when the launcher exits. Never
    raises.
    """
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = _kernel32()
        handle = ctypes.c_void_p(k32.GetStdHandle(-10))  # STD_INPUT_HANDLE
        mode = wintypes.DWORD()
        if not k32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        if mode.value & 0x6 == 0x6:  # ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT
            return
        # LAUNCH_LOGGER is None until the launcher builds it.
        if LAUNCH_LOGGER is not None:
            LAUNCH_LOGGER.warning(
                f"console input mode is {mode.value:#x} (line input or echo off); "
                "another process on this console, or a launcher that exited "
                "mid-read, left it that way."
            )
        ok = bool(k32.SetConsoleMode(handle, mode.value | 0x7))
        if LAUNCH_LOGGER is not None:
            LAUNCH_LOGGER.warning(
                f"restored console input mode to {mode.value | 0x7:#x}"
                if ok
                else "could not restore the console input mode"
            )
    except Exception as exc:
        if LAUNCH_LOGGER is not None:
            LAUNCH_LOGGER.debug(f"console input mode check failed: {exc!r}")


def watch_until(stop: threading.Event, poll_seconds: float, poll_once) -> None:
    """Call ``poll_once`` every ``poll_seconds`` until ``stop`` is set.

    Waits on the event instead of sleeping, so a group teardown stops the
    hot-reload watcher within one wait rather than after its next poll.
    """
    if poll_seconds <= 0:
        # Event.wait(<=0) returns at once, so this would spin on git forever;
        # time.sleep used to raise instead.
        raise ValueError(f"poll_seconds must be positive, got {poll_seconds}")
    while not stop.wait(poll_seconds):
        poll_once()


def guarded_restart(teardown_started, servername, stop_old, start_new) -> bool:
    """Restart one server unless a group teardown has begun.

    Checked twice: before the server is touched, and again once the old process
    is gone, so a teardown that starts mid-restart never gets a fresh server
    relaunched underneath it. On hte-ecms-03 (2026-10-14) the hot-reload watcher
    relaunched PSTAT four seconds into a CTRL-x, re-initializing the Gamry, and
    the teardown then had to kill the new process again.

    Returns:
        bool: True when the server was relaunched.
    """
    if teardown_started.is_set():
        LAUNCH_LOGGER.info(f"Not restarting {servername}: group teardown in progress.")
        return False
    stop_old()
    if teardown_started.is_set():
        LAUNCH_LOGGER.info(
            f"Stopped {servername} but not relaunching it: group teardown in progress."
        )
        return False
    start_new()
    return True


def group_restart_complete(restarted: set, servername: str, active) -> bool:
    """Note one server restart; True once every active server has restarted.

    ``restarted`` holds the servers restarted since the launch record was last
    written. When it covers every name in ``active``, the whole group now runs
    code loaded after that record, so the caller rewrites it; the set is
    cleared for the next round.
    """
    restarted.add(servername)
    if set(active) <= restarted:
        restarted.clear()
        return True
    return False


def launcher(
    confArg,
    confDict,
    helao_repo_root,
    extraopt="",
    restore=False,
    reconnect=False,
    force_relaunch=False,
):
    """
    Launches the Helao servers based on the provided configuration.
    Args:
        confArg (str): Path to the configuration file.
        confDict (dict): Dictionary containing the configuration details.
        helao_repo_root (str): Root directory of the Helao project.
        extraopt (str, optional): Additional options for launching. Defaults to "".
        restore (bool, optional): When True, pass ``--restore`` to launched
            orchestrators so they import their saved queues on startup. Defaults
            to False.
        reconnect (bool, optional): Attach to a group that is already running
            instead of refusing to launch. Defaults to False.
        force_relaunch (bool, optional): Tear down a group that is already
            running, then launch. Defaults to False.
    Raises:
        StaleGroupError: If servers from an earlier launch are still running and
            neither ``reconnect`` nor ``force_relaunch`` was given.
        Exception: If the configuration is invalid.
        Exception: If a server cannot be started due to port conflicts.
    Returns:
        Pidd: An instance of the Pidd class containing the process IDs of the launched servers.
    """
    # Strip ANY config extension (.py/.yml/.yaml), not just .py, so launching by
    # a full path to a .yml config (read_config accepts either a bare prefix or a
    # full path) yields a clean prefix -- the pid pickle is named
    # pids_<confPrefix>_<extraopt>.pck and kill_group globs it, so a stray ".yml"
    # here would change the pickle name. splitext drops only the final extension.
    confPrefix = os.path.splitext(os.path.basename(confArg))[0]
    # get the BaseModel which contains all the dirs for helao
    helaodirs = helao_dirs(confDict, "launcher")

    pidd = Pidd(
        pidFile=f"pids_{confPrefix}_{extraopt}.pck",
        pidPath=helaodirs.states_root,
        configPrefix=confPrefix,
    )
    # Before anything is launched: refuse to start on top of a group that is
    # still serving, unless the operator said which way to resolve it.
    members = resolve_existing_group(
        pidd=pidd,
        confDict=confDict,
        reconnect=reconnect,
        force_relaunch=force_relaunch,
    )
    if not validateConfig(
        PIDD=pidd, confDict=confDict, helao_repo_root=helao_repo_root
    ):
        LAUNCH_LOGGER.error(f"Configuration for '{confPrefix}' is invalid.")
        raise Exception(f"Configuration for '{confPrefix}' is invalid.")
    else:
        LAUNCH_LOGGER.info(f"Configuration for '{confPrefix}' is valid.")

    # The launch record anchors the /versions page's drift check. A reconnect
    # to live members is the same group run, and a visualizer-only launcher
    # shares the config with the full one: neither may overwrite it.
    if not (reconnect and members) and extraopt not in ("liveonly", "gpvis"):
        from helao.helpers.version_info import write_launch_record

        if write_launch_record(str(helaodirs.states_root), confPrefix) is None:
            LAUNCH_LOGGER.warning("could not write the launch record")

    launch_server_groups(
        pidd=pidd,
        confArg=confArg,
        confDict=confDict,
        helao_repo_root=helao_repo_root,
        extraopt=extraopt,
        restore=restore,
    )
    return pidd


def launch_server_groups(
    pidd, confArg, confDict, helao_repo_root, extraopt="", restore=False
):
    """Launch every configured server group into ``pidd``, in ``LAUNCH_ORDER``.

    Skips servers already running (matched by key/host/port) and servers whose
    host:port is occupied by something else, so it is safe to call against a
    partially-populated group. Shared by the cold start (:func:`launcher`) and
    by the CTRL-r "R" full relaunch, so both bring servers up in exactly the
    same order by exactly the same code path.

    ``pidd.servers`` and ``pidd.orchServs`` are (re)derived from ``confDict``
    here rather than by the caller, so a relaunch after a config edit picks up
    the current server set.

    Args:
        pidd (Pidd): Process registry to populate. Mutated in place, so existing
            closures over it stay valid across a relaunch.
        confArg (str): Config path/prefix forwarded to each server launcher.
        confDict (dict): Loaded configuration.
        helao_repo_root (str): Repo root used as the subprocess cwd.
        extraopt (str, optional): ``liveonly``/``gpvis``/``nolive``/``actionvis``
            visualizer filter. Defaults to "".
        restore (bool, optional): When True, pass ``--restore`` to launched
            orchestrators so they import their saved queues. Defaults to False.

    Returns:
        Pidd: The same ``pidd`` that was passed in, now populated.
    """
    # get running pids
    active = pidd.list_active()
    activeKHP = [(k, h, p) for k, h, p, _ in active]
    activeHP = [(h, p) for k, h, p, _ in active]
    pidd.servers = group_map(confDict)
    pidd.orchServs = []
    for group in LAUNCH_ORDER:
        LAUNCH_LOGGER.info(f"Launching {group} group.")
        launched_fast, launched_other = [], []
        if group in pidd.servers.keys():
            G = pidd.servers[group]
            for server in G.keys():
                S = G[server]
                codeKey = [k for k in S if k in pidd.codeKeys]
                if codeKey:
                    codeKey = codeKey[0]
                    servPy = S[codeKey]
                else:
                    servPy = None
                servHost = S["host"]
                servPort = S["port"]
                servKHP = (server, servHost, servPort)
                servHP = (servHost, servPort)
                if extraopt in ["liveonly", "gpvis"] and servPy != "live_visualizer":
                    continue
                # if 'py' key is None, assume remotely started or monitored by a separate action
                if servPy is None:
                    LAUNCH_LOGGER.info(
                        f"{server} does not specify one of ({pidd.codeKeys}) so action server will not be managed by this launcher.",
                    )
                elif servKHP in activeKHP:
                    LAUNCH_LOGGER.info(
                        f"{server} already running with pid [{active[activeKHP.index(servKHP)][3]}]",
                    )
                    # Adopt an orchestrator we are reconnecting to (--reconnect,
                    # or a CTRL-r relaunch that found it still up). It is in our
                    # own pid pickle and passed the cmdline identity check, so it
                    # is ours, not the externally-managed case below -- and
                    # without this it would be missing from orchServs, so the
                    # teardown's /shutdown sweep would skip it and its queues
                    # would never be exported to STATES/queues.pck.
                    if group == "orchestrator" and codeKey == "fast":
                        pidd.orchServs.append(server)
                elif servHP in activeHP:
                    LAUNCH_LOGGER.warning(
                        f"Cannot start {server}, {servHost}:{servPort} is already in use."
                    )
                else:
                    LAUNCH_LOGGER.info(
                        f"Launching {server} at {servHost}:{servPort} using module {servPy}",
                    )
                    if codeKey == "fast":
                        if group == "orchestrator":
                            pidd.orchServs.append(server)
                        cmd = ["python", "-u", "fast_launcher.py", confArg, server]
                        if restore and group == "orchestrator":
                            cmd.append("--restore")
                            LAUNCH_LOGGER.info(
                                f"{server} launched with --restore; will import saved queues."
                            )
                        p = subprocess.Popen(
                            cmd,
                            cwd=helao_repo_root,
                            env=CONSOLE.child_env(),
                            **CONSOLE.spawn_kwargs(),
                        )
                        CONSOLE.register(server, p)
                        ppid = p.pid
                    elif codeKey == "bokeh":
                        if (
                            extraopt in ["nolive", "actionvis"]
                            and servPy == "live_visualizer"
                        ):
                            continue
                        cmd = ["python", "-u", "bokeh_launcher.py", confArg, server]
                        p = subprocess.Popen(
                            cmd,
                            cwd=helao_repo_root,
                            env=CONSOLE.child_env(),
                            **CONSOLE.spawn_kwargs(),
                        )
                        CONSOLE.register(server, p)
                        ppid = p.pid
                    elif codeKey == "reflex":
                        cmd = ["python", "-u", "reflex_launcher.py", confArg, server]
                        p = subprocess.Popen(
                            cmd,
                            cwd=helao_repo_root,
                            env=CONSOLE.child_env(),
                            **CONSOLE.spawn_kwargs(),
                        )
                        CONSOLE.register(server, p)
                        ppid = p.pid
                    else:
                        LAUNCH_LOGGER.warning(
                            f"No launch method available for code type '{codeKey}', cannot launch {group}/{servPy}.py",
                        )
                        continue
                    pidd.store_pid(server, servHost, servPort, ppid)
                    pidd.procs[server] = p
                    if codeKey == "fast":
                        launched_fast.append((server, servHost, servPort, p))
                    else:
                        launched_other.append(server)
                    time.sleep(0.5)
        if group != LAUNCH_ORDER[-1]:
            wait_group_ready(group, launched_fast, launched_other)
    return pidd


#: Upper bound on how long one launched FastAPI server may take to answer
#: ``/get_status`` before the next group starts anyway (with a warning).
GROUP_READY_TIMEOUT_S = 60.0


def wait_group_ready(
    group, launched_fast, launched_other, sleep=time.sleep, now=time.time
):
    """Hold the next launch group until this group's servers answer.

    A fixed pause used to sit here, but the orchestrator's ``subscribe_all``
    gives each action server only ~30 s of retries; on a slow machine, with
    every server of a group booting at once, an action server could come up
    after that and leave the orchestrator unable to run experiments. So each
    FastAPI server launched in the group is polled on ``/get_status`` (it
    serves only after its startup, driver connect included, has finished).
    A server whose process has already exited is not waited on; the
    early-exit supervision reports it. Bokeh/Reflex servers have no
    ``/get_status``: a group that launched only those keeps the old pause.
    """
    if not launched_fast:
        if launched_other:
            sleep(3)
        return
    LAUNCH_LOGGER.info(
        f"Waiting for {len(launched_fast)} {group} server(s) to answer before "
        "the next group."
    )
    for server, host, port, proc in launched_fast:
        deadline = now() + GROUP_READY_TIMEOUT_S
        while not wait_for_server_ready(host, port, timeout=2.0):
            if proc.poll() is not None:
                LAUNCH_LOGGER.warning(f"{server} exited before answering; not waiting.")
                break
            if now() > deadline:
                LAUNCH_LOGGER.warning(
                    f"{server} not answering after {GROUP_READY_TIMEOUT_S:.0f} s; "
                    "starting the next group anyway."
                )
                break
        else:
            LAUNCH_LOGGER.info(f"{server} is up.")


# ---------------------------------------------------------------------------
# Early-exit supervision. The spawn loop above registers each child's pid and
# never looks at its exit status, so a server that refuses to start -- the
# Reflex UI declining to serve a bundle it knows is wrong is the case that
# prompted this -- leaves nothing but a dead pid and an ERROR buried in the
# scrolling multiplexed output, while the launch itself reads clean.
# ---------------------------------------------------------------------------

#: How long after launch to keep watching for a child that exits on its own.
#: Long enough to cover a server that fails during startup (a Reflex launcher
#: reaches its bundle decision several seconds in, after importing the app),
#: short enough that it is over before anyone could act on it anyway.
EARLY_EXIT_WINDOW = 90.0

#: Poll interval for that watch. Cheap: `Popen.poll` is a non-blocking waitpid.
EARLY_EXIT_INTERVAL = 1.0


def early_exits(procs):
    """Return ``[(server_key, returncode)]`` for children that have exited.

    Args:
        procs: ``{server_key: Popen}``, as ``Pidd.procs`` holds them.

    Returns:
        list: One entry per already-exited child, in key order.
    """
    out = []
    for key in sorted(procs):
        proc = procs[key]
        try:
            code = proc.poll()
        except Exception:
            continue
        if code is not None:
            out.append((key, code))
    return out


def supervise_early_exits(
    procs,
    report,
    window=EARLY_EXIT_WINDOW,
    interval=EARLY_EXIT_INTERVAL,
    stop=None,
    sleep=time.sleep,
    monotonic=time.monotonic,
):
    """Report each child that exits within ``window`` seconds, once.

    Polling rather than checking once right after ``Popen``: a refusal is a
    decision the child reaches only after loading its config and importing its
    app, which is seconds later, and blocking the spawn loop for that long to
    find out would delay every launch to catch a case that almost never fires.

    Args:
        procs: ``{server_key: Popen}``. Read live, so servers registered after
            this starts are covered too.
        report: Called ``report(server_key, returncode)`` per exited child.
        window: Seconds to keep watching.
        interval: Seconds between polls.
        stop: Predicate ending the watch early. Once a teardown or a CTRL-r
            restart begins, a child exiting is expected, and reporting it as a
            failed launch would be a lie.
        sleep: Injected for tests.
        monotonic: Injected for tests.

    Returns:
        list: The ``(server_key, returncode)`` pairs reported.
    """
    seen = set()
    reported = []
    deadline = monotonic() + window
    while monotonic() < deadline:
        if stop is not None and stop():
            break
        for key, code in early_exits(dict(procs)):
            if key in seen:
                continue
            seen.add(key)
            reported.append((key, code))
            report(key, code)
        sleep(interval)
    return reported


# ---------------------------------------------------------------------------
# Hot-reload support (Phase 2): map pulled git changes to the idle servers that
# must restart. See .omc/specs/deep-dive-hotreload-phase2.md. All helpers are
# pure/read-only; the orchestration lives in main()'s thread_hotreload so it can
# reuse restart_server and pidd.
# ---------------------------------------------------------------------------


def git_head(repo):
    """Return the current HEAD commit sha for ``repo`` (or None on failure)."""
    try:
        out = subprocess.run(
            ["git", "-C", repo, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if out.returncode == 0:
            return out.stdout.strip()
    except Exception:
        pass
    return None


def git_changed_files(repo, old_sha, new_sha):
    """Return absolute paths changed between ``old_sha`` and ``new_sha`` in ``repo``."""
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                repo,
                "diff",
                "--name-only",
                "--no-renames",
                f"{old_sha}..{new_sha}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if out.returncode != 0:
            return []
        return [
            os.path.abspath(os.path.join(repo, rel.strip()))
            for rel in out.stdout.splitlines()
            if rel.strip()
        ]
    except Exception:
        return []


def server_loaded_files(server_entry, server_key, root):
    """Return the set of repo files a server has loaded.

    FastAPI servers (``fast``) are queried live at ``/loaded_modules``; bokeh
    and reflex servers have no such HTTP route, so their startup snapshot at
    ``<root>/STATES/loaded_modules_<key>.json`` is read instead. Returns an empty
    set on any failure (treated as "no known mapping", so nothing is restarted
    on a bad read rather than restarting blindly)."""
    if "fast" in server_entry:
        from helao.helpers.tls import http_url, requests_kwargs

        try:
            resp = requests.post(
                http_url(server_entry["host"], server_entry["port"], "/loaded_modules"),
                timeout=10,
                **requests_kwargs(),
            )
            if resp.status_code == 200:
                return set(resp.json().keys())
        except Exception:
            return set()
        return set()
    # bokeh or reflex server (visualizer/operator)
    if root is None:
        return set()
    snap = os.path.join(root, "STATES", f"loaded_modules_{server_key}.json")
    try:
        with open(snap, encoding="utf-8") as f:
            return set(json.load(f).keys())
    except Exception:
        return set()


def wait_for_server_ready(host, port, timeout=30.0, interval=0.5):
    """Poll a just-restarted server until it accepts requests, or timeout.

    A freshly ``Popen``'d server needs a few seconds to boot uvicorn and bind
    its port. POSTing to it immediately (e.g. ``/attach_client`` when
    re-subscribing an orchestrator) raises ``ConnectionError`` because nothing
    is listening yet -- this is what broke hot-reload / CTRL-r re-subscription
    on Linux. Probe a cheap endpoint (``/get_status``) until it answers so the
    caller doesn't fire requests at a not-yet-listening socket.

    Returns True if the server responded before the timeout, else False.
    """
    from helao.helpers.tls import http_url, requests_kwargs

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            resp = requests.post(
                http_url(host, port, "/get_status"), timeout=5, **requests_kwargs()
            )
            if resp.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


_NO_PROXIES = {"http": None, "https": None, "all": None}


def server_is_idle(group, server_entry, tls=False):
    """Return True if a server is safe to restart (no active work).

    - action: ``/get_status`` shows no endpoint with active actions, AND the
      optional ``/hotreload_busy`` hook reports no pending background work
      (data syncer / analysis / batch-conversion queues, which are not action
      ``active_dict`` entries and would be lost on restart -- action servers get
      no --restore). A 404 on ``/hotreload_busy`` means an older server without
      the hook, so only the ``active_dict`` check gates it.
    - orchestrator: ``/global_status`` shows loop_state 'stopped' and no active
      actions. Pending (not-yet-dispatched) queue items are preserved across the
      restart via the --restore path, so they do not block idleness.
    - reflex (any group): not idle only on ``{"busy": true}`` from
      ``/runners_busy`` (backend port + 1; on 127.0.0.1 when ``tls``, where the
      backend binds loopback only), a timeout, or an unreadable reply;
      non-2xx (older process without the route) and refused connections are idle.
    - visualizer/operator: otherwise always idle (stateless bokeh subscribers).

    Any query failure returns False (fail safe: do not restart what we cannot
    confirm is idle)."""
    from helao.helpers.tls import http_url, requests_kwargs

    host, port = server_entry["host"], server_entry["port"]
    if "reflex" in server_entry:
        # A reflex server launches runner processes as children; a restart
        # SIGTERMs its process group and kills them mid-action (spec D4). Its
        # backend is on port + 1.
        try:
            # Local probe: never via an env proxy (a proxy error would read as
            # idle and restart the server mid-run).
            resp = requests.get(
                f"{local_backend_url(host, port, tls)}/runners_busy",
                timeout=5,
                proxies=_NO_PROXIES,  # type: ignore[arg-type]  (None = no proxy)
            )
            if not resp.ok:  # older Reflex process without the route: no runners
                return True
            return not resp.json().get("busy", True)
        except requests.exceptions.Timeout:
            return False  # alive but unresponsive: do not restart
        except requests.exceptions.ConnectionError:
            return True  # backend down: a restart is wanted
        except Exception:
            return False
    if group in ("visualizer", "operator"):
        return True
    try:
        if group == "orchestrator":
            resp = requests.post(
                http_url(host, port, "/global_status"), timeout=10, **requests_kwargs()
            )
            if resp.status_code != 200:
                return False
            gs = resp.json()
            return gs.get("loop_state") == "stopped" and not gs.get("active_dict")
        if group == "action":
            resp = requests.post(
                http_url(host, port, "/get_status"), timeout=10, **requests_kwargs()
            )
            if resp.status_code != 200:
                return False
            endpoints = resp.json().get("endpoints", {})
            if any(ep.get("active_dict") for ep in endpoints.values()):
                return False
            # No active HELAO action, but the server may still be draining a
            # background processing queue (data syncer, analysis, batch
            # conversions) that a restart would drop. Defer while busy. The
            # /hotreload_busy hook is optional: a 404 (older server without the
            # hook) means there is no background queue to protect.
            bresp = requests.post(
                http_url(host, port, "/hotreload_busy"),
                timeout=10,
                **requests_kwargs(),
            )
            if bresp.status_code == 404:
                return True
            if bresp.status_code != 200:
                return False
            return not bresp.json().get("busy", False)
    except Exception:
        return False
    # unknown group: be conservative
    return False


def wants_collector(extraopt: str) -> bool:
    """False for a visualizer-only launcher (``liveonly``/``gpvis``).

    Such a launcher shares its config, and so its ``log_port``, with the full
    launcher of the same group; its children write their own fallback files
    instead of binding or feeding a second collector.
    """
    return extraopt not in ("liveonly", "gpvis")


def start_repo_fetch(config, extraopt, helao_repo_root, log):
    """Fetch every repo in the background, so /versions and ``helao status``
    can say how far this checkout is from origin. Fetch only: it never pulls,
    so it cannot trigger a hot-reload restart. None when off (fetch_minutes 0,
    or a visualizer-only launcher, whose group's full launcher already fetches
    the same checkout)."""
    minutes = fetch_minutes(config, log)
    if minutes <= 0 or not wants_collector(extraopt):
        return None
    t = threading.Thread(
        target=fetch_loop,
        args=(
            discover_git_repos(helao_repo_root),
            minutes * 60,
            threading.Event(),
            log,
        ),
        daemon=True,
        name="repo-fetch",
    )
    t.start()
    return t


def main():
    """
    Main function to initialize and launch the HELAO application.
    This function performs the following tasks:
    1. Initializes colorama for colored terminal output.
    2. Checks if the script is running in the 'helao' environment.
    3. Validates the PYTHONPATH environment variable and retrieves paths for HELAO repositories.
    4. Loads the configuration file based on the provided argument.
    5. Runs the full unit-test suite when ``run_unit_tests: true`` is set in the loaded config.
    6. Clears the terminal screen and prints the HELAO banner.
    7. Displays the current branch and status of each local HELAO repository.
    8. Starts the group's log collector (not for a visualizer-only launcher).
    9. Launches the HELAO application using the provided configuration.
    10. Sets up hotkey listeners for terminating or restarting servers.
    The function also defines helper functions for printing messages, stopping servers,
    and handling hotkey inputs for server management.
    Raises:
        SystemExit: If unit tests fail (when enabled in config) or if PYTHONPATH is not defined.
    """
    colorama.init(strip=not sys.stdout.isatty())  # strip colors if stdout is redirected
    # before anything resolves TLS settings or spawns: servers use only the
    # config's checked tls: block (logged once LAUNCH_LOGGER exists)
    stripped_tls_env = strip_tls_env()
    if os.environ.get("CONDA_DEFAULT_ENV") != "helao":
        print(
            "launch.py launcher was not called from a 'helao' environment.",
        )
    python_path = os.environ.get("PYTHONPATH")
    if python_path is None:
        print("PYTHONPATH environment var not defined.")
        quit()
    else:
        python_paths = (
            python_path.split(";")
            if sys.platform == "win32"
            else python_path.split(":")
        )
        python_paths = [os.path.abspath(x) for x in python_paths]
        python_paths = [
            x for x in python_paths if os.path.basename(x).startswith("helao-async")
        ]
        print(python_paths)
        branches = {
            os.path.basename(x): subprocess.getoutput(
                f'git --git-dir={os.path.join(x, ".git")} branch --show-current'
            ).split("\n")[-1]
            for x in python_paths
        }
        print(branches)
    helao_repo_root = os.path.dirname(os.path.realpath(__file__))
    # Separate flags (e.g. --restore) from positional args so confArg and the
    # optional extraopt are not shifted by a flag's position on the command line.
    positional = [a for a in sys.argv[1:] if not a.startswith("--")]
    cli_flags = [a for a in sys.argv[1:] if a.startswith("--")]
    restore = "--restore" in cli_flags
    # Resolutions for "a group from an earlier launch is still running".
    # Mutually exclusive; --force-relaunch wins if both are given, since it is
    # the more explicit request ("I want NEW processes").
    reconnect = "--reconnect" in cli_flags
    force_relaunch = "--force-relaunch" in cli_flags
    if reconnect and force_relaunch:
        print(
            "--reconnect and --force-relaunch are mutually exclusive; "
            "proceeding with --force-relaunch."
        )
        reconnect = False
    confArg = positional[0]
    config = read_config(confArg)
    abort_on_tls_errors(config)
    # Run the full unit-test suite only when the config opts in.
    if config.get("run_unit_tests") is True:
        from run_unit_tests import main as run_all_unit_tests

        if run_all_unit_tests() != 0:
            sys.exit(1)

    # After the unit-test gate: that suite runs in this process and must see an
    # unconfigured CONFIG (ActionModel.url would return https://).
    # tls.py reads the tls: block from config_loader.CONFIG; the launcher's own
    # control calls (requests_kwargs/http_url) need it. Only with tls: set, so a
    # TLS-off launcher keeps today's state exactly.
    if "tls" in config:
        install_global_config(config)
    from helao.helpers.tls import http_url, requests_kwargs

    # save ntp time offset
    helaodirs = helao_dirs(config, "launcher")

    # Windows only: report -- but do not enforce -- the 260-character path
    # ceiling. A run tree is deep enough that a long experiment name breaches
    # MAX_PATH mid-action, and the failure surfaces as a FileNotFoundError from
    # a meta or data write rather than as anything that names a path length.
    # Deliberately a warning: a station whose paths happen to fit runs
    # correctly, and refusing to launch a production group over a machine
    # setting is the worse trade. See helao/core/tests/check_long_paths.py for
    # why this is an OS setting and not a \\?\ prefix in the writers.
    config_root = config.get("root")
    if sys.platform == "win32" and config_root:
        from helao.core.tests.check_long_paths import probe_root

        long_paths = probe_root(str(config_root))
        if not long_paths.ok:
            print(
                "WARNING: this machine still has the 260-character path "
                f"ceiling (longest usable path measured: {long_paths.reached}). "
                "A deep run tree will fail mid-action when a meta or data file "
                "breaches it. To remove it, from an elevated prompt run\n"
                "    python -m helao.core.tests.check_long_paths "
                f"{config_root} --enable\n"
                "then reboot."
            )

    get_ntp_time("time.nist.gov", os.path.join(helaodirs.log_root, "ntpLastSync.txt"))

    if len(positional) > 1:
        extraopt = positional[1]
    else:
        extraopt = ""

    print("\x1b[2J")  # clear screen
    print("\n\n")
    cprint(
        figlet_format(
            f"HELAO\n{get_hlo_version()[:7]}",
            font="nancyj-fancy",
        ),
        "magenta" if config["dummy"] else "green",
        attrs=["bold"],
    )
    for x in python_paths:
        repo = os.path.basename(x)
        cprint(
            f"\n\nlocal repo '{repo}' on branch: '{branches[repo]}'",
            "yellow" if config["dummy"] else "cyan",
            attrs=["bold"],
        )
        git_stat = subprocess.getoutput(
            f'git --git-dir={os.path.join(x, ".git")} show --stat'
        )
        git_stat = "\n".join(
            [
                s
                for s in git_stat.split("\n")
                if not s.strip().startswith(
                    "The system cannot find the path specified."
                )
            ]
        )
        cprint(git_stat, "yellow" if config["dummy"] else "cyan")
    cprint(
        f"\n\nusing config: {config['loaded_config_path']}\n", "white", attrs=["bold"]
    )
    tls_warning = print_tls_banner(config)
    modestring = "dummy" if config["dummy"] else "production"
    cprint(f"launching HELAO ({modestring} mode) in 5 seconds...\n\n", "white")
    time.sleep(5)

    # One collector for the whole group, bound before anything logs so the
    # launcher's own logger and every child (which inherits the env var, like
    # PARENT_PID_ENV below) connect to it. Fixed by the config, so a
    # --reconnect launcher re-binds the same port and detached children
    # re-attach on their own. Without a `root` there is no LOGS dir; the check
    # further down exits for that case.
    collector = None
    if helaodirs.log_root is not None and wants_collector(extraopt):
        try:
            log_port = resolve_log_port(config)
        except (ValueError, TypeError) as exc:
            cprint(f"\n{exc}\n", "red", attrs=["bold"])
            sys.exit(1)
        log_prefix = os.path.splitext(os.path.basename(confArg))[0]
        collector = LogCollector(log_endpoint(log_port), helaodirs.log_root, log_prefix)
        try:
            collector.start()
        except zmq.ZMQError as exc:
            cprint(
                f"\nlog_port {log_port} is in use ({exc}). Most likely an earlier "
                f"launcher of this group is still running (see the pids_*.pck file "
                f"under STATES): stop it, or launch with --force-relaunch. Change "
                f"log_port in the config only if a non-helao process holds the port.\n",
                "red",
                attrs=["bold"],
            )
            sys.exit(1)
        # the launcher's final records are lost if it exits without teardown;
        # stop() is idempotent
        atexit.register(collector.stop)
        os.environ[LOG_ENDPOINT_ENV] = log_endpoint(log_port)

    global LAUNCH_LOGGER
    logging.set_server_key("launch")
    LAUNCH_LOGGER = logging.make_logger(
        __file__, log_dir=helaodirs.log_root, log_level=config.get("log_level", 20)
    )
    if stripped_tls_env:
        LAUNCH_LOGGER.info(
            f"removed {', '.join(stripped_tls_env)} from the launcher environment: "
            "servers take TLS only from the config's tls: block"
        )
    if tls_warning:  # the banner is gone from the log; record it here
        LAUNCH_LOGGER.warning(tls_warning)
    # Gate the launcher's own console output on menu isolation too. Its records
    # are a small share of the terminal, but the per-keypress hotkey hint would
    # otherwise print straight over the menu.
    CONSOLE.install_log_gate(LAUNCH_LOGGER)
    # This process owns the CTRL-r menu and outlives its servers, so it is safe
    # to pipe their output through the mux. Opt in explicitly; fire-and-forget
    # callers of launcher() must not (see ConsoleMux.activate).
    CONSOLE.activate()
    # Children inherit both of these through their environment, so they are set
    # before anything is spawned:
    #   PARENT_PID_ENV    lets a child tell "my launcher died" from "my
    #                     launcher's pid was recycled" (see
    #                     helao.helpers.parent_death).
    #   DETACH_MARKER_ENV names the file this launcher writes if it exits while
    #                     deliberately leaving the group up (CTRL-d), which is
    #                     what stops the kernel's parent-death signal from
    #                     taking a healthy group down with the terminal.
    confPrefix = os.path.splitext(os.path.basename(confArg))[0]
    if helaodirs.states_root is None:
        # helao_dirs returns None for every path when the config has no `root`,
        # in which case Pidd cannot write its pid pickle either -- this just
        # fails with the reason instead of a TypeError from inside os.path.join.
        LAUNCH_LOGGER.error(
            f"Config '{confPrefix}' defines no 'root', so there is no STATES "
            f"directory to track this group in."
        )
        sys.exit(1)
    marker_path = detach_marker_path(str(helaodirs.states_root), confPrefix, extraopt)
    # A marker left by an earlier CTRL-d would otherwise keep protecting the
    # NEXT group from the orphan case this whole mechanism exists to fix.
    clear_detach_marker(marker_path)
    os.environ[PARENT_PID_ENV] = str(os.getpid())
    os.environ[DETACH_MARKER_ENV] = marker_path

    # Windows' half of the same guarantee. PDEATHSIG does not exist there, so the
    # launcher joins a kill-on-close job object and every server it spawns
    # inherits membership; the kernel then terminates the group if this process
    # dies. A no-op on Linux, where the children arm PDEATHSIG themselves.
    #
    # Bound to a name that lives as long as main() ON PURPOSE: closing the handle
    # is what triggers the kill, so letting it be garbage-collected would take
    # down the whole running group. Do not "tidy" this into a bare call.
    win_job_handle = win_job.assign_launcher(LAUNCH_LOGGER)

    try:
        pidd = launcher(
            confArg=confArg,
            confDict=config,
            helao_repo_root=helao_repo_root,
            extraopt=extraopt,
            restore=restore,
            reconnect=reconnect,
            force_relaunch=force_relaunch,
        )
    except StaleGroupError as stale:
        # Not a traceback: this is an operator-facing decision, and the listing
        # is the whole point.
        LAUNCH_LOGGER.error("Refusing to launch on top of a running group.")
        cprint(f"\n{stale.report()}\n", "red", attrs=["bold"])
        sys.exit(1)

    def report_early_exit(server_key, returncode):
        """Surface a server that gave up on its own, rather than losing it.

        Nothing else notices: the spawn loop only records the pid. The child's
        own ERROR does reach the console, but it scrolls past inside every
        other server's startup chatter, so the group reads as launched while
        one member is already gone.
        """
        LAUNCH_LOGGER.error(
            f"Server '{server_key}' exited on its own with code {returncode} "
            f"shortly after launch; it is NOT running. Its own log names the "
            f"reason."
        )
        cprint(
            f"\n{server_key} did not start (exit code {returncode}). "
            f"The rest of the group is running.\n",
            "red",
            attrs=["bold"],
        )

    #: Set the moment a stop is *asked for* -- teardown, CTRL-r, full relaunch.
    #: After that a child exiting is the point, not a failure to report.
    deliberate_stop = threading.Event()

    threading.Thread(
        target=supervise_early_exits,
        args=(pidd.procs, report_early_exit),
        kwargs={"stop": deliberate_stop.is_set},
        name="early-exit-supervisor",
        daemon=True,
    ).start()

    def hotkey_msg():
        """
        Prints a message with hotkey instructions for terminating orchestration group,
        restarting options, and disconnecting.

        The message includes the following hotkey instructions:
        - CTRL-x: Terminate orchestration group
        - CTRL-r: Restart options
        - CTRL-t: Toggle hot-reload watcher on/off
        - CTRL-d: Disconnect
        """
        LAUNCH_LOGGER.info(
            "CTRL-x to terminate orchestration group. CTRL-r for restart options. "
            "CTRL-t to toggle hot-reload. CTRL-d to disconnect."
        )

    def stop_server(groupname, servername):
        """
        Stops the specified server by unsubscribing its websockets and sending a shutdown request.

        Args:
            groupname (str): The name of the group to which the server belongs.
            servername (str): The name of the server to be stopped.

        Returns:
            dict: The server details including host and port.
        """
        LAUNCH_LOGGER.info(f"Unsubscribing {servername} websockets.")
        S = pidd.servers[groupname][servername]
        # /shutdown blocks until the server's shutdown_event (incl. the driver's
        # shutdown hook, e.g. gamry disconnect + kill GamryCOM) completes. Bound
        # the wait so a hung driver shutdown can't stall teardown forever; the
        # server-side handler keeps running and kill_server reaps afterward.
        requests.post(
            http_url(S["host"], S["port"], "/shutdown"),
            timeout=SHUTDOWN_POST_TIMEOUT,
            **requests_kwargs(),
        )
        return S

    def graceful_shutdown_all():
        """POST /shutdown to every managed server, in ``SHUTDOWN_POST_ORDER``.

        Gives each server its cooperative shutdown hook (drivers disconnect,
        orchestrators detach subscribers and export any non-empty queues to
        ``STATES/queues.pck``) before anything is signalled. Errors are logged
        per server and never abort the sweep -- a server that is already dead,
        wedged, or lacks a ``/shutdown`` route must not block the rest.

        Shared by CTRL-x teardown and the CTRL-r "R" full relaunch so both get
        the same ordering and the same queue-export guarantee.

        Orchestrators are addressed via ``pidd.orchServs`` (only those this
        launcher actually started) rather than the whole configured group, so an
        externally-managed orchestrator is never shut down from here. Visualizer
        and operator bokeh apps expose no ``/shutdown`` route and are left to be
        signalled by ``pidd.close()``.
        """
        for group in SHUTDOWN_POST_ORDER:
            if group not in pidd.servers:
                continue
            LAUNCH_LOGGER.info(f"Shutting down {group} group.")
            if group == "orchestrator":
                servers = list(pidd.orchServs)
            else:
                servers = list(pidd.servers[group])

            def post_one(server, group=group):
                try:
                    LAUNCH_LOGGER.info(f"Shutting down {server}.")
                    stop_server(group, server)
                except Exception:
                    LAUNCH_LOGGER.error(
                        f" ... got error shutting down {group}/{server}: ",
                        exc_info=True,
                    )

            # Concurrently within the group: each /shutdown blocks on that
            # server's own driver hooks, which no other server waits on.
            if servers:
                with ThreadPoolExecutor(max_workers=len(servers)) as pool:
                    list(pool.map(post_one, servers))

    # Serializes all pidd mutation across the keypress thread (CTRL-r/CTRL-x) and
    # the hot-reload daemon so their read-modify-write on pidd.d / the pickle /
    # pidd.procs can't interleave and drop, resurrect, or double-restart a server.
    pidd_lock = threading.Lock()

    # Set once, by whichever path tears the group down first, so a second
    # request (a repeated signal, or a signal arriving during a CTRL-x) is a
    # no-op instead of a second kill sweep over a half-dead group.
    teardown_started = threading.Event()

    def teardown_group():
        """Shut the whole group down: /shutdown sweep, then signal and reap.

        The single teardown path, shared by CTRL-x, SIGTERM/SIGINT and the
        non-interactive interrupt. Idempotent: only the first caller runs it.

        Returns:
            bool: True if this call performed the teardown.
        """
        if teardown_started.is_set():
            LAUNCH_LOGGER.info("Teardown already in progress; ignoring this request.")
            return False
        teardown_started.set()
        deliberate_stop.set()
        # The whole teardown holds pidd_lock, /shutdown sweep included, so it and
        # a restart (CTRL-r, hot-reload, relaunch_all) are mutually exclusive. A
        # restart already holding the lock either sees teardown_started and does
        # not relaunch, or finishes first -- and then its fresh server gets the
        # sweep's /shutdown like every other. Setting the event before taking the
        # lock is what lets the in-flight restart see it.
        with pidd_lock:
            # Orchestrators first (they detach subscribers and export non-empty
            # queues), then action servers. Visualizer/operator bokeh apps have
            # no /shutdown route, so pidd.close() signals those.
            try:
                graceful_shutdown_all()
                pidd.close()
            finally:
                # last: the shutdown sweep's records are in by now
                if collector is not None:
                    collector.stop()
        return True

    # Servers restarted (CTRL-r or hot-reload) since the launch record was
    # written. Once all of them have restarted, the record is rewritten so the
    # /versions drift check compares against the code the group now runs.
    restarted_since_record: set = set()
    launch_record_lock = threading.Lock()

    def _write_launch_record(why: str) -> None:
        try:
            from helao.helpers.version_info import write_launch_record

            with launch_record_lock:
                ok = write_launch_record(str(helaodirs.states_root), confPrefix)
            if ok is None:
                LAUNCH_LOGGER.warning("could not rewrite the launch record")
            else:
                LAUNCH_LOGGER.info(f"Launch record rewritten: {why}.")
        except Exception:
            LAUNCH_LOGGER.warning("could not rewrite the launch record", exc_info=True)

    def rewrite_launch_record(why: str) -> None:
        """Rewrite the record on a daemon thread: its git calls (up to 10 s each)
        must not run under pidd_lock, where they would delay a CTRL-x teardown."""
        if extraopt in ("liveonly", "gpvis"):
            return  # these launchers never own the record (see launcher())
        try:
            threading.Thread(
                target=_write_launch_record, args=(why,), daemon=True
            ).start()
        except Exception:
            LAUNCH_LOGGER.warning("could not rewrite the launch record", exc_info=True)

    def restart_server(groupname, servername, restore=False):
        """Gracefully stop, kill, and relaunch a single server, re-registering
        action servers with every orchestrator afterward.

        Shared by the CTRL-r hotkey and the hot-reload watcher so both drive
        exactly one restart code path. Reuses ``pidd.kill_server`` (graceful ->
        SIGKILL + reap) and records the new ``Popen`` handle in ``pidd.procs``
        for later reaping. Holds ``pidd_lock`` for the whole sequence so it
        cannot race the keypress thread's pidd mutations, and refuses through
        :func:`guarded_restart` once a group teardown has started.

        Args:
            groupname (str): Server group (action/orchestrator/visualizer/operator).
            servername (str): Server key to restart.
            restore (bool): When True and the server is an orchestrator, pass
                ``--restore`` so it imports its saved queues on startup.

        Returns:
            bool: True if the server was relaunched without error.
        """
        # From here on a child exiting is intended, so the launch supervisor
        # must stop calling it a failed start.
        deliberate_stop.set()
        with pidd_lock:
            try:
                codeKey = [
                    k
                    for k in pidd.servers[groupname][servername].keys()
                    if k in pidd.codeKeys
                ][0]
                S: dict = {}

                def stop_old():
                    S.update(stop_server(groupname, servername))
                    LAUNCH_LOGGER.info(f"{servername} successful shutdown() event.")
                    pidd.kill_server(servername)
                    LAUNCH_LOGGER.info(f"Successfully closed {servername} process.")

                def start_new():
                    cmd = [
                        "python",
                        "-u",
                        f"{codeKey}_launcher.py",
                        confArg,
                        servername,
                    ]
                    if restore and groupname == "orchestrator":
                        cmd.append("--restore")
                    CONSOLE.unregister(servername)
                    p = subprocess.Popen(
                        cmd,
                        cwd=helao_repo_root,
                        env=CONSOLE.child_env(),
                        **CONSOLE.spawn_kwargs(),
                    )
                    CONSOLE.register(servername, p)
                    pidd.store_pid(servername, S["host"], S["port"], p.pid)
                    pidd.procs[servername] = p
                    if groupname == "action":
                        # The restarted server was just Popen'd; wait for it to
                        # bind its port before re-subscribing, otherwise the
                        # /attach_client POST below hits a dead socket
                        # (ConnectionError) and re-subscription silently fails.
                        if not wait_for_server_ready(S["host"], S["port"]):
                            LAUNCH_LOGGER.warning(
                                f"Restarted {servername} not responding after wait; "
                                f"attempting re-subscription anyway."
                            )
                        for orchserv in pidd.orchServs:
                            OS = pidd.servers["orchestrator"][orchserv]
                            LAUNCH_LOGGER.info(
                                f"Re-subscribing {orchserv} to restarted {servername}."
                            )
                            # A restarted action server comes up with an empty
                            # subscriber list, so the orchestrator must re-subscribe
                            # to it. Mirror Orch.subscribe_all: call the ACTION
                            # server's /attach_client with the orchestrator as the
                            # client, so the action server pushes its status to the
                            # orch's /update_status. (Calling the ORCH's
                            # /attach_client with the action server as the client is
                            # backwards -- it makes the orch POST to
                            # <action>/update_status, which 404s and spams the log.)
                            requests.post(
                                http_url(S["host"], S["port"], "/attach_client"),
                                params={
                                    "client_servkey": orchserv,
                                    "client_host": OS["host"],
                                    "client_port": OS["port"],
                                },
                                timeout=10,
                                **requests_kwargs(),
                            )
                    # Bookkeeping only: the server is already relaunched, so a
                    # failure here must not make restart_server report a failed
                    # restart (hot-reload would then restart it again).
                    try:
                        if group_restart_complete(
                            restarted_since_record,
                            servername,
                            [k for k, *_ in pidd.list_active()],
                        ):
                            rewrite_launch_record("every server has restarted")
                    except Exception:
                        LAUNCH_LOGGER.warning(
                            "launch record bookkeeping failed", exc_info=True
                        )

                return guarded_restart(
                    teardown_started, servername, stop_old, start_new
                )
            except Exception:
                LAUNCH_LOGGER.error(
                    f" ... got error restarting {groupname}/{servername}: ",
                    exc_info=True,
                )
                return False

    def relaunch_all():
        """Shut down every server, then relaunch the whole group cold-start style.

        The CTRL-r "R" option. Sequence:

        1. POST /shutdown to every server via :func:`graceful_shutdown_all`, so
           drivers disconnect cleanly and orchestrators export any non-empty
           queues to ``STATES/queues.pck``.
        2. ``pidd.close()`` to signal/reap whatever is left, in ``KILL_ORDER``.
        3. Recreate the pid pickle, which ``close()`` deletes after a clean
           teardown. Mirrors what ``Pidd.__init__`` does for an absent file;
           without it every subsequent ``list_active()`` raises
           ``FileNotFoundError``.
        4. Verify nothing survived. A survivor still holds its host:port, so
           relaunching would log "already in use" and silently leave that server
           down; abort instead and leave the group torn down for the operator to
           inspect.
        5. ``launch_server_groups`` to bring everything back up in
           ``LAUNCH_ORDER`` -- the same function the cold start uses.

        Orchestrators are relaunched with whatever ``restore`` setting this
        session was launched with, NOT unconditionally: a cold start only imports
        queues when the operator opted in via ``--restore`` or
        ``restore_queues_on_startup``, and "relaunch like a cold start" has to
        mean that too. Forcing it on turned out to break production -- it opts the
        orchestrator into importing ``STATES/queues.pck`` even when the config
        never asked for it, and a pickle left by an older release raises
        ``AttributeError`` inside the FastAPI startup event, so the orchestrator
        exits instead of coming up. Step 1 still exports the queues either way,
        so nothing is lost; they can be imported deliberately.

        Holds ``pidd_lock`` throughout so the hot-reload watcher cannot restart a
        server into the middle of the teardown.

        Returns:
            bool: True if every server was torn down and the relaunch ran.
        """
        # As in restart_server: every exit from here on is one we asked for.
        deliberate_stop.set()
        with pidd_lock:
            LAUNCH_LOGGER.info("Full relaunch: shutting down all servers.")
            try:
                graceful_shutdown_all()
                pidd.close()
                # close() removes the pid pickle once everything is down; recreate
                # it from the (now empty) in-memory dict so the reads below and the
                # relaunch's store_pid calls have a file to work with.
                pidd.write_global()
            except Exception:
                LAUNCH_LOGGER.error(
                    " ... got error during full-relaunch shutdown: ", exc_info=True
                )
                return False

            survivors = pidd.list_active()
            if survivors:
                LAUNCH_LOGGER.error(
                    f"Full relaunch aborted: {[k for k, _, _, _ in survivors]} "
                    f"survived shutdown and still hold their ports. Nothing was "
                    f"relaunched; resolve those processes then use CTRL-r again."
                )
                return False

            if teardown_started.is_set():
                # A signal arrived during the relaunch; teardown_group is waiting
                # on pidd_lock. Bringing the group back up only for it to be
                # killed would re-initialize every driver for nothing.
                LAUNCH_LOGGER.info("Full relaunch skipped: group teardown in progress.")
                return False

            LAUNCH_LOGGER.info(
                f"All servers down. Relaunching in cold-start order: "
                f"{'/'.join(LAUNCH_ORDER)}."
            )
            try:
                launch_server_groups(
                    pidd=pidd,
                    confArg=confArg,
                    confDict=config,
                    helao_repo_root=helao_repo_root,
                    extraopt=extraopt,
                    restore=restore,
                )
            except Exception:
                LAUNCH_LOGGER.error(
                    " ... got error during full relaunch: ", exc_info=True
                )
                return False
            LAUNCH_LOGGER.info("Full relaunch complete.")
            restarted_since_record.clear()
            rewrite_launch_record("full relaunch")
            return True

    # Runtime on/off switch for the hot-reload watcher, flipped by the CTRL-t
    # hotkey (see thread_waitforkey). The watcher thread always runs but only
    # detects commits / restarts servers while this is set; when cleared it
    # idles without advancing the tracked HEADs, so commits that land while
    # paused are applied on resume.
    hotreload_enabled = threading.Event()

    def thread_hotreload(poll_seconds):
        """Poll watched git repos; hot-reload idle servers whose loaded code changed.

        On each poll: detect new commits (git pull) in the parent repo and any
        nested deployment repos, diff the changed files, and intersect them with
        each running server's loaded-module set (live /loaded_modules for fast
        servers, startup snapshot for bokeh). Affected servers are queued and
        restarted once idle (busy ones are deferred to a later poll, never
        forced). Reuses restart_server (Phase-1 kill+reap+re-register).
        """
        repos = discover_git_repos(helao_repo_root)
        if not repos:
            LAUNCH_LOGGER.warning(
                "Hot-reload: no git repos found to watch; watcher exiting."
            )
            return
        root = config.get("root", None)
        # Seed only repos whose HEAD is currently readable; a repo that fails to
        # read here stays unseeded and is picked up (as a seed, not a diff) on a
        # later poll, so its first observed commit is never silently dropped.
        heads = {}
        for r in repos:
            h = git_head(r)
            if h is not None:
                heads[r] = h
        LAUNCH_LOGGER.info(
            f"Hot-reload watching {len(repos)} repo(s) every {poll_seconds}s: {repos}"
        )
        pending = set()  # (group, name) affected but not yet restarted

        def poll_once():
            nonlocal pending
            if not hotreload_enabled.is_set():
                # Paused via CTRL-t: do not poll git or advance HEADs, so any
                # commits during the pause are picked up once re-enabled.
                return
            changed = set()
            for r in repos:
                cur = git_head(r)
                if cur is None:
                    continue
                if r not in heads:
                    # first successful read for this repo: seed, don't diff
                    heads[r] = cur
                    continue
                if cur == heads[r]:
                    continue
                LAUNCH_LOGGER.info(
                    f"Hot-reload: new commit in {r}: {heads[r]} -> {cur}"
                )
                changed.update(git_changed_files(r, heads[r], cur))
                heads[r] = cur
            if changed:
                active_names = [k for k, *_ in pidd.list_active()]
                mapped_any = False
                for group, gd in pidd.servers.items():
                    for name, entry in gd.items():
                        if name not in active_names:
                            continue
                        hits = changed & server_loaded_files(entry, name, root)
                        if hits:
                            mapped_any = True
                            LAUNCH_LOGGER.info(
                                f"Hot-reload: {group}/{name} affected by "
                                f"{len(hits)} changed file(s): {sorted(hits)}"
                            )
                            pending.add((group, name))
                if not mapped_any:
                    LAUNCH_LOGGER.info(
                        f"Hot-reload: {len(changed)} changed file(s) map to no "
                        f"running server; nothing to reload."
                    )
                if len(pending) > 3:
                    LAUNCH_LOGGER.warning(
                        f"Hot-reload: {len(pending)} servers queued for restart "
                        f"(likely a core/helpers change); restarts are gated on "
                        f"idle and applied one at a time."
                    )
            if pending:
                still_pending = set()
                for group, name in pending:
                    if teardown_started.is_set():
                        return  # the group is going down; restart nothing
                    entry = pidd.servers.get(group, {}).get(name)
                    if entry is None:
                        continue  # server no longer known; drop
                    if server_is_idle(group, entry, tls="tls" in config):
                        LAUNCH_LOGGER.info(
                            f"Hot-reload: restarting idle {group}/{name}."
                        )
                        if not restart_server(
                            group, name, restore=(group == "orchestrator")
                        ):
                            if teardown_started.is_set():
                                return  # refused by guarded_restart, not failed
                            # relaunch failed (server may now be down); keep it
                            # queued so a later poll retries rather than leaving
                            # it dead silently.
                            LAUNCH_LOGGER.error(
                                f"Hot-reload: restart of {group}/{name} failed; "
                                f"will retry next poll."
                            )
                            still_pending.add((group, name))
                    else:
                        LAUNCH_LOGGER.info(
                            f"Hot-reload: {group}/{name} busy; deferring restart."
                        )
                        still_pending.add((group, name))
                pending = still_pending

        # Stops as soon as a group teardown begins (CTRL-x, a signal, or the
        # non-interactive interrupt), instead of polling, and possibly
        # restarting servers, while the group is being shut down.
        watch_until(teardown_started, poll_seconds, poll_once)
        LAUNCH_LOGGER.info("Hot-reload: group teardown started; watcher stopped.")

    def thread_waitforkey():
        """
        Monitors for specific keypress events and performs corresponding actions.

        This function waits for specific keypresses and performs actions based on the key pressed:
        - CTRL-r: Prompts the user to restart a running server.
        - CTRL-x: Terminates the orchestration group and shuts down servers in a specified order.
        - Other keys: Disconnects the action monitor.

        The function continuously waits for keypresses and handles them accordingly until a termination key is pressed.

        Keypress Actions:
        - CTRL-r: Lists currently running servers and prompts the user to select a server to restart.
            - Restarts the selected server and re-registers it with orchestrators if necessary.
            - Entering capital "R" instead shuts every server down and relaunches
              the whole group in cold-start order (see ``relaunch_all``).
        - CTRL-x: Terminates the orchestration group and shuts down servers in the specified order.
        - Other keys: Disconnects the action monitor and provides instructions to reconnect.

        Exceptions:
        - Handles and logs exceptions that occur during server restart and shutdown processes.

        Note:
        - The function uses `print_message` to log messages and `wait_key` to capture keypresses.
        - The function interacts with the `pidd` object to manage server processes and orchestrators.
        """
        if not stdin_is_interactive():
            # A scripted launch previously died here with `termios.error:
            # Inappropriate ioctl for device` from inside this thread, taking
            # the launcher with it and leaving a half-torn-down group: servers
            # launched detached survived, while any server holding a
            # parent-death signal (the Reflex UI) went with it.
            #
            # Block instead of returning. The group then behaves as one unit
            # under a script or a service manager, exactly as it does
            # interactively, and SIGINT/SIGTERM tears it down.
            LAUNCH_LOGGER.info(
                "stdin is not a terminal, so the CTRL-r/x/t/d hotkeys are "
                "unavailable. The group is running and this launcher will stay "
                f"up to hold it; PIDs are in {pidd.pidFilePath}. "
                "Stop it with SIGINT/SIGTERM."
            )
            try:
                threading.Event().wait()
            except KeyboardInterrupt:
                LAUNCH_LOGGER.info("Interrupted, terminating orchestration group.")
                teardown_group()
                CONSOLE.drain()
            return
        result = None
        while result not in ["\x18", "\x04"]:
            if result == "\x12":
                LAUNCH_LOGGER.info("Detected CTRL-r, checking restart options.")
                slist = [
                    (gk, sk) for gk, gd in pidd.servers.items() for sk in gd.keys()
                ]
                opts = range(len(slist))
                while True:
                    # Only the prompt is isolated. The restart itself runs with
                    # output visible -- that is exactly when you want to watch
                    # the servers come back up.
                    # Before isolating, so its warning is not gated off screen.
                    _check_console_input_mode()
                    with CONSOLE.isolated():
                        print("Currently running server type/name:")
                        for i, (gk, sk) in enumerate(slist):
                            print(f"{i}: {gk}/{sk}")
                        print("R: shut down ALL servers and relaunch the whole group")
                        if len(slist) > 1:
                            optionstr = f"{min(opts)}-{max(opts)}"
                        else:
                            optionstr = "0"
                        sind = read_menu_line(
                            f"Enter server num to restart, R to relaunch all, "
                            f"or blank to cancel [{optionstr}/R]: "
                        )
                    if sind in [str(o) for o in opts]:
                        sg, sn = slist[int(sind)]
                        LAUNCH_LOGGER.info(f"Got option {sind}. Restarting {sg}/{sn}.")
                        restart_server(sg, sn)
                        break
                    # Capital-R only: a lowercase 'r' is far more likely to be a
                    # stray keypress than a deliberate request to bounce every
                    # server on a running instrument.
                    elif sind == "R":
                        LAUNCH_LOGGER.info(
                            "Got option R. Shutting down all servers and relaunching."
                        )
                        relaunch_all()
                        break
                    elif sind == "":
                        LAUNCH_LOGGER.info("Cancelling restart.")
                        break
                    else:
                        LAUNCH_LOGGER.warning(f"'{sind}' is not a valid option.")
                result = None
            if result == "\x14":
                if hotreload_enabled.is_set():
                    hotreload_enabled.clear()
                    LAUNCH_LOGGER.info(
                        "Detected CTRL-t: hot-reload watcher PAUSED "
                        "(no servers will be restarted on git pull)."
                    )
                else:
                    hotreload_enabled.set()
                    LAUNCH_LOGGER.info(
                        "Detected CTRL-t: hot-reload watcher RESUMED "
                        "(idle servers restart on pulled code changes)."
                    )
                result = None
            hotkey_msg()
            result = wait_key()
        if result == "\x18":
            LAUNCH_LOGGER.info("Detected CTRL-x, terminating orchestration group.")
            teardown_group()
            CONSOLE.drain()
        else:
            # CTRL-d leaves every server running on purpose. Announce that
            # *before* this process exits: each child armed a kernel
            # parent-death signal, and the marker is what tells it this death is
            # expected. Without it, disconnecting the monitor would take the
            # whole group down (which is what already happened to the Reflex UI,
            # the only server that had a parent-death watchdog before).
            if write_detach_marker(marker_path):
                LAUNCH_LOGGER.info(f"Wrote detach marker {marker_path}.")
            else:
                LAUNCH_LOGGER.error(
                    f"Could not write the detach marker {marker_path}. Servers "
                    f"that armed a parent-death signal will shut down when this "
                    f"launcher exits."
                )
            # The marker is enough on Linux, where each child decides for itself.
            # On Windows the decision is the kernel's: the job object kills its
            # members when this process's handle closes, and a process cannot be
            # removed from a job, so the kill-on-close limit has to be dropped
            # instead. Without this the job would take the group down and the
            # marker would never be consulted.
            win_job.release_for_detach(win_job_handle, LAUNCH_LOGGER)
            LAUNCH_LOGGER.info(
                f"Disconnecting action monitor. Launch "
                f"'python launch.py {confArg} --reconnect' to reconnect."
            )
            # children spill to their own files until a --reconnect launcher
            # binds the endpoint again
            CONSOLE.drain()
            if collector is not None:
                collector.stop()

    x = threading.Thread(target=thread_waitforkey)
    x.start()

    # Phase-2 hot-reload: ON by default. Disable via the `--no-hot-reload` CLI
    # flag or `hot_reload.enabled: false` in the config. Precedence:
    # --no-hot-reload (force off) > --hot-reload (force on) > config
    # hot_reload.enabled (default True). Runs as a daemon thread so it dies with
    # the process.
    hot_reload_cfg = config.get("hot_reload", {}) or {}
    if "--no-hot-reload" in cli_flags:
        hot_reload_on = False
        reason = "--no-hot-reload flag"
    elif "--hot-reload" in cli_flags:
        hot_reload_on = True
        reason = "--hot-reload flag"
    else:
        hot_reload_on = bool(hot_reload_cfg.get("enabled", True))
        reason = f"config hot_reload.enabled={hot_reload_cfg.get('enabled', True)}"
    # The watcher thread always runs; whether it actually polls is governed by
    # the hotreload_enabled Event, which the CTRL-t hotkey toggles at runtime.
    # The resolved on/off state above only sets the initial position.
    poll_seconds = int(hot_reload_cfg.get("poll_seconds", 30))
    if poll_seconds < 1:
        LAUNCH_LOGGER.warning(
            f"hot_reload.poll_seconds={poll_seconds} is not positive; using 1."
        )
        poll_seconds = 1
    if hot_reload_on:
        hotreload_enabled.set()
        LAUNCH_LOGGER.info(
            f"Hot-reload ENABLED ({reason}, poll {poll_seconds}s). Idle servers "
            f"whose loaded code changes on git pull will be restarted. "
            f"Toggle at runtime with CTRL-t."
        )
    else:
        hotreload_enabled.clear()
        LAUNCH_LOGGER.info(
            f"Hot-reload disabled ({reason}). Toggle on at runtime with CTRL-t, "
            f"or set hot_reload.enabled: true / omit --no-hot-reload at launch."
        )
    hr = threading.Thread(target=thread_hotreload, args=(poll_seconds,), daemon=True)
    hr.start()
    start_repo_fetch(config, extraopt, helao_repo_root, LAUNCH_LOGGER)

    # ---- signal handling -------------------------------------------------
    # Without this, killing or crashing the monitor left every child orphaned
    # and holding its port: nothing ran the /shutdown sweep, so no driver
    # disconnected and no orchestrator exported its queues.
    #
    # The handlers only record the request; the teardown itself runs below, on
    # the main thread in ordinary context. That matters because the teardown
    # takes pidd_lock and makes blocking HTTP calls with a 30s timeout. Doing
    # that inside a handler would run it *while* another thread may hold
    # pidd_lock (the hotkey thread mid-CTRL-r, or the hot-reload watcher
    # mid-restart), stalling the handler for as long as that restart takes with
    # no way to observe or interrupt it. Recording a flag and letting the loop
    # act on it keeps the lock discipline identical to every other caller.
    shutdown_signal = {}
    stop_requested = threading.Event()

    def _request_shutdown(signum, frame):
        # Re-entrant by nature (a second CTRL-C, or SIGTERM after SIGINT), so it
        # must stay a plain idempotent store. teardown_group() is what actually
        # guarantees the sweep runs once.
        shutdown_signal.setdefault("signum", signum)
        stop_requested.set()

    for _sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(_sig, _request_shutdown)
        except (OSError, ValueError, AttributeError):
            # A platform without this signal, or a non-main thread. Not fatal:
            # the group still runs, it just loses the graceful path for that
            # signal.
            LAUNCH_LOGGER.warning(f"Could not install a handler for {_sig!r}.")

    # Hold the main thread here rather than returning and parking in the
    # interpreter's non-daemon-thread join. Same observable lifetime as before
    # -- the process lives until the keypress thread ends (CTRL-x or CTRL-d) --
    # but a signal now has a thread that can act on it.
    while x.is_alive():
        if stop_requested.wait(0.25):
            signame = signal.Signals(shutdown_signal.get("signum", 0)).name
            LAUNCH_LOGGER.info(f"Received {signame}; terminating orchestration group.")
            teardown_group()
            CONSOLE.drain()
            # The keypress thread is still blocked reading stdin and is not a
            # daemon, so returning would hang here forever. Everything is torn
            # down and reaped by now, so leave immediately and deliberately.
            os._exit(0)


if __name__ == "__main__":
    main()
