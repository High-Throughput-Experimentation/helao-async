"""Append-only per-server journal of run records that are not yet done.

HELAO used to encode a record's lifecycle in the name of the directory it
lived in, so a state change meant copying a tree. This journal holds that
state as data instead: one file per writing server under ``<root>/STATES``,
one JSON object per line, appended.

Only the live working set is persisted. A record that reaches a terminal
state gets a ``done`` tombstone, and compaction drops it entirely -- absence
means done, and nothing ever queries for a done record (spec §3 D3). A
station's working set is therefore tens to hundreds of entries regardless of
how long it has been running.

Exactly one process writes each file (spec §4.1), so there is no locking
here. A crash during an append can only truncate the final line; every
earlier record is intact, which is the reason for an append-only journal
rather than a rewritten document.

The journal is an index, not the source of truth. ``rebuild_from_tree``
reconstructs it from the run tree (spec §4.5).

Spec: docs/superpowers/specs/2026-09-25-runs-layout-and-state-journal-design.md §4
"""

__all__ = [
    "ACTIVE",
    "COMPACT_MIN_LINES",
    "COMPACT_RATIO",
    "DONE",
    "QUARANTINED",
    "UNSYNCED",
    "RunStateJournal",
    "identify_record",
    "rebuild_from_tree",
    "record_active",
    "root_relative",
]

import json
import functools
import os
from datetime import datetime
from pathlib import Path
from typing import Optional
from uuid import UUID

from helao.helpers import helao_logging as logging


@functools.cache
def _own_logger():
    return logging.make_logger(__file__)


def _log():
    # Resolved per call: config_loader imports this module before any launcher
    # installs the server logger, so a module-level binding would always be a
    # standalone logger with no alert handlers.
    return logging.LOGGER or _own_logger()


ACTIVE = "active"
UNSYNCED = "unsynced"
DONE = "done"
#: A SYNC-journal state for a record the syncer has stopped retrying (sync
#: quarantine spec). Not ``done``, so it stays in the working set and survives
#: compaction; ``/tasks`` lists it from there.
QUARANTINED = "quarantined"

#: Compaction fires only when the file is both absolutely large and mostly
#: dead weight. The floor stops a quiet station from compacting constantly;
#: the ratio ties the trigger to how much of the file is tombstones rather
#: than to a size someone guessed. Starting points, to be checked against a
#: real campaign's line counts (spec §4.4).
COMPACT_MIN_LINES = 1000
COMPACT_RATIO = 10


def root_relative(path, root) -> str:
    """A station-root-relative, forward-slash path (spec §4.2).

    Absolute paths recorded into sidecars are what made moving a station root
    strand records forever, so nothing this module persists is absolute. A
    path outside ``root`` is returned as-is rather than raising: the caller is
    recording, not validating, and a surprising path is more useful in the
    journal than an exception during a finish.
    """
    try:
        return Path(path).resolve().relative_to(Path(str(root)).resolve()).as_posix()
    except ValueError:
        return Path(path).as_posix()


def record_active(base, kind: str, uuid, record_dir, parent=None) -> None:
    """Append an ``active`` line for a record the server has just created.

    Args:
        base: Any server object carrying ``run_journal`` and ``helaodirs``.
            A server without a journal (no ``root`` in its config) is a no-op,
            which is why the attribute is read with ``getattr``.
        kind: ``action`` | ``experiment`` | ``sequence``.
        uuid: The record's uuid.
        record_dir: The record's directory as an **absolute** path. The three
            ``*_output_dir`` fields are run-relative, so a caller must join
            ``save_root`` itself before getting here; resolving one of them
            directly anchors on the process cwd and silently yields a
            basename (plan A13).
        parent: Parent record uuid, or ``None`` for a sequence.
    """
    journal = getattr(base, "run_journal", None)
    if journal is None:
        return
    journal.append(
        str(uuid),
        kind,
        ACTIVE,
        root_relative(record_dir, base.helaodirs.root),
        parent=str(parent) if parent else None,
    )


class RunStateJournal:
    """One server's journal of records that are still active or unsynced.

    Args:
        states_root: The station's ``<root>/STATES`` directory.
        server_key: The writing server's config key, e.g. ``ORCH`` or ``SYNC``.
    """

    #: Directories :func:`rebuild_from_tree` could not read, 0 otherwise.
    #: A non-zero value means this journal may be short, and a short journal
    #: reads as "those records are done" -- a caller recovering from a
    #: corrupt journal should say something louder than a log line.
    unreadable_dirs: int = 0

    def __init__(self, states_root, server_key: str):
        self.states_root = Path(states_root)
        self.server_key = server_key
        self.path = self.states_root / f"runstate_{server_key}.jsonl"
        # (file size, line count, live uuids) as of our last look; lets append
        # skip re-parsing the whole file. Valid only while the size still matches.
        self._tally: Optional[tuple] = None

    def append(
        self,
        uuid: str,
        kind: str,
        state: str,
        path: str,
        parent: Optional[str] = None,
    ) -> None:
        """Record one state transition and compact if the file has earned it.

        Args:
            uuid: The record's action/experiment/sequence uuid.
            kind: ``action`` | ``experiment`` | ``sequence``.
            state: ``active`` | ``unsynced`` | ``done``.
            path: The record's directory, **relative to the station root**,
                forward-slash separated. Absolute paths are what made moving
                a station root strand records forever; the journal must not
                reintroduce that (spec §4.2).
            parent: Parent record uuid, or ``None`` for a sequence.
        """
        record = {
            "ts": datetime.now().isoformat(),
            "uuid": str(uuid),
            "kind": kind,
            "state": state,
            "path": str(path).replace("\\", "/"),
            "parent": str(parent) if parent else None,
        }
        self.states_root.mkdir(parents=True, exist_ok=True)
        size_before = self.path.stat().st_size if self.path.exists() else 0
        tally_ok = self._tally is not None and self._tally[0] == size_before
        if not tally_ok and size_before:
            self._terminate_tail(size_before)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, separators=(",", ":")) + "\n")
        tally = self._tally
        if tally is not None and tally[0] == size_before:
            _, lines, live = tally
            (live.discard if state == DONE else live.add)(record["uuid"])
            self._tally = (self.path.stat().st_size, lines + 1, live)
        else:
            self._tally = None
        self._maybe_compact()

    def _terminate_tail(self, size: int) -> None:
        """Make the file end in a newline before an append.

        A crash can leave an unterminated last line. If it parses it is a whole
        record that only lost its newline: keep it. If not it is torn (replay
        would discard it): truncate it so the append neither merges into it nor
        buries it mid-file as corruption. Reads only the tail line.
        """
        with self.path.open("r+b") as f:
            f.seek(size - 1)
            if f.read(1) == b"\n":
                return
            start, chunk = size, 4096
            while start > 0:
                start = max(0, start - chunk)
                f.seek(start)
                buf = f.read(size - start)
                nl = buf.rfind(b"\n")
                if nl >= 0:
                    start += nl + 1
                    break
            f.seek(start)
            tail = f.read()
            try:
                json.loads(tail)
            except ValueError:
                f.truncate(start)
            else:
                f.seek(0, os.SEEK_END)
                f.write(b"\n")

    def working_set(self) -> dict:
        """Records that are not done, keyed by uuid, newest state per uuid.

        Raises:
            ValueError: A line other than the last one does not parse, which
                is real corruption rather than a torn write.
        """
        size = self.path.stat().st_size if self.path.exists() else 0
        records, lines = self._replay()
        self._tally = (size, lines, set(records))
        return records

    def compact(self) -> None:
        """Rewrite the file as one line per surviving record.

        Written to a ``.tmp`` sibling, flushed and fsynced, then
        ``os.replace``'d onto the live name, so a reader either sees the whole
        old file or the whole new one.
        """
        survivors, _ = self._replay()
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        self.states_root.mkdir(parents=True, exist_ok=True)
        with tmp.open("w", encoding="utf-8") as f:
            for record in survivors.values():
                f.write(json.dumps(record, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def _replay(self) -> tuple:
        """Return ``(working_set, line_count)``."""
        if not self.path.exists():
            return {}, 0
        lines = self.path.read_text(encoding="utf-8").splitlines()
        records: dict = {}
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                if i == len(lines) - 1:
                    _log().warning(
                        f"Discarding torn final line of {self.path}: {exc}. "
                        "A crash during an append damages only the last record."
                    )
                    continue
                raise ValueError(
                    f"{self.path} line {i + 1} is corrupt: {exc}. Rebuild the "
                    "journal from the run tree (spec §4.5)."
                ) from exc
            uuid = record.get("uuid")
            if not uuid:
                continue
            if record.get("state") == DONE:
                records.pop(uuid, None)
            else:
                records[uuid] = record
        return records, len(lines)

    def _maybe_compact(self) -> None:
        if not self.path.exists():
            return
        # Every append used to re-read and re-parse the whole file here, which
        # at a 23 MB journal pinned the event loop. Replay only when the
        # cached tally is missing or the file changed behind our back.
        size = self.path.stat().st_size
        if self._tally is None or self._tally[0] != size:
            survivors, line_count = self._replay()
            self._tally = (size, line_count, set(survivors))
        _, line_count, live = self._tally
        if line_count < COMPACT_MIN_LINES:
            return
        if line_count < COMPACT_RATIO * max(len(live), 1):
            return
        _log().debug(
            f"Compacting {self.path.name}: {line_count} lines, "
            f"{len(live)} live records."
        )
        self.compact()
        self._tally = None


_KIND_BY_SUFFIX = {"-seq": "sequence", "-exp": "experiment", "-act": "action"}
_UUID_KEY = {
    "sequence": "sequence_uuid",
    "experiment": "experiment_uuid",
    "action": "action_uuid",
}
_PARENT_KIND = {"action": "experiment", "experiment": "sequence"}

#: A record (yml or json) is read only at its two ends, and both ends are needed. An
#: action carries its own uuid on line 3 and its parent's on line 19, but a
#: sequence's own uuid sits near the *end* of the file, after
#: ``sequence_params`` (records written before 2026-11 also carried
#: ``planned_experiments`` there and ran to hundreds of thousands of lines) -- and
#: an experiment's parent ``sequence_uuid`` lands ~20 lines from its end for the same reason.
#: In new records ``experiment_list`` follows ``sequence_uuid``, so for a very long
#: sequence the uuid can sit beyond this tail window; the reader then falls back to a
#: line stream.
#: Measured across the 26.03-26.05 production archive, where seq ymls run
#: 427k-560k lines: a head-only read would recover no sequence uuid at all.
_HEAD_BYTES = 4096
_TAIL_BYTES = 8192


def top_level_pair(line: str, is_json: bool) -> tuple:
    """``(key, value)`` of one top-level scalar line, else ``(None, None)``.

    YAML: ``key: value``. JSON as ``dumps_meta`` writes it (two-space indent):
    ``  "key": value,`` with a scalar value -- an opening ``{``/``[`` or a
    deeper indent is not top level. Values come back as strings, ``null`` as
    ``"None"``.
    """
    if not is_json:
        key, sep, value = line.partition(": ")
        return (key, value.strip()) if sep else (None, None)
    if not line.startswith('  "') or line.startswith("   "):
        return None, None
    key, sep, value = line[2:].partition(": ")
    if not sep:
        return None, None
    try:
        key, value = json.loads(key), json.loads(value.rstrip().rstrip(","))
    except ValueError:
        return None, None
    if isinstance(value, (dict, list)):
        return None, None
    return key, str(value)


def _prg_lines(prg_path: Path):
    """The sidecar's lines, or ``None`` if it cannot be read."""
    try:
        return prg_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, ValueError):
        return None


def _complete_in(lines: list) -> bool:
    # A record that entered the post-finish chain carries `synced` (the chain
    # runner writes `synced: false` before its first hook), and only that flag
    # decides: `s3`/`api` are set by the s3_upload hook while later hooks may
    # still be pending. A sidecar without the key predates the chain and is
    # judged by the legacy pair (finish-hooks spec 6.3).
    if "synced: true" in lines:
        return True
    if any(line.startswith("synced:") for line in lines):
        return False
    return "s3: true" in lines and "api: true" in lines


def _quarantined_in(lines: list) -> bool:
    for line in lines:
        # Only the block's own key, indented two spaces under `quarantine:`.
        # A folded continuation of a long `last_error` is indented further
        # and may contain the same text.
        if line.startswith("  quarantined_at:"):
            value = line.split(":", 1)[1].strip()
            return value not in ("", "null", "~")
    return False


def _prg_is_complete(prg_path: Path) -> bool:
    """Whether a ``.prg`` sidecar reports its record fully shipped.

    ``synced: true`` (finish-hooks) or, for a sidecar without a ``synced`` key,
    the legacy ``s3: true`` + ``api: true`` pair. Matched as whole top-level
    lines against what ``Progress`` actually writes (``yml_dumps`` renders a
    python bool as a bare lowercase ``true``/``false``), so a path inside
    ``files_s3`` cannot be mistaken for the flag. Read as flat text rather
    than through ``yml_load`` so that this module stays free of helao imports
    and a malformed sidecar degrades to "not complete" instead of raising
    mid-rebuild.
    """
    lines = _prg_lines(prg_path)
    return lines is not None and _complete_in(lines)


def _prg_is_quarantined(prg_path: Path) -> bool:
    """Whether a ``.prg`` sidecar records its record as quarantined.

    True when the sidecar holds a ``quarantined_at`` line with a value other
    than ``null``. Read as flat text, like :func:`_prg_is_complete`, for the
    same reasons: no helao imports here, only the block's own two-space
    indented key counts, and a malformed or unreadable sidecar
    degrades to "not quarantined" -- the safe direction, since a wrongly
    unquarantined record is merely retried.
    """
    lines = _prg_lines(prg_path)
    return lines is not None and _quarantined_in(lines)


def _prg_state(prg_path: Path) -> tuple:
    """``(complete, quarantined)`` from a single read of the sidecar.

    The startup sweep's scan reads each ``.prg`` once and hands both flags to
    ``enqueue_yml`` (off-loop IO spec 4.2). Unreadable: ``(False, False)``.
    """
    lines = _prg_lines(prg_path)
    if lines is None:
        return False, False
    return _complete_in(lines), _quarantined_in(lines)


def _scan_top_level(path: Path, keys: set) -> dict:
    """``key: value`` pairs for ``keys``, from a bounded window of ``path``.

    Reads only the first :data:`_HEAD_BYTES` and last :data:`_TAIL_BYTES`, so
    the cost is flat whether the yml is 20 lines or half a million. Each
    chunk's boundary line is discarded: a fragment is a prefix of a real line
    and could otherwise yield a truncated value. A key outside both windows
    falls back to a line stream that stops as soon as every key is found.
    """
    try:
        with path.open("rb") as f:
            head = f.read(_HEAD_BYTES)
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - _TAIL_BYTES))
            tail = f.read(_TAIL_BYTES)
    except OSError:
        return {}
    lines = head.decode("utf-8", "replace").splitlines()
    if size > _HEAD_BYTES:
        lines = lines[:-1]
    tail_lines = tail.decode("utf-8", "replace").splitlines()
    lines += tail_lines[1:] if size > _TAIL_BYTES else tail_lines
    found: dict = {}
    is_json = path.name.endswith(".json")
    for line in lines:
        key, value = top_level_pair(line, is_json)
        if key in keys:
            found.setdefault(key, value)
    if found.keys() < keys and size > _HEAD_BYTES + _TAIL_BYTES:
        # A large sequence_params (a plate preset) pushes sequence_uuid past
        # the head window. Stream the middle, stopping once every key is found.
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    key, value = top_level_pair(line.rstrip("\n"), is_json)
                    if key in keys:
                        found.setdefault(key, value)
                        if found.keys() >= keys:
                            break
        except OSError:
            pass
    return found


def _identify(yml: Path, kind: str) -> tuple:
    """``(uuid, parent)`` for a record, from a bounded read of its yml.

    The journal is keyed by uuid and eviction is a ``pop`` by that key, so
    keying a rebuilt record by anything else is not a cosmetic shortcut: the
    ``done`` tombstone the syncer later appends carries the record's real
    uuid, would pop nothing, and the phantom would survive every subsequent
    compaction (spec §3 D3, §4.2).

    A yml too damaged to yield one falls back to the stem and warns rather
    than raising -- one bad record must not cost the whole rebuild -- and the
    warning says what the leftover entry will be.
    """
    self_key = _UUID_KEY[kind]
    parent_key = _UUID_KEY.get(_PARENT_KIND.get(kind, ""))
    found = _scan_top_level(yml, {self_key, parent_key} - {None})
    try:
        own = str(UUID(found[self_key]))
    except (KeyError, TypeError, ValueError):
        _log().warning(
            f"No parseable {self_key} in {yml}; keying its journal record by "
            "the file stem instead. A done tombstone carries the real uuid, "
            "so this entry will linger until the yml is repaired."
        )
        return yml.stem, None
    try:
        parent = str(UUID(found[parent_key]))
    except (KeyError, TypeError, ValueError):
        parent = None
    return own, parent


def identify_record(yml_path) -> tuple:
    """``(uuid, kind, parent)`` for a record yml, or ``(None, None, None)``.

    The bounded head+tail read behind :func:`rebuild_from_tree`, exposed for
    the syncer, which is handed a yml path by ``/finish_yml`` and needs the
    record's uuid to journal it. A sequence yml runs to half a million lines
    (plan A12), so loading it just to read a uuid is not an option.

    Returns ``(None, None, None)`` for a path whose name carries no
    ``-seq``/``-exp``/``-act`` suffix, i.e. not a record at all.
    """
    yml = Path(yml_path)
    kind = _KIND_BY_SUFFIX.get(yml.stem[-4:])
    if kind is None:
        return None, None, None
    uuid, parent = _identify(yml, kind)
    return uuid, kind, parent


def rebuild_from_tree(runs_root, states_root, server_key: str) -> "RunStateJournal":
    """Reconstruct a journal by scanning the run tree (spec §4.5).

    The journal is an index; the ``.prg`` sidecar beside each record's yml is
    the authoritative receipt. A record whose ``.prg`` is present and complete
    is done and is not emitted. Everything else is emitted as ``unsynced``,
    keyed by the uuid read out of its yml.

    This is a full walk of ``runs_root``, which is affordable because the new
    tree accumulates only from cut-over forward -- years of history stay in the
    legacy ``RUNS_*`` trees and are never scanned. It runs on cold start after
    a lost or corrupt journal, never on a hot path.

    Args:
        runs_root: The station's ``<root>/RUNS`` directory.
        states_root: The station's ``<root>/STATES`` directory.
        server_key: Journal owner, e.g. ``SYNC``.

    Returns:
        The rebuilt, already-written journal. Its ``unreadable_dirs`` is the
        number of directories the scan could not list; anything above zero
        means the journal may be short.
    """
    runs_root = Path(runs_root)
    journal = RunStateJournal(states_root, server_key)
    root_name = runs_root.name
    entries = []
    errors: list = []

    # os.walk with onerror, not rglob: parts of the archive raise
    # PermissionError for the account running this, and both rglob and a bare
    # os.walk swallow that -- an unreadable subtree then looks exactly like an
    # empty one. Directories are not pruned once a yml is found: the layout
    # nests act inside exp inside seq, so a record directory is also the
    # parent of the next level down.
    for dirpath, dirnames, filenames in os.walk(runs_root, onerror=errors.append):
        dirnames.sort()  # deterministic journal order across filesystems
        for name in sorted(filenames):
            if not name.endswith((".json", ".yml")):
                continue
            yml = Path(dirpath) / name
            kind = _KIND_BY_SUFFIX.get(yml.stem[-4:])
            if kind is None:
                continue
            if _prg_is_complete(yml.with_suffix(".prg")):
                continue
            uuid, parent = _identify(yml, kind)
            rel = yml.parent.relative_to(runs_root).as_posix()
            entries.append(
                {
                    "ts": datetime.now().isoformat(),
                    "uuid": uuid,
                    "kind": kind,
                    "state": (
                        QUARANTINED
                        if _prg_is_quarantined(yml.with_suffix(".prg"))
                        else UNSYNCED
                    ),
                    "path": f"{root_name}/{rel}" if rel != "." else root_name,
                    "parent": parent,
                }
            )

    journal.unreadable_dirs = len(errors)
    if errors:
        shown = ", ".join(str(e.filename) for e in errors[:5])
        _log().warning(
            f"{len(errors)} directory(ies) under {runs_root} could not be read "
            f"({shown}{', ...' if len(errors) > 5 else ''}). The rebuilt journal "
            "may be INCOMPLETE: a record under an unreadable directory is "
            "absent, absence means done, and it will never sync."
        )

    journal.states_root.mkdir(parents=True, exist_ok=True)
    tmp = journal.path.with_suffix(journal.path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for record in entries:
            f.write(json.dumps(record, separators=(",", ":")) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, journal.path)
    _log().info(
        f"Rebuilt {journal.path.name} from {runs_root}: "
        f"{len(entries)} unsynced record(s)."
    )
    return journal
