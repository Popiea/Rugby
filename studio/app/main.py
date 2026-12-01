"""Serverul web „Cultură Ovală – AI Video Studio”.

Pornire:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import store
from .analyzer import analyze_clip
from .beats import detect_beats
from .media import make_thumbnail, probe, which_ok
from .planner import build_plan
from .renderer import Renderer
from .settings import DEFAULTS, interpret, normalize
from .store import JOBS

WEB = Path(__file__).resolve().parent.parent / "web"
PIN = os.environ.get("STUDIO_PIN", "").strip()
MAX_UPLOAD = int(float(os.environ.get("STUDIO_MAX_UPLOAD_GB", "8")) * 1024 ** 3)
EXT = {
    "clip": {".mp4", ".mov", ".m4v"},
    "music": {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus"},
    "logo": {".png", ".jpg", ".jpeg", ".webp"},
}

app = FastAPI(title="Cultură Ovală – AI Video Studio", docs_url=None, redoc_url=None)


# ---------------------------------------------------------------- acces (PIN opțional)

def _token() -> str:
    return hmac.new(PIN.encode(), b"cultura-ovala-studio", hashlib.sha256).hexdigest()


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    if PIN and (path.startswith("/api/") or path.startswith("/files/")) and path not in ("/api/login", "/api/config"):
        if not hmac.compare_digest(request.cookies.get("studio", ""), _token()):
            return JSONResponse({"detail": "Introdu codul PIN."}, status_code=401)
    return await call_next(request)


@app.post("/api/login")
async def login(request: Request):
    body = await request.json()
    if not PIN or hmac.compare_digest(str(body.get("pin", "")), PIN):
        resp = JSONResponse({"ok": True})
        if PIN:
            resp.set_cookie("studio", _token(), max_age=60 * 86400, httponly=True, samesite="lax")
        return resp
    time.sleep(1)
    raise HTTPException(401, "PIN greșit.")


@app.get("/api/config")
def config(request: Request):
    authed = not PIN or hmac.compare_digest(request.cookies.get("studio", ""), _token())
    return {"pin_required": bool(PIN), "authed": authed, "defaults": DEFAULTS,
            "max_upload_gb": MAX_UPLOAD / 1024 ** 3, "system": which_ok(),
            "retention_days": store.RETENTION_DAYS}


# ---------------------------------------------------------------- proiecte

def _public(p: dict) -> dict:
    p = dict(p)
    p["jobs"] = sorted(JOBS.for_project(p["id"]), key=lambda j: j["created"])
    p["clips"] = [{k: v for k, v in c.items() if k != "analysis"} | (
        {"summary": c["analysis"]["summary"], "timeline": _mini_timeline(c)} if c.get("analysis") else {})
        for c in p.get("clips", [])]
    if p.get("music"):
        p["music"] = {k: v for k, v in p["music"].items() if k != "beats"} | (
            {"bpm": p["music"]["beats"]["bpm"], "beat_count": len(p["music"]["beats"]["beats"])}
            if p["music"].get("beats") else {})
    return p


def _mini_timeline(c: dict, n: int = 60) -> list[float]:
    """Un rezumat (0..1) al intensității acțiunii, pentru graficul din interfață."""
    import numpy as np
    m = np.array(c["analysis"]["motion"])
    a = np.array(c["analysis"]["audio_db"])
    if len(m) == 0:
        return []
    mm = m / (np.percentile(m, 95) + 1e-9)
    aa = np.clip((a - np.median(a)) / 12, 0, 1)
    sc = np.clip(0.7 * mm + 0.3 * aa, 0, 1)
    idx = np.linspace(0, len(sc), n + 1).astype(int)
    return [round(float(sc[idx[i]:max(idx[i] + 1, idx[i + 1])].mean()), 3) for i in range(n)]


@app.get("/api/projects")
def projects():
    return [{"id": p["id"], "name": p["name"], "updated": p.get("updated"), "clips": len(p.get("clips", [])),
             "renders": len(p.get("renders", [])),
             "thumb": next((f"/files/{p['id']}/thumbs/{c['id']}.jpg" for c in p.get("clips", [])), None)}
            for p in store.list_projects()]


@app.post("/api/projects")
async def create_project(request: Request):
    body = await request.json()
    name = str(body.get("name") or "").strip()[:80] or time.strftime("Proiect %d.%m.%Y %H:%M")
    pid = store.new_id()
    p = {"id": pid, "name": name, "created": time.time(), "updated": time.time(),
         "clips": [], "music": None, "logo": None, "settings": normalize({}), "renders": []}
    for sub in ("uploads", "thumbs", "out", "work"):
        (store.pdir(pid) / sub).mkdir(parents=True, exist_ok=True)
    store.save(p)
    return _public(p)


def _get(pid: str) -> dict:
    try:
        return store.load(pid)
    except KeyError:
        raise HTTPException(404, "Proiectul nu există.")


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _public(_get(pid))


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _get(pid)
    for j in JOBS.for_project(pid):
        JOBS.cancel(j["id"])
    store.delete(pid)
    return {"ok": True}


@app.patch("/api/projects/{pid}")
async def rename(pid: str, request: Request):
    body = await request.json()
    return _public(store.update(pid, lambda p: p.update(name=str(body.get("name", p["name"]))[:80])))


# ---------------------------------------------------------------- încărcare pe bucăți

def _safe_name(name: str) -> str:
    name = os.path.basename(name or "fisier")
    return re.sub(r"[^\w.\- ]+", "_", name)[:120] or "fisier"


@app.get("/api/projects/{pid}/upload")
def upload_status(pid: str, uid: str):
    _get(pid)
    if not uid.isalnum():
        raise HTTPException(400, "uid invalid")
    part = store.pdir(pid) / "uploads" / f"{uid}.part"
    return {"received": part.stat().st_size if part.exists() else 0}


@app.put("/api/projects/{pid}/upload")
async def upload_chunk(pid: str, request: Request, uid: str, kind: str, name: str, size: int, offset: int):
    _get(pid)
    if kind not in EXT or not uid.isalnum():
        raise HTTPException(400, "Tip de fișier necunoscut.")
    ext = Path(name).suffix.lower()
    if ext not in EXT[kind]:
        raise HTTPException(400, f"Format neacceptat ({ext}). Acceptat: {', '.join(sorted(EXT[kind]))}")
    if size > MAX_UPLOAD:
        raise HTTPException(413, f"Fișier prea mare (limita {MAX_UPLOAD / 1024 ** 3:.0f} GB).")
    up = store.pdir(pid) / "uploads"
    part = up / f"{uid}.part"
    have = part.stat().st_size if part.exists() else 0
    if offset != have:
        return JSONResponse({"received": have}, status_code=409)
    with open(part, "ab") as f:
        async for chunk in request.stream():
            f.write(chunk)
            if f.tell() > size:
                break
    have = part.stat().st_size
    if have > size:
        part.unlink(missing_ok=True)
        raise HTTPException(400, "Date în plus față de dimensiunea anunțată.")
    if have < size:
        return {"received": have, "done": False}
    final = up / f"{uid}{ext}"
    part.replace(final)
    return _finalize(pid, kind, uid, final, _safe_name(name))


def _finalize(pid: str, kind: str, uid: str, path: Path, name: str) -> dict:
    try:
        info = probe(path)
    except Exception as e:  # noqa: BLE001
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"„{name}” nu poate fi citit: {e}")
    if kind == "clip":
        if not info.get("has_video") or info.get("duration", 0) < 0.8:
            path.unlink(missing_ok=True)
            raise HTTPException(400, f"„{name}” nu conține video utilizabil.")
        make_thumbnail(path, store.pdir(pid) / "thumbs" / f"{uid}.jpg", min(1.0, info["duration"] / 3))
        clip = {"id": uid, "name": name, "file": path.name, "info": info, "status": "analiză", "analysis": None}

        def add(p):
            clip["order"] = len(p["clips"])
            p["clips"].append(clip)
        store.update(pid, add)
        _queue_analysis(pid, uid)
        return {"done": True, "clip": {k: v for k, v in clip.items() if k != "analysis"}}
    if kind == "music":
        if not info.get("has_audio"):
            path.unlink(missing_ok=True)
            raise HTTPException(400, "Fișierul muzical nu conține sunet.")
        music = {"id": uid, "name": name, "file": path.name, "duration": info["duration"], "beats": None,
                 "status": "analiză ritm"}
        old = _get(pid).get("music")
        store.update(pid, lambda p: p.update(music=music))
        if old:
            (store.pdir(pid) / "uploads" / old["file"]).unlink(missing_ok=True)

        def job(progress, cancel):
            b = detect_beats(path)

            def upd(p):
                if p.get("music") and p["music"]["id"] == uid:
                    p["music"]["beats"] = b
                    p["music"]["status"] = "gata"
            store.update(pid, upd)
            return {"bpm": b["bpm"]}
        JOBS.submit("beats", pid, job, "Detectez ritmul muzicii", heavy=False)
        return {"done": True, "music": {k: v for k, v in music.items() if k != "beats"}}
    # logo
    png = path.with_suffix(".logo.png")
    import subprocess
    from .media import FFMPEG
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
                    "-vf", "scale='min(1200,iw)':-2", str(png)], capture_output=True)
    if not png.exists():
        raise HTTPException(400, "Logo-ul nu a putut fi citit.")
    path.unlink(missing_ok=True)
    shutil.copy(png, store.pdir(pid) / "thumbs" / "logo.png")
    logo = {"id": uid, "name": name, "file": png.name}
    old = _get(pid).get("logo")
    store.update(pid, lambda p: p.update(logo=logo))
    if old:
        (store.pdir(pid) / "uploads" / old["file"]).unlink(missing_ok=True)
    return {"done": True, "logo": logo}


def _queue_analysis(pid: str, cid: str):
    def job(progress, cancel):
        p = store.load(pid)
        clip = next(c for c in p["clips"] if c["id"] == cid)
        res = analyze_clip(store.pdir(pid) / "uploads" / clip["file"], clip["info"], on_progress=progress)

        def upd(pp):
            for c in pp["clips"]:
                if c["id"] == cid:
                    c["analysis"] = res
                    c["status"] = "gata"
        store.update(pid, upd)
        return res["summary"]
    JOBS.submit("analysis", pid, job, "Analizez filmarea", heavy=False)


@app.delete("/api/projects/{pid}/clips/{cid}")
def delete_clip(pid: str, cid: str):
    p = _get(pid)
    clip = next((c for c in p["clips"] if c["id"] == cid), None)
    if not clip:
        raise HTTPException(404, "Filmarea nu există.")
    store.update(pid, lambda pp: pp.update(clips=[c for c in pp["clips"] if c["id"] != cid]))
    (store.pdir(pid) / "uploads" / clip["file"]).unlink(missing_ok=True)
    (store.pdir(pid) / "thumbs" / f"{cid}.jpg").unlink(missing_ok=True)
    return {"ok": True}


@app.delete("/api/projects/{pid}/asset/{kind}")
def delete_asset(pid: str, kind: str):
    if kind not in ("music", "logo"):
        raise HTTPException(400)
    p = _get(pid)
    if p.get(kind):
        (store.pdir(pid) / "uploads" / p[kind]["file"]).unlink(missing_ok=True)
    store.update(pid, lambda pp: pp.update({kind: None}))
    return {"ok": True}


# ---------------------------------------------------------------- setări + limbaj natural

@app.put("/api/projects/{pid}/settings")
async def put_settings(pid: str, request: Request):
    body = await request.json()
    p = store.update(pid, lambda pp: pp.update(settings=normalize(body)))
    return p["settings"]


@app.post("/api/projects/{pid}/interpret")
async def do_interpret(pid: str, request: Request):
    body = await request.json()
    p = _get(pid)
    s, notes = interpret(str(body.get("prompt", "")), p.get("settings"))
    store.update(pid, lambda pp: pp.update(settings=s))
    return {"settings": s, "notes": notes}


# ---------------------------------------------------------------- plan + randare

def _ready(p: dict):
    if not p["clips"]:
        raise HTTPException(400, "Încarcă cel puțin o filmare.")
    if any(not c.get("analysis") for c in p["clips"]):
        raise HTTPException(409, "Analiza filmărilor nu s-a terminat încă.")
    if p.get("music") and not p["music"].get("beats"):
        raise HTTPException(409, "Analiza ritmului muzicii nu s-a terminat încă.")


def _plan(p: dict, preview: bool) -> dict:
    try:
        return build_plan(p["clips"], p["settings"], (p.get("music") or {}).get("beats")
                          if p.get("music") else None, preview)
    except ValueError as e:
        raise HTTPException(400, str(e))


def _plan_summary(plan: dict, p: dict) -> dict:
    names = {c["id"]: c["name"] for c in p["clips"]}
    return {
        "total_duration": plan["total_duration"], "width": plan["width"], "height": plan["height"],
        "bpm": plan.get("bpm"), "beat_synced": plan.get("beat_synced"), "warnings": plan["warnings"],
        "segments": [{"clip": names.get(s["clip_id"], "?"), "clip_id": s["clip_id"],
                      "from": s["parts"][0][0], "to": s["parts"][-1][1], "length": s["length"],
                      "cut_at": s["cut_at"], "slow": s["slow"], "stabilize": s["stabilize"],
                      "reframe": s["reframe"], "transition": s["transition"]["type"],
                      "exposure": s["exposure"]["gamma"], "score": round(s.get("score", 0), 3)}
                     for s in plan["segments"]],
    }


@app.post("/api/projects/{pid}/plan")
def plan_only(pid: str):
    p = _get(pid)
    _ready(p)
    return _plan_summary(_plan(p, False), p)


@app.post("/api/projects/{pid}/render")
async def render(pid: str, request: Request):
    body = await request.json()
    mode = "preview" if body.get("mode") == "preview" else "export"
    p = _get(pid)
    _ready(p)
    if any(j["state"] in ("queued", "running") and j["kind"] in ("preview", "export")
           for j in JOBS.for_project(pid)):
        raise HTTPException(409, "O randare este deja în curs pentru acest proiect.")
    plan = _plan(p, mode == "preview")
    settings = p["settings"]

    def job(progress, cancel):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        w, h = plan["width"], plan["height"]
        label = "previzualizare" if mode == "preview" else ("4K" if max(w, h) >= 3000 else "FullHD")
        fname = f"CulturaOvala_{settings['aspect'].replace(':', 'x')}_{label}_{stamp}.mp4"
        dest = store.pdir(pid) / "out" / fname
        info = Renderer(store.pdir(pid), p, plan, settings, progress, cancel).run(dest)
        make_thumbnail(dest, dest.with_suffix(".jpg"), min(2.0, info["duration"] / 3))
        rec = {"file": fname, "mode": mode, "created": time.time(), "duration": info["duration"],
               "size": info["size"], "width": info["width"], "height": info["height"],
               "aspect": settings["aspect"], "summary": _plan_summary(plan, p)}

        def upd(pp):
            if mode == "preview":  # păstrăm doar ultima previzualizare
                for r in [r for r in pp["renders"] if r["mode"] == "preview"]:
                    (store.pdir(pid) / "out" / r["file"]).unlink(missing_ok=True)
                    (store.pdir(pid) / "out" / r["file"]).with_suffix(".jpg").unlink(missing_ok=True)
                pp["renders"] = [r for r in pp["renders"] if r["mode"] != "preview"]
            pp["renders"].append(rec)
        store.update(pid, upd)
        return rec

    j = JOBS.submit(mode, pid, job, "Pregătesc montajul")
    return {"job": j, "plan": _plan_summary(plan, p)}


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    j = JOBS.jobs.get(jid)
    if not j:
        raise HTTPException(404, "Sarcina nu există.")
    return j


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    JOBS.cancel(jid)
    return {"ok": True}


@app.delete("/api/projects/{pid}/renders/{name}")
def delete_render(pid: str, name: str):
    _get(pid)
    name = os.path.basename(name)
    (store.pdir(pid) / "out" / name).unlink(missing_ok=True)
    (store.pdir(pid) / "out" / name).with_suffix(".jpg").unlink(missing_ok=True)
    store.update(pid, lambda pp: pp.update(renders=[r for r in pp["renders"] if r["file"] != name]))
    return {"ok": True}


# ---------------------------------------------------------------- fișiere

@app.get("/files/{pid}/{sub}/{name}")
def files(pid: str, sub: str, name: str, download: int = 0):
    if sub not in ("thumbs", "out"):
        raise HTTPException(404)
    _get(pid)
    f = store.pdir(pid) / sub / os.path.basename(name)
    if not f.exists():
        raise HTTPException(404, "Fișierul nu există.")
    if download:
        return FileResponse(f, media_type="video/mp4", filename=f.name)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


@app.on_event("startup")
def _startup():
    store.cleanup_old()
    # reia analizele întrerupte (ex. după repornirea serverului)
    for p in store.list_projects():
        for c in p.get("clips", []):
            if not c.get("analysis"):
                _queue_analysis(p["id"], c["id"])

    def periodic():
        while True:
            time.sleep(3600)
            store.cleanup_old()
    threading.Thread(target=periodic, daemon=True).start()


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
