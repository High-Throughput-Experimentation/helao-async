<#
.SYNOPSIS
Import a helao lab client certificate (.p12) and the lab CA for this Windows user's browsers.

.DESCRIPTION
docs/tls.md section 5, scripted. Run it as the user whose browser opens the helao pages,
in that user's desktop session (console or RDP): Windows stores the private key under the
user's logon secret, which an ssh key login does not have.

- ca.pem (next to the .p12 unless -Ca is given) goes to CurrentUser\Root. Windows shows a
  security warning naming the "helao lab CA"; answer Yes. Unlike the Linux script's
  server-only trust, Root trusts this CA for every purpose (the CA cert has no EKU).
- the .p12 goes to CurrentUser\My with a NON-exportable key. The password is read from the
  prompt only.
- with -Firefox, every Firefox profile of this user (classic and Microsoft Store/MSIX) gets
  user.js prefs, set to true, that make Firefox use the Windows store for client
  certificates and trusted roots. If the .p12 is already gone, -Firefox alone just does this.
- the .p12 is deleted after a verified import, unless -Keep, or unless -Firefox was given
  and no Firefox profile was found (it is then kept, so a re-run can still use it).

Edge and Chrome use the Windows store: restart them, and pick the lab certificate when asked.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File tools\import_client_cert.ps1 C:\helao_pki\station1-console.p12 -Firefox
#>
param(
    [Parameter(Mandatory)][string]$P12,
    [string]$Ca,
    [switch]$Firefox,
    [switch]$Keep
)
$ErrorActionPreference = 'Stop'
$P12 = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($P12)
$haveP12 = Test-Path -LiteralPath $P12
if (-not $haveP12 -and -not $Firefox) { throw "cannot read $P12" }
if (-not $Ca) { $Ca = Join-Path (Split-Path $P12) 'ca.pem' }
$Ca = (Resolve-Path $Ca).Path
$firefoxFound = $false

$caCert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $Ca
if (Get-ChildItem Cert:\CurrentUser\Root | Where-Object Thumbprint -eq $caCert.Thumbprint) {
    Write-Host "lab CA already trusted: $($caCert.Subject)"
} else {
    Import-Certificate -FilePath $Ca -CertStoreLocation Cert:\CurrentUser\Root | Out-Null
    Write-Host "lab CA trusted: $($caCert.Subject)"
}

if ($haveP12) {
    $P12 = (Resolve-Path -LiteralPath $P12).Path
    $pw = Read-Host -AsSecureString "Password for $(Split-Path -Leaf $P12)"
    # no -Exportable: the key cannot be exported from the store again
    $imported = Import-PfxCertificate -FilePath $P12 -CertStoreLocation Cert:\CurrentUser\My -Password $pw
    $leaf = $imported | Where-Object HasPrivateKey | Select-Object -First 1
    if (-not $leaf) { throw "no certificate with a private key was imported from $P12" }
    Write-Host "client certificate imported: $($leaf.Subject), expires $($leaf.NotAfter.ToString('yyyy-MM-dd'))"
} else {
    Write-Host "$P12 not found: skipping the certificate import"
}

if ($Firefox) {
    $roots = @("$env:APPDATA\Mozilla\Firefox\Profiles",
               "$env:LOCALAPPDATA\Packages\Mozilla.Firefox_*\LocalCache\Roaming\Mozilla\Firefox\Profiles")
    # Get-Item resolves the wildcard to the Profiles folders; list their children explicitly
    $profiles = @($roots | ForEach-Object { Get-Item -Path $_ -ErrorAction SilentlyContinue } |
        ForEach-Object { Get-ChildItem -LiteralPath $_.FullName -Directory })
    if (-not $profiles) { Write-Warning "no Firefox profile found for $env:USERNAME" }
    $prefs = [ordered]@{ 'security.osclientcerts.autoload' = $true; 'security.enterprise_roots.enabled' = $true }
    foreach ($p in $profiles) {
        $js = Join-Path $p.FullName 'user.js'
        $text = if (Test-Path $js) { [System.IO.File]::ReadAllText($js) } else { '' }
        # drop only the user_pref(...) call for these prefs (it may say false), keep the rest
        foreach ($k in $prefs.Keys) {
            $call = 'user_pref\(\s*"' + [regex]::Escape($k) + '"\s*,[^)]*\)[ \t]*;?[ \t]*'
            # a line holding only that call goes entirely (keeps re-runs from piling up blank lines);
            # otherwise just the call goes and the rest of the line, and every other line, stays
            $text = [regex]::Replace($text, '(?m)^[ \t]*' + $call + '(\r?\n|\z)', '')
            $text = [regex]::Replace($text, $call, '')
        }
        if ($text.LastIndexOf('/*') -gt $text.LastIndexOf('*/')) {
            Write-Warning "$js has an unterminated /* comment; not editing it. Fix the file and re-run."
            continue
        }
        if ($text -and -not $text.EndsWith("`n")) { $text += "`n" }
        foreach ($k in $prefs.Keys) { $text += "user_pref(`"$k`", true);`n" }
        [System.IO.File]::WriteAllText($js, $text)
        $firefoxFound = $true
        Write-Host "Firefox profile $($p.Name): Windows store enabled (restart Firefox)"
    }
}

if ($haveP12 -and -not $Keep) {
    if ($Firefox -and -not $firefoxFound) {
        Write-Warning "kept ${P12}: -Firefox updated no profile; re-run with -Firefox once Firefox has run"
    } else {
        try { Remove-Item -LiteralPath $P12; Write-Host "deleted $P12" }
        catch { Write-Warning "could not delete $P12 ($($_.Exception.Message)); ask an administrator to delete it" }
    }
}
