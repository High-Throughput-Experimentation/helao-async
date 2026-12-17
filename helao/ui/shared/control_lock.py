"""Control-lock rule and station probe. Framework-free: no Reflex, no Bokeh."""

import asyncio
import errno
import json
import os
import sys
import tempfile
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from helao.core.error import ErrorCodes
from helao.helpers import helao_logging as logging
from helao.helpers.dispatcher import async_private_dispatcher

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

_REFUSED = {errno.ECONNREFUSED, 10061}  # 10061 = Windows WSAECONNREFUSED


@dataclass(frozen=True)
class ServerState:
    key: str
    reachable: str  # "ok" | "refused" | "unknown"
    reason: str = ""
    active: tuple[str, ...] = ()  # action names
    orch_state: str | None = None


@dataclass(frozen=True)
class LockStatus:
    locked: bool
    line: str  # "" when free
    orch_busy: bool


def evaluate(states: list[ServerState], commanded: str | None) -> LockStatus:
    """Fail closed: unknown locks; refused locks only for the commanded server."""
    parts = []
    busy = [s.key for s in states if s.orch_state == "busy"]
    for key in busy:
        parts.append(f"orchestrator busy ({key})")
    for s in states:
        for name in s.active:
            parts.append(f"{s.key} running {name}")
    unknown = [f"{s.key}: {s.reason}" for s in states if s.reachable == "unknown"]
    if unknown:
        parts.append(f"cannot read station state ({', '.join(unknown)})")
    # A commanded server absent from the probe is treated as unreachable.
    if commanded and not any(
        s.key == commanded and s.reachable != "refused" for s in states
    ):
        parts.append(f"{commanded} not reachable")
    return LockStatus(bool(parts), "Locked: " + "; ".join(parts) if parts else "", bool(busy))


def _is_refused(e: BaseException) -> bool:
    return isinstance(e, ConnectionRefusedError) or (
        isinstance(e, OSError)
        and (e.errno in _REFUSED or getattr(e, "winerror", None) in _REFUSED)
    )


def _leaves(eg):
    for e in eg.exceptions:
        if isinstance(e, BaseExceptionGroup):
            yield from _leaves(e)
        else:
            yield e


async def _tcp_reachable(host: str, port: int, timeout: float) -> str:
    """"ok", "refused" or "unknown:<reason>". The dispatcher swallows transport
    errors, so refused is detected here."""
    try:
        # all_errors: a multi-address host raises an ExceptionGroup, not one OSError.
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, all_errors=True, happy_eyeballs_delay=0.25),
            timeout,
        )
    except BaseExceptionGroup as eg:
        if all(_is_refused(e) for e in _leaves(eg)):
            return "refused"
        return f"unknown:{type(eg).__name__}"
    except Exception as e:
        if _is_refused(e):
            return "refused"
        return f"unknown:{type(e).__name__}"
    writer.close()
    return "ok"


async def _probe_one(key: str, cfg: dict, timeout: float) -> ServerState:
    try:
        host, port = cfg["host"], cfg["port"]
        is_orch = cfg["group"] == "orchestrator"
        tcp = await _tcp_reachable(host, port, timeout)
        if tcp == "refused":
            return ServerState(key, "refused")
        if tcp != "ok":
            return ServerState(key, "unknown", reason=tcp.split(":", 1)[1])
        resp, err = await async_private_dispatcher(
            server_key=key,
            host=host,
            port=port,
            private_action="get_orch_state" if is_orch else "get_status",
            json_dict={},
            timeout=timeout,
            retries=1,
            quiet=True,
        )
        if resp is None or err != ErrorCodes.none:
            return ServerState(key, "unknown", reason=getattr(err, "name", str(err)))
        if is_orch:
            state = resp.get("orch_state") if isinstance(resp, dict) else None
            if not isinstance(state, str):
                return ServerState(key, "unknown", reason="no orch_state")
            return ServerState(key, "ok", orch_state=state)
        if not isinstance(resp, dict):
            return ServerState(key, "unknown", reason="bad reply")
        active = tuple(
            a["action_name"]
            for ep in resp["endpoints"].values()
            for a in ep["active_dict"].values()
        )
        return ServerState(key, "ok", active=active)
    except Exception as e:
        return ServerState(key, "unknown", reason=type(e).__name__)


async def _guarded(key: str, cfg: dict, timeout: float) -> ServerState:
    # The dispatcher's HTTP fallback bounds only the connect; a server that
    # accepts TCP then hangs would block forever.
    try:
        return await asyncio.wait_for(_probe_one(key, cfg, timeout), 3 * timeout)
    except Exception as e:
        return ServerState(key, "unknown", reason=type(e).__name__)


_LAST_STATE: dict[str, str] = {}


def _log_changes(states: list[ServerState]) -> None:
    """One WARNING per server per reachability change, so a 5 s poll cannot flood."""
    for s in states:
        prev = _LAST_STATE.get(s.key)
        _LAST_STATE[s.key] = s.reachable
        if prev != s.reachable and (prev is not None or s.reachable != "ok"):
            LOGGER.warning(f"control lock: {s.key} {prev or "start"} -> {s.reachable} {s.reason}".rstrip())


async def probe_station(world_cfg: dict, timeout: float = 3.0) -> list[ServerState]:
    servers = {
        k: v
        for k, v in world_cfg["servers"].items()
        if v.get("group") in ("action", "orchestrator")
    }
    states = list(
        await asyncio.gather(*(_guarded(k, v, timeout) for k, v in servers.items()))
    )
    _log_changes(states)
    return states


@dataclass(frozen=True)
class Holder:
    id: str  # "reflex:<client_token>" | "bokeh:<session_id>"
    side: str  # "station" | "remote"
    label: str


def session_path(world_cfg: dict) -> Path:
    """Both stacks load the same config, so both get the same file."""
    stem = Path(world_cfg.get("loaded_config_path") or "default").stem
    base = os.environ.get("HELAO_CONTROL_SESSION_DIR", tempfile.gettempdir())
    return Path(base) / "helao_control" / f"{stem}.json"


_REC = ("holder_id", "side", "label", "taken_at", "last_command_at")
_NOTICE_TTL_S = 24 * 3600.0


@contextmanager
def _os_lock(path: Path, timeout: float = 2.0):
    """Exclusive OS lock on a persistent file; the OS drops it if the process dies."""
    f = open(path, "a+b")
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"control session lock busy: {path}") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            if sys.platform == "win32":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    finally:
        f.close()


class SessionStore:
    """Cross-process control session in one JSON file (OS lock + atomic replace).

    Idle expiry and taken_at use wall-clock time (time.time) so processes agree.
    """

    def __init__(self, path: Path, now: Callable[[], float] = time.time, idle_s: float = 300.0):
        self.path = Path(path)
        self.now = now
        self.idle_s = idle_s
        self._lock = self.path.with_suffix(".lock")

    # -- file plumbing ------------------------------------------------------
    def _read(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError("not a mapping")
            return d
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            # Fail closed: an unreadable file is held by "unknown" until it is idle-old.
            try:
                m = self.path.stat().st_mtime
            except OSError:
                m = self.now()
            return {"holder_id": "unknown", "side": "unknown", "label": "unknown",
                    "taken_at": m, "last_command_at": m, "_corrupt": True}

    def _write(self, d: dict) -> None:
        d.pop("_corrupt", None)
        t = self.now()
        n = {k: v for k, v in d.get("notices", {}).items() if t - v["at"] <= _NOTICE_TTL_S}
        d["notices"] = n
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f)
            for i in range(20):  # Windows: target may be briefly open in a reader
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    if i == 19:
                        raise
                    time.sleep(0.05)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _locked(self, fn):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _os_lock(self._lock):
            return fn()

    def _note(self, d: dict, holder_id: str, reason: str) -> None:
        d.setdefault("notices", {})[holder_id] = {"reason": reason, "at": self.now()}

    def _clear(self, d: dict) -> None:
        for k in _REC:
            d.pop(k, None)
        d.pop("_corrupt", None)

    def _expire(self, d: dict) -> dict:
        """Drop an idle holder, leaving a notice. Caller holds the lock."""
        if d.get("holder_id") and self.now() - d.get("last_command_at", 0) > self.idle_s:
            self._note(d, d["holder_id"], "Released: idle for 5 minutes")
            self._clear(d)
            self._write(d)
        return d

    # -- API ----------------------------------------------------------------
    def current(self) -> dict | None:
        d = self._read()
        if not d.get("holder_id"):
            return None
        if self.now() - d.get("last_command_at", 0) > self.idle_s:
            d = self._locked(lambda: self._expire(self._read()))
        if not d.get("holder_id"):
            return None
        return {k: d.get(k) for k in _REC}

    def take(self, h: Holder) -> tuple[bool, str]:
        def go():
            d = self._expire(self._read())
            cur = d.get("holder_id")
            if cur and cur != h.id:
                if not (h.side == "station" and d.get("side") == "remote"):
                    hhmm = time.strftime("%H:%M", time.localtime(d.get("taken_at", 0)))
                    return False, f"Controlled by {d.get('label')} since {hhmm}"
                self._note(d, cur, "Control taken by the station console")
            d.get("notices", {}).pop(h.id, None)
            t = self.now()
            d.update(holder_id=h.id, side=h.side, label=h.label, taken_at=t, last_command_at=t)
            self._write(d)
            return True, ""

        return self._locked(go)

    def release(self, holder_id: str, reason: str = "") -> None:
        def go():
            d = self._read()
            if d.get("holder_id") != holder_id:
                return
            if reason:
                self._note(d, holder_id, reason)
            self._clear(d)
            self._write(d)

        self._locked(go)

    def touch(self, holder_id: str) -> bool:
        def go():
            d = self._expire(self._read())
            if d.get("holder_id") != holder_id or d.get("_corrupt"):
                return False
            d["last_command_at"] = self.now()
            self._write(d)
            return True

        return self._locked(go)

    def release_all(self, reason: str) -> None:
        def go():
            d = self._read()
            if d.get("holder_id"):
                self._note(d, d["holder_id"], reason)
                self._clear(d)
                self._write(d)

        self._locked(go)

    def note_stop(self, server_key: str, writer: str = "") -> None:
        """Bump the cross-process Stop counter for one server, tagged by writer.

        Entries are ``{writer: [count, last_ts]}``. Beyond _MAX_WRITERS the
        oldest fold into ``_pruned``, so the total never decreases.
        """

        def go():
            d = self._read()
            if d.get("_corrupt"):
                raise OSError("session file unreadable")
            w = d.setdefault("stops", {}).setdefault(server_key, {})
            n = w.get(writer, [0, 0])[0] + 1
            w[writer] = [n, self.now()]
            named = sorted((k for k in w if k != _PRUNED), key=lambda k: w[k][1])
            for k in named[: max(0, len(named) - _MAX_WRITERS)]:
                w[_PRUNED] = [w.get(_PRUNED, [0, 0])[0] + w.pop(k)[0], 0]
            self._write(d)

        self._locked(go)

    def stop_gen(self, server_key: str, exclude: str | None = None) -> int:
        """Stops by every writer except ``exclude``. Lock-free: the file is replaced atomically.

        Raises ValueError on an unreadable or malformed file; gate fails closed.
        """
        d = self._read()
        if d.get("_corrupt"):
            raise ValueError("session file unreadable")
        try:
            w = d.get("stops", {}).get(server_key, {})
            return sum(int(v[0]) for k, v in w.items() if k != exclude)
        except Exception:
            raise ValueError("malformed stops") from None

    def notice(self, holder_id: str) -> str:
        def go():
            d = self._expire(self._read())
            n = d.get("notices", {}).pop(holder_id, None)
            if n:
                self._write(d)
            return n["reason"] if n else ""

        return self._locked(go)


class ControlLocked(Exception):
    """A command was refused; ``str(exc)`` is the status line to show."""


@dataclass
class ControlContext:
    world_cfg: dict
    store: SessionStore
    holder: Holder


_STOP_GEN: dict[str, int] = {}
_STORE: SessionStore | None = None  # set by each stack's configure step
_STOP_WRITE_FAILED = False
_MAX_WRITERS = 8
_PRUNED = "_pruned"
_WRITER = ""


def _new_writer() -> None:
    """Tag this process's file stops; regenerated after fork so children differ."""
    global _WRITER
    _WRITER = f"{socket.gethostname()}-{uuid.uuid4().hex}"


_new_writer()
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_new_writer)


def register_store(store: SessionStore | None) -> None:
    global _STORE
    _STORE = store


def _write_stop(store: SessionStore, server_key: str) -> None:
    global _STOP_WRITE_FAILED
    try:
        store.note_stop(server_key, _WRITER)
        _STOP_WRITE_FAILED = False
    except Exception as e:  # never raise into Stop; log once
        if not _STOP_WRITE_FAILED:
            _STOP_WRITE_FAILED = True
            LOGGER.warning(f"could not record Stop in session file: {type(e).__name__}: {e}")


def note_stop(server_key: str) -> None:
    """Record a Stop press so commands still in their check are cancelled.

    The in-process counter is bumped synchronously. The shared-file counter is
    written from a daemon thread so Stop never waits on the file lock.
    """
    _STOP_GEN[server_key] = _STOP_GEN.get(server_key, 0) + 1
    if _STORE is not None:
        threading.Thread(target=_write_stop, args=(_STORE, server_key), daemon=True, name="stop-write").start()


def stop_gen(server_key: str, store: SessionStore | None = None) -> int:
    """In-process count plus other processes' file count (a store given or registered)."""
    store = store or _STORE
    return _STOP_GEN.get(server_key, 0) + (store.stop_gen(server_key, _WRITER) if store else 0)


async def check_command(ctx: ControlContext, server_key: str) -> None:
    """Raise ControlLocked unless ctx.holder may command server_key now. Fail closed."""
    try:
        cur = await asyncio.to_thread(ctx.store.current)
        if not cur or cur.get("holder_id") != ctx.holder.id:
            note = await asyncio.to_thread(ctx.store.notice, ctx.holder.id)
            raise ControlLocked(note or "Take control first")
        try:
            status = evaluate(await probe_station(ctx.world_cfg), server_key)
        except Exception:
            raise ControlLocked("Locked: cannot read station state") from None
        if status.orch_busy:
            await asyncio.to_thread(ctx.store.release_all, "Released: orchestrator started")
        if status.locked:
            raise ControlLocked(status.line)
        if not await asyncio.to_thread(ctx.store.touch, ctx.holder.id):
            note = await asyncio.to_thread(ctx.store.notice, ctx.holder.id)
            raise ControlLocked(note or "Take control first")
    except ControlLocked:
        raise
    except Exception:
        raise ControlLocked("Locked: cannot read control session") from None


async def gate(ctx: ControlContext, server_key: str) -> None:
    """check_command, then refuse if Stop was pressed (here or in another process) while it ran.

    The in-process counter is read synchronously on the loop, so a Stop landing
    while a thread read is pending is never missed. The file counter excludes
    this process's own writes, which the in-process counter already covers.
    """
    try:
        g, f = _STOP_GEN.get(server_key, 0), await asyncio.to_thread(ctx.store.stop_gen, server_key, _WRITER)
        await check_command(ctx, server_key)
        cancelled = (
            _STOP_GEN.get(server_key, 0) != g
            or await asyncio.to_thread(ctx.store.stop_gen, server_key, _WRITER) != f
        )
    except ControlLocked:
        raise
    except Exception:
        raise ControlLocked("Locked: cannot read control session") from None
    if cancelled:
        raise ControlLocked("Cancelled: Stop pressed")
