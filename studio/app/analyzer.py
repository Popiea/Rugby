"""Analiza filmărilor cu OpenCV + FFmpeg.

Pentru fiecare filmare se extrag ~4 cadre pe secundă la rezoluție mică și se
calculează, pentru fiecare moment:
  * claritate (varianța Laplacianului) – cadrele neclare/mișcate primesc notă mică
  * acțiune (diferența dintre cadre) – unde se întâmplă ceva pe teren
  * centrul acțiunii (pe orizontală/verticală) – folosit la încadrarea 9:16
  * expunere (luminozitate medie, zone arse/negre)
  * tremurul camerei (deplasarea globală estimată prin corelație de fază)
  * schimbări de scenă (comparare de histograme)
  * intensitatea sunetului (publicul, fluierul, impactul) din pista audio originală
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from .media import FFMPEG, decode_audio_mono

SAMPLE_FPS = 4.0
AN_W = 320


def _frames(src: str, w: int, h: int):
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", src, "-an",
           "-vf", f"fps={SAMPLE_FPS},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = w * h
    assert proc.stdout is not None
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, dtype=np.uint8).reshape(h, w)
    finally:
        proc.stdout.close()
        proc.wait()


def analyze_clip(src: str | Path, info: dict,
                 on_progress: Optional[Callable[[float], None]] = None) -> dict:
    src = str(src)
    vw, vh = info.get("width") or 1920, info.get("height") or 1080
    w = AN_W
    h = max(2, int(round(AN_W * vh / vw / 2)) * 2)
    duration = info.get("duration") or 0.0
    expected = max(1, int(duration * SAMPLE_FPS))

    sharp, motion, luma, clip_hi, clip_lo, cx, cy, shift_x, shift_y, cut = ([] for _ in range(10))
    prev = None
    prev_f = None
    prev_hist = None
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    xs = np.linspace(0, 1, w, dtype=np.float32)
    ys = np.linspace(0, 1, h, dtype=np.float32)

    for i, f in enumerate(_frames(src, w, h)):
        sharp.append(float(cv2.Laplacian(f, cv2.CV_64F).var()))
        luma.append(float(f.mean()) / 255.0)
        clip_hi.append(float((f > 250).mean()))
        clip_lo.append(float((f < 6).mean()))
        hist = cv2.calcHist([f], [0], None, [32], [0, 256])
        cv2.normalize(hist, hist)
        ff = f.astype(np.float32)
        if prev is not None:
            # deplasarea globală a camerei
            (dx, dy), _ = cv2.phaseCorrelate(prev_f, ff, win)
            shift_x.append(float(dx))
            shift_y.append(float(dy))
            # acțiune = diferență după compensarea mișcării camerei
            m = np.float32([[1, 0, -dx], [0, 1, -dy]])
            aligned = cv2.warpAffine(f, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
            diff = cv2.absdiff(aligned, prev)
            diff = cv2.GaussianBlur(diff, (5, 5), 0)
            diff[diff < 12] = 0
            mval = float(diff.mean()) / 255.0
            motion.append(mval)
            tot = float(diff.sum())
            if tot > 0:
                cx.append(float((diff.sum(axis=0) * xs).sum() / tot))
                cy.append(float((diff.sum(axis=1) * ys).sum() / tot))
            else:
                cx.append(cx[-1] if cx else 0.5)
                cy.append(cy[-1] if cy else 0.5)
            cut.append(float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL)) < 0.55)
        else:
            shift_x.append(0.0)
            shift_y.append(0.0)
            motion.append(0.0)
            cx.append(0.5)
            cy.append(0.5)
            cut.append(False)
        prev, prev_f, prev_hist = f, ff, hist
        if on_progress and i % 20 == 0:
            on_progress(min(0.9, i / expected * 0.9))

    n = len(sharp)
    if n == 0:
        raise RuntimeError("Nu s-au putut citi cadre din filmare.")
    if n > 1:
        motion[0] = motion[1]

    # tremurul = componenta de frecvență înaltă a deplasării camerei
    sx = np.array(shift_x)
    sy = np.array(shift_y)
    k = 5
    ker = np.ones(k) / k
    smooth_x = np.convolve(sx, ker, mode="same")
    smooth_y = np.convolve(sy, ker, mode="same")
    jitter = np.hypot(sx - smooth_x, sy - smooth_y) / w * 100.0  # % din lățime
    pan = np.hypot(smooth_x, smooth_y) / w * 100.0

    # sunet: energie RMS pe ferestre de 1/SAMPLE_FPS secunde
    audio = np.zeros(n)
    if info.get("has_audio"):
        sr = 8000
        pcm = decode_audio_mono(src, sr)
        hop = int(sr / SAMPLE_FPS)
        if len(pcm) >= hop:
            m = len(pcm) // hop
            rms = np.sqrt((pcm[: m * hop].reshape(m, hop) ** 2).mean(axis=1) + 1e-12)
            db = 20 * np.log10(rms + 1e-9)
            audio[: min(n, m)] = db[: min(n, m)]
            if m < n:
                audio[m:] = db[-1] if m else -90
        else:
            audio[:] = -90
    else:
        audio[:] = -90

    if on_progress:
        on_progress(1.0)

    r = lambda arr, d=4: [round(float(x), d) for x in arr]  # noqa: E731
    return {
        "sample_fps": SAMPLE_FPS,
        "n": n,
        "sharp": r(sharp, 1),
        "motion": r(motion, 5),
        "luma": r(luma, 3),
        "clip_hi": r(clip_hi, 3),
        "clip_lo": r(clip_lo, 3),
        "cx": r(cx, 3),
        "cy": r(cy, 3),
        "jitter": r(jitter, 3),
        "pan": r(pan, 3),
        "audio_db": r(audio, 1),
        "cuts": [i for i, c in enumerate(cut) if c],
        "summary": {
            "luma": round(float(np.median(luma)), 3),
            "jitter": round(float(np.percentile(jitter, 75)), 3),
            "motion": round(float(np.mean(motion)), 5),
            "sharp": round(float(np.median(sharp)), 1),
        },
    }
