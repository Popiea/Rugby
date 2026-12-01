"""Utilitare FFmpeg/FFprobe: citirea informațiilor despre fișiere, rularea
comenzilor cu raportare de progres, miniaturi."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from fractions import Fraction
from pathlib import Path
from typing import Callable, Optional

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"

HDR_TRANSFERS = {"arib-std-b67", "smpte2084"}


class Cancelled(Exception):
    pass


class FFmpegError(RuntimeError):
    pass


def _ratio(value: str | None) -> float:
    if not value or value in ("0/0", "N/A"):
        return 0.0
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(path: str | Path) -> dict:
    """Returnează informațiile esențiale despre un fișier video/audio/imagine."""
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        raise FFmpegError(f"Fișierul nu poate fi citit: {out.stderr.strip()[:300]}")
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)

    info: dict = {
        "duration": float(fmt.get("duration") or 0) or 0.0,
        "size": int(fmt.get("size") or 0),
        "has_video": v is not None,
        "has_audio": a is not None,
        "creation_time": (fmt.get("tags") or {}).get("creation_time"),
    }
    if v:
        w, h = int(v.get("width", 0)), int(v.get("height", 0))
        rotation = 0
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rotation = int(float(sd["rotation"]))
        if not rotation and (v.get("tags") or {}).get("rotate"):
            rotation = int((v.get("tags") or {}).get("rotate"))
        if abs(rotation) % 180 == 90:
            w, h = h, w
        fps = _ratio(v.get("avg_frame_rate")) or _ratio(v.get("r_frame_rate")) or 30.0
        if fps > 300:  # unele telefoane raportează valori absurde
            fps = _ratio(v.get("r_frame_rate")) or 30.0
        vdur = float(v.get("duration") or 0)
        info.update({
            "width": w, "height": h, "fps": round(fps, 3), "rotation": rotation,
            "vcodec": v.get("codec_name"),
            "pix_fmt": v.get("pix_fmt"),
            "hdr": v.get("color_transfer") in HDR_TRANSFERS,
            "color_transfer": v.get("color_transfer"),
        })
        if not info["duration"] and vdur:
            info["duration"] = vdur
    if a:
        info.update({"acodec": a.get("codec_name"), "sample_rate": int(a.get("sample_rate") or 0),
                     "channels": int(a.get("channels") or 0)})
    return info


_TIME_RE = re.compile(r"out_time_us=(\d+)")


def run_ffmpeg(args: list[str], *, cwd: str | Path | None = None,
               expected_duration: float = 0.0,
               on_progress: Optional[Callable[[float], None]] = None,
               cancel_event: Optional[threading.Event] = None) -> None:
    """Rulează ffmpeg; raportează progresul (0..1) pe baza timpului procesat."""
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-progress", "pipe:1", "-nostats", *args]
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, bufsize=1)
    err_chunks: list[str] = []

    def _drain_err():
        assert proc.stderr is not None
        for line in proc.stderr:
            err_chunks.append(line)
            if len(err_chunks) > 200:
                del err_chunks[:100]

    t = threading.Thread(target=_drain_err, daemon=True)
    t.start()
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel_event is not None and cancel_event.is_set():
            proc.kill()
            proc.wait()
            raise Cancelled()
        m = _TIME_RE.match(line.strip())
        if m and on_progress and expected_duration > 0:
            on_progress(min(1.0, int(m.group(1)) / 1e6 / expected_duration))
    proc.wait()
    t.join(timeout=2)
    if cancel_event is not None and cancel_event.is_set():
        raise Cancelled()
    if proc.returncode != 0:
        raise FFmpegError("FFmpeg a eșuat: " + "".join(err_chunks)[-1500:])


def make_thumbnail(src: str | Path, dst: str | Path, at: float, width: int = 480) -> None:
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, at):.3f}", "-i", str(src),
         "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(dst)],
        check=False, capture_output=True,
    )


def decode_audio_mono(src: str | Path, rate: int) -> "np.ndarray":  # noqa: F821
    import numpy as np
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
         "-ar", str(rate), "-f", "f32le", "-"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def find_font(*names: str) -> str:
    """Găsește un font instalat (cu fallback sigur)."""
    here = Path(__file__).resolve().parent.parent / "fonts"
    dirs = [here, Path("/usr/share/fonts"), Path("/usr/local/share/fonts")]
    for name in names:
        for d in dirs:
            if not d.exists():
                continue
            for p in d.rglob(name):
                return str(p)
    for d in dirs:
        if d.exists():
            for p in d.rglob("DejaVuSans*.ttf"):
                return str(p)
    return ""


def which_ok() -> dict:
    return {"ffmpeg": bool(shutil.which("ffmpeg")), "ffprobe": bool(shutil.which("ffprobe")),
            "cpus": os.cpu_count()}
