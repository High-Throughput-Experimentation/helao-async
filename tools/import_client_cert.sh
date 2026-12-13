#!/usr/bin/env bash
# Import a helao lab client certificate (.p12) and the lab CA for this Linux user's browsers
# (docs/tls.md section 5, scripted). Run it as the user whose browser opens the helao pages.
#
#   tools/import_client_cert.sh [--keep | --delete] P12 [CA_PEM]
#
# Targets the NSS database ~/.pki/nssdb (Chrome, Chromium, Edge) and every Firefox profile,
# including snap, flatpak and XDG (~/.config/mozilla) ones. Close Firefox first. pk12util
# asks for the .p12 password once per database. CA_PEM defaults to ca.pem next to the .p12.
# The lab CA is trusted per certificate (nickname "helao lab CA <fingerprint>"), so a
# rotated CA is trusted next to the old one. The .p12 is deleted after the imports only if
# a Firefox profile was among them (Firefox may be installed or started later); with none,
# it is kept and a warning says so, unless --delete. --keep never deletes.
# Needs certutil, pk12util (libnss3-tools) and openssl.
# NSS has no non-exportable keys: the imported key is protected by this home directory's
# permissions only.
set -euo pipefail

KEEP=0 FORCE=0
while [ $# -gt 0 ]; do
    case $1 in --keep) KEEP=1 ;; --delete) FORCE=1 ;; *) break ;; esac
    shift
done
if [ $# -lt 1 ] || [ $# -gt 2 ] || { [ $KEEP = 1 ] && [ $FORCE = 1 ]; }; then sed -n '2,16s/^# \{0,1\}//p' "$0" >&2; exit 2; fi
P12=$1 CA=${2:-$(dirname "$1")/ca.pem}
for f in "$P12" "$CA"; do [ -r "$f" ] || { echo "cannot read $f" >&2; exit 1; }; done
for c in certutil pk12util openssl; do
    command -v $c >/dev/null || { echo "$c not found: install libnss3-tools (Debian/Ubuntu) or nss-tools" >&2; exit 1; }
done

dbs=("$HOME/.pki/nssdb")
if [ ! -f "$HOME/.pki/nssdb/cert9.db" ]; then
    mkdir -p "$HOME/.pki" && { [ -d "$HOME/.pki/nssdb" ] || mkdir -m 0700 "$HOME/.pki/nssdb"; }
    certutil -d "sql:$HOME/.pki/nssdb" -N --empty-password
fi
ff=0
for d in "$HOME"/.mozilla/firefox/*/ "${XDG_CONFIG_HOME:-$HOME/.config}"/mozilla/firefox/*/ \
         "$HOME"/snap/firefox/common/.mozilla/firefox/*/ \
         "$HOME"/.var/app/org.mozilla.firefox/.mozilla/firefox/*/; do
    [ -f "$d/cert9.db" ] && { dbs+=("${d%/}"); ff=1; }
done
rc=0; pgrep -u "$(id -un)" -x 'firefox|firefox-esr' >/dev/null || rc=$?
case $rc in
    0) echo "Firefox is running; close it first (its certificate database is in use)" >&2; exit 1 ;;
    1) ;;
    *) echo "pgrep failed (rc=$rc); cannot tell whether Firefox is running" >&2; exit 1 ;;
esac
[ $ff = 1 ] || echo "warning: no Firefox profile found; only ~/.pki/nssdb (Chrome, Chromium, Edge) is imported" >&2

fp=$(openssl x509 -in "$CA" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d : | cut -c1-16)
nick="helao lab CA $fp"
for db in "${dbs[@]}"; do
    echo "== $db"
    certutil -d "sql:$db" -L -n "$nick" >/dev/null 2>&1 ||
        certutil -d "sql:$db" -A -t "C,," -n "$nick" -i "$CA"
    pk12util -d "sql:$db" -i "$P12"
done

if [ $KEEP = 1 ]; then :
elif [ $ff = 0 ] && [ $FORCE = 0 ]; then
    echo "kept $P12 (no Firefox profile was imported; re-run later for Firefox, or use --delete)" >&2
else
    rm -f "$P12" && echo "deleted $P12" || echo "could not delete $P12; ask an administrator" >&2
fi
echo "restart the browser and pick the lab certificate when asked"
