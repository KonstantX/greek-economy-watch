@echo off
REM ---------------------------------------------------------------------
REM  The live board.
REM
REM  Scans once, serves out\ over http://localhost:8421 and opens it.
REM  Leave this window open and leave the tab open: the page re-reads
REM  data.json every two minutes, so when the scheduled task refreshes
REM  the scan the board updates itself. No clicking.
REM
REM  Serving over http is what makes it live - opened straight off disk
REM  the browser blocks the page from re-reading its own data file.
REM ---------------------------------------------------------------------
setlocal
cd /d "%~dp0"

set "PORT=8421"
set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY where py >nul 2>&1 && set "PY=py"
if not defined PY goto :nopython

echo   Scanning...
%PY% gscan.py --since 7d
if errorlevel 1 goto :scanfailed

echo.
echo   Serving the board at http://localhost:%PORT%
echo   Close this window to stop it.
echo.
start "" "http://localhost:%PORT%"

REM --bind 127.0.0.1 keeps this to your own machine. To let colleagues on the
REM office network open it, change it to --bind 0.0.0.0 and give them
REM http://YOUR-MACHINE-NAME:%PORT% - but read the README first.
%PY% -m http.server %PORT% --directory out --bind 127.0.0.1

endlocal
exit /b 0

:nopython
echo.
echo   Python was not found. Install it from https://python.org
echo   (tick "Add Python to PATH"), then run:  pip install requests
echo.
pause
exit /b 1

:scanfailed
echo.
echo   The scan did not finish - see the message above.
echo   If it mentions 'requests', run:  pip install requests
echo.
pause
exit /b 1
