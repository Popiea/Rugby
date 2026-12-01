"""Motorul de randare (FFmpeg).

Etape:
  A. fiecare segment din plan devine un clip intermediar de calitate înaltă:
     tăiere precisă -> (HDR->SDR) -> stabilizare (vidstab, 2 treceri) ->
     încadrare inteligentă / fundal estompat -> slow motion / speed ramp ->
     corecție expunere -> color grading -> durată exactă la nivel de cadru
  B. segmentele se unesc cu tranziții (xfade + acrossfade), pe blocuri
  C. trecerea finală: titluri animate, logo, watermark, outro, muzică +
     atmosfera originală, normalizare loudness (-14 LUFS), export MP4 H.264
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import shutil
import threading
from pathlib import Path
from typing import Callable, Optional

from .media import Cancelled, find_font, make_thumbnail, probe, run_ffmpeg

TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
           "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")

GRADES = {
    "natural": "eq=contrast=1.04:saturation=1.08",
    "cinematic": ("eq=contrast=1.07:saturation=1.06,"
                  "colorbalance=rs=-0.05:gs=-0.01:bs=0.07:rh=0.06:gh=0.01:bh=-0.06,"
                  "curves=all='0/0.02 0.25/0.21 0.5/0.5 0.75/0.8 1/0.98'"),
    "vibrant": "vibrance=intensity=0.35,eq=contrast=1.06:saturation=1.12",
    "cald": "colortemperature=temperature=5200:mix=0.7,eq=contrast=1.05:saturation=1.08",
    "rece": "colortemperature=temperature=8200:mix=0.7,eq=contrast=1.05",
    "alb-negru": "hue=s=0,eq=contrast=1.22,curves=all='0/0 0.3/0.24 0.7/0.78 1/1'",
    "vintage": "curves=preset=vintage,eq=saturation=0.85:contrast=1.03",
    "dramatic": ("eq=contrast=1.2:saturation=0.92,"
                 "colorbalance=rs=-0.04:bs=0.05:rh=0.05:bh=-0.04,"
                 "curves=all='0/0 0.2/0.13 0.5/0.48 0.8/0.86 1/1'"),
}

TITLE_FONT = None
TEXT_FONT = None


def fonts():
    global TITLE_FONT, TEXT_FONT
    if TITLE_FONT is None:
        TITLE_FONT = find_font("InterDisplay-Black.otf", "Inter-Black.otf", "InterDisplay-ExtraBold.otf",
                               "Inter-ExtraBold.otf", "DejaVuSans-Bold.ttf")
        TEXT_FONT = find_font("Inter-Medium.otf", "InterDisplay-Medium.otf", "Inter-Regular.otf",
                              "DejaVuSans.ttf")
    return TITLE_FONT, TEXT_FONT


def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def _lerp_expr(keys: list[list[float]], lo: float, hi: float) -> str:
    """Expresie FFmpeg (funcție de t) care interpolează liniar între keyframe-uri."""
    vals = [(t, lo + (hi - lo) * v) for t, v in keys]
    if not vals:
        return str(int((lo + hi) / 2))
    expr = f"{vals[-1][1]:.1f}"
    for i in range(len(vals) - 2, -1, -1):
        t0, v0 = vals[i]
        t1, v1 = vals[i + 1]
        dt = max(t1 - t0, 1e-3)
        seg = f"{v0:.1f}+({v1 - v0:.1f})*(t-{t0:.3f})/{dt:.3f}"
        expr = f"if(lt(t\\,{t1:.3f})\\,{seg}\\,{expr})"
    return f"clip({expr}\\,{min(lo, hi):.1f}\\,{max(lo, hi):.1f})".replace("\\,", ",")


def _atempo(speed: float) -> str:
    parts = []
    s = speed
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    parts.append(f"atempo={s:.4f}")
    return ",".join(parts)


class Renderer:
    def __init__(self, project_dir: Path, project: dict, plan: dict, settings: dict,
                 on_progress: Callable[[float, str], None], cancel: threading.Event):
        self.pdir = Path(project_dir)
        self.project = project
        self.plan = plan
        self.s = settings
        self.on_progress = on_progress
        self.cancel = cancel
        self.preview = plan["preview"]
        self.W, self.H, self.FPS = plan["width"], plan["height"], plan["fps"]
        self.clips = {c["id"]: c for c in project["clips"]}
        tag = "preview" if self.preview else "export"
        self.work = self.pdir / "work" / f"{tag}_{os.getpid()}_{threading.get_ident()}"
        self.work.mkdir(parents=True, exist_ok=True)
        cpus = os.cpu_count() or 2
        self.parallel = max(1, min(3, cpus // 2))
        self.threads = max(1, cpus // self.parallel)
        self._prog: dict[str, float] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ progres
    def _report(self, key: str, value: float, weight_map: dict[str, float], label: str):
        with self._lock:
            self._prog[key] = value
            total = sum(weight_map[k] * self._prog.get(k, 0.0) for k in weight_map)
        self.on_progress(min(0.999, total), label)

    def _check(self):
        if self.cancel.is_set():
            raise Cancelled()

    # ------------------------------------------------------------ codare
    def _venc(self, final: bool = False) -> list[str]:
        if self.preview:
            return ["-c:v", "libx264", "-preset", "ultrafast" if not final else "veryfast",
                    "-crf", "26" if final else "18", "-pix_fmt", "yuv420p", "-threads", str(self.threads)]
        if final:
            big = self.W * self.H > 2_500_000
            return ["-c:v", "libx264", "-preset", "faster" if big else "medium",
                    "-crf", "19" if big else "18", "-profile:v", "high",
                    "-level:v", "5.1" if big else "4.2", "-pix_fmt", "yuv420p",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "13", "-pix_fmt", "yuv420p",
                "-threads", str(self.threads)]

    # ------------------------------------------------------------ etapa A
    def _segment(self, idx: int, seg: dict, weights: dict) -> Path:
        self._check()
        clip = self.clips[seg["clip_id"]]
        info = clip["info"]
        src = str(self.pdir / "uploads" / clip["file"])
        out = self.work / f"seg_{idx:03d}.mkv"
        parts = seg["parts"]
        a0, a1 = parts[0][0], parts[-1][1]
        span = a1 - a0
        sw, sh = info["width"], info["height"]
        out_ar = self.W / self.H
        mode = seg["reframe"]

        # rezoluția de lucru: nu mai mare decât e nevoie
        if mode == "inteligent":
            if seg["crop_axis"] == "x":
                cw_src, ch_src = sh * out_ar, sh
            else:
                cw_src, ch_src = sw, sw / out_ar
            ws = min(1.0, max(self.W / cw_src, self.H / ch_src))
        elif mode == "fundal":
            ws = min(1.0, max(min(self.W / sw, self.H / sh), 0.25))
        else:
            ws = min(1.0, max(self.W / sw, self.H / sh))
        ww, wh = _even(sw * ws), _even(sh * ws)

        pre = []
        if info.get("hdr"):
            pre.append(TONEMAP)
        pre.append(f"scale={ww}:{wh}:flags=bicubic,setsar=1")
        pre_chain = ",".join(pre)
        key = f"seg{idx}"
        stab = seg.get("stabilize")
        inp = ["-ss", f"{a0:.3f}", "-t", f"{span + 0.3:.3f}", "-i", src]

        if stab:
            trf = f"seg_{idx:03d}.trf"
            run_ffmpeg([*inp, "-an", "-vf", f"{pre_chain},vidstabdetect=shakiness=6:accuracy=9:result={trf}",
                        "-f", "null", "-"], cwd=self.work, expected_duration=span,
                       on_progress=lambda p: self._report(key, p * 0.4, weights, "Stabilizare"),
                       cancel_event=self.cancel)

        v = [pre_chain]
        if stab:
            v.append(f"vidstabtransform=input=seg_{idx:03d}.trf:smoothing=12:optzoom=1:interpol=bicubic")

        graph = []
        if mode == "inteligent":
            if seg["crop_axis"] == "x":
                cw, ch = _even(wh * out_ar), wh
                cw = min(cw, ww)
                # poziție = centru*lățime - cw/2, limitată la cadru
                keys = [[t, v_ * ww - cw / 2] for t, v_ in seg["crop_keys"]]
                xexpr = _lerp_expr([[t, (x) / max(ww - cw, 1)] for t, x in keys], 0, max(ww - cw, 0))
                v.append(f"crop={cw}:{ch}:x='{xexpr}':y=0")
            else:
                cw, ch = ww, _even(ww / out_ar)
                ch = min(ch, wh)
                keys = [[t, v_ * wh - ch / 2] for t, v_ in seg["crop_keys"]]
                yexpr = _lerp_expr([[t, y / max(wh - ch, 1)] for t, y in keys], 0, max(wh - ch, 0))
                v.append(f"crop={cw}:{ch}:x=0:y='{yexpr}'")
            v.append(f"scale={self.W}:{self.H}:flags=lanczos,setsar=1")
            graph.append(f"[0:v]{','.join(v)}[base]")
        elif mode == "fundal":
            graph.append(f"[0:v]{','.join(v)},split[bgs][fgs]")
            graph.append(f"[bgs]scale={_even(self.W / 6)}:{_even(self.H / 6)}:force_original_aspect_ratio=increase,"
                         f"crop={_even(self.W / 6)}:{_even(self.H / 6)},gblur=sigma=6,eq=brightness=-0.09:saturation=0.85,"
                         f"scale={self.W}:{self.H}:flags=bicubic,setsar=1[bg]")
            graph.append(f"[fgs]scale={self.W}:{self.H}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[fg]")
            graph.append("[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[base]")
        else:
            v.append(f"scale={self.W}:{self.H}:flags=lanczos,setsar=1")
            graph.append(f"[0:v]{','.join(v)}[base]")

        # viteze (slow motion / speed ramp)
        nparts = len(parts)
        if nparts == 1 and abs(parts[0][2] - 1) < 1e-3:
            graph.append(f"[base]trim=start=0:end={span:.4f},setpts=PTS-STARTPTS,fps={self.FPS}[spd]")
        else:
            outs = "".join(f"[p{k}]" for k in range(nparts))
            graph.append(f"[base]split={nparts}{outs}")
            for k, (p0, p1, sp) in enumerate(parts):
                chain = f"[p{k}]trim=start={p0 - a0:.4f}:end={p1 - a0:.4f},setpts=(PTS-STARTPTS)/{sp:.4f}"
                if sp < 0.99 and seg.get("src_fps", 30) * sp < self.FPS * 0.8:
                    chain += f",framerate=fps={self.FPS}:interp_start=0:interp_end=255:scene=100"
                else:
                    chain += f",fps={self.FPS}"
                graph.append(chain + f"[q{k}]")
            graph.append("".join(f"[q{k}]" for k in range(nparts)) + f"concat=n={nparts}:v=1:a=0[spd]")

        # culoare
        look = []
        g = seg.get("exposure", {}).get("gamma", 1.0)
        if abs(g - 1.0) > 0.01:
            look.append(f"eq=gamma={g:.3f}")
        look.append(GRADES.get(self.s["grade"], GRADES["natural"]))
        if self.s.get("vignette") or self.s["grade"] == "dramatic":
            look.append("vignette=angle=PI/5")
        nframes = max(1, int(round(seg["length"] * self.FPS)))
        look.append(f"format=yuv420p,tpad=stop_mode=clone:stop_duration=3,trim=end_frame={nframes},setpts=PTS-STARTPTS")
        graph.append(f"[spd]{','.join(look)}[vout]")

        # sunet original (atmosfera)
        out_len = nframes / self.FPS
        if info.get("has_audio"):
            graph.append("[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a0]")
            if nparts == 1 and abs(parts[0][2] - 1) < 1e-3:
                graph.append(f"[a0]atrim=start=0:end={span:.4f},asetpts=PTS-STARTPTS[asp]")
            else:
                outs = "".join(f"[ap{k}]" for k in range(nparts))
                graph.append(f"[a0]asplit={nparts}{outs}")
                for k, (p0, p1, sp) in enumerate(parts):
                    vol = "" if sp > 0.99 else f",volume={0.55 + 0.45 * sp:.2f}"
                    graph.append(f"[ap{k}]atrim=start={p0 - a0:.4f}:end={p1 - a0:.4f},asetpts=PTS-STARTPTS,"
                                 f"{_atempo(sp)}{vol}[aq{k}]")
                graph.append("".join(f"[aq{k}]" for k in range(nparts)) + f"concat=n={nparts}:v=0:a=1[asp]")
            graph.append(f"[asp]apad,atrim=end={out_len:.4f},afade=t=in:d=0.04,"
                         f"afade=t=out:st={max(0, out_len - 0.05):.4f}:d=0.05[aout]")
            amap = ["-map", "[aout]"]
            extra_in = []
        else:
            extra_in = ["-f", "lavfi", "-t", f"{out_len:.4f}", "-i", "anullsrc=r=48000:cl=stereo"]
            amap = ["-map", "1:a"]

        script = self.work / f"seg_{idx:03d}.fg"
        script.write_text(";\n".join(graph))
        run_ffmpeg([*inp, *extra_in, "-filter_complex_script", script.name, "-map", "[vout]", *amap,
                    *self._venc(), "-r", str(self.FPS), "-c:a", "pcm_s16le", "-ar", "48000", out.name],
                   cwd=self.work, expected_duration=out_len,
                   on_progress=lambda p: self._report(key, (0.4 if stab else 0) + p * (0.6 if stab else 1.0),
                                                      weights, "Montaj segmente"),
                   cancel_event=self.cancel)
        self._report(key, 1.0, weights, "Montaj segmente")
        return out

    # ------------------------------------------------------------ outro
    def _outro(self, still: Path, weights: dict) -> Path:
        o = self.plan["outro"]
        L = o["length"]
        n = int(round(L * self.FPS))
        tf, xf = fonts()
        out = self.work / "outro.mkv"
        W, H = self.W, self.H
        base = min(W, H)
        g = [f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,"
             f"gblur=sigma={base / 40:.1f},eq=brightness=-0.22:saturation=0.7,"
             f"zoompan=z='1+0.0006*on':d={n}:s={W}x{H}:fps={self.FPS},format=yuv420p[bg]"]
        last = "bg"
        logo = self.project.get("logo")
        has_logo = bool(logo and self.s["logo"]["enabled"])
        inputs = ["-loop", "1", "-t", f"{L + 0.2:.3f}", "-i", still.name]
        text_y = "h*0.5"
        if has_logo:
            lp = str(self.pdir / "uploads" / logo["file"])
            inputs += ["-loop", "1", "-t", f"{L + 0.2:.3f}", "-i", lp]
            lsz = _even(base * 0.34)
            g.append(f"[1:v]scale={lsz}:-2,format=rgba,fade=t=in:st=0.5:d=0.7:alpha=1[lg]")
            g.append(f"[{last}][lg]overlay=(W-w)/2:H*0.5-h-{base * 0.02:.0f}:shortest=1[v1]")
            last = "v1"
            text_y = f"h*0.5+{base * 0.04:.0f}"
        txt = self.s["outro"]["text"].strip()
        sub = self.s["outro"]["subtext"].strip()
        fs = base * 0.075
        if txt:
            fs = min(fs, W * 0.88 / max(1, len(txt) * 0.62))
            (self.work / "outro_t.txt").write_text(txt)
            ystart = f"{text_y}" if has_logo else f"(h-th)/2-{base * 0.03:.0f}"
            g.append(f"[{last}]drawtext=fontfile='{tf}':textfile=outro_t.txt:expansion=none:fontsize={fs:.0f}:"
                     f"fontcolor=white:x=(w-tw)/2:y='{ystart}+{base * 0.03:.0f}*max(0\\,1-(t-0.8)/0.6)':"
                     f"alpha='clip((t-0.8)/0.6\\,0\\,1)'[v2]")
            last = "v2"
        if sub:
            (self.work / "outro_s.txt").write_text(sub)
            sy = f"{text_y}+{fs * 1.5:.0f}" if has_logo else f"(h)/2+{fs * 0.8:.0f}"
            g.append(f"[{last}]drawtext=fontfile='{xf}':textfile=outro_s.txt:expansion=none:fontsize={base * 0.036:.0f}:"
                     f"fontcolor=0xF2C14E:x=(w-tw)/2:y='{sy}':alpha='clip((t-1.2)/0.6\\,0\\,1)'[v3]")
            last = "v3"
        g.append(f"[{last}]trim=end_frame={n},setpts=PTS-STARTPTS[vout]")
        script = self.work / "outro.fg"
        script.write_text(";\n".join(g))
        run_ffmpeg([*inputs, "-f", "lavfi", "-t", f"{n / self.FPS:.4f}", "-i", "anullsrc=r=48000:cl=stereo",
                    "-filter_complex_script", script.name, "-map", "[vout]", "-map", f"{2 if has_logo else 1}:a",
                    *self._venc(), "-r", str(self.FPS), "-c:a", "pcm_s16le", out.name],
                   cwd=self.work, expected_duration=L,
                   on_progress=lambda p: self._report("outro", p, weights, "Outro"), cancel_event=self.cancel)
        return out

    # ------------------------------------------------------------ etapa B
    @staticmethod
    def _join_graph(n: int, lengths: list[float], trans: list[dict], vin, ain, vout: str, aout: str) -> list[str]:
        """Lanț de tranziții între n intrări. trans[i] = tranziția dintre i și i+1."""
        g = []
        # aceeași bază de timp pe toate intrările (altfel xfade refuză după un concat)
        for i in range(n):
            g.append(f"{vin(i)}settb=AVTB,setpts=PTS-STARTPTS[tb{i}]")
        vin = lambda i: f"[tb{i}]"  # noqa: E731
        cur_v, cur_a = vin(0), ain(0)
        acc = lengths[0]
        for i in range(1, n):
            t = trans[i - 1]
            nv, na = (vout, aout) if i == n - 1 else (f"vj{i}", f"aj{i}")
            if t["type"] == "cut" or t["duration"] <= 0:
                g.append(f"{cur_v}{vin(i)}concat=n=2:v=1:a=0[{nv}]")
                g.append(f"{cur_a}{ain(i)}concat=n=2:v=0:a=1[{na}]")
                acc += lengths[i]
            else:
                d = t["duration"]
                off = acc - d
                g.append(f"{cur_v}{vin(i)}xfade=transition={t['type']}:duration={d:.3f}:offset={off:.4f}[{nv}]")
                g.append(f"{cur_a}{ain(i)}acrossfade=d={d:.3f}:c1=tri:c2=tri[{na}]")
                acc += lengths[i] - d
            cur_v, cur_a = f"[{nv}]", f"[{na}]"
        if n == 1:
            g.append(f"{cur_v}null[{vout}]")
            g.append(f"{cur_a}anull[{aout}]")
        return g

    def _block(self, files: list[Path], lengths: list[float], trans: list[dict], name: str,
               weights: dict, key: str) -> Path:
        out = self.work / name
        g = self._join_graph(len(files), lengths, trans, lambda i: f"[{i}:v]", lambda i: f"[{i}:a]", "vout", "aout")
        script = self.work / (name + ".fg")
        script.write_text(";\n".join(g))
        ins = []
        for f in files:
            ins += ["-i", f.name]
        total = sum(lengths) - sum(t["duration"] for t in trans)
        run_ffmpeg([*ins, "-filter_complex_script", script.name, "-map", "[vout]", "-map", "[aout]",
                    *self._venc(), "-r", str(self.FPS), "-c:a", "pcm_s16le", out.name],
                   cwd=self.work, expected_duration=total,
                   on_progress=lambda p: self._report(key, p, weights, "Tranziții"), cancel_event=self.cancel)
        return out

    # ------------------------------------------------------------ etapa C
    def _final(self, pieces: list[Path], lengths: list[float], trans: list[dict], dest: Path, weights: dict):
        W, H = self.W, self.H
        base = min(W, H)
        tf, xf = fonts()
        total = sum(lengths) - sum(t["duration"] for t in trans)
        ins = []
        for p in pieces:
            ins += ["-i", p.name]
        n = len(pieces)
        g = self._join_graph(n, lengths, trans, lambda i: f"[{i}:v]", lambda i: f"[{i}:a]", "vj", "aj")
        last = "vj"
        idx_next = n
        # intro: titlu animat peste primele secunde
        intro = self.s["intro"]
        if intro["enabled"] and (intro["title"].strip() or intro["subtitle"].strip()):
            D = min(intro["duration"], max(2.0, total * 0.4))
            g.append(f"[{last}]drawbox=x=0:y=0:w=iw:h=ih:color=black@0.32:t=fill:enable='lt(t,{D:.2f})'[ib]")
            last = "ib"
            title = intro["title"].strip()
            fs = base * 0.1
            if title:
                fs = min(fs, W * 0.88 / max(1, len(title) * 0.64))
                (self.work / "intro_t.txt").write_text(title)
                fade = f"if(lt(t\\,0.35)\\,0\\,if(lt(t\\,0.95)\\,(t-0.35)/0.6\\,if(lt(t\\,{D - 0.5:.2f})\\,1\\,max(0\\,({D:.2f}-t)/0.5))))"
                g.append(f"[{last}]drawtext=fontfile='{tf}':textfile=intro_t.txt:expansion=none:"
                         f"fontsize={fs:.0f}:fontcolor=white:shadowcolor=black@0.5:shadowx=0:shadowy={base * 0.004:.0f}:"
                         f"x=(w-tw)/2:y='(h-th)/2-{base * 0.02:.0f}+{base * 0.04:.0f}*pow(max(0\\,1-(t-0.35)/0.6)\\,2)':"
                         f"alpha='{fade}':enable='lt(t,{D:.2f})'[it]")
                last = "it"
                # linia aurie animată sub titlu (strat separat cu transparență animată)
                lw_, lh_ = _even(W * 0.22), max(2, _even(base * 0.006))
                ins += ["-f", "lavfi", "-i", f"color=c=0xF2C14E:s={lw_}x{lh_}:r={self.FPS}:d={D:.2f}"]
                g.append(f"[{idx_next}:v]format=rgba,fade=t=in:st=0.6:d=0.5:alpha=1,"
                         f"fade=t=out:st={max(0.7, D - 0.5):.2f}:d=0.45:alpha=1[ln]")
                g.append(f"[{last}][ln]overlay=x=(W-w)/2:y=H/2+{fs * 0.62:.0f}:eof_action=pass[il]")
                idx_next += 1
                last = "il"
            sub = intro["subtitle"].strip()
            if sub:
                (self.work / "intro_s.txt").write_text(sub)
                sfade = f"if(lt(t\\,0.8)\\,0\\,if(lt(t\\,1.4)\\,(t-0.8)/0.6\\,if(lt(t\\,{D - 0.5:.2f})\\,1\\,max(0\\,({D:.2f}-t)/0.5))))"
                g.append(f"[{last}]drawtext=fontfile='{xf}':textfile=intro_s.txt:expansion=none:"
                         f"fontsize={base * 0.042:.0f}:fontcolor=white@0.92:x=(w-tw)/2:y=h/2+{fs * 0.62 + base * 0.04:.0f}:"
                         f"alpha='{sfade}':enable='lt(t,{D:.2f})'[is]")
                last = "is"
        # logo (watermark grafic)
        logo = self.project.get("logo")
        o = self.plan.get("outro", {})
        logo_end = o["start"] if o.get("enabled") else total + 1
        if logo and self.s["logo"]["enabled"]:
            ins += ["-loop", "1", "-i", str(self.pdir / "uploads" / logo["file"])]
            lw = _even(base * self.s["logo"]["size"] * (1.25 if W < H else 1.0))
            m = int(base * 0.045)
            pos = {"dreapta-sus": (f"W-w-{m}", f"{m}"), "stanga-sus": (f"{m}", f"{m}"),
                   "dreapta-jos": (f"W-w-{m}", f"H-h-{m}"), "stanga-jos": (f"{m}", f"H-h-{m}")}
            x, y = pos.get(self.s["logo"]["position"], pos["dreapta-sus"])
            if W < H and self.s["logo"]["position"].endswith("sus"):
                y = f"{int(H * 0.06)}"  # zona sigură pentru interfața TikTok/Reels
            g.append(f"[{idx_next}:v]scale={lw}:-2,format=rgba,colorchannelmixer=aa={self.s['logo']['opacity']:.2f}[lg]")
            g.append(f"[{last}][lg]overlay={x}:{y}:shortest=0:eof_action=pass:enable='between(t,0.3,{logo_end:.2f})'[vl]")
            last = "vl"
            idx_next += 1
        wm = self.s["watermark"]["text"].strip()
        if wm:
            (self.work / "wm.txt").write_text(wm)
            m = int(base * 0.045)
            pos = {"dreapta-sus": (f"w-tw-{m}", f"{m}"), "stanga-sus": (f"{m}", f"{m}"),
                   "dreapta-jos": (f"w-tw-{m}", f"h-th-{m}"), "stanga-jos": (f"{m}", f"h-th-{m}")}
            x, y = pos.get(self.s["watermark"]["position"], pos["stanga-jos"])
            if W < H and y.startswith("h-th"):
                y = f"h-th-{int(H * 0.16)}"
            g.append(f"[{last}]drawtext=fontfile='{xf}':textfile=wm.txt:expansion=none:fontsize={base * 0.032:.0f}:"
                     f"fontcolor=white@0.75:shadowcolor=black@0.4:shadowy=2:x={x}:y={y}:"
                     f"enable='lt(t,{logo_end:.2f})'[vw]")
            last = "vw"
        g.append(f"[{last}]fade=t=in:d=0.5,fade=t=out:st={max(0, total - 0.7):.3f}:d=0.7,"
                 f"trim=duration={total:.4f},format=yuv420p[vout]")

        # sunet: atmosfera originală + muzică
        music = self.project.get("music")
        mv, av = self.s["music_volume"], self.s["ambient_volume"]
        g.append(f"[aj]volume={av:.2f}[amb]")
        if music and mv > 0:
            ins += ["-stream_loop", "-1", "-i", str(self.pdir / "uploads" / music["file"])]
            g.append(f"[{idx_next}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                     f"atrim=duration={total:.4f},asetpts=PTS-STARTPTS,afade=t=in:d=0.4,"
                     f"afade=t=out:st={max(0, total - 2.5):.3f}:d=2.5,volume={mv:.2f}[mus]")
            idx_next += 1
            if av > 0:
                # atmosfera mai puternică „împinge” ușor muzica (ducking) – se aud impacturile și publicul
                g.append("[amb]asplit[amb1][amb2]")
                g.append("[mus][amb2]sidechaincompress=threshold=0.08:ratio=3:attack=20:release=400:makeup=1[musd]")
                g.append("[musd][amb1]amix=inputs=2:normalize=0:duration=first[mix]")
            else:
                g.append("[amb]anullsink")
                g.append("[mus]anull[mix]")
        else:
            g.append("[amb]anull[mix]")
        loud = "loudnorm=I=-14:TP=-1.5:LRA=11" if not self.preview else "dynaudnorm"
        g.append(f"[mix]{loud},aresample=48000,atrim=duration={total:.4f},"
                 f"afade=t=out:st={max(0, total - 0.7):.3f}:d=0.7[aout]")

        script = self.work / "final.fg"
        script.write_text(";\n".join(g))
        tmp = dest.with_suffix(".part.mp4")
        run_ffmpeg([*ins, "-filter_complex_script", script.name, "-map", "[vout]", "-map", "[aout]",
                    *self._venc(final=True), "-r", str(self.FPS),
                    "-c:a", "aac", "-b:a", "128k" if self.preview else "192k", "-ar", "48000",
                    "-movflags", "+faststart", "-metadata", "comment=Cultura Ovala - AI Video Studio",
                    str(tmp)],
                   cwd=self.work, expected_duration=total,
                   on_progress=lambda p: self._report("final", p, weights, "Export final"),
                   cancel_event=self.cancel)
        tmp.replace(dest)

    # ------------------------------------------------------------ total
    def run(self, dest: Path) -> dict:
        segs = self.plan["segments"]
        weights: dict[str, float] = {}
        seg_w = 0.62
        for i, sg in enumerate(segs):
            weights[f"seg{i}"] = seg_w * sg["length"] / max(1e-6, sum(x["length"] for x in segs))
        if self.plan["outro"].get("enabled"):
            weights["outro"] = 0.03
        nblocks = (len(segs) + 11) // 12 if len(segs) > 14 else 0
        for b in range(nblocks):
            weights[f"blk{b}"] = 0.12 / nblocks
        weights["final"] = 1.0 - sum(weights.values())
        try:
            files: list[Optional[Path]] = [None] * len(segs)
            with cf.ThreadPoolExecutor(max_workers=self.parallel) as ex:
                futs = {ex.submit(self._segment, i, sg, weights): i for i, sg in enumerate(segs)}
                for f in cf.as_completed(futs):
                    files[futs[f]] = f.result()
            self._check()
            lengths = [int(round(sg["length"] * self.FPS)) / self.FPS for sg in segs]
            trans = [sg["transition"] for sg in segs[:-1]]
            pieces, plens, ptrans = list(files), lengths, trans  # type: ignore[assignment]
            if nblocks:
                pieces, plens, ptrans = [], [], []
                for b in range(nblocks):
                    lo, hi = b * 12, min(len(segs), (b + 1) * 12)
                    blk = self._block(files[lo:hi], lengths[lo:hi], trans[lo:hi - 1], f"blk_{b:02d}.mkv",
                                      weights, f"blk{b}")
                    pieces.append(blk)
                    plens.append(sum(lengths[lo:hi]) - sum(t["duration"] for t in trans[lo:hi - 1]))
                    if hi < len(segs):
                        ptrans.append(trans[hi - 1])
            if self.plan["outro"].get("enabled"):
                # fundalul outro-ului: un cadru din cel mai bun moment (deja corectat color)
                best = max(range(len(segs)), key=lambda k: segs[k].get("score", 0))
                still = self.work / "outro_bg.jpg"
                make_thumbnail(files[best], still, lengths[best] / 2, width=self.W)
                if not still.exists():
                    shutil.copy(files[0], still)
                pieces.append(self._outro(still, weights))
                plens.append(int(round(self.plan["outro"]["length"] * self.FPS)) / self.FPS)
                ptrans.append(segs[-1]["transition"])
            self._final(pieces, plens, ptrans, dest, weights)
            self.on_progress(1.0, "Gata")
            return probe(dest)
        finally:
            shutil.rmtree(self.work, ignore_errors=True)
