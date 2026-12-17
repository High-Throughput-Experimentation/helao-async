@echo off
rem Front door of the helao command: activate the env, run helao.cli.
rem cmd reads a running .bat by byte offset, and `helao update` may rewrite
rem this file: everything after Python starts sits on the single "python" line.
setlocal
set "HA_DIR=%~dp0"
if "%HA_DIR:~-1%"=="\" set "HA_DIR=%HA_DIR:~0,-1%"
call "%HA_DIR%\activate_helao.bat" || exit /b 1
set "HA_PP=%PYTHONPATH%"
set "PYTHONPATH=%HA_DIR%"
if defined HA_PP set "PYTHONPATH=%HA_DIR%;%HA_PP%"
set "HELAO_ENVUPD="
set "HELAO_FWD="
if /i not "%~1"=="env" goto :run
if /i not "%~2"=="update" goto :run
set "HELAO_ENVUPD=1"
shift
shift
:fwd
if "%~1"=="" goto :run
if /i not "%~1"=="--force" set HELAO_FWD=%HELAO_FWD% %1
shift
goto :fwd
:run
python -P -m helao.cli %* & (if errorlevel 100 if not errorlevel 101 if defined HELAO_ENVUPD (set "HELAO_ENV_MODE=update" & call "%HA_DIR%\setup_env.bat" %HELAO_FWD%)) & goto :eof
