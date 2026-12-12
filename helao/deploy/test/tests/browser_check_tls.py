"""Headless check of goldentls's Bokeh and Reflex pages over mutual TLS.

Not a pytest module, and not run in the helao env: Playwright lives in a
scratch venv. Needs Playwright >= 1.46 (``client_certificates``), ``certutil``
(nss-tools) and a Chromium from ``playwright install chromium``.

The browser trusts the lab CA the way an operator's does, never by ignoring
errors: a temp HOME holds an NSS database with the CA trusted (Chromium reads
``$HOME/.pki/nssdb``), and ``NODE_EXTRA_CA_CERTS`` gives Playwright's own
client-certificate proxy the same CA.

From the repo root (``source activate_helao.sh`` first, for the helao env):

    PKI=/tmp/helao-goldentls/pki
    python -m helao.helpers.helao_ca init $PKI
    python -m helao.helpers.helao_ca server $PKI station --san "$(hostname)"
    python -m helao.helpers.helao_ca client $PKI operator
    # goldentls.yml binds 127.0.0.1, which Reflex refuses: launch a copy whose
    # hosts are $(hostname), with absolute tls: paths (tls_group.write_config)
    bash ./helao.sh goldentls          # another terminal; CTRL-x stops it

    python3 -m venv /tmp/pw-venv && /tmp/pw-venv/bin/pip install playwright==1.62.0
    /tmp/pw-venv/bin/python -m playwright install chromium
    /tmp/pw-venv/bin/python helao/deploy/test/tests/browser_check_tls.py [--pki DIR] [--host H]

Checks, per page:
1. Without a client certificate (CA trusted), the page is refused.
2. With the operator certificate, the page loads without page errors.
3. Live updates: after the script starts a SIM acquisition and an ORCH wait
   (over mTLS), the page's websockets receive frames.

``--url URL`` (repeatable) checks only 1 and 2 on those URLs, for a stub
server. ``--no-trust`` skips the CA setup, to show that check 2 then fails on
trust: the proof that the setup, not a bypass, makes it pass.
"""

import argparse
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

ORCH_PORT, SIM_PORT, LIVE_PORT, UI_PORT = 8101, 8102, 5102, 5110
SETTLE_MS = 8000  # page load to first steady state
LIVE_WINDOW_MS = 10000  # frames counted after the trigger
MIN_FRAMES = 2
ACTIVITY_S = 15  # length of the triggered acquisition and wait


def _nss_home(ca: Path, tmp: Path) -> Path:
    """A HOME whose ``.pki/nssdb`` trusts ``ca`` as a CA (empty password)."""
    if shutil.which("certutil") is None:
        sys.exit("certutil not found: install nss-tools (needed to trust the lab CA)")
    home = tmp / "home"
    db = home / ".pki" / "nssdb"
    db.mkdir(parents=True)
    for cmd in (
        ["certutil", "-d", f"sql:{db}", "-N", "--empty-password"],
        ["certutil", "-d", f"sql:{db}", "-A", "-t", "C,,", "-n", "helao-lab-ca"]
        + ["-i", str(ca)],
    ):
        subprocess.run(cmd, check=True, capture_output=True)
    return home


def _post(url: str, ctx: ssl.SSLContext, body: dict) -> int:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
        return resp.status


def _trigger(host: str, ctx: ssl.SSLContext) -> None:
    """Make both pages have something to show: SIM streams data, ORCH runs an action."""
    _post(
        f"https://{host}:{SIM_PORT}/SIM/acquire_data?duration={ACTIVITY_S}&acquisition_rate=0.2",
        ctx,
        {"fast_samples_in": []},
    )
    _post(f"https://{host}:{ORCH_PORT}/ORCH/wait?waittime={ACTIVITY_S}", ctx, {})


def _refused_without_cert(browser, url: str) -> bool:
    context = browser.new_context()
    try:
        resp = context.new_page().goto(url, wait_until="load", timeout=30000)
        return resp is None or not resp.ok
    except PlaywrightError:
        return True
    finally:
        context.close()


def _check_page(browser, url: str, pki: Path, trigger) -> list[str]:
    parts = urlsplit(url)
    context = browser.new_context(
        client_certificates=[
            {
                "origin": f"{parts.scheme}://{parts.netloc}",
                "certPath": str(pki / "operator.pem"),
                "keyPath": str(pki / "operator.key"),
            }
        ],
    )
    page = context.new_page()
    problems, errors, frames = [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)[:300]))
    page.on("websocket", lambda ws: ws.on("framereceived", lambda _: frames.append(1)))
    try:
        resp = page.goto(url, wait_until="load", timeout=60000)
        if resp is None or not resp.ok:
            problems.append(
                f"{url}: status {resp.status if resp else 'none'} with a client cert"
            )
            return problems
        if trigger is not None:
            page.wait_for_timeout(SETTLE_MS)
            before = len(frames)
            trigger()
            page.wait_for_timeout(LIVE_WINDOW_MS)
            got = len(frames) - before
            if got < MIN_FRAMES:
                problems.append(f"{url}: {got} websocket frames in {LIVE_WINDOW_MS} ms")
        if errors:
            problems.append(f"{url}: page errors {errors[:3]}")
    except PlaywrightError as e:
        problems.append(f"{url}: {str(e)[:300]}")
    finally:
        context.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default_pki = Path(tempfile.gettempdir()) / "helao-goldentls" / "pki"
    parser.add_argument("--pki", type=Path, default=default_pki)
    parser.add_argument("--host", default=socket.gethostname())
    parser.add_argument("--url", action="append", help="check only this URL (stub)")
    parser.add_argument("--no-trust", action="store_true", help="skip CA trust setup")
    args = parser.parse_args()

    ca = args.pki / "ca.pem"
    ctx = ssl.create_default_context(cafile=str(ca))
    ctx.load_cert_chain(str(args.pki / "operator.pem"), str(args.pki / "operator.key"))
    if args.url:
        pages = [(u, None) for u in args.url]
    else:
        pages = [
            (f"https://{args.host}:{LIVE_PORT}/live_visualizer", _trigger),
            (f"https://{args.host}:{UI_PORT}/group", _trigger),
        ]

    problems = []
    with tempfile.TemporaryDirectory(prefix="helao-browser-check-") as tmpdir:
        launch_env = dict(os.environ)
        if not args.no_trust:
            launch_env["HOME"] = str(_nss_home(ca, Path(tmpdir)))
            # Before sync_playwright(): the driver reads it at launch.
            os.environ["NODE_EXTRA_CA_CERTS"] = str(ca)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(env=launch_env)
            for url, trigger in pages:
                if not _refused_without_cert(browser, url):
                    problems.append(f"{url}: loaded WITHOUT a client certificate")
                call = None if trigger is None else lambda: trigger(args.host, ctx)
                problems += _check_page(browser, url, args.pki, call)
            browser.close()

    for line in problems:
        print(f"FAIL: {line}")
    print("PASS" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
