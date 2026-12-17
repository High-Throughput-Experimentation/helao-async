# TLS for helao stations: operator guide

TLS is opt-in, per config. When a config has a `tls:` block, every helao port a
LAN client can reach requires mutual TLS: the client must present a
certificate issued by the lab CA. Without the block, nothing changes.

Top-level config keys, `tls:` included, are documented in
`docs/config-schema.md`. Design and threat model: `docs/superpowers/specs/2026-12-11-tls-encryption-design.md`.

## What changes in TLS mode

| Listener | Plain mode | TLS mode |
|---|---|---|
| FastAPI action, orchestrator and operator servers (`port`) | `http`/`ws` | `https`/`wss`, client cert required |
| Bokeh visualizers, plate aligner | `http`/`ws` | `https`/`wss`, client cert required |
| ZMQ RPC (`port + 10000`) | plaintext | CURVE; keys enrolled over mTLS (`POST /_rpc_enroll`) |
| Reflex frontend (`port`) | `http` | `https`, client cert required; relays the backend |
| Reflex backend (`port + 1`) | config host | `127.0.0.1` only |
| Log collector (`log_port`) | `tcp://127.0.0.1` | `tcp://127.0.0.1`, unchanged |
| Runner RPC (a runner's `port + 10000`; the port is picked at random in 20000-40000) | the Reflex server's `host` (`0.0.0.0` becomes `127.0.0.1`; with no Reflex server, `127.0.0.1`) | `127.0.0.1` only, plaintext, no CURVE |

Runners are local processes, so in TLS mode they are reachable only from the
station host itself. A port probe of the LAN address finds them unbound. For
the same reason a runner's feed (the frames it pushes to the Reflex `/group`
page) goes only to Reflex servers on its own host; for each Reflex server on
another host it logs a warning and drops the feed. The Reflex backend binds
loopback, so a remote one is unreachable from the runner anyway.

Any client with a certificate from the lab CA has full access. There are no
per-user roles.

## 1. Create the lab CA (once)

Run this on an admin machine, not on a station:

```
python -m helao.helpers.helao_ca init D:\helao_ca
```

This writes `ca.pem` (the certificate, safe to copy anywhere) and `ca.key`
(the signing key). **Keep the CA directory offline**: on an encrypted USB
stick or an admin laptop, with a backup. Anyone with `ca.key` can issue a
certificate every station accepts. A station needs only `ca.pem`.

## 2. Issue a station certificate

One certificate per host, shared by every server in the group. Its SANs must
cover every `host:` value in the station's config. `localhost` and
`127.0.0.1` are always added.

A TLS Reflex server's `host` cannot be `localhost`, `0.0.0.0` or `::`.
It must be a name that appears in the station certificate's SANs (the
station's hostname or FQDN). `127.0.0.1` is accepted too (it is in every
station certificate), but a server on it is reachable only from the station
host; LAN browsers need the hostname or FQDN. Reflex's browser client drops the port of an
https backend URL on those hosts and connects to 443 instead, so the page
would render and never connect. `launch.py` refuses such a config, naming the
server, before anything starts.

```
python -m helao.helpers.helao_ca server D:\helao_ca STATION1 --san STATION1 --san station1.lab.example.edu
```

Copy `ca.pem`, `STATION1.pem` and `STATION1.key` to the station, for example
to `C:\helao_pki\` (or let `tools/helao_pki_push.sh` copy them, lock the key
down and delete it from the CA directory: see *Scripted setup* in section 5),
then add the block to the station's config:

```yaml
tls:
  ca: C:\helao_pki\ca.pem
  cert: C:\helao_pki\STATION1.pem
  key: C:\helao_pki\STATION1.key
```

A relative path resolves against the config's `root:`.

Before any server starts, `launch.py` checks the files. They must exist and
parse, the key must match the cert, the cert must chain to the CA and carry
serverAuth and clientAuth, it must not have expired, and its SANs must cover
every `host:`, and a Reflex server's host must not be one of the names
above. It also needs libzmq built with CURVE. Any failure aborts the launch
with a message that names the file or server (the CURVE error names
neither). The launcher warns when the cert expires within 30 days.

## 3. Protect key files

- **Linux:** `helao_ca` writes keys with mode 0600. Keep it that way:
  `chmod 600 /path/STATION1.key`.
- **Windows:** mode 0600 does not apply. Restrict the key to the account that
  runs helao, plus SYSTEM and Administrators, from an elevated prompt:

  ```
  icacls C:\helao_pki\STATION1.key /inheritance:r /grant:r "%USERNAME%:R" "SYSTEM:F" "Administrators:F"
  icacls C:\helao_pki\STATION1.key
  ```

  The second command shows the result. No other user or group should appear.
  Do the same for every `<name>.key` and `.p12` you copy to a PC. `ca.key`
  never leaves the CA directory.

## 4. Issue client certificates (people, scripts, Jupyter)

```
python -m helao.helpers.helao_ca client D:\helao_ca alice --p12
```

`--p12` also writes `alice.p12`, a password-protected bundle for browsers. You
are prompted for the password; it is never a command-line argument. Hand the
`.p12` and its password over by separate channels.

To issue many `.p12` files with one password, put it on the first line of a file
and use `--p12-password-file FILE` instead of `--p12`. On Linux and macOS the
file must not be readable by group or others (`chmod 600`). Keep it in the CA
directory or another private place, never in a repository. One shared password
means anyone who learns it can import every `.p12` they can also get hold of.

A script or Jupyter kernel uses PEM files instead: issue without `--p12` and
point `HELAO_TLS_CA`/`CERT`/`KEY` at `ca.pem`, `NAME.pem`, `NAME.key`.

`python -m helao.helpers.helao_ca list D:\helao_ca` shows every issued
certificate with its SANs, key usage and expiry date.

## 5. Browsers

A browser needs two imports: the lab CA as a trusted root (so the station's
certificate is accepted), and the person's `.p12` (so the station accepts the
browser).

**Chrome and Edge on Windows** use the Windows certificate store:

1. Copy `ca.pem` to `lab-ca.crt` and double-click it: *Install Certificate* →
   *Current User* → *Place all certificates in the following store* →
   *Trusted Root Certification Authorities*.
2. Double-click `alice.p12`, choose *Current User*, enter the password, and
   leave the store selection on automatic (*Personal*).
3. Restart the browser. On the first visit it asks which certificate to
   present; pick the lab one.

**Chrome on Linux** uses the NSS database:

```
certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n helao-lab-ca -i ca.pem
pk12util -d sql:$HOME/.pki/nssdb -i alice.p12
```

**Firefox keeps its own store** on every OS and ignores the steps above:

1. *Settings* → *Privacy & Security* → *Certificates* → *View Certificates*.
2. *Authorities* → *Import* → `ca.pem` → tick *Trust this CA to identify
   websites*.
3. *Your Certificates* → *Import* → `alice.p12` → enter the password.

Without a certificate, the browser shows its own error (for example
`ERR_BAD_SSL_CLIENT_AUTH_CERT` or "certificate required") before any helao
page loads. That is the expected refusal, not a helao fault.

### Scripted setup

Three scripts in `tools/` do the copying and importing of sections 2 to 5 for
one credential at a time. They do not issue certificates: that is still
`python -m helao.helpers.helao_ca` (add `--p12` or `--p12-password-file` for a
browser client). None of them takes a password as an argument.

1. **On the CA machine**, `tools/helao_pki_push.sh` copies a credential to the
   host that uses it over ssh, restricts it to one account, verifies the copy
   by hash and then deletes the secret (`.key`, `.p12`) from the CA directory:

   ```
   tools/helao_pki_push.sh [-d DEST] CA_DIR NAME SSH_TARGET windows|linux ACCOUNT
   ```

   - The leaf's extended key usage decides: a certificate with "TLS Web Server
     Authentication" is a station and pushes `ca.pem`, `NAME.pem`, `NAME.key`.
     Any other is a client: with `NAME.p12` in the CA directory a browser
     client (pushes `ca.pem`, `NAME.p12`), without it a PEM client for scripts
     and Jupyter (pushes `ca.pem`, `NAME.pem`, `NAME.key`, like a station).
     `NAME` follows the `helao_ca` rule (a plain stem, not `ca`), and `ca.key`
     is never pushed.
   - `ACCOUNT` is the account that runs helao (station), the browser user
     (browser client) or the script user (PEM client). For a Linux station or
     PEM client, `ACCOUNT` may instead be `:GROUP[,GROUP...]`: the key is then
     `0640 root:GROUP`, and each further group gets read access by ACL (needs
     `setfacl`, package `acl`). On Windows the script locks the directory (existing or new) to it,
     SYSTEM and Administrators before anything is copied, then refuses unless
     the directory is not a junction or link, is owned by SYSTEM or
     Administrators and has access entries for only those three (a directory
     another local user pre-created fails this: delete it and re-run; one the
     script creates is given to Administrators). Each file is then locked the
     same way. The check covers `DEST` itself only: with a custom `-d DEST`,
     its parent directories must not be writable or deletable by non-admin
     users. On Linux the secret is `0600`, owned by it; root can read it too.
   - Files go to `C:\helao_pki` on Windows, `/etc/helao_pki` for a Linux
     station or PEM client, and the account's home for a Linux browser client.
     `-d DEST` overrides.
   - `SSH_TARGET` logs in as an administrator (Windows) or a user with
     passwordless sudo (Linux). No existing file is overwritten, except a
     `ca.pem` identical to the CA's. On Linux the files go over ssh straight
     into a root-run script, which removes any file it wrote if it fails partway
     and leaves no temporary copy. A failed Windows copy or lock-down removes
     the files it wrote (a pre-existing identical `ca.pem` is not re-sent or
     removed). `DEST` and `ACCOUNT` must not contain control characters. On
     Windows the script runs `powershell -EncodedCommand` over ssh, which
     Defender or an EDR product may flag. If the Linux connection drops before
     the hash comes back, the state of the target is unknown: check `DEST`
     there. The key stays in the CA directory until the hash matches.

2. **On the station, as the browser user, in a desktop session**, import the
   pushed `.p12` and the lab CA:

   - Windows: `powershell -ExecutionPolicy Bypass -File tools\import_client_cert.ps1 C:\helao_pki\NAME.p12 [-Firefox]`.
     The key is stored non-exportable. `-Firefox` sets prefs in every Firefox
     profile of that user (classic and Microsoft Store) so Firefox uses the
     Windows store; with the `.p12` already deleted, `-Firefox` alone still does
     that. The CA goes to `CurrentUser\Root`, which trusts it for every
     purpose; the Linux import trusts it for TLS servers only (`C,,`). This
     cannot run over an ssh key login: Windows protects the stored key with
     the user's logon secret. A `user.js` with an unterminated `/*` comment is
     left alone with a warning.
   - Linux: `tools/import_client_cert.sh NAME.p12` imports into
     `~/.pki/nssdb` (Chrome, Chromium) and every Firefox profile (including
     snap, flatpak and `~/.config/mozilla`). Close Firefox first. It needs
     `certutil`, `pk12util` (`libnss3-tools`) and `openssl`. The CA is trusted
     under a per-CA nickname, so after a CA rotation the new CA is trusted too.

   Both delete the `.p12` after a successful import (`-Keep` / `--keep` to
   keep it), except when no Firefox profile was found for the Firefox request
   (Windows `-Firefox`) or imported (Linux): the `.p12` is then kept with a
   warning, so a later run can still use it. On Linux `--delete` removes it
   anyway.

**Jupyter on a hub host.** One shared `jupyter` PEM client, readable by every
hub user, lets each notebook enable TLS with one call (the private deployment's
`tls_env.enable()` reads `/etc/helao_pki/jupyter.*`):

```
python -m helao.helpers.helao_ca client CA_DIR jupyter
tools/helao_pki_push.sh CA_DIR jupyter HUB_HOST linux ':HUB_GROUP[,DOMAIN_GROUP]'
```

Every member of those groups can then present the `jupyter` certificate, so
servers cannot tell hub users apart. For per-person accountability, issue one
PEM client per person instead and push it with that person's account.

For browsers on the station host itself, one shared client certificate per
station (for example `STATION1-console`) imported into the account that runs
helao is enough: whoever can log in as that account can use the station's
pages. People who browse from other machines get their own `.p12`.

**First Windows use.** The Windows paths of these scripts were checked by
parsing every script they generate, not by running them on Windows. Push the
first station credential while watching the output, then confirm on the
station that `icacls C:\helao_pki` and `icacls C:\helao_pki\*` list only the
helao account, `SYSTEM` and `Administrators`, and that the owner is
`Administrators` (`dir /q C:\helao_pki`). If any step fails, the script keeps
the secret in the CA directory; report the output before retrying.

## 6. Scripts and Jupyter

A process that is not launched from a station config turns TLS on with three
env vars. Either all three are set, or none is; a partial set is an error that
names the missing variable.

| Variable | Value |
|---|---|
| `HELAO_TLS_CA` | path to `ca.pem` |
| `HELAO_TLS_CERT` | path to the person's `<name>.pem` |
| `HELAO_TLS_KEY` | path to the person's `<name>.key` |

Set them before the first helao import, for example in the first notebook
cell:

```python
import os
os.environ["HELAO_TLS_CA"] = r"C:\helao_pki\ca.pem"
os.environ["HELAO_TLS_CERT"] = r"C:\helao_pki\alice.pem"
os.environ["HELAO_TLS_KEY"] = r"C:\helao_pki\alice.key"
```

Or set them once per kernel, in the `env` map of the kernel's `kernel.json`.
They take precedence over any config's `tls:` block for off-host and
non-launcher clients (a launched group ignores them, see below). helao builds
`https`/`wss` URLs and loads the certificate itself; scripts call the
dispatcher as before.

These variables never reach a station's servers: `launch.py` strips
`HELAO_TLS_*` from every process it spawns, so servers take TLS only from the
config's `tls:` block. Setting them in an environment that also launches
helao is therefore safe.

## 7. Jupyter / JupyterHub on a station host

A station host running JupyterHub serves notebooks to several users, and each
kernel is an off-host-style client of the station's servers. Give the kernels
their own certificate, separate from the host's:

1. On the CA machine, issue a client certificate (clientAuth only, so it
   cannot serve):

   ```
   python -m helao.helpers.helao_ca client D:\helao_ca jupyter
   ```

2. Copy `ca.pem`, `jupyter.pem` and `jupyter.key` to the station host, for
   example to `/etc/helao_pki/`. Make the client key readable only by the
   group of hub users, and keep the host key readable only by the service
   account that runs helao:

   ```
   sudo chown root:<hub-users-group> /etc/helao_pki/jupyter.pem /etc/helao_pki/jupyter.key
   sudo chmod 640 /etc/helao_pki/jupyter.pem /etc/helao_pki/jupyter.key
   sudo chown <helao-service-account> /etc/helao_pki/STATION1.key
   sudo chmod 600 /etc/helao_pki/STATION1.key
   ```

   Anyone in the hub users' group has full access to the station; that group's
   membership is the access control. To cut one person off without rotating
   the CA, remove them from the group. If they may have copied the key, rotate
   the CA (section 10).

3. Set the three variables for every kernel. Either use JupyterHub's
   `jupyterhub_config.py`:

   ```python
   c.Spawner.environment = {
       "HELAO_TLS_CA": "/etc/helao_pki/ca.pem",
       "HELAO_TLS_CERT": "/etc/helao_pki/jupyter.pem",
       "HELAO_TLS_KEY": "/etc/helao_pki/jupyter.key",
   }
   ```

   or set them as env vars on the shared kernel environment: in conda,
   `conda env config vars set -n <env> HELAO_TLS_CA=/etc/helao_pki/ca.pem ...`;
   in pixi, the workspace's `[activation.env]` table. This is safe even when
   the same environment launches helao, because `launch.py` strips
   `HELAO_TLS_*` from the servers it spawns.

4. Restart the hub (or users' servers) so new kernels pick the variables up.
   From a notebook, `from helao.helpers import tls; tls.tls_enabled()` should
   return `True`.

## 8. Changes that apply with TLS off too

The TLS work changed four things for every station, with or without a `tls:`
block. The user accepted these:

- The dispatcher's HTTP calls use pooled `httpx` clients, one per event loop
  (or thread) and timeout profile, with `keepalive_expiry=2.0` s. An idle
  connection is dropped after 2 s, so a restarted peer is reconnected.
- The Reflex frontend's chart relay ignores `HTTP_PROXY`/`HTTPS_PROXY`,
  forwards the request headers to the backend, and times out after 30 s.
- The runner feed (httpx with `trust_env=False`) and the hot-reload
  `/runners_busy` probe (`requests` with an empty proxy map) ignore
  environment proxies, so a station's `HTTP_PROXY` can no longer capture
  those calls.
- `HEAD` on `/xy/buffers/<panel_id>` is now answered by the relay and the
  backend (200, or 404 for an unknown panel). It returned 405 before.

Runners serve their RPC on `127.0.0.1` in TLS mode only. With TLS off they
bind as before.

## 9. Expiry and renewal

Host and client certificates last 2 years, the CA 10 years.

- `helao_ca list <dir>` shows the expiry dates. Check it when planning a
  station's maintenance.
- `launch.py` warns from 30 days before a station certificate expires, and
  refuses to launch once it has expired.
- To renew, `helao_ca` refuses to overwrite an existing key, so move the old
  `<name>.pem`/`<name>.key` (and `<name>.p12` for a client issued with
  `--p12`) aside first. Then issue again under the same name,
  copy the new pair to the host, and relaunch.

## 10. Revocation: rotate the CA

There is no CRL. To revoke a lost key or a departed user, replace the CA:

1. `helao_ca init` a **new** CA directory.
2. Issue a new certificate for every station and every remaining user.
3. Per station, in the rollout order below: install the new files, update the
   `tls:` paths, and relaunch.
4. In every browser, import the new root and the new `.p12`, then delete the
   old root (Windows: `certmgr.msc` → *Trusted Root Certification
   Authorities*; Firefox: *Authorities* tab). Until the old root is deleted, a
   browser still trusts certificates the old CA signed.
5. Destroy the old `ca.key`.

## 11. Rollout

A station with `tls:` rejects every plaintext caller, so get its off-host
clients ready **before** its config changes: browsers with root + `.p12`,
Jupyter users with env vars, and scripts on other hosts.

Prerequisites and gates, none of which a `tls:` rollout may skip:

- Golden-capture scripts (`harness/capture.py`, the `hte` smoke captures) build
  URLs with `http_url` and pass `requests_kwargs()`, so they reach a TLS
  station when run with `HELAO_TLS_*` set. `hte`'s
  `browser_parity/check_aligner.py` loads the page without a client
  certificate: run it against a TLS-off config.
- A Windows station needs a manual check that ZMQ CURVE and ZAP work (the ZAP
  handler and libzmq's CURVE support) before its first `tls:` rollout. Linux
  CI does not cover Windows. `launch.py` refuses a libzmq without CURVE, but
  it does not exercise the handshake.

1. `goldentls` on the dev workstation. Run the end-to-end test, the latency
   gate and the browser check (below). The gate must pass.
2. One low-risk station, together with its operator browsers and the Jupyter
   users that reach it.
3. The other stations, one at a time.

## 12. Verification tools

Run these from the repo root. Activate the helao env first
(`source activate_helao.sh`; on Windows `activate_helao.bat`), then call
`python` directly.

| Tool | What it proves | Command |
|---|---|---|
| `helao/deploy/test/tests/test_goldentls_e2e.py` | No implied port on the LAN address answers plaintext, a no-cert TLS client, a foreign-CA client or plain ZMQ; one sequence completes | `HELAO_TLS_E2E=1 python -m pytest helao/deploy/test/tests/test_goldentls_e2e.py -q` |
| `helao/deploy/test/tests/tls_latency_gate.py` | Dispatch p50/p99 with TLS on stays within 0.5/2 ms of TLS off, with no HTTP fallback (`dispatcher.HTTP_FALLBACKS`) | `python helao/deploy/test/tests/tls_latency_gate.py` |
| `helao/deploy/test/tests/browser_check_tls.py` | Bokeh and Reflex `/group` pages load only with a client cert and update live | scratch Playwright venv, below |

**The end-to-end test** is opt-in: it does nothing without `HELAO_TLS_E2E=1`.
It launches a whole group (the first run also builds the Reflex bundle) and
takes minutes. Nothing else may be using goldentls's ports (8101-8102, 5102,
5110-5111, 8190, 18101-18102). The test process acts as an off-host client with
the operator certificate in `HELAO_TLS_*`, and the launcher is deliberately
started with `HELAO_TLS_*` pointing at a foreign CA, to prove that `launch.py`
strips them. **Do not run it under `run_tests.py`**: that runner's per-file
timeout kills pytest before teardown and can orphan the group.

**The latency gate** launches goldentls's orchestrator and sim server twice on
127.0.0.1, TLS off and then TLS on (no Reflex, no Bokeh), in copies under a
temp dir. Nothing else may be running on 8101-8102, 8190 or 18101-18102. It
passes when on-p50 is at most off-p50 + 0.5 ms, on-p99 is at most off-p99 +
2 ms, and no dispatch fell back to HTTP(S). It prints a table and exits 1 on
failure; a failure blocks rollout.

**The browser check** is not a pytest module and does not run in the helao
env: Playwright lives in a scratch venv. It needs Playwright 1.46 or newer
(for `client_certificates`), `certutil` (nss-tools) and Chromium from
`playwright install chromium`. It shows the NSS approach for Chromium on
Linux: a temporary HOME whose `$HOME/.pki/nssdb` trusts the lab CA, the same
as an operator's browser, never ignoring certificate errors. Do not ignore
certificate errors in a browser or a script.

The script's default `--host` is this machine's hostname, and goldentls.yml
binds loopback, so launch a written copy hosted on a name in the station
cert's SANs. (Pointing `--host 127.0.0.1` at goldentls.yml may work, but it
is unverified.) `make_station_pki` raises `FileExistsError` if the PKI
directory already exists, so delete `/tmp/helao-goldentls` first when
repeating the recipe:

```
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
```

Per page it checks that: (1) without a client certificate, with the CA
trusted, the page is refused (a refusal naming `ERR_CERT` is a FAIL, because
the CA is not trusted and the refusal proves nothing); (2) with the operator
certificate the page loads without page errors; (3) after the script starts a
sim acquisition and an orchestrator wait over mTLS, the page's websockets
receive frames; (4) every request and websocket goes to the page's own port,
never Reflex's backend at port + 1. `--url URL` (repeatable) checks only 1, 2
and 4 on those URLs, for a stub server.

To check a station by hand from another PC, these must all fail:
`curl http://STATION1:<port>/get_status` and
`curl --cacert ca.pem -X POST https://STATION1:<port>/get_status`. This one
must succeed:
`curl --cacert ca.pem --cert alice.pem --key alice.key -X POST https://STATION1:<port>/get_status`.
