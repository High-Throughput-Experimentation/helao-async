#!/usr/bin/env bash
# Install one helao TLS credential from the CA directory on the host that uses it
# (docs/tls.md sections 2-5), then delete the secret from the CA directory.
# Certificates are still issued with `python -m helao.helpers.helao_ca`; this script
# only moves the result.
#
#   tools/helao_pki_push.sh [-d DEST] CA_DIR NAME SSH_TARGET windows|linux ACCOUNT
#
# NAME.pem decides what NAME is: a leaf whose extended key usage includes "TLS Web Server
# Authentication" is a station (copies ca.pem + NAME.pem + NAME.key for the tls: block);
# any other leaf is a client: with NAME.p12 a browser client (copies ca.pem + NAME.p12, which
# ACCOUNT then imports with tools/import_client_cert.{ps1,sh}), without it a PEM client for
# scripts and Jupyter (copies ca.pem + NAME.pem + NAME.key, read through HELAO_TLS_*).
#
# ACCOUNT is the one that uses the secret: the account that runs helao (station), the
# browser user (browser client) or the script/notebook user (PEM client). On Windows the
# directory and every file in it are restricted to ACCOUNT, SYSTEM and Administrators
# (applied before the secret is copied, also to an existing DEST); on Linux the secret is
# 0600 owned by ACCOUNT. Linux station or PEM client only: ACCOUNT ':GROUP[,GROUP...]'
# makes the secret 0640 root:GROUP, each further GROUP added by ACL (needs setfacl), e.g.
# every Jupyter user on a hub: ':jupyterhub-users,hte users'.
# DEST defaults to C:\helao_pki (Windows), /etc/helao_pki (Linux station or PEM client) or
# ACCOUNT's home directory (Linux browser client). SSH_TARGET must log in as an administrator (Windows) or a
# user with passwordless sudo (Linux). Existing files are never overwritten, except an
# identical ca.pem. After the copy is verified by hash, NAME.key and NAME.p12 are deleted
# from CA_DIR; NAME.pem stays for `helao_ca list`. A failed copy removes what it wrote.
# Issue with `helao_ca client CA_DIR NAME --p12-password-file FILE` to skip the prompt.
# Windows note: Defender/EDR may flag the `powershell -EncodedCommand` this runs over ssh.
set -euo pipefail

usage() { sed -n '2,28s/^# \{0,1\}//p' "$0" >&2; exit 2; }
DEST=
if [ "${1:-}" = -d ]; then
    [ $# -ge 2 ] || { echo "-d needs a DEST value" >&2; usage; }
    DEST=$2; shift 2
fi
[ $# -eq 5 ] || usage
CA=$1 NAME=$2 T=$3 OS=$4 ACCT=$5
case $OS in windows | linux) ;; *) echo "OS must be windows or linux" >&2; exit 2 ;; esac

# same rule as helao/helpers/helao_ca.py _check_name
case $NAME in
    '' | . | .. | ca | */* | *\\* | *:*) echo "bad NAME '$NAME': use a plain file stem other than 'ca'" >&2; exit 2 ;;
esac
[ -f "$CA/$NAME.pem" ] || { echo "missing $CA/$NAME.pem" >&2; exit 1; }
EKU=$(openssl x509 -noout -ext extendedKeyUsage -in "$CA/$NAME.pem" 2>/dev/null) || EKU=
case $EKU in
    *"TLS Web Server Authentication"*)
        KIND=station SECRET=$NAME.key FILES=(ca.pem "$NAME.pem" "$NAME.key") ;;
    *)
        if [ -f "$CA/$NAME.p12" ]; then
            KIND=client SECRET=$NAME.p12 FILES=(ca.pem "$NAME.p12")
        else
            KIND=pem SECRET=$NAME.key FILES=(ca.pem "$NAME.pem" "$NAME.key")
            echo "$NAME is a client without $NAME.p12: pushing it as a PEM client (unencrypted key for scripts/Jupyter)" >&2
        fi ;;
esac
case $ACCT in
    :*)
        [ "$OS" = linux ] && [ $KIND != client ] ||
            { echo "ACCOUNT ':GROUP' is for a Linux station or PEM client only" >&2; exit 2; }
        if (LC_ALL=C; [[ $ACCT == *[[:cntrl:]]* || $ACCT == *, || $ACCT == : ]]); then
            echo "bad ACCOUNT '$ACCT': ':GROUP[,GROUP...]' with no control characters or empty group" >&2; exit 2
        fi
        IFS=, read -ra GROUPS_ <<<"${ACCT#:}"
        for g in "${GROUPS_[@]}"; do
            case $g in '' | -*) echo "bad group '$g' in ACCOUNT '$ACCT'" >&2; exit 2 ;; esac
        done ;;
esac
[ "$(basename "$SECRET")" != ca.key ] || { echo "refusing to push ca.key" >&2; exit 2; }
for f in "${FILES[@]}"; do [ -f "$CA/$f" ] || { echo "missing $CA/$f" >&2; exit 1; }; done
sha() { sha256sum "$1" | cut -c1-64; }
CA_SHA=$(sha "$CA/ca.pem") SECRET_SHA=$(sha "$CA/$SECRET")
SSH=(ssh -o BatchMode=yes "$T")

if [ "$OS" = windows ]; then
    DEST=${DEST:-'C:\helao_pki'}
    for v in "$DEST" "$ACCT"; do
        if (LC_ALL=C; [[ $v == *[[:cntrl:]]* ]]); then
            echo "DEST and ACCOUNT must not contain control characters: '$v'" >&2; exit 2
        fi
    done
    q() {  # PowerShell single-quoted literal; it also reads U+2018..U+201B as quotes, so double those (UTF-8 bytes: locale-independent)
        local s=$1 c
        for c in "'" $'\xe2\x80\x98' $'\xe2\x80\x99' $'\xe2\x80\x9a' $'\xe2\x80\x9b'; do s=${s//"$c"/"$c$c"}; done
        printf "'%s'" "$s"
    }
    ps() {  # run a PowerShell script on the target, whatever its default ssh shell
        local enc
        enc=$(printf '%s' "\$ErrorActionPreference='Stop'; \$ProgressPreference='SilentlyContinue'; \$d=$(q "$DEST"); \$a=$(q "$ACCT")
try { $1 } catch { [Console]::Error.WriteLine(\$_.Exception.Message); exit 1 }" |
            iconv -f utf-8 -t utf-16le | base64 -w0)
        "${SSH[@]}" "powershell -NoProfile -NonInteractive -EncodedCommand $enc" </dev/null | tr -d '\r'
    }
    names=$(for f in "${FILES[@]:1}"; do printf '%s,' "$(q "$f")"; done)
    # ACCOUNT, SYSTEM and Administrators by SID (locale-independent); inheritance cut
    acl_dir="/inheritance:r /grant:r \"\${a}:(OI)(CI)RX\" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'"
    # DEST must not be (or have been swapped for) a junction/link; re-checked after Get-Acl and before copying
    # One full check of DEST, used before the lock-down and again right before copying: not a
    # junction/link, owned by SYSTEM or Administrators, and access entries for only ACCOUNT,
    # SYSTEM and Administrators (SIDs; anything else, or unknown, fails closed).
    chk="
\$sidT = [System.Security.Principal.SecurityIdentifier]
\$ok = @(([System.Security.Principal.NTAccount]\$a).Translate(\$sidT).Value, 'S-1-5-18', 'S-1-5-32-544')
if ((Get-Item -Force -LiteralPath \$d).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw \"\$d is a junction or link; refusing\" }
\$acl = Get-Acl -LiteralPath \$d
if ((Get-Item -Force -LiteralPath \$d).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw \"\$d became a junction or link; refusing\" }
\$own = \$acl.GetOwner(\$sidT).Value
if (@('S-1-5-18', 'S-1-5-32-544') -notcontains \$own) { throw \"\$d is owned by \$own, not SYSTEM or Administrators; remove it and re-run\" }
foreach (\$r in \$acl.GetAccessRules(\$true, \$true, \$sidT)) {
  if (\$ok -notcontains \$r.IdentityReference.Value) { throw \"\$d has an access entry for \$(\$r.IdentityReference.Value); remove the directory and re-run\" }
}"
    rollback() {  # remove only what this run wrote
        local script=
        for f in "${FILES[@]:1}"; do script+="Remove-Item -ErrorAction SilentlyContinue (Join-Path \$d $(q "$f"));"; done
        [ "$CA_PRE" = 1 ] || script+="Remove-Item -ErrorAction SilentlyContinue (Join-Path \$d 'ca.pem')"
        ps "$script" >/dev/null 2>&1 || echo "could not clean up partial files in $DEST on $T" >&2
    }
    CA_PRE=$(ps "
\$new = -not (Test-Path \$d)
if (-not \$new) {  # before /setowner and icacls, which would follow a junction
  \$it = Get-Item -Force -LiteralPath \$d
  if (\$it.LinkType -or (\$it.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw \"\$d is a junction or link; refusing\" }
}
if (\$new) {
  New-Item -ItemType Directory \$d | Out-Null
  icacls \$d /setowner '*S-1-5-32-544' /L | Out-Null  # the creator would own it otherwise
  if (\$LASTEXITCODE) { Remove-Item \$d; throw \"cannot set the owner of \${d}; run this as an administrator\" }
}
icacls \$d $acl_dir /L | Out-Null
if (\$LASTEXITCODE) { if (\$new) { Remove-Item \$d }; throw \"icacls failed on \${d}: does account \$a exist?\" }
$chk
foreach (\$f in @(${names%,})) { if (Test-Path (Join-Path \$d \$f)) { throw \"\$d\\\$f exists; move it aside first\" } }
\$c = Join-Path \$d 'ca.pem'
if (Test-Path \$c) {
  if ((Get-FileHash \$c).Hash -ne '${CA_SHA^^}') { throw \"\$c differs from this CA's ca.pem\" }
  1
} else { 0 }") || exit 1
    CA_PRE=$(echo "$CA_PRE" | tail -1)
    ps "$chk" >/dev/null || exit 1
    SEND=("${FILES[@]}"); [ "$CA_PRE" = 1 ] && SEND=("${FILES[@]:1}")  # keep a pre-existing identical ca.pem untouched
    if ! scp -q -o BatchMode=yes "${SEND[@]/#/$CA/}" "$T:${DEST//\\//}/"; then
        echo "scp failed" >&2; rollback; exit 1
    fi
    perm=R; [ $KIND = client ] && perm='(R,D)'  # a client may delete its .p12 after import
    if ! got=$(ps "
$chk
foreach (\$f in @(${names%,}) + 'ca.pem') {
  \$p = Join-Path \$d \$f
  \$perm = if (\$f -eq $(q "$SECRET")) { '$perm' } else { 'R' }
  icacls \$p /inheritance:r /grant:r \"\${a}:\$perm\" '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null
  if (\$LASTEXITCODE) { throw \"icacls failed on \$p\" }
}
\$s = Join-Path \$d $(q "$SECRET")
(Get-FileHash \$s).Hash.ToLower()
icacls \$s"); then
        echo "could not lock down files on $T" >&2; rollback; exit 1
    fi
else
    rc=0
    if [[ $ACCT == :* ]]; then
        "${SSH[@]}" "getent group $(printf '%q ' "${GROUPS_[@]}")" </dev/null >/dev/null || rc=$?
    else
        ENTRY=$("${SSH[@]}" "getent passwd $(printf %q "$ACCT")" </dev/null) || rc=$?
    fi
    case $rc in
        0) ;;
        2) echo "no account (or one of the groups) $ACCT on $T" >&2; exit 1 ;;
        *) echo "ssh to $T failed (rc=$rc)" >&2; exit 1 ;;
    esac
    if [ $KIND = client ]; then
        HOME_DIR=$(echo "$ENTRY" | cut -d: -f6)
        [ -n "$HOME_DIR" ] || { echo "account $ACCT on $T has no home directory" >&2; exit 1; }
        DEST=${DEST:-$HOME_DIR}
    fi
    DEST=${DEST:-/etc/helao_pki}
    # The files travel on stdin into a root-run script that unpacks them into a root-owned
    # 0700 temp dir it removes itself: no key copy exists on the target outside DEST.
    read -r -d '' REMOTE <<'EOF' || true
set -euo pipefail
d=$1 a=$2 ca_sha=$3 kind=$4 s_sha=$5; shift 5
w=()  # files this run wrote; removed again if anything fails
t=$(umask 077; mktemp -d)
cleanup() { rc=$?; rm -rf "$t"; [ $rc = 0 ] || for f in ${w[@]+"${w[@]}"}; do rm -f "$d/$f"; done; }
trap cleanup EXIT
tar -x --no-same-owner -f - -C "$t"
for f in "${@:2}"; do [ ! -e "$d/$f" ] || { echo "$d/$f exists; move it aside first" >&2; exit 1; }; done
g=()  # ':GROUP[,GROUP...]': secret 0640 root:first group, the rest by ACL
if [[ $a == :* ]]; then
    IFS=, read -ra g <<<"${a#:}"
    [ ${#g[@]} -lt 2 ] || command -v setfacl >/dev/null || { echo "more than one group needs setfacl (package acl)" >&2; exit 1; }
fi
if [ -e "$d/ca.pem" ]; then
    [ "$(sha256sum "$d/ca.pem" | cut -c1-64)" = "$ca_sha" ] || { echo "$d/ca.pem differs from this CA's" >&2; exit 1; }
else
    [ -d "$d" ] || install -d -m 0755 "$d"  # never re-mode an existing dir (a home)
    install -m 0644 -o root -g root "$t/ca.pem" "$d/"; w+=(ca.pem)
fi
if [ "$kind" != client ]; then install -m 0644 -o root -g root "$t/$2" "$d/"; w+=("$2"); fi
s=${*: -1}
if [ ${#g[@]} -gt 0 ]; then
    w+=("$s"); install -m 0640 -o root -g "${g[0]}" "$t/$s" "$d/"
    for x in "${g[@]:1}"; do  # by GID: setfacl's ACL text ends a name at whitespace ('hte users')
        gid=$(getent group "$x" | cut -d: -f3); [ -n "$gid" ] || { echo "no group $x" >&2; exit 1; }
        setfacl -m "g:$gid:r" "$d/$s"
    done
else
    w+=("$s"); install -m 0600 -o "$a" "$t/$s" "$d/"  # listed first: a failed chown leaves no stray file
fi
[ "$(sha256sum "$d/$s" | cut -c1-64)" = "$s_sha" ] || { echo "hash mismatch for $s on the target" >&2; exit 1; }
sha256sum "$d/$s" | cut -c1-64
ls -l "$d/$s"
EOF
    b64=$(printf '%s' "$REMOTE" | base64 -w0)
    got=$(tar -C "$CA" -cf - "${FILES[@]}" |
        "${SSH[@]}" "sudo -n bash -c 'eval \"\$(printf %s $b64 | base64 -d)\"' _ $(printf '%q ' "$DEST" "$ACCT" "$CA_SHA" "$KIND" "$SECRET_SHA" "${FILES[@]}")") ||
        { echo "install on $T failed; the remote script removes what it wrote when it fails, but if the connection dropped the target state is unknown (check DEST there); $SECRET stays in $CA" >&2; exit 1; }
fi

echo "$got" | tail -n +2
if [ "$(echo "$got" | head -1)" != "$SECRET_SHA" ]; then
    echo "hash mismatch for $SECRET on $T; kept in $CA" >&2
    [ "$OS" = windows ] && rollback
    exit 1
fi
rm -f "$CA/$NAME.key" "$CA/$NAME.p12"
echo "$NAME ($KIND) installed in $DEST on $T; $NAME.key/.p12 deleted from $CA"
if [ $KIND = pem ]; then
    echo "next, in the script or notebook: tls_env.enable(\"$NAME\", \"$DEST\") or set HELAO_TLS_CA/CERT/KEY to $DEST/{ca.pem,$NAME.pem,$NAME.key}"
elif [ $KIND = client ]; then
    echo "next, as $ACCT in its desktop session: tools/import_client_cert.$([ "$OS" = windows ] && echo ps1 || echo sh) <path to $NAME.p12>"
fi
