"""Detecția tempo-ului și a bătăilor (beat) dintr-o melodie încărcată de utilizator.

Algoritm clasic, fără inteligență generativă:
  1. funcția de „onset” = fluxul spectral (cât de brusc crește energia sunetului)
  2. tempo = autocorelația funcției de onset (între 70 și 180 BPM)
  3. poziția bătăilor = programare dinamică (Ellis, 2007)
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .media import decode_audio_mono

SR = 22050
HOP = 512
NFFT = 2048


def _onset_envelope(y: np.ndarray) -> np.ndarray:
    if len(y) < NFFT:
        return np.zeros(1)
    n = 1 + (len(y) - NFFT) // HOP
    idx = np.arange(NFFT)[None, :] + HOP * np.arange(n)[:, None]
    win = np.hanning(NFFT).astype(np.float32)
    env = np.empty(n, dtype=np.float32)
    prev = None
    # pe bucăți, ca să nu consumăm multă memorie la melodii lungi
    step = 2048
    for s in range(0, n, step):
        frames = y[idx[s:s + step]] * win
        mag = np.log1p(100.0 * np.abs(np.fft.rfft(frames, axis=1)))
        if prev is None:
            d = np.diff(mag, axis=0, prepend=mag[:1])
        else:
            d = np.diff(mag, axis=0, prepend=prev[None, :])
        env[s:s + len(frames)] = np.maximum(d, 0).sum(axis=1)
        prev = mag[-1]
    env -= np.convolve(env, np.ones(16) / 16, mode="same")  # elimină trendul lent
    env = np.maximum(env, 0)
    if env.max() > 0:
        env /= env.std() + 1e-9
    return env


def _tempo(env: np.ndarray, fr: float) -> float:
    min_lag = int(fr * 60 / 180)
    max_lag = int(fr * 60 / 70)
    if len(env) < max_lag * 2:
        return 120.0
    ac = np.correlate(env, env, mode="full")[len(env) - 1:]
    lags = np.arange(min_lag, max_lag + 1)
    bpm = 60 * fr / lags
    # preferință ușoară pentru tempo-uri în jurul a 120 BPM
    weight = np.exp(-0.5 * (np.log2(bpm / 120.0) / 0.9) ** 2)
    score = ac[lags] * weight
    i = int(np.argmax(score))
    best = float(lags[i])
    # rafinare subunitară (interpolare parabolică a vârfului de autocorelație)
    l = lags[i]
    if 1 <= l < len(ac) - 1:
        a, b, c = ac[l - 1], ac[l], ac[l + 1]
        den = a - 2 * b + c
        if den < 0:
            best = l + 0.5 * (a - c) / den
    return float(60 * fr / best)


def _track(env: np.ndarray, fr: float, bpm: float, tightness: float = 100.0) -> np.ndarray:
    period = fr * 60.0 / bpm
    n = len(env)
    score = env.astype(np.float64).copy()
    back = -np.ones(n, dtype=np.int64)
    lo, hi = int(round(period / 2)), int(round(period * 2))
    offsets = np.arange(-hi, -lo + 1)
    penalty = -tightness * (np.log(-offsets / period)) ** 2
    for t in range(hi, n):
        cand = score[t + offsets] + penalty
        j = int(np.argmax(cand))
        score[t] = env[t] + cand[j]
        back[t] = t + offsets[j]
    # punctul final: cel mai bun scor în ultima perioadă
    tail = score[max(0, n - int(period)):]
    t = int(np.argmax(tail)) + max(0, n - int(period))
    beats = []
    while t >= 0:
        beats.append(t)
        t = back[t]
    return np.array(beats[::-1])


def detect_beats(path: str | Path) -> dict:
    y = decode_audio_mono(path, SR)
    duration = len(y) / SR
    if duration < 2:
        return {"bpm": 0, "beats": [], "duration": duration}
    env = _onset_envelope(y)
    fr = SR / HOP
    bpm = _tempo(env, fr)
    frames = _track(env, fr, bpm)
    times = (frames * HOP + NFFT / 2) / SR
    times = times[(times > 0.05) & (times < duration - 0.05)]
    # intensitatea melodiei în timp (pentru a potrivi momentele forte)
    sec = int(duration)
    energy = []
    for s in range(sec + 1):
        seg = y[s * SR:(s + 1) * SR]
        energy.append(round(float(np.sqrt((seg ** 2).mean())) if len(seg) else 0.0, 4))
    return {"bpm": round(bpm, 1), "beats": [round(float(t), 3) for t in times],
            "duration": round(duration, 3), "energy": energy}
