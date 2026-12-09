@echo off
setlocal
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem  DrClient.exe requires administrator rights, so re-launch as admin.
rem  (Chinese messages are printed by drcom.py, not by this file.)
rem ---------------------------------------------------------------
net session >nul 2>&1
if errorlevel 1 (
    echo [*] Requesting administrator privileges... click YES in the UAC prompt.
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)

title JXUST Dr.COM Auto Login (watchdog)

where python >nul 2>&1
if errorlevel 1 (
    echo [!] python.exe not found in PATH. Install Python 3 or add it to PATH.
    pause
    exit /b 1
)

cls
echo ============================================================
echo   JXUST Dr.COM auto-login  ^|  watchdog mode
echo   - checks the link every 20 seconds
echo   - restarts the Dr.COM client when the link drops
echo   - close this window to stop
echo ============================================================
echo.

python "%~dp0drcom.py" watch

echo.
echo Watchdog exited. Press any key to close.
pause >nul