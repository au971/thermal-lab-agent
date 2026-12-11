@echo off
setlocal
rem Lab OS dev launcher (Windows): backend, agent, frontend and the power watchdog.
cd /d "%~dp0..\.."
set "ROOT=%CD%"

echo Lab OS - one-click launcher (Windows, 4 processes)
echo   Backend : http://localhost:8000
echo   Agent   : http://localhost:3000
echo   Frontend: http://localhost:5173
echo.

start "Lab OS Backend (8000)"  cmd /k "cd /d %ROOT%\lab_os && .venv\Scripts\python.exe main.py"
start "Lab OS Watchdog"         cmd /k "cd /d %ROOT%\lab_os && .venv\Scripts\python.exe power_watchdog.py"
start "Lab OS Agent (3000)"    cmd /k "cd /d %ROOT%\lab_agent && npm start"
start "Lab OS Frontend (5173)" cmd /k "cd /d %ROOT%\lab_frontend && npm run dev"

echo All four processes launched in separate windows.
echo Close each window to stop the corresponding process.
pause
