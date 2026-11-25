@echo off
setlocal
cd /d "%~dp0"
title ManGO Sync - install
echo.
echo  Installing ManGO Sync in %CD%
echo.

set "PY="
for %%V in (3.13 3.12 3.11 3.14 3.10) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo  Python 3.10 or newer was not found on this PC.
    echo.
    choice /c YN /m "  Install Python 3.12 for this Windows user now"
    if errorlevel 2 goto :nopython
    winget install --id Python.Python.3.12 -e --scope user --accept-source-agreements --accept-package-agreements
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        set "PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
    ) else goto :nopython
)

if not exist ".venv\Scripts\python.exe" (
    echo  Preparing ...
    %PY% -m venv .venv || goto :failed
)
echo  Downloading what the app needs (a few minutes the first time) ...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -e . || goto :failed

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s = (New-Object -ComObject WScript.Shell).CreateShortcut([IO.Path]::Combine([Environment]::GetFolderPath('Desktop'), 'ManGO Sync.lnk'));" ^
  "$s.TargetPath = '%CD%\.venv\Scripts\pythonw.exe'; $s.Arguments = '-m mango_sync';" ^
  "$s.WorkingDirectory = '%CD%'; $s.Save()"

echo.
echo  Done. There is now a "ManGO Sync" shortcut on your desktop.
start "" ".venv\Scripts\pythonw.exe" -m mango_sync
timeout /t 5 >nul
exit /b 0

:nopython
echo.
echo  Install Python from https://www.python.org/downloads/ and run Install.bat again.
pause
exit /b 1

:failed
echo.
echo  The installation did not finish. Check the internet connection and the
echo  message above, then run Install.bat again.
pause
exit /b 1
