"""Planificatorul de montaj: din analiza filmărilor + setări + ritmul muzicii
construiește lista de decupaje (EDL – Edit Decision List).

Rezultatul descrie exact ce bucăți din ce filmări intră în video, în ce ordine,
cu ce viteză (slow motion / speed ramp), cu ce încadrare, ce tranziții și unde
cad tăieturile (pe bătăile muzicii)."""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np

from .settings import ASPECTS, output_size

PACE_LEN = {"dinamic": 2.2, "echilibrat": 3.4, "calm": 5.2}       # secunde de sursă / segment
MIN_SRC = 1.0
EXPO_TARGET = 0.46


# --------------------------------------------------------------- scoruri

def _pct(values: list[np.ndarray], lo=10, hi=95):
    if not values:
        return 0.0, 1.0
    allv = np.concatenate(values)
    a, b = np.percentile(allv, lo), np.percentile(allv, hi)
    return float(a), float(max(b, a + 1e-9))


def _norm(x, ab):
    a, b = ab
    return np.clip((x - a) / (b - a), 0, 1)


def _smooth(x: np.ndarray, n: int) -> np.ndarray:
    if len(x) < 2 or n <= 1:
        return x.copy()
    n = min(n, len(x))
    k = np.ones(n) / n
    pad = np.pad(x, (n // 2, n - 1 - n // 2), mode="edge")
    return np.convolve(pad, k, mode="valid")


def score_clips(clips: list[dict]) -> dict[str, dict]:
    """Scor 0..1 pentru fiecare moment din fiecare filmare (normalizat global)."""
    motion = [np.array(c["analysis"]["motion"]) for c in clips]
    sharp = [np.log1p(np.array(c["analysis"]["sharp"])) for c in clips]
    jitter = [np.array(c["analysis"]["jitter"]) for c in clips]
    adelta = []
    for c in clips:
        a = np.array(c["analysis"]["audio_db"])
        adelta.append(a - np.median(a) if c["info"].get("has_audio") else np.zeros_like(a))
    nm, ns, nj, na = _pct(motion), _pct(sharp, 5, 90), _pct(jitter, 20, 98), _pct(adelta, 50, 99)
    out = {}
    for i, c in enumerate(clips):
        an = c["analysis"]
        luma = np.array(an["luma"])
        hi_ = np.array(an["clip_hi"])
        lo_ = np.array(an["clip_lo"])
        m = _norm(motion[i], nm)
        s = _norm(sharp[i], ns)
        j = _norm(jitter[i], nj)
        a = _norm(adelta[i], na) if c["info"].get("has_audio") else np.zeros_like(m)
        expo = np.clip(1 - np.abs(luma - EXPO_TARGET) / 0.4, 0, 1) - 0.8 * hi_ - 0.8 * lo_
        score = 0.42 * m + 0.17 * s + 0.21 * a + 0.12 * np.clip(expo, 0, 1) - 0.15 * j
        unusable = (luma < 0.06) | (luma > 0.96) | (s < 0.03)
        score = np.where(unusable, -1.0, score)
        sm = _smooth(score, int(an["sample_fps"]))
        out[c["id"]] = {"raw": score, "smooth": sm, "motion": m, "jitter": np.array(an["jitter"]),
                        "unusable": unusable}
    return out


# --------------------------------------------------------------- candidați

def _candidates(clip: dict, sc: dict, seg_len: float) -> list[dict]:
    an = clip["analysis"]
    fps = an["sample_fps"]
    dur = clip["info"]["duration"]
    sm = sc["smooth"].copy()
    n = len(sm)
    cuts = sorted(an.get("cuts", []))
    used = np.zeros(n, dtype=bool)
    res = []
    max_count = max(1, int(dur / (seg_len * 0.9)))
    while len(res) < max_count:
        masked = np.where(used | sc["unusable"], -9, sm)
        p = int(np.argmax(masked))
        if masked[p] < 0:
            break
        peak_t = p / fps
        a = peak_t - seg_len * 0.6
        b = peak_t + seg_len * 0.4
        # nu traversa o schimbare de scenă
        for ci in cuts:
            ct = ci / fps
            if a < ct <= peak_t:
                a = ct + 0.05
            elif peak_t < ct < b:
                b = ct - 0.05
        a = max(0.1, a)
        b = min(dur - 0.08, b)
        lo, hi = int(a * fps), max(int(a * fps) + 1, int(b * fps))
        if b - a >= MIN_SRC and not used[lo:hi].any():
            window = sm[lo:hi]
            res.append({
                "clip_id": clip["id"], "start": round(a, 3), "end": round(b, 3), "peak": round(peak_t, 3),
                "score": float(np.mean(np.maximum(window, 0)) * 0.7 + np.max(window) * 0.3),
                "motion_peak": float(np.max(sc["motion"][lo:hi])),
            })
        # blochează zona (+ o margine), chiar dacă segmentul a fost respins
        m0 = max(0, int((a - 0.4) * fps))
        m1 = min(n, int((b + 0.4) * fps) + 1)
        used[m0:max(m1, p + 1)] = True
    return res


# --------------------------------------------------------------- viteze

def _speed_parts(seg: dict, slow: bool, factor: float, ramp: bool) -> list[list[float]]:
    a, b, p = seg["start"], seg["end"], seg["peak"]
    if not slow:
        return [[a, b, 1.0]]
    s0, s1 = max(a, p - 0.9), min(b, p + 0.7)
    if not ramp:
        return [[a, b, factor]]
    mid = round((1.0 + factor) / 2, 3)
    parts = []
    r0, r1 = max(a, s0 - 0.3), min(b, s1 + 0.3)
    if r0 - a > 0.05:
        parts.append([a, r0, 1.0])
    if s0 - r0 > 0.05:
        parts.append([r0, s0, mid])
    parts.append([s0, s1, factor])
    if r1 - s1 > 0.05:
        parts.append([s1, r1, mid])
    if b - r1 > 0.05:
        parts.append([r1, b, 1.0])
    return parts


def _out_len(parts) -> float:
    return sum((e - s) / v for s, e, v in parts)


def _set_out_len(parts: list[list[float]], target: float, clip_dur: float,
                 lo_bound: float = 0.05, hi_bound: float | None = None) -> bool:
    """Ajustează porțiunile la viteză normală astfel încât durata de ieșire = target."""
    delta = target - _out_len(parts)
    if abs(delta) < 1e-3:
        return True
    if delta > 0:  # prelungește: întâi finalul, apoi începutul
        hi_b = clip_dur - 0.08 if hi_bound is None else min(clip_dur - 0.08, hi_bound)
        room_end = hi_b - parts[-1][1]
        add = min(delta * parts[-1][2], max(0.0, room_end))
        parts[-1][1] += add
        delta -= add / parts[-1][2]
        if delta > 1e-3:
            room_start = parts[0][0] - lo_bound
            add = min(delta * parts[0][2], max(0.0, room_start))
            parts[0][0] -= add
            delta -= add / parts[0][2]
        return delta < 0.02
    # scurtează: din final, apoi din început, fără a atinge porțiunea lentă centrală
    need = -delta
    for idx in (-1, 0):
        prt = parts[idx]
        avail = (prt[1] - prt[0]) - 0.25
        if avail <= 0:
            continue
        cut = min(need * prt[2], avail)
        if idx == -1:
            prt[1] -= cut
        else:
            prt[0] += cut
        need -= cut / prt[2]
        if need < 1e-3:
            return True
    if need > 1e-3 and len(parts) > 1:
        # ultima soluție: comprimă tot proporțional (scade din porțiunea lentă)
        for prt in parts:
            prt[1] = prt[0] + (prt[1] - prt[0]) * max(0.2, 1 - need / max(_out_len(parts), 1e-6))
        return abs(_out_len(parts) - target) < 0.05
    return need < 0.02


# --------------------------------------------------------------- tranziții

CINEMATIC = ["cut", "fade", "cut", "smoothleft", "cut", "fade", "cut", "smoothright"]
DYNAMIC = ["cut", "cut", "zoomin", "cut", "smoothleft", "cut", "hblur", "cut", "smoothup", "cut"]


def _transition(style: str, i: int, next_slow: bool) -> tuple[str, float]:
    if style == "taieturi":
        return "cut", 0.0
    if style == "fade":
        return "fade", 0.8
    if next_slow:
        return ("fadewhite", 0.3) if style == "dinamic" else ("fade", 0.5)
    name = (DYNAMIC if style == "dinamic" else CINEMATIC)[i % (len(DYNAMIC) if style == "dinamic" else len(CINEMATIC))]
    if name == "cut":
        return "cut", 0.0
    if name == "fade":
        return "fade", 0.6
    return name, (0.35 if style == "dinamic" else 0.55)


# --------------------------------------------------------------- încadrare

def _crop_keys(clip: dict, seg_parts, horizontal: bool) -> list[list[float]]:
    """Keyframe-uri (timp local, poziție 0..1) pentru încadrarea care urmărește acțiunea."""
    an = clip["analysis"]
    fps = an["sample_fps"]
    arr = np.array(an["cx"] if horizontal else an["cy"])
    arr = _smooth(arr, int(fps * 2.5))
    a, b = seg_parts[0][0], seg_parts[-1][1]
    keys = []
    t = a
    while t <= b + 1e-6:
        idx = min(len(arr) - 1, max(0, int(round(t * fps))))
        keys.append([round(t - a, 3), float(arr[idx])])
        t += 0.5
    # limitează viteza de panoramare (max 12% din cadru pe secundă)
    for k in range(1, len(keys)):
        dt = keys[k][0] - keys[k - 1][0]
        lim = 0.12 * dt
        keys[k][1] = float(np.clip(keys[k][1], keys[k - 1][1] - lim, keys[k - 1][1] + lim))
    # centrul acțiunii e ușor deplasat spre centru (încadrare mai sigură)
    return [[t_, round(0.5 + (v - 0.5) * 0.85, 3)] for t_, v in keys]


def _clip_sort_key(c: dict):
    ct = c["info"].get("creation_time")
    try:
        ts = datetime.fromisoformat(ct.replace("Z", "+00:00")).timestamp() if ct else None
    except ValueError:
        ts = None
    return (0, ts, c.get("order", 0)) if ts is not None else (1, 0, c.get("order", 0))


# --------------------------------------------------------------- plan

def build_plan(clips: list[dict], settings: dict, beats: dict | None, preview: bool) -> dict:
    clips = [c for c in clips if c.get("analysis") and c["info"].get("has_video")]
    if not clips:
        raise ValueError("Nu există filmări analizate.")
    s = settings
    warnings: list[str] = []
    out_w, out_h = output_size(s["aspect"], s["resolution"], preview)
    fps = s["fps"]
    scores = score_clips(clips)
    by_id = {c["id"]: c for c in clips}
    seg_len = PACE_LEN[s["pace"]]

    outro_len = s["outro"]["duration"] if s["outro"]["enabled"] else 0.0
    content_target = max(5.0, s["duration"] - outro_len)

    # 1. candidați din toate filmările
    cands = []
    for c in clips:
        cands += _candidates(c, scores[c["id"]], seg_len)
    if not cands:
        raise ValueError("Nu am găsit momente utilizabile (filmări prea întunecate sau neclare?).")

    slow_ratio = {"nu": 0.0, "auto": 0.22, "mult": 0.45}[s["slowmo"]]
    factor = s["slowmo_factor"]

    # 2. selecție după scor, cu diversitate între filmări
    uses: dict[str, int] = {}
    pool = sorted(cands, key=lambda x: -x["score"])
    chosen = []
    est = 0.0
    avg_td = {"taieturi": 0.0, "fade": 0.8, "cinematic": 0.2, "dinamic": 0.1}[s["transitions"]]
    expected_slow_gain = 1 + slow_ratio * (1 / factor - 1) * 0.45
    while pool and est < content_target * 1.15:
        best = max(pool, key=lambda x: x["score"] * (0.82 ** uses.get(x["clip_id"], 0)))
        pool.remove(best)
        chosen.append(best)
        uses[best["clip_id"]] = uses.get(best["clip_id"], 0) + 1
        est += (best["end"] - best["start"]) * expected_slow_gain - avg_td
    if est < content_target * 0.9:
        # prelungește segmentele (material insuficient)
        need = content_target * 1.05 - est
        for seg in chosen:
            if need <= 0:
                break
            dur = by_id[seg["clip_id"]]["info"]["duration"]
            ext = min(need, seg_len * 1.5)
            others = [o for o in chosen if o is not seg and o["clip_id"] == seg["clip_id"]]
            new_a, new_b = max(0.1, seg["start"] - ext * 0.4), min(dur - 0.08, seg["end"] + ext * 0.6)
            for o in others:
                if o["start"] >= seg["end"]:
                    new_b = min(new_b, o["start"] - 0.1)
                if o["end"] <= seg["start"]:
                    new_a = max(new_a, o["end"] + 0.1)
            need -= (new_b - new_a) - (seg["end"] - seg["start"])
            seg["start"], seg["end"] = round(new_a, 3), round(new_b, 3)
        total_src = sum(c["info"]["duration"] for c in clips)
        if need > 1:
            warnings.append(f"Materialul utilizabil este insuficient pentru {s['duration']} s – "
                            "videoclipul va fi mai scurt. Încarcă mai multe filmări sau alege o durată mai mică "
                            f"(total filmări: {total_src:.0f} s).")

    # 3. slow motion pe cele mai spectaculoase faze
    n_slow = int(round(len(chosen) * slow_ratio))
    if slow_ratio > 0 and n_slow == 0 and len(chosen) >= 2:
        n_slow = 1
    for seg in sorted(chosen, key=lambda x: -(x["motion_peak"] + x["score"]))[:n_slow]:
        seg["slow"] = True

    # 4. ordinea
    if s["order"] == "cronologic":
        rank = {c["id"]: k for k, c in enumerate(sorted(clips, key=_clip_sort_key))}
        chosen.sort(key=lambda x: (rank[x["clip_id"]], x["start"]))
    else:
        asc = sorted(chosen, key=lambda x: x["score"])
        if len(asc) >= 3:
            hook = asc.pop(-2)  # a doua cea mai bună fază deschide videoclipul
            chosen = [hook] + asc
        else:
            chosen = asc

    for seg in chosen:
        seg["parts"] = _speed_parts(seg, seg.get("slow", False), factor, s["speed_ramp"])

    # 5. tranziții + linia de timp (+ sincronizare pe beat)
    beat_times = np.array(beats["beats"]) if (beats and s["beat_sync"] and s["music_volume"] > 0
                                                and beats.get("beats")) else None
    if beat_times is not None and len(beat_times) > 1:
        period = float(np.median(np.diff(beat_times)))
    else:
        period = 0.0

    def snap(t: float, lo: float, hi: float) -> float:
        if beat_times is None or period <= 0:
            return t
        cand = beat_times[(beat_times >= lo) & (beat_times <= hi)]
        if len(cand) == 0:
            return t
        return float(cand[np.argmin(np.abs(cand - t))])

    def bounds(seg):
        lo_b, hi_b = 0.05, None
        for o in chosen:
            if o is seg or o["clip_id"] != seg["clip_id"]:
                continue
            if o["start"] >= seg["end"] - 1e-6:
                hi_b = o["start"] - 0.05 if hi_b is None else min(hi_b, o["start"] - 0.05)
            elif o["end"] <= seg["start"] + 1e-6:
                lo_b = max(lo_b, o["end"] + 0.05)
        return lo_b, hi_b

    timeline = []
    t_cut = 0.0
    prev_td = 0.0
    for i, seg in enumerate(chosen):
        if t_cut >= content_target - 0.6:
            break
        nominal = _out_len(seg["parts"])
        nxt_slow = i + 1 < len(chosen) and chosen[i + 1].get("slow", False)
        ttype, td = _transition(s["transitions"], i, nxt_slow)
        target = t_cut + nominal
        last = i == len(chosen) - 1 or target >= content_target - 0.6
        if last:
            goal = min(target, content_target)
            target = snap(goal, goal - period * 1.01, goal + period * 1.01)
        else:
            target = snap(target, t_cut + max(MIN_SRC, nominal * 0.6), t_cut + nominal * 1.5)
        if last and outro_len <= 0:
            ttype, td = "cut", 0.0
        if last and outro_len > 0:
            ttype, td = "fadeblack", 1.0
        length = (target - t_cut) + prev_td / 2 + td / 2
        dur = by_id[seg["clip_id"]]["info"]["duration"]
        ok = _set_out_len(seg["parts"], length, dur, *bounds(seg))
        seg["start"], seg["end"] = seg["parts"][0][0], seg["parts"][-1][1]
        actual = _out_len(seg["parts"])
        if not ok:
            # nu am putut potrivi exact: ajustăm momentul tăieturii
            target = t_cut + actual - prev_td / 2 - td / 2
            length = actual
        if length < max(0.6, prev_td / 2 + td / 2 + 0.3):
            continue
        timeline.append({**seg, "length": round(length, 4), "cut_at": round(target, 4),
                         "transition": {"type": ttype, "duration": td}})
        t_cut = target
        prev_td = td
        if last:
            break

    if not timeline:
        raise ValueError("Nu s-a putut construi montajul.")
    # ultimul segment de conținut trebuie să se lege corect de outro / final
    lastseg = timeline[-1]
    want = ("fadeblack", 1.0) if outro_len > 0 else ("cut", 0.0)
    if (lastseg["transition"]["type"], lastseg["transition"]["duration"]) != want:
        old_td = lastseg["transition"]["duration"]
        lastseg["transition"] = {"type": want[0], "duration": want[1]}
        new_len = lastseg["length"] - old_td / 2 + want[1] / 2
        dur = by_id[lastseg["clip_id"]]["info"]["duration"]
        _set_out_len(lastseg["parts"], new_len, dur, *bounds(lastseg))
        lastseg["length"] = round(_out_len(lastseg["parts"]), 4)
        lastseg["cut_at"] = round(t_cut, 4)

    content_end = timeline[-1]["cut_at"]

    # 6. detalii per segment: stabilizare, expunere, încadrare
    out_ar = out_w / out_h
    for seg in timeline:
        c = by_id[seg["clip_id"]]
        an = c["analysis"]
        sfps = an["sample_fps"]
        a, b = seg["parts"][0][0], seg["parts"][-1][1]
        lo, hi = int(a * sfps), max(int(a * sfps) + 1, int(b * sfps))
        jit = float(np.percentile(np.array(an["jitter"])[lo:hi], 75)) if hi > lo else 0.0
        seg["stabilize"] = s["stabilize"] == "da" or (s["stabilize"] == "auto" and jit > 0.45)
        luma = float(np.mean(np.array(an["luma"])[lo:hi])) if hi > lo else EXPO_TARGET
        gamma = 1.0
        if s["auto_exposure"] and abs(luma - EXPO_TARGET) > 0.05 and 0.02 < luma < 0.98:
            gamma = float(np.clip(math.log(max(luma, 0.02)) / math.log(EXPO_TARGET), 0.7, 1.7))
        seg["exposure"] = {"luma": round(luma, 3), "gamma": round(gamma, 3)}
        src_ar = c["info"]["width"] / c["info"]["height"]
        mode = s["reframe"]
        keep = min(src_ar, out_ar) / max(src_ar, out_ar)
        if abs(src_ar - out_ar) / out_ar < 0.03:
            mode = "none"
        elif mode == "inteligent" and src_ar < 1 < out_ar and keep < 0.5:
            mode = "fundal"  # ar tăia prea mult din imagine (ex: vertical -> orizontal)
        seg["reframe"] = mode
        seg["crop_axis"] = "x" if src_ar > out_ar else "y"
        seg["crop_keys"] = _crop_keys(c, seg["parts"], src_ar > out_ar) if mode == "inteligent" else []
        seg["src_fps"] = c["info"].get("fps", 30)
        seg["slow"] = any(p[2] < 0.99 for p in seg["parts"])
        seg["parts"] = [[round(p0, 4), round(p1, 4), p2] for p0, p1, p2 in seg["parts"]]
        if seg["slow"] and seg["src_fps"] * min(p[2] for p in seg["parts"]) < fps * 0.8:
            seg["interpolate"] = True

    if s["resolution"] == "2160" and not preview:
        low = [c["name"] for c in clips if min(c["info"]["width"], c["info"]["height"]) < 2000]
        if low:
            warnings.append("Unele filmări nu sunt 4K (" + ", ".join(low[:3]) + "); exportul 4K le va mări, "
                            "fără detalii suplimentare reale.")
    if any(seg.get("interpolate") for seg in timeline):
        warnings.append("Unele filmări au sub 60 cadre/s: slow motion-ul folosește cadre interpolate. "
                        "Pentru slow motion perfect, filmează la 60, 120 sau 240 cadre/s.")

    total = content_end + outro_len
    return {
        "width": out_w, "height": out_h, "fps": fps, "preview": preview,
        "segments": timeline,
        "outro": {"enabled": outro_len > 0, "length": round(outro_len + 0.5, 4) if outro_len > 0 else 0,
                  "start": round(content_end - 0.5, 4)} if outro_len > 0 else {"enabled": False},
        "content_end": round(content_end, 4),
        "total_duration": round(total, 3),
        "bpm": beats.get("bpm") if beats else None,
        "beat_synced": beat_times is not None,
        "warnings": warnings,
    }
