"""RPC-only micro-orchestrator client for in-process action dispatch.

Provides :class:`MicroOrch`, a lightweight substitute for the full
orchestrator service. It hosts a single :class:`RPCDispatcher` to receive
``update_status`` callbacks from action servers and maintains a cache of
:class:`RPCClient` instances for outbound action dispatch over ZeroMQ. No
FastAPI server, sequence/experiment queues, or operator UI are started.

Example:
    orch = MicroOrch(server_key="micro", host="127.0.0.1", port=9999,
                     world_cfg=world_cfg)
    await orch.start()
    try:
        action = await orch.run_action(action)              # -> HelaoAction
        experiment = await orch.run_experiment(my_exp_func) # -> HelaoExperiment
        sequence = await orch.run_sequence(                 # -> HelaoSequence
            my_seq_func, experiment_lib={"my_exp": my_exp_func})
        orch.zip_runs("artifacts.zip")                      # archive all of it
    finally:
        await orch.stop()

The ``port`` argument is the HTTP-style port peers advertise; the
dispatcher itself binds to ``derive_rpc_port(port)`` so action servers
can resolve the callback endpoint with the same offset rule used by
:class:`HelaoFastAPI`.
"""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import os
import socket
import time
import zipfile
from collections.abc import Callable
from copy import deepcopy
from typing import Any, Optional, Union
from uuid import UUID

import aiofiles
import psutil
import zmq

from helao.core.hooks import HookSet
from helao.core.hooks.config import find_orchestrator_entry, prefinish_config
from helao.core.hooks.loader import load_hook_set
from helao.core.hooks.prefinish import run_prefinish
from helao.core.models.action_start_condition import ActionStartCondition
from helao.core.models.group_snapshot import ERROR_STATUSES
from helao.core.models.experiment import ExperimentModel, ShortExperimentModel
from helao.core.models.hlostatus import HloStatus, is_terminal
from helao.core.models.plan import experiment_plan, plan_name, sequence_plan
from helao.core.models.run_dir import diag_root, run_root
from helao.core.models.server import ActionServerModel
from helao.core.rpc import RPCClient, RPCDispatcher, RPCError, derive_rpc_port
from helao.helpers import helao_logging as logging
from helao.helpers.artifact_hash import log_artifact_hashes
from helao.helpers.file_utils import replace_when_free, staging_path
from helao.helpers.global_exports import resolve_global_exports
from helao.helpers.meta_io import dumps_meta, meta_glob, resolve_meta_path
from helao.helpers.plan_io import write_plan_once
from helao.helpers.premodels import Action, Experiment, Sequence
from helao.helpers.reflex_urls import local_backend_url
from helao.helpers.server_keys import get_sync_server_cfg
from helao.helpers.time_utils import gen_uuid, set_time
from helao.helpers.yml_tools import yml_finisher

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER


def _resolve(name: str) -> set[str]:
    """Addresses ``name`` resolves to (blocking); empty when it does not."""
    try:
        return {str(info[4][0]).casefold() for info in socket.getaddrinfo(name, None)}
    except OSError:
        return set()


def _local_identity() -> set[str]:
    """This machine's casefolded names and addresses, interfaces included (blocking)."""
    names: set[str] = set()
    try:
        names = {socket.gethostname().casefold(), socket.getfqdn().casefold()}
    except OSError:
        pass
    local = set(names)
    for name in names:
        local |= _resolve(name)
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family in (socket.AF_INET, socket.AF_INET6):
                local.add(a.address.split("%")[0].casefold())
    return local


def _is_loopback(addr: str) -> bool:
    try:
        return ipaddress.ip_address(addr.split("%")[0]).is_loopback
    except ValueError:
        return addr == "localhost"


def _is_terminal(action_status: Optional[list[Any]]) -> bool:
    """Return ``True`` once an action's status list no longer marks it active.

    Args:
        action_status: The ``action_status`` field from an action dump, as a
            list of status values or names.

    Returns:
        ``True`` if the list is non-empty and contains neither
        ``HloStatus.active`` nor the string ``"active"``.
    """
    if not action_status:
        return False
    return HloStatus.active not in action_status and "active" not in action_status


#: Undrained events kept at most; the feed drains every 100 ms.
EVENTS_MAX = 500


def _finish_status(statuses) -> str:
    """The status a finish event reports: an error status wins, else ``finished``."""
    names = {str(getattr(s, "value", s)) for s in statuses or []}
    errors = sorted(names & ERROR_STATUSES)
    return errors[0] if errors else "finished"


class RunnerStopped(BaseException):
    """Raised by :meth:`MicroOrch.dispatch_action` after :meth:`MicroOrch.request_stop`.

    A ``BaseException`` on purpose: a runner's own ``except Exception`` retry
    loop must not swallow a stop and dispatch again.
    """


# (server_name, action_name, nonblocking) — what start-condition checks need.
_PendingMeta = tuple[str, str, bool]


class MicroOrch:
    """Lightweight orchestrator that drives action servers over RPC only.

    Holds one :class:`RPCDispatcher` (to receive ``update_status``
    callbacks) and lazily creates one :class:`RPCClient` per target action
    server. Dispatched actions are tracked by UUID; a per-action future
    is resolved when an incoming status update shows the action has left
    the ``active`` state.

    Attributes:
        server_key: Logical name advertised to peers when subscribing.
        host: Hostname/IP advertised to peers.
        port: HTTP-style port advertised to peers; the dispatcher binds
            to ``derive_rpc_port(port)``.
        world_cfg: Mapping describing peer servers (must contain a
            ``servers`` key keyed by server name).
        default_timeout: Default RPC timeout in seconds.
        dispatcher: Server-side RPC dispatcher receiving status updates.
    """

    def __init__(
        self,
        server_key: str,
        host: str,
        port: int,
        world_cfg: Optional[dict] = None,
        default_timeout: float = 5.0,
        finished_timeout: float = 60.0,
        poll_interval: float = 0.5,
        loader_factory: Optional[Callable[[str], Any]] = None,
        prefinish_experiment_hooks: Optional[dict] = None,
        prefinish_sequence_hooks: Optional[dict] = None,
        group_urls: Optional[list[str]] = None,
    ) -> None:
        """Initialize the micro-orchestrator and register the status handler.

        Args:
            server_key: Logical key used when subscribing to action servers.
            host: Host the dispatcher will bind to. Forced to 127.0.0.1 when
                ``world_cfg`` has a ``tls`` block (plaintext loopback RPC).
            port: HTTP-style logical port; the actual bind port is
                ``derive_rpc_port(port)``.
            world_cfg: Optional world configuration providing peer server
                host/port information under the ``servers`` key.
            default_timeout: Default RPC timeout in seconds.
            prefinish_experiment_hooks: Override the world config's
                orchestrator entry for experiment/sequence pre-finish hooks;
                same shape as the config key.
            prefinish_sequence_hooks: Override the world config's
                orchestrator entry for experiment/sequence pre-finish hooks;
                same shape as the config key.
            group_urls: Reflex backend URLs to push /group frames to;
                ``None`` derives them from ``world_cfg`` reflex entries,
                ``[]`` disables the feed.
        """
        self.server_key = server_key
        # TLS mode: a runner has no HTTPS server to enroll CURVE keys through,
        # so its RPC stays plaintext and bound to loopback (TLS phase 3). The
        # host is also what attach_client and the /group feed advertise.
        self.host = "127.0.0.1" if "tls" in (world_cfg or {}) else host
        # Logical (HTTP-style) port advertised to peers.  Action servers
        # call ``derive_rpc_port(port)`` to reach the dispatcher.
        self.port = port
        self.world_cfg = world_cfg or {}
        self.default_timeout = default_timeout

        self.dispatcher = RPCDispatcher(server_key)
        self.dispatcher.register("update_status", self._on_update_status)

        self._clients: dict[str, RPCClient] = {}
        self._pending: dict[UUID, asyncio.Future] = {}
        # Mirrors _pending; populated/cleared in lockstep with it so
        # start-condition checks can introspect what's in flight.
        self._pending_meta: dict[UUID, _PendingMeta] = {}
        self._latest: dict[UUID, dict] = {}
        self._subscribed: set = set()
        # every server an attach was tried on: a call that timed out here may
        # still have registered us there, so stop() detaches all of these
        self._attach_tried: set = set()
        #: This machine's names and addresses, resolved once (in a thread).
        self._local_identity: Optional[set[str]] = None
        self._local_hosts: dict[str, bool] = {}
        # Single condition variable: anyone waiting on a start condition
        # gets a notify_all() whenever an action terminates.
        self._cond = asyncio.Condition()

        # Mirrors Orch.global_params: experiment functions can read these
        # in via ``from_global_act_params`` and write them out via
        # ``to_global_params`` on their actions.
        self.global_params: dict[str, Any] = {}
        self.last_action_uuid: Optional[UUID] = None

        # Artifact read-back configuration.
        self.finished_timeout = finished_timeout
        self.poll_interval = poll_interval
        # Default to the local-filesystem loader; importing lazily avoids a
        # hard pandas import at module load for callers that never read back.
        if loader_factory is None:
            from helao.core.drivers.data.loaders.localfs import LocalLoader

            loader_factory = LocalLoader
        self.loader_factory = loader_factory
        # Run tracking (Task 4 populates this).
        self.runs: list[dict] = []

        # Experiment/sequence pre-finish hooks (finish-hooks spec §7.3): from
        # the world config's orchestrator entry, or the constructor override of
        # the same name. Resolved and validated in start(); empty until then.
        self._prefinish_overrides = {
            "prefinish_experiment_hooks": prefinish_experiment_hooks,
            "prefinish_sequence_hooks": prefinish_sequence_hooks,
        }
        self.experiment_hooks: HookSet = HookSet.empty()
        self.sequence_hooks: HookSet = HookSet.empty()

        # /group runner feed (spec 2026-11-16-microorch-group-feed).
        self.instance = str(gen_uuid())
        self.group_urls = group_urls
        self.active_sequence: Optional[Sequence] = None
        self.last_sequence: Optional[Sequence] = None
        self.active_experiment: Optional[Experiment] = None
        self.last_experiment: Optional[Experiment] = None
        self.finished_experiments: list[Experiment] = []
        self.queued_experiments: list = []
        self.planned_actions: list[Action] = []
        self.server_estop: dict[str, bool] = {}
        self.finish_errors: dict[str, str] = {}
        self.stop_requested = False
        self._stop_event = asyncio.Event()
        # ponytail: unbounded per action; a runner is short-lived. Prune by age if one runs for days.
        self.t_dispatch: dict[UUID, float] = {}
        self.t_finish: dict[UUID, float] = {}
        self._events: list[dict] = []
        self._feed = None
        self._feed_task: Optional[asyncio.Task] = None
        self.dispatcher.register("get_object", self.get_object)

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Validate and load the pre-finish hooks, then bind the RPC dispatcher.

        Hooks first: a bad hook config must fail here, before any port is
        bound, and never degrade to "no hooks" (spec §3.3).
        """
        self.experiment_hooks = self._load_prefinish(
            "prefinish_experiment_hooks", "experiment"
        )
        self.sequence_hooks = self._load_prefinish(
            "prefinish_sequence_hooks", "sequence"
        )
        await self.dispatcher.serve(self.host, derive_rpc_port(self.port))
        urls = await self._feed_targets() if self._feed_task is None else []
        if urls and self._feed_task is None:
            from helao.core.runners.runner_feed import RunnerGraphFeed

            self._feed = RunnerGraphFeed(self, urls)
            self._feed_task = asyncio.create_task(self._feed.run())

    def _load_prefinish(self, key: str, level: str) -> HookSet:
        override = self._prefinish_overrides[key]
        source = (
            {key: override}
            if override is not None
            else find_orchestrator_entry(self.world_cfg)
        )
        return load_hook_set(
            prefinish_config(source, key, self.server_key),
            phase="prefinish",
            level=level,
        )

    async def stop(self) -> None:
        """Detach from every server, then close the dispatcher and RPC clients.

        Detaching matters: a server keeps pushing status to a subscriber it was
        never told left, and its push loop is serial, so one dead subscriber
        (5 retries x 30 s) holds every later runner's status behind it.
        Each detach is bounded by ``default_timeout``. Errors raised while
        detaching or closing individual clients are logged and suppressed so
        all of them get a chance.
        """
        if self._feed_task is not None:
            self._feed_task.cancel()
            try:
                await self._feed_task
            except asyncio.CancelledError:
                pass
            self._feed_task = None
        if self._feed is not None:
            await self._feed.close()
            self._feed = None
        for server_name in list(self._attach_tried):
            try:
                await self.detach_from(server_name)
            except Exception:
                LOGGER.exception(f"detach_client from {server_name!r} failed")
        await self.dispatcher.close()
        clients = list(self._clients.values())
        self._clients.clear()
        self._subscribed.clear()
        self._attach_tried.clear()
        for client in clients:
            try:
                await client.close()
            except Exception:
                LOGGER.exception("error closing MicroOrch RPCClient")

    async def __aenter__(self) -> "MicroOrch":
        """Enter the async context manager and call :meth:`start`."""
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        """Exit the async context manager and call :meth:`stop`."""
        await self.stop()

    # ------------------------------------------------------------------
    # client & subscription management
    # ------------------------------------------------------------------

    def _client_for(self, server_name: str) -> RPCClient:
        """Return a cached :class:`RPCClient` for ``server_name``, creating one if needed.

        Args:
            server_name: Key into ``world_cfg['servers']``.

        Returns:
            The cached or newly created RPC client.

        Raises:
            KeyError: If ``server_name`` is not present in ``world_cfg``.
        """
        client = self._clients.get(server_name)
        if client is not None:
            return client
        srv = self.world_cfg.get("servers", {}).get(server_name)
        if srv is None:
            raise KeyError(f"server {server_name!r} not in world_cfg['servers']")
        client = RPCClient(
            srv["host"],
            derive_rpc_port(srv["port"]),
            default_timeout=self.default_timeout,
        )
        self._clients[server_name] = client
        return client

    async def _is_local_host(self, host: str) -> bool:
        """True when ``host`` is loopback or names/resolves to this machine.

        Lookups run in a thread. Casefolded; a host that does not resolve is
        non-local.
        """
        key = host.casefold()
        if key in self._local_hosts:
            return self._local_hosts[key]
        if self._local_identity is None:
            self._local_identity = await asyncio.to_thread(_local_identity)
        local = self._local_identity
        if _is_loopback(key) or key in local:
            result = True
        else:
            addrs = await asyncio.to_thread(_resolve, key)
            result = any(_is_loopback(a) or a in local for a in addrs)
        self._local_hosts[key] = result
        return result

    async def _tls_remote(self, server_name: str) -> bool:
        """True when TLS is on and ``server_name`` is on another host.

        A runner advertises 127.0.0.1 under TLS, so a remote server would
        push its status to its own loopback.
        """
        return "tls" in self.world_cfg and not await self._is_local_host(
            self._client_for(server_name).host
        )

    async def attach_to(self, server_name: str) -> bool:
        """Subscribe to ``server_name``'s status updates.

        Calls the remote ``attach_client`` endpoint, recording the
        subscription on success.

        Args:
            server_name: Target action server name.

        Returns:
            ``True`` if already subscribed or the subscription succeeded;
            ``False`` if the remote call failed. Under TLS a failed CURVE
            enrollment with the server also returns ``False``, and the
            failure is cached, so runner dispatch to that server is blocked
            for ``ENROLL_RETRY_S`` seconds. Under TLS a server on another
            host is refused with ``False`` and a warning, without an
            ``attach_client`` call (a runner advertises 127.0.0.1 there).
        """
        if server_name in self._subscribed:
            return True
        client = self._client_for(server_name)
        if await self._tls_remote(server_name):
            LOGGER.warning(
                f"TLS: runner cannot subscribe to {server_name!r} on "
                f"{client.host}: runners work only with same-host servers"
            )
            return False
        self._attach_tried.add(server_name)
        try:
            await client.call(
                "attach_client",
                timeout=self.default_timeout,
                client_servkey=self.server_key,
                client_host=self.host,
                client_port=self.port,
            )
        except (RPCError, asyncio.TimeoutError, zmq.ZMQError, OSError):
            LOGGER.exception(f"attach_client to {server_name!r} failed")
            return False
        self._subscribed.add(server_name)
        return True

    async def detach_from(self, server_name: str) -> None:
        """Unsubscribe from ``server_name`` via its ``detach_client`` endpoint.

        The local subscription record is cleared whether or not the remote
        call succeeds.

        Args:
            server_name: Target action server name.
        """
        if server_name not in self._attach_tried:
            return
        client = self._client_for(server_name)
        try:
            await client.call(
                "detach_client",
                timeout=self.default_timeout,
                client_servkey=self.server_key,
                client_host=self.host,
                client_port=self.port,
            )
        finally:
            self._subscribed.discard(server_name)
            self._attach_tried.discard(server_name)

    # ------------------------------------------------------------------
    # update_status handler (registered on the dispatcher)
    # ------------------------------------------------------------------

    async def _on_update_status(
        self,
        actionservermodel: ActionServerModel,
        regular_task: str = "false",
    ) -> bool:
        """Handle an incoming ``update_status`` RPC from an action server.

        Refreshes the per-UUID cache with the latest action dumps and, for
        any UUID that has moved out of the active dict, resolves the
        corresponding pending future.

        Args:
            actionservermodel: Snapshot of the remote action server state.
            regular_task: Marker passed by the action server indicating
                whether the update came from a regular polling task.

        Returns:
            ``True`` once processing completes; ``False`` if no model was
            supplied.
        """
        if actionservermodel is None:
            return False
        async with self._cond:
            server = actionservermodel.action_server.server_name
            if server:
                self.server_estop[server] = bool(actionservermodel.estop)
            for endpoint in actionservermodel.endpoints.values():
                for uuid, act in endpoint.active_dict.items():
                    self._latest[uuid] = act.as_dict()
                for status_dict in endpoint.nonactive_dict.values():
                    for uuid, act in status_dict.items():
                        dump = act.as_dict()
                        self._latest[uuid] = dump
                        self._retire_locked(uuid, dump)
            self._cond.notify_all()
        return True

    def _retire_locked(self, action_uuid: UUID, dump: dict) -> None:
        """Mark an action as terminal: resolve its future and drop pending meta.

        Caller must already hold ``self._cond``'s lock.
        """
        meta = self._pending_meta.pop(action_uuid, None)
        if meta is not None:
            # first retirement only: update_status re-reports finished actions
            status = _finish_status(dump.get("action_status"))
            self.finish_errors[meta[0]] = status
            self._emit("finish", meta[0], meta[1], action_uuid, status)
        fut = self._pending.pop(action_uuid, None)
        if fut is not None and not fut.done():
            fut.set_result(dump)

    # ------------------------------------------------------------------
    # /group feed support
    # ------------------------------------------------------------------

    def _emit(self, kind: str, server: str, name: str, uuid: UUID, status: str) -> None:
        now = time.time()
        (self.t_dispatch if kind == "dispatch" else self.t_finish)[uuid] = now
        self._events.append(
            {
                "kind": kind,
                "server": server,
                "action_uuid": str(uuid),
                "action_name": name,
                "status": status,
                "t": now,
            }
        )
        del self._events[:-EVENTS_MAX]

    def request_stop(self) -> None:
        """Dispatch nothing more; actions already dispatched are still awaited.

        Exception: a server that never answered attach is treated as down, so
        a pending attach, or a dispatch to such a server, is abandoned (see
        :meth:`_unless_stopped`). A dispatch to a subscribed server is always
        awaited: many endpoints run the whole action inside the handler, so
        an unanswered dispatch there means the action is running.
        """
        self.stop_requested = True
        self._stop_event.set()

    async def _unless_stopped(self, coro):
        """Await ``coro``; abandon it and raise RunnerStopped if a stop comes first.

        Only for calls with no hardware effect, or to a server that never
        answered attach (down): against a down server they would otherwise
        hold a stop for the whole RPC timeout. Never for a dispatch to a
        subscribed server (see :meth:`request_stop`).
        """
        task = asyncio.ensure_future(coro)
        stop = asyncio.ensure_future(self._stop_event.wait())
        try:
            await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop.cancel()
            if not task.done():
                task.cancel()  # stop, or the outer task was cancelled: no orphan
        if task.done():
            return task.result()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise RunnerStopped("stop requested before the server answered")

    def drain_events(self) -> list[dict]:
        """Events since the last drain, oldest first."""
        out, self._events = self._events, []
        return out

    def active_actions(self) -> dict:
        """``{uuid: (server, action_name, nonblocking)}`` of in-flight actions."""
        return dict(self._pending_meta)

    def subscribed(self) -> set:
        """Servers this runner has attached to."""
        return set(self._subscribed)

    def feed_urls(self) -> list[str]:
        """Reflex backends to push frames to (``group_urls`` wins when set)."""
        if self.group_urls is not None:
            return list(self.group_urls)
        servers = self.world_cfg.get("servers") or {}
        # Reads the `tls:` key, the same rule as the runner's own bind.
        tls = "tls" in self.world_cfg
        return [
            local_backend_url(c["host"], c["port"], tls)
            for c in servers.values()
            if isinstance(c, dict) and c.get("reflex")
        ]

    async def _feed_targets(self) -> list[str]:
        """``feed_urls()``, minus Reflex servers on other hosts under TLS.

        Under TLS a backend binds loopback, so a remote one is unreachable
        from this runner; it is skipped with a warning.
        """
        urls = self.feed_urls()
        if self.group_urls is not None or "tls" not in self.world_cfg:
            return urls
        keep = []
        for name, c in (self.world_cfg.get("servers") or {}).items():
            if not (isinstance(c, dict) and c.get("reflex")):
                continue
            if await self._is_local_host(c["host"]):
                keep.append(local_backend_url(c["host"], c["port"], True))
            else:
                LOGGER.warning(
                    f"runner feed skips Reflex server {name!r} on {c['host']!r}: "
                    "under TLS its backend binds loopback on that host"
                )
        return keep

    def feed_config(self) -> dict:
        """This runner's settings, shown when its /group node is clicked."""
        return {
            "server_key": self.server_key,
            "host": self.host,
            "port": self.port,
            "rpc_port": derive_rpc_port(self.port),
            "default_timeout": self.default_timeout,
            "finished_timeout": self.finished_timeout,
            "poll_interval": self.poll_interval,
            "group_urls": self.feed_urls(),
            "prefinish_experiment_hooks": sorted(self.experiment_hooks.hooks),
            "prefinish_sequence_hooks": sorted(self.sequence_hooks.hooks),
            "world_servers": sorted((self.world_cfg.get("servers") or {}).keys()),
        }

    def get_object(self, kind: str, uuid: str) -> Optional[dict]:
        """RPC ``get_object``: a sequence, experiment or action this runner holds."""
        if kind == "sequence":
            cands = [self.active_sequence, self.last_sequence]
            for s in cands:
                if s is not None and str(s.sequence_uuid) == uuid:
                    return s.as_dict()
        elif kind == "experiment":
            cands = [
                self.active_experiment,
                self.last_experiment,
                *reversed(self.finished_experiments),
            ]
            for e in cands:
                if e is not None and str(e.experiment_uuid) == uuid:
                    return e.as_dict()
        elif kind == "action":
            for k, dump in self._latest.items():
                if str(k) == uuid:
                    return dump
            for a in self.planned_actions:
                if str(a.action_uuid) == uuid:
                    return a.as_dict()
        return None

    # ------------------------------------------------------------------
    # start-condition gating (mirrors Orch.loop_task_dispatch_action)
    # ------------------------------------------------------------------

    def _endpoint_busy_locked(self, server_name: str, action_name: str) -> bool:
        return any(
            s == server_name and a == action_name and not nb
            for s, a, nb in self._pending_meta.values()
        )

    def _server_busy_locked(self, server_name: str) -> bool:
        return any(
            s == server_name and not nb for s, _a, nb in self._pending_meta.values()
        )

    def _any_blocking_active_locked(self) -> bool:
        return any(not nb for _s, _a, nb in self._pending_meta.values())

    async def _wait_for_start_condition(self, action: Action) -> None:
        """Block until *action*'s ``start_condition`` is satisfied.

        Matches the per-condition logic in
        :meth:`Orch.loop_task_dispatch_action`.  ``wait_for_orch`` has no
        natural meaning here (MicroOrch hosts no action endpoints of its
        own), so we treat it as ``no_wait`` -- the orch's "wait" endpoint
        is by definition free when nothing is hosted on it.
        """
        cond = action.start_condition
        server_name = action.action_server.server_name
        action_name = action.action_name

        if cond == ActionStartCondition.no_wait:
            return
        if cond == ActionStartCondition.wait_for_orch:
            return
        if server_name is None or action_name is None:
            return

        async with self._cond:
            if cond == ActionStartCondition.wait_for_endpoint:
                await self._cond.wait_for(
                    lambda: not self._endpoint_busy_locked(server_name, action_name)
                )
            elif cond == ActionStartCondition.wait_for_server:
                await self._cond.wait_for(
                    lambda: not self._server_busy_locked(server_name)
                )
            elif cond == ActionStartCondition.wait_for_previous:
                last = self.last_action_uuid
                if last is None:
                    return
                await self._cond.wait_for(lambda: last not in self._pending_meta)
            else:
                # wait_for_all (3) is the documented default for unknown values
                await self._cond.wait_for(
                    lambda: not self._any_blocking_active_locked()
                )

    # ------------------------------------------------------------------
    # dispatching
    # ------------------------------------------------------------------

    async def dispatch_action(
        self,
        action: Action,
        params: Optional[dict] = None,
        timeout: float = 60.0,
    ) -> dict:
        """Dispatch ``action`` over RPC and return the server's immediate reply.

        Initializes the action, subscribes to its server, records a pending
        future keyed by the action UUID, and invokes the RPC method
        ``"<server_name>/<action_name>"``. If the returned dump already
        reports a terminal status, the pending future is resolved before
        returning. Does not honour ``action.start_condition`` -- callers using
        :meth:`dispatch_action` directly are expected to handle their own
        sequencing.  Use :meth:`run_experiment` (or call
        :meth:`_wait_for_start_condition` yourself) to gate dispatches
        the way the full orchestrator does.

        Args:
            action: Pre-built :class:`Action` to dispatch. Must have
                ``action_server.server_name`` set.
            params: Extra keyword arguments forwarded to the RPC method.
            timeout: RPC call timeout in seconds.

        Returns:
            The dict returned by the action server's RPC handler. Callers
            should pass the result through :meth:`wait_for_action` when
            the action is still active.

        Raises:
            AssertionError: If the action lacks a server name or UUID
                after initialization.
            Exception: Any exception raised by the underlying RPC call is
                re-raised after cleaning up the pending future.
            RuntimeError: TLS is on and the server is on another host;
                nothing is sent.
            RunnerStopped: A stop was requested before the call, during the
                attach, or during a dispatch to a server that never answered
                attach or pushed status (treated as down; see
                :meth:`request_stop`).
        """
        if self.stop_requested:
            raise RunnerStopped("stop requested")
        action.init_act()
        server_name = action.action_server.server_name
        action_name = action.action_name
        action_uuid = action.action_uuid
        assert server_name is not None, "action.action_server.server_name must be set"
        assert action_name is not None, "action.action_name must be set"
        assert action_uuid is not None, "init_act must have assigned action_uuid"

        if await self._unless_stopped(self._tls_remote(server_name)):
            raise RuntimeError(
                f"TLS runner: {server_name} is on another host; "
                "runners only work with same-host servers"
            )
        await self._unless_stopped(self.attach_to(server_name))

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        async with self._cond:
            self._pending[action_uuid] = fut
            self._pending_meta[action_uuid] = (
                server_name,
                action_name,
                bool(action.nonblocking),
            )
            self.last_action_uuid = action_uuid
            self._emit("dispatch", server_name, action_name, action_uuid, "active")

        client = self._client_for(server_name)
        rpc_args: dict[str, Any] = dict(params or {})
        rpc_args["action"] = action.as_dict()
        method = f"{server_name}/{action_name}"
        try:
            # `args=` (not `**rpc_args`) so an action param named `timeout`
            # cannot collide with call()'s own `timeout` kwarg.
            call = client.call(method, timeout=timeout, args=rpc_args)
            # alive = answered attach, or has pushed status to us (an attach
            # that timed out client-side but registered server-side)
            if server_name in self._subscribed or server_name in self.server_estop:
                result = await call  # alive: the action may be running inline
            else:  # never answered: treat as down, Stop may abandon
                result = await self._unless_stopped(call)
        except (Exception, RunnerStopped) as exc:
            status = "aborted" if isinstance(exc, RunnerStopped) else "errored"
            if status == "aborted":
                LOGGER.warning(
                    f"stop: abandoned unanswered dispatch {method} ({action_uuid}); "
                    "server never answered attach, the action may still be running"
                )
            async with self._cond:
                self._pending_meta.pop(action_uuid, None)
                pending = self._pending.pop(action_uuid, None)
                if pending is not None and not pending.done():
                    pending.cancel()
                if status == "errored":
                    self.finish_errors[server_name] = "errored"
                self._emit("finish", server_name, action_name, action_uuid, status)
                self._cond.notify_all()
            raise

        if isinstance(result, dict):
            async with self._cond:
                self._latest[action_uuid] = result
                if _is_terminal(result.get("action_status")):
                    self._retire_locked(action_uuid, result)
                    self._cond.notify_all()
        return result

    async def wait_for_action(
        self,
        action_uuid: UUID,
        timeout: Optional[float] = None,
    ) -> dict:
        """Return the action's dump once it leaves the ``active`` state.

        Args:
            action_uuid: UUID assigned to the action when it was dispatched.
            timeout: Optional wait timeout in seconds.

        Returns:
            The most recent action dump observed after the action became
            terminal.

        Raises:
            asyncio.TimeoutError: If ``timeout`` expires before a terminal
                status is observed.
        """
        async with self._cond:
            cached = self._latest.get(action_uuid)
            if cached is not None and _is_terminal(cached.get("action_status")):
                return cached
            fut = self._pending.get(action_uuid)
            if fut is None:
                # Never dispatched (or already retired without a cached dump):
                # nothing to wait on.
                raise KeyError(f"no pending action with uuid {action_uuid}")
        return await asyncio.wait_for(fut, timeout=timeout)

    async def run_action(
        self,
        action: Action,
        params: Optional[dict] = None,
        dispatch_timeout: float = 60.0,
        wait_timeout: Optional[float] = None,
        await_completion: bool = True,
    ) -> Any:
        """Dispatch ``action``, wait for terminal, then return a loaded HelaoAction.

        When ``await_completion`` is False the raw terminal/dispatch dump is
        returned instead (no finished artifact to load).
        """
        result = await self.dispatch_action(
            action, params=params, timeout=dispatch_timeout
        )
        action_status = (
            result.get("action_status") if isinstance(result, dict) else None
        )
        if not _is_terminal(action_status):
            action_uuid = action.action_uuid
            assert action_uuid is not None
            result = await self.wait_for_action(action_uuid, timeout=wait_timeout)

        if not await_completion:
            return result

        # init_act (run inside dispatch_action) has assigned the output dir and,
        # for a standalone action, synthesized a parent experiment identity. The
        # localfs loader resolves every action to a parent experiment yml, so
        # write that experiment's yml before reading the action back.
        await self._write_action_parent_exp(action)
        rel_dir = action.get_action_dir()
        loaded = await self._load_finished(rel_dir, "act")
        self._track_run(
            "action", action.action_uuid, action.action_name, loaded.yml_path
        )
        return loaded

    async def _write_action_parent_exp(self, action: Action) -> None:
        """Persist the action's parent experiment yml if it is not on disk yet.

        A standalone :meth:`run_action` synthesizes (via ``init_act``) a manual
        parent experiment but never writes its yml. The localfs loader, however,
        resolves each action to a parent experiment yml one directory up. Build
        an :class:`Experiment` from the action's stamped experiment/sequence
        identity and write it (idempotently) so the loader can index the action.
        """
        exp_dir = action.experiment_output_dir
        if not exp_dir:
            return
        # Already written (e.g. by run_experiment)? then nothing to do.
        if self._candidate_yml(str(exp_dir), "exp") is not None:
            return
        dump = action.model_dump()
        exp_fields = set(Experiment.model_fields)
        exp_kwargs = {k: v for k, v in dump.items() if k in exp_fields}
        experiment = Experiment.model_validate(exp_kwargs)
        experiment.reset_experiment_status(HloStatus.finished)
        experiment.experiment_finished_timestamp = set_time(offset=0)
        await self._write_exp(experiment)

    # ------------------------------------------------------------------
    # experiment running
    # ------------------------------------------------------------------

    async def run_experiment(
        self,
        exp_func: Callable[..., Union[list[Action], Experiment]],
        experiment: Optional[Experiment] = None,
        await_completion: bool = True,
        dispatch_timeout: float = 60.0,
        wait_timeout: Optional[float] = None,
        _sequence: Optional["Sequence"] = None,
        **exp_params: Any,
    ) -> Any:
        """Run a HELAO experiment function end-to-end.

        Replicates the action-unpacking + per-action dispatch logic from
        :meth:`Orch.loop_task_dispatch_experiment` /
        :meth:`Orch.loop_task_dispatch_action`, but without the
        sequence/experiment queues, the operator UI, or any persistence
        side-effects.

        *exp_func* may return either a ``list[Action]`` (as
        ``UVIS_sub_*`` functions in ``UVIS_exp.py`` do via
        ``apm.planned_actions``) or an ``Experiment`` (as ``TEST_sub_*``
        functions in ``TEST_exp.py`` do via ``apm.experiment``).  Each
        returned action is staged with a fresh UUID, the orchestrator
        identity (``self``), and its target server's host/port resolved
        from ``world_cfg``.  ``from_global_act_params`` is applied
        before dispatch, the start condition is enforced, and
        ``to_global_params`` is captured from each reply.

        Args:
            exp_func: The experiment function to invoke.
            experiment: The :class:`Experiment` passed as the function's
                first positional argument.  A blank ``Experiment()`` is
                used if ``None`` (matching ``ActionPlanMaker``'s
                fallback).
            await_completion: If ``True`` (default), wait for every
                dispatched action to reach a terminal state before
                returning; the returned list contains terminal dumps.
                If ``False``, return the immediate dispatch replies
                (some may still be ``active``).
            dispatch_timeout: Per-action RPC timeout.
            wait_timeout: Per-action terminal-state wait timeout.  Only
                consulted when ``await_completion`` is true.
            **exp_params: Keyword args forwarded to *exp_func*; only
                those whose names appear in the function's signature
                are passed through (mirrors the orchestrator's filtering
                by ``inspect.getfullargspec``).

        Returns:
            A list of action dumps, one per dispatched action, in order.
        """
        if self.stop_requested:
            raise RunnerStopped("stop requested")
        if experiment is None:
            experiment = Experiment()

        # Stamp experiment + sequence identity BEFORE calling exp_func so that
        # ActionPlanMaker copies the stamped identity into each planned action.
        self._stage_experiment(experiment, order=0, sequence=_sequence)

        func_args = inspect.getfullargspec(exp_func).args
        supplied = {k: v for k, v in exp_params.items() if k in func_args}
        exp_return = exp_func(experiment, **supplied)

        if isinstance(exp_return, Experiment):
            # apm.experiment returns a (deep)copy carrying the stamped identity;
            # adopt it as the canonical object to persist.
            experiment = exp_return
            actions = experiment.planned_actions
        elif isinstance(exp_return, list):
            actions = exp_return
        else:
            raise TypeError(
                f"exp_func {exp_func.__name__!r} returned "
                f"{type(exp_return).__name__}; expected list[Action] or Experiment"
            )

        if not actions:
            if await_completion:
                yml_path = await self._finish_experiment(experiment)
                loaded = await self._load_finished(
                    experiment.get_experiment_dir(), "exp"
                )
                self._track_run(
                    "experiment",
                    experiment.experiment_uuid,
                    experiment.experiment_name,
                    yml_path,
                )
                return loaded
            return []

        for i, act in enumerate(actions):
            self._stage_action(act, order=i)
        await self._write_plan(
            experiment,
            lambda: experiment_plan(experiment.experiment_uuid, actions),
            "exp",
        )
        self.active_experiment = experiment
        self.planned_actions = list(actions)
        try:
            return await self._dispatch_experiment_actions(
                experiment, actions, await_completion, dispatch_timeout, wait_timeout
            )
        finally:
            self.last_experiment = experiment
            self.active_experiment = None
            self.finished_experiments.append(experiment)

    async def _dispatch_experiment_actions(
        self,
        experiment: Experiment,
        actions: list[Action],
        await_completion: bool,
        dispatch_timeout: float,
        wait_timeout: Optional[float],
    ) -> Any:
        """Dispatch staged actions, wait, finish: the tail of :meth:`run_experiment`."""
        results: list[dict] = []
        dispatched: list[Action] = []
        try:
            for act in actions:
                self._apply_from_global(act)
                await self._wait_for_start_condition(act)
                result = await self.dispatch_action(act, timeout=dispatch_timeout)
                results.append(result)
                dispatched.append(act)
                self._capture_to_global(result, act.to_global_params)
        except RunnerStopped:
            for act, immediate in zip(dispatched, results):
                status = (
                    immediate.get("action_status")
                    if isinstance(immediate, dict)
                    else None
                )
                dump = immediate
                if not _is_terminal(status) and not act.nonblocking:
                    dump = await self.wait_for_action(
                        act.action_uuid, timeout=wait_timeout
                    )
                if isinstance(dump, dict):
                    try:
                        experiment.dispatched_actions.append(
                            Action.model_validate(dump)
                        )
                    except Exception:
                        LOGGER.exception("could not rebuild Action from terminal dump")
            yml_path = await self._finish_experiment(
                experiment, status=HloStatus.aborted
            )
            self._track_run(
                "experiment",
                experiment.experiment_uuid,
                experiment.experiment_name,
                yml_path,
            )
            raise

        if not await_completion:
            return results

        terminal_results: list[dict] = []
        for act, immediate in zip(actions, results):
            status = (
                immediate.get("action_status") if isinstance(immediate, dict) else None
            )
            if _is_terminal(status) or act.nonblocking:
                terminal_results.append(immediate)
            else:
                action_uuid = act.action_uuid
                assert action_uuid is not None
                terminal_results.append(
                    await self.wait_for_action(action_uuid, timeout=wait_timeout)
                )

        # Build full-fidelity ExperimentModel: fold each finished action back in.
        for dump in terminal_results:
            if isinstance(dump, dict):
                try:
                    experiment.dispatched_actions.append(Action.model_validate(dump))
                except Exception:
                    LOGGER.exception("could not rebuild Action from terminal dump")

        yml_path = await self._finish_experiment(experiment)
        loaded = await self._load_finished(experiment.get_experiment_dir(), "exp")
        self._track_run(
            "experiment",
            experiment.experiment_uuid,
            experiment.experiment_name,
            yml_path,
        )
        return loaded

    # ------------------------------------------------------------------
    # sequence running
    # ------------------------------------------------------------------

    async def run_sequence(
        self,
        seq_func: Callable[..., list["ShortExperimentModel"]],
        experiment_lib: dict[str, Callable[..., Union[list[Action], Experiment]]],
        sequence: Optional["Sequence"] = None,
        await_completion: bool = True,
        dispatch_timeout: float = 60.0,
        wait_timeout: Optional[float] = None,
        **seq_params: Any,
    ) -> Any:
        """Expand a sequence-library function and run its planned experiments.

        ``seq_func`` returns ``list[ShortExperimentModel]`` (via
        ``ExperimentPlanMaker``); ``experiment_lib`` maps each plan's
        ``experiment_name`` to its experiment function. Each experiment runs
        under this sequence's identity. The finished sequence is written
        under ``RUNS`` (``DIAG`` for a manual run) and returned
        loader-wrapped (or, when ``await_completion`` is False, the
        per-experiment raw dump lists).
        """
        if sequence is None:
            sequence = Sequence()
        if sequence.sequence_name is None:
            sequence.sequence_name = getattr(seq_func, "__name__", "sequence")

        func_args = inspect.getfullargspec(seq_func).args
        supplied = {k: v for k, v in seq_params.items() if k in func_args}

        sequence.init_seq(time_offset=0)

        planned = list(seq_func(**supplied))  # a generator must not be spent twice
        await self._write_plan(
            sequence, lambda: sequence_plan(sequence.sequence_uuid, planned), "seq"
        )
        self.active_sequence = sequence
        self.finished_experiments = []
        self.queued_experiments = list(planned)
        try:
            return await self._run_planned(
                sequence,
                planned,
                experiment_lib,
                await_completion,
                dispatch_timeout,
                wait_timeout,
            )
        finally:
            self.last_sequence = sequence
            self.active_sequence = None
            self.queued_experiments = []

    async def _run_planned(
        self,
        sequence: Sequence,
        planned: list,
        experiment_lib: dict,
        await_completion: bool,
        dispatch_timeout: float,
        wait_timeout: Optional[float],
    ) -> Any:
        """Run each planned experiment, then finish the sequence: the tail of :meth:`run_sequence`."""
        raw_results: list[Any] = []
        for plan in planned:
            if self.queued_experiments:
                self.queued_experiments.pop(0)
            exp_func = experiment_lib.get(plan.experiment_name)
            if exp_func is None:
                raise KeyError(
                    f"experiment {plan.experiment_name!r} not in experiment_lib"
                )
            exp = Experiment(
                experiment_name=plan.experiment_name,
                experiment_params=dict(plan.experiment_params or {}),
            )
            # experiment-level global hand-off (mirrors Orch)
            for k, v in (plan.from_global_exp_params or {}).items():
                if k in self.global_params:
                    val = self.global_params[k]
                    if isinstance(v, list):
                        for vv in v:
                            exp.experiment_params[vv] = val
                    else:
                        exp.experiment_params[v] = val

            prev = self.last_experiment
            try:
                exp_result = await self.run_experiment(
                    exp_func,
                    experiment=exp,
                    await_completion=await_completion,
                    dispatch_timeout=dispatch_timeout,
                    wait_timeout=wait_timeout,
                    _sequence=sequence,
                    **(exp.experiment_params),
                )
            except RunnerStopped:
                # last_experiment: run_experiment may have adopted a copy of exp
                last = self.last_experiment
                if (
                    last is not prev
                    and last is not None
                    and last.sequence_uuid == sequence.sequence_uuid
                ):
                    sequence.dispatched_experiments.append(last.get_exp())
                yml_path = await self._finish_sequence(
                    sequence, status=HloStatus.aborted
                )
                self._track_run(
                    "sequence",
                    sequence.sequence_uuid,
                    sequence.sequence_name,
                    yml_path,
                )
                raise
            if await_completion:
                # exp_result is a HelaoExperiment whose .json is the persisted
                # ExperimentModel dict (already carrying aggregated
                # samples_in/out/files). Build the model directly; do NOT
                # re-run get_exp(), which would reset the aggregates.
                sequence.dispatched_experiments.append(
                    ExperimentModel.model_validate(
                        {k: v for k, v in exp_result.json.items() if k != "file_type"}
                    )
                )
            else:
                raw_results.append(exp_result)

        if not await_completion:
            return raw_results

        yml_path = await self._finish_sequence(sequence)
        loaded = await self._load_finished(sequence.get_sequence_dir(), "seq")
        self._track_run(
            "sequence", sequence.sequence_uuid, sequence.sequence_name, yml_path
        )
        return loaded

    # ------------------------------------------------------------------
    # helpers shared by run_experiment
    # ------------------------------------------------------------------

    # Sequence-identity fields copied parent->child when an experiment runs
    # inside a known sequence context.
    _SEQ_IDENTITY_FIELDS = (
        "sequence_uuid",
        "sequence_timestamp",
        "sequence_name",
        "sequence_label",
        "sequence_output_dir",
        "sequence_params",
        "sequence_status",
        "manual_action",
        "access",
    )

    def _stage_experiment(
        self,
        exp: Experiment,
        order: int,
        sequence: Optional["Sequence"] = None,
    ) -> None:
        """Stamp experiment + sequence identity before the experiment function runs.

        When ``sequence`` is given, the experiment inherits that sequence's
        identity. Otherwise the experiment is promoted to a manual run with a
        synthetic sequence (mirrors ``Action.init_act``'s manual promotion).
        ``init_exp`` then assigns the experiment timestamp/uuid/status and the
        nested ``experiment_output_dir``. Must run BEFORE the experiment
        function so ``ActionPlanMaker`` copies the stamped identity into each
        planned action.
        """
        exp.orch_key = self.server_key
        exp.orch_host = self.host
        exp.orch_port = self.port
        if sequence is not None:
            for field in self._SEQ_IDENTITY_FIELDS:
                setattr(exp, field, deepcopy(getattr(sequence, field)))
        elif exp.sequence_timestamp is None:
            exp.manual_action = True
            exp.access = "manual"
            exp.sequence_name = f"seq--{exp.experiment_name}"
            exp.sequence_label = "manual"
            exp.init_seq(time_offset=0)
        exp.init_exp(time_offset=0)

    def _stage_action(self, act: Action, order: int) -> None:
        """Assign UUID, ordering, orch identity, and server address (from world_cfg)."""
        act.action_uuid = gen_uuid()
        act.action_order = int(order)
        act.orch_submit_order = int(order)
        act.orch_key = self.server_key
        act.orch_host = self.host
        act.orch_port = self.port
        srv = self.world_cfg.get("servers", {}).get(act.action_server.server_name)
        if srv is not None:
            act.action_server.hostname = srv["host"]
            act.action_server.port = srv["port"]

    def _apply_from_global(self, act: Action) -> None:
        """Copy ``self.global_params[k]`` into ``act.action_params[v]`` for each ``k: v``."""
        mapping = act.from_global_act_params or {}
        for k, v in mapping.items():
            if k not in self.global_params:
                continue
            val = self.global_params[k]
            if isinstance(v, list):
                for vv in v:
                    act.action_params[vv] = val
            else:
                act.action_params[v] = val

    def _capture_to_global(
        self, result: dict, to_global_params: Union[list, dict, None]
    ) -> None:
        """Pull keys named in ``to_global_params`` out of *result* into ``self.global_params``."""
        if not isinstance(result, dict) or not to_global_params:
            return
        self.global_params.update(
            resolve_global_exports(
                to_global_params,
                result.get("action_params") or {},
                result.get("action_output") or {},
            )
        )

    # ------------------------------------------------------------------
    # artifact persistence (mirrors Base.write_exp / write_seq)
    # ------------------------------------------------------------------

    async def _finish_experiment(
        self, experiment: Experiment, status: HloStatus = HloStatus.finished
    ) -> str:
        """Mark finished, run pre-finish hooks, write the yml, hand it to SYNC."""
        experiment.reset_experiment_status(status)
        experiment.experiment_finished_timestamp = set_time(offset=0)
        manual = bool(experiment.manual_action)
        await run_prefinish(
            self.experiment_hooks,
            record=experiment,
            name=str(experiment.experiment_name),
            record_dir=os.path.join(
                self._record_root(manual), experiment.get_experiment_dir()
            ),
            server=self,
        )
        yml_path = await self._write_exp(experiment)
        await self._notify_sync(yml_path, manual)
        return yml_path

    async def _finish_sequence(
        self, sequence: Sequence, status: HloStatus = HloStatus.finished
    ) -> str:
        """Sequence twin of :meth:`_finish_experiment`."""
        sequence.reset_sequence_status(status)
        sequence.sequence_finished_timestamp = set_time(offset=0)
        manual = bool(sequence.manual_action)
        await run_prefinish(
            self.sequence_hooks,
            record=sequence,
            name=str(sequence.sequence_name),
            record_dir=os.path.join(
                self._record_root(manual), sequence.get_sequence_dir()
            ),
            server=self,
        )
        yml_path = await self._write_seq(sequence)
        await self._notify_sync(yml_path, manual)
        return yml_path

    async def _notify_sync(self, yml_path: str, manual: bool) -> None:
        """The same ``finish_yml`` POST the orchestrator's ``move_dir`` makes.

        A no-op when the world config has no SYNC server (``get_sync_server_cfg``
        returns ``{}``), and skipped for a manual record exactly as
        ``move_dir`` skips it (spec §7.4, decision A11).

        Called inline (a short-lived runner has no detached task to fire this
        off from, unlike the orchestrator's ``move_dir``), so an unreachable
        SYNC must not abort the caller: ``yml_finisher`` only catches
        ``asyncio.TimeoutError`` internally, so a connection failure
        (``httpx.ConnectError`` and friends) would otherwise
        propagate out of an already-written, already-finished record and
        crash ``run_experiment``/``run_sequence`` before it's loaded or
        tracked. Caught, logged, and swallowed instead; the yml stays on disk
        for the next sync pass to pick up.
        """
        if manual:
            return
        sync_cfg = get_sync_server_cfg(self.world_cfg)
        if not sync_cfg:
            return
        try:
            await yml_finisher(yml_path, sync_config=sync_cfg)
        except Exception as exc:
            LOGGER.warning(
                f"finish_yml handoff failed for {yml_path!r}: "
                f"{type(exc).__name__}: {exc}"
            )

    def _record_root(self, manual: bool = False) -> str:
        """``<root>/RUNS``, or ``<root>/DIAG`` for a manual run (run_dir.py).

        Raises:
            RuntimeError: If ``world_cfg`` has no ``root`` key.
        """
        root = self.world_cfg.get("root")
        if not root:
            raise RuntimeError(
                "world_cfg['root'] is required to persist or read back artifacts"
            )
        return str(diag_root(root) if manual else run_root(root))

    async def _write_meta_atomic(self, output_file: str, output_str: str) -> None:
        """Atomically write ``output_str`` to ``output_file`` (temp + replace_when_free)."""
        if not output_str.endswith("\n"):
            output_str += "\n"
        output_path = os.path.dirname(output_file)
        os.makedirs(output_path, exist_ok=True)
        tmp_file = staging_path(output_file)
        async with aiofiles.open(tmp_file, mode="w", encoding="utf-8") as f:
            await f.write(output_str)
        await replace_when_free(tmp_file, output_file)

    def _record_file(self, record, kind: str) -> str:
        """``<record_root>/<record dir>/<ts>-<kind>.json`` (DIAG for a manual record)."""
        root = self._record_root(manual=bool(record.manual_action))
        if kind == "seq":
            rel, stamp = record.get_sequence_dir(), record.sequence_timestamp
        else:
            rel, stamp = record.get_experiment_dir(), record.experiment_timestamp
        return os.path.join(
            root, rel, f"{stamp.strftime('%y%m%d.%H%M%S%f')}-{kind}.json"
        )

    async def _write_plan(self, record, make_payload: Callable[[], dict], kind: str):
        """Write-once plan sidecar beside the record, listed in ``aux_files``.

        A failure is logged, never fatal: the plan is an aid, the run goes on.
        """
        owner = getattr(record, f"{'sequence' if kind == 'seq' else 'experiment'}_uuid")
        target = "<unresolved>"
        try:
            record_file = self._record_file(record, kind)
            target = os.path.join(os.path.dirname(record_file), plan_name(record_file))
            await write_plan_once(
                target,
                make_payload(),
                self._write_meta_atomic,
                kind=f"{kind}_plan",
                owner_uuid=owner,
            )
        except Exception:
            LOGGER.error(f"could not write plan sidecar {target}", exc_info=True)
            return
        name = os.path.basename(target)
        if name not in record.aux_files:
            record.aux_files.append(name)

    async def _write_exp(self, experiment: Experiment) -> str:
        """Write ``<record_root>/<exp_dir>/<ts>-exp.json`` (or an in-flight ``.yml``); return its path."""
        exp_dict = experiment.get_exp().record_dict()
        output_file = self._record_file(experiment, "exp")
        output_dict = {"file_type": "experiment"}
        output_dict.update(exp_dict)
        # clean_dict drops empty dicts, but the localfs loader indexes
        # ``experiment_params`` strictly; keep an empty mapping so read-back
        # of a no-param experiment doesn't KeyError.
        output_dict.setdefault("experiment_params", {})
        target = resolve_meta_path(output_file)
        await self._write_meta_atomic(str(target), dumps_meta(output_dict, target))
        if is_terminal(experiment.experiment_status):
            await log_artifact_hashes(
                [target],
                kind="exp",
                owner_uuid=experiment.experiment_uuid,
                event="artifact_final",
            )
        return str(target)

    async def _write_seq(self, sequence: Sequence) -> str:
        """Write ``<record_root>/<seq_dir>/<ts>-seq.json`` (or an in-flight ``.yml``); return its path."""
        seq_dict = sequence.get_seq().record_dict()
        output_file = self._record_file(sequence, "seq")
        output_dict = {"file_type": "sequence"}
        output_dict.update(seq_dict)
        # See _write_exp: keep an empty sequence_params for strict read-back.
        output_dict.setdefault("sequence_params", {})
        target = resolve_meta_path(output_file)
        await self._write_meta_atomic(str(target), dumps_meta(output_dict, target))
        if is_terminal(sequence.sequence_status):
            await log_artifact_hashes(
                [target],
                kind="seq",
                owner_uuid=sequence.sequence_uuid,
                event="artifact_final",
            )
        return str(target)

    # ------------------------------------------------------------------
    # finished-artifact read-back
    # ------------------------------------------------------------------

    # suffix -> loader getter name
    _LOADER_GETTERS = {"act": "get_act", "exp": "get_exp", "seq": "get_seq"}

    def _candidate_yml(self, rel_dir: str, suffix: str) -> Optional[str]:
        """Return the first matching ``*-<suffix>.json|.yml`` under RUNS or DIAG."""
        root = self.world_cfg.get("root")
        if not root:
            raise RuntimeError("world_cfg['root'] is required to read back artifacts")
        for state_root in (run_root(root), diag_root(root)):
            matches = meta_glob(os.path.join(str(state_root), rel_dir), suffix)
            if matches:
                return str(matches[0])
        return None

    async def _await_finished(self, rel_dir: str, suffix: str) -> str:
        """Poll until ``*-<suffix>.json|.yml`` exists under ``rel_dir`` in RUNS/DIAG.

        Raises:
            TimeoutError: If nothing appears within ``self.finished_timeout``.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.finished_timeout
        while True:
            found = self._candidate_yml(rel_dir, suffix)
            if found is not None:
                return found
            if loop.time() >= deadline:
                raise TimeoutError(
                    f"timed out after {self.finished_timeout}s waiting for "
                    f"*-{suffix}.json|.yml under {rel_dir!r} in RUNS/DIAG"
                )
            await asyncio.sleep(self.poll_interval)

    async def _load_finished(self, rel_dir: str, suffix: str) -> Any:
        """Wait for the finished yml then return the loader-wrapped object.

        The localfs loader joins every action to a parent experiment yml. When
        pointed at a single ``*-act.yml`` file it only globs that action's own
        directory and never sees the parent experiment, so for the ``act`` suffix
        we initialise the loader against the parent experiment directory (which
        indexes both the exp and act ymls) before fetching the action by path.
        """
        yml_path = await self._await_finished(rel_dir, suffix)
        if suffix == "act":
            # parent experiment dir = two levels up from the act.yml file
            loader_target = os.path.dirname(os.path.dirname(yml_path))
        else:
            loader_target = yml_path
        loader = self.loader_factory(loader_target)
        getter = getattr(loader, self._LOADER_GETTERS[suffix])
        return getter(path=yml_path)

    # ------------------------------------------------------------------
    # run tracking
    # ------------------------------------------------------------------

    def _track_run(self, run_type: str, uuid: Any, name: str, yml_path: str) -> dict:
        """Append a RunRecord for a finished artifact and return it.

        ``state`` (RUNS/DIAG) and ``rel_dir`` (the artifact's directory
        relative to that state root) are derived from ``yml_path``.
        """
        norm = os.path.normpath(yml_path)
        parts = norm.split(os.sep)
        # Choose whichever of RUNS/DIAG has the deepest LAST occurrence in the
        # path, so a path segment literally named RUNS elsewhere (e.g. the
        # station root) can never outrank the real state root.
        state = max(
            ("RUNS", "DIAG"),
            key=lambda c: (len(parts) - 1 - parts[::-1].index(c) if c in parts else -1),
        )
        state_idx = len(parts) - 1 - parts[::-1].index(state)
        # rel_dir = directory of the yml, relative to <root>/<state>
        rel_dir = (
            os.path.join(*parts[state_idx + 1 : -1])
            if len(parts) - 1 > state_idx + 1
            else ""
        )
        record = {
            "type": run_type,
            "uuid": uuid,
            "name": name,
            "state": state,
            "rel_dir": rel_dir,
            "yml_path": norm,
        }
        self.runs.append(record)
        return record

    # ------------------------------------------------------------------
    # archiving
    # ------------------------------------------------------------------

    def zip_runs(self, zip_path: str, include_diag: bool = True) -> str:
        """Zip every tracked artifact, preserving structure relative to RUNS.

        Each file's archive name is its path relative to its state root
        (RUNS or DIAG), so the archive reproduces the on-disk seq/exp/act
        tree without the ``RUNS``/``DIAG`` prefix. Overlapping records
        (a sequence dir contains its experiment/action dirs) are deduplicated
        by archive name. ``.lock`` files are skipped.

        Args:
            zip_path: Destination ``.zip`` path.
            include_diag: When False, skip DIAG (manual) artifacts.

        Returns:
            ``zip_path``.
        """
        root = self.world_cfg.get("root")
        if not root:
            raise RuntimeError("world_cfg['root'] is required to zip artifacts")

        seen: set = set()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for record in self.runs:
                state = record["state"]
                if state == "DIAG" and not include_diag:
                    continue
                state_root = os.path.join(root, state)
                rec_dir = os.path.join(state_root, record["rel_dir"])
                if not os.path.isdir(rec_dir):
                    continue
                for dirpath, _dirnames, filenames in os.walk(rec_dir):
                    for fn in filenames:
                        if fn.endswith(".lock"):
                            continue
                        abs_path = os.path.join(dirpath, fn)
                        arcname = os.path.relpath(abs_path, state_root)
                        if arcname in seen:
                            continue
                        seen.add(arcname)
                        zf.write(abs_path, arcname)
            zf.writestr("MANIFEST.txt", "\n".join(sorted(seen)))
        return zip_path

    # ------------------------------------------------------------------
    # introspection
    # ------------------------------------------------------------------

    def latest(self, action_uuid: UUID) -> Optional[dict]:
        """Return the most recent dump cached for ``action_uuid``.

        Args:
            action_uuid: UUID of the action to look up.

        Returns:
            The cached action dump, or ``None`` if nothing has been seen
            for this UUID yet.
        """
        return self._latest.get(action_uuid)

    def pending_uuids(self) -> list[UUID]:
        """Return the UUIDs of actions awaiting a terminal status update.

        Returns:
            A list of the UUIDs currently tracked with a pending future.
        """
        return list(self._pending.keys())
