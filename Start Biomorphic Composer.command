#!/bin/bash
# Double-click to open Biomorphic Composer (macOS; on Linux run it from a terminal or file manager).
# The first run sets the app up in this folder (a few minutes, needs the internet) and puts an icon on the
# Desktop. After that the icon is all you need; this file keeps working too.

cd "$(dirname "$0")" || exit 1
HERE="$(pwd)"
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin"

stop() {   # say why, and keep the window open long enough to read it
  echo
  echo "$1"
  if [ -t 0 ]; then read -r -p "Press Return to close. " _; fi
  exit 1
}

if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
  PY=""
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$c"; break
    fi
  done
  if [ -z "$PY" ]; then
    [ "$(uname)" = "Darwin" ] && open "https://www.python.org/downloads/"
    stop "Biomorphic Composer needs Python 3.11 or newer, which is not on this computer.
Install it from https://www.python.org/downloads/ and open this file again."
  fi
  echo "Setting up Biomorphic Composer (first run only)..."
  rm -rf .venv
  "$PY" -m venv .venv || stop "Could not create the app's Python environment in $HERE/.venv"
fi

# install (or update after the project's requirements changed)
if [ ! .venv/.installed -nt pyproject.toml ] || ! .venv/bin/python -c 'import biomorphic' 2>/dev/null; then
  echo "Installing what the app needs. This takes a few minutes the first time..."
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -e . \
    || stop "The installation failed. Check the internet connection and open this file again."
  touch .venv/.installed
fi

if [ ! -e .venv/.icon ]; then
  if .venv/bin/python -m biomorphic install-icon --home "$HERE"; then
    touch .venv/.icon
    echo "From now on, open the app from that icon."
  else
    echo "(The Desktop icon could not be made; this file still opens the app.)"
  fi
fi

.venv/bin/python -m biomorphic start --home "$HERE" || stop "Biomorphic Composer could not start. See $HERE/work/server.log"
echo "You can close this window. To stop the app, use Quit on its home screen."
