"""The home screen's back end: the drawings of one project folder, and adding a photo without the command line.

A `Studio` owns three folders under one home directory:

    photos/    the photos added through the home screen, kept as uploaded
    work/      one session directory per photo (what `biomorphic ingest` writes)
    library/   the tile library every session saves into

Adding a photo stores it in `photos/`, then runs the pipeline on a single worker thread into a hidden
directory next to its final place and renames it there only when it is complete, so a half-written session
never shows up in the list. The same photo added twice opens the session it already has.

This module is logic only (no HTTP); `app.py` maps it onto routes. Errors meant for the person at the page are
`StudioError(status, message)`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import re
import shutil
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger("biomorphic.studio")

APP_ID = "biomorphic-composer"
MAX_PHOTO_BYTES = 64 * 1024 * 1024
PHOTO_SUFFIXES = (".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".bmp")
THUMB_HEIGHT = 360
LOW_SYMMETRY = 0.90          # below this mirror score the home screen warns that the halves do not match
JOBS_KEPT = 20


class StudioError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def safe_stem(filename: str) -> str:
    """A file-system-safe name for a photo: letters, digits, '-' and '_' of its stem ('drawing' when none are left)."""
    stem = Path(str(filename).replace("\\", "/").split("/")[-1]).stem
    stem = re.sub(r"[^\w-]+", "_", stem, flags=re.UNICODE).strip("_-")
    return stem[:60] or "drawing"


def describe_failure(exc: BaseException) -> str:
    """What to tell the artist when a photo could not be processed."""
    name, text = type(exc).__name__, str(exc)
    if name == "UnidentifiedImageError":
        return "That file is not a photo this app can read. Use a JPEG, PNG or HEIC image."
    if "no figure found" in text:
        return ("No drawing was found on the page. The photo needs the whole drawing, darker or more colourful "
                "than the paper around it.")
    if isinstance(exc, MemoryError):
        return "The photo is too large to process on this computer."
    return f"The photo could not be processed ({name}: {text})."


def lan_address() -> str | None:
    """This machine's address on the local network, or None when it has none (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        addr = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if addr.startswith("127.") else addr


class Studio:
    """The drawings of one home directory and the queue that turns new photos into sessions."""

    def __init__(self, home: Path | str, *, pipeline: Any = None):
        self.home = Path(home).resolve()
        self.photos_dir = self.home / "photos"
        self.work_dir = self.home / "work"
        self.library_dir = self.home / "library"
        for d in (self.photos_dir, self.work_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._pipeline = pipeline            # run_pipeline(photo, out_dir); imported lazily (it pulls in OpenCV)
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._queue: queue.Queue = queue.Queue()
        self._thumbs: dict[tuple[str, float], bytes] = {}
        self._worker = threading.Thread(target=self._work, name="biomorphic-studio", daemon=True)
        self._worker.start()

    # ---- sessions ------------------------------------------------------------------------
    def session_dir(self, name: str) -> Path:
        """The session directory called `name`; StudioError(404) unless it is a finished session of this home."""
        if not name or name.startswith(".") or "/" in name or "\\" in name:
            raise StudioError(404, "no such drawing")
        d = self.work_dir / name
        if not (d / "session.json").is_file():
            raise StudioError(404, f"no drawing called {name}")
        return d

    def sessions(self) -> list[dict]:
        """Every finished session under work/, newest first, with what the home screen shows on its card."""
        out = []
        for d in self.work_dir.iterdir():
            if d.name.startswith(".") or not (d / "session.json").is_file():
                continue
            try:
                meta = json.loads((d / "session.json").read_text())
            except (OSError, ValueError):
                continue
            src, axis = meta.get("source") or {}, meta.get("axis") or {}
            iou = axis.get("mirror_iou")
            out.append({
                "name": d.name,
                "filename": src.get("filename") or d.name,
                "sha256": src.get("sha256"),
                "created_at": meta.get("created_at"),
                "n_fragments": (meta.get("counts") or {}).get("fragments"),
                "mirror_iou": iou,
                "low_symmetry": iou is not None and float(iou) < LOW_SYMMETRY,
                "thumb_url": f"/api/home/sessions/{d.name}/thumb.png",
            })
        out.sort(key=lambda s: (s["created_at"] or "", s["name"]), reverse=True)
        return out

    def thumb_png(self, name: str) -> bytes:
        d = self.session_dir(name)
        src = d / "working.png"
        if not src.is_file():
            raise StudioError(404, "no picture for this drawing")
        key = (name, src.stat().st_mtime)
        with self._lock:
            if key in self._thumbs:
                return self._thumbs[key]
        import io

        from PIL import Image
        im = Image.open(src).convert("RGB")
        im.thumbnail((THUMB_HEIGHT * 2, THUMB_HEIGHT))
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        with self._lock:
            self._thumbs = {k: v for k, v in self._thumbs.items() if k[0] != name}
            self._thumbs[key] = buf.getvalue()
        return buf.getvalue()

    def _session_with_source(self, sha256: str) -> str | None:
        return next((s["name"] for s in self.sessions() if s["sha256"] == sha256), None)

    # ---- adding a photo --------------------------------------------------------------------
    def add_photo(self, filename: str, data: bytes) -> dict:
        """Store an uploaded photo and queue it for the pipeline. Returns its job (already `done` for a known photo)."""
        if not data:
            raise StudioError(400, "the photo is empty")
        if len(data) > MAX_PHOTO_BYTES:
            raise StudioError(413, f"the photo is larger than {MAX_PHOTO_BYTES // (1024 * 1024)} MB")
        suffix = Path(str(filename)).suffix.lower()
        if suffix not in PHOTO_SUFFIXES:
            suffix = ".jpg"
        sha = hashlib.sha256(data).hexdigest()
        with self._lock:
            known = self._session_with_source(sha)
            if known:
                return self._new_job(filename, known, status="done", note="already added")
            for job in self._jobs.values():          # the same photo dropped twice while the first is still running
                if job["sha256"] == sha and job["status"] in ("queued", "running"):
                    return dict(job)
            name = self._free_name(safe_stem(filename))
            photo = self.photos_dir / f"{name}{suffix}"
            photo.write_bytes(data)
            job = self._new_job(filename, name, status="queued", sha256=sha)
            self._queue.put((job["id"], photo))
            return dict(job)

    def add_file(self, path: Path | str) -> dict:
        """Queue a photo that is already on this computer (the bundled sample)."""
        path = Path(path)
        if not path.is_file():
            raise StudioError(404, f"no file {path.name}")
        return self.add_photo(path.name, path.read_bytes())

    def _free_name(self, stem: str) -> str:
        """`stem`, or `stem-2`, `stem-3`, ...: a name no photo, session or running job has yet."""
        taken = {p.stem for p in self.photos_dir.iterdir()} | {p.name for p in self.work_dir.iterdir()}
        taken |= {j["session"] for j in self._jobs.values()}
        name, n = stem, 1
        while name in taken:
            n += 1
            name = f"{stem}-{n}"
        return name

    def _new_job(self, filename: str, session: str, *, status: str, sha256: str | None = None,
                 note: str | None = None) -> dict:
        job = {"id": uuid.uuid4().hex[:12], "filename": Path(str(filename)).name or session, "session": session,
               "status": status, "error": None, "note": note, "sha256": sha256,
               "queued_at": time.time(), "started_at": None, "finished_at": time.time() if status == "done" else None}
        self._jobs[job["id"]] = job
        for old in sorted(self._jobs.values(), key=lambda j: j["queued_at"])[:-JOBS_KEPT]:
            if old["status"] in ("done", "failed"):
                del self._jobs[old["id"]]
        return job

    def job(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise StudioError(404, "no such job")
            return self._job_json(job)

    def jobs(self) -> list[dict]:
        """Jobs that are waiting or running, oldest first (what the home screen shows as 'working on it')."""
        with self._lock:
            live = [j for j in self._jobs.values() if j["status"] in ("queued", "running")]
            return [self._job_json(j) for j in sorted(live, key=lambda j: j["queued_at"])]

    @staticmethod
    def _job_json(job: dict) -> dict:
        out = {k: job[k] for k in ("id", "filename", "session", "status", "error", "note")}
        start = job["started_at"]
        out["seconds"] = round((job["finished_at"] or time.time()) - start, 1) if start else 0.0
        return out

    def _work(self) -> None:
        while True:
            job_id, photo = self._queue.get()
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    continue
                job["status"], job["started_at"] = "running", time.time()
            tmp = self.work_dir / f".building-{job_id}"
            try:
                run = self._pipeline
                if run is None:
                    from biomorphic.pipeline.run import run_pipeline as run
                shutil.rmtree(tmp, ignore_errors=True)
                run(photo, tmp)
                final = self.work_dir / job["session"]
                tmp.rename(final)
                status, error = "done", None
            except BaseException as exc:  # noqa: BLE001 - a failed photo must never take the worker down
                log.exception("processing %s failed", photo.name)
                shutil.rmtree(tmp, ignore_errors=True)
                photo.unlink(missing_ok=True)      # nothing was made from it; keep photos/ to what has a session
                status, error = "failed", describe_failure(exc)
            with self._lock:
                job["status"], job["error"], job["finished_at"] = status, error, time.time()

    # ---- the home screen's one call ----------------------------------------------------------
    def home_json(self, *, current: str | None, library: Any, lan_url: str | None) -> dict:
        tiles_by_source: dict[str, int] = {}
        summary = None
        if library is not None:
            try:
                tiles_by_source = {r["sha256"]: int(r["n_tiles"]) for r in library.sources()}
                summary = library.summary()
            except Exception as exc:  # noqa: BLE001 - the list must still show without a library
                log.warning("library summary failed: %s", exc)
        sessions = self.sessions()
        for s in sessions:
            s["current"] = s["name"] == current
            s["n_tiles"] = tiles_by_source.get(s["sha256"], 0)
        sample = self.home / "samples" / "IMG_2295.jpeg"
        return {"app": APP_ID, "home": str(self.home), "sessions": sessions, "jobs": self.jobs(),
                "library": {"n_tiles": int(summary["n_tiles"]), "n_sources": int(summary["n_sources"])} if summary else None,
                "lan_url": lan_url, "has_sample": sample.is_file() and not sessions,
                "max_photo_mb": MAX_PHOTO_BYTES // (1024 * 1024)}
