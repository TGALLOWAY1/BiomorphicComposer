"""The home screen (`biomorphic start`): the studio's routes over real HTTP, the launcher and the desktop icon.

The pipeline is replaced by one that writes the synthetic session, so these stay fast; one test at the end
puts a real HEIC photo through the real pipeline's loader.
"""
from __future__ import annotations

import json
import plistlib
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from biomorphic import launcher
from biomorphic.server.app import MAX_BODY_BYTES, make_server, make_studio_server
from biomorphic.server.studio import Studio, StudioError, describe_failure, safe_stem
from biomorphic.testing import synthetic_session

PNG = b"\x89PNG\r\n\x1a\n" + b"not really a picture"


def fake_pipeline(photo: Path, out: Path) -> Path:
    if b"blank" in Path(photo).read_bytes():
        raise ValueError("empty mask: no figure found")
    return synthetic_session(out)


def _run(srv):
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return thread


@pytest.fixture
def studio_server(tmp_path: Path):
    srv = make_studio_server(tmp_path / "home", "127.0.0.1", 0, quiet=True, pipeline=fake_pipeline)
    thread = _run(srv)
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def call(srv, path: str, *, data: bytes | None = None, method: str | None = None, headers: dict | None = None):
    """(status, parsed JSON or raw bytes, final url); never raises on an HTTP error status."""
    req = urllib.request.Request(srv.url.rstrip("/") + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            status, body, url, ctype = r.status, r.read(), r.url, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        status, body, url, ctype = e.code, e.read(), e.url, e.headers.get("Content-Type", "")
    return status, (json.loads(body) if ctype.startswith("application/json") else body), url


def wait_for_job(srv, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        job = call(srv, f"/api/home/jobs/{job_id}")[1]["job"]
        if job["status"] in ("done", "failed") or time.monotonic() > deadline:
            return job
        time.sleep(0.05)


def add(srv, name: str, data: bytes = PNG) -> dict:
    status, body, _ = call(srv, f"/api/home/photos?name={name}", data=data)
    assert status == 200, body
    return wait_for_job(srv, body["job"]["id"])


# ----------------------------------------------------------------------------- routes
def test_no_drawing_open_sends_the_page_home_and_refuses_review_calls(studio_server):
    status, body, url = call(studio_server, "/")
    assert status == 200 and url.endswith("/home") and b"Add a drawing" in body
    status, body, _ = call(studio_server, "/api/session")
    assert status == 409 and "home screen" in body["error"]
    assert call(studio_server, "/static/icon.svg")[0] == 200          # the page's own files need no drawing


def test_home_lists_nothing_at_first(studio_server):
    status, home, _ = call(studio_server, "/api/home")
    assert status == 200 and home["app"] == "biomorphic-composer"
    assert home["sessions"] == [] and home["jobs"] == [] and home["lan_url"] is None
    assert home["library"] == {"n_tiles": 0, "n_sources": 0}
    assert Path(home["home"]) == studio_server.studio.home


def test_adding_a_photo_makes_a_session_that_can_be_opened(studio_server):
    job = add(studio_server, "My%20Drawing%201.png")
    assert job["status"] == "done" and job["session"] == "My_Drawing_1"
    studio = studio_server.studio
    assert (studio.photos_dir / "My_Drawing_1.png").read_bytes() == PNG
    assert (studio.work_dir / "My_Drawing_1" / "session.json").is_file()
    assert not [p for p in studio.work_dir.iterdir() if p.name.startswith(".building")]

    home = call(studio_server, "/api/home")[1]
    (card,) = home["sessions"]
    assert card["name"] == "My_Drawing_1" and card["n_fragments"] == 5 and card["current"] is False
    assert card["n_tiles"] == 0 and card["low_symmetry"] is False
    status, png, _ = call(studio_server, card["thumb_url"])
    assert status == 200 and png[:8] == b"\x89PNG\r\n\x1a\n"

    status, opened, _ = call(studio_server, "/api/home/open", data=json.dumps({"session": "My_Drawing_1"}).encode())
    assert status == 200 and opened == {"session": "My_Drawing_1", "url": "/"}
    status, session, _ = call(studio_server, "/api/session")
    assert status == 200 and session["studio"] is True and session["n_leaves"] == 5
    assert Path(session["library_dir"]) == studio.library_dir
    assert call(studio_server, "/api/home")[1]["sessions"][0]["current"] is True
    assert b"hdr-home" in call(studio_server, "/")[1]


def test_saved_tiles_are_counted_on_the_card(studio_server):
    add(studio_server, "a.png")
    call(studio_server, "/api/home/open", data=json.dumps({"session": "a"}).encode())
    status, saved, _ = call(studio_server, "/api/save", data=json.dumps({"level": 0, "region_ids": [1, 3]}).encode())
    assert status == 200 and len(saved["tiles"]) == 2                  # a part and its mirror twin
    home = call(studio_server, "/api/home")[1]
    assert home["sessions"][0]["n_tiles"] == 2 and home["library"]["n_tiles"] == 2


def test_a_review_tab_on_another_drawing_cannot_write(studio_server):
    add(studio_server, "a.png", PNG + b"a")
    add(studio_server, "b.png", PNG + b"b")
    meta_path = studio_server.studio.work_dir / "b" / "session.json"      # two synthetic sessions share an id
    meta_path.write_text(json.dumps({**json.loads(meta_path.read_text()), "session_id": "bbbbbbbb"}))
    opened = {}
    for name in ("a", "b"):
        call(studio_server, "/api/home/open", data=json.dumps({"session": name}).encode())
        opened[name] = call(studio_server, "/api/session")[1]["meta"]["session_id"]
    body = json.dumps({"level": 0, "region_ids": [1, 3]}).encode()
    status, answer, _ = call(studio_server, "/api/save", data=body, headers={"X-Session": opened["a"]})
    assert status == 409 and answer["stale"] is True
    assert call(studio_server, "/api/library")[1]["tiles"] == []
    assert call(studio_server, "/api/save", data=body, headers={"X-Session": opened["b"]})[0] == 200


def test_two_photos_with_one_name_get_two_sessions_and_a_repeat_opens_the_first(studio_server):
    first = add(studio_server, "IMG_0001.jpg", PNG + b"1")
    second = add(studio_server, "IMG_0001.jpg", PNG + b"2")
    assert (first["session"], second["session"]) == ("IMG_0001", "IMG_0001-2")
    assert len(call(studio_server, "/api/home")[1]["sessions"]) == 2


def test_a_photo_already_added_is_not_processed_again(tmp_path: Path):
    runs = []

    def pipeline(photo: Path, out: Path) -> Path:
        runs.append(photo.name)
        d = synthetic_session(out)
        meta = json.loads((d / "session.json").read_text())
        import hashlib
        meta["source"]["sha256"] = hashlib.sha256(Path(photo).read_bytes()).hexdigest()
        (d / "session.json").write_text(json.dumps(meta))
        return d

    srv = make_studio_server(tmp_path / "home", "127.0.0.1", 0, quiet=True, pipeline=pipeline)
    thread = _run(srv)
    try:
        assert add(srv, "a.png")["session"] == "a"
        again = add(srv, "renamed.png")
        assert again["status"] == "done" and again["session"] == "a" and again["note"] == "already added"
        assert runs == ["a.png"]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_a_photo_that_fails_reports_why_and_leaves_nothing_behind(studio_server):
    job = add(studio_server, "page.jpg", b"blank paper")
    assert job["status"] == "failed" and "No drawing was found" in job["error"]
    studio = studio_server.studio
    assert list(studio.photos_dir.iterdir()) == []
    assert [p.name for p in studio.work_dir.iterdir()] == []
    assert call(studio_server, "/api/home")[1]["sessions"] == []


def test_bad_requests(studio_server):
    assert call(studio_server, "/api/home/photos?name=a.png", data=b"", method="POST")[0] == 400
    assert call(studio_server, "/api/home/open", data=json.dumps({"session": "../etc"}).encode())[0] == 404
    assert call(studio_server, "/api/home/open", data=json.dumps({"session": "nope"}).encode())[0] == 404
    assert call(studio_server, "/api/home/jobs/abc123")[0] == 404
    assert call(studio_server, "/api/home/sessions/nope/thumb.png")[0] == 404
    # a page of another website may not add photos or stop the app
    other = {"Origin": "http://evil.example"}
    assert call(studio_server, "/api/home/photos?name=a.png", data=PNG, headers=other)[0] == 403
    assert call(studio_server, "/api/home/quit", data=b"", method="POST", headers=other)[0] == 403
    assert call(studio_server, "/api/home")[1]["sessions"] == []


def test_a_body_larger_than_the_limit_is_refused_unread(studio_server):
    import http.client
    host, port = studio_server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.putrequest("POST", "/api/home/photos?name=huge.jpg")
    conn.putheader("Content-Length", str(MAX_BODY_BYTES + 1))
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 413
    conn.close()


def test_quit_stops_the_server(tmp_path: Path):
    srv = make_studio_server(tmp_path / "home", "127.0.0.1", 0, quiet=True, pipeline=fake_pipeline)
    thread = _run(srv)
    assert call(srv, "/api/home/quit", data=b"", method="POST")[1] == {"ok": True}
    thread.join(timeout=5)
    assert not thread.is_alive()
    srv.server_close()


def test_plain_serve_has_no_home_screen(synthetic_dir: Path, tmp_path: Path):
    srv = make_server(synthetic_dir, tmp_path / "library", "127.0.0.1", 0, quiet=True)
    thread = _run(srv)
    try:
        assert call(srv, "/home")[0] == 404
        assert call(srv, "/api/home")[0] == 404
        assert call(srv, "/api/session")[1]["studio"] is False
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


# ----------------------------------------------------------------------------- studio helpers
def test_safe_stem():
    assert safe_stem("IMG_2295.jpeg") == "IMG_2295"
    assert safe_stem("../../etc/passwd") == "passwd"
    assert safe_stem("C:\\Users\\me\\my drawing (2).HEIC") == "my_drawing_2"
    assert safe_stem("...") == "drawing" and safe_stem("") == "drawing"


def test_describe_failure_names_the_cause():
    from PIL import UnidentifiedImageError
    assert "not a photo" in describe_failure(UnidentifiedImageError("cannot identify image file"))
    assert "No drawing was found" in describe_failure(ValueError("empty mask: no figure found"))
    assert "KeyError" in describe_failure(KeyError("x"))


def test_session_names_cannot_leave_the_work_folder(tmp_path: Path):
    studio = Studio(tmp_path, pipeline=fake_pipeline)
    for name in ("", ".", "..", ".building-1", "a/b", "a\\b"):
        with pytest.raises(StudioError):
            studio.session_dir(name)


# ----------------------------------------------------------------------------- launcher
def test_find_port_recognises_a_running_app_for_the_same_home_only(studio_server, tmp_path: Path):
    port = studio_server.server_address[1]
    assert launcher.probe(port)["app"] == "biomorphic-composer"
    assert launcher.find_port(studio_server.studio.home, port) == (port, True)
    other_port, running = launcher.find_port(tmp_path / "another-home", port)
    assert running is False and other_port != port


def test_probe_ignores_a_server_without_a_home_screen(synthetic_dir: Path, tmp_path: Path):
    srv = make_server(synthetic_dir, tmp_path / "library", "127.0.0.1", 0, quiet=True)
    thread = _run(srv)
    try:
        assert launcher.probe(srv.server_address[1]) is None
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_start_runs_the_app_in_the_background_and_a_second_start_reuses_it(tmp_path: Path, capsys):
    home = tmp_path / "home"
    port, _ = launcher.find_port(home, 18765)
    try:
        assert launcher.start(home, port=port, browser=False) == 0
        assert "is running" in capsys.readouterr().out
        assert Path(launcher.probe(port)["home"]) == home.resolve()
        assert launcher.start(home, port=port, browser=False) == 0
        assert "already running" in capsys.readouterr().out
    finally:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/home/quit", data=b"", method="POST")
        urllib.request.urlopen(req, timeout=5).read()
    deadline = time.monotonic() + 10
    while launcher.probe(port) is not None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert launcher.probe(port) is None
    assert (home / "work" / "server.log").is_file()


def test_mac_app_bundle(tmp_path: Path):
    home = tmp_path / "my project"
    app = launcher.write_mac_app(tmp_path / "Desktop", home, python="/opt/py thon/bin/python")
    assert app.name == "Biomorphic Composer.app"
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    exe = app / "Contents" / "MacOS" / info["CFBundleExecutable"]
    assert exe.stat().st_mode & 0o111
    assert exe.read_text() == f"#!/bin/bash\nexec '/opt/py thon/bin/python' -m biomorphic start --home '{home}'\n"
    icns = app / "Contents" / "Resources" / (info["CFBundleIconFile"] + ".icns")
    assert icns.read_bytes()[:4] == b"icns"


def test_linux_desktop_entry_quotes_paths_with_spaces(tmp_path: Path):
    home = tmp_path / "my project"
    (entry,) = launcher.write_linux_entry([tmp_path / "apps"], home, lan=True, python="/usr/bin/python3")
    text = entry.read_text()
    assert f'Exec=/usr/bin/python3 -m biomorphic start --home "{home}" --lan\n' in text
    assert f"Icon={home / 'work' / 'icon.png'}\n" in text and (home / "work" / "icon.png").is_file()
    assert entry.stat().st_mode & 0o111


def test_cli_has_the_start_commands():
    from biomorphic.cli import build_parser
    args = build_parser().parse_args(["start", "--home", "x", "--lan", "--no-browser"])
    assert (args.cmd, args.lan, args.no_browser, args.foreground, args.port) == ("start", True, True, False, 8765)
    assert build_parser().parse_args(["install-icon"]).cmd == "install-icon"


# ----------------------------------------------------------------------------- HEIC
def test_heic_photos_load(tmp_path: Path):
    pytest.importorskip("pillow_heif")
    import numpy as np
    from PIL import Image

    from biomorphic.pipeline.ingest import load_oriented
    rgb = np.zeros((48, 64, 3), np.uint8)
    rgb[:, :32] = (200, 60, 40)
    Image.fromarray(rgb).save(tmp_path / "IMG_0001.HEIC", quality=95)
    src = load_oriented(tmp_path / "IMG_0001.HEIC")
    assert src.rgb.shape == (48, 64, 3)
    assert abs(int(src.rgb[10, 10, 0]) - 200) < 12 and int(src.rgb[10, 50, 0]) < 12
