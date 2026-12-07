"""Dispatch effect shell -- ``DispatchRunner`` (action/experiment/sequence
dispatch helpers) extracted from ``Orch`` (CARDS P5, Stage S8).

The pure decision policy lives in :mod:`helao.hexagon.domain.dispatch_policy`.
The loop that drives it is the reducer (``HexDispatchLoop`` /
``OrchCommandRunner``); this module keeps only the dispatch helpers the
reducer's effects call: ``_launch_action``, ``_exec_pre_dispatch_intent``, the
start-condition wait, ``dispatch_experiment`` and ``dispatch_sequence``.

Per the P5 collaborator discipline (:doc:`CARDS_REFACTOR_P5.md` sec 3.1 rule 3):
``DispatchRunner`` caches no shared mutable state -- it holds only the ``orch``
back-reference and reads/writes ``globalstatusmodel``/``action_dq``/
``experiment_dq``/``sequence_dq``/``active_*``/``last_*``/``status_summary``/
``step_thru_*``/``global_params``/... through ``orch`` at call time, so a
reassignment made between construction and a call (e.g. ``import_queues``
reassigning the deques) is always observed. ``loop_state``/``loop_intent`` stay
``Orch`` attributes (reach-ins + pickle histories).

Lock/queue ownership (rule 4) -- full map (also duplicated verbatim in
``orch_status_sync.py``, the other lock owner):

- ``aiolock`` -- acquired by ``HexStatusIngestion`` (status ingestion) and
  ``DispatchRunner`` (the dispatch critical section).
- ``interrupt_q`` -- written by ``HexStatusIngestion`` / ``ServerMonitor`` /
  e-stop; read by the dispatch loop.

``DispatchRunner`` acquires ``aiolock`` for the dispatch critical section as
**two** sections with the dispatch call between them rather than one wrapped
around it, because the POST is held for the whole action and holding the lock
across it starves ``/update_status``; see ``_dispatch_action_locked``.

PATCH-SEAM NOTE (B7a, D-B7a.2): ``async_action_dispatcher`` and
``PLATE_API`` are read at call time from the modules that own them --
``dispatcher.async_action_dispatcher`` and ``orch_unpack.PLATE_API`` -- and
never bound to a name here. Those two module attributes are the only patch
points; the dispatch golden master rebinds exactly them.
"""

__all__ = ["DispatchRunner"]

import asyncio
import inspect
import traceback
from collections import defaultdict
from typing import Optional
from uuid import UUID

from helao.core.error import ErrorCodes
from helao.core.models.hlostatus import HloStatus
from helao.core.models.orchstatus import LoopIntent, LoopStatus, OrchStatus
from helao.hexagon.app.orch_global_params import (
    apply_from_globals,
    collect_to_globals,
)
from helao.helpers import dispatcher
from helao.helpers import helao_logging as logging
from helao.helpers.plate_api import PlateAPIUnavailable
from helao.helpers.premodels import Action, Experiment
from helao.helpers.time_utils import gen_uuid
from helao.helpers.zdeque import zdeque
from helao.hexagon.app import orch_unpack
from helao.hexagon.domain.orchestration import StatusChanged
from helao.hexagon.domain.dispatch_policy import (
    DispatchPolicy,
    DrainForStop,
    EstopClearActions,
    NoWaitProceed,
    ProceedDispatch,
    SkipClearActions,
    WaitAllActions,
)

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

#: Seconds to wait before each retry of an unreachable plate API.
PLATE_RETRY_DELAYS = (2, 5, 10)

# ===========================================================================
# 4. DispatchRunner (async effect shell)
# ===========================================================================


class DispatchRunner:
    """Dispatch helpers the reducer's effects call.

    Holds only the ``orch`` back-reference (never a cached attribute), per the
    call-time state resolution rule -- see module docstring. ``self.policy`` is
    a stateless pure :class:`DispatchPolicy`.
    """

    def __init__(self, orch):
        self.orch = orch
        self.policy = DispatchPolicy()

    # =======================================================================
    # 4.3b action coordinator -- migrated S7 helpers (self.->self.orch.),
    # with the two pure sub-decisions routed through the policy.
    # =======================================================================

    async def _launch_action(self) -> ErrorCodes:
        """Dispatch the next action honouring loop intent + start condition (:765-805)."""
        orch = self.orch
        # check again if action_dq is empty (:778-781)
        if not orch.action_dq:
            LOGGER.info("action_dq is empty, cannot dispatch actions")
            await orch.intend_none()
            return ErrorCodes.none

        # pre-dispatch loop-intent sub-decision (:784, decided by policy) (:807-839)
        intent_step = self.policy.pre_dispatch_intent_step(
            orch.globalstatusmodel.loop_intent
        )
        if not isinstance(intent_step, ProceedDispatch):
            await self._exec_pre_dispatch_intent(intent_step)
            return ErrorCodes.none  # :784-785 short-circuit

        A = orch.action_dq.popleft()  # :789

        # Reachable for the whole wait so a shutdown export keeps it. Cleared on
        # a normal return only (wait_for_interrupt has by then re-inserted it on a
        # stop), never in a ``finally``: a cancelled wait must leave it set.
        orch.parked_head_action = A
        try:
            rc = await self._wait_for_start_condition(A)  # :791-793
        except Exception:
            # an ordinary failure drops the action as before; only cancellation
            # (shutdown) leaves it parked for the export
            orch.parked_head_action = None
            raise
        orch.parked_head_action = None
        if rc is not None:
            return rc

        # The wait above can span an E-STOP: ``estop_finish_active`` then clears
        # ``active_experiment``, which staging dereferences.
        if orch.globalstatusmodel.loop_state == LoopStatus.estopped:
            LOGGER.info("orchestrator estopped, not dispatching action")
            return ErrorCodes.estop
        if orch.active_experiment is None:
            LOGGER.warning(
                f"no active experiment for head action {A.action_name}; dropping it"
            )
            return ErrorCodes.estop

        self._stage_action_for_dispatch(A)  # :795

        rc, result_actiondict = await self._dispatch_action_locked(A)  # :797-799
        if rc is not None:
            return rc

        rc = await self._record_dispatch_result(A, result_actiondict)  # :801-803
        if rc is not None:
            return rc

        return ErrorCodes.none  # :805

    async def _exec_pre_dispatch_intent(self, step) -> None:
        """Run the effect for the pre-dispatch loop-intent step (:813-837), verbatim bodies."""
        orch = self.orch
        if isinstance(step, DrainForStop):  # :813-824
            LOGGER.info("stopping orchestrator")
            # monitor status of running action_dq, then end loop
            # An E-STOP latched meanwhile ends the drain and is never
            # overwritten, nor is a later run's state (E-STOP generation moved).
            gen = getattr(getattr(orch, "_hex_runtime", None), "estop_gen", 0)
            while orch.globalstatusmodel.loop_state not in (
                LoopStatus.stopped,
                LoopStatus.estopped,
            ):
                # wait for all orch actions to finish first
                await orch.orch_wait_for_all_actions()
                if (
                    orch.globalstatusmodel.loop_state == LoopStatus.estopped
                    or gen
                    != getattr(getattr(orch, "_hex_runtime", None), "estop_gen", 0)
                ):
                    break
                # idle OR error: an errored action leaves orch_state at error
                # with nothing active, and waiting for idle spun forever
                if orch.globalstatusmodel.orch_state != OrchStatus.busy:
                    await orch.intend_none()
                    LOGGER.info("got stop")
                    orch.globalstatusmodel.loop_state = LoopStatus.stopped
                    break
                await asyncio.sleep(0)  # orch_wait_for_all_actions may not yield
        elif isinstance(step, SkipClearActions):  # :826-831
            # clear action queue, forcing next experiment
            orch.action_dq.clear()
            await orch.intend_none()
            LOGGER.info("skipping to next experiment")
        elif isinstance(step, EstopClearActions):  # :832-837
            orch.action_dq.clear()
            await orch.intend_none()
            LOGGER.info("estopping")
            orch.globalstatusmodel.loop_state = LoopStatus.estopped
        else:
            raise AssertionError(f"unhandled pre-dispatch intent step: {step!r}")

    async def _wait_for_start_condition(self, A) -> Optional[ErrorCodes]:
        """Wait per the head action's ``ActionStartCondition`` (:841-903).

        The policy selects WHICH condition (and its pure predicate/log); the
        runner owns the ``wait_for_interrupt`` loop. Returns ``ErrorCodes.none``
        if a wait loop is interrupted (early exit), ``None`` otherwise.
        """
        orch = self.orch
        # see async_action_dispatcher for unpacking
        step = self.policy.start_condition_step(A.start_condition)
        if isinstance(step, NoWaitProceed):
            LOGGER.info("orch is dispatching an unconditional action")  # :849
            return None
        if isinstance(step, WaitAllActions):
            # wait_for_all (:897-898) AND unsupported fallback (:900-901): no
            # extra log line, just wait for all actions.
            await orch.orch_wait_for_all_actions()
            return None
        # the four Await* conditions: log once, then loop while not satisfied
        LOGGER.info(step.log_msg)  # :852/:863/:874/:885
        predicate = step.predicate
        while not predicate(orch.globalstatusmodel, A, orch):
            # `A` has already been popped from action_dq. Passing it is what
            # lets wait_for_interrupt push it back on a stop intent and answer
            # False, so the caller bails before dispatching -- without it the
            # call always returns True, the branch below is unreachable, and a
            # /stop arriving mid-wait still runs this action once its condition
            # is met. The parameter has existed since 2022 and no production
            # caller ever supplied it; only the golden master did.
            if not await orch.wait_for_interrupt(pending_action=A):
                return ErrorCodes.none  # :858/:869/:880/:892
        return None

    def _stage_action_for_dispatch(self, A) -> None:
        """Fold in globals, stamp run-id/submit-order, and init the action (:905-942), verbatim."""
        orch = self.orch
        # LOGGER.info("copying global vars to action")
        # copy requested global param to action params
        apply_from_globals(
            A.action_params,
            A.from_global_act_params,
            orch.global_params,
            logger_ctx="action",
        )

        # attach run_id
        if orch.active_run_id is not None:
            A.run_id = orch.active_run_id

        LOGGER.info(
            f"dispatching action {A.action_name} on server {A.action_server.server_name}"
        )
        # keep running counter of dispatched actions
        A.orch_submit_order = orch.globalstatusmodel.counter_dispatched_actions[
            orch.active_experiment.experiment_uuid
        ]
        orch.globalstatusmodel.counter_dispatched_actions[
            orch.active_experiment.experiment_uuid
        ] += 1

        A.init_act(time_offset=orch.ntp_offset)

    def _purge_nonactive(self, action_uuid) -> None:
        """Drop *action_uuid* from every finished/skipped bucket, global and
        per endpoint (a no-op for an action never dispatched before)."""
        gsm = self.orch.globalstatusmodel
        getattr(self.orch, "retired_failed_uuids", set()).discard(action_uuid)
        for bucket in gsm.nonactive_dict.values():
            bucket.pop(action_uuid, None)
        for asm in gsm.server_dict.values():
            for ep in asm.endpoints.values():
                for bucket in ep.nonactive_dict.values():
                    bucket.pop(action_uuid, None)

    async def _retire_failed(self, action_uuid) -> None:
        """Retire a failed dispatch's uuid from the active dicts (to ``skipped``).

        The action published ``active`` before its dispatch answered 500, and no
        status will ever clear it, so the stop drain would wait on it forever.
        Does what ``/clear_actives`` does for one uuid, then folds
        ``StatusChanged`` so ``orch_state`` is idle before the drain re-checks
        it (the ``HexHealthMonitor`` order). Caller holds ``aiolock``.
        """
        gsm = self.orch.globalstatusmodel
        # An `active` push still in flight from the server must not re-register
        # it (ingestion drops those); cleared when the uuid is re-dispatched.
        retired = getattr(self.orch, "retired_failed_uuids", None)
        if retired is None:
            retired = self.orch.retired_failed_uuids = set()
        retired.add(action_uuid)
        act = gsm.active_dict.pop(action_uuid, None)
        for asm in gsm.server_dict.values():
            for ep in asm.endpoints.values():
                ep_act = ep.active_dict.pop(action_uuid, None)
                if ep_act is not None:
                    act = act or ep_act
                    ep.nonactive_dict.setdefault(HloStatus.skipped, {})[
                        action_uuid
                    ] = ep_act
        if act is not None:
            gsm.nonactive_dict.setdefault(HloStatus.skipped, {})[action_uuid] = act
            LOGGER.info(f"retired {action_uuid} after failed dispatch")
            await self.orch._hex_runtime.handle(
                StatusChanged(any_active=bool(gsm.active_dict))
            )

    async def _dispatch_action_locked(
        self, A
    ) -> tuple[Optional[ErrorCodes], Optional[dict]]:
        """Dispatch the head action and fold the response into global status.

        Two ``aiolock`` critical sections with the network call between them,
        rather than one section wrapped around everything. The A12 estop
        recheck MUST stay a LIVE read inside the first section (never lifted
        into a pre-lock snapshot): a concurrent estop can flip
        loop_intent/loop_state while the runner blocks on the lock.

        What changed and why: an action's POST is held open for the whole
        action, so holding the lock across it stopped ``/update_status`` --
        same lock -- for that entire duration. Measured at eche10 on a 69 s
        move: every status package from that server timed out at 60 s and
        retried 30 s later. The consequence of the split is that ingestion can
        now fold this action's status while the dispatch is still in flight,
        which the self-registration below has to account for.
        """
        orch = self.orch

        result_actiondict = None
        error_code = ErrorCodes.none

        # The estop re-check stays a LIVE read under the lock, immediately
        # before the dispatch.
        async with orch.aiolock:
            estopped = (
                orch.globalstatusmodel.loop_intent == LoopIntent.estop
                or orch.globalstatusmodel.loop_state == LoopStatus.estopped
            )
            if estopped:
                LOGGER.info("orchestrator estopped, not dispatching action")
                error_code = ErrorCodes.estop

        # A re-dispatch (resume after a failed attempt) makes the old attempt's
        # record obsolete: drop it so this response self-registers below.
        self._purge_nonactive(A.action_uuid)

        # The dispatch itself runs WITHOUT the lock. It used to be inside it,
        # and since the POST is held for the whole action, /update_status --
        # which takes the same lock -- was starved for the action's duration:
        # a 69 s move at eche10 made every status package from that server
        # time out at 60 s and retry 30 s later. The lock protects the state
        # mutation below, not the network wait.
        if not estopped:
            try:
                result_actiondict, error_code = (
                    await dispatcher.async_action_dispatcher(orch.world_cfg, A)
                )
            except Exception as e:
                LOGGER.info(f"Error while dispatching action {A.action_name}: {e}")
                error_code = ErrorCodes.unspecified  # outcome unknown

        async with orch.aiolock:
            for cond, stop_message in [
                (
                    error_code != ErrorCodes.none,
                    f"Dispatching {A.action_name} did not return status 200. Pausing orch.",
                ),
                (
                    result_actiondict is None,
                    f"Dispatching {A.action_name} returned None object. Pausing orch.",
                ),
            ]:
                if cond:
                    orch.current_stop_message = stop_message
                    LOGGER.warning(stop_message)
                    if error_code == ErrorCodes.http:
                        # the server answered with a failure, so the action is
                        # over; any other code leaves its outcome unknown and
                        # the drain keeps waiting for its own status
                        await self._retire_failed(A.action_uuid)
                    await orch.stop()
                    LOGGER.info(f"Re-queuing {A.action_name}")
                    orch.action_dq.insert(0, A)
                    return ErrorCodes.none, None

            result_uuid = result_actiondict["action_uuid"]
            orch.last_action_uuid = result_uuid
            orch.track_action_uuid(UUID(result_uuid))
            LOGGER.info(f"Action {A.action_name} dispatched with uuid: {result_uuid}")
            orch.put_lbuf_nowait(
                {
                    result_uuid: {
                        "action_name": A.action_name,
                        "status": HloStatus.active.value,
                    }
                }
            )

            if not A.nonblocking:
                # orch gets back an active action dict, we can self-register the dispatched action in global status
                resmod = Action.model_validate(result_actiondict)
                srvname = resmod.action_server.server_name
                actname = resmod.action_name
                resuuid = resmod.action_uuid
                actstats = resmod.action_status
                srvkeys = orch.globalstatusmodel.server_dict.keys()
                srvkey = [k for k in srvkeys if k[0] == srvname][0]
                # With the dispatch no longer holding the lock, status
                # ingestion can fold this uuid while the POST is still open --
                # and for a short action it can fold the FINISHED package
                # before the dispatch even returns. Re-registering it as
                # active from this stale response would strand it in
                # active_dict forever, because the only packages that clear it
                # have already been ingested. Ingestion's view is the fresher
                # one; defer to it.
                already_ingested = resuuid in orch.globalstatusmodel.active_dict or any(
                    resuuid in stat_dict
                    for stat_dict in orch.globalstatusmodel.nonactive_dict.values()
                )
                if already_ingested:
                    LOGGER.info(
                        f"status for {resuuid} already ingested; "
                        "not self-registering the dispatch response"
                    )
                elif HloStatus.active in actstats:
                    orch.globalstatusmodel.active_dict[resuuid] = resmod
                    orch.globalstatusmodel.server_dict[srvkey].endpoints[
                        actname
                    ].active_dict[resuuid] = resmod
                else:  # orch got back a nonactive result
                    for actstat in actstats:
                        try:
                            if resuuid in orch.globalstatusmodel.nonactive_dict.get(
                                actstat, {}
                            ):
                                break  # already in nonactive_dict

                            # need to populate nonactive and endpoint statuses
                            current_nonactive_status = (
                                orch.globalstatusmodel.nonactive_dict.get(actstat, {})
                            )
                            current_nonactive_status.update({resuuid: resmod})
                            orch.globalstatusmodel.nonactive_dict[actstat] = (
                                current_nonactive_status
                            )

                            current_endpoint_status = (
                                orch.globalstatusmodel.server_dict[srvkey]
                                .endpoints[actname]
                                .nonactive_dict.get(actstat, {})
                            )
                            current_endpoint_status.update({resuuid: resmod})
                            orch.globalstatusmodel.server_dict[srvkey].endpoints[
                                actname
                            ].nonactive_dict[actstat] = current_endpoint_status
                        except Exception:
                            LOGGER.info(
                                f"{actstat} not found in globalstatus.nonactive_dict",
                                exc_info=True,
                            )

        return None, result_actiondict

    async def _record_dispatch_result(
        self, A, result_actiondict
    ) -> Optional[ErrorCodes]:
        """Register the dispatch result and fold returned globals back out (:1060-1105), verbatim."""
        orch = self.orch
        try:
            result_action = Action.model_validate(result_actiondict)
            orch.active_experiment.dispatched_actions.append(result_action)
        except Exception as e:
            tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            LOGGER.error(
                f"returned result is not a valid Action BaseModel: {repr(e), tb,}"
            )
            return ErrorCodes.critical_error

        if result_action.error_code is not ErrorCodes.none:
            LOGGER.error(
                f"Action result for '{result_action.action_name}' on '{result_action.action_server.disp_name()}' has error code: {result_action.error_code}"
            )
            stop_reason = f"{result_action.action_name} on {result_action.action_server.disp_name()} returned an error"
            await orch.estop_loop(stop_reason)
            return result_action.error_code

        collect_to_globals(
            result_action,
            orch.global_params,
            orch_key=orch.orch_key,
            orch_host=orch.orch_host,
            orch_port=orch.orch_port,
        )

        return None

    # =======================================================================
    # experiment coordinator -- migrated S7 helpers (self.->self.orch.)
    # =======================================================================

    async def dispatch_experiment(self) -> ErrorCodes:
        """Pop the next experiment, expand its actions, push onto action_dq (:536-567)."""
        orch = self.orch
        # E-STOP can land while a caller is parked in ``finish_active_*``:
        # ``estop_finish_active`` then clears the active sequence/experiment,
        # and staging the next one would dereference None. Every caller routes
        # through here, so this is the one place to refuse -- before anything
        # is popped from any deque.
        if orch.globalstatusmodel.loop_state == LoopStatus.estopped:
            LOGGER.info("orchestrator estopped, not dispatching experiment")
            return ErrorCodes.estop
        # Experiments queued for a sequence that is no longer active (an E-STOP
        # finalized it while the unpacker was still appending) can never
        # dispatch, and ``_stage_experiment`` dereferences ``active_sequence``.
        if orch.active_sequence is None and orch.experiment_dq:
            LOGGER.warning(
                f"dropping {len(orch.experiment_dq)} orphaned experiment(s): "
                "no active sequence"
            )
            orch.experiment_dq.clear()
            return ErrorCodes.none
        # check again if experiment_dq is empty
        if not orch.experiment_dq:
            LOGGER.info("experiment_dq is empty, cannot dispatch experiments")
            await orch.intend_none()
            return ErrorCodes.none

        rc = await self._stage_experiment()
        if rc is not None:
            return rc

        rc, staged_acts = await self._expand_experiment_actions()
        if rc is not None:
            return rc

        await self._record_plan(
            orch.active_experiment,
            lambda: orch.write_exp_plan(orch.active_experiment, staged_acts),
        )
        # an E-STOP that landed during the plan write cleared the record
        if orch.active_experiment is None:
            self._log_step_abandoned("experiment")
            return ErrorCodes.estop
        await self._upload_exp_meta_s3()

        rc = await self._verify_experiment_plate()
        if rc is not None:
            return rc

        LOGGER.info("adding unpacked actions to action_dq")
        for act in staged_acts:
            orch.action_dq.append(act)

        return ErrorCodes.none

    async def _stage_experiment(self) -> Optional[ErrorCodes]:
        """Pop the next experiment, make it active, and register it (:569-642), verbatim."""
        orch = self.orch
        LOGGER.info("action_dq is empty, getting new actions")
        # generate uids when populating, generate timestamp when acquring
        orch.active_experiment = orch.experiment_dq.popleft()

        orch.active_experiment.orch_key = orch.orch_key
        orch.active_experiment.orch_host = orch.orch_host
        orch.active_experiment.orch_port = orch.orch_port
        orch.active_experiment.sequence_uuid = orch.active_sequence.sequence_uuid
        if orch.active_sequence.campaign_name:
            orch.active_experiment.campaign_name = orch.active_sequence.campaign_name
            orch.active_experiment.campaign_uuid = orch.active_sequence.campaign_uuid
        orch.active_seq_exp_counter += 1

        # copy requested global param to experiment params
        apply_from_globals(
            orch.active_experiment.experiment_params,
            orch.active_experiment.from_global_exp_params,
            orch.global_params,
            logger_ctx="experiment --",
        )

        LOGGER.info(
            f"new active experiment is {orch.active_experiment.experiment_name}"
        )
        await orch.put_lbuf(
            {
                orch.active_experiment.experiment_uuid: {
                    "experiment_name": orch.active_experiment.experiment_name,
                    "status": HloStatus.active.value,
                }
            }
        )
        if orch.active_experiment is None:
            self._log_step_abandoned("experiment")
            return ErrorCodes.estop
        orch.active_experiment.dummy = orch.world_cfg.get("dummy", False)
        orch.active_experiment.simulation = orch.world_cfg.get("simulation", False)
        if orch.active_experiment.run_type is None:
            orch.active_experiment.run_type = orch.run_type
        orch.active_experiment.orchestrator = orch.server
        orch.active_experiment.init_exp(time_offset=orch.ntp_offset)
        orch.register_obj_uuid(
            orch.active_experiment.experiment_uuid,
            {
                "experiment_name": orch.active_experiment.experiment_name,
                "experiment_params": orch.active_experiment.experiment_params,
                "experiment_timestamp": f"{orch.active_experiment.experiment_timestamp: %m-%d %H:%M:%S}",
                "experiment_status": HloStatus.active.value,
                "sequence_label": orch.active_sequence.sequence_label,
                "campaign_name": (
                    orch.active_sequence.campaign_name
                    if orch.active_sequence.campaign_name
                    else None
                ),
            },
            "experiment",
        )
        LOGGER.debug(
            "registered experiment uuid: " + str(orch.active_experiment.experiment_uuid)
        )

        # attach run_id
        if orch.active_run_id is not None:
            orch.active_experiment.run_id = orch.active_run_id

        orch.globalstatusmodel.new_experiment(
            exp_uuid=orch.active_experiment.experiment_uuid
        )
        return None

    async def _expand_experiment_actions(
        self,
    ) -> tuple[Optional[ErrorCodes], Optional[list]]:
        """Expand the active experiment into staged actions (:644-727), verbatim."""
        orch = self.orch
        exp_func = orch.experiment_lib[orch.active_experiment.experiment_name]
        exp_func_args = inspect.getfullargspec(exp_func).args
        supplied_params = {
            k: v
            for k, v in orch.active_experiment.experiment_params.items()
            if k in exp_func_args
        }
        exp_return = exp_func(orch.active_experiment, **supplied_params)

        unpacked_acts = None
        if isinstance(exp_return, list):
            unpacked_acts = exp_return
        elif isinstance(exp_return, Experiment):
            orch.active_experiment = exp_return
            unpacked_acts = orch.active_experiment.planned_actions

        orch.active_experiment.experiment_codehash = orch.experiment_codehash_lib[
            orch.active_experiment.experiment_name
        ]
        orch.active_experiment.experiment_codepath = orch.experiment_codepath_lib[
            orch.active_experiment.experiment_name
        ]
        orch.active_experiment.experiment_funcname = orch.experiment_lib[
            orch.active_experiment.experiment_name
        ].__name__
        if unpacked_acts is None:
            LOGGER.error("no actions in experiment")
            orch.action_dq = zdeque([])
            return ErrorCodes.none, None

        process_order_groups = defaultdict(list)
        process_count = 0
        init_process_uuids = [gen_uuid()]

        ## actions are not instantiated until experiment is unpacked
        staged_acts = []
        for i, act in enumerate(unpacked_acts):
            # init uuid now for tracking later
            act.action_uuid = gen_uuid()
            act.action_order = int(i)
            act.orch_key = orch.orch_key
            act.orch_host = orch.orch_host
            act.orch_port = orch.orch_port
            # actual order should be the same at the beginning
            # will be incremented as necessary
            act.orch_submit_order = int(i)
            if act.process_contrib:
                process_order_groups[process_count].append(i)
                act.process_uuid = init_process_uuids[process_count]
            if act.process_finish:
                process_count += 1
                init_process_uuids.append(gen_uuid())
            if orch.active_experiment.data_request_id is not None:
                act.data_request_id = orch.active_experiment.data_request_id
            actserv_cfg = orch.world_cfg["servers"][act.action_server.server_name]
            act.action_server.hostname = actserv_cfg["host"]
            act.action_server.port = actserv_cfg["port"]
            act.action_server.machine_name = orch.server.machine_name
            act.campaign_name = orch.active_experiment.campaign_name
            act.campaign_uuid = orch.active_experiment.campaign_uuid
            staged_acts.append(act)
        if process_order_groups:
            orch.active_experiment.process_order_groups = process_order_groups
            process_list = init_process_uuids[: len(process_order_groups)]
            orch.active_experiment.process_list = process_list

        LOGGER.info(f"got: {staged_acts}")
        LOGGER.info(f"optional params: {orch.active_experiment.experiment_params}")

        return None, staged_acts

    async def _record_plan(self, record, write) -> None:
        """Write a plan sidecar and list it in ``aux_files``; never stop the run."""
        try:
            name = await write()
        except Exception:
            uid = getattr(record, "experiment_uuid", None) or getattr(
                record, "sequence_uuid", None
            )
            LOGGER.error(f"could not write plan sidecar for {uid}", exc_info=True)
            return
        if name not in record.aux_files:
            record.aux_files.append(name)

    async def _upload_exp_meta_s3(self) -> None:
        """Write the temporary experiment and upload its meta json to S3 (:729-746), verbatim."""
        orch = self.orch
        # write a temporary exp
        orch.exp_model = orch.active_experiment.get_exp()
        await orch.write_active_experiment_exp()
        if orch.use_sync:
            try:
                meta_s3_key = f"experiment/{orch.exp_model.experiment_uuid}.json"
                LOGGER.info(
                    f"uploading initial active experiment json to s3 ({meta_s3_key})"
                )
                await orch.hexagon_wiring.sync.to_s3(
                    orch.exp_model.record_dict(strip_private=True), meta_s3_key
                )
            except Exception as e:
                LOGGER.error(
                    f"Error uploading initial active experiment json to s3: {e}"
                )

    async def _verify_experiment_plate(self) -> Optional[ErrorCodes]:
        """Gate on plate verification (:748-763); returns ``not_available`` on failure."""
        orch = self.orch

        # an E-STOP that finalized while ``_upload_exp_meta_s3`` was parked
        # cleared the record; refuse before anything is queued for it
        if orch.active_experiment is None:
            self._log_step_abandoned("experiment")
            return ErrorCodes.estop

        def gone() -> bool:
            if orch.active_experiment is None:
                self._log_step_abandoned("experiment")
                return True
            return False

        return await self._check_plate(
            orch.active_experiment.experiment_params, "experiment", gone
        )

    async def _check_plate(self, paramd: dict, kind: str, gone) -> Optional[ErrorCodes]:
        """Plate gate shared by the sequence and experiment dispatch steps.

        The plate API calls block, so they run in a worker thread. An
        unreachable API is retried after each of ``PLATE_RETRY_DELAYS``
        seconds. Every await is a window for an E-STOP to finalize the record,
        so ``gone()`` is re-checked after each one.

        Returns:
            ``None`` to go on, ``estop`` when ``gone()`` reports the record
            finalized, or ``not_available`` (after stopping the orch) when the
            plate is missing or the API stays unreachable.
        """
        orch = self.orch
        if not orch.verify_plates:
            return None
        api = orch_unpack.PLATE_API
        has_access = await asyncio.to_thread(lambda: api.has_access)
        if gone():
            return ErrorCodes.estop
        if not has_access:
            return None

        stop_message = None
        for attempt, delay in enumerate((*PLATE_RETRY_DELAYS, None), start=1):
            try:
                found = await asyncio.to_thread(orch.verify_plate_in_params, paramd)
            except PlateAPIUnavailable as exc:
                if delay is None:
                    stop_message = (
                        f"{kind} plate check failed: plate API unreachable "
                        f"after {attempt} attempts ({exc})"
                    )
                else:
                    LOGGER.warning(
                        f"plate API unreachable ({exc}); retry {attempt} of "
                        f"{len(PLATE_RETRY_DELAYS)} in {delay} s"
                    )
                    await asyncio.sleep(delay)
                    if gone():
                        return ErrorCodes.estop
                    continue
            else:
                if not found:
                    stop_message = f"{kind} contains a plate_id parameter but plate_id could not be found"
            break

        if gone():
            return ErrorCodes.estop
        if stop_message is None:
            return None
        orch.current_stop_message = stop_message
        LOGGER.warning(stop_message)
        await orch.stop()
        orch.globalstatusmodel.loop_state = LoopStatus.stopped
        await orch.intend_none()
        return ErrorCodes.not_available

    # =======================================================================
    # sequence coordinator -- migrated S7 body (self.->self.orch.)
    # =======================================================================

    @staticmethod
    def _log_step_abandoned(kind: str) -> None:
        LOGGER.info(f"{kind} was finalized by an E-STOP mid-dispatch, abandoning it")

    def _sequence_gone(self, activated) -> bool:
        """True once the sequence this step activated is no longer the active one.

        ``dispatch_sequence`` parks at awaits (``put_lbuf``, ``write_seq``,
        ``to_s3``). An E-STOP finalizing meanwhile sets ``active_sequence`` to
        None, and an operator clear may already have set ``stopped``, so the
        loop state cannot be trusted to say so; the record can."""
        if self.orch.active_sequence is activated:
            return False
        self._log_step_abandoned("sequence")
        return True

    async def dispatch_sequence(self) -> ErrorCodes:
        """Pop the next sequence, activate/validate it, spawn its unpacker (:405-534), verbatim."""
        orch = self.orch
        # E-STOP can land while a caller is parked in ``finish_active_*``:
        # ``estop_finish_active`` then clears the active sequence/experiment,
        # and staging the next one would dereference None. Every caller routes
        # through here, so this is the one place to refuse -- before anything
        # is popped from any deque.
        if orch.globalstatusmodel.loop_state == LoopStatus.estopped:
            LOGGER.info("orchestrator estopped, not dispatching sequence")
            return ErrorCodes.estop

        if orch.sequence_dq:
            LOGGER.info("getting new sequence from sequence_dq")
            orch.active_sequence = orch.sequence_dq.popleft()
            activated = orch.active_sequence

            LOGGER.info(f"new active sequence is {orch.active_sequence.sequence_name}")
            await orch.put_lbuf(
                {
                    orch.active_sequence.sequence_uuid: {
                        "sequence_name": orch.active_sequence.sequence_name,
                        "status": HloStatus.active.value,
                    }
                }
            )
            if self._sequence_gone(activated):
                return ErrorCodes.estop
            orch.active_sequence.dummy = orch.world_cfg.get("dummy", False)
            orch.active_sequence.simulation = orch.world_cfg.get("simulation", False)
            if orch.active_sequence.run_type is None:
                orch.active_sequence.run_type = orch.run_type
            orch.active_sequence.orchestrator = orch.server
            orch.active_sequence.init_seq(time_offset=orch.ntp_offset)
            orch.register_obj_uuid(
                orch.active_sequence.sequence_uuid,
                {
                    "sequence_name": orch.active_sequence.sequence_name,
                    "sequence_params": orch.active_sequence.sequence_params,
                    "sequence_timestamp": f"{orch.active_sequence.sequence_timestamp: %m-%d %H:%M:%S}",
                    "sequence_status": HloStatus.active.value,
                    "sequence_label": orch.active_sequence.sequence_label,
                    "campaign_name": (
                        orch.active_sequence.campaign_name
                        if orch.active_sequence.campaign_name
                        else None
                    ),
                },
                "sequence",
            )
            LOGGER.debug(
                "registered sequence uuid: " + str(orch.active_sequence.sequence_uuid)
            )

            # from global params
            apply_from_globals(
                orch.active_sequence.sequence_params,
                orch.active_sequence.from_global_seq_params,
                orch.global_params,
                logger_ctx="sequence",
            )

            # attach run_id (derive active_run_id from the dequeued sequence)
            orch._resolve_active_run_id(orch.active_sequence)

            # if planned_experiments is empty, unpack sequence,
            # otherwise operator already populated planned_experiments
            if orch.active_sequence.sequence_name in orch.sequence_lib:
                planned_experiments = orch.unpack_sequence(
                    orch.active_sequence.sequence_name,
                    orch.active_sequence.sequence_params,
                )
                if not orch.active_sequence.planned_experiments:
                    orch.active_sequence.planned_experiments = planned_experiments
                elif len(orch.active_sequence.planned_experiments) >= len(
                    planned_experiments
                ):
                    new_planned_experiments = []
                    for exp_model in orch.active_sequence.planned_experiments:
                        if not planned_experiments:
                            new_planned_experiments.append(exp_model)
                        else:
                            exp = planned_experiments.pop(0)
                            if exp.experiment_name == exp_model.experiment_name:
                                for k, v in vars(exp_model).items():
                                    setattr(exp, k, v)
                                new_planned_experiments.append(exp)
                            else:
                                break
                    if len(orch.active_sequence.planned_experiments) == len(
                        new_planned_experiments
                    ):
                        orch.active_sequence.planned_experiments = (
                            new_planned_experiments
                        )

            await self._record_plan(
                orch.active_sequence,
                lambda: orch.write_seq_plan(orch.active_sequence),
            )
            if self._sequence_gone(activated):
                return ErrorCodes.estop
            orch.seq_model = orch.active_sequence.get_seq()
            await orch.write_seq(orch.active_sequence)
            if self._sequence_gone(activated):
                return ErrorCodes.estop

            if orch.use_sync:
                try:
                    meta_s3_key = f"sequence/{orch.seq_model.sequence_uuid}.json"
                    LOGGER.info(
                        f"uploading initial active sequence json to s3 ({meta_s3_key})"
                    )
                    await orch.hexagon_wiring.sync.to_s3(
                        orch.seq_model.record_dict(strip_private=True), meta_s3_key
                    )
                except Exception as e:
                    LOGGER.error(
                        f"Error uploading initial active sequence json to s3: {e}"
                    )

            if self._sequence_gone(activated):
                return ErrorCodes.estop

            rc = await self._check_plate(
                orch.active_sequence.sequence_params,
                "sequence",
                lambda: self._sequence_gone(activated),
            )
            if rc is not None:
                return rc

            unpacker = orch.aloop.create_task(orch.seq_unpacker())
            LOGGER.info("waiting for experiment queue to populate")
            while len(orch.experiment_dq) == 0:
                # The unpacker may give up without appending (E-STOP, or its
                # sequence replaced), so an empty queue is not always "still
                # coming".
                if (
                    orch.globalstatusmodel.loop_state == LoopStatus.estopped
                    or orch.active_sequence is not activated
                ):
                    LOGGER.info("orchestrator estopped, not waiting for unpacker")
                    return ErrorCodes.estop
                if unpacker.done():
                    exc = None if unpacker.cancelled() else unpacker.exception()
                    if exc is not None:
                        LOGGER.error(f"sequence unpacker raised: {exc!r}", exc_info=exc)
                    LOGGER.warning(
                        "sequence unpacker finished without queuing an experiment"
                    )
                    return ErrorCodes.none
                await asyncio.sleep(0.1)

        else:
            LOGGER.info("sequence queue is empty, cannot start orch loop")

            orch.globalstatusmodel.loop_state = LoopStatus.stopped
            await orch.intend_none()

        return ErrorCodes.none
