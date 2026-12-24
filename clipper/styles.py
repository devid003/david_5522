"""Edit styles for the auto clipper: Whop-style clips and YouTube-automation meme edits.

Every version of a clip gets its own random mix (layout, zoom, color grade, caption look, hook box, music,
sound effects), so posts never look like duplicates. Everything is plain ffmpeg, so it runs on the free
GitHub runner.
"""
import json
import os
import random
import subprocess
import urllib.request

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
W, H = 1080, 1920
SFX_WORDS = {"boom": ["vine", "boom", "impact", "hit", "bass"], "laugh": ["laugh", "haha", "sitcom"],
             "bruh": ["bruh"], "whoosh": ["whoosh", "swoosh", "swipe"], "ding": ["ding", "pop", "bell"],
             "airhorn": ["airhorn", "horn", "mlg"], "wrong": ["wrong", "fail", "buzzer"], "wow": ["wow", "anime"]}


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-800:])
    return r.stdout


# ---------- sound library from the website ----------
_LIB = {"list": None}


def library(site_get, fetch):
    """[{id, category, title, tags, path?}] from the website's SFX library ([] if empty or unreachable)."""
    if _LIB["list"] is None:
        try:
            _LIB["list"] = site_get("/bridge/clipper/sfx").get("sounds", [])
        except Exception as e:  # noqa: BLE001
            print("sfx library:", e)
            _LIB["list"] = []
        _LIB["fetch"] = fetch
    return _LIB["list"]


def _sound_file(s):
    if not s.get("path"):
        p = f"sfx_{s['id']}"
        try:
            _LIB["fetch"](f"/bridge/clipper/sfx/{s['id']}", p)
            s["path"] = p
        except Exception as e:  # noqa: BLE001
            print("sfx download:", e)
            s["path"] = ""
    return s["path"]


def pick_sfx(kind, rng):
    lib = _LIB["list"] or []
    words = SFX_WORDS.get(kind, [kind])
    hits = [s for s in lib if any(w in (s["title"] + " " + s.get("tags", "") + " " + s["category"]).lower() for w in words)]
    if not hits:
        hits = [s for s in lib if s["category"] in ("Meme / Funny", "Impact / Hit")]
    return _sound_file(rng.choice(hits)) if hits else ""


def pick_music(style, rng):
    lib = _LIB["list"] or []
    want = ["Music: Hype / Energetic"] if style == "meme" else ["Music: Hype / Energetic", "Music: Chill / Lo-fi", "Music: Emotional"]
    hits = [s for s in lib if s["category"] in want] or [s for s in lib if s["category"].startswith("Music")]
    return _sound_file(rng.choice(hits)) if hits else ""


# ---------- emoji pictures (Twemoji) ----------
def emoji_png(e):
    code = "-".join(f"{ord(c):x}" for c in e if ord(c) not in (0xFE0F,))
    if not code:
        return ""
    path = f"emoji_{code}.png"
    if not os.path.exists(path):
        try:
            urllib.request.urlretrieve(f"https://cdn.jsdelivr.net/gh/jdecked/twemoji@15.1.0/assets/72x72/{code}.png", path)
        except Exception as ex:  # noqa: BLE001
            print("emoji", e, ex)
            return ""
    return path


# ---------- captions (word by word, a different look per version) ----------
LOOKS = [("&H00FFFFFF", "&H0000FFFF"), ("&H00FFFFFF", "&H0000FF66"), ("&H0000FFFF", "&H00FFFFFF"),
         ("&H00FFFFFF", "&H00FF66FF"), ("&H00FFFFFF", "&H0000A5FF"), ("&H00FFFFFF", "&H00FFFF00")]


def ass_time(t):
    t = max(0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def caption_ass(words, a, b, rng, low=False):
    base, hi = rng.choice(LOOKS)
    size = rng.choice([84, 92, 100])
    per = rng.choice([1, 2, 3, 3])
    margin = rng.choice([520, 600, 680]) if not low else 360
    out = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "", "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
           "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
           f"Style: Cap,DejaVu Sans,{size},{base},&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,0,0,1,{rng.choice([6, 8, 10])},3,2,60,60,{margin},1",
           "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    ws = [w for w in words if w[0] >= a - 0.05 and w[1] <= b + 0.05 and w[2].strip()]
    for g in range(0, len(ws), per):
        grp = ws[g:g + per]
        for k, cur in enumerate(grp):
            start = cur[0] - a
            end = (grp[k + 1][0] if k + 1 < len(grp) else cur[1]) - a
            parts = []
            for j, w in enumerate(grp):
                txt = w[2].upper().replace("{", "").replace("}", "")
                parts.append("{\\c" + hi + "&\\fscx112\\fscy112\\t(0,90,\\fscx118\\fscy118)}" + txt + "{\\r}" if j == k else txt)
            out.append(f"Dialogue: 0,{ass_time(start)},{ass_time(max(end, start + 0.12))},Cap,,0,0,0,,{' '.join(parts)}")
    return "\n".join(out) + "\n"


def wrap(text, n=18):
    lines, cur = [], ""
    for w in (text or "").split():
        if len(cur) + len(w) + 1 > n and cur:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines[:3])


# ---------- one styled version ----------
def render(src, clip, segs, opts, sw, sh, out, version, seed):
    rng = random.Random(seed)
    style = opts.get("style", "whop")
    a, b = clip["start"], clip["end"]
    dur = b - a
    words = [x for s in segs for x in s["w"]]
    beats = [bt for bt in clip.get("beats", []) if a <= float(bt.get("t", -1)) <= b - 0.3][:6]
    if style == "whop" and version > 1:
        beats = beats[:2]
    layout = rng.choice(["blur", "blur", "crop"]) if sw / sh > 0.7 else "fit"
    zoom = rng.uniform(1.0, 1.07)
    grade = (rng.uniform(1.0, 1.12), rng.uniform(1.0, 1.25), rng.uniform(-0.03, 0.04), rng.uniform(0.95, 1.05))

    inputs = ["-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", src]
    fc = []
    # 1. layout to 1080x1920
    if layout == "blur":
        yoff = rng.choice([0, 60, -60])
        fc.append(f"[0:v]split[b0][f0];[b0]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:2,"
                  f"eq=brightness=-0.12[bg];[f0]scale={W}:-2:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2+{yoff}[v0]")
    elif layout == "crop":
        fc.append(f"[0:v]crop=ih*9/16:ih,scale={W}:{H}:flags=lanczos[v0]")
    else:
        fc.append(f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2[v0]")
    # 2. zoom punches and shakes on the beats
    zexpr = f"{zoom:.3f}"
    sx, sy = "0", "0"
    for bt in beats:
        t0 = float(bt["t"]) - a
        if style == "meme" or rng.random() < 0.5:
            zexpr += f"+0.16*between(t,{t0:.2f},{t0 + 0.35:.2f})"
        if style == "meme" and rng.random() < 0.6:
            sx += f"+18*sin(t*75)*between(t,{t0:.2f},{t0 + 0.4:.2f})"
            sy += f"+14*cos(t*65)*between(t,{t0:.2f},{t0 + 0.4:.2f})"
    fc.append(f"[v0]scale=w='{W}*({zexpr}+0.03)':h='{H}*({zexpr}+0.03)':eval=frame,"
              f"crop={W}:{H}:x='(iw-{W})/2+{sx}':y='(ih-{H})/2+{sy}',"
              f"eq=contrast={grade[0]:.3f}:saturation={grade[1]:.3f}:brightness={grade[2]:.3f}:gamma={grade[3]:.3f},unsharp=5:5:0.4:3:3:0[v1]")
    last = "v1"
    # 3. hook text box (Whop: on top the whole clip; meme: first 3 seconds)
    hook = wrap(clip.get("hook_text") or clip.get("title") or "", 18)
    if hook:
        with open(f"hook_{seed}.txt", "w", encoding="utf-8") as f:
            f.write(hook.upper())
        fg, box = rng.choice([("black", "white"), ("white", "black"), ("black", "yellow"), ("white", "red")])
        y = 230 if layout == "blur" else 260
        enable = "" if (style == "whop" and layout == "blur") else ":enable='lt(t,3.2)'"
        fc.append(f"[{last}]drawtext=fontfile={FONT}:textfile=hook_{seed}.txt:fontsize={rng.choice([62, 68, 74])}:"
                  f"fontcolor={fg}:box=1:boxcolor={box}@0.96:boxborderw=26:line_spacing=10:x=(w-text_w)/2:y={y}{enable}[v2]")
        last = "v2"
    # 4. captions
    if opts.get("captions", True):
        with open(f"cap_{seed}.ass", "w", encoding="utf-8") as f:
            f.write(caption_ass(words, a, b, rng, low=(layout == "blur")))
        fc.append(f"[{last}]subtitles=cap_{seed}.ass[v3]")
        last = "v3"
    # 5. emoji pops on the beats
    n_in = 1
    for bt in beats:
        png = emoji_png(str(bt.get("emoji") or ""))
        if not png:
            continue
        t0 = float(bt["t"]) - a
        inputs += ["-loop", "1", "-t", f"{dur:.2f}", "-i", png]
        size = rng.choice([200, 240, 280])
        x, y = rng.choice([(W * 0.62, H * 0.30), (W * 0.12, H * 0.32), (W * 0.40, H * 0.22), (W * 0.65, H * 0.55)])
        fc.append(f"[{n_in}:v]scale={size}:{size}[e{n_in}];[{last}][e{n_in}]overlay=x={int(x)}:y={int(y)}:"
                  f"enable='between(t,{t0:.2f},{t0 + 0.9:.2f})'[ve{n_in}]")
        last = f"ve{n_in}"
        n_in += 1
    # 6. progress bar
    if style == "meme" or rng.random() < 0.7:
        col = rng.choice(["0xFFD200", "0x00E676", "0xFF3B3B", "0x7785FF", "white"])
        inputs += ["-f", "lavfi", "-t", f"{dur:.2f}", "-i", f"color=c={col}:s={W}x14:r=30"]
        fc.append(f"[{last}][{n_in}:v]overlay=x='-W+W*t/{dur:.2f}':y=H-14:shortest=1[vp]")
        last = "vp"
        n_in += 1
    # 7. audio: speech + meme sounds + quiet music
    mix = ["[0:a]volume=1.0[a0]"]
    labels = ["[a0]"]
    for k, bt in enumerate(beats if style == "meme" or version > 1 else beats[:1]):
        f = pick_sfx(str(bt.get("sfx") or "boom"), rng)
        if not f:
            continue
        t0 = max(0, float(bt["t"]) - a)
        inputs += ["-i", f]
        ms = int(t0 * 1000)
        mix.append(f"[{n_in}:a]adelay={ms}|{ms},volume={rng.uniform(0.7, 1.0):.2f}[s{k}]")
        labels.append(f"[s{k}]")
        n_in += 1
    mus = pick_music(style, rng) if (style == "meme" or rng.random() < 0.8) else ""
    if mus:
        inputs += ["-stream_loop", "-1", "-i", mus]
        mix.append(f"[{n_in}:a]atrim=0:{dur:.2f},volume={rng.uniform(0.07, 0.13):.2f},afade=t=out:st={max(0, dur - 1.5):.2f}:d=1.5[mu]")
        labels.append("[mu]")
        n_in += 1
    if len(labels) > 1:
        mix.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0[aout]")
    else:
        mix = ["[0:a]anull[aout]"]
    fc += mix
    cmd = ["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(fc), "-map", f"[{last}]", "-map", "[aout]",
           "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", os.environ.get("ENC_PRESET", "medium"), "-crf", "17",
           "-r", "60", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", out]
    _run(cmd)
    return {"layout": layout, "music": bool(mus), "sfx": len(labels) - 1 - (1 if mus else 0)}


def reel_ass(words, a, b, w, h):
    """Captions like popular animated story reels: white bold text with a soft dark shadow, lower middle, 2-4 words."""
    size = int(min(w, h) * 0.062)
    out = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "", "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
           "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
           f"Style: Cap,DejaVu Sans,{size},&H00FFFFFF,&H00FFFFFF,&H00202020,&H96000000,-1,0,0,0,100,100,0,0,1,2,4,2,60,60,{int(h * 0.26)},1",
           "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    ws = [x for x in words if x[0] >= a - 0.05 and x[1] <= b + 0.05 and x[2].strip()]
    i = 0
    while i < len(ws):
        grp = [ws[i]]
        while len(grp) < 4 and i + len(grp) < len(ws) and ws[i + len(grp)][0] - grp[-1][1] < 0.35 \
                and not grp[-1][2].rstrip().endswith((".", "!", "?", ",")):
            grp.append(ws[i + len(grp)])
        end = grp[-1][1] if i + len(grp) >= len(ws) else min(ws[i + len(grp)][0], grp[-1][1] + 0.6)
        txt = " ".join(x[2] for x in grp).replace("{", "").replace("}", "")
        out.append(f"Dialogue: 0,{ass_time(grp[0][0] - a)},{ass_time(end - a)},Cap,,0,0,0,,{{\\fad(60,60)}}{txt}")
        i += len(grp)
    return "\n".join(out) + "\n"
