@echo off
rem Double-click to open Biomorphic Composer on Windows.
rem The first run sets the app up in this folder (a few minutes, needs the internet) and puts an icon on the
rem Desktop. After that the icon is all you need; this file keeps working too.
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :install

set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Biomorphic Composer needs Python 3.11 or newer, which is not on this computer.
  echo Install it from https://www.python.org/downloads/ and open this file again.
  start "" "https://www.python.org/downloads/"
  pause
  exit /b 1
)
echo Setting up Biomorphic Composer (first run only)...
%PY% -m venv .venv
if errorlevel 1 (
  echo Could not create the app's Python environment in "%cd%\.venv"
  pause
  exit /b 1
)

:install
if exist ".venv\.installed" (
  ".venv\Scripts\python.exe" -c "import biomorphic, pillow_heif" >nul 2>nul && goto :icon
)
echo Installing what the app needs. This takes a few minutes the first time...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -e .
if errorlevel 1 (
  echo The installation failed. Check the internet connection and open this file again.
  pause
  exit /b 1
)
echo installed> ".venv\.installed"

:icon
if exist ".venv\.icon" goto :start
".venv\Scripts\python.exe" -m biomorphic install-icon --home "%cd%"
if errorlevel 1 (
  echo (The Desktop icon could not be made; this file still opens the app.^)
) else (
  echo icon> ".venv\.icon"
  echo From now on, open the app from that icon.
)

:start
".venv\Scripts\python.exe" -m biomorphic start --home "%cd%"
if errorlevel 1 (
  echo Biomorphic Composer could not start. See "%cd%\work\server.log"
  pause
  exit /b 1
)
