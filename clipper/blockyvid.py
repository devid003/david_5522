"""Blocky 3D story videos (Animation tab): the AI turns the voice-over into a shot list (sets, characters,
faces, actions, camera, mood, caption) and the blocky engine (blocky/blocky.js, three.js in headless Chrome)
films it frame by frame at 1080p 60 fps. Several Chrome pages film parts at the same time."""
import json
import os
import subprocess
import threading
import time

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blocky")
SETS = ["living_room", "bedroom", "kitchen", "house_outside", "street_night", "graveyard_night", "classroom", "park", "hospital",
        "rice_field", "bahay_kubo", "sari_sari", "village"]
MOODS = ["warm", "happy", "sad", "fear", "night", "mystery", "sunset"]
CAMS = ["close", "extreme_close", "medium", "low", "high", "top", "wide", "over"]
ACTS = ["idle", "walk", "run", "talk", "wave", "point", "hug", "scared", "cry", "sit", "lie", "fall", "jump",
        "look_around", "angry", "dance"]
FACES = ["neutral", "happy", "smile", "sad", "scared", "angry", "evil", "dead", "dizzy", "sleep", "shock"]
HAIR = ["short", "spiky", "long", "bald", "cap", "curly", "ponytail", "bun", "mohawk"]

PROMPT = """You direct a short vertical 3D story video made of blocky characters (Roblox-story style, original
characters only - never real brands, logos or real people). Below is the voice-over with timings. Cut it into shots of
1.2-3 seconds that follow the words exactly (a new shot on every new idea, like viral story shorts), covering 0 to {total:.1f} s
with no gaps.

{rules}
Return ONLY JSON:
{{"cast": {{"<id>": {{"skin": "#hex", "shirt": "#hex", "pants": "#hex", "hair": one of {hair}, "hairColor": "#hex",
             "beard": true|false, "kid": true|false, "glasses": true|false, "shoes": "#hex",
             "stripes": "#hex or omit", "print": "#hex or omit"}}}},
 "shots": [{{"start": s, "end": s, "set": one of {sets}, "mood": one of {moods},
   "cam": {{"type": one of {cams}, "target": "<cast id>"}},
   "chars": [{{"id": "<cast id>", "pos": [x, z], "from": [x, z], "to": [x, z], "action": one of {acts},
              "face": one of {faces}, "on_bed": true|false}}],
   "caption": {{"text": "2-4 words being said now, lowercase", "key": "the 1-2 strongest words, shown big", "color": "#39ff6a|#ff2b2b|#ffd23a|#b56bff|#ffffff"}}}}]}}
Places: rice_field (palay fields, dikes, mountains, coconut trees, a kalabaw), bahay_kubo (nipa hut yard, banana and
coconut trees), sari_sari (a small neighborhood store with a counter), village (a Philippine baryo road with kubo houses, a
kariton and a kalabaw) - use these for farm, province, barrio or Filipino countryside stories; use sunset mood for dusk.
Skin must be a real human skin tone (light to deep brown, never black, grey or a cartoon colour) so the face shows -
this is a 3D blocky style, so ignore notes about 2D, flat, stick figures or black outlines.
Rules: 1-3 characters per shot, positions x -4..4, z -1..3 (use from/to only with walk or run). Mostly close and medium
shots, a low or extreme_close for drama, top for someone lying down. Faces and mood must match the feeling (fear = red,
night scenes for funerals and secrets). Keep the same look for each character in every shot. Keyword colours: green good,
red danger, yellow surprise, purple love or mystery.

VOICE-OVER:
{lines}"""


def _hex(c):
    c = str(c or "").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(x * 2 for x in c)
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) if len(c) == 6 else None
    except ValueError:
        return None


def _skin(c):
    """A real skin tone, never so dark (or grey) that the face disappears."""
    rgb = _hex(c)
    if not rgb:
        return "#e0a46b"
    r, g, b = rgb
    lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
    if lum < 0.22 or max(rgb) - min(rgb) < 18 or not (r >= g >= b - 10):
        return "#8d5a3b" if lum < 0.45 else "#e0a46b"         # deep brown / medium, not black, grey or blue
    return "#%02x%02x%02x" % rgb


def _num(v, lo, hi, d):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return d
    return d if f != f else max(lo, min(hi, f))           # NaN -> default


def _xz(p, d=(0.0, 0.5), z_lo=-1.0):
    p = p if isinstance(p, (list, tuple)) and len(p) >= 2 else d
    return [_num(p[0], -3.5, 3.5, d[0]), _num(p[1], z_lo, 3.0, d[1])]


def _place(chars, set_name):
    """Keep everyone inside the open floor of the set (never inside furniture) and apart from each other."""
    z_lo = 0.0 if set_name in ("kitchen", "sari_sari") else -1.0
    for c in chars:
        c["pos"] = _xz(c.get("pos"), z_lo=z_lo)
        if "from" in c:
            c["from"], c["to"] = _xz(c.get("from"), c["pos"], z_lo), _xz(c.get("to"), c["pos"], z_lo)
            c["pos"] = list(c["from"])
        if set_name == "kitchen":                         # the kitchen island stands at the right
            for k in ("pos", "from", "to"):
                if k in c and c[k][0] > 2.0:
                    c[k][1] = max(c[k][1], 0.6)
    still = [c for c in chars if "from" not in c and not c.get("on_bed")]
    close = lambda a, b: abs(a["pos"][0] - b["pos"][0]) < 1.8 and abs(a["pos"][1] - b["pos"][1]) < 1.4
    if any(close(a, b) for i, a in enumerate(still) for b in still[i + 1:]):
        still.sort(key=lambda c: c["pos"][0])             # two people never stand in the same spot: line them up
        n, z = len(still), sum(c["pos"][1] for c in still) / len(still)
        for i, c in enumerate(still):
            c["pos"] = [round(-1.9 * (n - 1) / 2 + 1.9 * i, 2), round(z, 2)]


def plan(ask_json, segs, total, opts):
    lines = "\n".join(f"[{s['s']:.1f}-{s['e']:.1f}] {s['t']}" for s in segs)[:40000]
    rules = ("MEMBER'S NOTES (follow them): " + str(opts.get("brief") or opts.get("topic") or "")[:3000]) if (opts.get("brief") or opts.get("topic")) else ""
    d = ask_json(PROMPT.format(total=total, rules=rules, hair=HAIR, sets=SETS, moods=MOODS, cams=CAMS, acts=ACTS,
                               faces=FACES, lines=lines))
    cast = {str(k)[:20]: v for k, v in (d.get("cast") or {}).items() if isinstance(v, dict)} or {"a": {}}
    shots, t = [], 0.0
    for sh in sorted(d.get("shots") or [], key=lambda x: float(x.get("start", 0) or 0)):
        try:
            a, b = float(sh.get("start", t)), float(sh.get("end", 0))
        except (TypeError, ValueError):
            continue
        b = min(total, max(b, a + 0.6))
        if b <= t + 0.2:
            continue
        chars = []
        for c in (sh.get("chars") or [])[:3]:
            if str(c.get("id")) not in cast:
                continue
            chars.append({"id": str(c["id"]), "pos": c.get("pos") or [0, 0.5], "from": c.get("from"), "to": c.get("to"),
                          "action": c.get("action") if c.get("action") in ACTS else "idle",
                          "face": c.get("face") if c.get("face") in FACES else "neutral", "on_bed": bool(c.get("on_bed"))})
            if not chars[-1]["from"]:
                chars[-1].pop("from")
                chars[-1].pop("to")
        if not chars:
            chars = [{"id": next(iter(cast)), "pos": [0, 0.5], "action": "talk", "face": "neutral"}]
        _place(chars, sh.get("set") if sh.get("set") in SETS else "living_room")
        cam = sh.get("cam") or {}
        shots.append({"dur": round(b - t, 3), "set": sh.get("set") if sh.get("set") in SETS else "living_room",
                      "mood": sh.get("mood") if sh.get("mood") in MOODS else "warm",
                      "cam": {"type": cam.get("type") if cam.get("type") in CAMS else "medium",
                              "target": cam.get("target") if cam.get("target") in [c["id"] for c in chars] else chars[0]["id"]},
                      "chars": chars, "caption": sh.get("caption") or {}})
        t = b
    if not shots:
        raise RuntimeError("the AI gave no shots")
    if t < total - 0.05:
        shots[-1]["dur"] = round(shots[-1]["dur"] + total - t, 3)
    for v in cast.values():
        v["hair"] = v.get("hair") if v.get("hair") in HAIR else "short"
        v["skin"] = _skin(v.get("skin"))
    return {"cast": cast, "shots": shots, "captions": captions(segs, shots), "showCaptions": bool(opts.get("captions"))}


def captions(segs, shots):
    """The words being said, 2-3 at a time, in sync with the voice; the shot's key word is shown big and coloured."""
    import re
    words = [(a, b, str(w).strip()) for s in segs for (a, b, w) in s.get("w", []) if str(w).strip()]
    starts, t = [], 0.0
    for sh in shots:
        starts.append((t, t + sh["dur"], sh.get("caption") or {}))
        t += sh["dur"]

    def keyinfo(time):
        for a, b, cp in starts:
            if a <= time < b:
                return {re.sub(r"\W", "", k.lower()) for k in str(cp.get("key", "")).split()}, cp.get("color") or "#39ff6a"
        return set(), "#39ff6a"
    out, cur = [], []
    for i, (a, b, w) in enumerate(words):
        cur.append((a, b, w))
        end = re.sub(r"\W", "", w.lower()) in keyinfo(a)[0] or len(cur) >= 3 or re.search(r"[.,!?…]$", w) or i == len(words) - 1 or (i + 1 < len(words) and words[i + 1][0] - b > 0.45)
        if not end:
            continue
        keys, color = keyinfo(cur[0][0])
        last_is_key = re.sub(r"\W", "", cur[-1][2].lower()) in keys
        plain = [x[2] for x in (cur[:-1] if last_is_key else cur)]
        big = [cur[-1][2]] if last_is_key else []
        out.append({"s": round(cur[0][0], 2), "e": round(max(cur[-1][1], cur[0][0] + 0.35), 2),
                    "text": " ".join(plain).strip(".,!?…").lower(), "key": " ".join(big).strip(".,!?…"), "color": color})
        cur = []
    for k in range(len(out) - 1):                        # no blank flashes between captions
        out[k]["e"] = max(out[k]["e"], min(out[k + 1]["s"], out[k]["e"] + 0.4))
    return out


def frames_of(story, fps):
    return int(round(sum(s["dur"] for s in story["shots"]) * fps))


def film_range(sf, a, b, fps, out, work, procs=1, cb=None, tag="r"):
    """Film frames [a, b) of the story file with several Chrome windows, joined into `out`."""
    n = b - a
    procs = max(1, min(procs, 6, n // 60 or 1))
    cuts = [a + round(n * i / procs) for i in range(procs + 1)]
    parts = [os.path.join(work, f"blk_{tag}_{i:02d}.mp4") for i in range(procs)]
    ps = [subprocess.Popen(["node", "film.mjs", sf, str(cuts[i]), str(cuts[i + 1]), str(fps), parts[i]], cwd=HERE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for i in range(procs)]
    prog = [0] * procs
    last = 0.0

    def reader(i):
        for line in ps[i].stdout:
            if line.startswith("frame"):
                try:
                    prog[i] = int(line.split()[1]) - cuts[i]
                except ValueError:
                    pass
            else:
                print("blocky:", line.strip()[:300])
    ths = [threading.Thread(target=reader, args=(i,), daemon=True) for i in range(procs)]
    for t in ths:
        t.start()
    while any(p.poll() is None for p in ps):
        time.sleep(2)
        if cb and time.time() - last > 8:
            last = time.time()
            cb(sum(prog), n)
    for t in ths:
        t.join(timeout=5)
    bad = [i for i, p in enumerate(ps) if p.returncode != 0 or not os.path.exists(parts[i])]
    if bad:
        raise RuntimeError(f"blocky film part(s) {bad} failed")
    join(parts, out, work, tag)
    return out


def join(parts, out, work, tag="j"):
    lst = os.path.join(work, f"blk_list_{tag}.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{p}'\n" for p in parts)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out], check=True)


def save_story(story, work, fps):
    sf = os.path.join(work, "blocky_story.json")
    with open(sf, "w") as f:
        json.dump(dict(story, fps=fps), f)
    return sf


def render(story, work, fps, update_msg, procs=1):
    """Film the whole story on this server."""
    sf = save_story(story, work, fps)
    return film_range(sf, 0, frames_of(story, fps), fps, os.path.join(work, "blocky_silent.mp4"), work, procs, update_msg, "all")
