"""Mega Editzz: one clip in, one video out with the clip played again and again, each time with a
different effect (Klasky Csupo / "G Major" style). Effects come from a fixed, safe library: the AI
only picks effects and numbers, it never writes ffmpeg commands itself.

Plan sources: the member's own description (chat brief) and/or a reference video the AI watches.
"""
import base64
import json
import os
import random
import subprocess

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
MAX_OUT = 180          # whole output video, seconds
MAX_IN = 180           # the member's clip, seconds
H = 720                # output height (fast to render, sharp enough)

# ---- the effect library ------------------------------------------------------------------
# name: (description for the AI, {param: (min, max, default)})
VIDEO_FX = {
    "hue": ("rotate colours (G Major look)", {"deg": (-180, 180, 120)}),
    "invert": ("negative / inverted colours", {}),
    "grayscale": ("black and white", {}),
    "sepia": ("old brown photo", {}),
    "saturate": ("stronger or weaker colours", {"amount": (0, 3, 2)}),
    "contrast": ("contrast and brightness", {"contrast": (0.3, 3, 1.6), "brightness": (-0.5, 0.5, 0)}),
    "tint": ("colour tint", {"r": (-1, 1, 0.4), "g": (-1, 1, 0), "b": (-1, 1, -0.3)}),
    "channel_swap": ("swap red/green/blue channels", {"mode": (0, 4, 1)}),
    "rgb_split": ("RGB shift / chromatic glitch", {"px": (2, 40, 12)}),
    "mirror": ("left half mirrored onto the right", {}),
    "mirror_v": ("top half mirrored onto the bottom", {}),
    "hflip": ("flip left-right", {}),
    "vflip": ("upside down", {}),
    "zoom": ("zoom into the middle", {"factor": (1.1, 3, 1.5)}),
    "pixelate": ("big pixels", {"size": (4, 40, 14)}),
    "blur": ("blurry", {"amount": (1, 30, 8)}),
    "edges": ("cartoon edge lines", {}),
    "posterize": ("few colours, poster look", {"levels": (2, 8, 4)}),
    "vignette": ("dark corners", {}),
    "speed": ("play faster or slower (video and sound together)", {"x": (0.5, 2.5, 1.5)}),
    "reverse": ("play backwards (video and sound)", {}),
    "shake": ("camera shake", {"px": (2, 30, 10)}),
}
AUDIO_FX = {
    "pitch": ("higher or lower voice, same speed", {"semitones": (-12, 12, 5)}),
    "chipmunk": ("high and fast, like a chipmunk", {}),
    "deep": ("deep slow voice", {}),
    "echo": ("echo", {"delay_ms": (60, 1000, 300), "decay": (0.1, 0.9, 0.5)}),
    "chorus": ("chorus / many voices", {}),
    "flanger": ("flanger whoosh", {}),
    "phaser": ("phaser", {}),
    "vibrato": ("wobbly voice", {"hz": (1, 20, 6), "depth": (0.1, 1, 0.5)}),
    "tremolo": ("volume flutter", {"hz": (1, 20, 8)}),
    "bass": ("bass boost", {"gain": (0, 20, 12)}),
    "treble": ("treble boost", {"gain": (0, 20, 10)}),
    "crush": ("bit-crushed / earrape-lite distortion", {"bits": (2, 12, 6)}),
    "lowpass": ("muffled", {"hz": (200, 4000, 800)}),
    "highpass": ("thin / phone voice", {"hz": (200, 3000, 1000)}),
    "volume": ("louder or quieter", {"x": (0.2, 3, 1.5)}),
    "mute": ("no sound", {}),
}


def _num(v, lo, hi, d):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return d


def _params(spec, lib):
    name = str(spec.get("fx", "")).strip().lower()
    if name not in lib:
        return None, {}
    return name, {k: _num(spec.get(k), lo, hi, d) for k, (lo, hi, d) in lib[name][1].items()}


def _video_chain(fxs, w, h, seed):
    out, speed, rev = [], 1.0, False
    for spec in fxs[:6]:
        n, p = _params(spec, VIDEO_FX)
        if n is None:
            continue
        if n == "hue":
            out.append(f"hue=h={p['deg']:.0f}")
        elif n == "invert":
            out.append("negate")
        elif n == "grayscale":
            out.append("hue=s=0")
        elif n == "sepia":
            out.append("colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131")
        elif n == "saturate":
            out.append(f"eq=saturation={p['amount']:.2f}")
        elif n == "contrast":
            out.append(f"eq=contrast={p['contrast']:.2f}:brightness={p['brightness']:.2f}")
        elif n == "tint":
            out.append(f"colorbalance=rm={p['r']:.2f}:gm={p['g']:.2f}:bm={p['b']:.2f}")
        elif n == "channel_swap":
            m = ["colorchannelmixer=0:0:1:0:0:1:0:0:1:0:0:0", "colorchannelmixer=0:1:0:0:0:0:1:0:1:0:0:0",
                 "colorchannelmixer=0:0:1:0:1:0:0:0:0:1:0:0", "colorchannelmixer=0:1:0:0:1:0:0:0:0:0:1:0",
                 "colorchannelmixer=1:0:0:0:0:0:1:0:0:1:0:0"][int(p["mode"]) % 5]
            out.append(m)
        elif n == "rgb_split":
            out.append(f"rgbashift=rh={int(p['px'])}:bh={-int(p['px'])}")
        elif n == "mirror":
            k = f"m{len(out)}"
            out.append(f"split[{k}a][{k}b];[{k}b]crop=iw/2:ih:0:0,hflip[{k}r];[{k}a][{k}r]overlay=W/2:0")
        elif n == "mirror_v":
            k = f"v{len(out)}"
            out.append(f"split[{k}a][{k}b];[{k}b]crop=iw:ih/2:0:0,vflip[{k}r];[{k}a][{k}r]overlay=0:H/2")
        elif n == "hflip":
            out.append("hflip")
        elif n == "vflip":
            out.append("vflip")
        elif n == "zoom":
            f = p["factor"]
            out.append(f"crop=iw/{f:.2f}:ih/{f:.2f},scale={w}:{h}")
        elif n == "pixelate":
            s = int(p["size"])
            out.append(f"scale=iw/{s}:ih/{s}:flags=neighbor,scale={w}:{h}:flags=neighbor")
        elif n == "blur":
            out.append(f"boxblur={int(p['amount'])}")
        elif n == "edges":
            out.append("edgedetect=mode=colormix:high=0.2")
        elif n == "posterize":
            lv = max(2, int(p["levels"]))
            step = 256 // lv
            out.append(f"lutrgb=r='trunc(val/{step})*{step}':g='trunc(val/{step})*{step}':b='trunc(val/{step})*{step}'")
        elif n == "vignette":
            out.append("vignette=PI/4")
        elif n == "speed":
            speed *= p["x"]
        elif n == "reverse":
            rev = True
        elif n == "shake":
            px = int(p["px"])
            out.append(f"pad=iw+{2 * px}:ih+{2 * px}:{px}:{px},crop={w}:{h}:'{px}+{px}*sin(n*1.7+{seed})':'{px}+{px}*cos(n*2.3+{seed})'")
    return out, speed, rev


def _audio_chain(fxs):
    out = []
    for spec in fxs[:6]:
        n, p = _params(spec, AUDIO_FX)
        if n is None:
            continue
        if n == "pitch":
            r = 2 ** (p["semitones"] / 12)
            out += [f"asetrate=44100*{r:.4f}", "aresample=44100"] + _speed_audio(1 / r)
        elif n == "chipmunk":
            out += ["asetrate=44100*1.6", "aresample=44100"]
        elif n == "deep":
            out += ["asetrate=44100*0.7", "aresample=44100"]
        elif n == "echo":
            out.append(f"aecho=0.8:0.8:{int(p['delay_ms'])}:{p['decay']:.2f}")
        elif n == "chorus":
            out.append("chorus=0.6:0.9:50|60|40:0.4|0.32|0.3:0.25|0.4|0.3:2|2.3|1.3")
        elif n == "flanger":
            out.append("flanger=delay=5:depth=5:speed=0.6")
        elif n == "phaser":
            out.append("aphaser=type=t:speed=0.8")
        elif n == "vibrato":
            out.append(f"vibrato=f={p['hz']:.1f}:d={p['depth']:.2f}")
        elif n == "tremolo":
            out.append(f"tremolo=f={p['hz']:.1f}:d=0.8")
        elif n == "bass":
            out.append(f"bass=g={p['gain']:.0f}")
        elif n == "treble":
            out.append(f"treble=g={p['gain']:.0f}")
        elif n == "crush":
            out.append(f"acrusher=bits={int(p['bits'])}:mode=log:aa=1")
        elif n == "lowpass":
            out.append(f"lowpass=f={int(p['hz'])}")
        elif n == "highpass":
            out.append(f"highpass=f={int(p['hz'])}")
        elif n == "volume":
            out.append(f"volume={p['x']:.2f}")
        elif n == "mute":
            out.append("volume=0")
    return out


def _speed_audio(x):
    out = []
    while x > 2:
        out.append("atempo=2")
        x /= 2
    while x < 0.5:
        out.append("atempo=0.5")
        x /= 0.5
    out.append(f"atempo={x:.4f}")
    return out


def _sh(cmd, timeout=900):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(r.stderr[-800:])
    return r.stdout


def _dur(p):
    return float(_sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p]).strip() or 0)


def _has_audio(p):
    return bool(_sh(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", p]).strip())


def _size(p):
    s = _sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", p])
    w, h = s.strip().split("\n")[0].split("x")
    return int(w), int(h)


def _library_text():
    v = "\n".join(f"  {k}: {d}" + (f" params {', '.join(f'{p} {lo}..{hi}' for p, (lo, hi, _x) in ps.items())}" if ps else "")
                  for k, (d, ps) in VIDEO_FX.items())
    a = "\n".join(f"  {k}: {d}" + (f" params {', '.join(f'{p} {lo}..{hi}' for p, (lo, hi, _x) in ps.items())}" if ps else "")
                  for k, (d, ps) in AUDIO_FX.items())
    return f"VIDEO effects:\n{v}\nAUDIO effects:\n{a}"


def _ref_for_ai(ref, workdir):
    """Small copy of the reference video (Gemini can watch up to ~20 MB inline)."""
    small = os.path.join(workdir, "ref_small.mp4")
    _sh(["ffmpeg", "-y", "-v", "error", "-i", ref, "-t", "300", "-vf", "scale=-2:360,fps=12", "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "34", "-c:a", "aac", "-b:a", "48k", "-ac", "1", small])
    if os.path.getsize(small) > 19 * 1024 * 1024:
        _sh(["ffmpeg", "-y", "-v", "error", "-i", ref, "-t", "180", "-vf", "scale=-2:240,fps=8", "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "38", "-c:a", "aac", "-b:a", "32k", "-ac", "1", small])
    with open(small, "rb") as f:
        return base64.b64encode(f.read()).decode()


def plan(brief, ref, n_max, gemini_json, workdir):
    """Ask the AI which effects to use, in order. Falls back to a classic G Major run."""
    ask = f"""You plan a "Mega Editzz" effects video (Klasky Csupo / G Major style YouTube edits).
The member's clip will be played {n_max} times in a row; each time ("variation") it gets a different mix of effects.
Make each variation clearly different. Use ONLY these effects and parameter ranges:
{_library_text()}

What the member wants (follow it exactly where they said something):
{brief or "(nothing written - make a classic, fun G Major style run)"}
{"A REFERENCE VIDEO is attached: watch and listen to it, work out each effect it uses in order (colours, flips, voice pitch, echo, speed...) and copy them as closely as the library allows, variation by variation." if ref else ""}

Answer JSON only:
{{"title": "short video title",
 "variations": [{{"name": "short label shown on screen e.g. G Major 1", "video": [{{"fx": "hue", "deg": 120}}], "audio": [{{"fx": "pitch", "semitones": 4}}]}}]}}
Give exactly {n_max} variations (or fewer only if the member asked for fewer). Keep the first one as "Original" with no effects
unless the member or reference says otherwise."""
    try:
        data = gemini_json(ask, [("video/mp4", _ref_for_ai(ref, workdir))] if ref else None)
        vs = [v for v in data.get("variations", []) if isinstance(v, dict)][:n_max]
        if vs:
            return str(data.get("title") or "Mega Editzz")[:80], vs
    except Exception as e:  # noqa: BLE001
        print("mega plan failed, using the classic run:", e)
    rng = random.Random(7)
    classic = [{"name": "Original", "video": [], "audio": []}]
    for i in range(1, n_max):
        classic.append({"name": f"G Major {i}", "video": [{"fx": "hue", "deg": rng.choice([60, 120, 180, -120, -60])}] +
                        ([{"fx": rng.choice(["invert", "hflip", "mirror", "rgb_split"])}] if i % 2 else []),
                        "audio": [{"fx": "pitch", "semitones": rng.choice([-7, -5, 3, 5, 7, 12])}] + ([{"fx": "echo"}] if i % 3 == 0 else [])})
    return "Mega Editzz", classic


def build(job, src, ref, opts, gemini_json, update, outdir):
    os.makedirs(outdir, exist_ok=True)
    work = os.path.abspath("mega_work")
    os.makedirs(work, exist_ok=True)
    clip = os.path.join(work, "clip.mp4")
    sw, sh_ = _size(src)
    w = int(round(H * sw / sh_ / 2) * 2) if sh_ else 1280
    w = max(240, min(1920, w))
    audio_in = _has_audio(src)
    update(job, status="cutting", progress=20, message="Preparing your clip…")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", src]
    if not audio_in:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    cmd += ["-t", str(MAX_IN), "-vf", f"scale={w}:{H},setsar=1,fps=30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-shortest", clip]
    _sh(cmd)
    d = _dur(clip)
    if d < 0.5:
        raise RuntimeError("That clip is too short.")
    want = int(opts.get("variations") or 0)
    n_max = max(1, min(30, int(MAX_OUT // max(d, 1))))
    if want:
        n_max = max(1, min(n_max, want))
    update(job, status="picking", progress=30, message=("Watching your reference video and planning the effects…" if ref else
                                                         "Planning the effects…"))
    title, vs = plan(opts.get("brief", ""), ref, n_max, gemini_json, work)
    parts, total, used = [], 0.0, 0
    for i, v in enumerate(vs):
        update(job, status="cutting", progress=35 + int(55 * i / len(vs)),
               message=f"Variation {i + 1} of {len(vs)}: {str(v.get('name', ''))[:40]}…")
        vf, speed, rev = _video_chain(v.get("video") or [], w, H, i)
        af = _audio_chain(v.get("audio") or [])
        if rev and d > 20:                     # reversing needs the whole clip in memory: only short clips
            rev = False
        if rev:
            vf.insert(0, "reverse")
            af.insert(0, "areverse")
        if speed != 1.0:
            vf.append(f"setpts=PTS/{speed:.4f}")
            af += _speed_audio(speed)
        label = str(v.get("name") or f"Variation {i + 1}")[:40]
        lf = os.path.join(work, f"label_{i}.txt")
        with open(lf, "w", encoding="utf-8") as f:
            f.write(label)
        with open(os.path.join(work, "wm.txt"), "w") as f:
            f.write("MEGA EDITZZ")
        vf += [f"scale={w}:{H},setsar=1",
               f"drawtext=fontfile={FONT}:textfile={lf}:fontsize={int(H * 0.06)}:fontcolor=white:borderw=4:bordercolor=black:x=24:y=20",
               f"drawtext=fontfile={FONT}:textfile={work}/wm.txt:fontsize={int(H * 0.045)}:fontcolor=white@0.85:borderw=3:"
               f"bordercolor=black:x=w-tw-24:y=h-th-20", "fps=30", "format=yuv420p"]
        af += ["aresample=44100", "aformat=sample_fmts=fltp:channel_layouts=stereo"]
        out = os.path.join(work, f"part_{i:02d}.mp4")
        graph = ",".join(vf)
        try:
            _sh(["ffmpeg", "-y", "-v", "error", "-i", clip, "-filter_complex", f"[0:v]{graph}[v];[0:a]{','.join(af)}[a]",
                 "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", os.environ.get("ENC_PRESET", "medium"), "-crf", "18", "-c:a", "aac", "-b:a", "192k",
                 "-ar", "44100", out], timeout=600)
        except Exception as e:  # noqa: BLE001  (one odd mix shouldn't sink the whole video)
            print(f"variation {i} failed, skipped: {str(e)[-300:]}")
            continue
        pd = _dur(out)
        if total + pd > MAX_OUT + 1:
            break
        parts.append(out)
        total += pd
        used += 1
    if not parts:
        raise RuntimeError("None of the effects could be made. Try a different clip.")
    update(job, status="uploading", progress=92, message="Joining the variations…")
    lst = os.path.join(work, "list.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{p}'\n" for p in parts)
    name = "mega_editzz.mp4"
    _sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart",
         os.path.join(outdir, name)])
    return [{"file": name, "raw": "", "title": title or "Mega Editzz", "score": 0, "dur": int(round(total)),
             "start": 0, "end": int(round(total)), "why": f"{used} variations"}]
