@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo This resets the admin password to admin123 and clears login locks.
echo You must set a new password at the next login.
set /p OK=Type YES to continue: 
if /I not "%OK%"=="YES" (
  echo Cancelled.
  pause
  exit /b 1
)
if not exist venv\Scripts\python.exe (
  echo [ERROR] venv not found. Run install.bat first.
  pause
  exit /b 1
)
venv\Scripts\python.exe reset_admin.py
pause
