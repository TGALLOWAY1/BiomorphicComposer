"""`biomorphic start` and `biomorphic install-icon`: open the app like an application, not like a script.

`start` makes sure one server with the home screen is running for a home directory and opens the browser on
it. The server runs as a detached background process (its output goes to `<home>/work/server.log`), so the
thing that was double-clicked can exit at once; clicking it again finds the running server and only opens the
browser. The home screen's Quit button stops the server.

`install-icon` puts an icon that runs `start` on the desktop: an application bundle on macOS, a shortcut on
Windows, a .desktop entry on Linux. The icon is drawn from `server/static/icon-512.png`.
"""
from __future__ import annotations

import json
import os
import plistlib
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from biomorphic.server.studio import APP_ID

APP_NAME = "Biomorphic Composer"
DEFAULT_PORT = 8765
PORT_TRIES = 10
START_TIMEOUT_S = 60.0
ICON_PNG = Path(__file__).resolve().parent / "server" / "static" / "icon-512.png"


# ----------------------------------------------------------------------------- finding / starting the server
def probe(port: int, timeout: float = 0.6) -> dict | None:
    """The `/api/home` answer of a Biomorphic Composer home screen on this port, or None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/home", timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return body if isinstance(body, dict) and body.get("app") == APP_ID else None


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name != "nt":      # as the server binds: a port just released by Quit counts as free
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def find_port(home: Path, first: int = DEFAULT_PORT) -> tuple[int, bool]:
    """(port, already_running): the port our server for `home` answers on, else the first free port from `first`."""
    home = home.resolve()
    free = None
    for port in range(first, first + PORT_TRIES):
        found = probe(port)
        if found is not None and Path(found.get("home", "")) == home:
            return port, True
        if free is None and found is None and port_is_free(port):
            free = port
    if free is None:
        raise SystemExit(f"no free port between {first} and {first + PORT_TRIES - 1}")
    return free, False


def _background_command(home: Path, port: int, lan: bool) -> list[str]:
    exe = Path(sys.executable)
    if os.name == "nt" and exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
        exe = exe.parent / "pythonw.exe"      # no console window
    cmd = [str(exe), "-m", "biomorphic", "start", "--foreground", "--no-browser", "--home", str(home),
           "--port", str(port)]
    return cmd + (["--lan"] if lan else [])


def spawn_background(home: Path, port: int, lan: bool) -> Path:
    """Start the server detached from this process. Returns the log file it writes to."""
    log_path = home / "work" / "server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                               | subprocess.CREATE_NO_WINDOW)
    else:
        kw["start_new_session"] = True
    with open(log_path, "ab") as log_file:
        subprocess.Popen(_background_command(home, port, lan), stdin=subprocess.DEVNULL, stdout=log_file,
                         stderr=subprocess.STDOUT, cwd=str(home), close_fds=True, **kw)
    return log_path


def run_foreground(home: Path, port: int, lan: bool) -> None:
    """Serve the home screen in this process until Quit (or Ctrl-C)."""
    import logging

    from biomorphic.server.app import make_studio_server
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = make_studio_server(home, "0.0.0.0" if lan else "127.0.0.1", port)
    print(f"{APP_NAME}: http://127.0.0.1:{port}/home\n  home: {home}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def start(home: Path | str, *, port: int = DEFAULT_PORT, lan: bool = False, browser: bool = True,
          foreground: bool = False) -> int:
    home = Path(home).resolve()
    home.mkdir(parents=True, exist_ok=True)
    if foreground:
        if browser:
            import threading
            threading.Timer(1.0, webbrowser.open, args=(f"http://127.0.0.1:{port}/home",)).start()
        run_foreground(home, port, lan)
        return 0
    port, running = find_port(home, port)
    url = f"http://127.0.0.1:{port}/home"
    if not running:
        log_path = spawn_background(home, port, lan)
        deadline = time.monotonic() + START_TIMEOUT_S
        while probe(port) is None:
            if time.monotonic() > deadline:
                print(f"{APP_NAME} did not start within {START_TIMEOUT_S:.0f} s. See {log_path}", file=sys.stderr)
                return 1
            time.sleep(0.25)
    print(f"{APP_NAME} is {'already ' if running else ''}running at {url}")
    if browser:
        webbrowser.open(url)
    return 0


# ----------------------------------------------------------------------------- the desktop icon
def desktop_dir() -> Path:
    """The user's Desktop folder (wherever the system keeps it), falling back to the home folder."""
    if os.name == "nt":
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                                 capture_output=True, text=True, timeout=20).stdout.strip()
            if out and Path(out).is_dir():
                return Path(out)
        except (OSError, subprocess.SubprocessError):
            pass
    elif sys.platform != "darwin":
        try:
            out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5).stdout.strip()
            if out and Path(out).is_dir() and Path(out) != Path.home():
                return Path(out)
        except (OSError, subprocess.SubprocessError):
            pass
    d = Path.home() / "Desktop"
    return d if d.is_dir() else Path.home()


def _start_args(home: Path, lan: bool) -> list[str]:
    return ["-m", "biomorphic", "start", "--home", str(home)] + (["--lan"] if lan else [])


def write_mac_app(dest_dir: Path, home: Path, lan: bool = False, python: str | None = None) -> Path:
    """`<dest_dir>/Biomorphic Composer.app`: a bundle whose executable is a two-line script running `start`."""
    from PIL import Image
    app = dest_dir / f"{APP_NAME}.app"
    macos, res = app / "Contents" / "MacOS", app / "Contents" / "Resources"
    macos.mkdir(parents=True, exist_ok=True)
    res.mkdir(parents=True, exist_ok=True)
    exe = macos / "launcher"
    cmd = " ".join(shlex.quote(a) for a in [python or sys.executable, *_start_args(home, lan)])
    exe.write_text(f"#!/bin/bash\nexec {cmd}\n")
    exe.chmod(0o755)
    Image.open(ICON_PNG).convert("RGBA").save(res / "icon.icns", format="ICNS")
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleName": APP_NAME, "CFBundleDisplayName": APP_NAME,
                       "CFBundleIdentifier": "local.biomorphic-composer", "CFBundleVersion": "1",
                       "CFBundleShortVersionString": "1", "CFBundlePackageType": "APPL",
                       "CFBundleExecutable": "launcher", "CFBundleIconFile": "icon",
                       "NSHighResolutionCapable": True}, f)
    return app


def write_linux_entry(dest_dirs: list[Path], home: Path, lan: bool = False, python: str | None = None) -> list[Path]:
    """A .desktop entry in each of `dest_dirs` (the applications menu and the Desktop)."""
    icon = home / "work" / "icon.png"
    icon.parent.mkdir(parents=True, exist_ok=True)
    icon.write_bytes(ICON_PNG.read_bytes())
    def q(arg: str) -> str:      # the Desktop Entry spec quotes with double quotes, not the shell's single ones
        if arg and all(c.isalnum() or c in "-_./=:" for c in arg):
            return arg
        for c in ("\\", '"', "`", "$"):
            arg = arg.replace(c, "\\" + c)
        return '"' + arg.replace("%", "%%") + '"'

    cmd = " ".join(q(a) for a in [python or sys.executable, *_start_args(home, lan)])
    text = ("[Desktop Entry]\nType=Application\nVersion=1.0\n"
            f"Name={APP_NAME}\nComment=Turn a drawing into a library of mirror-paired parts\n"
            f"Exec={cmd}\nIcon={icon}\nTerminal=false\nCategories=Graphics;\n")
    out = []
    for d in dest_dirs:
        d.mkdir(parents=True, exist_ok=True)
        entry = d / "biomorphic-composer.desktop"
        entry.write_text(text)
        entry.chmod(0o755)
        out.append(entry)
    return out


def write_windows_shortcut(dest_dir: Path, home: Path, lan: bool = False, python: str | None = None) -> Path:
    """`<dest_dir>/Biomorphic Composer.lnk`, made by PowerShell (Windows has no shortcut writer of its own in Python)."""
    from PIL import Image
    icon = home / "work" / "icon.ico"
    icon.parent.mkdir(parents=True, exist_ok=True)
    Image.open(ICON_PNG).convert("RGBA").save(icon, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (256, 256)])
    exe = Path(python or sys.executable)
    if (exe.parent / "pythonw.exe").exists():
        exe = exe.parent / "pythonw.exe"
    link = dest_dir / f"{APP_NAME}.lnk"
    args = subprocess.list2cmdline(_start_args(home, lan))

    def q(v: object) -> str:
        return "'" + str(v).replace("'", "''") + "'"

    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({q(link)}); "
              f"$s.TargetPath = {q(exe)}; $s.Arguments = {q(args)}; $s.WorkingDirectory = {q(home)}; "
              f"$s.IconLocation = {q(icon)}; $s.Description = {q(APP_NAME)}; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, timeout=60)
    return link


def install_icon(home: Path | str, *, lan: bool = False, dest: Path | str | None = None) -> list[Path]:
    """Put the start icon on the desktop (or in `dest`) for this operating system. Returns what was written."""
    home = Path(home).resolve()
    where = Path(dest).expanduser().resolve() if dest else desktop_dir()
    where.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        return [write_mac_app(where, home, lan)]
    if os.name == "nt":
        return [write_windows_shortcut(where, home, lan)]
    if dest:
        dirs = [where]
    else:   # the applications menu always; the Desktop too when there is one
        dirs = [Path.home() / ".local" / "share" / "applications"] + ([where] if where != Path.home() else [])
    return write_linux_entry(dirs, home, lan)
