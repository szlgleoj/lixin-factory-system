@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo Stopping Lixin factory system...

if exist venv\Scripts\python.exe (
  venv\Scripts\python.exe launcher.pyw --stop
  if errorlevel 1 (
    echo [ERROR] Failed to stop the server. See data\app.log
    pause
    exit /b 1
  )
  echo Server stopped.
  pause
  exit /b 0
)

echo [ERROR] venv not found. Run install.bat first.
echo If a leftover process is still using port 5000, close it in Task Manager.
pause
exit /b 1
