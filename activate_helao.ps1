# Activate the helao environment in the calling PowerShell. Dot-source it:
#     . "$HA_DIR\activate_helao.ps1"
# Uses the pixi workspace <repo>\.helao-env when its pixi.toml and pixi.lock
# exist (opt-in via setup_env --pixi), else the conda env helao (the default).
# Same rule as activate_helao.bat / activate_helao.sh.
if ($MyInvocation.InvocationName -ne '.') {
    Write-Warning "dot-source this script (. $PSCommandPath) or the activation is lost when it returns"
}
$_helaoWs = Join-Path $PSScriptRoot '.helao-env\pixi.toml'
$_helaoLock = Join-Path $PSScriptRoot '.helao-env\pixi.lock'
if ((Test-Path $_helaoWs) -and (Test-Path $_helaoLock)) {
    $_helaoPixi = (Get-Command pixi -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if (-not $_helaoPixi -and (Test-Path "$env:USERPROFILE\.pixi\bin\pixi.exe")) {
        $_helaoPixi = "$env:USERPROFILE\.pixi\bin\pixi.exe"
    }
    if (-not $_helaoPixi) {
        Write-Error "$_helaoWs exists but pixi is not on PATH or in $env:USERPROFILE\.pixi\bin; run setup_env.bat to install it"
        return
    }
    $_helaoHook = & $_helaoPixi shell-hook --frozen --manifest-path $_helaoWs --shell powershell
    if ($LASTEXITCODE -ne 0) { Write-Error "pixi shell-hook failed"; return }
    $_helaoHook | Out-String | Invoke-Expression
    return
}
$_helaoConda = $env:CONDA_EXE
if (-not $_helaoConda) {
    $_helaoConda = (Get-Command conda.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
}
if (-not $_helaoConda -and (Test-Path "$env:USERPROFILE\miniforge3\Scripts\conda.exe")) {
    $_helaoConda = "$env:USERPROFILE\miniforge3\Scripts\conda.exe"
}
if (-not $_helaoConda -or -not (& $_helaoConda env list 2>$null | Select-String -Quiet '[/\\]envs[/\\]helao$')) {
    Write-Error "no helao environment; run setup_env.bat <config prefix> ..."
    return
}
(& $_helaoConda shell.powershell hook) | Out-String | Invoke-Expression
conda activate helao
