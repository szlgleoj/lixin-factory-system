@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo ============================================
echo  Lixin factory system (console fallback)
echo ============================================
echo.

set "PY="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%USERPROFILE%\AppData\Local\Programs\Python\Python312\python.exe" set "PY=%USERPROFILE%\AppData\Local\Programs\Python\Python312\python.exe"
if not defined PY if exist "%ProgramFiles%\Python312\python.exe" set "PY=%ProgramFiles%\Python312\python.exe"
if not defined PY if exist "%ProgramFiles(x86)%\Python312\python.exe" set "PY=%ProgramFiles(x86)%\Python312\python.exe"
if not defined PY (
  where py >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%I in ('py -3.12 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%I"
  )
)
if not defined PY (
  where py >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%I in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%I"
  )
)

if not defined PY goto :nopy
echo %PY%| find /I "\WindowsApps\" >nul
if not errorlevel 1 goto :stub
if not exist "%PY%" goto :nopy
goto :pyok

:stub
echo [ERROR] Found the Microsoft Store Python stub, not a real install.
echo          Install Python 3.12 from https://www.python.org/downloads/
echo          (check "Install launcher" ; you do not need "Add to PATH").
pause
exit /b 1

:nopy
echo [ERROR] Python 3.12 not found.
echo          Expected:
echo          %LOCALAPPDATA%\Programs\Python\Python312\python.exe
echo          Install Python 3.12 from https://www.python.org/downloads/
pause
exit /b 1

:pyok

echo Using: %PY%
"%PY%" --version
if errorlevel 1 goto :nopy

if exist venv if not exist venv\Scripts\python.exe (
  echo Removing broken venv...
  rmdir /s /q venv
)

if not exist venv\Scripts\python.exe (
  echo First run: creating environment and installing packages, please wait...
  "%PY%" -m venv venv
  if errorlevel 1 (
    echo [ERROR] Failed to create venv.
    pause
    exit /b 1
  )
  venv\Scripts\python.exe -m pip install -U pip -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
  venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
  if errorlevel 1 (
    echo [ERROR] Package install failed. Take a photo of this window.
    pause
    exit /b 1
  )
)

echo Starting Lixin factory system at http://localhost:5000
echo Keep this window open while you use the system. Close it to stop the server.
echo Prefer the desktop icon after running install.bat (no black window).
start "" cmd /c "timeout /t 4 /nobreak >nul && start http://localhost:5000"
venv\Scripts\python.exe app.py
echo.
echo Server stopped.
pause
