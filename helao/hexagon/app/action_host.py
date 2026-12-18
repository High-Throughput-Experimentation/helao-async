"""Hexagon-native action-server host — route surface and construction (B1 Task 3a).

Replaces ``BaseAPI``/``Base`` as the object a deployment action module builds.
Where the graft imported a legacy module and rebound methods onto the ``Base``
it constructed, an ``ActionHost`` *is* the server.

**Scope of this module as it stands.** Task 3 split in two once the first attempt
showed the seam: the host's *route surface and construction* (here) are gateable
against the captured surface JSON with no action session at all, while the host's
*action entry* — the route class that builds an ``ActionContext``, the session
factory, the queuing middleware and the executor registry — belongs with Tasks
4–6. Everything here is complete for the state this module owns; nothing is
stubbed. ``executors`` and ``_actives`` are real registries that are simply empty
until Tasks 5 and 6 populate them, and every route that reads them is correct at
both stages.

Subclasses :class:`helao.helpers.server_api.HelaoFastAPI`, which is a **helper,
not engine** — it supplies ``server_cfg``/``server_params``, the ``MachineModel``
identity, and the co-located ZMQ RPC mirror every hexagon server must have.
A missing mirror is silent rather than loud: every ``async_private_dispatcher``
call would fall back to HTTP after a 3 s probe timeout, presenting as a sluggish
UI rather than a failure.

``host.base is host``. Twenty-one hte action modules reach ``app.base.<member>``;
rather than invent an indirection, the host answers to both names.

``HelaoFastAPI`` installs no route class of its own (B7a, D-B7a.4): each host
installs the one it needs before its first route. This one installs a
``BoundActionRoute`` bound to itself; legacy ``BaseAPI``/``OrchAPI`` installed
``ActionAPIRoute`` until B7b deleted them.
"""

import asyncio
import faulthandler
import ipaddress
import json
import os
import sys
import time
import traceback
from collections import namedtuple
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Callable, Optional

from fastapi import Body, WebSocket, WebSocketDisconnect
from websockets.exceptions import ConnectionClosedOK

from helao.core.drivers.helao_driver import DriverPoller, DriverStatus, HelaoDriver
from helao.core.hooks.config import prefinish_config
from helao.core.hooks.loader import load_hook_set
from helao.core.models.server import ActionServerModel, EndpointModel
from helao.helpers import helao_logging as logging
from helao.core.error import ErrorCodes
from helao.core.models.file import FileInfo
from helao.core.models.hlostatus import HloStatus
from helao.helpers.dequedict import DequeDict
from helao.helpers.dispatcher import async_private_dispatcher
from helao.helpers.helao_dirs import helao_dirs
from helao.helpers.loaded_modules import loaded_repo_modules
from helao.helpers.multisubscriber_queue import MultisubscriberQueue
from helao.helpers.run_state import ACTIVE, RunStateJournal
from helao.helpers.time_utils import read_saved_offset, set_time
from helao.helpers.file_utils import _relative_file_name
from helao.helpers.meta_io import meta_glob, read_meta
from helao.hexagon.domain.naming import DATA_SUFFIX, HEADER_SUFFIX, meta_kind
from helao.helpers.yml_tools import move_dir
from helao.helpers.premodels import Action
from helao.helpers.server_api import HelaoFastAPI
from helao.helpers.tls import tls_enabled
from helao.helpers.ws_utils import WsPublisher
from helao.helpers.zdeque import zdeque
from helao.hexagon.app.action_admission import ActionAdmission, ActionFailed
from helao.hexagon.app.wiring import ACTION_REQUIRED, PortWiring

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

#: Bound on the driver's ``estop`` inside ``/estop``. Kept under the dispatcher's
#: 3 s RPC probe so a hung driver cannot make the orchestrator time out and fall
#: back to HTTP before the latch, executor stop and finalization have run.
ESTOP_DRIVER_TIMEOUT_S = 2.0

#: Keys that belong on the Action itself rather than in action_params when a
#: queued action is rebuilt from query/path params. Same list as legacy's.
ACTION_PARAM_KEYS = [
    "action_version",
    "start_condition",
    "from_global_seq_params",
    "from_global_exp_params",
    "from_global_act_params",
    "to_global_params",
    "manual_action",
    "nonblocking",
    "process_finish",
    "process_contrib",
    "save_act",
    "save_data",
    "process_uuid",
    "data_request_id",
    "campaign_name",
    "campaign_uuid",
    "sync_data",
]

__all__ = ["ActionHost"]


class ActionHost(HelaoFastAPI):
    """The native action server.

    Constructor arity matches ``BaseAPI.__init__`` deliberately — that part of
    the contract had no reason to change, and keeping it makes the per-module
    port a change of import and decorator rather than of shape.

    Attributes:
        base: ``self``. The member name every hte action module already uses.
        driver: First constructed driver, or None.
        drivers: Namedtuple of constructed drivers.
        poller: Optional ``DriverPoller`` attached to the first driver.
        root_dir: Resolved output root.
        fault_dir: Directory for faulthandler dumps.
        live_buffer: Latest live values keyed by datalab name.
        executors: Running executors by id (populated from Task 6).
        actionservermodel: This server's live status snapshot.
    """

    def __init__(
        self,
        server_key: str,
        server_title: str,
        description: str,
        version: Any,
        driver_classes: Optional[list] = None,
        dyn_endpoints: Optional[Callable] = None,
        poller_class: Optional[type] = None,
        wiring: Optional[PortWiring] = None,
        helao_cfg: Optional[dict] = None,
    ):
        """Build the app, its route surface, and its lifecycle hooks.

        Args:
            server_key: Server key in the launched config.
            server_title: OpenAPI title.
            description: OpenAPI description.
            version: Server version.
            driver_classes: Driver classes constructed at startup.
            dyn_endpoints: Callable invoked with the app to register late routes.
            poller_class: ``DriverPoller`` subclass attached to the first driver.
            wiring: Composed ports; built from the global config when omitted.
            helao_cfg: Config dict to use instead of the global ``CONFIG``. The
                same injection seam ``HelaoFastAPI`` offers, forwarded so a test
                can build a host without a launched config.
        """
        super().__init__(
            helao_srv=server_key,
            title=server_title,
            description=description,
            version=str(version),
            helao_cfg=helao_cfg,
        )
        # Install a route class bound to THIS host before any route is
        # registered, so every action route is wrapped by it and two hosts in
        # one process do not share a binding. HelaoFastAPI installs none.
        from helao.hexagon.app.action_route import bind_action_route

        self.router.route_class = bind_action_route(self)

        if wiring is None:
            from helao.hexagon.app.factory import build_wiring

            wiring = build_wiring(server_key)
        wiring.require(*ACTION_REQUIRED)
        self.hexagon_wiring = wiring

        self.server_key = server_key
        self.drivers: Any = tuple()
        self.driver: Any = None
        self.poller: Optional[DriverPoller] = None
        self._driver_classes = driver_classes
        #: Module file of the server's makeApp; set by fast_launcher.py.
        self.server_module_file: Optional[str] = None
        self._poller_class = poller_class
        self._dyn_endpoints = dyn_endpoints

        # HelaoFastAPI indexes helao_cfg in its __init__, so it is never None here
        assert self.helao_cfg is not None
        self.world_cfg: dict = self.helao_cfg
        self.root_dir = self.helao_cfg.get("root", None)
        self.fault_dir: Optional[str] = None
        self.fault_file = None
        #: The one shutdown run; see :meth:`shutdown`.
        self._shutdown_task: Optional[asyncio.Future] = None

        self.live_buffer: dict = {}
        #: Non-concurrent executors serialize through this queue, by action
        #: uuid. Losing it lets two non-concurrent actions interleave on one
        #: server -- a hardware-safety property, not a tidiness one.
        self.local_action_task_queue: list = []
        #: Actions that arrived while busy, awaiting redispatch. DISTINCT from
        #: local_action_task_queue above: that one serializes executors inside
        #: one action's loop, this one holds whole actions the middleware
        #: parked. Conflating them deadlocks or double-dispatches.
        self.local_action_queue = zdeque([])
        #: Per-endpoint parking, keyed by endpoint name.
        self.endpoint_queues: dict = {}
        #: Held across a queue drain so ``log_status_task`` and the unwedge
        #: path (``ActionAdmission``) never pop two parked actions at once.
        self.drain_lock = asyncio.Lock()
        #: Route descriptors; populated by init_endpoint_status at startup.
        self.fast_urls: list = []
        #: Captured at startup; the executor runner's create_task target.
        self.aloop: asyncio.AbstractEventLoop | None = None
        #: Running executors, keyed by executor id. Empty until Task 6.
        self.executors: dict = {}
        #: Live action sessions, keyed by action uuid. Named `actives` because the
        #: legacy estop handler and deployment code both use that spelling.
        self.actives: dict = {}
        self.last_10_active: list = []
        #: Startup reconcile of interrupted actions; see start_reconcile.
        self.reconcile_task: Optional[asyncio.Task] = None
        self._key_lock = None
        self.hotreload_busy_hook: Optional[Callable] = None

        self.actionservermodel = ActionServerModel(action_server=self.server)
        # Resolved output directories. In the frozen member surface and read by
        # NativeSyncer.__init__ (via SyncDriver) among others -- its absence
        # is a startup crash for any driver that writes, not a lazy failure.
        self.helaodirs = helao_dirs(self.world_cfg, self.server.server_name)
        #: This server's append-only run-state journal (spec §4.1). Exactly one
        #: process writes it, so there is no locking. Additive in this phase --
        #: the folder-state machinery is still authoritative.
        self.run_journal = (
            RunStateJournal(self.helaodirs.states_root, str(self.server.server_name))
            if self.helaodirs.states_root
            else None
        )
        #: Legacy reads this from typed_cfg; an action with no run_type inherits
        #: it and is marked MANUAL, which is what routes it to <root>/DIAG.
        rt = self.world_cfg.get("run_type")
        self.run_type = rt.lower() if isinstance(rt, str) else None

        # Orchestrator identity, resolved from the config's server groups. The
        # dispatcher and the status fan-out both read these.
        servers_cfg = self.world_cfg.get("servers", {}) or {}
        orch_keys = [
            k
            for k, v in servers_cfg.items()
            if (v or {}).get("group") == "orchestrator"
        ]
        if orch_keys:
            self.orch_key = orch_keys[0]
            self.orch_host = servers_cfg[self.orch_key].get("host")
            self.orch_port = servers_cfg[self.orch_key].get("port")
        else:
            self.orch_key = None
            self.orch_host = None
            self.orch_port = None

        #: Recently contained actions, newest first. Bounded exactly as legacy.
        self.history = DequeDict(maxlen=200)

        # Pre-finish hooks for this server's actions (finish-hooks spec §3,
        # §5.1). A bad config raises here rather than degrading to "no hooks".
        self.prefinish_hooks = load_hook_set(
            prefinish_config(self.server_cfg, "prefinish_hooks", server_key),
            phase="prefinish",
            level="action",
        )

        # Legacy declares these defaults (base.py:210-211) and then overwrites
        # them from the saved offset file. The read raises when the file does
        # not exist, which is the normal state of a fresh root, so the defaults
        # have to survive that.
        self.ntp_offset: float = 0.0
        self.ntp_last_sync = None
        try:
            self.ntp_last_sync, self.ntp_offset = read_saved_offset(
                os.path.join(self.helaodirs.log_root, "ntpLastSync.txt")
            )
        except FileNotFoundError:
            LOGGER.info("no saved NTP offset yet; using 0.0 until first sync")

        self.status_q = MultisubscriberQueue()
        self.data_q = MultisubscriberQueue()
        self.live_q = MultisubscriberQueue()
        self.status_publisher = WsPublisher(self.status_q)
        self.data_publisher = WsPublisher(self.data_q)
        self.live_publisher = WsPublisher(self.live_q)
        #: Remote status subscribers, as (server_key, host, port) tuples.
        #: ONE registry, on the host. The status *port* adapter keeps its own
        #: client list, which no host routes through; routing the host's
        #: attach_client through that adapter while log_status_task fans out
        #: over this set would mean a server that accepts every subscription
        #: and broadcasts to nobody, with both halves logging success.
        self.status_clients: set = set()
        #: In-flight estop model pushes; held so they are not collected mid-run.
        self._estop_pushes: set = set()
        #: Background loop handles, created at startup (legacy: Base.myinit).
        self.bufferer: Optional[asyncio.Task] = None
        self.status_logger: Optional[asyncio.Task] = None
        self.regular_updater: Optional[asyncio.Task] = None

        # The meta writer is already native; the host owns it rather than
        # having it grafted on, and the file-conn key derivation below is the
        # only part of it the session needs before any file is opened.
        self.meta_writer = wiring.artifact_store.meta_writer_for(self)

        from helao.hexagon.app.endpoint_manager import (
            ActionQueueDispatcher,
            EndpointManager,
        )

        self.endpoint_mgr = EndpointManager(self)
        self.action_queue = ActionQueueDispatcher(self)

        self._register_middleware()
        self._register_exception_handler()
        self._register_websockets()
        self._register_private_routes()
        self._register_utility_routes()
        self._register_estop_route(server_key)
        self._register_lifecycle_hooks()

    # -- names deployment modules reach through ------------------------------

    @property
    def base(self) -> "ActionHost":
        """``app.base`` and ``app`` are the same object here."""
        return self

    # -- action entry --------------------------------------------------------

    def action(self, **route_kwargs) -> Callable:
        """Register an action endpoint.

        The handler declares ``ctx: ActionContext`` and receives the request's
        action explicitly; there is no ContextVar. The route class strips ``ctx``
        from the FastAPI-visible signature and injects it at call time.

        Args:
            **route_kwargs: Forwarded to ``self.post``. ``path`` defaults to
                ``/<server_key>/<function name>``, matching the legacy form.

        Returns:
            The registering decorator.
        """

        def decorate(func: Callable) -> Callable:
            path = route_kwargs.pop("path", f"/{self.server_key}/{func.__name__}")
            tags = route_kwargs.pop("tags", ["action"])
            self.post(path, tags=tags, **route_kwargs)(func)
            return func

        return decorate

    async def begin_session(self, action: Action, **kwargs):
        """Open the action's session — the ``Active`` equivalent.

        Args:
            action: The action this session tracks.
            **kwargs: ``json_data_keys``, ``action_abbr``, ``file_type``,
                ``hloheader``, ``sample_global_labels`` — forwarded to
                :meth:`ActionSession.open`.

        Returns:
            The :class:`ActionSession` now tracking *action*.
        """
        from helao.hexagon.app.action_session import ActionSession

        return await ActionSession.open(self, action, **kwargs)

    # -- endpoint registration -------------------------------------------------

    def dyn_endpoints_init(self) -> None:
        """Register endpoint status, invoking ``dyn_endpoints`` first."""
        return self.endpoint_mgr.dyn_endpoints_init()

    async def init_endpoint_status(self, dyn_endpoints=None) -> None:
        """Register every action endpoint for status monitoring."""
        return await self.endpoint_mgr.init_endpoint_status(dyn_endpoints)

    def endpoint_queues_init(self) -> None:
        """Create a per-endpoint action queue for every action route."""
        return self.endpoint_mgr.endpoint_queues_init()

    def get_endpoint_urls(self) -> list:
        """Return a path/name/params descriptor for every route."""
        return self.endpoint_mgr.get_endpoint_urls()

    async def process_unified_queue(self) -> None:
        """Dispatch the next queued action when concurrency is disallowed."""
        return await self.action_queue.process_unified_queue()

    async def process_endpoint_queue(self, status_msg) -> None:
        """Dispatch the next queued action for the endpoint that just freed up."""
        return await self.action_queue.process_endpoint_queue(status_msg)

    # -- live buffer -----------------------------------------------------------

    @staticmethod
    def _stamp_lbuf_dict(live_dict: dict) -> dict:
        """Stamp each live value with its wall-clock epoch.

        This is the ``{datalab: (value, epoch)}`` shape ws_live carries, and the
        Reflex ingest normalizer is keyed to it -- a bare value here silently
        yields a panel with no numeric columns.
        """
        from time import time

        return {k: (v, time()) for k, v in live_dict.items()}

    async def put_lbuf(self, live_dict: dict) -> None:
        """Publish live values to the ws_live fan-out."""
        await self.live_q.put(self._stamp_lbuf_dict(live_dict))

    def put_lbuf_nowait(self, live_dict: dict) -> None:
        """Non-awaiting form, for driver poll loops."""
        self.live_q.put_nowait(self._stamp_lbuf_dict(live_dict))

    def get_lbuf(self, live_key):
        """Return the latest ``(value, epoch)`` for *live_key*."""
        return self.live_buffer[live_key]

    # -- status and error helpers ----------------------------------------------

    def get_active_info(self, action_uuid):
        """Return the live action's dict for *action_uuid*, or None."""
        if action_uuid in self.actives:
            return self.actives[action_uuid].action.as_dict()
        LOGGER.error(f"Specified action uuid {str(action_uuid)} was not found.")
        return None

    def get_main_error(self, errors):
        """Reduce a list of error codes to the first non-``none``.

        Deployment code (hte's galil_motion among others) calls this on a list
        of per-axis results, so the list form is the one that matters.
        """
        ret_error = ErrorCodes.none
        if isinstance(errors, list):
            for error in errors:
                if error != ErrorCodes.none:
                    ret_error = error
                    break
        else:
            ret_error = errors
        return ret_error

    def replace_status(self, status_list, old_status, new_status):
        """Swap one status for another in place, guarding an absent old value."""
        from helao.core.models.status_transitions import guarded_replace

        return guarded_replace(status_list, old_status, new_status)

    def stop_all_executor_prefix(self, action_name: str, match_vars: dict = {}):
        """Stop every executor whose id starts with *action_name*.

        ``match_vars`` narrows further by comparing attributes on the executor,
        which is how a driver stops just the executors bound to one channel.
        """
        matching_execs = [k for k in self.executors if k.startswith(action_name)]
        if match_vars:
            matching_execs = [
                ek
                for ek, ex in self.executors.items()
                if any(vars(ex).get(vk, "") == vv for vk, vv in match_vars.items())
                and ek in matching_execs
            ]
        for exec_key in matching_execs:
            self.stop_executor(exec_key)

    # -- meta files ------------------------------------------------------------

    async def _write_meta_atomic(self, output_file: str, output_str: str) -> None:
        """Atomically write ``output_str`` to ``output_file``.

        Underscore-prefixed but NOT internal: it is part of the host's
        contract (``posthoc_writer`` mirrors it, and the orchestrator member
        contract counts it). Its absence once made every ``write_act`` raise
        AttributeError inside a caught block -- the action returned 200 and
        left no meta file. The writer's own record writes call
        ``meta_writer._write_meta_atomic`` directly, passing the record dict so
        it is serialised off the loop (off-loop IO spec section 6).
        """
        await self.meta_writer._write_meta_atomic(output_file, output_str)

    async def write_act(self, action, reason=None) -> None:
        """Write the action's ``-act.yml`` via the native meta writer.

        Reached from the finalizer at the end of every action. Its absence was
        silent in the suite and fatal on disk: the finalizer catches the error,
        logs "Failed to write act meta file", and the run completes having
        written nothing. ``reason`` marks a post-finalize rewrite (spec §5).
        """
        await self.meta_writer.write_act(action, reason=reason)

    async def write_exp(self, experiment) -> None:
        """Write the experiment's ``-exp.yml``."""
        await self.meta_writer.write_exp(experiment)

    async def write_seq(self, sequence) -> None:
        """Write the sequence's ``-seq.yml``."""
        await self.meta_writer.write_seq(sequence)

    async def write_seq_plan(self, sequence) -> str:
        """Write the sequence's write-once ``-seq.plan.json``; return its basename."""
        return await self.meta_writer.write_seq_plan(sequence)

    async def write_exp_plan(self, experiment, actions) -> str:
        """Write the experiment's write-once ``-exp.plan.json``; return its basename."""
        return await self.meta_writer.write_exp_plan(experiment, actions)

    # -- file connection keys ------------------------------------------------

    def new_file_conn_key(self, key: str):
        """Derive a file-connection UUID from *key* (md5, via the meta writer)."""
        return self.meta_writer.new_file_conn_key(key)

    def dflt_file_conn_key(self):
        """The default file connection's key: ``new_file_conn_key(str(None))``.

        A constant, not the action uuid -- an action's default HLO file is keyed
        independently of it, and using the action uuid here silently produces a
        different on-disk layout.
        """
        return self.meta_writer.dflt_file_conn_key()

    # -- clock ---------------------------------------------------------------

    def get_realtime_nowait(
        self, epoch_ns: Optional[int] = None, offset: Optional[float] = None
    ) -> int:
        """Return NTP-corrected time in nanoseconds.

        Reproduces ``LiveBufferManager.get_realtime_nowait`` over the clock port
        instead of a cached ``ntp_offset``: an explicit *offset* wins, otherwise
        the port's, otherwise zero. Stamped onto every HLO header and every data
        message, so a drift here is a wire-visible artifact difference.

        ``ClockPort.now_ns`` is already NTP-corrected. Adding the offset on
        top of it applied the correction twice (legacy used raw
        ``time.time_ns()`` as the base). Callers that pass a raw ``epoch_ns``
        still get the offset added once, matching the live-buffer path.
        """
        import math

        clock = self.hexagon_wiring.clock
        if offset is None:
            port_offset = clock.offset()
            offset_ns = int(math.floor(port_offset * 1e9)) if port_offset else 0
        else:
            offset_ns = int(math.floor(offset * 1e9))
        if epoch_ns is None:
            if offset is None:
                return int(math.floor(clock.now_ns()))
            return int(math.floor(time.time_ns() + offset_ns))
        return int(math.floor(epoch_ns + offset_ns))

    async def get_realtime(
        self, epoch_ns: Optional[int] = None, offset: Optional[float] = None
    ) -> int:
        """Async form; legacy delegates straight to the sync one, as here."""
        return self.get_realtime_nowait(epoch_ns=epoch_ns, offset=offset)

    # -- state the routes operate on -----------------------------------------

    def _is_runner(self, client_servkey: str, client_host: str) -> bool:
        """True when a status subscriber is a runner, not a config server.

        A runner's key is never a server key in the config (the runner
        launcher refuses one, the Reflex registry reserves them), and in TLS
        mode it advertises 127.0.0.1 and serves plaintext RPC there only. A
        subscriber from another config advertises its real host and keeps
        CURVE, so both conditions are required.
        """
        if client_servkey in (self.world_cfg.get("servers") or {}):
            return False
        try:
            return ipaddress.ip_address(client_host).is_loopback
        except ValueError:
            return client_host == "localhost"

    async def send_statuspackage(
        self,
        client_servkey: str,
        client_host: str,
        client_port: int,
        action_name: Optional[str] = None,
    ) -> tuple:
        """POST this server's action-server model to one remote subscriber.

        ``action_name=None`` means the whole model and sets ``regular_task``;
        a named endpoint sends only that endpoint's slice. The receiving
        orchestrator branches on that flag, so the two are not
        interchangeable — a filtered payload sent as a regular task makes the
        orchestrator believe every other endpoint went idle.
        """
        json_dict = {
            "actionservermodel": self.actionservermodel.get_fastapi_json(
                action_name=action_name,
            ),
        }
        response, error_code = await async_private_dispatcher(
            server_key=client_servkey,
            host=client_host,
            port=client_port,
            private_action="update_status",
            params_dict={"regular_task": "true" if action_name is None else "false"},
            json_dict=json_dict,
            retries=1,  # every caller retries; nested, 5 x 5 stalled ~25 min
            loopback_rpc=tls_enabled() and self._is_runner(client_servkey, client_host),
        )
        return response, error_code

    async def send_nbstatuspackage(
        self,
        client_servkey: str,
        client_host: str,
        client_port: int,
        actionmodel: Action,
    ) -> tuple:
        """POST one non-blocking action's status to a remote subscriber.

        The reporting server's own host/port travel as query params, not in
        the body: the orchestrator keys its non-blocking bookkeeping on them.
        """
        json_dict = {
            "actionmodel": actionmodel.as_dict(),
        }
        params_dict = {
            "server_host": self.server_cfg["host"],
            "server_port": self.server_cfg["port"],
        }
        LOGGER.info(f"sending non-blocking status: {json_dict}")
        response, error_code = await async_private_dispatcher(
            server_key=client_servkey,
            host=client_host,
            port=client_port,
            private_action="update_nonblocking",
            params_dict=params_dict,
            json_dict=json_dict,
            retries=1,  # send_nonblocking_status retries
            loopback_rpc=tls_enabled() and self._is_runner(client_servkey, client_host),
        )
        LOGGER.info(f"update_nonblocking request got response: {response}")
        return response, error_code

    async def attach_client(
        self,
        client_servkey: str,
        client_host: str,
        client_port: int,
        retry_limit: int = 5,
    ) -> bool:
        """Subscribe a remote client and push it an initial full snapshot.

        The client joins ``status_clients`` *before* the snapshot is
        attempted, and stays even if every attempt fails: legacy does the
        same, and the subsequent ``log_status_task`` push is what recovers a
        subscriber whose first snapshot was lost.
        """
        success = False
        combo_key = (client_servkey, client_host, client_port)
        LOGGER.info("attaching status subscriber")

        if combo_key in self.status_clients:
            LOGGER.info(
                f"Client {combo_key} is already subscribed to "
                f"{self.server.server_name} status updates."
            )
        self.status_clients.add(combo_key)

        for _ in range(retry_limit):
            response, error_code = await self.send_statuspackage(
                client_servkey=client_servkey,
                client_host=client_host,
                client_port=client_port,
                action_name=None,
            )
            if response is not None and error_code == ErrorCodes.none:
                LOGGER.info(
                    f"Added {combo_key} to {self.server.server_name} "
                    "status subscriber list."
                )
                success = True
                break
            LOGGER.error(
                f"Failed to add {combo_key} to {self.server.server_name} "
                "status subscriber list."
            )

        if not success:
            LOGGER.error(
                f"failed to attach {combo_key} to status ws on "
                f"{self.server.server_name} after {retry_limit} attempts."
            )
        return success

    async def detach_client(
        self, client_servkey: str, client_host: str, client_port: int
    ):
        """Remove a remote client from this server's status subscribers."""
        combo_key = (client_servkey, client_host, client_port)
        if combo_key in self.status_clients:
            self.status_clients.remove(combo_key)
            LOGGER.info(f"Client {combo_key} will no longer receive status updates.")
        else:
            LOGGER.info(f"Client {combo_key} is not subscribed.")

    async def detach_subscribers(self) -> None:
        """Terminate the status and data queue subscriptions, then drain.

        The sleep is not politeness: the WS relays and ``log_status_task``
        each need a scheduling turn to observe ``StopAsyncIteration`` and
        unwind before the process goes away.
        """
        await self.status_q.put(StopAsyncIteration)
        await self.data_q.put(StopAsyncIteration)
        await asyncio.sleep(1)

    # -- background loops (legacy starts these from Base.myinit) -------------

    async def live_buffer_task(self) -> None:
        """Fold every published live message into ``live_buffer``.

        Without this loop ``put_lbuf`` still publishes to ``live_q`` and the
        ``/ws_live`` relay still streams, but ``live_buffer`` stays empty
        forever — so ``/get_lbuf`` returns ``{}`` and every poller-backed
        visualizer reads healthy and renders nothing.
        """
        LOGGER.info(f"{self.server.server_name} live buffer task created.")
        async for live_msg in self.live_q.subscribe():
            self.live_buffer.update(live_msg)

    async def _push_full_model(self) -> None:
        """Send the full model once to each current subscriber; warn on failure."""
        for client_servkey, client_host, client_port in self.status_clients.copy():
            try:
                _, error_code = await self.send_statuspackage(
                    client_servkey, client_host, client_port, action_name=None
                )
                failure = None if error_code == ErrorCodes.none else error_code
            except Exception as exc:
                failure = repr(exc)
            if failure is not None:
                LOGGER.warning(
                    f"estop status push to {client_servkey} "
                    f"({client_host}:{client_port}) failed: {failure}"
                )

    def _evict_dead_client(self, combo_key: tuple) -> None:
        """Drop a subscriber whose whole retry round failed; warn naming it.

        The orchestrator is spared: it is the one subscriber the server must
        keep (``log_status_task`` re-attaches it only when the set is empty,
        and an unresponsive orchestrator is recoverable, a silently dropped
        one is not); it is matched by key so a host/port spelling difference
        cannot evict it. Cost (accepted by the user, 2026-11-17): any other
        subscriber that stays unresponsive for a whole retry round is
        evicted, and MicroOrch never re-attaches, so a live runner that
        blocked its event loop that long waits forever on its next action
        and must be force-killed.
        """
        if combo_key[0] == self.orch_key:
            return
        self.status_clients.discard(combo_key)
        LOGGER.warning(
            f"evicted unresponsive status subscriber {combo_key[0]} "
            f"({combo_key[1]}:{combo_key[2]})."
        )

    async def regular_status_task(
        self, delay: float = 10, retry_limit: int = 5
    ) -> None:
        """Periodically push the full status model to every subscriber."""
        while True:
            for combo_key in self.status_clients.copy():
                client_servkey, client_host, client_port = combo_key
                for _ in range(retry_limit):
                    response, error_code = await self.send_statuspackage(
                        action_name=None,
                        client_servkey=client_servkey,
                        client_host=client_host,
                        client_port=client_port,
                    )
                    if response and error_code == ErrorCodes.none:
                        break
                else:
                    self._evict_dead_client(combo_key)
            await asyncio.sleep(delay)

    async def log_status_task(self, retry_limit: int = 5) -> None:
        """Drain ``status_q``: fold into the model, fan out, drive the queues.

        This is the server's status spine, not a logger. Every status message
        an action emits arrives here, and three separate things depend on it:
        ``actionservermodel`` is how ``/get_status`` and the estop path see
        the server's own state; subscribers (the orchestrator above all)
        learn an action finished only from the fan-out; and the endpoint /
        unified queues are drained *here*, on the transition that freed the
        endpoint. Without this loop an orchestrated run dispatches its first
        action and then waits forever, with the action itself completing
        normally.
        """
        LOGGER.info(f"{self.server.server_name} status log task created.")

        try:
            async for status_msg in self.status_q.subscribe():
                if status_msg.action_name not in self.actionservermodel.endpoints:
                    # an endpoint became available
                    self.actionservermodel.endpoints[status_msg.action_name] = (
                        EndpointModel(endpoint_name=status_msg.action_name)
                    )
                self.actionservermodel.endpoints[
                    status_msg.action_name
                ].active_dict.update({status_msg.action_uuid: status_msg})
                self.actionservermodel.last_action_uuid = status_msg.action_uuid

                # sort the status (nonactive_dict is empty at this point)
                self.actionservermodel.endpoints[status_msg.action_name].sort_status()
                LOGGER.info(
                    f"log_status_task sending status {status_msg.action_status} for "
                    f"action {status_msg.action_name} with uuid "
                    f"{status_msg.action_uuid} on "
                    f"{status_msg.action_server.disp_name()} to subscribers "
                    f"({self.status_clients})."
                )
                if len(self.status_clients) == 0 and self.orch_key is not None:
                    await self.attach_client(
                        self.orch_key, self.orch_host, self.orch_port
                    )

                for combo_key in self.status_clients.copy():
                    client_servkey, client_host, client_port = combo_key
                    LOGGER.debug(
                        f"log_status_task trying to send status to {client_servkey}."
                    )
                    success = False
                    for _ in range(retry_limit):
                        response, error_code = await self.send_statuspackage(
                            action_name=status_msg.action_name,
                            client_servkey=client_servkey,
                            client_host=client_host,
                            client_port=client_port,
                        )
                        if response and error_code == ErrorCodes.none:
                            success = True
                            break

                    if success:
                        LOGGER.info(f"Pushed status message to {client_servkey}.")
                    else:
                        LOGGER.error(
                            f"Failed to push status message to {client_servkey} "
                            f"after {retry_limit} attempts."
                        )
                        self._evict_dead_client(combo_key)
                    # Per-client pacing, as legacy had. It yields to the event
                    # loop (C4a): a blocking sleep here froze every coroutine
                    # on the server for 0.3 s per client per status.
                    await asyncio.sleep(0.3)

                # delete errored and finished statuses only after every
                # subscriber has been sent them
                self.actionservermodel.endpoints[
                    status_msg.action_name
                ].clear_finished()
                LOGGER.debug("all log_status_task messages sent.")

                await self.drain_endpoint_queues(status_msg)

            LOGGER.info("log_status_task done.")

        except Exception as e:
            tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            LOGGER.error(f"status logger task was cancelled with error: {repr(e), tb,}")

    async def drain_endpoint_queues(self, status_msg) -> None:
        """Dispatch a queued action if the endpoint (or server) just freed up.

        Run after every status, and by ``ActionAdmission`` when it retires a
        raised handler's uuid locally. Serialized under ``drain_lock``, and the
        decision is made after the lock is taken: the dispatch awaits the whole
        relaunched action, so a second drain waits for it and then sees the
        endpoint busy or the queue empty.
        """
        async with self.drain_lock:
            active_nonqueued = {
                endpoint: [
                    auuid
                    for auuid, act in endmod.active_dict.items()
                    if not act.action_params.get("queued_on_actserv", False)
                    or act.action_params.get("queued_launch", False)
                ]
                for endpoint, endmod in self.actionservermodel.endpoints.items()
            }
            active_nq = [x for y in active_nonqueued.values() for x in y]

            if not self.server_params.get("allow_concurrent_actions", True):
                if len(self.local_action_queue) > 0 and not active_nq:
                    await self.process_unified_queue()
            else:
                if len(
                    self.endpoint_queues[status_msg.action_name]
                ) > 0 and not active_nonqueued.get(status_msg.action_name, []):
                    await self.process_endpoint_queue(status_msg)

    def stop_executor(self, executor_id: str) -> dict:
        """Legacy's spelling; the estop handler and clients both use it."""
        return self.stop_executor_by_id(executor_id)

    def stop_executor_by_id(self, executor_id: str) -> dict:
        """Signal one executor to stop its polling loop.

        Returns ``{"success": False}`` for an unknown id rather than raising:
        the orchestrator calls this during teardown, when an executor may
        already have finished on its own.
        """
        # The value is the SESSION, not the Executor: action_loop_task
        # registers `base.executors[exec_id] = self.active`, and the session is
        # what carries stop_action_task.
        session = self.executors.get(executor_id)
        if session is None:
            LOGGER.warning(f"no running executor '{executor_id}' to stop")
            return {"success": False, "executor_id": executor_id}
        session.stop_action_task()
        return {"success": True, "executor_id": executor_id}

    async def estop_actives(self) -> list:
        """Finalize every in-flight action with ``estopped`` status.

        Iterates the live session registry, so an idle server estops with nothing
        to finalize, which is what an idle legacy server does too.

        Each action is marked estopped (``set_estop`` is synchronous) and then the
        whole session is finished, which moves it out of ``actives``. The executor
        stop that precedes this in ``/estop`` cannot stand in for the finish: an
        action with no executor (a MOTOR ``move``) has nothing to stop, and a
        stopped executor's own finish is not guaranteed to run.

        Returns:
            The finalized ``action_uuid`` strings.
        """
        finalized = []
        for session in list(self.actives.values()):
            try:
                for action in session.action_list:
                    if HloStatus.estopped not in action.action_status:
                        session.set_estop(action=action)
                # ``finish(None)`` is the session's finish-all; the finalizer's
                # ``finish_all`` is exactly this call.
                await session.finish()
                finalized.extend(str(a.action_uuid) for a in session.action_list)
            except Exception:
                LOGGER.error(
                    "error finalizing an active action during estop", exc_info=True
                )
        return finalized

    # -- route registration --------------------------------------------------

    def _register_middleware(self) -> None:
        """Serialize colliding action POSTs, and pass everything else through.

        **Nothing in a route diff sees this.** Serialized and concurrent
        execution both return 200; only the interleaving differs, and on a
        station that difference is two actions driving one instrument at once.

        The decision itself lives in :class:`ActionAdmission`, shared with the
        RPC fast path (``rpc_dispatcher.admit``) so the two transports cannot
        disagree. In the order legacy checks them:

        1. a uuid this server already took -- answer with its existing record, or,
           if the original is still running, wait for it and answer with its
           result (a failed original re-runs, see :class:`ActionAdmission`);
        2. the endpoint is idle, or the caller said ``no_wait``, or this is
           already a requeued launch -- run it;
        3. the server disallows concurrency and *any* endpoint is busy -- park
           it on the unified queue;
        4. this endpoint is busy -- park it on that endpoint's queue.

        A parked action is answered 200 with its own action dict, not held
        open: the caller gets a real action uuid to track, and
        ``process_endpoint_queue`` redispatches it when the endpoint frees.
        """
        from fastapi.encoders import jsonable_encoder
        from starlette.requests import Request
        from starlette.responses import JSONResponse, Response

        server_key = self.server_key
        self.admission = ActionAdmission(self)

        async def _rpc_admit(
            method: str, args: dict, dispatch_id: Optional[str] = None
        ):
            if not method.startswith(f"{server_key}/"):
                return None
            action_dict = args.get("action")
            return await self.admission.admit(
                method.split("/")[-1],
                action_dict if isinstance(action_dict, dict) else {},
                {k: v for k, v in args.items() if k != "action"},
                "rpc",
                dispatch_id,
            )

        def _rpc_forget(method: str, args: dict, release: bool = False) -> None:
            action_dict = args.get("action")
            if method.startswith(f"{server_key}/") and isinstance(action_dict, dict):
                self.admission.forget(action_dict, release=release)

        def _rpc_resolve(method: str, args: dict, result) -> None:
            action_dict = args.get("action")
            if method.startswith(f"{server_key}/") and isinstance(action_dict, dict):
                self.admission.resolve(action_dict, result)

        self.rpc_dispatcher.admit = _rpc_admit
        self.rpc_dispatcher.resolve = _rpc_resolve
        self.rpc_dispatcher.forget = _rpc_forget

        @self.middleware("http")
        async def app_entry(request: Request, call_next):
            """Queue colliding action POSTs; pass everything else through."""
            endpoint = request.url.path.strip("/").split("/")[-1]
            is_action_post = (
                request.url.path.strip("/").startswith(f"{server_key}/")
                and request.method == "POST"
            )

            if request.method == "HEAD":
                # The endpoint checker probes with session.head(); without this
                # a liveness probe gets 405 and reads the server as unhealthy.
                LOGGER.debug("got HEAD request in middleware")
                return Response()

            if not is_action_post:
                return await call_next(request)

            # Bodyless POSTs (``/estop`` takes only a query param) are valid.
            body_dict = json.loads(await request.body() or b"{}")
            action_dict = body_dict.get("action", {})
            try:
                held = await self.admission.admit(
                    endpoint,
                    action_dict,
                    {**request.query_params, **request.path_params},
                    "http",
                    request.headers.get("x-helao-dispatch-id"),
                )
            except ActionFailed as e:
                return Response(str(e), status_code=500)
            if held is not None:
                # An RPC original's result may hold UUIDs, datetimes, Paths.
                return JSONResponse(jsonable_encoder(held))
            try:
                response = await call_next(request)
                if response.status_code >= 400:
                    self.admission.forget(action_dict)
                    return response
                if not action_dict.get("action_uuid"):
                    return response
                # Repeats of this uuid wait on the handler's result, so read
                # the body once and rebuild the response from it.
                body = b"".join([c async for c in response.body_iterator])  # type: ignore[attr-defined]
            except BaseException:
                self.admission.forget(action_dict)
                raise
            try:
                self.admission.resolve(action_dict, json.loads(body))
            except ValueError:
                self.admission.resolve(action_dict, body.decode(errors="replace"))
            return Response(
                body,
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.media_type,
            )

    def _register_exception_handler(self) -> None:
        """E-stop in-flight work when an action route raises.

        An exception escaping an action endpoint means the driver is in an
        unknown state while hardware may still be moving. Legacy latches estop
        on every live action and stops every executor before letting FastAPI
        render the error; a bare 500 would leave both running.

        Scoped to this server's own action paths -- a raising private route
        (``/get_status`` and friends) must not estop the station.
        """
        from fastapi.exception_handlers import http_exception_handler
        from starlette.exceptions import HTTPException as StarletteHTTPException

        @self.exception_handler(StarletteHTTPException)
        async def custom_http_exception_handler(request, exc):
            """Estop live actions, then delegate to FastAPI's default."""
            if request.url.path.strip("/").startswith(f"{self.server_key}/"):
                LOGGER.error(f"Could not process request: {repr(exc)}")
                for _, session in list(self.actives.items()):
                    session.set_estop()
                # list() on both: stop_action_task only sets flags, but the
                # executor loop pops its own exec_id on completion, so a
                # concurrent finish would mutate these mid-iteration. Legacy
                # iterates them live -- an internal defect, invisible on disk
                # and on the wire, so it is fixed here rather than reproduced.
                for executor_id in list(self.executors):
                    self.stop_executor(executor_id)
            return await http_exception_handler(request, exc)

    def _loop_exception_handler(self, loop, context) -> None:
        """Log an exception that escaped a fire-and-forget task (legacy parity).

        Restores ``Base.myinit``/``Orch.myinit``'s
        ``aloop.set_exception_handler``, which no native host installed. HELAO
        fires a lot of work with ``create_task`` and never awaits it --
        ``move_dir`` on both finalize paths, the monitors, the dispatch loop
        -- and without this the traceback goes to asyncio's default handler,
        whose ``asyncio`` logger has no HELAO handler attached
        (``make_logger`` binds handlers to a *named* logger, never the root).
        The failure was therefore invisible in the server's own log and to
        email/webhook alerting.

        **Not named ``exception_handler``.** Legacy ``Base`` was a plain class
        held by the FastAPI app; a host IS the app, and Starlette already owns
        that name as the decorator :meth:`_register_exception_handler` uses.
        Shadowing it would silently disable the action-route estop handler.
        """
        LOGGER.error(f"Got exception from coroutine: {context}")
        exc = context.get("exception")
        # Guarded, unlike legacy: asyncio also calls this with no exception
        # ("Task was destroyed but it is pending!"), where legacy's
        # `exc.__traceback__` raised *inside* the handler and lost the report.
        if exc is not None:
            LOGGER.error(
                "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            )

    def _register_websockets(self) -> None:
        """Register the three broadcast channels.

        Encodings are the ``BaseAPI`` family's and are frozen (Amendment 2 §3):
        an ``ActionModel`` on ws_status, a ``DataPackageModel`` on
        ws_data, a ``{datalab: (value, epoch)}`` dict on ws_live. ``OrchHost``
        puts dicts under the same three names; converging the families would
        blank every subscriber of whichever one moved, with no error on either
        side.

        These do not appear in ``openapi.json``, so the surface gate cannot see
        them — they need their own connect-and-decode test.
        """

        async def _stream(publisher: WsPublisher, websocket: WebSocket) -> None:
            await publisher.connect(websocket)
            try:
                await publisher.broadcast(websocket)
            except (WebSocketDisconnect, ConnectionClosedOK):
                publisher.disconnect(websocket)

        @self.websocket("/ws_status")
        async def websocket_status(websocket: WebSocket):
            """Stream status updates until the client disconnects."""
            await _stream(self.status_publisher, websocket)

        @self.websocket("/ws_data")
        async def websocket_data(websocket: WebSocket):
            """Stream data packets until the client disconnects."""
            await _stream(self.data_publisher, websocket)

        @self.websocket("/ws_live")
        async def websocket_live(websocket: WebSocket):
            """Stream live-buffer values until the client disconnects."""
            await _stream(self.live_publisher, websocket)

    def _register_private_routes(self) -> None:
        """Register the eleven server-specific private routes.

        The set and their methods come from
        ``helao/hexagon/tests/checklists/_baseapi_system_surface.json``,
        captured live — not from the markdown checklist, which omitted eight
        routes and marked five GET.
        """

        @self.post("/get_config", tags=["private"])
        def get_config():
            """Return the world configuration dictionary."""
            return self.world_cfg

        @self.post("/hotreload_busy", tags=["private"])
        def hotreload_busy():
            """Report pending background work to the hot-reload idle gate.

            Opt-in via ``hotreload_busy_hook``; a server without one is never
            background-busy. **A raising hook reports busy**, so the watcher
            defers rather than restarting into an unknown state.
            """
            hook = self.hotreload_busy_hook
            if not callable(hook):
                return {"busy": False}
            try:
                return {"busy": bool(hook())}
            except Exception:
                return {"busy": True}

        @self.post("/get_status", tags=["private"])
        def get_status():
            """Return the action-server status with driver status appended."""
            status_dict = self.actionservermodel.model_dump()
            driver_status = "not_implemented"
            if isinstance(self.poller, DriverPoller):
                driver_status = DriverStatus.ok
            elif isinstance(self.driver, HelaoDriver):
                try:
                    driver_status = self.driver.get_status().status
                except Exception:
                    # A driver that is not connected is a *reportable state*,
                    # not a server fault. It raises here during teardown --
                    # shutdown() disconnects while the orchestrator's heartbeat
                    # is still polling -- and the 500 that used to result came
                    # back as text/plain, which the caller could not decode, so
                    # a routine status poll ended in a stack trace on both
                    # servers and a 30 s retry sleep on the orchestrator.
                    LOGGER.info(
                        "driver could not report status; reporting it as unknown",
                        exc_info=True,
                    )
                    driver_status = "unknown"
            status_dict["_driver_status"] = driver_status
            return status_dict

        @self.post("/attach_client", tags=["private"])
        async def attach_client(
            client_servkey: str, client_host: str, client_port: int
        ):
            """Subscribe a remote client to this server's status updates."""
            return await self.attach_client(client_servkey, client_host, client_port)

        @self.post("/detach_client", tags=["private"])
        async def detach_client(
            client_servkey: str, client_host: str, client_port: int
        ):
            """Remove a client from this server's status subscribers."""
            return await self.detach_client(client_servkey, client_host, client_port)

        @self.post("/stop_executor", tags=["private"])
        def stop_executor(executor_id: str):
            """Signal one executor to stop its polling loop."""
            return self.stop_executor_by_id(executor_id)

        @self.post("/endpoints", tags=["private"])
        def get_all_urls():
            """Return the endpoints registered on this server."""
            return self.fast_urls

        @self.post("/get_lbuf", tags=["private"])
        def get_lbuf():
            """Return the live buffer's current contents."""
            return self.live_buffer

        @self.post("/list_executors", tags=["private"])
        async def list_executors():
            """Return the ids of every running executor."""
            return list(self.executors.keys())

        @self.post("/resend_active", tags=["private"])
        async def resend_active(action_uuid: str):
            """Return the most recent active action, or a fresh one if none."""
            recent = [entry for _, entry in self.last_10_active]
            if recent:
                return recent[0].action.as_dict()
            return Action(action_uuid=action_uuid).as_dict()

        @self.post("/shutdown", tags=["private"])
        async def post_shutdown():
            """Trigger the shutdown handler over HTTP."""
            await self.shutdown()

    def version_payload(self) -> dict:
        """Code identity of this process for the /versions route."""
        import inspect

        from helao.helpers.version_info import base_payload, file_commit

        drivers = []
        for cls in self._driver_classes or []:
            try:
                f = inspect.getfile(cls)
            except (TypeError, OSError):
                continue
            drivers.append({"class": cls.__name__, **file_commit(f)})
        return {
            **base_payload(
                self.server_key,
                self.server_cfg.get("group", ""),
                self.server_module_file,
            ),
            "drivers": drivers,
        }

    def _register_utility_routes(self) -> None:
        """Register the five debug endpoints shared with the orchestrator.

        Reimplemented here rather than imported from
        ``base_api._register_utility_endpoints``: the host must not import the
        engine it replaces, and these are five short handlers.
        """

        @self.post("/loaded_modules", tags=["private"])
        def loaded_modules():
            """Return ``{repo_file_path: sha1}`` for every repo module imported.

            The hot-reload watcher intersects a pulled commit's changed files
            with this set to decide whether this server must restart, and uses
            the hashes to confirm the on-disk file differs from what was loaded.
            Pure read; safe to call anytime.
            """
            return loaded_repo_modules()

        @self.post("/versions", tags=["private"])
        async def versions():
            """Return this server's code identity for the Reflex /versions page.

            hlo_version, process start time, repo HEADs on this host, and
            commit hash/date/modified for the server module and each driver
            module (orchestrators add their experiment/sequence libraries).
            Paths are repo-relative; no config or environment is returned.
            """
            return await asyncio.to_thread(self.version_payload)

        @self.post("/_raise_exception", tags=["private"])
        def _raise_exception():
            """Raise a synchronous test exception for error-recovery debugging."""
            raise Exception("test exception for error recovery debugging")

        @self.post("/_raise_async_exception", tags=["private"])
        async def _raise_async_exception():
            """Schedule a coroutine that raises after a 10-second delay."""

            async def sleep_then_error():
                print(f"Start time: {time.time()}")
                await asyncio.sleep(10)
                print(f"End time: {time.time()}")
                raise Exception("test async exception for error recovery debugging")

            asyncio.get_running_loop().create_task(sleep_then_error())
            return True

        @self.post("/test_alert", tags=["private"])
        async def test_alert():
            """Emit a test alert through the HELAO logger."""
            try:
                LOGGER.alert("TEST ALERT: this is a test alert.")
                return True
            except Exception:
                LOGGER.error("Failed to trigger alert.")
                return False

        @self.post("/test_receive", tags=["private"])
        async def test_receive(text: Annotated[str, Body(..., embed=True)]):
            """Echo ``text`` to the logger at INFO level."""
            try:
                LOGGER.info("TEST RECEIVE: " + text)
                return True
            except Exception:
                LOGGER.error("Failed to trigger receive: " + text)
                return False

    def _register_estop_route(self, server_key: str) -> None:
        """Register ``/{server_key}/estop``.

        Does **not** fabricate a placeholder estop action: an idle server writes
        no artifact, and the estop is recorded through the ``*_status`` fields of
        whatever was actually running.
        """

        @self.post(f"/{server_key}/estop", tags=["action"])
        async def estop(switch: bool = True):
            """Latch (or release) E-STOP; on latch, stop executors and finalize actives."""
            driver_estop = getattr(self.driver, "estop", None)
            driver_resp = None
            if driver_estop is not None and callable(driver_estop):
                # A driver that raises (one unplugged axis) must not stop the
                # latch, the executor stop or the finalization below: those are
                # the parts of an E-STOP that do not depend on the hardware.
                # ``wait_for`` only bounds an *awaiting* driver (a wedged COM
                # thread, a stuck executor future). It cannot interrupt a
                # synchronous blocking call made on the loop itself; that is
                # accepted.
                try:
                    driver_resp = await asyncio.wait_for(
                        driver_estop(switch=switch), ESTOP_DRIVER_TIMEOUT_S
                    )
                except asyncio.TimeoutError:
                    LOGGER.error(
                        f"driver estop on {server_key} timed out after "
                        f"{ESTOP_DRIVER_TIMEOUT_S}s; latching without it"
                    )
                    driver_resp = {"error": "timeout"}
                except Exception as e:
                    LOGGER.exception("driver estop failed")
                    driver_resp = {"error": repr(e)}
            self.actionservermodel.estop = switch
            estopped: list = []
            # Only a latch ends work. Release must leave alone whatever started
            # after the E-STOP (background batch/analysis actions), which
            # finalizing as estopped would kill.
            if switch:
                for executor_id in list(self.executors):
                    self.stop_executor_by_id(executor_id)
                estopped = await self.estop_actives()
            # Latch or release, tell every subscriber with the full model:
            # only a latch that ends an active action sends any status, so an
            # idle latch and every release would otherwise leave subscribers
            # (a MicroOrch runner) on the old estop value. Background: an
            # unreachable subscriber must not delay this response.
            push = asyncio.get_running_loop().create_task(self._push_full_model())
            self._estop_pushes.add(push)
            push.add_done_callback(self._estop_pushes.discard)
            LOGGER.info(
                f"E-STOP {'latch' if switch else 'release'} on {server_key}: "
                f"driver={driver_resp!r}, estopped_actions={estopped}"
            )
            return {
                "estop": switch,
                "estopped_actions": estopped,
                "driver": driver_resp,
            }

    def start_reconcile(self) -> None:
        """Run :meth:`reconcile_interrupted` as a background task.

        Not awaited by startup: the pass reads yml files and may wait on the
        syncer, and neither may delay the server coming up. A task, not a
        bounded await, because there is nothing a request could need from it.
        """
        assert self.aloop is not None
        if not self._lock_server_key():
            LOGGER.warning(
                f"Another process holds the {self.server_key} lock; skipping "
                "reconcile of interrupted actions (that server may be live)."
            )
            return
        self.reconcile_task = self.aloop.create_task(self.reconcile_interrupted())
        self.reconcile_task.add_done_callback(self._log_reconcile_result)

    @staticmethod
    def _log_reconcile_result(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            LOGGER.error(
                "Reconcile of interrupted actions failed.",
                exc_info=task.exception(),
            )

    def _lock_server_key(self) -> bool:
        """Take a per-key exclusive OS lock for the process lifetime.

        uvicorn runs startup before it binds, so a second process for a live
        key would reconcile that key's *live* actions before dying on the
        port. The lock lives in STATES and is released by the OS at exit.
        Returns False when another process holds it.
        """
        states_root = self.helaodirs.states_root
        if not states_root:
            return True
        os.makedirs(states_root, exist_ok=True)
        f = open(
            os.path.join(states_root, f"action_host_{self.server_key}.lock"), "a+b"
        )
        try:
            if sys.platform == "win32":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._key_lock = f
        return True

    def _unlock_server_key(self) -> None:
        f, self._key_lock = getattr(self, "_key_lock", None), None
        if f is not None:
            f.close()  # closing releases the flock / byte-range lock

    async def reconcile_interrupted(self) -> list[str]:
        """Finish the actions an earlier process of this server left ``active``.

        Every ``active`` action in this server's own run-state journal at
        startup is stale: one process per server key, and the launcher refuses
        to start over live members. Their ``-act.yml`` still reads ``active``
        because shutdown never touches ``self.actives``, and the syncer will
        not ship a parent experiment with such a child. Each record is set to
        ``[finished, errored]`` (an already-terminal yml, i.e. a finish whose
        fire-and-forget ``move_dir`` was lost, is not rewritten) and then
        handed off exactly as the finalizer does, through ``move_dir``.

        Never broadcasts on ``status_q``: the orchestrator must not see this
        as a live error. Never raises: a record that cannot be read is logged
        and left in the journal for the next start. An unreachable syncer is
        logged too; its startup sweep picks the finished yml up. Idempotent:
        ``move_dir`` evicts the journal entry, so a second pass finds nothing.
        Only this server's actions are touched; the orchestrator's own
        experiment and sequence records are out of scope.

        Returns:
            The uuids reconciled or evicted by this pass.
        """
        journal = self.run_journal
        if journal is None:
            return []
        try:
            stale = journal.working_set()
        except Exception:
            LOGGER.warning(
                "Cannot reconcile interrupted actions: run-state journal unreadable.",
                exc_info=True,
            )
            return []
        # An action admitted since startup is live, not stale.
        live = {str(k) for k in self.actives} | {str(k) for k in self.history}
        done: list[str] = []
        for uuid, rec in stale.items():
            # The journal file is shared with any other writer of this key (the
            # syncer journals UNSYNCED lines in runstate_SYNC): only `active`
            # action entries are interrupted-run candidates.
            if (
                rec.get("kind") != "action"
                or rec.get("state") != ACTIVE
                or uuid in live
            ):
                continue
            try:
                if await self._reconcile_one(uuid, rec):
                    done.append(uuid)
            except Exception:
                LOGGER.warning(
                    f"Could not reconcile interrupted action {uuid} "
                    f"({rec.get('path')}); leaving it for the next start.",
                    exc_info=True,
                )
        return done

    async def _reconcile_one(self, uuid: str, rec: dict) -> bool:
        """Reconcile one stale journal entry; see :meth:`reconcile_interrupted`."""
        act_dir = os.path.join(str(self.helaodirs.root), rec["path"])
        action = None
        for yml in meta_glob(act_dir, "act"):
            candidate = Action.model_validate(read_meta(yml))
            if str(candidate.action_uuid) == uuid:
                action = candidate
                break
        assert self.run_journal is not None
        if action is None:
            LOGGER.warning(
                f"Interrupted action {uuid}: no -act record in {act_dir}; "
                "evicting its journal entry."
            )
            self.run_journal.append(uuid, "action", "done", rec["path"])
            return True
        if str(action.action_server.server_name) != str(self.server.server_name):
            LOGGER.debug(
                f"Skipping action {uuid}: owned by server "
                f"{action.action_server.server_name}, not {self.server.server_name}."
            )
            return False
        if action.experiment_output_dir is None:
            # Not persisted in the yml, but move_dir derives the record's path
            # from it (get_action_dir); the action dir's parent is that value.
            action.experiment_output_dir = Path(str(action.action_output_dir)).parent
        if HloStatus.active in action.action_status:
            action.replace_action_status(HloStatus.active, HloStatus.finished)
            self._register_present_files(action, act_dir)
            if action.action_finished_timestamp is None:
                mtimes = [
                    os.path.getmtime(p)
                    for p in Path(act_dir).rglob("*")
                    if p.is_file() and not p.name.startswith(".")
                ]
                action.action_finished_timestamp = (
                    datetime.fromtimestamp(max(mtimes))
                    if mtimes
                    else set_time(offset=self.ntp_offset)
                )
            action.error_code = ErrorCodes.critical_error
            if HloStatus.errored not in action.action_status:
                action.append_action_status(HloStatus.errored)
            action.set_output(
                error_message=(
                    "The action server stopped while the action was running; the "
                    "record was reconciled at the next server startup."
                )
            )
            await self.write_act(action, reason="reconcile_interrupted")
            LOGGER.warning(f"Reconciled interrupted action {uuid} ({act_dir}).")
        try:
            await move_dir(action, base=self)
        except Exception:
            # yml_finisher catches only TimeoutError, so a refused connection
            # (syncer not up yet) raises. The journal entry is already evicted
            # and the yml is finished: the syncer's startup sweep finds it.
            LOGGER.warning(
                f"Syncer handoff failed for reconciled action {uuid}; the "
                "syncer's startup sweep will pick it up.",
                exc_info=True,
            )
        return True

    def _register_present_files(self, action: Action, act_dir: str) -> None:
        """Register the data files on disk in ``action.files``.

        The yml written at action start has ``files: []``; the finalizer fills
        it in memory, which an interrupted run never reached. The syncer ships
        only registered files, so without this the partial data is dropped.
        Skips what the finalizer never registers: records (``.json``/``.yml``),
        data headers (``.meta.json``), locks, staging and other dotfiles.
        ``data_keys`` and sample labels are unknown here.
        """
        known = {str(f.file_name) for f in action.files}
        for path in sorted(Path(act_dir).rglob("*")):
            if (
                not path.is_file()
                or path.name.startswith(".")
                or path.suffix in (".yml", ".lock", ".tmp", ".prg")
                or path.name.endswith(HEADER_SUFFIX)
                or meta_kind(path) is not None
            ):
                continue
            name = _relative_file_name(str(path), act_dir)
            if name in known:
                continue
            is_hlo = path.suffix in (".hlo", DATA_SUFFIX)
            if is_hlo:
                file_type = f"{self.server_key.lower()}_helao__file"
            elif path.suffix == ".csv":
                file_type = "aux__csv"
            else:
                file_type = "helao__file"
            action.files.append(
                FileInfo(
                    file_type=file_type,
                    file_name=name,
                    action_uuid=action.action_uuid,
                    run_use=action.run_use,
                    nosync=bool(is_hlo and not action.sync_data),
                )
            )

    def _register_lifecycle_hooks(self) -> None:
        """Register startup (drivers, poller, dyn_endpoints) and shutdown."""

        @self.on_event("startup")
        def startup_event():
            """Construct drivers, the poller, the fault dir, and late routes."""
            # Captured here rather than at __init__: there is no running loop
            # until the app starts, and the executor runner needs this one.
            self.aloop = asyncio.get_running_loop()
            self.aloop.set_exception_handler(self._loop_exception_handler)
            if self.root_dir is not None:
                self.fault_dir = os.path.join(self.root_dir, "FAULTS")
                os.makedirs(self.fault_dir, exist_ok=True)
                self.fault_file = open(
                    os.path.join(self.fault_dir, f"{self.server_key}_faults.txt"),
                    "a",
                    encoding="utf-8",
                )
                faulthandler.enable(self.fault_file)

            if self._driver_classes:
                Drivers = namedtuple(
                    "Drivers", [d.__name__ for d in self._driver_classes]
                )
                built = {}
                for i, driver_class in enumerate(self._driver_classes):
                    # Dual convention, permanent (spec §4): a HelaoDriver takes
                    # its config; anything else takes the host. The test
                    # deployment's sims are bare helpers by standing decision,
                    # so this is not a migration stopgap.
                    if issubclass(driver_class, HelaoDriver):
                        inst = driver_class(config=self.server_params)
                        inst._base_hook = self
                        if driver_class.connect_on_startup:
                            name = driver_class.__name__
                            try:
                                resp = inst.connect()
                            except (
                                Exception
                            ) as exc:  # start with the driver disconnected
                                LOGGER.error(
                                    f"{name}.connect() at startup raised; "
                                    "continuing with the driver disconnected",
                                    exc_info=True,
                                )
                                LOGGER.alert(
                                    f"{self.server_key}: {name}.connect() at startup "
                                    f"raised {exc!r}"
                                )
                            else:
                                LOGGER.info(
                                    f"{name}.connect() at startup: "
                                    f"response={getattr(resp, 'response', None)} "
                                    f"status={getattr(resp, 'status', None)}"
                                )
                        if i == 0 and self._poller_class is not None:
                            self.poller = self._poller_class(
                                inst, self.server_cfg.get("polling_time", 0.1)
                            )
                            self.poller._base_hook = self
                    else:
                        inst = driver_class(self)
                    built[driver_class.__name__] = inst
                self.drivers = Drivers(**built)
                self.driver = self.drivers[0]

            # Endpoint status registration also invokes dyn_endpoints, so it
            # replaces the direct call: registering before late routes exist
            # would leave them unmonitored and unqueueable.
            self.dyn_endpoints_init()

            # The three background loops. Started here rather than in
            # __init__ for the same reason aloop is captured here: they are
            # tasks, and there is no running loop until the app starts.
            self.bufferer = self.aloop.create_task(self.live_buffer_task())
            self.status_logger = self.aloop.create_task(self.log_status_task())
            if self.server_cfg.get("regular_update", False):
                regular_delay = self.server_cfg.get("regular_update_delay", 10)
                self.regular_updater = self.aloop.create_task(
                    self.regular_status_task(regular_delay)
                )
            self.start_reconcile()

        @self.on_event("shutdown")
        async def shutdown_event():
            """Shut the host down and run the driver's shutdown hooks."""
            await self.shutdown()

    async def shutdown(self) -> dict:
        """Run :meth:`_shutdown_once` once; every later or concurrent call awaits it.

        A group stop reaches each host twice: the launcher's ``POST /shutdown``,
        then uvicorn's lifespan ``shutdown`` event when the process is
        signalled. Running the driver hooks again sent a second safe-state
        command to already-closed ports -- the Alicat MFCs re-ran
        ``hold_valve_closed`` on closed serial ports, raising out of the
        lifespan hook (to the console, not the log) and adding ~2.5 s per MFC
        server to every Ctrl-X. Shielded, so a cancelled ``/shutdown`` request
        cannot leave the drivers half shut down.
        """
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.ensure_future(self._shutdown_once())
        else:
            LOGGER.info("action shutdown already ran; not repeating driver hooks")
        return await asyncio.shield(self._shutdown_task)

    async def _shutdown_once(self) -> dict:
        """Stop the poller, run driver shutdown hooks, close the fault log.

        The poller stops **before** the driver disconnects: it loops on
        ``while True`` and is not otherwise cancelled, so a poll after
        ``disconnect()`` calls ``get_data()`` on a dead handle and spams errors
        until process exit.
        """
        LOGGER.info("action shutdown")
        if isinstance(self.poller, DriverPoller):
            LOGGER.info("stopping driver poller before disconnect")
            await self.poller.stop()

        # Subscribers before drivers, producers before consumers: the poller
        # is already stopped, so nothing new reaches the queues, and the
        # relays get their turn to unwind before the loops are cancelled.
        await self.detach_subscribers()
        for task in (
            self.status_logger,
            self.bufferer,
            self.regular_updater,
            getattr(self, "reconcile_task", None),
        ):
            if task is not None:
                task.cancel()
        self._unlock_server_key()

        # Close the fan-out queues so every /ws_* subscriber breaks out of its
        # iterator and the endpoint returns. Without this the sockets stay open
        # with nothing left to send, uvicorn waits the whole
        # timeout_graceful_shutdown (5 s, fast_launcher.py) and then cancels
        # them -- which is the "Cancel N running task(s), timeout graceful
        # shutdown exceeded" line and the ASGI traceback under it. Only the
        # POST /shutdown path can do this in time; uvicorn runs the lifespan
        # shutdown event *after* it has already cancelled, so on the signal
        # path WsPublisher.broadcast's own cancel handler is what keeps the
        # log clean.
        for queue in (self.status_q, self.data_q, self.live_q):
            await queue.close()

        retvals: dict = {}
        shutdown = getattr(self.driver, "shutdown", None)
        async_shutdown = getattr(self.driver, "async_shutdown", None)
        # A raising hook must not abort teardown: a driver whose startup connect
        # raised is still hosted, and its hooks may fail on the closed device.
        # The remaining hook and the fault-file close below always run.
        retvals["shutdown"] = None
        if callable(shutdown):
            try:
                retvals["shutdown"] = shutdown()
            except Exception:
                LOGGER.error("driver shutdown() raised; continuing", exc_info=True)
        retvals["async_shutdown"] = None
        if callable(async_shutdown):
            try:
                retvals["async_shutdown"] = await async_shutdown()
            except Exception:
                LOGGER.error(
                    "driver async_shutdown() raised; continuing", exc_info=True
                )

        if self.fault_file is not None:
            faulthandler.disable()
            self.fault_file.close()
            self.fault_file = None
        return retvals
