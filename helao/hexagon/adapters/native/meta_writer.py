"""Native record-metadata writer (hexagon P2b-1).

Verbatim re-body of the CARDS-P6 ``MetaFileWriter`` collaborator
(``helao/core/servers/base_meta_writer.py``): the atomic
temp-file-then-``os.replace`` write, the three ``write_act``/``write_exp``/
``write_seq`` writers (``file_type`` first key, pretty JSON or an in-flight
YAML rewrite, trailing newline, manual runs resolved to the ``DIAG`` tree), and the file-connection-key
helpers. Method bodies were byte-identical to the legacy engine
(source-parity-pinned by ``test_native_meta_writer.py``) when B7b deleted it;
black left them unchanged.

Holds only the ``base`` back-reference and reads ``helaodirs`` etc. through
it at call time (cache-nothing rule). ``ActionHost`` constructs it as its
``meta_writer`` (``NativeArtifactStoreAdapter.meta_writer_for``).
"""

# The three latent Optional-narrowing diagnostics below (join()/strftime() on
# a nominally-Optional experiment/sequence/action timestamp or output dir)
# are pre-existing in the legacy body this module re-bodies verbatim
# (confirmed: `pyright helao/core/servers/base_meta_writer.py` reports the
# same 5 errors on the unmodified legacy file). The bodies were pinned
# byte-identical to legacy until B7b deleted that pin; the diagnostics stay
# suppressed at file scope rather than fixed in the bodies.
# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false

import asyncio
import os
import weakref
from typing import Optional
from uuid import UUID

from helao.core.models.hlostatus import is_terminal
from helao.core.models.plan import experiment_plan, plan_name, sequence_plan
from helao.core.models.run_dir import redirect_manual_dir
from helao.helpers import helao_logging as logging
from helao.helpers.artifact_hash import log_artifact_hashes
from helao.helpers.file_utils import staging_path
from helao.helpers.premodels import Action, Experiment, Sequence
from helao.helpers.meta_io import _replace_when_free, dumps_meta, resolve_meta_path
from helao.helpers.plan_io import write_plan_once
from helao.hexagon.domain.naming import (
    DATA_SUFFIX,
    HEADER_SUFFIX,
    data_sibling,
    new_file_conn_key,
)

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

__all__ = ["NativeMetaFileWriter"]


def _event(reason):
    return "artifact_rewritten" if reason else "artifact_final"


def _action_files(output_path: str, action) -> list:
    """Every file in ``action.files`` plus the ``.meta.json`` header of a data file."""
    paths = []
    for f in action.files or []:
        if not f.file_name:
            continue
        p = os.path.join(output_path, f.file_name)
        paths.append(p)
        if p.endswith(DATA_SUFFIX):
            header = data_sibling(p, HEADER_SUFFIX)
            if os.path.exists(header):
                paths.append(header)
    return paths


#: One lock per record path, held across the worker-thread write, so two
#: writes to one file land in the order they were snapshotted (off-loop IO
#: spec section 3). Weak values: a lock lives only while a write holds or
#: waits on it.
_PATH_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = (
    weakref.WeakValueDictionary()
)


def _write_atomic_blocking(output_file: str, output) -> None:
    """Serialise ``output`` (text, or a record dict) and stage-then-replace it.

    Runs in a worker thread, so a large record's JSON/YAML dump, the staging
    write and the rename stay off the event loop (off-loop IO spec section 6).
    The rename is retried for up to 30 s while Windows holds the target open
    (the syncer reading a record mid-rewrite, uvis4 2026-09-28).
    """
    text = output if isinstance(output, str) else dumps_meta(output, output_file)
    if not text.endswith("\n"):
        text += "\n"
    os.makedirs(os.path.dirname(output_file), exist_ok=True)
    tmp_file = staging_path(output_file)
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            f.write(text)
        _replace_when_free(tmp_file, output_file, timeout=30.0)
    except BaseException:
        if os.path.exists(tmp_file):
            os.remove(tmp_file)
        raise


class NativeMetaFileWriter:
    """Native drop-in for ``base.meta_writer`` (legacy surface, native body).

    Holds only the ``base`` back-reference (never cached path/dir state),
    per the call-time state resolution rule -- see module docstring.
    """

    def __init__(self, base):
        self.base = base

    async def _write_meta_atomic(self, output_file: str, output) -> None:
        """Atomically write ``output`` (text, or a dict to serialise) to ``output_file``.

        Meta writers (``write_act``/``write_exp``/``write_seq``) can be driven
        concurrently for the same file -- e.g. a driver polling loop and the
        action loop both reaching ``finish()``, or a manual action's ``myinit``
        racing its ``finish_manual_action``. A plain ``"w+"`` truncate-then-write
        from two coroutines interleaves at the same offset and yields a torn
        meta file, and a reader (syncer/move_dir) or a crash mid-write can also
        observe a truncated file. Writing to a unique temp file in the same
        directory and ``os.replace()``-ing it in makes the swap atomic.

        The serialisation, staging write and rename run in one worker thread,
        under a per-path lock held across it, so the last *snapshot* wins, not
        the last thread to finish (off-loop IO spec sections 3 and 6).
        """
        lock = _PATH_LOCKS.setdefault(output_file, asyncio.Lock())
        async with lock:
            fut = asyncio.ensure_future(
                asyncio.to_thread(_write_atomic_blocking, output_file, output)
            )
            try:
                await asyncio.shield(fut)
            except asyncio.CancelledError:
                # A thread cannot be cancelled: keep the lock until it ends, so
                # a stale snapshot cannot land after a newer write.
                await asyncio.wait({fut})
                raise

    async def write_act(self, action: Action, reason: Optional[str] = None):
        """Write ``<output_dir>/<timestamp>-act.json`` (or the existing ``-act.yml`` it rewrites in place) if ``save_act``.

        Args:
            action: ``Action`` whose metadata should be persisted.
            reason: Marks a post-finalize rewrite (logged as ``artifact_rewritten``).
        """
        if action.save_act:
            act_dict = action.get_act().clean_dict()
            save_root = str(self.base.helaodirs.save_root)
            if action.manual_action:
                save_root = redirect_manual_dir(save_root)
            output_path = os.path.join(save_root, action.action_output_dir)
            output_file = os.path.join(
                output_path,
                f"{action.action_timestamp.strftime('%y%m%d.%H%M%S%f')}-act.json",
            )

            LOGGER.info(f"writing to act meta file: {output_path}")

            output_dict = {"file_type": "action"}
            output_dict.update(act_dict)
            target = resolve_meta_path(output_file)
            await self._write_meta_atomic(str(target), output_dict)
            if is_terminal(action.action_status):
                await log_artifact_hashes(
                    [target],
                    kind="act",
                    owner_uuid=action.action_uuid,
                    event=_event(reason),
                    reason=reason,
                )
        else:
            LOGGER.info(
                f"writing meta file for action '{action.action_name}' is disabled."
            )
        # data files are artefacts whether or not the act record is saved
        if is_terminal(action.action_status) and action.action_output_dir is None:
            LOGGER.warning(
                f"action '{action.action_name}' has no action_output_dir: "
                f"its data files are not hashed"
            )
        elif is_terminal(action.action_status):
            save_root = str(self.base.helaodirs.save_root)
            if action.manual_action:
                save_root = redirect_manual_dir(save_root)
            await log_artifact_hashes(
                _action_files(
                    os.path.join(save_root, action.action_output_dir), action
                ),
                kind="data",
                owner_uuid=action.action_uuid,
                event=_event(reason),
                reason=reason,
            )

    def _record_file(self, record, kind: str) -> str:
        """``<save_root>/<record dir>/<ts>-<kind>.json``; DIAG for a manual record."""
        save_root = str(self.base.helaodirs.save_root)
        if record.manual_action:
            save_root = redirect_manual_dir(save_root)
        if kind == "seq":
            rel, stamp = record.get_sequence_dir(), record.sequence_timestamp
        else:
            rel, stamp = record.get_experiment_dir(), record.experiment_timestamp
        return os.path.join(
            save_root, rel, f"{stamp.strftime('%y%m%d.%H%M%S%f')}-{kind}.json"
        )

    async def write_exp(self, experiment: Experiment, reason: Optional[str] = None):
        """Write ``<experiment_dir>/<timestamp>-exp.json`` (or the existing ``-exp.yml`` it rewrites in place).

        Args:
            experiment: ``Experiment`` whose metadata should be persisted.
        """
        exp_dict = experiment.get_exp().record_dict()
        output_file = self._record_file(experiment, "exp")

        LOGGER.info(f"writing to exp meta file: {output_file}")
        output_dict = {"file_type": "experiment"}
        output_dict.update(exp_dict)
        target = resolve_meta_path(output_file)
        await self._write_meta_atomic(str(target), output_dict)
        if is_terminal(experiment.experiment_status):
            await log_artifact_hashes(
                [target],
                kind="exp",
                owner_uuid=experiment.experiment_uuid,
                event=_event(reason),
                reason=reason,
            )

    async def write_seq(self, sequence: Sequence, reason: Optional[str] = None):
        """Write ``<sequence_dir>/<timestamp>-seq.json`` (or the existing ``-seq.yml`` it rewrites in place).

        Args:
            sequence: ``Sequence`` whose metadata should be persisted.
        """
        seq_dict = sequence.get_seq().record_dict()
        output_file = self._record_file(sequence, "seq")

        LOGGER.info(f"writing to seq meta file: {output_file}")
        output_dict = {"file_type": "sequence"}
        output_dict.update(seq_dict)
        target = resolve_meta_path(output_file)
        await self._write_meta_atomic(str(target), output_dict)
        if is_terminal(sequence.sequence_status):
            await log_artifact_hashes(
                [target],
                kind="seq",
                owner_uuid=sequence.sequence_uuid,
                event=_event(reason),
                reason=reason,
            )

    async def write_seq_plan(self, sequence) -> str:
        """Write ``<ts>-seq.plan.json`` once (spec §3.3); return its basename."""
        record_file = self._record_file(sequence, "seq")
        target = os.path.join(os.path.dirname(record_file), plan_name(record_file))
        await write_plan_once(
            target,
            sequence_plan(sequence.sequence_uuid, sequence.planned_experiments),
            self._write_meta_atomic,
            kind="seq_plan",
            owner_uuid=sequence.sequence_uuid,
        )
        return os.path.basename(target)

    async def write_exp_plan(self, experiment, actions: list) -> str:
        """Write ``<ts>-exp.plan.json`` once from staged actions; return its basename."""
        record_file = self._record_file(experiment, "exp")
        target = os.path.join(os.path.dirname(record_file), plan_name(record_file))
        await write_plan_once(
            target,
            experiment_plan(experiment.experiment_uuid, actions),
            self._write_meta_atomic,
            kind="exp_plan",
            owner_uuid=experiment.experiment_uuid,
        )
        return os.path.basename(target)

    def new_file_conn_key(self, key: str) -> UUID:
        """Return a UUID derived from the MD5 hash of ``key``.

        Args:
            key: Arbitrary string used to seed the hash.
        """
        return new_file_conn_key(key)

    def dflt_file_conn_key(self) -> UUID:
        """Return the default file-connection key (``md5(str(None))``)."""
        return self.base.new_file_conn_key(str(None))
