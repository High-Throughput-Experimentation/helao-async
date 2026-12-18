"""Orchestrator-access backend for the Bokeh operator UI.

The :class:`BokehOperator` UI talks only to a :class:`RemoteBackend`, which
drives a remote orchestrator (``OrchHost``) over its
HTTP/RPC endpoints and its status WebSocket.

List/state methods return *normalized plain dicts* so the UI never has to
branch on object-vs-JSON. See the method docstrings for the contract.
"""

import asyncio
import threading
from typing import Optional

from helao.core.error import ErrorCodes
from helao.helpers import helao_logging as logging
from helao.helpers.dispatcher import async_private_dispatcher
from helao.helpers.import_autolibs import import_autolibs
from helao.helpers.ws_utils import WsSubscriber as Wss

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER


_SEQ_KEYS = [
    "sequence_name",
    "sequence_label",
    "sequence_uuid",
    "campaign_name",
    "campaign_uuid",
]
_EXP_KEYS = ["experiment_name", "experiment_uuid"]


def _page(limit: Optional[int], offset: int) -> dict:
    """Query params for a paged listing endpoint.

    ``limit`` is **omitted** rather than sent as ``None`` when the caller wants
    everything: these go out as query parameters, where a ``None`` would arrive
    as the string ``"None"`` and fail the endpoint's ``int`` coercion. Omitting
    it lets the endpoint's own ``None`` default mean "the whole queue".
    """
    params = {"offset": offset}
    if limit is not None:
        params["limit"] = limit
    return params


#: ``import_autolibs``' cache check is unlocked, so the Bokeh prewarm thread and
#: the first page load (on the loop) would each miss it and execute every
#: library module. The factory is synchronous, so a first load that overlaps the
#: prewarm waits here for the warm cache rather than importing a second time.
_LIBS_LOCK = threading.Lock()


def import_operator_libraries(world_cfg: dict, helaodirs) -> tuple:
    """``(experiment_lib, experiment_codehash, sequence_lib, sequence_codehash)``.

    Blocking the first time: it imports every library module the config names.
    ``import_autolibs`` caches the result per process, so both operator UIs call
    this in a worker thread at startup (``prewarm``) and every later backend
    build hits the cache.
    """
    with _LIBS_LOCK:
        exp_lib, exp_hash, _ = import_autolibs(
            world_config_dict=world_cfg,
            lib_dir=None,
            user_lib_dir=helaodirs.user_exp,
            lib_type="experiment",
        )
        seq_lib, seq_hash, _ = import_autolibs(
            world_config_dict=world_cfg,
            lib_dir=None,
            user_lib_dir=helaodirs.user_seq,
            lib_type="sequence",
        )
    return exp_lib, exp_hash, seq_lib, seq_hash


class RemoteBackend:
    """Backend that drives a remote orchestrator over its HTTP endpoints.

    Libraries are loaded locally (identical config -> identical libs as the
    orch), so param panels and sequence unpacking run in-process; all queue
    reads and control go over HTTP/RPC. Live refresh comes from the orch's
    ws_status WebSocket plus a slow poll safety net.
    """

    def __init__(self, vis, orch_key: Optional[str] = None, poll_interval: float = 5.0):
        self.vis = vis
        self.world_cfg = vis.world_cfg
        self.orch_key = orch_key or self._detect_orch_key(vis.world_cfg)
        srv = vis.world_cfg["servers"][self.orch_key]
        self.host = srv["host"]
        self.port = srv["port"]
        self.poll_interval = poll_interval
        self._dispatch = async_private_dispatcher

        (
            self.experiment_lib,
            self.experiment_codehash,
            self.sequence_lib,
            self.sequence_codehash,
        ) = import_operator_libraries(vis.world_cfg, vis.helaodirs)
        self._step_flags = {"actions": False, "experiments": False, "sequences": False}
        self._wss = None
        self._ws_task = None
        self._poll_task = None
        self._prime_task = None

    @staticmethod
    def _detect_orch_key(world_cfg) -> str:
        orch_keys = [
            k
            for k, v in world_cfg["servers"].items()
            if v.get("group") == "orchestrator"
        ]
        if not orch_keys:
            raise ValueError("RemoteBackend: no group:orchestrator server in config")
        return orch_keys[0]

    async def _call(self, endpoint, params_dict=None, json_dict=None, strict=False):
        resp, err = await self._dispatch(
            self.orch_key,
            self.host,
            self.port,
            endpoint,
            params_dict=params_dict or {},
            json_dict=json_dict or {},
        )
        if err != ErrorCodes.none:
            LOGGER.warning(f"RemoteBackend {endpoint} failed: {err}")
            if strict:
                raise RuntimeError(f"{endpoint} failed: {err}")
            return None
        return resp

    def unpack_sequence(self, sequence_name, sequence_params):
        """Expand a library sequence into a list of planned Experiment models."""
        return self.sequence_lib[sequence_name](**sequence_params)

    def get_step_flags(self):
        """Return {'actions': bool, 'experiments': bool, 'sequences': bool}."""
        return dict(self._step_flags)

    async def set_step_flag(self, kind, value):
        """Set one step-through flag ('actions'|'experiments'|'sequences')."""
        resp = await self._call(
            "set_step_flag", params_dict={"kind": kind, "value": value}
        )
        # Only trust the local cache if the orch accepted the change. _call
        # returns None on failure; without this guard the cached flag would
        # drift from the orch's true state on a failed RPC (e.g. mid-restart).
        if resp is not None:
            self._step_flags[kind] = bool(value)

    async def list_sequences(self, limit: Optional[int] = None, offset: int = 0):
        """One page of the sequence queue; ``limit=None`` is the whole queue."""
        resp = (
            await self._call("list_sequences", params_dict=_page(limit, offset)) or []
        )
        return [{k: row.get(k) for k in _SEQ_KEYS} for row in resp]

    async def list_experiments(self, limit: Optional[int] = None, offset: int = 0):
        """One page of the experiment queue; ``limit=None`` is the whole queue."""
        resp = (
            await self._call("list_experiments", params_dict=_page(limit, offset)) or []
        )
        return [{k: row.get(k) for k in _EXP_KEYS} for row in resp]

    async def list_actions(self, limit: Optional[int] = None, offset: int = 0):
        """One page of the action queue; ``limit=None`` is the whole queue."""
        resp = await self._call("list_actions", params_dict=_page(limit, offset)) or []
        out = []
        for row in resp:
            srv = row.get("action_server")
            if isinstance(srv, dict):
                # Reconstruct MachineModel.disp_name() ("server@machine") so the
                # actions table matches the orch's a.action_server.disp_name().
                server_name = srv.get("server_name")
                machine_name = srv.get("machine_name")
                srv_name = (
                    f"{server_name}@{machine_name}" if machine_name else server_name
                )
            else:
                srv_name = srv
            out.append(
                {
                    "action_name": row.get("action_name"),
                    "action_server": srv_name,
                    "action_uuid": row.get("action_uuid"),
                }
            )
        return out

    async def get_queue_object(self, kind, idx):
        resp = await self._call(
            "get_queue_object", params_dict={"kind": kind, "idx": idx}
        )
        return resp or {}

    async def get_object(self, kind, uuid):
        """One experiment or action by uuid (``/get_object``), or ``None``.

        ``None`` covers both "not found" and "orchestrator unreachable"; the
        /group info box shows the empty state either way.
        """
        return await self._call(
            "get_object", params_dict={"kind": kind, "uuid": str(uuid)}
        )

    async def get_histories(self):
        resp = await self._call("get_histories")
        return resp or {"action": [], "experiment": [], "sequence": []}

    async def get_history_page(
        self, kind: str, limit: Optional[int] = None, offset: int = 0
    ):
        """One newest-first page of one history container.

        Returns ``kind``, ``total``, ``offset`` and ``items``. Separate from
        :meth:`get_histories`, which returns all three containers whole.

        """
        params = _page(limit, offset)
        params["kind"] = kind
        resp = await self._call("get_history_page", params_dict=params)
        # An unreachable orchestrator reports an empty page rather than a
        # missing one, so the caller can assign it without a shape check. The
        # zero total is what collapses the pager instead of leaving it claiming
        # pages that cannot be fetched.
        return resp or {"kind": kind, "total": 0, "offset": 0, "items": []}

    async def get_status_summary(self):
        resp = await self._call("get_status_summary")
        return resp or {}

    async def get_orch_state(self):
        resp = await self._call("get_orch_state")
        return resp or {}

    async def add_sequence(self, sequence):
        return await self._call(
            "append_sequence",
            json_dict={"sequence": sequence.model_dump()},
            strict=True,
        )

    async def add_split_sequences(self, sequence):
        return await self._call(
            "append_split_sequences",
            json_dict={"sequence": sequence.model_dump()},
            strict=True,
        )

    async def prepend_sequences(self, sequences):
        return await self._call(
            "prepend_sequences",
            json_dict={"sequences": [s.model_dump() for s in sequences]},
            strict=True,
        )

    async def move_sequence(self, from_idx, to_idx):
        await self._call(
            "move_sequence", params_dict={"from_idx": from_idx, "to_idx": to_idx}
        )

    async def remove_sequence(self, idx):
        await self._call("remove_sequence", params_dict={"idx": idx})

    async def move_experiment(self, from_idx, to_idx):
        await self._call(
            "move_experiment", params_dict={"from_idx": from_idx, "to_idx": to_idx}
        )

    async def remove_experiment(self, idx):
        await self._call("remove_experiment", params_dict={"idx": idx})

    async def move_action(self, from_idx, to_idx):
        await self._call(
            "move_action", params_dict={"from_idx": from_idx, "to_idx": to_idx}
        )

    async def remove_action(self, idx):
        await self._call("remove_action", params_dict={"idx": idx})

    async def start(self, strict: bool = False):
        await self._call("start", strict=strict)

    async def stop(self, reset_run_id: bool = False, strict: bool = False):
        await self._call(
            "stop", params_dict={"reset_run_id": reset_run_id}, strict=strict
        )

    async def skip(self):
        await self._call("skip_experiment")

    async def estop(self, strict: bool = False):
        await self._call("estop_orch", strict=strict)

    async def clear_estop(self, strict: bool = False):
        await self._call("clear_estop", strict=strict)

    async def clear_sequences(self):
        await self._call("clear_sequences")

    async def clear_experiments(self):
        await self._call("clear_experiments")

    async def clear_actions(self):
        await self._call("clear_actions")

    def subscribe(self, on_change):
        """Register a callback fired whenever orch state may have changed."""

        async def _prime():
            resp = await self._call("get_step_flags")
            if resp:
                self._step_flags.update(resp)
            on_change()

        self._wss = Wss(self.host, self.port, "ws_status")
        self._ws_task = asyncio.create_task(self._ws_loop(on_change))
        self._poll_task = asyncio.create_task(self._poll_loop(on_change))
        self._prime_task = asyncio.create_task(_prime())

    async def _ws_loop(self, on_change):
        while True:
            try:
                msgs = await self._wss.read_messages()
                if msgs:
                    on_change()
            except Exception:
                LOGGER.warning("RemoteBackend ws_status read failed", exc_info=True)
                await asyncio.sleep(1.0)
            await asyncio.sleep(0.05)

    async def _poll_loop(self, on_change):
        while True:
            await asyncio.sleep(self.poll_interval)
            # Re-sync step flags each poll so they can't stay stale after an
            # orchestrator restart (the ws push channel and the one-shot _prime
            # would otherwise leave the cache frozen at its pre-restart value).
            resp = await self._call("get_step_flags")
            if resp:
                self._step_flags.update(resp)
            on_change()

    def close(self):
        """Tear down subscriptions / background tasks."""
        for t in (self._ws_task, self._poll_task, self._prime_task):
            if t is not None:
                t.cancel()
        # WsSubscriber spawns its own connect loop with no close method; cancel it
        # directly so each Bokeh session teardown doesn't leak a WebSocket task.
        if self._wss is not None and self._wss.subscriber_task is not None:
            self._wss.subscriber_task.cancel()
