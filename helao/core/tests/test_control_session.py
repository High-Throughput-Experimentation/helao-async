import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from helao.ui.shared.control_lock import Holder, SessionStore, session_path

ST = Holder("reflex:a", "station", "Station console")
ST2 = Holder("reflex:b", "station", "Station console 2")
RM = Holder("bokeh:s1", "remote", "Remote (bokeh)")


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def store(tmp_path, clock=None, **kw):
    return SessionStore(tmp_path / "s.json", now=clock or time.time, **kw)


def test_take_free_session(tmp_path):
    s = store(tmp_path)
    assert s.current() is None
    assert s.take(RM) == (True, "")
    cur = s.current()
    assert cur["holder_id"] == RM.id and cur["side"] == "remote"


def test_remote_cannot_take_held_session(tmp_path):
    s = store(tmp_path)
    s.take(ST)
    ok, msg = s.take(RM)
    assert not ok and msg.startswith("Controlled by Station console since ")
    assert s.current()["holder_id"] == ST.id


def test_console_cannot_take_from_console(tmp_path):
    s = store(tmp_path)
    s.take(ST)
    ok, msg = s.take(ST2)
    assert not ok and "Controlled by Station console since" in msg


def test_station_takes_from_remote_and_notice_set(tmp_path):
    s = store(tmp_path)
    s.take(RM)
    assert s.take(ST) == (True, "")
    assert s.current()["holder_id"] == ST.id
    assert s.notice(RM.id) == "Control taken by the station console"
    assert s.notice(RM.id) == ""
    assert not s.touch(RM.id)


def test_idle_expiry_frees_session(tmp_path):
    c = Clock()
    s = store(tmp_path, c)
    s.take(RM)
    c.t += 301
    assert s.current() is None
    assert s.notice(RM.id) == "Released: idle for 5 minutes"
    assert s.take(ST)[0]


def test_touch_only_by_holder(tmp_path):
    c = Clock()
    s = store(tmp_path, c)
    s.take(RM)
    c.t += 200
    assert not s.touch(ST.id)
    assert s.touch(RM.id)
    c.t += 200
    assert s.current() is not None


def test_release_all_sets_notice(tmp_path):
    s = store(tmp_path)
    s.take(RM)
    s.release_all("Station locked")
    assert s.current() is None
    assert s.notice(RM.id) == "Station locked"


def test_leftover_lock_file_does_not_block(tmp_path):
    s = store(tmp_path)
    s.path.with_suffix(".lock").write_text("")
    assert s.take(RM)[0]


def test_lock_excludes_second_process(tmp_path):
    s = store(tmp_path)
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from helao.ui.shared.control_lock import _os_lock\n"
        "with _os_lock(Path(sys.argv[1])):\n"
        "    print('ready', flush=True)\n"
        "    sys.stdin.readline()\n"  # hold the lock until the parent writes
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(s.path.with_suffix(".lock"))],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[3])},
    )
    try:
        assert child.stdout.readline().strip() == "ready"
        with pytest.raises(TimeoutError):
            s.take(RM)
        child.stdin.write("\n")
        child.stdin.close()
        child.wait(timeout=10)
    finally:
        child.kill()
        child.wait()
    assert s.take(RM)[0]


def test_two_stores_same_path_agree(tmp_path):
    a, b = store(tmp_path), store(tmp_path)
    a.take(RM)
    assert b.current()["holder_id"] == RM.id
    assert not b.take(Holder("bokeh:s2", "remote", "Remote 2"))[0]
    b.release(RM.id)
    assert a.current() is None


def test_corrupt_fresh_file_is_held_by_unknown(tmp_path):
    s = store(tmp_path)
    s.path.write_text("{not json")
    assert s.current()["label"] == "unknown"
    assert not s.touch(RM.id)
    ok, msg = s.take(RM)
    assert not ok and msg.startswith("Controlled by unknown since ")
    assert not s.take(ST)[0]


def test_corrupt_old_file_can_be_overwritten(tmp_path):
    s = store(tmp_path)
    s.path.write_text("{not json")
    old = time.time() - 400
    os.utime(s.path, (old, old))
    assert s.take(RM)[0]
    assert s.current()["holder_id"] == RM.id


def test_notices_pruned_after_24h(tmp_path):
    c = Clock()
    s = store(tmp_path, c)
    s.take(RM)
    s.release_all("x")
    c.t += 25 * 3600
    s.take(ST)
    assert s.notice(RM.id) == ""


def test_retake_clears_own_notice(tmp_path):
    s = store(tmp_path)
    s.take(RM)
    s.take(ST)
    s.release(ST.id)
    s.take(RM)
    assert s.notice(RM.id) == ""


def test_session_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HELAO_CONTROL_SESSION_DIR", str(tmp_path))
    p = session_path({"loaded_config_path": "/x/y/mylab.py"})
    assert p == tmp_path / "helao_control" / "mylab.json"
    assert session_path({}).name == "default.json"
