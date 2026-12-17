@echo off
REM ---------------------------------------------------------------------
REM  Registers a Windows scheduled task that rescans every 30 minutes.
REM  This is the piece that makes the board update on its own.
REM
REM  It runs pythonw.exe, which has no console, so nothing flashes on
REM  screen while you work. Run uninstall-task.cmd to remove it.
REM ---------------------------------------------------------------------
setlocal
cd /d "%~dp0"

set "TASKNAME=GreekEconomyWatch"
set "EVERY=30"

set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY where py >nul 2>&1 && set "PY=py"
if not defined PY goto :nopython

REM Find pythonw.exe next to whichever interpreter we resolved
set "PYW="
for /f "delims=" %%i in ('%PY% -c "import sys,os;p=os.path.join(os.path.dirname(sys.executable),'pythonw.exe');print(p if os.path.exists(p) else sys.executable)" 2^>nul') do set "PYW=%%i"
if not defined PYW goto :nopython

echo.
echo   Interpreter : %PYW%
echo   Script      : %~dp0gscan.py
echo   Frequency   : every %EVERY% minutes
echo.

schtasks /create /tn "%TASKNAME%" /tr "\"%PYW%\" \"%~dp0gscan.py\" --quiet" /sc minute /mo %EVERY% /f
if errorlevel 1 goto :failed

echo.
echo   Done. "%TASKNAME%" now rescans every %EVERY% minutes.
echo.
echo   Next: run watch.cmd and leave the tab open. The board will keep
echo   itself current for as long as this machine is awake.
echo.
echo   To check on it:  schtasks /query /tn "%TASKNAME%"
echo   To run it now :  schtasks /run   /tn "%TASKNAME%"
echo   To remove it  :  uninstall-task.cmd
echo.
pause
endlocal
exit /b 0

:nopython
echo.
echo   Python was not found. Install it, run "pip install requests",
echo   then try again.
echo.
pause
exit /b 1

:failed
echo.
echo   Could not register the task. If the message above mentions access
echo   being denied, right-click this file and choose "Run as administrator".
echo.
pause
exit /b 1
