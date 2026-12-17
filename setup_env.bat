@echo off
rem Create or update the helao environment, then install the packages of the
rem given station config prefixes. Conda (env helao) is the default; --pixi
rem selects a per-host pixi workspace in .helao-env\. `helao env update` runs this
rem with HELAO_ENV_MODE=update, which takes the backend from the host: pixi
rem when .helao-env\pixi.toml and pixi.lock exist, else conda.
setlocal
set "HA_DIR=%~dp0"
if "%HA_DIR:~-1%"=="\" set "HA_DIR=%HA_DIR:~0,-1%"
if not defined HELAO_ENV_MODE set HELAO_ENV_MODE=setup
set "WS=%HA_DIR%\.helao-env"
set USE_PIXI=0
set "ARGS="
:argloop
if "%~1"=="" goto :argsdone
rem No paren block around the append: a closing paren inside an argument would end it.
rem cmd splits unquoted arguments on , ; = so quote any path that contains them.
if /i "%~1"=="--pixi" goto :flagpixi
set "ARGS=%ARGS% %1"
goto :argnext
:flagpixi
set USE_PIXI=1
:argnext
shift
goto :argloop
:argsdone
set HAVE_WS=0
if exist "%WS%\pixi.toml" if exist "%WS%\pixi.lock" set HAVE_WS=1
if /i not "%HELAO_ENV_MODE%"=="update" goto :setupmode
if "%USE_PIXI%"=="1" (
    echo --pixi is a setup_env option; run setup_env --pixi ^<prefixes^> to move this host to pixi 1>&2
    exit /b 1
)
set USE_PIXI=%HAVE_WS%
goto :dispatch
:setupmode
if "%USE_PIXI%"=="0" if "%HAVE_WS%"=="1" (
    echo this host uses pixi ^(.helao-env^); run setup_env --pixi ^<prefixes^>, or delete .helao-env to return to conda 1>&2
    exit /b 1
)
:dispatch
if "%USE_PIXI%"=="1" goto :pixi

:conda
set "MF_DIR=%USERPROFILE%\miniforge3"
where conda >nul 2>&1
if not ERRORLEVEL 1 goto :haveconda
if exist "%MF_DIR%\condabin\conda.bat" goto :mfpath
echo conda not found; installing miniforge to %MF_DIR% ...
set "MF_EXE=%TEMP%\miniforge_%RANDOM%%RANDOM%.exe"
powershell -ExecutionPolicy ByPass -c "Invoke-WebRequest -UseBasicParsing -OutFile '%MF_EXE%' https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Windows-x86_64.exe" && start /wait "" "%MF_EXE%" /InstallationType=JustMe /RegisterPython=0 /AddToPath=0 /S /D=%MF_DIR%
del /q "%MF_EXE%" 2>nul
if not exist "%MF_DIR%\condabin\conda.bat" (echo ERROR: miniforge install failed; install miniforge, or run setup_env --pixi ^<prefixes^> 1>&2 & exit /b 1)
:mfpath
set "PATH=%MF_DIR%\condabin;%PATH%"
:haveconda
rem --solver=rattler below needs this plugin in base; stock miniforge lacks it.
conda list -n base -f conda-rattler-solver | findstr /b /c:"conda-rattler-solver " >nul
if ERRORLEVEL 1 (
    echo installing conda-rattler-solver into the conda base env ...
    call conda install -n base -c conda-forge -y conda-rattler-solver || exit /b 1
)
conda env list | findstr /r /c:"^helao.*envs\\helao$" >nul
if ERRORLEVEL 1 (
    echo 'helao' conda environment was not found, creating it now...
    call conda env create --solver=rattler -f "%HA_DIR%\helao_dev_win-64.yml" -n helao || exit /b 1
) else if /i "%HELAO_ENV_MODE%"=="update" (
    call conda env update --solver=rattler -n helao -f "%HA_DIR%\helao_dev_win-64.yml" || exit /b 1
)
call conda activate helao
if /I not "%CONDA_DEFAULT_ENV%"=="helao" (
    echo ERROR: expected conda env 'helao', got '%CONDA_DEFAULT_ENV%' 1>&2
    exit /b 1
)
uv pip install --python "%CONDA_PREFIX%\python.exe" -r "%HA_DIR%\requirements.txt"
if ERRORLEVEL 1 exit /b 1
set "PYTHONPATH=%HA_DIR%"
python "%HA_DIR%\helao_env.py" %HELAO_ENV_MODE% --backend conda %ARGS%
if ERRORLEVEL 1 exit /b 1
echo setting PYTHONPATH in 'helao' conda environment vars
call conda env config vars set PYTHONPATH=%HA_DIR%
call conda env config vars set HELAOLAUNCH=%HA_DIR%\helao.bat
call conda deactivate
goto :ok

:pixi
set "PIXI="
for /f "delims=" %%P in ('where pixi 2^>nul') do if not defined PIXI set "PIXI=%%P"
if not defined PIXI if exist "%USERPROFILE%\.pixi\bin\pixi.exe" set "PIXI=%USERPROFILE%\.pixi\bin\pixi.exe"
if defined PIXI goto :havepixi
echo pixi not found; installing it to %USERPROFILE%\.pixi ...
powershell -ExecutionPolicy ByPass -c "irm -useb https://pixi.sh/install.ps1 | iex" || exit /b 1
set "PIXI=%USERPROFILE%\.pixi\bin\pixi.exe"
if not exist "%PIXI%" (echo ERROR: pixi install failed; install pixi from https://pixi.sh and rerun setup_env.bat 1>&2 & exit /b 1)
:havepixi
set CREATED=
if "%HAVE_WS%"=="1" goto :haveenv
if not exist "%WS%" mkdir "%WS%" || exit /b 1
set CREATED=1
copy /y "%HA_DIR%\pixi.lock" "%WS%\" >nul || exit /b 1
copy /y "%HA_DIR%\pixi.toml" "%WS%\" >nul || exit /b 1
:haveenv
rem cmd has no trap: on Ctrl-C answer N to "Terminate batch job" so the cleanup below runs.
"%PIXI%" run --frozen --manifest-path "%WS%\pixi.toml" python "%HA_DIR%\helao_env.py" %HELAO_ENV_MODE% --backend pixi %ARGS%
set RC=%ERRORLEVEL%
if "%RC%"=="0" goto :ok
if defined CREATED (
    del /q "%WS%\pixi.toml" "%WS%\pixi.lock" "%WS%\.seed" 2>nul
    echo setup failed; removed the new .helao-env manifest so helao.bat keeps using the previous environment
)
exit /b %RC%

:ok
set "LBIN=%USERPROFILE%\.local\bin"
if not exist "%LBIN%" mkdir "%LBIN%"
powershell -NoProfile -ExecutionPolicy ByPass -c "$t = [IO.File]::ReadAllText($env:HA_DIR + '\helao\cli\launchers\helao.cmd.in'); [IO.File]::WriteAllText($env:LBIN + '\helao.cmd', $t.Replace('@HELAO_REPO@', $env:HA_DIR.Replace('%%', '%%%%')))"
if errorlevel 1 echo WARNING: could not write "%LBIN%\helao.cmd" 1>&2
powershell -NoProfile -ExecutionPolicy ByPass -c "try { $b = $env:LBIN; $k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true); $p = $k.GetValue('Path', '', 'DoNotExpandEnvironmentNames'); if (($p -split ';') -notcontains $b) { $k.SetValue('Path', (($p.TrimEnd(';'), $b) -join ';').TrimStart(';'), 'ExpandString'); [Environment]::SetEnvironmentVariable('HELAO_PATH_BCAST', $null, 'User'); Write-Output ('added ' + $b + ' to the user PATH; open a new terminal to use helao') }; $k.Close() } catch { exit 1 }"
if errorlevel 1 echo WARNING: could not add "%LBIN%" to the user PATH 1>&2
echo.
echo 'helao' environment %HELAO_ENV_MODE% is complete
