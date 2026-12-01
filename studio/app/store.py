"""Stocarea proiectelor pe disc (fișiere JSON + foldere) și coada de sarcini."""
from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Callable

from .media import Cancelled

DATA = Path(os.environ.get("STUDIO_DATA", Path(__file__).resolve().parent.parent / "data"))
PROJECTS = DATA / "projects"
PROJECTS.mkdir(parents=True, exist_ok=True)
RETENTION_DAYS = float(os.environ.get("STUDIO_RETENTION_DAYS", "7"))

_locks: dict[str, threading.RLock] = {}
_glock = threading.Lock()


def _lock(pid: str) -> threading.RLock:
    with _glock:
        return _locks.setdefault(pid, threading.RLock())


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


def pdir(pid: str) -> Path:
    if not pid.isalnum():
        raise KeyError(pid)
    return PROJECTS / pid


def load(pid: str) -> dict:
    p = pdir(pid) / "project.json"
    if not p.exists():
        raise KeyError(pid)
    with _lock(pid):
        return json.loads(p.read_text())


def save(project: dict) -> None:
    pid = project["id"]
    d = pdir(pid)
    d.mkdir(parents=True, exist_ok=True)
    with _lock(pid):
        tmp = d / "project.json.tmp"
        tmp.write_text(json.dumps(project, ensure_ascii=False))
        tmp.replace(d / "project.json")


def update(pid: str, fn: Callable[[dict], None]) -> dict:
    with _lock(pid):
        p = load(pid)
        fn(p)
        p["updated"] = time.time()
        save(p)
        return p


def list_projects() -> list[dict]:
    res = []
    for d in PROJECTS.iterdir():
        f = d / "project.json"
        if f.exists():
            try:
                res.append(json.loads(f.read_text()))
            except json.JSONDecodeError:
                continue
    return sorted(res, key=lambda p: -p.get("updated", 0))


def delete(pid: str) -> None:
    shutil.rmtree(pdir(pid), ignore_errors=True)


def cleanup_old() -> None:
    limit = time.time() - RETENTION_DAYS * 86400
    for p in list_projects():
        if p.get("updated", 0) < limit:
            delete(p["id"])


# ---------------------------------------------------------------- sarcini

class Jobs:
    """O singură coadă pentru randări (consumă mult procesor) și una pentru analize."""

    def __init__(self):
        self.jobs: dict[str, dict] = {}
        self.cancels: dict[str, threading.Event] = {}
        self.render_q: queue.Queue = queue.Queue()
        self.analysis_q: queue.Queue = queue.Queue()
        for q in (self.render_q, self.analysis_q):
            threading.Thread(target=self._worker, args=(q,), daemon=True).start()

    def submit(self, kind: str, pid: str, fn: Callable, label: str, heavy: bool = True) -> dict:
        jid = new_id("j")
        job = {"id": jid, "kind": kind, "project": pid, "status": "în așteptare", "state": "queued",
               "progress": 0.0, "stage": label, "created": time.time(), "error": None, "result": None}
        self.jobs[jid] = job
        self.cancels[jid] = threading.Event()
        (self.render_q if heavy else self.analysis_q).put((jid, fn))
        return job

    def _worker(self, q: queue.Queue):
        while True:
            jid, fn = q.get()
            job = self.jobs[jid]
            ev = self.cancels[jid]
            if ev.is_set():
                job.update(state="cancelled", status="anulat")
                continue
            job.update(state="running", status="în lucru", started=time.time())

            def progress(p: float, stage: str | None = None, _job=job):
                _job["progress"] = round(float(p), 4)
                if stage:
                    _job["stage"] = stage

            try:
                job["result"] = fn(progress, ev)
                job.update(state="done", status="finalizat", progress=1.0)
            except Cancelled:
                job.update(state="cancelled", status="anulat")
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                job.update(state="error", status="eroare", error=str(e)[:800])
            finally:
                job["finished"] = time.time()

    def cancel(self, jid: str) -> None:
        if jid in self.cancels:
            self.cancels[jid].set()

    def for_project(self, pid: str) -> list[dict]:
        return [j for j in self.jobs.values() if j["project"] == pid]


JOBS = Jobs()
