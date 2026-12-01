"""Setările unui montaj + interpretarea descrierii în limbaj natural (română).

Interpretarea este deterministă (reguli + cuvinte-cheie), rulează local, gratuit,
și îți arată exact ce a înțeles, ca să poți corecta manual orice setare.
"""
from __future__ import annotations

import copy
import re
import unicodedata

DEFAULTS: dict = {
    "prompt": "",
    "duration": 60,            # secunde, 15..600
    "aspect": "9:16",          # 9:16 | 16:9 | 4:5 | 1:1
    "resolution": "1080",      # 1080 (Full HD) | 2160 (4K)
    "fps": 30,
    "pace": "echilibrat",      # dinamic | echilibrat | calm
    "grade": "cinematic",      # cinematic | natural | vibrant | cald | rece | alb-negru | vintage | dramatic
    "auto_exposure": True,
    "vignette": False,
    "stabilize": "auto",       # auto | da | nu
    "slowmo": "auto",          # nu | auto | mult
    "slowmo_factor": 0.5,
    "speed_ramp": True,
    "transitions": "cinematic",  # cinematic | dinamic | taieturi | fade
    "order": "cronologic",     # cronologic | intensitate
    "reframe": "inteligent",   # inteligent | fundal
    "beat_sync": True,
    "music_volume": 0.75,
    "ambient_volume": 0.55,
    "intro": {"enabled": True, "title": "CULTURĂ OVALĂ", "subtitle": "", "duration": 3.5},
    "outro": {"enabled": True, "text": "CULTURĂ OVALĂ", "subtext": "", "duration": 3.5},
    "logo": {"enabled": True, "position": "dreapta-sus", "opacity": 0.85, "size": 0.13},
    "watermark": {"text": "", "position": "stanga-jos"},
}

ASPECTS = {"9:16": (9, 16), "16:9": (16, 9), "4:5": (4, 5), "1:1": (1, 1)}


def output_size(aspect: str, resolution: str, preview: bool = False) -> tuple[int, int]:
    """Dimensiunea de ieșire (lățime, înălțime), cu latura scurtă 1080/2160 (sau 540 la previzualizare)."""
    aw, ah = ASPECTS.get(aspect, (16, 9))
    short = 540 if preview else (2160 if str(resolution) == "2160" else 1080)
    if aw >= ah:
        h = short
        w = int(round(h * aw / ah / 2)) * 2
    else:
        w = short
        h = int(round(w * ah / aw / 2)) * 2
    return w, h


def _deep_merge(base: dict, upd: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (upd or {}).items():
        if k not in DEFAULTS:
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            for kk, vv in v.items():
                if kk in DEFAULTS[k]:
                    out[k][kk] = vv
        else:
            out[k] = v
    return out


def _f(v, lo, hi, default):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return default


def normalize(s: dict | None) -> dict:
    out = _deep_merge(DEFAULTS, s or {})
    out["duration"] = int(_f(out["duration"], 15, 600, 60))
    if out["aspect"] not in ASPECTS:
        out["aspect"] = DEFAULTS["aspect"]
    out["resolution"] = "2160" if str(out["resolution"]) in ("2160", "4k", "4K") else "1080"
    out["fps"] = 60 if int(_f(out["fps"], 24, 60, 30)) >= 50 else (25 if int(_f(out["fps"], 24, 60, 30)) == 25 else 30)
    for key, allowed in (("pace", ("dinamic", "echilibrat", "calm")),
                         ("grade", ("cinematic", "natural", "vibrant", "cald", "rece", "alb-negru", "vintage", "dramatic")),
                         ("stabilize", ("auto", "da", "nu")),
                         ("slowmo", ("nu", "auto", "mult")),
                         ("transitions", ("cinematic", "dinamic", "taieturi", "fade")),
                         ("order", ("cronologic", "intensitate")),
                         ("reframe", ("inteligent", "fundal"))):
        if out[key] not in allowed:
            out[key] = DEFAULTS[key]
    out["slowmo_factor"] = _f(out["slowmo_factor"], 0.25, 0.8, 0.5)
    out["music_volume"] = _f(out["music_volume"], 0, 1, 0.75)
    out["ambient_volume"] = _f(out["ambient_volume"], 0, 1, 0.55)
    for k in ("auto_exposure", "vignette", "speed_ramp", "beat_sync"):
        out[k] = bool(out[k])
    out["intro"]["duration"] = _f(out["intro"]["duration"], 2, 8, 3.5)
    out["outro"]["duration"] = _f(out["outro"]["duration"], 2, 8, 3.5)
    out["logo"]["opacity"] = _f(out["logo"]["opacity"], 0.1, 1, 0.85)
    out["logo"]["size"] = _f(out["logo"]["size"], 0.05, 0.3, 0.13)
    for blk, keys in (("intro", ("title", "subtitle")), ("outro", ("text", "subtext")), ("watermark", ("text",))):
        for k in keys:
            out[blk][k] = str(out[blk][k] or "")[:80]
    out["prompt"] = str(out["prompt"] or "")[:2000]
    return out


# ---------------------------------------------------------------- limbaj natural

def _plain(text: str) -> str:
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return t.replace("ş", "s").replace("ţ", "t")


def _has(t: str, *words: str) -> bool:
    return any(re.search(r"(?<![a-z])" + w, t) for w in words)


NUM_WORDS = {"un": 1, "unu": 1, "o": 1, "doua": 2, "doi": 2, "trei": 3, "patru": 4, "cinci": 5,
             "sase": 6, "sapte": 7, "opt": 8, "noua": 9, "zece": 10, "cincisprezece": 15,
             "douazeci": 20, "treizeci": 30, "patruzeci": 40, "patruzeci si cinci": 45,
             "cincizeci": 50, "saizeci": 60, "nouazeci": 90, "jumatate": 0.5}


def _num(s: str) -> float | None:
    s = s.strip().replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return NUM_WORDS.get(s)


def interpret(prompt: str, current: dict | None = None) -> tuple[dict, list[str]]:
    """Transformă o descriere în setări. Returnează (setări, explicații)."""
    s = normalize(current or {})
    s["prompt"] = prompt
    notes: list[str] = []
    raw = prompt or ""
    t = _plain(raw)
    if not t.strip():
        return s, ["Nu ai scris nicio descriere – folosesc setările curente."]

    # --- durată
    num = r"(\d+(?:[.,]\d+)?|un|unu|o|doua|doi|trei|patru|cinci|sase|sapte|opt|noua|zece|cincisprezece|douazeci|treizeci|patruzeci|cincizeci|saizeci|nouazeci)"
    dur = None
    m = re.search(num + r"\s*(?:minute|minut|min)\b(?:\s*(?:si)?\s*" + num + r"\s*(?:de\s*)?(?:secunde|sec|s)\b)?", t)
    if m:
        dur = (_num(m.group(1)) or 0) * 60 + ((_num(m.group(2)) or 0) if m.group(2) else 0)
    elif re.search(r"jumatate de minut", t):
        dur = 30
    else:
        m = re.search(num + r"\s*(?:de\s*)?(?:secunde|secunda|sec|s)\b", t)
        if m:
            dur = _num(m.group(1))
    if dur:
        s["duration"] = int(max(15, min(600, dur)))
        notes.append(f"Durată: {s['duration']} secunde.")

    # --- format
    if _has(t, "vertical", "tiktok", "reels", "reel", "story", "stories", "shorts", "9:16", "9/16"):
        s["aspect"] = "9:16"; notes.append("Format vertical 9:16 (TikTok/Reels/Shorts).")
    elif _has(t, "orizontal", "youtube", "16:9", "16/9", "landscape", "televizor"):
        s["aspect"] = "16:9"; notes.append("Format orizontal 16:9 (YouTube).")
    elif _has(t, "4:5", "4/5", "portret", "feed"):
        s["aspect"] = "4:5"; notes.append("Format 4:5 (feed Instagram/Facebook).")
    elif _has(t, "patrat", "1:1", "1/1"):
        s["aspect"] = "1:1"; notes.append("Format pătrat 1:1.")

    # --- rezoluție / fps
    if _has(t, "4k", "2160", "ultra hd", "uhd"):
        s["resolution"] = "2160"; notes.append("Export 4K.")
    elif _has(t, "full hd", "1080", "fhd"):
        s["resolution"] = "1080"; notes.append("Export Full HD.")
    if _has(t, "60 ?fps", "60 de cadre", "60p"):
        s["fps"] = 60; notes.append("60 de cadre pe secundă.")

    # --- ritm / stil
    if _has(t, "energic", "dinamic", "rapid", "alert", "agresiv", "hype", "exploziv", "ritm alert"):
        s["pace"] = "dinamic"; s["transitions"] = "dinamic"; notes.append("Ritm dinamic, tăieturi rapide.")
    elif _has(t, "calm", "linistit", "lent", "contemplativ", "relaxat", "documentar"):
        s["pace"] = "calm"; s["transitions"] = "fade"; notes.append("Ritm calm, tranziții line.")
    if _has(t, "epic", "cinematic", "cinematografic", "film"):
        s["grade"] = "cinematic"; notes.append("Aspect cinematografic.")
    if _has(t, "dramatic", "intens", "emotionant", "emotie"):
        s["grade"] = "dramatic"; s["vignette"] = True; notes.append("Ton dramatic, contrast puternic, vignetare.")

    # --- culori
    for words, grade, label in (
        (("alb-negru", "alb negru", "alb si negru", "monocrom", "black and white"), "alb-negru", "alb-negru"),
        (("vintage", "retro", "nostalgic", "de epoca"), "vintage", "vintage"),
        (("culori calde", "cald", "auriu", "apus"), "cald", "tonuri calde"),
        (("culori reci", "rece", "albastrui"), "rece", "tonuri reci"),
        (("vibrant", "culori vii", "saturat", "intense"), "vibrant", "culori vii"),
        (("natural", "realist", "fara filtr", "culori reale"), "natural", "culori naturale"),
    ):
        if _has(t, *words):
            s["grade"] = grade; notes.append(f"Color grading: {label}.")
            break
    if _has(t, "vignet", "margini intunecate"):
        s["vignette"] = True
    if _has(t, "fara corectie", "nu corecta"):
        s["auto_exposure"] = False; notes.append("Fără corecție automată a expunerii.")

    # --- slow motion / speed ramp
    if _has(t, "fara slow", "fara incetinitor", "fara reluari lente", "viteza normala"):
        s["slowmo"] = "nu"; s["speed_ramp"] = False; notes.append("Fără slow motion.")
    elif _has(t, "mult slow", "multe slow", "mult incetinitor", "multe reluari", "foarte lent", "super slow"):
        s["slowmo"] = "mult"; notes.append("Mult slow motion pe fazele importante.")
    elif _has(t, "slow", "incetinitor", "reluare lent", "reluari lent"):
        s["slowmo"] = "auto"; notes.append("Slow motion pe cele mai bune faze.")
    if _has(t, "speed ramp", "accelerat", "rampa", "variatii de viteza"):
        s["speed_ramp"] = True; notes.append("Speed ramping activ.")
    if _has(t, "super slow", "foarte lent"):
        s["slowmo_factor"] = 0.35

    # --- tranziții
    if _has(t, "fara tranzit", "taieturi simple", "doar taieturi", "cut-uri", "taieturi seci"):
        s["transitions"] = "taieturi"; notes.append("Doar tăieturi, fără efecte de tranziție.")
    elif _has(t, "fade", "estompar", "dizolv"):
        s["transitions"] = "fade"; notes.append("Tranziții cu estompare (fade).")
    elif _has(t, "tranzitii dinamice", "tranzitii rapide", "whip", "glisare"):
        s["transitions"] = "dinamic"; notes.append("Tranziții dinamice.")

    # --- ordine
    if _has(t, "cronologic", "ordinea meciului", "in ordine"):
        s["order"] = "cronologic"; notes.append("Ordine cronologică.")
    elif _has(t, "crescendo", "cele mai bune la final", "intensitate crescatoare", "climax"):
        s["order"] = "intensitate"; notes.append("Intensitate crescătoare, cele mai bune faze la final.")

    # --- încadrare
    if _has(t, "fundal estompat", "fundal blurat", "blur", "fara decupare", "tot cadrul"):
        s["reframe"] = "fundal"; notes.append("Cadrul întreg, pe fundal estompat.")
    elif _has(t, "urmareste actiunea", "decupare inteligenta", "centreaza"):
        s["reframe"] = "inteligent"; notes.append("Încadrare inteligentă, urmărește acțiunea.")

    # --- stabilizare
    if _has(t, "fara stabiliz", "nu stabiliz"):
        s["stabilize"] = "nu"; notes.append("Fără stabilizare.")
    elif _has(t, "stabiliz", "tremur", "fara miscari"):
        s["stabilize"] = "da"; notes.append("Stabilizare pe toate cadrele.")

    # --- sunet
    if _has(t, "fara muzica", "doar sunetul original", "doar atmosfer", "doar sunet original"):
        s["music_volume"] = 0.0; s["ambient_volume"] = 1.0; s["beat_sync"] = False
        notes.append("Fără muzică, doar sunetul original.")
    elif _has(t, "doar muzica", "fara sunet original", "fara atmosfer", "fara zgomot"):
        s["ambient_volume"] = 0.0; s["music_volume"] = 0.9; notes.append("Doar muzică, fără sunetul original.")
    elif _has(t, "atmosfer", "public", "galerie", "suporteri", "sunetul original", "sunet original", "fluier"):
        s["ambient_volume"] = 0.85; s["music_volume"] = min(s["music_volume"], 0.6)
        notes.append("Atmosfera originală (publicul, impacturile) se aude puternic.")
    if _has(t, "pe ritm", "pe beat", "sincron", "pe muzica"):
        s["beat_sync"] = True; notes.append("Tăieturi sincronizate cu bătăile muzicii.")
    if _has(t, "fara sincron"):
        s["beat_sync"] = False

    # --- intro/outro/logo/text (textul între ghilimele se păstrează exact)
    def quoted(after: str) -> str | None:
        m2 = re.search(after + r"[^\"„“”'«»]{0,25}[\"„“”'«]([^\"„“”'«»]{1,80})[\"“”'»]", raw, re.IGNORECASE)
        return m2.group(1).strip() if m2 else None

    title = quoted(r"titl(?:ul|u)?") or quoted(r"intro")
    if title:
        s["intro"]["enabled"] = True; s["intro"]["title"] = title; notes.append(f"Titlu intro: „{title}”.")
    sub = quoted(r"subtitlu") or quoted(r"subtitlul")
    if sub:
        s["intro"]["subtitle"] = sub; notes.append(f"Subtitlu intro: „{sub}”.")
    outro = quoted(r"(?:outro|final|incheiere|încheiere)")
    if outro:
        s["outro"]["enabled"] = True; s["outro"]["text"] = outro; notes.append(f"Text final: „{outro}”.")
    wm = quoted(r"watermark")
    if wm:
        s["watermark"]["text"] = wm; notes.append(f"Watermark text: „{wm}”.")
    if _has(t, "fara intro"):
        s["intro"]["enabled"] = False; notes.append("Fără intro.")
    if _has(t, "fara outro", "fara final"):
        s["outro"]["enabled"] = False; notes.append("Fără outro.")
    if _has(t, "fara logo", "fara sigla"):
        s["logo"]["enabled"] = False; notes.append("Fără logo.")

    if not notes:
        notes.append("Nu am recunoscut instrucțiuni specifice – păstrez setările curente. "
                     "Exemplu: „Reels de 45 de secunde, dramatic, mult slow motion, să se audă publicul”.")
    return normalize(s), notes
