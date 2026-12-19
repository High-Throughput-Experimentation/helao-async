"""Native sync pipeline (hexagon P2c): the module helpers, ``AsyncRWLock``,
``HelaoYml``, ``Progress`` and ``SyncDriver``, the only sync implementation.

This is the body the stations ran as the former core twin, carried over
byte for byte, including the 728a663c process-recovery surface
(``update_process`` unified metas, ``reconcile_processes`` cross-run replay,
``sync_process`` phantom-group drop, estopped-children-terminal gate in
``sync_yml``). Class names are NOT renamed: the bodies construct
``HelaoYml(...)`` / ``Progress(...)`` by name.

The former Base-coupled syncer subclass is replaced by ``NativeSyncer``
(in ``native_syncer.py``), which resolves its config against the narrow
``SyncerHost`` protocol, so this module imports only ``helao.helpers.*`` /
``helao.core.models.*`` and passes the adapters/native boundary rule.

Black-force-excluded (pyproject.toml): these are the exact bytes the stations
ran, and reformatting them would destroy the cheap diff that shows it. A
formatting-only follow-up drops the exclusion.
"""

# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportOptionalMemberAccess=false, reportOptionalSubscript=false

__all__ = ["AsyncRWLock", "HelaoYml", "Progress", "SyncDriver"]

import asyncio
import gzip
import io
import json
import os
import shutil
import threading
import time
import traceback
from collections import defaultdict
from configparser import ConfigParser
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from copy import copy
from datetime import datetime, timedelta
from glob import glob
from pathlib import Path, PurePosixPath
from typing import Optional, Union
from zipfile import ZipFile

import boto3

from helao.core.hooks.config import postfinish_config
from helao.core.hooks.loader import load_hook_set
from helao.core.hooks.postfinish import run_postfinish_chain
from helao.core.models.action import ShortActionModel
from helao.core.models.helaodirs import HelaoDirs
from helao.core.models.process import ProcessModel
from helao.core.models.run_dir import (
    SYNC_PROGRESSION,
    RunDir,
    is_legacy_path,
    is_run_root,
    is_same_location,
)

# from filelock import FileLock
from helao.helpers import helao_logging as logging
from helao.helpers.artifact_hash import log_artifact_hashes
from helao.helpers.file_utils import staging_path
from helao.helpers.run_state import (
    DONE,
    QUARANTINED,
    UNSYNCED,
    RunStateJournal,
    _prg_is_complete,
    _prg_is_quarantined,
    _prg_state,
    identify_record,
    rebuild_from_tree,
    root_relative,
)
from helao.helpers.time_utils import gen_uuid
from helao.helpers.meta_io import (
    dumps_meta,
    meta_glob,
    read_meta,
    resolve_meta_path,
    write_meta,
)
from helao.helpers.yml_tools import yml_dumps, yml_load
from helao.hexagon.domain.naming import (
    DATA_SUFFIX,
    HEADER_SUFFIX,
    RECORD_KINDS,
    data_sibling,
    meta_kind,
)

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER
ABR_MAP = {
    "act": "action",
    "exp": "experiment",
    "seq": "sequence",
    "prc": "process",
}


def queue_key(path) -> str:
    """The sync queue's dedupe key for a record: its full, normalized path.

    Not the file name: an ``_interp`` sequence shares its source timestamp with
    its measured sibling, so every record of the pair has the same name, and a
    name key dropped the second ``/finish_yml`` as "already queued" (it
    returned 200 and never synced). ``abspath`` + ``normcase`` only rewrite the
    string, so one record spelled two ways still maps to one key.
    """
    return os.path.normcase(os.path.abspath(path))


def _pending_only(paths: list) -> list:
    """Drop records whose sibling ``.prg`` already reports them shipped.

    ``list_pending*`` used to get this for free: a synced record had been
    moved out of ``RUNS_FINISHED``, so the glob could not see it any more.
    Records never move now and the glob root is the whole tree, so without
    this every record ever written is re-enqueued on every startup sweep --
    unbounded, and ``has_pending_work()`` reads exactly that queue, so the
    hot-reload idle gate would sit behind the sweep at every start (plan A1).

    The predicate is the one spec 4.5 defines for the rebuild path, shared
    with ``run_state`` rather than written twice.
    """
    return [p for p in paths if not _prg_is_complete(Path(p).with_suffix(".prg"))]


#: Glob depth below a ``<year>/<day>`` folder for each record kind: the
#: ``list_pending*`` depths minus the two day levels. Insertion order is the
#: sweep's enqueue order (actions, experiments, sequences).
_SWEEP_DEPTH = {"act": "*/*/*/*", "exp": "*/*/*", "seq": "*/*"}


def _day_signature(day: Path) -> Optional[list]:
    """``[day mtime, sorted [[sequence folder, mtime], ...]]``; ``None`` if unreadable.

    Adding or removing a sequence folder changes the day's mtime; adding or
    removing an experiment folder changes its sequence folder's mtime.
    """
    try:
        return [
            day.stat().st_mtime,
            sorted([p.name, p.stat().st_mtime] for p in day.iterdir() if p.is_dir()),
        ]
    except OSError:
        return None


def _load_day_index(path: Optional[Path]) -> dict:
    """The day-complete index, or ``{}`` (missing or unreadable: full scan)."""
    if path is None:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        LOGGER.warning(f"SYNC day index {path} is unreadable; scanning every day.")
        return {}
    return data if isinstance(data, dict) else {}


def _write_day_index(path: Path, index: dict) -> None:
    """Atomically replace the index. A failure only costs a full scan next time."""
    tmp = staging_path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(index, f)
        os.replace(tmp, path)
    except OSError:
        LOGGER.warning(f"Could not write the SYNC day index {path}", exc_info=True)
        with suppress(OSError):
            os.unlink(tmp)


class AsyncRWLock:
    """A minimal asyncio reader/writer lock.

    Any number of readers may hold the lock concurrently, but a writer has it
    exclusively. This is reader-preferring: a waiting writer does not block new
    readers from entering. That matters for the syncer's sequence locks -- a
    sequence (writer) can only finish once its descendants (readers) have, so a
    writer must never stall the very readers it is waiting on.
    """

    def __init__(self):
        self._cond = asyncio.Condition()
        self._readers = 0
        self._writer = False

    @asynccontextmanager
    async def read_locked(self):
        """Acquire shared (reader) access for the duration of the context."""
        async with self._cond:
            while self._writer:
                await self._cond.wait()
            self._readers += 1
        try:
            yield
        finally:
            async with self._cond:
                self._readers -= 1
                if self._readers == 0:
                    self._cond.notify_all()

    @asynccontextmanager
    async def write_locked(self):
        """Acquire exclusive (writer) access for the duration of the context."""
        async with self._cond:
            while self._writer or self._readers > 0:
                await self._cond.wait()
            self._writer = True
        try:
            yield
        finally:
            async with self._cond:
                self._writer = False
                self._cond.notify_all()


class HelaoYml:
    """Wrapper around a single ``*-{seq,exp,act}.yml`` file inside a ``RUNS_*`` tree.

    Parses the YAML on construction, exposes the record's ``type``
    (sequence/experiment/action), ``timestamp``, and ``status``
    (active/finished/synced) derived from the file name and the parent
    ``RUNS_*`` directory, and provides helpers to find sibling/child ymls in
    the parallel active/finished/synced trees plus the associated hlo/misc/lock
    files.

    Attributes:
        target: Path to the YAML file.
        targetdir: Directory containing ``target``.
    """

    target: Path
    targetdir: Path

    def __init__(self, target: Union[Path, str]):
        """Locate the YAML file and load its metadata.

        Args:
            target: Path to a YAML file or its containing directory.
        """
        if isinstance(target, str):
            self.target = Path(target)
        else:
            self.target = target
        self.check_paths()
        # self.filelockpath = str(self.target) + ".lock"
        # self.filelock = FileLock(self.filelockpath)
        # if not os.path.exists(self.filelockpath):
        #     os.makedirs(os.path.dirname(self.filelockpath), exist_ok=True)
        #     with open(self.filelockpath, "w") as _:
        #         pass
        # with self.filelock:
        #     self.meta = yml_load(self.target)
        # fast=True: run ymls are read as data and re-emitted from the pydantic
        # models, never from the loaded object, so nothing here needs the
        # round-trip containers -- and those containers are what made syncing a
        # yml holding a long list quadratic (their __deepcopy__ is O(n^2), and
        # HelaoDict.as_dict used to copy them).
        self.meta = read_meta(self.target)

    @property
    def parts(self) -> list:
        """Components of ``self.target`` as a list."""
        return list(self.target.parts)

    def check_paths(self):
        """Resolve ``self.target`` to an existing yml file and set ``targetdir``.

        If ``target`` doesn't exist, the active/finished/synced variants are
        probed in turn. If ``target`` is a directory, the single ``*-seq`` /
        ``*-exp`` / ``*-act`` record (``.json`` or legacy ``.yml``) inside is selected. The resolved
        directory must live under a ``RUNS_*`` parent.

        Raises:
            ValueError: If zero or more than one matching yml exists in a
                directory target, or the path is not under a ``RUNS_*`` tree.
        """
        if not self.exists:
            for p in (self.active_path, self.finished_path, self.synced_path):
                self.target = p
                if self.exists:
                    break
            if not self.exists:
                LOGGER.info(f"{self.target} does not exist")
        if self.target.is_dir():
            self.targetdir = self.target
            possible_ymls = meta_glob(self.targetdir, RECORD_KINDS)
            if len(possible_ymls) > 1:
                raise ValueError(
                    f"{self.targetdir} contains multiple .yml files and is not a valid Helao directory"
                )
            elif not possible_ymls:
                raise ValueError(
                    f"{self.targetdir} does not contain any .yml files and is not a valid Helao dir"
                )
            self.target = possible_ymls[0]
        else:
            self.targetdir = self.target.parent
        # self.parts = list(self.target.parts)
        if not any(
            x.startswith("RUNS") or x == "DIAG" for x in self.targetdir.parts
        ):
            raise ValueError(
                f"{self.target} is not located within a Helao run directory"
            )
        # self.filelockpath = str(self.target) + ".lock"
        # self.filelock = FileLock(self.filelockpath)

    @property
    def exists(self) -> bool:
        """True if ``self.target`` exists on disk."""
        return self.target.exists()

    def __repr__(self) -> str:
        """Compact representation: ``<TYPE3>: <dirname> (<status>)``."""
        return f"{self.type[:3].upper()}: {self.target.parent.name} ({self.status})"

    @property
    def type(self) -> str:
        """Record type (``action``, ``experiment``, or ``sequence``)."""
        return ABR_MAP[self.target.stem.split("-")[-1]]

    @property
    def timestamp(self) -> datetime:
        """Timestamp parsed from the file name (``%y%m%d.%H%M%S%f`` or 4-digit year)."""
        try:
            ts = datetime.strptime(self.target.stem.split("-")[0], "%y%m%d.%H%M%S%f")
        except ValueError:
            ts = datetime.strptime(self.target.stem.split("-")[0], "%Y%m%d.%H%M%S%f")
        return ts

    @property
    def status(self) -> str:
        """Lowercase lifecycle status: ``active``, ``finished`` or ``synced``.

        The ``.prg`` sidecar beside the yml is consulted first, whatever the
        layout: since Task 10 nothing is promoted, so a shipped record stays
        in the tree it was written in and the path can no longer distinguish
        it from one still waiting. A legacy record without a receipt is
        classified from its ``RUNS_*`` segment exactly as before.

        A record under the single ``RUNS`` tree has no such segment -- the old
        derivation raised ``IndexError`` on the empty list, three frames below
        ``sync_yml``, for every new-layout record (plan A11). The state comes
        from the record itself instead: the ``.prg`` receipt (spec §4.5 D8),
        and failing that the record's own ``<type>_status`` list, which says
        whether it is still running.
        ``HloStatus`` has no ``synced`` member and never will; shipping is the
        syncer's business, not the record's.
        """
        if _prg_is_complete(self.target.with_suffix(".prg")):
            return "synced"
        if is_legacy_path(self.targetdir):
            path_parts = [x for x in self.targetdir.parts if x.startswith("RUNS_")]
            return path_parts[0].split("_")[-1].lower()
        statuses = {str(x).split(".")[-1] for x in self.meta_status}
        return "active" if "active" in statuses else "finished"

    @property
    def meta_status(self) -> list:
        """The ``<type>_status`` list from the yml meta (e.g. action_status).

        This is the in-file lifecycle status (a list of ``HloStatus`` values),
        distinct from :attr:`status` which is derived from the ``RUNS_*`` path.
        """
        return list(self.meta.get(f"{self.type}_status", []) or [])

    @property
    def is_estopped(self) -> bool:
        """True if this record's meta ``<type>_status`` contains ``estopped``.

        Matches both the enum value (``"estopped"``) and its ``repr``
        (``"HloStatus.estopped"``) so it is robust to how the status list was
        serialized into the yml.
        """
        return any("estopped" in str(s) for s in self.meta_status)

    def rename(self, status: str) -> str:
        """Return ``self.target`` with its ``RUNS_*`` segment replaced by ``status``.

        Args:
            status: New segment name (e.g. ``RUNS_SYNCED``).

        Returns:
            The rewritten path as a string.

        Raises:
            ValueError: If this is not a legacy path. Nothing under the single
                ``RUNS`` tree encodes its state in a directory name, so there
                is no segment to rewrite (plan A11).
        """
        self._require_legacy("rename")
        tempparts = list(self.parts)
        tempparts[self.status_idx] = status
        return os.path.join(*tempparts)

    @property
    def status_idx(self) -> int:
        """Index in ``self.parts`` of the ``RUNS_{ACTIVE,FINISHED,SYNCED}`` segment.

        Raises:
            ValueError: If this is not a legacy path, or no valid status
                segment is present (plan A11).
        """
        self._require_legacy("status_idx")
        valid_statuses = SYNC_PROGRESSION
        return [any([x in valid_statuses]) for x in self.parts].index(True)

    @property
    def relative_path(self) -> str:
        """Path under the ``RUNS_*`` root, joined with forward slashes.

        Legacy-only; see :meth:`_require_legacy`.
        """
        self._require_legacy("relative_path")
        return "/".join(list(self.parts)[self.status_idx + 1 :])

    def _require_legacy(self, what: str) -> None:
        """Refuse a new-layout path, naming why (plan A11).

        ``rename``, ``status_idx`` and ``relative_path`` all locate a
        ``RUNS_{ACTIVE,FINISHED,SYNCED}`` segment. Under the single ``RUNS``
        tree there is none, and the unguarded versions failed with a bare
        ``IndexError``/``ValueError`` raised from a list subscript several
        frames below the caller.
        """
        if not is_legacy_path(self.target):
            raise ValueError(
                f"{self.target} is not a legacy RUNS_* path, so {what} has no "
                "state segment to work with. Records under RUNS never move "
                "and hold their state in the per-server journals (plan A11)."
            )

    @property
    def active_path(self) -> Path:
        """Where this record would be while running.

        A record written under ``RUNS`` never moves, so this is the record
        itself. Only a legacy path is rewritten, so archives predating the
        cut-over keep resolving.
        """
        if not is_legacy_path(self.target):
            return self.target
        return Path(self.rename(RunDir.ACTIVE.value))

    @property
    def finished_path(self) -> Path:
        """Where this record sits once finished. See :attr:`active_path`."""
        if not is_legacy_path(self.target):
            return self.target
        return Path(self.rename(RunDir.FINISHED.value))

    @property
    def synced_path(self) -> Path:
        """Where this record ends up once shipped.

        A record written under ``RUNS`` never moves, so this is the record
        itself. Only a legacy path -- one still carrying a ``RUNS_*``
        segment -- is rewritten, and only so that archives predating the
        cut-over keep resolving.
        """
        if not is_legacy_path(self.target):
            return self.target
        return Path(self.rename(RunDir.SYNCED.value))

    def cleanup(self) -> str:
        """Remove empty parent directories under the ``RUNS_*`` root.

        Walks from the immediate parent upward through the ``RUNS_*`` segment
        and ``rmdir``\\ 's each level that is empty.

        Returns:
            ``"success"`` when all empty parents were removed (or there was
            nothing to do), ``"failed"`` when a directory was not empty, or a
            formatted traceback string when ``PermissionError`` was raised.
        """
        if not self.target.exists() or self.target == self.synced_path:
            return "success"
        tempparts = list(self.parts)
        steps = len(tempparts) - self.status_idx
        for i in range(1, steps):
            check_dir = Path(os.path.join(*tempparts[:-i]))
            contents = [x for x in check_dir.glob("*") if x != check_dir]
            if contents:
                LOGGER.info(f"{str(check_dir)} is not empty")
                LOGGER.info(contents)
                return "failed"
            try:
                check_dir.rmdir()
            except PermissionError as err:
                str_err = "".join(
                    traceback.format_exception(type(err), err, err.__traceback__)
                )
                return str_err
        return "success"

    def list_children(self, yml_path: Path) -> list:
        """Return ``HelaoYml`` siblings under ``yml_path.parent``, sorted by timestamp.

        Args:
            yml_path: Any yml file inside the parent directory to scan.

        Returns:
            ``HelaoYml`` objects for every ``*.yml`` one level below the
            parent, sorted oldest-first.
        """
        # Record suffixes only. A colocated ``-prc.yml`` is a process artifact
        # sitting beside its experiment, not a child record, and wrapping one
        # in HelaoYml would put a process into the sync hierarchy.
        paths = meta_glob(yml_path.parent, RECORD_KINDS, "*/*")
        hpaths = [HelaoYml(x) for x in paths]
        return sorted(hpaths, key=lambda x: x.timestamp)

    def _children_in(self, tree_path: Path, status: str) -> list:
        """Children of this record whose state is ``status``.

        The glob used to be the filter by itself: a child moved out of the
        tree it was in as it advanced. Nothing moves now, so a shipped child
        is still in the directory its parent globs, and an unfiltered result
        makes it read as unfinished -- which parks its parent in ``sync_yml``
        forever. The child's own status is the filter. For a legacy tree the
        two agree except on the one case that matters: a record synced in
        place, still under ``RUNS_FINISHED``, with a complete ``.prg``.
        """
        return [x for x in self.list_children(tree_path) if x.status == status]

    @property
    def active_children(self) -> list:
        """Children that are still running."""
        return self._children_in(self.active_path, "active")

    @property
    def finished_children(self) -> list:
        """Children that are finished but not yet shipped."""
        return self._children_in(self.finished_path, "finished")

    @property
    def children(self) -> list:
        """Every child of this record, whatever its state, sorted by timestamp.

        Deduplicated by path rather than status-filtered: for a new-layout
        record the three state paths are the same directory, so the union
        would otherwise list every child three times.
        """
        seen = {}
        for tree_path in (self.active_path, self.finished_path, self.synced_path):
            for child in self.list_children(tree_path):
                seen[str(child.target)] = child
        return sorted(seen.values(), key=lambda x: x.timestamp)

    @staticmethod
    def _is_syncable_misc_file(path: Path) -> bool:
        """Whether *path* is a run artifact rather than write-path bookkeeping.

        The uploader learns an action's non-hlo files by globbing the record
        directory, so **anything transiently present there gets uploaded**.
        Every meta and data writer in this codebase writes atomically by
        staging ``.<hex>.tmp`` beside its target and renaming it
        into place, so a glob landing mid-write captures a name that no longer
        exists by the time boto3 stats it -- and one that can never upload used
        to spin the push loop forever, wedging the rest of the action behind
        it. Won the other way, the upload succeeds instead: a batch conversion
        racing the syncer put two such objects under ``raw_data/``.

        Excluded by suffix *and* by the leading dot, independently: the suffix
        rule catches a ``.tmp`` written without the dotfile convention, and the
        dotfile rule catches the staging names of any future writer, since a
        dotfile inside a record directory is bookkeeping in every case this
        codebase writes one.
        """
        return (
            path.is_file()
            and path.suffix not in (".yml", ".hlo", ".lock", ".tmp")
            and not path.name.startswith(".")
        )

    @property
    def misc_files(self) -> list[Path]:
        """Files inside the target directory that are not ``.yml``/``.hlo``/``.lock``.

        Action ymls recurse into subdirectories; experiments and sequences
        only look at their immediate directory. Atomic-write staging files are
        never included; see :meth:`_is_syncable_misc_file`.
        """
        if self.type == "action":
            return [
                x for x in self.targetdir.rglob("*") if self._is_syncable_misc_file(x)
            ]
        else:
            return [
                x for x in self.targetdir.glob("*") if self._is_syncable_misc_file(x)
            ]

    @property
    def upload_files(self) -> list[Path]:
        """Files this record ships, named by the record itself.

        The record's own ``files`` list is the authority, not a directory
        glob. A glob cannot see ``FileInfo.nosync``, which is the only thing
        keeping withheld data off S3 now that ``RUNS_NOSYNC`` no longer
        exists (spec §3.5); and a glob sweeps up whatever is transiently
        present, which is how ``.<hex>.tmp`` staging objects reached
        ``raw_data/``.

        Names are resolved relative to this record's directory and may name a
        subdirectory (spec §3.5.1). A named file that is not on disk is
        skipped here and surfaced by :meth:`warn_unregistered_files`, not
        raised: a post-hoc converter can write the yml before its payloads.

        Experiments and sequences carry no ``files`` list; their payload is
        the yml plus the colocated ``*-prc.yml``, which :attr:`process_ymls`
        already handles.
        """
        out = []
        for name in self._registered_names():
            candidate = self.targetdir / name
            if candidate.is_file():
                out.append(candidate)
        return out

    def _registered_names(self, include_nosync: bool = False) -> list[str]:
        """Record-relative, forward-slash names from the yml's ``files`` list.

        Args:
            include_nosync: Keep entries flagged ``nosync``. The upload set
                excludes them; the reconciliation warning must not report a
                withheld file as unregistered.
        """
        if self.type != "action":
            return []
        names = []
        for entry in (self.meta or {}).get("files") or []:
            entry = entry or {}
            if entry.get("nosync") and not include_nosync:
                continue
            name = entry.get("file_name")
            if name:
                names.append(str(name).replace("\\", "/"))
        return names

    def warn_unregistered_files(self) -> list[Path]:
        """Log files the upload set will not ship, in both directions.

        Migration aid for spec §3.5.1. A writer that produces output without
        registering it used to be carried by the glob and is now dropped; and
        a ``files`` entry naming a path that is not on disk -- what
        ``track_file`` records for a source outside the record directory --
        was never uploaded and cannot be seen by a glob at all. Both are
        reported; neither is uploaded. This is not a fallback.
        """
        if self.type != "action":
            return []
        named = self._registered_names(include_nosync=True)
        missing = [
            self.targetdir / n for n in named if not (self.targetdir / n).is_file()
        ]
        unregistered = []
        for p in self.targetdir.rglob("*"):
            if not p.is_file() or not self._is_syncable_misc_file(p):
                continue
            # _is_syncable_misc_file excludes neither .prg nor .lock. They
            # escape it today only because the sidecar is written under
            # RUNS_SYNCED while the record being globbed is under
            # RUNS_FINISHED -- two different trees. Spec §4.5 moves the
            # sidecar beside its own yml, so without this both would be
            # reported on every single record and the warning would be noise
            # from the first run.
            if p.suffix in (".prg", ".lock"):
                continue
            # The record's own metadata, and a data header whose .jsonl partner
            # is registered (the header travels by stem, spec §4).
            if meta_kind(p) is not None:
                continue
            rel = p.relative_to(self.targetdir).as_posix()
            if rel.endswith(HEADER_SUFFIX) and data_sibling(rel, DATA_SUFFIX) in named:
                continue
            if rel in named:
                continue
            unregistered.append(p)
        for p in unregistered:
            LOGGER.warning(
                f"{p} is present in {self.targetdir.name} but not named in its "
                "action's files list; it will not be uploaded. Register it in "
                "the producing driver or accept the loss (spec §3.5.1)."
            )
        for p in missing:
            LOGGER.warning(
                f"{p} is named in the files list of {self.targetdir.name} but "
                "is not on disk; it will not be uploaded. Register the file "
                "where it is actually written (spec §3.5.1)."
            )
        return unregistered + missing

    @property
    def lock_files(self) -> list[Path]:
        """``.lock`` files in the immediate target directory."""
        return [
            x for x in self.targetdir.glob("*") if x.is_file() and x.suffix == ".lock"
        ]

    @property
    def hlo_files(self) -> list[Path]:
        """``.hlo`` files in the immediate target directory."""
        return [
            x for x in self.targetdir.glob("*") if x.is_file() and x.suffix == ".hlo"
        ]

    @property
    def process_ymls(self) -> list[Path]:
        """``*-prc`` records (``.json`` or legacy ``.yml``) in the immediate target directory.

        A process artifact is colocated with the ``-exp.yml`` it belongs to, so
        it is in neither :attr:`misc_files` (which excludes ``.yml``) nor
        :attr:`hlo_files`. It therefore has to be named explicitly in the set
        that moves to ``RUNS_SYNCED``; left behind, it both orphans the process
        and keeps :meth:`cleanup` reporting the directory as not empty forever.
        """
        return [x for x in meta_glob(self.targetdir, "prc") if x.is_file()]

    @property
    def parent_yml(self) -> Optional[Path]:
        """Path of this record's parent yml, or ``None`` when there is not one yet.

        For sequences this is ``self.target`` (sequences have no parent); for
        actions/experiments it is the first yml found two directories up in
        any of the active/finished/synced trees.

        A missing parent is a "not yet", not a corrupt record, so it is
        reported rather than raised: a post-hoc converter writes an
        experiment's ``-act.yml`` files into RUNS_FINISHED one at a time and
        only writes the ``-exp.yml`` once that experiment's last action is
        done, so a scan landing mid-conversion sees actions whose parent
        record does not exist in any tree.
        """
        if self.type == "sequence":
            return self.target
        for x in (self.active_path, self.finished_path, self.synced_path):
            found = meta_glob(x.parent.parent, RECORD_KINDS)
            if found:
                return found[0]
        return None

    @property
    def parent_path(self) -> Path:
        """Path of this record's parent yml.

        See :attr:`parent_yml`, which this asserts is present.

        Raises:
            FileNotFoundError: When no parent record yml exists in any tree.
                Callers that can defer instead of failing test
                :attr:`parent_yml`.
        """
        parent = self.parent_yml
        if parent is None:
            raise FileNotFoundError(
                f"{self.target} has no parent record yml under RUNS_ACTIVE, "
                "RUNS_FINISHED, or RUNS_SYNCED"
            )
        return parent

    # @property
    # def meta(self):
    #     with self.filelock:
    #         ymld = yml_load(self.target)
    #     return ymld

    def write_meta(self, meta_dict: dict):
        """Serialize ``meta_dict`` to ``self.target`` as UTF-8 YAML.

        Args:
            meta_dict: Metadata to dump.
        """
        # with self.filelock:
        self.target.write_text(
            yml_dumps(meta_dict),
            encoding="utf-8",
        )


#: ``last_error`` is cut to this many characters so a traceback-sized message
#: cannot bloat the ``.prg`` (sync quarantine spec §3).
QUARANTINE_ERROR_CHARS = 500

#: Failures closer together than this count as one strike: a parent's re-walk
#: retries a failing child several times in one burst, and without a gap that
#: burst alone would spend the whole strike budget (sync quarantine spec Q7).
QUARANTINE_STRIKE_GAP = timedelta(hours=1)

#: Write-off ``reason`` / ``operator`` caps, after whitespace collapsing. Longer
#: is refused, not cut, so a pasted log cannot bloat the ``.prg``, the ledger
#: or the alert email (sync write-off spec 3.1).
WRITE_OFF_REASON_CHARS = 500
WRITE_OFF_OPERATOR_CHARS = 80

#: Write-offs of different experiments run in threads against one ledger file,
#: and appends are not atomic on Windows or CIFS (sync write-off spec 3.3).
_WRITE_OFF_LEDGER_LOCK = threading.Lock()


def quarantine_due(block: dict, n: int, hours: float, now: datetime) -> bool:
    """Whether a ``quarantine`` block has earned quarantine (spec Q3).

    Both thresholds must hold: at least ``n`` strikes, and the first failure
    at least ``hours`` old. The age floor is what keeps an S3 or API outage
    from quarantining every record that happened to sync during it. ``n <= 0``
    disables quarantine. ``now`` is a parameter so the rule is testable
    without patching the clock.
    """
    if n <= 0 or block.get("strikes", 0) < n:
        return False
    first = datetime.fromisoformat(block["first_failed"])
    return now - first >= timedelta(hours=hours)


class Progress:
    """Sidecar ``.prg`` file tracking sync state for one ``HelaoYml``.

    The first time the progress file is opened it is initialized with default
    booleans (``api``/``s3`` = False) plus type-specific fields: actions get
    ``files_pending`` / ``files_s3`` lists, experiments get the per-process
    bookkeeping dicts (``process_metas``, ``process_groups``, etc.).
    Subsequent opens read the existing dict from disk.

    Attributes:
        ymlpath: Path of the parent yml.
        prg: Path of the ``.prg`` file, beside its own yml.
        dict: In-memory copy of the progress dict.
    """

    # Path, not HelaoYml: ``__init__`` only ever assigns a Path here, and the
    # ``yml`` property is what turns it into a HelaoYml. Declared as HelaoYml
    # the attribute typed as its own ``exists`` property -- a bool -- so any
    # ``self.ymlpath.exists()`` read as calling a bool.
    ymlpath: Path
    prg: Path
    dict: dict
    #: Last ``HelaoYml`` handed out by :attr:`yml`, and the ``(mtime_ns, size)``
    #: of the file it parsed. Reused only while that stamp still holds.
    _yml_cache: Optional[HelaoYml] = None
    _yml_cache_stamp: tuple = ()

    def __init__(self, path: Union[Path, str]):
        """Resolve the yml/prg pair and load (or initialize) the progress dict.

        Args:
            path: Either a record yml or its companion ``.prg`` sidecar,
                which sits beside it.

        Raises:
            ValueError: If ``path`` is not a ``.yml`` or ``.prg`` file.
        """

        if isinstance(path, Path):
            if path.suffix in (".json", ".yml"):
                self.ymlpath = path
            elif path.suffix == ".prg":
                self.prg = path
        else:
            if path.endswith((".json", ".yml")):
                self.ymlpath = Path(path)
            elif path.endswith(".prg"):
                self.prg = Path(path)
            else:
                raise ValueError(f"{path} is not a valid Helao record (.json/.yml) or .prg file")

        # if not hasattr(self, "yml"):
        #     self.read_dict()
        #     self.yml = HelaoYml(self.dict["yml"])

        if not hasattr(self, "prg"):
            # The receipt belongs with the record it describes. It used to be
            # written under RUNS_SYNCED -- a different tree from the record --
            # which is why moving a station root stranded .prg files forever,
            # and why rebuild_from_tree could not find them (spec 4.5).
            self.prg = self.yml.target.with_suffix(".prg")

        # self.prglockpath = str(self.prg) + ".lock"
        # self.prglock = FileLock(self.prglockpath)
        # if not os.path.exists(self.prglockpath):
        #     os.makedirs(os.path.dirname(self.prglockpath), exist_ok=True)
        #     with open(self.prglockpath, "w") as _:
        #         pass

        # first time, write progress dict
        if not self.prg.exists():
            self.prg.parent.mkdir(parents=True, exist_ok=True)
            self.dict = {
                "yml": self.yml.target.__str__(),
                "api": False,
                "s3": False,
            }
            if self.yml.type == "action":
                act_dict = {
                    "files_pending": [],
                    "files_s3": {},
                }
                self.dict.update(act_dict)
            if self.yml.type == "experiment":
                # JSON object keys are strings; the .prg bookkeeping, action
                # orders and written-off groups are all compared as ints.
                process_groups = {
                    int(k): v
                    for k, v in (
                        self.yml.meta.get("process_order_groups") or {}
                    ).items()
                }
                exp_dict = {
                    "process_actions_done": {},  # {action submit order: yml.target.name}
                    "process_groups": process_groups,  # {process_idx: contributor action indices}
                    "process_metas": {},  # {process_idx: yml_dict}
                    "process_s3": [],  # list of process_idx with S3 done
                    "process_api": [],  # list of process_idx with API done
                    "legacy_finisher_idxs": [],  # end action indicies (submit order)
                    "legacy_experiment": False if process_groups else True,
                }
                self.dict.update(exp_dict)
            self.write_dict()
        else:
            self.read_dict()
            if not hasattr(self, "yml"):
                self.ymlpath = Path(self.dict["yml"])
            self.reanchor_recorded_paths()
            self.prune_missing_pending()

    @staticmethod
    def _tail_after(parts: tuple, anchor: str):
        """Components of *parts* following the LAST occurrence of *anchor*.

        ``None`` when the anchor does not appear. Last rather than first
        because a record directory's name could in principle also name a
        subdirectory inside it; the deeper match is the correct one.
        """
        for i in range(len(parts) - 1, -1, -1):
            if parts[i] == anchor:
                return parts[i + 1 :]
        return None

    def relpath(self, path: Union[Path, str]) -> str:
        """*path* relative to this record's own directory, POSIX-style.

        **Recorded paths are relative because an absolute one is only true for
        the root it was written under.** Relocating the run trees -- inserting
        one ``DATA/`` level, say -- left every absolute entry in every sidecar
        naming a location that no longer existed, while the file itself sat
        untouched under the new root. ``sync_yml`` then raised ValueError from
        ``relative_to(targetdir)`` on a path it had recorded itself, the
        exception escaped to the worker, and the record returned to
        ``RUNS_FINISHED`` to fail identically at every restart.

        Falls back to the path unchanged when it cannot be placed inside this
        record at all. That is deliberate: a wrong guess would point the
        uploader at some other action's data, and a path left alone fails
        loudly at the next ``stat`` instead.
        """
        p = Path(str(path).replace("\\", "/"))
        base = self.yml.targetdir
        try:
            return p.relative_to(base).as_posix()
        except ValueError:
            pass
        if not p.is_absolute():
            return p.as_posix()
        tail = self._tail_after(p.parts, base.name)
        if not tail:
            return p.as_posix()
        return PurePosixPath(*tail).as_posix()

    def abspath(self, recorded: Union[Path, str]) -> Path:
        """Where a recorded path lives on disk, under the CURRENT root.

        An absolute entry is passed through rather than re-anchored: by the
        time anything calls this, :meth:`reanchor_recorded_paths` has already
        had its chance, so an absolute survivor is one that could not be placed
        and must not be silently redirected somewhere plausible.
        """
        p = Path(recorded)
        return p if p.is_absolute() else self.yml.targetdir / p

    def reanchor_recorded_paths(self) -> bool:
        """Convert absolute entries loaded from disk to record-relative ones.

        The migration half of the same fix, run on every read so a sidecar
        written before this change -- or before any future root move -- heals
        the first time it is opened. Nothing is written back here; the next
        :meth:`write_dict` persists the normalized form, so a record that is
        never touched again is never rewritten.

        Wrapped defensively: this runs inside ``__init__`` for every sidecar
        the syncer opens, and a record whose yml cannot currently be resolved
        must still load. Failing to normalize leaves the dict exactly as it was
        on disk, which is the pre-existing behaviour.

        Returns:
            ``True`` when anything changed.
        """
        try:
            changed = False
            pending = self.dict.get("files_pending")
            if isinstance(pending, list):
                fixed = [self.relpath(x) for x in pending]
                if fixed != pending:
                    self.dict["files_pending"] = fixed
                    changed = True
            uploaded = self.dict.get("files_s3")
            if isinstance(uploaded, dict):
                fixed_s3 = {self.relpath(k): v for k, v in uploaded.items()}
                if fixed_s3 != uploaded:
                    self.dict["files_s3"] = fixed_s3
                    changed = True
            # ``yml`` is absolute by design -- it is how a Progress built from a
            # .prg finds its record -- but it is just as root-bound, so restate
            # it from the yml this Progress actually resolved.
            if hasattr(self, "ymlpath"):
                current = str(self.yml.target)
                if self.dict.get("yml") != current:
                    self.dict["yml"] = current
                    changed = True
            return changed
        except Exception:  # pragma: no cover - defensive, see docstring
            LOGGER.warning(
                f"Could not re-anchor recorded paths in {getattr(self, 'prg', '?')}",
                exc_info=True,
            )
            return False

    @property
    def yml(self) -> HelaoYml:
        """``HelaoYml`` for ``self.ymlpath``, reused while the file is untouched.

        Constructing a ``HelaoYml`` re-parses the yml from disk, and
        ``sync_yml`` reads this property upwards of thirty times in a single
        pass -- so an unconditionally fresh object made the parse cost of one
        sync scale with the number of attribute reads, and dominated a sync
        even for a yml carrying no bulk data at all.

        The cached object is handed back only when re-constructing one would
        demonstrably reproduce it: the resolved target must still exist,
        unchanged in mtime and size, and must still be the file
        ``HelaoYml.check_paths`` would land on. Anything else -- the yml moved
        between RUNS_* trees, or was rewritten underneath us -- falls through
        to a fresh parse, which is exactly what the uncached property did.
        """
        cached = getattr(self, "_yml_cache", None)
        if cached is not None and (
            cached.target == self.ymlpath or not self.ymlpath.exists()
        ):
            try:
                stat = cached.target.stat()
            except OSError:
                stat = None
            if stat is not None and (
                stat.st_mtime_ns,
                stat.st_size,
            ) == self._yml_cache_stamp:
                return cached
        fresh = HelaoYml(self.ymlpath)
        try:
            stat = fresh.target.stat()
            self._yml_cache_stamp = (stat.st_mtime_ns, stat.st_size)
            self._yml_cache = fresh
        except OSError:
            # Nothing on disk to validate a cache entry against; never cache.
            self._yml_cache = None
        return fresh

    def list_unfinished_procs(self) -> tuple:
        """Return ``(s3_unfinished, api_unfinished)`` process-group indices.

        For experiment ymls, returns the process group keys that have not yet
        landed in S3 / the API. For other yml types both lists are empty.
        """
        if self.yml.type == "experiment":
            s3_unf = [
                x
                for x in self.dict["process_groups"].keys()
                if x not in self.dict["process_s3"]
            ]
            api_unf = [
                x
                for x in self.dict["process_groups"].keys()
                if x not in self.dict["process_api"]
            ]
            return s3_unf, api_unf
        return [], []

    def prune_missing_pending(self) -> bool:
        """Drop ``files_pending`` entries that are neither on disk nor declared.

        The healing half of the staging-file fix, and it runs on every read for
        the same reason :meth:`reanchor_recorded_paths` does: a sidecar written
        before the glob was tightened still names a file that was renamed out
        from under it, and nothing else would ever remove that name. An entry
        survives if it exists on disk (it is simply not uploaded yet) or if the
        record's own yml declares it in ``files`` -- a **declared** file that
        has gone missing is a real fault and must stay visible rather than be
        quietly forgotten here.

        Ordered after :meth:`reanchor_recorded_paths` deliberately: an entry
        still in its pre-relocation absolute form would resolve to a path that
        does not exist under the current root, and pruning first would delete
        every one of them.

        Nothing is written back; the next :meth:`write_dict` persists the
        pruned list, so a record that is never synced again is never rewritten.

        Returns:
            True when at least one entry was dropped.
        """
        pending = self.dict.get("files_pending")
        if not pending:
            return False
        # Wrapped whole, for the same reason reanchor_recorded_paths is: this
        # runs inside __init__ for every sidecar the syncer opens, and a record
        # whose yml cannot currently be resolved or parsed must still load. An
        # unreadable yml means "unknown", not "declares nothing" -- pruning
        # against an empty set would discard every pending file it has.
        try:
            missing = [p for p in pending if not self.abspath(p).exists()]
            if not missing:
                return False
            # Read the yml only when there is something to decide; the common
            # case exits above without touching it.
            declared = {
                str(f.get("file_name"))
                for f in (read_meta(self.yml.target).get("files") or [])
                if f.get("file_name")
            }
            dropped = [
                p
                for p in missing
                if p not in declared and os.path.basename(p) not in declared
            ]
        except Exception:
            LOGGER.debug(
                f"Could not resolve {self.prg} against its yml to prune pending "
                "files; leaving the list as found.",
                exc_info=True,
            )
            return False
        if not dropped:
            return False
        LOGGER.warning(
            f"Dropping {len(dropped)} pending file(s) from {self.prg.name} that are "
            f"neither on disk nor declared in the yml: {dropped}"
        )
        self.dict["files_pending"] = [p for p in pending if p not in dropped]
        return True

    def read_dict(self):
        """Reload ``self.dict`` from the ``.prg`` file on disk."""
        self.dict = yml_load(self.prg, fast=True)

    def write_dict(self, new_dict: Optional[dict] = None):
        """Persist the progress dict to the ``.prg`` file as YAML, atomically.

        Written to a sibling ``.tmp`` and moved into place with
        :func:`os.replace`, rather than truncating the live file. A plain
        ``write_text`` leaves a window in which the ``.prg`` on disk is empty or
        half-written, and this file is on a CIFS share where that window is not
        small. Any reader landing in it gets either a parse error or -- worse --
        a *partial* dict, which is one way an experiment ends up with
        ``process_actions_done`` recording actions whose ``process_metas``
        entries are absent: a divergence that cannot be rebuilt once the
        contributing action ymls have moved on, and that used to leave the
        experiment in a permanent re-enqueue loop (see
        :meth:`SyncDriver.sync_process`).

        The in-process hierarchical locks already serialize *writers* for one
        experiment (an action holds its parent's mutex, see
        :meth:`SyncDriver._acquire_hierarchy_locks`), so this is not about two
        syncer tasks racing. It closes the reader-side window, and the
        cross-process one that no asyncio lock can cover.

        Args:
            new_dict: Override dict to write. Defaults to ``self.dict``.
        """
        out_dict = self.dict if new_dict is None else new_dict
        tmp = self.prg.with_suffix(self.prg.suffix + ".tmp")
        tmp.write_text(str(yml_dumps(out_dict)), encoding="utf-8")
        os.replace(tmp, self.prg)

    @property
    def s3_done(self) -> bool:
        """Whether the yml has been pushed to S3."""
        return self.dict["s3"]

    @property
    def api_done(self) -> bool:
        """Whether the yml has been registered with the API."""
        return self.dict["api"]

    def remove_prg(self):
        """Delete the ``.prg`` file from disk."""
        # with self.prglock:
        self.prg.unlink()

    @property
    def quarantine(self) -> Optional[dict]:
        """The ``quarantine`` block, or ``None`` if no failure is recorded."""
        return self.dict.get("quarantine")

    @property
    def is_quarantined(self) -> bool:
        """Whether this record is quarantined (``quarantined_at`` is set)."""
        return bool((self.quarantine or {}).get("quarantined_at"))

    def add_strike(
        self, error: str, n: int, hours: float, now: datetime, immediate: bool = False
    ) -> bool:
        """Record one failed sync pass; return True only on entering quarantine.

        ``immediate`` parks the record now, whatever the strike count and age:
        for a failure no retry can cure (a permanently incomplete process
        group). ``quarantined_at`` is the detection time.

        A block that does not parse (a hand edit, a foreign writer) is replaced
        by a fresh one rather than raised on: a strike is bookkeeping, and
        failing here would turn a failed pass into a crashed worker. A failure
        less than ``QUARANTINE_STRIKE_GAP`` after the last counted one updates
        ``last_error`` but is not a new strike.
        """
        stamp = now.isoformat(timespec="seconds")
        block = self.quarantine or {}
        try:
            strikes = int(block["strikes"])
            datetime.fromisoformat(block["first_failed"])
            first = block["first_failed"]
            last = datetime.fromisoformat(block["last_failed"])
            already = bool(block.get("quarantined_at"))
        except (TypeError, KeyError, ValueError, AttributeError):
            strikes, first, last, already = 0, stamp, None, False
        counted = last is None or now - last >= QUARANTINE_STRIKE_GAP
        if counted:
            strikes += 1
        new_block = {
            "strikes": strikes,
            "first_failed": first,
            "last_failed": stamp if counted else block["last_failed"],
            "quarantined_at": block.get("quarantined_at") if already else None,
            "last_error": str(error)[:QUARANTINE_ERROR_CHARS],
        }
        entered = (
            n > 0
            and not already
            and (immediate or (counted and quarantine_due(new_block, n, hours, now)))
        )
        if entered:
            new_block["quarantined_at"] = stamp
        if (entered and immediate) or (already and block.get("immediate")):
            new_block["immediate"] = True  # display hint; carried across strikes
        self.dict["quarantine"] = new_block
        self.write_dict()
        return entered

    def written_off(self, pidx) -> list:
        """Orders of group ``pidx`` written off and still absent from the record."""
        orders = ((self.dict.get("write_off") or {}).get("groups") or {}).get(pidx, [])
        return [i for i in orders if i not in self.dict["process_actions_done"]]

    def clear_quarantine(self) -> None:
        """Drop the ``quarantine`` block, so the next failure starts afresh."""
        if self.dict.pop("quarantine", None) is not None:
            self.write_dict()


class SyncDriver:
    """Async worker pool that pushes ``RUNS_FINISHED`` ymls to S3 and the API.

    Reads AWS credentials from ``AWS_CONFIG_PATH`` (or from the supplied
    config dict), spawns ``max_tasks`` ``syncer`` coroutines that pop entries
    off a shared queue, and serializes work on a per-experiment lock so
    actions belonging to the same experiment don't race their parent's
    progress dict.

    Attributes:
        progress: In-memory progress objects keyed by yml name.
        running_tasks: Asyncio tasks currently syncing, keyed by ``queue_key``.
    """

    progress: dict[str, Progress]
    running_tasks: dict
    #: Day-complete index file (off-loop IO spec 4.3). Set by the SYNC server
    #: only; ``None`` means every sweep scans every day.
    day_index_path: Optional[Path] = None
    #: A complete day is indexed only once its folder is this old.
    day_index_min_age_days: float = 2.0
    #: Off-loop journal replay started by ``__init__``; ``None`` when this
    #: driver keeps no journal. Always awaited through ``asyncio.shield``.
    _journal_ready: Optional[asyncio.Future] = None

    def __init__(
        self,
        config: dict,
        helaodirs: HelaoDirs,
        postfinish_hooks: Optional[dict] = None,
    ):
        """Configure AWS access, queues, locks, and spawn the syncer workers.

        Args:
            config: Driver/server config dict; supplies AWS keys, bucket,
                and ``max_tasks``.
            helaodirs: Resolved HELAO directory paths for this server.
            postfinish_hooks: The SYNC entry's top-level hook config; ``None``
                selects the default chain (finish-hooks spec §3.2).
        """
        self.config_dict = config
        self.helaodirs = helaodirs
        # Post-finish chain per record level (finish-hooks spec §6). Built at
        # startup so a bad hook config fails here, not on the first record.
        self.postfinish = {
            level: load_hook_set(hook_map, phase="postfinish", level=level)
            for level, hook_map in postfinish_config(
                postfinish_hooks, "SYNC", params=config
            ).items()
        }
        # config_dict is the live world config that /get_config serves, so the
        # AWS credentials merge into a private copy, never into config_dict.
        self._sync_cfg = dict(self.config_dict)
        cparser = ConfigParser()
        if "AWS_CONFIG_PATH" in os.environ:
            with open(os.environ["AWS_CONFIG_PATH"], encoding="utf-8") as f:
                cparser.read_file(f)
            aws_profile = self.config_dict.get("aws_profile", "default")
            if aws_profile in cparser:
                aws_config = dict(cparser[aws_profile])
                self._sync_cfg.update(aws_config)
                self._sync_cfg["aws_config_path"] = os.environ["AWS_CONFIG_PATH"]
                self._sync_cfg["aws_profile"] = aws_profile
                LOGGER.debug(
                    f"aws profile {aws_profile!r} from {os.environ['AWS_CONFIG_PATH']}"
                )

        self.max_tasks = self._sync_cfg.get("max_tasks", 1)
        #: Sync quarantine thresholds (spec Q3/Q4): a record is parked after
        #: this many failed passes once its first failure is this old.
        #: ``quarantine_strikes: 0`` disables parking; strikes still record.
        self.quarantine_strikes = int(self._sync_cfg.get("quarantine_strikes", 5))
        self.quarantine_hours = float(self._sync_cfg.get("quarantine_hours", 24))
        self.day_index_min_age_days = float(
            self._sync_cfg.get("sync_day_index_min_age_days", 2)
        )
        LOGGER.info("checking for aws_config_path")
        if "aws_config_path" in self._sync_cfg:
            os.environ["AWS_CONFIG_PATH"] = self._sync_cfg["aws_config_path"]
            self.aws_session = boto3.Session(
                aws_access_key_id=self._sync_cfg["aws_access_key_id"],
                aws_secret_access_key=self._sync_cfg["aws_secret_access_key"],
                region_name=self._sync_cfg["region"],
            )
            self.s3 = self.aws_session.client("s3")
            self.s3r = boto3.resource("s3")
        else:
            self.aws_session = None
            self.s3 = None
            self.s3r = None
        self.bucket = self._sync_cfg["aws_bucket"]

        #: The unsynced working set (spec §4.1). SYNC is the only writer of
        #: this file; producing servers own their own.
        self.run_journal = (
            RunStateJournal(self.helaodirs.states_root, "SYNC")
            if self.helaodirs.states_root
            else None
        )
        # Replay (and, if corrupt, rebuild) the journal in a worker thread: a
        # rebuild walks the whole run tree (off-loop IO spec 4.1). syncer() and
        # enqueue_yml() wait for it before their first append.
        self._sweep_lock = asyncio.Lock()
        self._scans_running = 0
        self._scans_lock = threading.Lock()  # += / -= run in worker threads
        self._shutdown_event = threading.Event()
        if self.run_journal is not None:
            self._journal_ready = asyncio.ensure_future(
                asyncio.to_thread(self._recover_run_journal_logged)
            )

        # self.progress = {}
        self.sequence_objs = {}
        self.task_queue = asyncio.PriorityQueue()
        self.task_set = set()
        self.running_tasks = {}
        # Hierarchical sync locks, keyed by each yml's path relative to RUNS_*
        # (so the key is stable as the yml moves between RUNS_FINISHED/SYNCED):
        #   - exp_locks: an exclusive per-experiment mutex held by the
        #     experiment sync AND every one of its child actions, so they never
        #     race the shared experiment progress dict / process metas.
        #   - seq_locks: a per-sequence reader/writer lock. Experiments and
        #     actions hold it as readers, so siblings still sync in parallel;
        #     the sequence sync holds it as the writer, which waits for every
        #     in-flight descendant and blocks until it owns the subtree --
        #     guaranteeing a parent never syncs concurrently with a descendant.
        self.exp_locks: dict[str, asyncio.Lock] = {}
        self.seq_locks: dict[str, AsyncRWLock] = {}
        self.aiolock = asyncio.Lock()
        # push happens via async task queue
        # processes are checked after each action push
        # pushing an exp before processes/actions have synced will first enqueue actions
        # then enqueue processes, then enqueue the exp again
        # exp progress must be in memory before actions are checked
        LOGGER.info("creating syncer tasks")
        self.syncer_loops = {
            i: asyncio.create_task(self.syncer(), name=f"syncer_loop__{i}")
            for i in range(self.max_tasks)
        }

    def _recover_run_journal(self) -> None:
        """Replay the SYNC journal, rebuilding from the run tree if it is corrupt.

        A journal that fails to replay is unusable, and its absence reads as
        "every record is done" -- so the rebuild is not optional (spec §4.5).
        A rebuild that could not read some directories is *degraded*: the
        records under them are absent, absence means done, and they will never
        sync. That is louder than a debug line (plan A8).
        """
        if self.run_journal is None:
            return
        try:
            self.run_journal.working_set()
            return
        except ValueError as exc:
            LOGGER.warning(f"SYNC journal is corrupt ({exc}); rebuilding from the run tree.")
        # Records never move, so save_root (<root>/RUNS) is the whole tree a
        # rebuild has to scan.
        self.run_journal = rebuild_from_tree(
            Path(str(self.helaodirs.save_root)),
            self.helaodirs.states_root,
            "SYNC",
        )
        if self.run_journal.unreadable_dirs:
            LOGGER.error(
                f"SYNC journal was rebuilt from a run tree with "
                f"{self.run_journal.unreadable_dirs} unreadable directory(ies). "
                "Records under them are MISSING from the journal, which reads "
                "as done: they will never sync. Fix the permissions and POST "
                "/finish_pending, or delete the journal to force another rebuild."
            )

    def _recover_run_journal_logged(self) -> None:
        """``_recover_run_journal`` for the worker thread: log, never raise.

        In ``__init__`` an exception used to abort startup; in a thread there is
        no caller to raise to, and every journal append awaits this future.
        """
        try:
            self._recover_run_journal()
        except Exception:
            LOGGER.error(
                "SYNC journal recovery failed; the journal is left as found.",
                exc_info=True,
            )

    @property
    def journal_recovering(self) -> bool:
        """True while the journal replays; ``quarantined()`` is empty until then."""
        return self._journal_ready is not None and not self._journal_ready.done()

    def _journal(self, yml_path: Path, state: str) -> None:
        """Append ``state`` for the record at ``yml_path`` to the SYNC journal.

        The uuid comes from a bounded head+tail read, never a full load: a
        sequence yml runs to half a million lines (plan A12). No normalization
        happens here: ``identify_record`` already returns ``str(UUID(...))``,
        which is what makes both appends below agree on a key -- eviction is a
        ``pop`` by this exact string, so a differently-cased or braced uuid
        reaching the journal would pop nothing and leave the record in the
        working set forever.
        """
        if self.run_journal is None:
            return
        uuid, kind, parent = identify_record(yml_path)
        if uuid is None:
            return
        self.run_journal.append(
            uuid,
            str(kind),
            state,
            root_relative(yml_path.parent, self.helaodirs.root),
            parent=parent,
        )

    def has_pending_work(self) -> bool:
        """True while any yml is queued for or actively being synced.

        Consulted by the server's ``/hotreload_busy`` hook so the hot-reload
        watcher will not restart the syncer mid-flight -- action servers get no
        ``--restore``, so a restart would drop the in-memory ``task_queue``.
        """
        return (
            self.task_queue.qsize() > 0
            or bool(self.running_tasks)
            or self._sweep_lock.locked()
            or self._scans_running > 0
            or self.journal_recovering
        )

    def _add_strike(
        self, yml_path: Path, error: str, immediate: bool = False
    ) -> tuple:
        """Blocking half of :meth:`_strike`: parse the yml, add the strike."""
        if _prg_is_complete(Path(yml_path).with_suffix(".prg")):
            return False, {}
        prog = Progress(yml_path)
        entered = prog.add_strike(
            error,
            self.quarantine_strikes,
            self.quarantine_hours,
            datetime.now(),
            immediate,
        )
        return entered, prog.quarantine or {}

    async def _strike(
        self, yml_path: Path, error: str, immediate: bool = False
    ) -> None:
        """Record one failed pass for ``yml_path``; park it if it has earned it.

        The yml parse runs in a thread: a multi-MB sequence yml would otherwise
        starve the event loop on every failed pass. Raises one ``LOGGER.alert`` on the strike that enters quarantine and
        journals the record as ``quarantined``. Never raises: a failure to
        record a strike is logged and dropped, so bookkeeping can never turn a
        failed pass into a dead worker.
        """
        try:
            entered, block = await asyncio.to_thread(
                self._add_strike, yml_path, error, immediate
            )
            if not entered:
                return
            if immediate:
                msg = (
                    f"SYNC quarantined {yml_path} immediately: "
                    f"{block.get('last_error')}. It cannot complete as recorded. "
                    "It will not be retried automatically. POST /finish_yml "
                    "releases it, but it is parked again while the record is "
                    "still absent. POST /write_off records a write-off of the "
                    "missing actions."
                )
            else:
                msg = (
                    f"SYNC quarantined {yml_path} after {block.get('strikes')} "
                    f"failed passes ({block.get('first_failed')} .. "
                    f"{block.get('last_failed')}); last error: "
                    f"{block.get('last_error')}. It will not be retried "
                    "automatically. Fix the cause, then POST /finish_yml with "
                    "this path."
                )
            LOGGER.alert(msg)  # type: ignore[attr-defined]
            self._journal(yml_path, QUARANTINED)
        except Exception:
            LOGGER.error(f"Could not record a sync strike for {yml_path}", exc_info=True)

    def _incomplete_process_groups(self, prog: Progress) -> dict:
        """Process groups of a finished experiment that can never complete.

        ``{group index: [missing action_orders]}``. A group qualifies only when
        it is unfinished, at least one of its actions has synced (an all-absent
        group is a phantom, dropped by :meth:`sync_process`), and one of its
        ``action_order`` values is neither synced nor has *any* action record
        (``-act.yml``, whatever its state) under the experiment dir. A record
        that exists but has not synced is ordinary retry, never listed here.
        Call only once the experiment has no unfinished child (see
        :meth:`sync_yml`). Legacy experiments build their groups from the
        actions they saw, so they never qualify.
        """
        d = prog.dict
        if d["legacy_experiment"]:
            return {}
        done = d["process_actions_done"]
        s3_unf, api_unf = prog.list_unfinished_procs()
        lacking = {
            p: [
                i
                for i in d["process_groups"][p]
                if i not in done and i not in prog.written_off(p)
            ]
            for p in set(s3_unf) | set(api_unf)
        }
        # all-absent groups are phantoms; only partly-synced ones are listed
        lacking = {
            p: m
            for p, m in lacking.items()
            if m and len(m) < len(d["process_groups"][p])
        }
        if not lacking:
            return {}
        on_disk = {
            c.meta.get("action_order") for c in prog.yml.children if c.type == "action"
        }
        gone = {p: [i for i in m if i not in on_disk] for p, m in lacking.items()}
        return {p: m for p, m in gone.items() if m}

    def release_quarantine(self, yml_path: Union[Path, str]) -> bool:
        """Clear ``yml_path``'s quarantine; True if there was one to clear."""
        yml_path = Path(yml_path)
        if not _prg_is_quarantined(yml_path.with_suffix(".prg")):
            return False
        Progress(yml_path).clear_quarantine()
        LOGGER.info(f"Operator released {yml_path} from sync quarantine.")
        return True

    def _append_write_off_ledger(self, entry: dict) -> None:
        """Append to ``STATES/sync_write_off.jsonl`` (skipped without states_root)."""
        if not self.helaodirs.states_root:
            return
        path = Path(self.helaodirs.states_root) / "sync_write_off.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with _WRITE_OFF_LEDGER_LOCK:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    def _write_off(self, yml_path: Path, reason: str, operator: str) -> dict:
        """Blocking half of :meth:`write_off` (sync write-off spec 4.4, steps 1-7).

        Refusals return ``{"ok": False, "error": ...}`` and never create or
        write a ``.prg``: ``Progress`` is built only once the record is known
        to be a quarantined experiment with a ``.prg`` on disk.
        """
        reason = " ".join(str(reason).split())
        operator = " ".join(str(operator).split())
        if not reason or len(reason) > WRITE_OFF_REASON_CHARS:
            err = f"reason must be 1-{WRITE_OFF_REASON_CHARS} characters"
            return {"ok": False, "error": err}
        if not operator or len(operator) > WRITE_OFF_OPERATOR_CHARS:
            err = f"operator must be 1-{WRITE_OFF_OPERATOR_CHARS} characters"
            return {"ok": False, "error": err}
        yml_path = Path(yml_path)
        prg = yml_path.with_suffix(".prg")
        root = Path(str(self.helaodirs.root)).resolve()
        if (
            meta_kind(yml_path) != "exp"
            or not yml_path.is_file()
            or not yml_path.resolve().is_relative_to(root)
            or not prg.exists()
        ):
            err = f"{yml_path} is not an experiment yml with a .prg under root"
            return {"ok": False, "error": err}
        if _prg_is_complete(prg):
            return {"ok": True, "status": "already synced"}
        block = (yml_load(prg, fast=True) or {}).get("write_off")
        if block:
            if _prg_is_quarantined(prg):
                return {
                    "ok": False,
                    "error": "parked again after a write-off, so a strike caused "
                    "it; fix the cause, then POST /finish_yml",
                }
            self._append_write_off_ledger(
                {
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "yml": str(yml_path),
                    "action": "requeue",
                    "operator": operator,
                    "reason": reason,
                    "groups": block.get("groups"),
                }
            )
            return {
                "ok": True,
                "status": "requeued",
                "at": str(block.get("at")),
                "operator": str(block.get("operator")),
            }
        if not _prg_is_quarantined(prg):
            return {"ok": False, "error": f"{yml_path} is not in sync quarantine"}
        prog = self.reconcile_processes(Progress(yml_path))
        found = self._incomplete_process_groups(prog)
        groups = {int(p): list(m) for p, m in found.items()}
        if not groups:
            return {
                "ok": False,
                "error": "not an incomplete-process-group quarantine; "
                "fix the cause and POST /finish_yml",
            }
        at = datetime.now().isoformat(timespec="seconds")
        self._append_write_off_ledger(
            {
                "ts": at,
                "yml": str(yml_path),
                "action": "write_off",
                "operator": operator,
                "reason": reason,
                "groups": groups,
            }
        )
        # int pidx keys: Progress.written_off matches only ints
        prog.dict["write_off"] = {
            "at": at,
            "operator": operator,
            "reason": reason,
            "groups": groups,
        }
        prog.dict.pop("quarantine", None)
        for key in ("process_s3", "process_api"):  # re-push the backlog, marked
            prog.dict[key] = [p for p in prog.dict[key] if p not in groups]
        prog.write_dict()
        return {"ok": True, "status": "written off", "groups": groups}

    async def write_off(
        self, yml_path: Union[Path, str], reason: str, operator: str
    ) -> dict:
        """Close an incomplete-group quarantine with the actions that exist.

        Returns a dict and never raises: a raise would reach the dispatcher as
        an ``RPCError`` and the call would replay (sync write-off spec 4.4).
        The alert and the re-queue run after the locks are released, because
        ``enqueue_yml`` must not hold the sequence lock.
        """
        yml_path = Path(yml_path)
        try:
            async with AsyncExitStack() as stack:
                await self._acquire_hierarchy_locks(stack, yml_path)
                result = await asyncio.to_thread(
                    self._write_off, yml_path, reason, operator
                )
        except Exception as err:
            LOGGER.error(f"Write-off of {yml_path} failed", exc_info=True)
            return {"ok": False, "error": f"{type(err).__name__}: {err}"}
        if not result.get("ok"):
            LOGGER.info(f"Write-off of {yml_path} refused: {result.get('error')}")
            return result
        try:  # the block is durable; a tail failure must not become an HTTP 500
            if result.get("status") == "written off":
                LOGGER.alert(  # type: ignore[attr-defined]
                    f"SYNC write-off of {yml_path} by "
                    f"{' '.join(str(operator).split())}: groups {result['groups']}; "
                    f"reason: {' '.join(str(reason).split())}. It syncs with the "
                    "actions that exist."
                )
            if result.get("status") != "already synced":  # a no-op stays one
                await self.enqueue_yml(yml_path, 1)
        except Exception as err:
            LOGGER.error(f"Write-off tail of {yml_path} failed", exc_info=True)
            return {**result, "warning": f"not re-queued: {type(err).__name__}: {err}"}
        return result

    def quarantined(self) -> list:
        """Quarantined records from the SYNC journal, with their ``.prg`` block.

        Empty when this server keeps no journal. The yml is found by kind
        suffix inside the journalled record directory; ``yml`` is ``None`` if
        it is gone.
        """
        if self.run_journal is None or self.journal_recovering:
            return []
        kind_abbr = {"action": "act", "experiment": "exp", "sequence": "seq"}
        out = []
        for rec in self.run_journal.working_set().values():
            if rec.get("state") != QUARANTINED:
                continue
            rec_dir = Path(str(self.helaodirs.root)) / rec["path"]
            ymls = meta_glob(rec_dir, kind_abbr.get(rec["kind"], RECORD_KINDS))
            entry = {
                "uuid": rec["uuid"],
                "kind": rec["kind"],
                "path": rec["path"],
                "yml": str(ymls[0]) if ymls else None,
            }
            if ymls:
                try:
                    prg = yml_load(ymls[0].with_suffix(".prg"), fast=True)
                    entry.update((prg or {}).get("quarantine") or {})
                except Exception:
                    LOGGER.warning(f"Could not read the .prg beside {ymls[0]}")
            out.append(entry)
        return out

    def try_remove_empty(self, remove_target) -> bool:
        """Recursively ``rmdir`` ``remove_target`` if it (and its subtree) are empty.

        Args:
            remove_target: Directory path to attempt to prune.

        Returns:
            True if ``remove_target`` (and any empty descendants) were
            removed, False otherwise.
        """
        success = False
        contents = glob(os.path.join(remove_target, "*"))
        if len(contents) == 0:
            try:
                os.rmdir(remove_target)
                success = True
            except Exception as err:
                tb = "".join(
                    traceback.format_exception(type(err), err, err.__traceback__)
                )
                LOGGER.error(
                    f"Directory {remove_target} is empty, but could not removed. {repr(err), tb,}"
                )
        else:
            sub_dirs = [x for x in contents if os.path.isdir(x)]
            sub_success = False
            sub_removes = []
            for subdir in sub_dirs:
                sub_removes.append(self.try_remove_empty(subdir))
            sub_success = all(sub_removes)
            sub_files = [x for x in contents if os.path.isfile(x)]
            if not sub_files and sub_success:
                success = True
        return success

    def cleanup_root(self, root_path: str):
        """Prune empty week/date directories under ``RUNS_ACTIVE`` and ``RUNS_FINISHED``.

        Walks the ``<root>/<RUNS_*>/<week>/<date>`` directory layout, attempts
        to remove date directories whose stamp is on or before today and are
        empty, and removes the parent week directory when that also becomes
        empty.

        Args:
            root_path: Base path containing the ``RUNS_*`` trees.
        """
        today = datetime.strptime(datetime.now().strftime("%y%m%d"), "%y%m%d")
        chkdirs = [RunDir.ACTIVE.value, RunDir.FINISHED.value]
        for cd in chkdirs:
            seq_dates = glob(os.path.join(root_path, cd, "*", "*"))
            for datedir in seq_dates:
                if not os.path.isdir(datedir):
                    continue
                try:
                    dateonly = datetime.strptime(os.path.basename(datedir), "%m%d")
                    dateonly.replace(
                        year=datetime.strptime(
                            os.path.basename(os.path.dirname(datedir)), "%y.%U"
                        ).year
                    )
                except ValueError:
                    dateonly = datetime.strptime(os.path.basename(datedir), "%Y%m%d")
                if dateonly <= today:
                    seq_dirs = glob(os.path.join(datedir, "*"))
                    if len(seq_dirs) == 0:
                        self.try_remove_empty(datedir)
                    weekdir = os.path.dirname(datedir)
                    if len(glob(os.path.join(weekdir, "*"))) == 0:
                        self.try_remove_empty(weekdir)

    @staticmethod
    def _rel_under_runs(path: Path) -> Optional[str]:
        """Return ``path`` relative to its run root, or ``None`` if absent.

        The root is ``RUNS``, ``DIAG`` or a legacy ``RUNS_*`` segment. Keying
        locks by a yml's position under it keeps the
        key stable across the ``RUNS_{ACTIVE,FINISHED,SYNCED}`` trees, so the
        same logical record always maps to the same lock as it is moved.
        """
        parts = list(path.parts)
        run_idxs = [i for i, x in enumerate(parts) if is_run_root(x)]
        if not run_idxs:
            return None
        return "/".join(parts[run_idxs[0] + 1 :])

    def _node_keys(self, yml_path: Path) -> tuple:
        """Return ``(seq_key, exp_key)`` lock keys for ``yml_path``.

        Keys are the sequence and experiment *directory* paths relative to the
        ``RUNS_*`` root. ``exp_key`` is ``None`` for sequences (which have no
        experiment level). Returns ``(None, None)`` when the path is not under
        a ``RUNS_*`` tree.

        The layout is ``<runs>/<week>/<date>/<seq>/<exp>/<act>/<name>-*.yml``,
        so the directory levels are counted back from the file name and are
        independent of the week/date naming above the sequence.
        """
        rel = self._rel_under_runs(yml_path)
        if rel is None:
            return None, None
        parts = rel.split("/")
        stem = yml_path.stem
        if stem.endswith("-seq"):
            return "/".join(parts[:-1]), None
        if stem.endswith("-exp"):
            return "/".join(parts[:-2]), "/".join(parts[:-1])
        if stem.endswith("-act"):
            return "/".join(parts[:-3]), "/".join(parts[:-2])
        return None, None

    def _get_seq_lock(self, seq_key: str) -> AsyncRWLock:
        """Get-or-create the per-sequence reader/writer lock for ``seq_key``."""
        lock = self.seq_locks.get(seq_key)
        if lock is None:
            lock = AsyncRWLock()
            self.seq_locks[seq_key] = lock
        return lock

    def _get_exp_lock(self, exp_key: str) -> asyncio.Lock:
        """Get-or-create the exclusive per-experiment mutex for ``exp_key``."""
        lock = self.exp_locks.get(exp_key)
        if lock is None:
            lock = asyncio.Lock()
            self.exp_locks[exp_key] = lock
        return lock

    async def _acquire_hierarchy_locks(self, stack: AsyncExitStack, yml_path: Path):
        """Enter the hierarchical sync locks for ``yml_path`` into ``stack``.

        Locks are always taken outermost-first (sequence before experiment),
        giving a single global acquisition order that rules out deadlock:

        - a **sequence** takes its sequence lock as a *writer*, so it waits for
          every running descendant and excludes new ones;
        - an **experiment** takes its sequence lock as a *reader* (siblings run
          in parallel) plus its own experiment mutex;
        - an **action** takes its sequence lock as a *reader* plus its parent
          experiment's mutex, so it serializes with that experiment's sync and
          its sibling actions while staying concurrent with other experiments.

        Anything not under a ``RUNS_*`` tree (or an unrecognized type) is left
        unlocked.
        """
        seq_key, exp_key = self._node_keys(yml_path)
        if seq_key is None:
            return
        seq_lock = self._get_seq_lock(seq_key)
        if exp_key is None:  # sequence yml
            await stack.enter_async_context(seq_lock.write_locked())
            return
        await stack.enter_async_context(seq_lock.read_locked())
        await stack.enter_async_context(self._get_exp_lock(exp_key))

    async def syncer(self):
        """Worker coroutine: pop one yml off the queue and run :meth:`sync_yml`.

        ``self.max_tasks`` copies of this coroutine run concurrently. The
        hierarchical sync locks (see :meth:`_acquire_hierarchy_locks`) serialize
        a record against its ancestors and descendants while still letting
        unrelated subtrees sync in parallel.
        """
        if self._journal_ready is not None:
            await asyncio.shield(self._journal_ready)
        while True:
            rank, yml_path = await self.task_queue.get()
            LOGGER.debug(f"Acquired {yml_path.name} with priority {rank}.")
            key = queue_key(yml_path)
            self.task_set.discard(key)
            if key in self.running_tasks:
                LOGGER.debug(f"{yml_path} sync is already in progress, skipping.")
                continue
            self.running_tasks[key] = asyncio.current_task()
            try:
                async with AsyncExitStack() as locks:
                    await self._acquire_hierarchy_locks(locks, yml_path)
                    await self.sync_yml(yml_path=yml_path, rank=rank)
            except Exception as exc:
                LOGGER.error(f"Error in syncer worker for {yml_path}", exc_info=True)
                await self._strike(yml_path, f"{type(exc).__name__}: {exc}")
            finally:
                self.running_tasks.pop(key, None)

    def get_progress(self, yml_path: Path) -> Progress:
        """Construct a ``Progress`` for ``yml_path``, creating the ``.prg`` if needed.

        Args:
            yml_path: Path to the yml whose progress is requested.

        Returns:
            A ``Progress`` bound to the resolved yml.
        """
        # ymllockpath = str(yml_path) + ".lock"
        # if not os.path.exists(ymllockpath):
        #     os.makedirs(os.path.dirname(ymllockpath), exist_ok=True)
        #     with open(ymllockpath, "w") as _:
        #         pass
        # ymllock = FileLock(ymllockpath)
        # with ymllock:
        # if yml_path.name in self.progress:
        #     prog = self.progress[yml_path.name]
        #     if not prog.yml.exists:
        #         prog.yml.check_paths()
        #         prog.dict.update({"yml": str(prog.yml.target)})
        #         prog.write_dict()
        # else:
        if not yml_path.exists():
            hy = HelaoYml(yml_path)
            hy.check_paths()
            prog = Progress(hy.target)
            prog.write_dict()
        else:
            prog = Progress(yml_path)
        # self.progress[yml_path.name] = prog
        # return self.progress[yml_path.name]
        return prog

    async def enqueue_yml(
        self,
        upath: Union[Path, str],
        rank: int = 0,
        rank_limit: int = -5,
        prg_state: Optional[tuple] = None,
    ):
        """Add ``upath`` to the sync queue if it is not already queued/running.

        Args:
            upath: yml path to enqueue.
            rank: Priority for the queue entry (lower runs sooner).
            rank_limit: Floor below which enqueue requests are dropped to
                prevent runaway re-queuing.
            prg_state: ``(complete, quarantined)`` for the sibling ``.prg``,
                already read by the startup sweep's scan thread. ``None``
                (every other caller) reads the sidecar here, as before.
        """
        # Wait for the startup journal replay before any check, so no other
        # enqueue can interleave between the dedup check and the put.
        if self.run_journal is not None and self._journal_ready is not None:
            await asyncio.shield(self._journal_ready)
        yml_path = Path(upath) if isinstance(upath, str) else upath
        prg = yml_path.with_suffix(".prg")
        if meta_kind(yml_path) == "prc":
            # A process is an artifact of an experiment's sync, never a record
            # that syncs on its own. It reaches here only by mistake -- most
            # plausibly a hand-POSTed /finish_yml, which ranks an unrecognised
            # suffix -1, above rank_limit, and so enqueues rather than drops.
            LOGGER.info(
                f"{str(yml_path)} is a process artifact, not a syncable record; "
                "skipping enqueue request."
            )
        elif prg_state[1] if prg_state is not None else _prg_is_quarantined(prg):
            # Sync quarantine: every automatic re-queue (startup sweep,
            # finish_pending, parent re-walks) routes through here, so this one
            # check is the whole gate. /finish_yml releases it first.
            LOGGER.info(
                f"{str(yml_path)} is in sync quarantine; skipping enqueue request. "
                "POST /finish_yml with this path once the cause is fixed."
            )
        elif rank < rank_limit:
            LOGGER.debug(
                f"{str(yml_path)} re-queue rank is under {rank_limit}, skipping enqueue request."
            )
        elif queue_key(yml_path) in self.task_set:
            LOGGER.info(f"{str(yml_path)} is already queued, skipping enqueue request.")
        elif queue_key(yml_path) in self.running_tasks:
            LOGGER.debug(
                f"{str(yml_path)} is already running, skipping enqueue request."
            )
        else:
            # async with self.aiolock:
            # The handoff (spec §4.3): the producing server has already
            # evicted this record; SYNC owns it from here until it ships.
            #
            # Not for a record that already shipped. An experiment's finish
            # re-walks its children and re-enqueues the last one after its own
            # sync has closed it out, so an unconditional append writes
            # UNSYNCED *after* the DONE tombstone and the record re-enters the
            # working set for good -- observed on a real launch as the last
            # action of every experiment stuck unsynced with a complete .prg,
            # and the journal reported it pending for good. (`has_pending_work()`
            # reads task_queue/running_tasks, not the journal, so the hot-reload
            # gate is unaffected.) A sweep passes the complete flag it read
            # before yielding, which can be stale by now; sync_yml's "already
            # synced" return journals DONE to close that gap.
            if not (prg_state[0] if prg_state is not None else _prg_is_complete(prg)):
                self._journal(yml_path, UNSYNCED)
            self.task_set.add(queue_key(yml_path))
            await self.task_queue.put((rank, yml_path))
            LOGGER.info(f"Added {str(yml_path)} to syncer queue with priority {rank}.")

    async def sync_yml(
        self,
        yml_path: Path,
        retries: int = 3,
        rank: int = 5,
        force_s3: bool = False,
        force_api: bool = False,
        compress: bool = False,
    ):
        """Run the full sync pipeline for a single yml file.

        Steps: verify the yml is finished and its children are synced,
        reconcile an experiment's processes, run the record's post-finish
        chain (default: ``s3_upload`` then, for sequences,
        ``dispatch_analysis``), and when every blocking hook is done record
        ``DONE`` in the journal, drop lock files and re-queue the parent.
        Nothing moves and nothing is zipped.

        Args:
            yml_path: yml file to sync.
            retries: Number of times to retry pending process sync. Defaults to 3.
            rank: Current queue priority for re-enqueue logic.
            force_s3: Re-push to S3 even if previously done.
            force_api: Re-push to API even if previously done.
            compress: Gzip JSON bodies before uploading to S3.

        Returns:
            On success, the progress dict (minus ``process_metas``) as the
            shipped state; ``True`` if there was nothing to sync; ``False``
            when the yml could not be synced this pass.
        """
        if meta_kind(yml_path) == "prc":
            # Authoritative backstop to enqueue_yml's guard: syncer() calls this
            # directly off the queue, so anything queued before the guard
            # existed would otherwise run. Returning True retires it without a
            # requeue; finish_pending never offers it again because no
            # list_pending* glob matches a -prc.yml suffix.
            LOGGER.info(
                f"{str(yml_path)} is a process artifact, not a syncable record; "
                "not syncing."
            )
            return True
        if not yml_path.exists():
            LOGGER.debug(
                f"{str(yml_path)} does not exist, assume yml has moved to synced."
            )
            return True
        # A worker may have parked this record after the sweep scanned it, so
        # the sweep's flag can be stale. Skip it before any strike-adding work.
        if await asyncio.to_thread(
            _prg_is_quarantined, yml_path.with_suffix(".prg")
        ):
            LOGGER.info(f"{str(yml_path)} is in sync quarantine; not syncing.")
            # A stale sweep enqueue may have journalled UNSYNCED after
            # QUARANTINED; re-assert it so quarantined() still lists the record.
            self._journal(yml_path, QUARANTINED)
            if queue_key(yml_path) in self.running_tasks:
                async with self.aiolock:
                    self.running_tasks.pop(queue_key(yml_path), None)
            self.task_set.discard(queue_key(yml_path))
            return False

        # A parent with a child still queued or running cannot sync this pass.
        # Re-queue it one rank lower, as the full child check below would, but
        # without parsing it: a 296-experiment -seq.yml (9.7 MB, ~4 s a parse)
        # re-entered every ~15 s and starved the event loop for minutes.
        if meta_kind(yml_path) != "act":
            # A shipped child re-posted to the queue is not one to wait for:
            # it returns at once without re-queuing this parent, which would
            # then be dropped below rank_limit and lost until a restart.
            children = await asyncio.to_thread(
                lambda: meta_glob(yml_path.parent, ("exp", "act"), "*/*")
            )
            busy = [
                c.name
                for c in children
                if c.stem.endswith(("-exp", "-act"))
                and (queue_key(c) in self.task_set or queue_key(c) in self.running_tasks)
                and not _prg_is_complete(c.with_suffix(".prg"))
            ]
            if busy:
                LOGGER.debug(
                    f"Cannot sync {str(yml_path)}, {len(busy)} child(ren) still "
                    "queued or running; re-queuing without parsing."
                )
                if queue_key(yml_path) in self.running_tasks:
                    async with self.aiolock:
                        self.running_tasks.pop(queue_key(yml_path))
                self.task_set.discard(queue_key(yml_path))
                await self.enqueue_yml(yml_path, rank - 1)
                return False

        # Parsing a large record holds a thread, not the event loop.
        prog = await asyncio.to_thread(self.get_progress, yml_path)
        if not prog:
            LOGGER.debug(
                f"{str(yml_path)} does not exist, assume yml has moved to synced."
            )
            return True

        if prog.yml.status == "synced":
            LOGGER.debug(
                f"Cannot sync {str(prog.yml.target)}, status is already 'synced'."
            )
            # The enqueue may have journaled UNSYNCED from stale state (a sweep
            # scans before workers ship what it found, or a /finish_pending
            # races a worker). Close it out here, once for every caller; a
            # repeat DONE is a no-op that compaction drops.
            self._journal(yml_path, DONE)
            return True

        LOGGER.debug(
            f"{str(prog.yml.target)} status is not synced, checking for finished."
        )

        if prog.yml.status == "active":
            LOGGER.debug(
                f"Cannot sync {str(prog.yml.target)}, status is not 'finished'."
            )
            return False

        LOGGER.debug(f"{str(prog.yml.target)} status is finished, proceeding.")

        if prog.yml.type == "action" and prog.yml.parent_yml is None:
            # Syncing an orphan is worse than deferring it. The upload and the
            # move to RUNS_SYNCED both succeed, and only then does
            # update_process need the parent -- so the record lands in
            # RUNS_SYNCED having never been folded into a process, and the
            # worker dies on the way out. Leave it in RUNS_FINISHED; the
            # parent's own sync re-enqueues every finished child once the
            # parent exists.
            LOGGER.info(
                f"Cannot sync {str(prog.yml.target)}, its parent record yml is "
                "not on disk yet."
            )
            return False

        # first check if child objects are registered with API (non-actions).
        # Concurrency with descendants is prevented by the hierarchical sync
        # locks acquired in the syncer worker, so this method only needs to
        # gate on child *sync status*, not on whether children are running.
        if prog.yml.type != "action":
            # Each property loads every child yml; enumerate once, off the loop.
            active_children, finished_children = await asyncio.to_thread(
                lambda: (prog.yml.active_children, prog.yml.finished_children)
            )
            # An estopped child left stranded in RUNS_ACTIVE is terminal: it will
            # never finish or move on its own, so it must not block the parent
            # forever. Only genuinely-still-running (non-estopped) active children
            # gate the parent. The estopped ones' process contributions are still
            # picked up by reconcile_processes (which reads active children too).
            blocking_active = [c for c in active_children if not c.is_estopped]
            if blocking_active:
                LOGGER.debug(
                    f"Cannot sync {str(prog.yml.target)}, children are still 'active'."
                )
                return False
            if active_children:
                LOGGER.warning(
                    f"{str(prog.yml.target)} has {len(active_children)} estopped "
                    f"child(ren) stranded in RUNS_ACTIVE; treating as terminal and "
                    f"proceeding with sync."
                )
            if finished_children:
                LOGGER.debug(
                    f"Cannot sync {str(prog.yml.target)}, children are not 'synced'."
                )
                if all(
                    _prg_is_quarantined(c.target.with_suffix(".prg"))
                    for c in finished_children
                ):
                    # Every unshipped child is parked: nothing this parent does
                    # can change that. Re-queueing it (and, via the gate, the
                    # children) only burns rank on a quarantined subtree; the
                    # operator's /finish_yml on a child re-queues the parent
                    # once that child ships.
                    LOGGER.info(
                        f"{str(prog.yml.target)}: every unsynced child is in sync "
                        "quarantine; not re-queuing."
                    )
                    return False
                # Re-queue this parent *below* its children, and decrement the
                # rank on every pass so the rank_limit floor in enqueue_yml
                # eventually bounds the retries. Re-queuing at a higher rank
                # (rank + 1) never approaches the floor, so a child that keeps
                # failing (or can't be synced) would re-queue the parent
                # forever -- the infinite loop this method must avoid.
                parent_rank = rank - 1
                child_rank = parent_rank - 1
                LOGGER.debug(
                    f"Adding 'finished' children to sync queue at rank {child_rank} "
                    f"(higher priority than parent rank {parent_rank})."
                )
                # Re-submit every unsynced child. enqueue_yml is the single
                # dedup point: a child still queued/running is skipped, while a
                # child whose sync failed (and so left task_set/running_tasks)
                # is re-queued at strictly higher priority than this parent.
                for child in finished_children:
                    await self.enqueue_yml(child.target, child_rank)
                    LOGGER.info(str(child.target))
                LOGGER.debug(
                    f"Re-adding {str(prog.yml.target)} to sync queue at rank {parent_rank}."
                )
                # The worker registered the queued path, which the target can
                # differ from; release both spellings before re-queuing.
                if queue_key(yml_path) in self.running_tasks:
                    async with self.aiolock:
                        self.running_tasks.pop(queue_key(yml_path))
                self.task_set.discard(queue_key(yml_path))
                self.task_set.discard(queue_key(prog.yml.target))
                await self.enqueue_yml(prog.yml.target, parent_rank)
                LOGGER.debug(f"{str(prog.yml.target)} re-queued, exiting.")
                return False

        LOGGER.debug(f"{str(prog.yml.target)} children are synced, proceeding.")

        if prog.yml.type == "experiment":
            # Rebuild process metas from the on-disk action ymls before the
            # chain flushes them (see reconcile_processes).
            prog = self.reconcile_processes(prog)
            # Every child is shipped here, so an action_order with no record
            # at all is lost for good: no retry can complete its group. Park the
            # experiment now (not after the strike/age threshold) and alert;
            # nothing is force-closed. /finish_yml releases it.
            incomplete = self._incomplete_process_groups(prog)
            if incomplete:
                metas = prog.dict["process_metas"]
                why = (
                    "; ".join(
                        f"process group {p} ({metas.get(p, {}).get('process_uuid')}) "
                        f"has no action record for action_order {m}"
                        for p, m in sorted(incomplete.items())
                    )
                    + " (likely an operator skip or E-STOP mid-group, or an "
                    "action lost at a crash)"
                )
                if self.quarantine_strikes <= 0:
                    # Parking is disabled, so _strike stays silent; say why
                    # this pass failed.
                    LOGGER.error(f"{str(prog.yml.target)}: {why}")
                await self._strike(prog.yml.target, why, immediate=True)
                return False

        # The S3 leg and the analysis dispatch are post-finish hooks now
        # (finish-hooks spec §6): s3_upload (blocking) and dispatch_analysis
        # (non-blocking) by default, whatever `postfinish_hooks` names
        # otherwise. The chain keeps its own state in the .prg.
        synced = await run_postfinish_chain(
            self,
            prog,
            opts={
                "retries": retries,
                "force_s3": force_s3,
                "force_api": force_api,
                "compress": compress,
            },
        )
        if not synced:
            LOGGER.info(
                f"{str(prog.yml.target)} is not synced after this pass; it stays "
                "in place for the next scan."
            )
            chain = self.postfinish[prog.yml.type].hooks
            failed = [
                f"{name}: {entry.get('error')}"
                for name, entry in (prog.dict.get("hooks") or {}).items()
                if entry.get("state") == "failed"
                and getattr(chain.get(name), "blocking", False)
            ]
            await self._strike(
                prog.yml.target,
                failed[0] if failed else "post-finish chain did not complete",
            )
            return False

        yml_target_name = prog.yml.target.name
        yml_type = prog.yml.type

        # Every blocking hook is done. Nothing moves and nothing is zipped: the
        # record stays where it was written, and the .prg sidecar beside its
        # yml -- now holding "synced: true" -- is the receipt that it shipped,
        # which is exactly what rebuild_from_tree reads back (spec 4.5 D8, D9).
        self._journal(yml_path, DONE)
        for lock_path in prog.yml.lock_files:
            lock_path.unlink()
        prog.yml.warn_unregistered_files()
        LOGGER.debug(f"{yml_target_name} synced in place.")

        if queue_key(yml_path) in self.running_tasks:
            LOGGER.debug(f"Removing {yml_target_name} from running_tasks.")
            async with self.aiolock:
                self.running_tasks.pop(queue_key(yml_path))

        # Re-queue the parent at its entry rank (finish_yml's ranks). A
        # parent with unsynced children re-queues itself one rank lower per
        # pass, and enqueue_yml drops it below rank_limit -- silently, at
        # DEBUG. A sequence whose actions were still uploading spent that
        # budget and never synced (so never dispatched its auto-analysis)
        # until a restart swept it up. Shipping a child is the event the
        # parent was waiting on, so hand it a fresh budget here.
        if yml_type != "sequence":
            parent_yml = prog.yml.parent_yml
            if parent_yml is not None:
                parent_rank = 1 if yml_type == "action" else 2
                await self.enqueue_yml(parent_yml, parent_rank)

        return_dict = {k: d for k, d in prog.dict.items() if k != "process_metas"}
        return return_dict

    def update_process(self, act_yml: HelaoYml, act_meta: dict) -> Progress:
        """Fold a finished action into its parent experiment's process metadata.

        Determines which process group the action contributes to (handling
        the legacy "finisher index" path for experiments without an explicit
        ``process_groups``), merges ``process_contrib`` keys from the action
        into the process meta, deduplicates ``samples_in``/``samples_out``,
        and records the action in ``process_actions_done``.

        Args:
            act_yml: yml wrapper for the finished action.
            act_meta: Action metadata dict.

        Returns:
            The updated experiment ``Progress``.
        """
        exp_path = Path(act_yml.parent_path)
        exp_prog = self.get_progress(exp_path)
        # with exp_prog.prglock:
        act_idx = act_meta["action_order"]

        # Idempotency guard: skip an action whose contribution is already folded
        # into process_metas, so update_process is safe to replay (required for
        # reconcile_processes to rebuild from on-disk ymls after a reset or
        # cross-run resume). The guard keys on action_uuid, NOT action_order:
        # split actions (Base.split_action bumps action_split but keeps
        # action_order) produce several ymls sharing one action_order, each with
        # a distinct uuid and its own samples/files -- all must be folded.
        # process_actions_done stays order-keyed for the completion gate.
        act_uuid = act_meta.get("action_uuid")
        if act_uuid is not None:
            folded_uuids = {
                str(a.get("action_uuid"))
                for m in exp_prog.dict["process_metas"].values()
                for a in m.get("dispatched_actions_abbr", [])
            }
            if str(act_uuid) in folded_uuids:
                return exp_prog
        elif act_idx in exp_prog.dict["process_actions_done"]:
            return exp_prog

        # Is this uuid a re-attempt of an (action_order, action_split) another uuid
        # already filled (a --restore re-run, an errored retry)? A later split of
        # the same action differs in action_split and is not one.
        reattempt = False
        if act_uuid is not None:
            seen = exp_prog.dict.setdefault("process_action_keys", {})
            key = [act_idx, act_meta.get("action_split", 0)]
            reattempt = any(v == key for v in seen.values())
            seen[str(act_uuid)] = key

        # handle legacy experiments (no pre-declared process_order_groups)
        if exp_prog.dict["legacy_experiment"]:
            # if action is a process finisher, add to exp progress
            if act_meta["process_finish"]:
                exp_prog.dict["legacy_finisher_idxs"] = sorted(
                    set(exp_prog.dict["legacy_finisher_idxs"]).union([act_idx])
                )
            pf_idxs = exp_prog.dict["legacy_finisher_idxs"]
            pidx = (
                len(pf_idxs)
                if act_idx > max(pf_idxs + [-1])
                else pf_idxs.index(min(x for x in pf_idxs if x >= act_idx))
            )
            exp_prog.dict["process_groups"][pidx] = exp_prog.dict["process_groups"].get(
                pidx, []
            )
            if act_idx not in exp_prog.dict["process_groups"][pidx]:
                exp_prog.dict["process_groups"][pidx].append(act_idx)
            pidxs = [pidx]
        else:
            pidxs = [
                k for k, l in exp_prog.dict["process_groups"].items() if act_idx in l
            ]
            if not pidxs:
                # An executed action that belongs to no declared process group
                # contributes nothing; skip it rather than raising IndexError
                # (which would abort the whole syncer worker mid-experiment).
                LOGGER.warning(
                    f"Action order {act_idx} ({act_yml.target.name}) is not a member "
                    f"of any process group for {exp_prog.yml.target.name}; skipping "
                    f"process contribution."
                )
                return exp_prog
            if len(pidxs) > 1:
                # An action_order declared in more than one process group
                # contributes to EACH of them. Folding into only the first (the
                # old matches[0] behavior) left the other groups without a meta,
                # so sync_process found "actions but no meta" and the experiment
                # never finished. Fold into all matching groups.
                LOGGER.warning(
                    f"Action order {act_idx} ({act_yml.target.name}) belongs to "
                    f"multiple process groups {pidxs} in "
                    f"{exp_prog.yml.target.name}; folding into all of them."
                )

        # Build or extend the process meta for every group this action belongs
        # to. This runs for BOTH legacy and non-legacy experiments. The legacy
        # branch previously stopped after bucketing the action, never populating
        # process_metas, so a legacy experiment could never finish syncing --
        # sync_process looped forever on "process index {pidx} is missing".
        for pidx in pidxs:
            if pidx not in exp_prog.dict["process_metas"]:
                process_meta = {
                    k: v
                    for k, v in exp_prog.yml.meta.items()
                    if k
                    in [
                        "sequence_uuid",
                        "experiment_uuid",
                        "orchestrator",
                        "access",
                        "dummy",
                        "simulation",
                        "run_type",
                        "campaign_name",
                        "campaign_uuid",
                        "run_id",
                    ]
                }
                if "data_request_id" in exp_prog.yml.meta:
                    process_meta["data_request_id"] = exp_prog.yml.meta[
                        "data_request_id"
                    ]
                process_meta["process_params"] = exp_prog.yml.meta.get(
                    "experiment_params", {}
                )
                process_meta["technique_name"] = exp_prog.yml.meta.get(
                    "technique_name", exp_prog.yml.meta["experiment_name"]
                )
                process_list = exp_prog.yml.meta.get("process_list", [])
                process_input_str = f"{exp_prog.yml.meta['experiment_uuid']}__{pidx}"
                process_uuid = (
                    process_list[pidx]
                    if process_list
                    else str(gen_uuid(process_input_str))
                )
                process_meta["process_uuid"] = process_uuid
                process_meta["process_group_index"] = pidx
                process_meta["dispatched_actions_abbr"] = []
            else:
                process_meta = exp_prog.dict["process_metas"][pidx]

            # fold this action into the process meta
            process_meta["dispatched_actions_abbr"].append(
                ShortActionModel.model_validate(act_meta).clean_dict(strip_private=True)
            )
            if act_idx == min(exp_prog.dict["process_groups"][pidx]):
                process_meta["process_timestamp"] = act_meta["action_timestamp"]
            if "technique_name" in act_meta:
                process_meta["technique_name"] = act_meta["technique_name"]
            tech_name = process_meta["technique_name"]
            if isinstance(tech_name, list):
                split_technique = tech_name[act_meta.get("action_split", 0)]
                process_meta["technique_name"] = split_technique
            for pc in act_meta["process_contrib"]:
                if pc not in act_meta:
                    continue
                contrib = act_meta[pc]
                if pc == "action_params":
                    # produced values live in action_output; output wins
                    contrib = {**(contrib or {}), **(act_meta.get("action_output") or {})}
                new_name = pc.replace("action_", "process_")
                if new_name not in process_meta:
                    # copy mutable contribs so multiple groups (and repeated
                    # folds) never alias the same list/dict object
                    process_meta[new_name] = (
                        copy(contrib) if isinstance(contrib, (list, dict)) else contrib
                    )
                elif isinstance(contrib, dict):
                    process_meta[new_name].update(contrib)
                elif isinstance(contrib, list):
                    process_meta[new_name] += contrib
                else:
                    process_meta[new_name] = contrib
                # deduplicate sample lists
                if new_name in ["samples_in", "samples_out"]:
                    actuuid_order = {
                        x["action_uuid"]: x["orch_submit_order"]
                        for x in process_meta["dispatched_actions_abbr"]
                    }
                    sample_list = process_meta[new_name]
                    dedupe_dict = defaultdict(list)
                    deduped_samples = []
                    for si, x in enumerate(sample_list):
                        sample_label = x.get("global_label", False)
                        if not sample_label:
                            continue
                        actuuid = [
                            y for y in x["action_uuid"] if y in actuuid_order.keys()
                        ]
                        if not actuuid:
                            actorder = si
                        else:
                            actorder = actuuid_order[actuuid[0]]
                        dedupe_dict[sample_label].append((actorder, si))
                    if new_name == "samples_in":
                        deduped_samples = [
                            sample_list[min(v)[1]] for v in dedupe_dict.values()
                        ]
                    elif new_name == "samples_out":
                        deduped_samples = [
                            sample_list[max(v)[1]] for v in dedupe_dict.values()
                        ]
                    if deduped_samples:
                        process_meta[new_name] = deduped_samples
            exp_prog.dict["process_metas"][pidx] = process_meta
            # A re-attempt (see ``reattempt``) of an action whose group was
            # already pushed without it: reopen the group so the next sync_process
            # pass re-pushes it, overwriting process/{uuid}.json and the -prc.yml;
            # a re-push is not a failure, so no strike is recorded. Any other new
            # uuid (a later split) leaves a pushed group alone, as it always did.
            if reattempt:
                for done_key in ("process_s3", "process_api"):
                    if pidx in exp_prog.dict[done_key]:
                        exp_prog.dict[done_key].remove(pidx)

        # register finished action in process_actions_done {order: ymltargetname}
        exp_prog.dict["process_actions_done"].update({act_idx: act_yml.target.name})
        exp_prog.write_dict()
        return exp_prog

    def reconcile_processes(self, exp_prog: Progress) -> Progress:
        """Rebuild an experiment's process bookkeeping from its on-disk actions.

        ``process_metas`` / ``process_actions_done`` are accumulated one action
        at a time as each child syncs, and live only in the experiment's
        ``.prg``. That state is lost whenever the ``.prg`` is reset or recreated
        -- after a partial sync, a ``reset_sync``, or a cross-run resume where
        the contributing actions already moved to ``RUNS_SYNCED`` and so are
        never re-enqueued (``list_pending_acts`` only scans ``RUNS_FINISHED``).
        A fresh ``.prg`` then has empty ``process_metas`` and the experiment can
        never finish syncing.

        This replays every child action yml found on disk (any status) through
        :meth:`update_process`, which is idempotent, so the process metadata is
        reconstructed from the authoritative source instead of being lost.

        Args:
            exp_prog: Experiment progress to reconcile.

        Returns:
            The reconciled experiment ``Progress`` (a fresh object).
        """
        if exp_prog.yml.type != "experiment":
            return exp_prog
        for child in exp_prog.yml.children:
            if child.type != "action":
                continue
            child_meta = child.meta
            if not child_meta.get("process_contrib", False):
                continue
            exp_prog = self.update_process(child, child_meta)
        return exp_prog

    async def sync_process(self, exp_prog: Progress, force: bool = False) -> Progress:
        """Push pending processes for an experiment to S3 and the API.

        For each process group not yet flagged in ``process_s3`` /
        ``process_api`` and whose contributing actions are complete (or when
        ``force`` is true), writes a local ``*-prc.json``, uploads the JSON to
        S3, and registers it with the API.

        Args:
            exp_prog: Experiment progress to process.
            force: Push even if the usual completion conditions aren't met.

        Returns:
            The same ``exp_prog`` with updated ``process_s3`` / ``process_api`` lists.
        """
        s3_unfinished, api_unfinished = exp_prog.list_unfinished_procs()
        for pidx in s3_unfinished:
            pidx = pidx
            gids = exp_prog.dict["process_groups"][pidx]
            push_condition = False
            if force:
                push_condition = force
            elif exp_prog.dict["legacy_experiment"]:
                push_condition = max(gids) in exp_prog.dict[
                    "legacy_finisher_idxs"
                ] and all(i in exp_prog.dict["process_actions_done"] for i in gids)
            else:
                push_condition = (
                    all(i in exp_prog.dict["process_actions_done"] for i in gids)
                    and exp_prog.dict["process_metas"].get(pidx, {}) != {}
                )

            if push_condition:
                if pidx not in exp_prog.dict["process_metas"]:
                    # No process meta even after reconcile_processes replayed
                    # every on-disk action. Decide by whether any contributing
                    # action actually exists for this group.
                    gids = exp_prog.dict["process_groups"].get(pidx, [])
                    done_gids = [
                        i for i in gids if i in exp_prog.dict["process_actions_done"]
                    ]
                    if not done_gids:
                        # Phantom group: declared in process_order_groups at
                        # orch plan time, but its contributing action was never
                        # dispatched/synced (skipped or removed from the queue).
                        # Drop it so the experiment can finish instead of looping
                        # on reset_sync + re-enqueue forever.
                        LOGGER.warning(
                            f"Process group {pidx} in {str(exp_prog.yml.target)} has "
                            f"no contributing actions on disk; dropping it so the "
                            f"experiment can finish."
                        )
                        exp_prog.dict["process_groups"].pop(pidx, None)
                        if pidx not in exp_prog.dict["process_s3"]:
                            exp_prog.dict["process_s3"].append(pidx)
                        if pidx not in exp_prog.dict["process_api"]:
                            exp_prog.dict["process_api"].append(pidx)
                        exp_prog.write_dict()
                        continue
                    # Contributing actions are recorded, but their meta is
                    # missing after reconcile replayed everything on disk. Whether
                    # that is retryable depends entirely on whether any of those
                    # actions is still *readable*, because the action yml is the
                    # only thing a meta can be rebuilt from.
                    on_disk = {
                        c.meta.get("action_order")
                        for c in exp_prog.yml.children
                        if c.type == "action"
                    }
                    if set(done_gids) & on_disk:
                        # Rebuildable: an action is there and reconcile still did
                        # not produce a meta, so something else went wrong on this
                        # pass. Skip rather than wiping and re-queuing the whole
                        # subtree; the next pass can legitimately succeed.
                        LOGGER.error(
                            f"Process group {pidx} in {str(exp_prog.yml.target)} has "
                            f"contributing actions {done_gids} on disk but no process "
                            f"meta after reconcile; skipping this pass."
                        )
                        continue
                    # Unrebuildable: process_actions_done records actions whose
                    # ymls have left every tree HelaoYml.children scans (they
                    # synced and were swept into the zipped sequence), so no pass
                    # will ever rebuild this meta. Leaving it unfinished is what
                    # kept such experiments in a permanent re-enqueue loop --
                    # sync_yml returns False forever and anything that touches the
                    # experiment starts it again. Park it exactly as a phantom
                    # group is parked, but alert rather than warn: a process that
                    # existed is being written off, which is a data-completeness
                    # loss a human needs to see, not a bookkeeping tidy-up.
                    # ``alert`` is installed onto Logger by helao_logging with a
                    # setattr, which static analysis cannot see.
                    LOGGER.alert(  # type: ignore[attr-defined]
                        f"Process group {pidx} in {str(exp_prog.yml.target)} records "
                        f"contributing actions {done_gids} whose ymls are no longer on "
                        f"disk and whose process meta is gone; it cannot be rebuilt. "
                        f"Parking the group so the experiment can finish -- this "
                        f"process will NOT be uploaded. Recover it by restoring the "
                        f"action ymls to RUNS_FINISHED and re-running finish_yml."
                    )
                    exp_prog.dict["process_groups"].pop(pidx, None)
                    if pidx not in exp_prog.dict["process_s3"]:
                        exp_prog.dict["process_s3"].append(pidx)
                    if pidx not in exp_prog.dict["process_api"]:
                        exp_prog.dict["process_api"].append(pidx)
                    exp_prog.write_dict()
                    continue
                meta = exp_prog.dict["process_metas"][pidx]
                uuid_key = meta["process_uuid"]
                model = ProcessModel.model_validate(
                    {**meta, "missing_action_orders": exp_prog.written_off(pidx) or None}
                ).clean_dict(strip_private=True)
                # write to local yml
                # Beside the -exp.yml, inside the RUNS_* tree, so the sequence
                # zip carries its own process identity. It used to go to
                # helaodirs.process_root, which zip_dir never reaches -- so an
                # archived sequence recorded no process identity at all and
                # every repair tool had to consult a parallel tree that might
                # no longer be beside the zip it was repairing.
                save_dir = str(exp_prog.yml.target.parent)
                prc_path = os.path.join(
                    save_dir,
                    f"{pidx}__{uuid_key}__{meta['technique_name']}-prc.json",
                )
                # an existing legacy -prc.yml is rewritten in place, so hash
                # whatever write_meta resolves to, not the .json name
                prior = resolve_meta_path(prc_path)
                old_bytes = prior.read_bytes() if prior.exists() else None
                written = write_meta(prc_path, model)
                # a re-push after a write-off rewrites the record (spec §5);
                # an S3 retry that leaves the bytes alone logs nothing
                if old_bytes is None or old_bytes != written.read_bytes():
                    await log_artifact_hashes(
                        [written],
                        kind="prc",
                        owner_uuid=uuid_key,
                        event=(
                            "artifact_final"
                            if old_bytes is None
                            else "artifact_rewritten"
                        ),
                        reason=None if old_bytes is None else "process_repush",
                    )
                # sync to s3
                meta_s3_key = f"process/{uuid_key}.json"
                s3_success = await self.to_s3(model, meta_s3_key)
                if s3_success:
                    exp_prog.dict["process_s3"].append(pidx)
                    exp_prog.write_dict()
        for pidx in api_unfinished:
            gids = exp_prog.dict["process_groups"].get(pidx)
            # a group dropped as phantom in the s3 loop above is gone from
            # process_groups; skip it here too (its pidx was already flagged done)
            if gids is None or pidx not in exp_prog.dict["process_metas"]:
                continue
            if all(
                i in exp_prog.dict["process_actions_done"]
                or i in exp_prog.written_off(pidx)
                for i in gids
            ):
                meta = exp_prog.dict["process_metas"][pidx]
                # The API push is retired (see sync_yml), but the meta is still
                # validated here so a malformed process fails loudly instead of
                # being marked done.
                ProcessModel.model_validate(meta)
                exp_prog.dict["process_api"].append(pidx)
                exp_prog.write_dict()
        return exp_prog

    async def to_s3(
        self,
        msg: Union[dict, Path],
        target: str,
        retries: int = 5,
        compress: bool = False,
    ) -> bool:
        """Upload a dict (as JSON) or a file to the configured S3 bucket.

        Args:
            msg: Dict to serialize to JSON, or file path to upload as-is.
            target: Destination key inside the bucket.
            retries: Number of retries (each waits 30s) before giving up.
            compress: If ``msg`` is a dict, gzip it and append ``.gz`` to ``target``.

        Returns:
            True on successful upload (or when S3 is not configured at all),
            False if all retries failed.
        """
        try:
            if self.s3 is None:
                LOGGER.info("S3 is not configured. Skipping to S3 upload.")
                return True
            if isinstance(msg, dict):
                LOGGER.debug("Converting dict to json.")
                uploader = self.s3.upload_fileobj
                if compress and not target.endswith(".gz"):
                    target = f"{target}.gz"

                def next_body() -> Union[io.BytesIO, str]:
                    """A fresh payload buffer for one attempt.

                    Built per attempt, never reused. A failed
                    ``upload_fileobj`` leaves the buffer partly consumed, so a
                    retry that sent it again would upload a truncated body --
                    and report it as a success. s3transfer's cleanup may also
                    *close* it, where rewinding instead raises ``ValueError:
                    I/O operation on closed file``.
                    """
                    body: Union[io.BytesIO, str] = io.BytesIO(json.dumps(msg).encode())
                    if compress:
                        gzipped = io.BytesIO()
                        with gzip.GzipFile(fileobj=gzipped, mode="wb") as f:
                            f.write(body.read())
                        gzipped.seek(0)
                        body = gzipped
                    return body

            else:
                LOGGER.debug("Converting path to str")
                uploader = self.s3.upload_file
                path_str = str(msg)

                def next_body() -> Union[io.BytesIO, str]:
                    """The source path. ``upload_file`` re-opens it per attempt."""
                    return path_str

            for i in range(retries + 1):
                if i > 0:
                    LOGGER.info(f"S3 retry [{i}/{retries}]: {self.bucket}, {target}")
                try:
                    # The body is built in the worker too: json.dumps + gzip of
                    # a data file up to 1 GB must not run on the loop (off-loop
                    # IO spec section 5). Still one fresh body per attempt.
                    await asyncio.to_thread(
                        lambda: uploader(next_body(), self.bucket, target)
                    )
                    return True
                except Exception:
                    LOGGER.error(
                        f"Failed to upload {target} to S3, retrying in 30 seconds",
                        exc_info=True,
                    )
                    await asyncio.sleep(30)
            LOGGER.info(f"Did not upload {target} after {retries} tries.")
            return False
        except Exception:
            LOGGER.error(f"Could not push {target}.", exc_info=True)
            return False

    def list_pending(self, omit_manual_exps: bool = True) -> list:
        """Return ``*-seq`` record (``.json`` or legacy ``.yml``) paths that have not shipped yet.

        Args:
            omit_manual_exps: Skip files containing ``manual_orch_seq``.

        Returns:
            List of pending sequence yml file paths.
        """
        finished_dir = str(self.helaodirs.save_root).replace(
            RunDir.ACTIVE.value, RunDir.FINISHED.value
        )
        pending = [str(p) for p in meta_glob(finished_dir, "seq", "*/*/*/*")]
        if omit_manual_exps:
            pending = [x for x in pending if "manual_orch_seq" not in x]
        pending = _pending_only(pending)
        LOGGER.info(f"Found {len(pending)} pending sequences.")
        return pending

    def list_pending_acts(self, omit_manual_exps: bool = True) -> list:
        """Return ``*-act`` record (``.json`` or legacy ``.yml``) paths that have not shipped yet.

        Args:
            omit_manual_exps: Skip files containing ``manual_orch_seq``.

        Returns:
            List of pending action yml file paths.
        """
        finished_dir = str(self.helaodirs.save_root).replace(
            RunDir.ACTIVE.value, RunDir.FINISHED.value
        )
        pending = [str(p) for p in meta_glob(finished_dir, "act", "*/*/*/*/*/*")]
        if omit_manual_exps:
            pending = [x for x in pending if "manual_orch_seq" not in x]
        pending = _pending_only(pending)
        LOGGER.info(f"Found {len(pending)} pending actions.")
        return pending

    def list_pending_exps(self, omit_manual_exps: bool = True) -> list:
        """Return ``*-exp`` record (``.json`` or legacy ``.yml``) paths that have not shipped yet.

        Args:
            omit_manual_exps: Skip files containing ``manual_orch_seq``.

        Returns:
            List of pending experiment yml file paths.
        """
        finished_dir = str(self.helaodirs.save_root).replace(
            RunDir.ACTIVE.value, RunDir.FINISHED.value
        )
        pending = [str(p) for p in meta_glob(finished_dir, "exp", "*/*/*/*/*")]
        if omit_manual_exps:
            pending = [x for x in pending if "manual_orch_seq" not in x]
        pending = _pending_only(pending)
        LOGGER.info(f"Found {len(pending)} pending experiments.")
        return pending

    async def finish_pending(
        self, omit_manual_exps: bool = True, actions_first: bool = False
    ) -> list:
        """Enqueue every pending sequence (and optionally actions/experiments first).

        For each pending yml, any existing ``.progress`` sibling under
        ``RUNS_SYNCED`` triggers :meth:`reset_sync` before the yml is queued.

        **That reset is dead for anything this build writes, deliberately so.**
        :class:`Progress` writes ``.prg``; ``.progress`` is the legacy sidecar
        name, kept only in :meth:`reset_sync`'s and :meth:`unsync_dir`'s delete
        filters. So a yml queued from here keeps its ``.prg`` and *resumes*.
        Widening the test to ``.prg`` would invert that: every partially synced
        run would be reset instead, discarding recorded S3/API progress and
        re-uploading it all -- on a share holding a backlog of pending sequences
        that is the expensive wrong answer, not a safety net.
        Nor is it needed. The failure a reset was reached for -- a ``.prg`` whose
        ``process_actions_done`` records actions whose ``process_metas`` entries
        are gone -- is repaired in place by :meth:`sync_process`, which parks a
        group it can no longer rebuild instead of retrying it forever. A diverged
        sidecar therefore resolves on its next pass without anything being thrown
        away.

        Args:
            omit_manual_exps: Skip files containing ``manual_orch_seq``.
            actions_first: When true, enqueue actions and experiments before
                sequences (used to drain a partial sync).

        Returns:
            The list of pending sequence paths that were enqueued.
        """

        async def reset_and_queue(pp: str, rank: int, quarantined: bool) -> None:
            """Reset a stale legacy ``.progress`` sibling, then enqueue ``pp``.

            Legacy artifacts only -- see the caller's docstring for why this does
            not (and must not) look for ``.prg``. The probe and the reset run in
            a worker thread, and the sweep yields after every record so a long
            backlog never holds the loop from its first enqueue to its last
            (off-loop IO spec 4.1).
            """
            # ``.progress`` sidecars exist only beside legacy ``.yml`` records.
            if pp.endswith(".yml"):
                await asyncio.to_thread(self._reset_legacy_progress, pp)
            await self.enqueue_yml(pp, rank, prg_state=(False, quarantined))
            await asyncio.sleep(0)

        # One sweep at a time: a second caller waits, then scans afresh.
        async with self._sweep_lock:
            stop = threading.Event()
            try:
                found = await asyncio.to_thread(
                    self._sweep_scan, omit_manual_exps, stop
                )
            except asyncio.CancelledError:
                stop.set()  # the thread outlives the task; tell it to quit
                raise
            if stop.is_set() or self._shutdown_event.is_set():
                return []
            return await self._enqueue_found(
                found, actions_first, reset_and_queue
            )

    async def _enqueue_found(self, found, actions_first, reset_and_queue) -> list:
        """Enqueue the records a sweep scan found; return the pending sequences."""
        order = (("act", 0), ("exp", 1), ("seq", 2)) if actions_first else (("seq", 2),)
        for kind, rank in order:
            LOGGER.info(f"Enqueueing {len(found[kind])} pending {ABR_MAP[kind]}s.")
            for pp, quarantined in found[kind]:
                await reset_and_queue(pp, rank, quarantined)
        return [pp for pp, _ in found["seq"]]

    def _reset_legacy_progress(self, pp: str) -> None:
        """Blocking half of ``finish_pending``'s legacy ``.progress`` reset."""
        if os.path.exists(
            pp.replace(RunDir.FINISHED.value, RunDir.SYNCED.value).replace(
                ".yml", ".progress"
            )
        ):
            self.reset_sync(
                os.path.dirname(pp).replace(RunDir.FINISHED.value, RunDir.SYNCED.value)
            )

    def _sweep_scan(
        self, omit_manual_exps: bool = True, stop: Optional[threading.Event] = None
    ) -> dict:
        """Find every pending record for the startup sweep. Blocking.

        ``finish_pending`` runs this through ``asyncio.to_thread``. It walks the
        ``<year>/<day>`` folders under the run root and reads each record's
        ``.prg`` once (``_prg_state``). It returns
        ``{"act"|"exp"|"seq": [(path, quarantined), ...]}`` for the records that
        are not complete, each list sorted. ``enqueue_yml`` takes the flag
        instead of reading the sidecar again.

        Day-complete index (spec 4.3). It is used when ``day_index_path`` is set
        and ``omit_manual_exps`` is true:
        - A day whose signature matches its index entry is skipped unread.
        - A day is indexed when this scan found no pending record in it
          (quarantined ones included) and its folder is older than
          ``day_index_min_age_days``.
        - The index is rewritten after every such scan, so a missing or
          corrupt one is rebuilt.

        ``stop`` (or driver shutdown) ends the scan between days and records;
        the partial result is then discarded by the caller.
        """
        with self._scans_lock:
            self._scans_running += 1
        try:
            return self._sweep_scan_body(omit_manual_exps, stop)
        finally:
            with self._scans_lock:
                self._scans_running -= 1

    def _sweep_scan_body(
        self, omit_manual_exps: bool, stop: Optional[threading.Event]
    ) -> dict:
        def stopped() -> bool:
            return (stop is not None and stop.is_set()) or (
                self._shutdown_event.is_set()
            )

        runs = Path(
            str(self.helaodirs.save_root).replace(
                RunDir.ACTIVE.value, RunDir.FINISHED.value
            )
        )
        use_index = self.day_index_path is not None and omit_manual_exps
        index = _load_day_index(self.day_index_path) if use_index else {}
        new_index: dict = {}
        floor = time.time() - self.day_index_min_age_days * 86400
        found: dict = {kind: [] for kind in _SWEEP_DEPTH}
        for day in sorted(
            p
            for p in runs.glob("*/*")
            if p.is_dir() and not any(x.startswith(".") for x in p.relative_to(runs).parts)
        ):
            if stopped():
                return found
            key = day.relative_to(runs).as_posix()
            # Taken before the scan: a folder added mid-scan leaves a stale
            # signature, which only forces a rescan next time.
            sig = _day_signature(day) if use_index else None
            if sig is not None and index.get(key) == sig:
                new_index[key] = sig
                continue
            day_pending = False
            for kind, pattern in _SWEEP_DEPTH.items():
                for p in meta_glob(day, kind, pattern):
                    if stopped():
                        return found
                    if omit_manual_exps and "manual_orch_seq" in str(p):
                        continue
                    complete, quarantined = _prg_state(p.with_suffix(".prg"))
                    if not complete:
                        day_pending = True
                        found[kind].append((str(p), quarantined))
            if sig is not None and not day_pending and sig[0] < floor:
                new_index[key] = sig
        if use_index:
            _write_day_index(self.day_index_path, new_index)
        for kind, recs in found.items():
            LOGGER.info(f"Found {len(recs)} pending {ABR_MAP[kind]}s.")
        return found

    def reset_sync(self, sync_path: str) -> bool:
        """Revert a synced sequence (zip or directory) back to ``RUNS_FINISHED``.

        For a synced sequence ``.zip``, the contents (minus ``.prg`` / ``.lock``
        entries) are extracted into the parallel ``RUNS_FINISHED`` directory
        and the zip is renamed to ``.orig``. For an unzipped ``RUNS_SYNCED``
        directory, ``.prg``/``.progress``/``.lock`` files are deleted and the
        remaining files are moved back to ``RUNS_FINISHED``.

        Args:
            sync_path: Path to a synced sequence zip or directory.

        Returns:
            True on a successful reset, False otherwise.
        """
        if not os.path.exists(sync_path):
            LOGGER.info(f"{sync_path} does not exist.")
            return False
        if RunDir.SYNCED not in sync_path:
            LOGGER.info(f"Cannot reset path that's not in RUNS_SYNCED: {sync_path}")
            return False
        ## if path is a zip
        if sync_path.endswith(".zip"):
            zf = ZipFile(sync_path)
            if any(x.endswith("-seq.prg") for x in zf.namelist()):
                seqzip_dir = os.path.dirname(sync_path)
                dest = os.path.join(
                    seqzip_dir.replace(RunDir.SYNCED.value, RunDir.FINISHED.value),
                    os.path.basename(sync_path).replace(".zip", ""),
                )
                os.makedirs(dest, exist_ok=True)
                no_lock_prg = [
                    x
                    for x in zf.namelist()
                    if not x.endswith(".prg") and not x.endswith(".lock")
                ]
                zf.extractall(dest, members=no_lock_prg)
                zf.close()
                if not os.path.exists(sync_path.replace(".zip", ".orig")):
                    shutil.move(sync_path, sync_path.replace(".zip", ".orig"))
                LOGGER.info(f"Restored zip to {dest}")
                return True
            zf.close()
            LOGGER.info("Zip does not contain a valid sequence.")
            return False

        ## if path is a directory
        elif os.path.isdir(sync_path):
            base_prgs = [
                x
                for x in glob(os.path.join(sync_path, "**", "*-*.pr*"), recursive=True)
                if x.endswith(".progress") or x.endswith(".prg") or x.endswith(".lock")
            ]
            # seq_prgs = [x for x in base_prgs if "-seq.pr" in x]
            # for x in seq_prgs:
            #     base_prgs = [
            #         y for y in base_prgs if not y.startswith(os.path.dirname(x))
            #     ]
            # exp_prgs = [x for x in base_prgs if "-exp.pr" in x]
            # for x in exp_prgs:
            #     base_prgs = [
            #         y for y in base_prgs if not y.startswith(os.path.dirname(x))
            #     ]
            # act_prgs = [x for x in base_prgs if "-act.pr" in x]
            # for x in act_prgs:
            #     base_prgs = [
            #         y for y in base_prgs if not y.startswith(os.path.dirname(x))
            #     ]

            # base_prgs = act_prgs + exp_prgs + seq_prgs

            if not base_prgs:
                LOGGER.info(
                    f"Did not find any .prg or .progress files in subdirectories of {sync_path}"
                )
                self.unsync_dir(sync_path)

            else:
                LOGGER.warning(
                    f"Found {len(base_prgs)} .prg, .progress, or .lock files in subdirectories of {sync_path}"
                )
                # remove all .prg files and lock files
                for prg in base_prgs:
                    base_dir = os.path.dirname(prg)
                    sub_prgs = [
                        x
                        for x in glob(
                            os.path.join(base_dir, "**", "*-*.pr*"), recursive=True
                        )
                        if x.endswith(".progress") or x.endswith(".prg")
                    ]
                    sub_lock = [
                        x
                        for x in glob(
                            os.path.join(base_dir, "**", "*.lock"), recursive=True
                        )
                    ]
                    LOGGER.info(
                        f"Removing {len(base_prgs) + len(sub_lock)} prg and progress files in subdirectories of {base_dir}"
                    )
                    for sp in sub_prgs + sub_lock:
                        os.remove(sp)

                    # move path back to RUNS_FINISHED
                    self.unsync_dir(base_dir)

            seq_zips = glob(os.path.join(sync_path, "**", "*.zip"), recursive=True)
            if not seq_zips:
                LOGGER.info(
                    f"Did not find any zip files in subdirectories of {sync_path}"
                )
            else:
                LOGGER.info(
                    f"Found {len(seq_zips)} zip files in subdirectories of {sync_path}"
                )
                for seq_zip in seq_zips:
                    self.reset_sync(seq_zip)
            return True
        LOGGER.info("Arg was not a sequence path or zip.")
        return False

    def shutdown(self):
        """Hook for graceful shutdown: ends any running sweep scan."""
        self._shutdown_event.set()

    def unsync_dir(self, sync_dir: str):
        """Delete progress/lock files and move the rest from ``sync_dir`` to ``RUNS_FINISHED``.

        Args:
            sync_dir: Directory under ``RUNS_SYNCED`` to unsync.
        """
        for fp in glob(os.path.join(sync_dir, "**", "*"), recursive=True):
            if fp.endswith(".lock") or fp.endswith(".progress") or fp.endswith(".prg"):
                os.remove(fp)
            elif not os.path.isdir(fp):
                dst = fp.replace(RunDir.SYNCED.value, RunDir.FINISHED.value)
                if is_same_location(fp, dst):
                    # No RUNS_SYNCED segment to replace; the destination is the
                    # source directory. Refuse rather than move onto itself
                    # (plan A24).
                    LOGGER.error(
                        f"Refusing to unsync {fp}: computed destination is the source."
                    )
                    continue
                tp = os.path.dirname(dst)
                os.makedirs(tp, exist_ok=True)
                shutil.move(fp, tp)
        LOGGER.warning(f"Successfully reverted {sync_dir}")
