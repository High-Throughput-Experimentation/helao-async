"""Headless check of goldentls's Bokeh and Reflex pages over mutual TLS.

Not a pytest module, and not run in the helao env: Playwright lives in a
scratch venv. Needs Playwright >= 1.46 (``client_certificates``), ``certutil``
(nss-tools) and a Chromium from ``playwright install chromium``.

The browser trusts the lab CA the way an operator's does, never by ignoring
errors: a temp HOME holds an NSS database with the CA trusted (Chromium reads
``$HOME/.pki/nssdb``), and ``NODE_EXTRA_CA_CERTS`` gives Playwright's own
client-certificate proxy the same CA.

From the repo root (``source activate_helao.sh`` first, for the helao env).
The default ``--host`` is this machine's hostname and goldentls.yml binds
loopback, so launch a written copy (``tls_group.write_config``) hosted on a
name in the station cert's SANs (``--host 127.0.0.1`` against goldentls.yml
may work, unverified). ``make_station_pki`` raises FileExistsError if the pki
directory exists, so delete /tmp/helao-goldentls first when repeating:

    python - <<'EOF'
    import socket, tempfile
    from pathlib import Path
    from helao.deploy.test.tests import tls_group as g
    tmp = Path(tempfile.gettempdir()) / "helao-goldentls"
    host = socket.gethostname()
    pki = g.make_station_pki(tmp / "pki", [host])
    print(g.write_config(tmp, root=tmp, host=host, pki=pki))
    EOF
    bash ./helao.sh launch <printed path, .../goldentls.yml>   # another terminal; CTRL-x stops it

    python3 -m venv /tmp/pw-venv && /tmp/pw-venv/bin/pip install playwright==1.62.0
    /tmp/pw-venv/bin/python -m playwright install chromium
    /tmp/pw-venv/bin/python helao/deploy/test/tests/browser_check_tls.py [--pki DIR] [--host H]

Checks, per page:
1. Without a client certificate (CA trusted), the page is refused. A refusal
   that names a certificate error (``ERR_CERT``) is a FAIL: the CA is not
   trusted, so the refusal proves nothing about the client certificate.
2. With the operator certificate, the page loads without page errors.
3. Live updates: after the script starts a SIM acquisition and an ORCH wait
   (over mTLS), the page's websockets receive frames.
4. Every request and websocket of the page goes to the page's own port (never
   Reflex's backend at port+1).

``--url URL`` (repeatable) checks only 1, 2 and 4 on those URLs, for a stub
server.
"""

import argparse
import functools
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import urllib.error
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
        done = subprocess.run(cmd, capture_output=True, text=True)
        if done.returncode:
            sys.exit(f"{' '.join(cmd)} failed: {done.stderr.strip()}")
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


def _port(parts) -> int:
    return parts.port or {"https": 443, "wss": 443}.get(parts.scheme, 80)


def _station_names(host: str) -> set[str]:
    """Names meaning the station itself: the page's host, loopback, and (best
    effort) the addresses the page's host resolves to."""
    names = {host, "localhost", "127.0.0.1", "::1"}
    try:
        names |= {str(a[4][0]) for a in socket.getaddrinfo(host, None)}
    except OSError:
        pass
    return names


def _refused_without_cert(browser, url: str) -> str | None:
    """A problem text, or None when the no-cert context was refused for the right reason."""
    context = browser.new_context()
    try:
        resp = context.new_page().goto(url, wait_until="load", timeout=30000)
        print(f"no-cert context, {url}: status {resp.status if resp else 'none'}")
        if resp is None:
            return f"{url}: no response and no error without a client cert"
        # Any HTTP status means the TLS handshake completed without a client cert.
        return f"{url}: server answered ({resp.status}) without a client cert"
    except PlaywrightError as e:
        print(f"no-cert context, {url}: {str(e).splitlines()[0]}")
        if "ERR_CERT" in str(e):
            return f"{url}: refused on server trust, not on missing client cert"
        return None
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
    problems, errors, frames, urls = [], [], [], []
    own_port = _port(parts)
    station = _station_names(parts.hostname or "")
    page.on("pageerror", lambda e: errors.append(str(e)[:300]))
    page.on("request", lambda r: urls.append(r.url))

    def on_ws(ws):
        urls.append(ws.url)
        ws.on("framereceived", lambda _: frames.append(1))

    page.on("websocket", on_ws)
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
            try:
                trigger()
            except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
                problems.append(f"{url}: trigger failed: {e}")
            else:
                page.wait_for_timeout(LIVE_WINDOW_MS)
                got = len(frames) - before
                if got < MIN_FRAMES:
                    problems.append(
                        f"{url}: {got} websocket frames in {LIVE_WINDOW_MS} ms"
                    )
        if errors:
            problems.append(f"{url}: page errors {errors[:3]}")
        stray = sorted(
            {
                u
                for u in urls
                if urlsplit(u).hostname in station and _port(urlsplit(u)) != own_port
            }
        )
        if stray:
            problems.append(f"{url}: requests to other ports {stray[:3]}")
    except PlaywrightError as e:
        problems.append(f"{url}: {str(e)[:300]}")
    finally:
        context.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Browser mTLS check of goldentls")
    default_pki = Path(tempfile.gettempdir()) / "helao-goldentls" / "pki"
    parser.add_argument("--pki", type=Path, default=default_pki)
    parser.add_argument("--host", default=socket.gethostname())
    parser.add_argument("--url", action="append", help="check only this URL (stub)")
    args = parser.parse_args()

    ca = args.pki / "ca.pem"
    ctx = ssl.create_default_context(cafile=str(ca))
    ctx.load_cert_chain(str(args.pki / "operator.pem"), str(args.pki / "operator.key"))
    live = functools.partial(_trigger, args.host, ctx)
    if args.url:
        pages = [(u, None) for u in args.url]
    else:
        pages = [
            (f"https://{args.host}:{LIVE_PORT}/live_visualizer", live),
            (f"https://{args.host}:{UI_PORT}/group", live),
        ]

    problems = []
    with tempfile.TemporaryDirectory(prefix="helao-browser-check-") as tmpdir:
        launch_env = dict(os.environ)
        launch_env["HOME"] = str(_nss_home(ca, Path(tmpdir)))
        # Before sync_playwright(): the driver reads it at launch.
        os.environ["NODE_EXTRA_CA_CERTS"] = str(ca)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(env=launch_env)
            for url, trigger in pages:
                refused = _refused_without_cert(browser, url)
                if refused:
                    problems.append(refused)
                problems += _check_page(browser, url, args.pki, trigger)
            browser.close()

    for line in problems:
        print(f"FAIL: {line}")
    ok = "PASS (load checks only)" if args.url else "PASS"
    print(ok if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
