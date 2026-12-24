"""Explainer video: a voice-over becomes a drawn explainer (Doodle or Stickman), in code, with no picture AI.

The AI only picks scenes from a fixed list and writes their short texts (JSON). The drawing itself is ours
(explainer_assets: people, props, places, layouts), so a bad answer can make a plain scene but never a broken one.
"""
import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

import animskills as A

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "explainer_assets")
LOOKS = ("doodle", "stickman")
SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
FPS = 60
LAYOUTS = ("act", "two", "compare", "chart", "list", "big", "steps", "object")
PLACES = ("plain", "office", "home", "street", "nature", "space", "school", "night", "beach", "store", "gym", "lab")
POSES = ("stand", "walk", "run", "point", "think", "shrug", "cheer", "sad", "panic", "sit", "push", "hold", "wave", "talk", "angry", "climb",
         "fall", "sleep", "jump")
MOODS = ("happy", "excited", "sad", "angry", "shocked", "scared", "confused", "smug", "neutral", "tired")
HAIR = ("short", "spiky", "long", "bun", "curly", "bald", "cap")
ICONS = re.findall(r"^  ([a-z]+)\(", open(os.path.join(HERE, "icons.js"), encoding="utf-8").read(), re.M)
SAME = {"kitten": "cat", "puppy": "dog", "cash": "money", "dollar": "money", "peso": "money", "bank": "building", "city": "building", "school": "building",
        "idea": "bulb", "light": "bulb", "time": "clock", "watch": "clock", "date": "calendar", "world": "earth", "planet": "earth", "globe": "earth",
        "computer": "laptop", "pc": "laptop", "email": "letter", "mail": "letter", "message": "chat", "speech": "chat", "danger": "warning", "alert": "warning",
        "virus": "germ", "bacteria": "germ", "medicine": "pill", "drink": "bottle", "juice": "bottle", "tea": "coffee", "bread": "burger", "fruit": "apple",
        "win": "trophy", "medal": "trophy", "goal": "target", "search": "magnifier", "plant": "leaf", "airplane": "plane", "ship": "boat", "energy": "bolt",
        "lightning": "bolt", "electricity": "bolt", "ocean": "water", "sea": "water", "love": "heart", "song": "music", "settings": "gear", "machine": "gear",
        "ai": "robot", "king": "crown", "package": "box", "shopping": "cart", "sale": "bag", "yes": "check", "no": "cross", "wrong": "cross", "growth": "up",
        "increase": "up", "decrease": "down", "video": "camera", "photo": "camera", "news": "megaphone", "food": "rice", "sleep": "bed", "home": "house",
        "jeep": "bus", "jeepney": "bus", "mind": "brain", "thinking": "brain", "write": "pencil", "read": "book", "justice": "scale", "balance": "scale"}


def _txt(v, n):
    if isinstance(v, (dict, list, bool)):
        return ""
    t = re.sub(r"\s+", " ", re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F{}<>]", "", str(v or ""))).strip()
    return t if len(t) <= n else (t[:n].rsplit(" ", 1)[0] or t[:n])


def _icon(v):
    k = re.sub(r"[^a-z]", "", str(v or "").lower())
    k = SAME.get(k, k)
    return k if k in ICONS else (k[:-1] if k[:-1] in ICONS else "")


def _list(v):
    return v if isinstance(v, list) else []


def _num(v, d=0.0):
    try:
        return max(0.0, min(100.0, float(str(v).replace("%", "").replace(",", ""))))
    except ValueError:
        return d


def _who(a, names):
    a = a if isinstance(a, dict) else {}
    out = {"name": a.get("name") if isinstance(a.get("name"), str) and a.get("name") in names else (names[0] if names else ""),
           "pose": a.get("pose") if a.get("pose") in POSES else "talk", "mood": a.get("mood") if a.get("mood") in MOODS else "neutral"}
    if _icon(a.get("prop")):
        out["prop"] = _icon(a.get("prop"))
    return out


def _colour(v, d):
    return v if re.fullmatch(r"#[0-9a-fA-F]{6}", str(v or "")) else d


def clean_plan(plan, total):
    """Only known layouts, poses, props and short texts pass, and the scenes cover the whole voice."""
    cast = {}
    for i, (n, c) in enumerate(list((plan.get("cast") or {}).items())[:4] if isinstance(plan.get("cast"), dict) else []):
        c = c if isinstance(c, dict) else {}
        cast[_txt(n, 20) or f"P{i}"] = {"hair": c.get("hair") if c.get("hair") in HAIR else HAIR[i], "haircolor": _colour(c.get("haircolor"), "#4a3428"),
                                       "shirt": _colour(c.get("shirt"), ("#ffc83d", "#6fd08c", "#ff8fc0", "#b48cff")[i])}
    names, scenes, t = list(cast), [], 0.0
    for sc in _list(plan.get("scenes")):
        try:
            a, b = max(t, float(sc["start"])), min(total, float(sc["end"]))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if b - a < 1.0:
            continue
        lay = sc.get("layout") if sc.get("layout") in LAYOUTS else "act"
        o = {"start": a, "end": b, "bg": sc.get("bg") if sc.get("bg") in PLACES else "plain", "title": _txt(sc.get("title"), 44)}
        items = [{"icon": _icon(x.get("icon")), "text": _txt(x.get("text"), 34)} for x in _list(sc.get("items")) if isinstance(x, dict) and _txt(x.get("text"), 34)][:4]
        if lay in ("list", "steps") and len(items) < 2:
            lay = "act"
        if lay == "object" and not _icon(sc.get("icon")):
            lay = "act"
        if lay == "big" and not _txt(sc.get("text"), 24):
            lay = "act"
        if lay == "compare" and not (isinstance(sc.get("left"), dict) and isinstance(sc.get("right"), dict)):
            lay = "act"
        pts = [_num(x) for x in _list(sc.get("points"))][:7]
        if lay == "chart" and len(pts) < 2:
            lay = "act"
        if lay in ("list", "steps"):
            o["items"] = items
        if lay == "compare":
            for k in ("left", "right"):
                q = sc[k]
                o[k] = {"icon": _icon(q.get("icon")) or "question", "label": _txt(q.get("label"), 22)}
                if q.get("value") is not None:
                    o[k].update(value=_num(q.get("value"), 50), show=_txt(q.get("show"), 14))
        if lay == "chart":
            o.update(points=pts, kind="bars" if sc.get("kind") == "bars" else "line", note=_txt(sc.get("note"), 30),
                     labels=[_txt(x, 10) for x in _list(sc.get("labels"))][:len(pts)])
        if lay == "big":
            o.update(text=_txt(sc.get("text"), 24), sub=_txt(sc.get("sub"), 36))
        if lay == "object":
            o["labels"] = [_txt(x, 24) for x in _list(sc.get("labels")) if _txt(x, 24)][:3]
        if lay == "two":
            o.update(a=_who(sc.get("a"), names), b=_who(sc.get("b"), names[1:] or names), say_a=_txt(sc.get("say_a"), 42), say_b=_txt(sc.get("say_b"), 42))
        if lay == "act":
            o["say"] = _txt(sc.get("say"), 42)
        if lay == "act" or sc.get("actor"):
            o["actor"] = _who(sc.get("actor"), names)
        if lay in ("act", "big", "object") and _icon(sc.get("icon")):
            o["icon"] = _icon(sc.get("icon"))
        o["layout"] = lay
        scenes.append(o)
        t = b
    if not scenes:
        raise RuntimeError("The AI couldn't plan the scenes.")
    scenes[0].update(start=0.0, first=True)
    for i in range(len(scenes) - 1):
        scenes[i]["end"] = scenes[i + 1]["start"]
    scenes[-1]["end"] = total
    return cast, scenes


def plan_prompt(opts, segs, total):
    lines = "\n".join(f"[{s['s']:.1f}-{s['e']:.1f}] {s['t']}" for s in segs)[:40000]
    return f"""You direct a funny, clear cartoon explainer video. The voice-over is below with its times. Pick a scene for every
sentence or idea. The website draws the scenes; you only choose from these lists and write short texts.

LAYOUTS (field "layout") and their fields. Every scene also has "bg" and may have "title" (max 6 words):
- "act": one person acts out what is said. "actor", "icon" (a big thing beside them), "say" (a short speech bubble, optional).
- "two": two people talk. "a", "b" (actors), "say_a", "say_b" (short bubbles).
- "compare": "left" and "right": {{"icon","label","value" 0-100 (optional),"show" the text of the value, like "25%"}}.
- "chart": "points" (2-7 numbers 0-100), "kind" "line" or "bars", "labels" (short, optional), "note" (max 5 words), "actor".
- "list": "items": 2-4 of {{"icon","text"}}. "steps": the same, but in order with arrows (how something happens).
- "big": "text" one number or word the voice says (max 14 letters), "sub" (max 5 words), "actor" and "icon" optional.
- "object": one big "icon" with 2-3 short "labels" pointing at its parts or facts.
actor = {{"name": from cast, "pose": {"|".join(POSES)}, "mood": {"|".join(MOODS)}, "prop": an icon in the hand (optional)}}
bg: {", ".join(PLACES)}
icon names (ONLY these): {", ".join(ICONS)}

RULES
- Cover 0.0 to {total:.1f} with no gaps. Scenes are 2.5 to 6 seconds and change on phrase ends.
- The picture must show what the voice says AT THAT MOMENT. Don't repeat a layout twice in a row; at least half are "act" or "two".
- Act it out and make it funny: exaggerated moods, a small joke in a bubble. The same people come back through the video.
- Texts are short, in the voice-over's language, and correct. Never invent numbers or facts: use "big", "chart" values and "compare" values
  only for things the voice really says.
- "title" only when it helps; never copy the whole sentence (captions already show it).
- cast: 1 to 3 people with a name, "hair" ({"|".join(HAIR)}), "haircolor" and "shirt" (#rrggbb).
Topic and wishes from the member: {opts.get("topic", "")[:2000] or "(none)"}

Return ONLY JSON: {{"title": "catchy title", "description": "1-2 sentence caption", "hashtags": ["#..."], "cast": {{"Name": {{"hair":"","haircolor":"","shirt":""}}}},
"scenes": [{{"start": s, "end": s, "layout": "", "bg": "", ...}}]}}

VOICE-OVER:
{lines}"""


def _groups(words):
    out, i = [], 0
    while i < len(words):
        g = [words[i]]
        while len(g) < 4 and i + len(g) < len(words) and words[i + len(g)][0] - g[-1][1] < .35 and not g[-1][2].rstrip().endswith((".", "!", "?", ",")):
            g.append(words[i + len(g)])
        i += len(g)
        out.append([g[0][0], min(words[i][0], g[-1][1] + .6) if i < len(words) else g[-1][1] + .4, g])
    return out


GRAB = r"""import http from 'node:http';import fs from 'node:fs';import path from 'node:path';import {spawn} from 'node:child_process';import {createRequire} from 'node:module';
const require=createRequire(process.env.KIT+'/');const {chromium}=require('playwright');const [from,to,fps,out,crf]=process.argv.slice(2);
const T={'.html':'text/html','.js':'text/javascript','.woff2':'font/woff2'};
const s=http.createServer((q,r)=>{const f=path.join(process.cwd(),path.normalize(decodeURIComponent(q.url.split('?')[0])));fs.readFile(f,(e,d)=>{r.writeHead(e?404:200,{'Content-Type':T[path.extname(f)]||'application/octet-stream'});r.end(d);});});
await new Promise(k=>s.listen(0,'127.0.0.1',k));const b=await chromium.launch({executablePath:process.env.CHROME,args:['--no-sandbox','--disable-dev-shm-usage']});
const p=await b.newPage();const errs=[];p.on('pageerror',e=>errs.push(e.message));await p.goto('http://127.0.0.1:'+s.address().port+'/index.html?render=1');
await p.waitForFunction(()=>window.ready,null,{timeout:60000});
if(out==='events'){const v=await p.evaluate(()=>{for(const k of window.FILM.scenes)for(const q of [.1,.5,.95])window.renderAt(k.start+(k.end-k.start)*q);return window.events();});console.log(JSON.stringify({events:v,errs}));}
else{const f=spawn('ffmpeg',['-y','-v','error','-f','image2pipe','-c:v','mjpeg','-framerate',fps,'-i','-','-vf','scale=out_range=tv:out_color_matrix=bt709,format=yuv420p','-c:v','libx264','-preset','veryfast','-crf',crf,'-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709','-g','60','-threads','1',out],{stdio:['pipe','inherit','inherit']});
const done=new Promise(k=>f.on('close',k));
for(let i=+from;i<+to;i++){const u=await p.evaluate(t=>{window.renderAt(t);return document.getElementById('c').toDataURL('image/jpeg',.93)},i/+fps);if(!f.stdin.write(Buffer.from(u.slice(23),'base64')))await new Promise(k=>f.stdin.once('drain',k));}
f.stdin.end();const c=await done;if(c||errs.length){console.error(errs[0]||'ffmpeg '+c);process.exitCode=1;}}
await b.close();s.close();
"""


def _grab(d, *args, timeout=1800):
    return A._sh(["node", "_grab.mjs", *map(str, args)], cwd=d, timeout=timeout, env=dict(os.environ, KIT=A.KIT))


def render(d, total, out, tick=lambda k: None):
    """Draw every frame, one Chrome per CPU, and join the parts."""
    n = max(1, min(A._cpus(), int(A._mem_mb() // 700), 12))
    frames = int(round(total * FPS))
    size = 4 * FPS                                    # parts of 4 seconds, so the page shows progress and a slow CPU never holds the rest
    parts = [(a, min(frames, a + size), os.path.join(d, f"p{a:06d}.mp4")) for a in range(0, frames, size)]
    done = [0]

    def one(p):
        for k in (0, 1):
            try:
                _grab(d, p[0], p[1], FPS, p[2], 16, timeout=900)
                break
            except Exception:  # noqa: BLE001
                if k:
                    raise
        done[0] += 1
        tick(done[0] / len(parts))
    with ThreadPoolExecutor(n) as ex:
        list(ex.map(one, parts))
    lst = os.path.join(d, "parts.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{p[2]}'\n" for p in parts)
    A._sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out], timeout=600)
    return out


def _sound(audio, total, events, work):
    """The voice with quiet music and a sound on every new picture."""
    import sys
    if A.ASSETS not in sys.path:
        sys.path.insert(0, A.ASSETS)
    import sound
    wav, out = os.path.join(work, "voice.wav"), os.path.join(work, "mix.wav")
    A._sh(["ffmpeg", "-y", "-v", "error", "-i", audio, "-ac", "1", "-ar", "44100", wav])
    whips = [t for t, k in events if k == "whoosh"]
    cues, last = [], -1.0
    for t, k in sorted(events):
        if k != "whoosh" and t - last > .15:
            cues.append({"t": round(t, 3), "kind": k})
            last = t
    sound.mix(wav, total, whips, cues, "playful", out)
    return out


def build(job, audio, opts, segs, total, ask_json, update, outdir):
    look = opts.get("anim") if opts.get("anim") in LOOKS else "doodle"
    w, h = SIZES.get(opts.get("aspect"), SIZES["9:16"])
    work = os.path.abspath("explainer_work")
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(HERE, work)
    update(job, status="picking", progress=24, message="Getting the drawing tools ready…")
    A.setup()
    update(job, status="picking", progress=30, message="The AI is planning the scenes…")
    ask, plan, why = plan_prompt(opts, segs, total), None, ""
    for _ in range(3):
        try:
            plan = ask_json(ask + (f"\n\nYour last answer could not be used ({why}). Return the complete JSON again." if why else ""))
            cast, scenes = clean_plan(plan if isinstance(plan, dict) else {}, total)
            if len(scenes) >= min(3, total / 7):
                break
            why = "too few scenes"
        except Exception as e:  # noqa: BLE001
            why = str(e)[:200]
            print("explainer plan:", why)
    else:
        raise RuntimeError("The AI couldn't plan this video. Try again in a few minutes.")
    words = [[round(a, 3), round(b, 3), x] for s in segs for a, b, x in s["w"] if str(x).strip()]
    title = _txt(plan.get("title"), 90)
    film = {"w": w, "h": h, "look": look, "total": total, "title": re.sub(r"[^\w-]+", "-", title.lower())[:24].strip("-"), "cast": cast, "scenes": scenes,
            "words": words, "captions": bool(opts.get("captions", True)), "groups": _groups(words)}
    with open(os.path.join(work, "film.js"), "w", encoding="utf-8") as f:
        f.write("window.FILM=" + json.dumps(film, ensure_ascii=False) + ";")
    with open(os.path.join(work, "_grab.mjs"), "w") as f:
        f.write(GRAB)
    got = json.loads(_grab(work, 0, 0, FPS, "events", 0, timeout=240).strip().splitlines()[-1])
    if got["errs"]:
        raise RuntimeError("A scene could not be drawn: " + got["errs"][0][:200])
    t0 = time.time()

    def tick(k):
        left = (time.time() - t0) / k * (1 - k)
        update(job, status="cutting", progress=38 + int(50 * k), message=f"Drawing your video… {int(k * 100)}%" + (f", about {max(1, round(left / 60))} min left" if left > 40 else ""))
    update(job, status="cutting", progress=38, message=f"Drawing {len(scenes)} scenes…")
    silent = render(work, total, os.path.join(work, "silent.mp4"), tick)
    print(f"explainer: {len(scenes)} scenes, {total:.1f} s of video drawn in {time.time() - t0:.0f} s")
    update(job, status="cutting", progress=90, message="Adding your voice, music and sounds…")
    mixed = audio
    if opts.get("music", True):
        try:
            mixed = _sound(audio, total, got["events"], work)
        except Exception as e:  # noqa: BLE001
            print("explainer sound failed, voice only:", str(e)[-300:])
    q = {"1440": 1440, "2160": 2160}.get(str(opts.get("quality")), 1080)
    vf = [] if q == 1080 else ["-vf", f"scale={w * q // 1080}:{h * q // 1080}:flags=lanczos"]
    enc = ["-c:v", "copy"] if q == 1080 else [*vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p"]
    name = "explainer.mp4"
    A._sh(["ffmpeg", "-y", "-v", "error", "-i", silent, "-i", mixed, "-map", "0:v", "-map", "1:a", *enc, "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}",
           "-movflags", "+faststart", os.path.join(outdir, name)], timeout=1800)
    return [{"file": name, "raw": "", "title": title or _txt(opts.get("topic"), 80) or "Explainer video", "score": 0, "dur": round(total, 1), "hook": "",
             "description": str(plan.get("description") or "")[:600], "hashtags": [x for x in _list(plan.get("hashtags")) if isinstance(x, str)][:8], "start": 0, "end": total}]
