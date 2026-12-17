@echo off
set TERMGUI=%windir%\System32\cmd.exe
set SLEEPCMD=%windir%\System32\timeout.exe
call "%~dp0..\..\..\..\activate_helao.bat"
start %TERMGUI% /k ("%HELAOLAUNCH%" "launch" "demo0" "actionvis")
%SLEEPCMD% /t 35 /nobreak
python multi_orch_demo_helper.py demo0 50
%SLEEPCMD% /t 30 /nobreak
start %TERMGUI% /k ("%HELAOLAUNCH%" "launch" "demo0" "gpvis")
%SLEEPCMD% /t 30 /nobreak
start %TERMGUI% /k ("%HELAOLAUNCH%" "launch" "demo1")
%SLEEPCMD% /t 30 /nobreak
python multi_orch_demo_helper.py demo1 5
%SLEEPCMD% /t 300 /nobreak
python multi_orch_demo_helper.py demo1 30