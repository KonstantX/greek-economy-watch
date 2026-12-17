@echo off
REM  Removes the scheduled task. Leaves every file and the data alone.
setlocal
schtasks /delete /tn "GreekEconomyWatch" /f
if errorlevel 1 (
  echo.
  echo   No such task, or it could not be removed.
  echo   If access was denied, run this as administrator.
  echo.
) else (
  echo.
  echo   Removed. The board will no longer refresh on its own;
  echo   refresh.cmd still works when you want to scan by hand.
  echo.
)
pause
endlocal
