@echo off
REM ---------------------------------------------------------------------
REM  One scan. Rewrites out\data.json and out\index.html.
REM  This is what the scheduled task runs; you can also double-click it.
REM ---------------------------------------------------------------------
setlocal
cd /d "%~dp0"

set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY where py >nul 2>&1 && set "PY=py"
if not defined PY goto :nopython

%PY% gscan.py --since 7d
if errorlevel 1 goto :scanfailed

if "%~1"=="open" start "" "%~dp0out\index.html"
endlocal
exit /b 0

:nopython
echo.
echo   Python was not found on this machine.
echo   Install it from https://python.org and tick "Add Python to PATH",
echo   then run:  pip install requests
echo.
pause
exit /b 1

:scanfailed
echo.
echo   The scan did not finish. The message above says why.
echo   Most common cause: the 'requests' package is missing.
echo   Fix with:  pip install requests
echo.
pause
exit /b 1
