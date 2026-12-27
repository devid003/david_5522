"""Code-made animation for Skill video, using the free claude-animation-skills kit (MIT, Artem Novitckii):
https://github.com/artemnovitckii/claude-animation-skills

Three ways to draw a video from the member's voice-over:
  * engine "stick-figure": Gemini writes the shot list (canvas code) timed to the voice, headless Chrome renders it.
  * engine "zach-d-films": the same with the three.js 3D cartoon engine (slow on the free server, max 60 s).
  * quick skills (graph, map-route, kurzgesagt, minecraft, ...): Gemini splits the voice-over into scenes, picks a
    skill and writes its spec for each one, HyperFrames renders every scene, then they are joined to the voice.
Everything is drawn in code: no image API, no keys. The caller falls back to AI pictures if this fails.
"""
import json
import os
import re
import shutil
import subprocess
import time
import glob
from concurrent.futures import ThreadPoolExecutor

REPO = "https://github.com/artemnovitckii/claude-animation-skills"
COMMIT = "e225238a715e5533c0c8f1579eb159a2b849760a"   # pinned so a change upstream can't break the worker
ROOT = os.path.expanduser("~/cas")
KIT = os.path.join(ROOT, "kit")
W, H = 1080, 1920
ENGINES = ("stick-figure", "zach-d-films")
QUICK = ("graph", "map-route", "kurzgesagt", "minimalistic-graphics", "dan-koe", "breakdown", "low-poly",
         "minecraft", "roblox", "sims", "ps2", "vox", "anthropic")
SKILL_RULE = "MEMBER'S SKILL (MANDATORY - follow EVERY rule in it exactly: look, colours, characters, camera, pacing, text, do's and don'ts. Where it disagrees with anything below, the skill wins; only the technical rules (function names, timing, no DOM, no Math.random) stay):"
THREE_D = {"breakdown", "low-poly", "minecraft", "roblox", "sims", "ps2", "vox", "map-route"}
ENGINE_3D_MAX = 60
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "anim_assets")
KOKORO_VOICES = ("am_michael", "af_heart", "am_adam", "af_bella", "bf_emma", "bm_george")


def _busy():
    """How many videos (or video parts) this server is making right now (written by the VPS worker)."""
    try:
        return max(1, int(open(os.environ.get("BUSY_FILE", "/work/_busy")).read().strip() or 1))
    except Exception:  # noqa: BLE001
        return 1


def _cpus():
    """CPUs for THIS video: all of them when it's alone, an even share when others are being made too."""
    return max(1, _all_cpus() // _busy())


def _all_cpus():
    try:
        q, p = open("/sys/fs/cgroup/cpu.max").read().split()
        if q != "max":
            return max(1, int(int(q) / int(p)))
    except Exception:  # noqa: BLE001
        pass
    return len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)


def _mem_mb():
    """RAM for THIS video: the container's limit, shared evenly with the other videos being made."""
    return _all_mem_mb() / _busy()


def _all_mem_mb():
    """RAM this container may use (its limit, not the whole machine's), so Chrome isn't killed for memory."""
    try:
        v = open("/sys/fs/cgroup/memory.max").read().strip()
        if v != "max":
            return int(v) / 1048576
    except Exception:  # noqa: BLE001
        pass
    try:
        return int(open("/proc/meminfo").read().split()[1]) / 1024
    except Exception:  # noqa: BLE001
        return 4096


def _sh(cmd, cwd=None, timeout=1800, env=None):
    """Run a command; on timeout kill it AND everything it started (browsers, node), so nothing hangs."""
    import signal
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            p.communicate(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"took longer than {timeout // 60} min, stopped")
    if p.returncode:
        raise RuntimeError(((out or "")[-1500:] + "\n" + (err or "")[-1500:]).strip())
    return out


def _dur(path):
    return float(_sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).strip())


# ---------------------------------------------------------------- setup (once per run, cached by Actions)
def setup(kokoro=False):
    import fcntl
    os.makedirs(os.path.dirname(ROOT) or "/", exist_ok=True)
    with open(ROOT + ".lock", "w") as lk:            # two jobs at once on a VPS: set up one at a time
        fcntl.flock(lk, fcntl.LOCK_EX)
        _setup(kokoro)


def _fps60():
    """Draw the code animation at a real 60 frames a second (the kit draws 30), so motion is smooth."""
    eng = os.path.join(ROOT, "skills", "stick-figure", "engine")
    for rel, pairs in (("template/web/lib.js", [("FPS = 30;", "FPS = 60;")]),
                       ("tools/render.js", [("t * 30)", "t * 60)"), ("[0] * 30)", "[0] * 60)"), ("[1] * 30)", "[1] * 60)"),
                                            ("'-framerate', '30'", "'-framerate', '60'"), ("'-r', '30'", "'-r', '60'")])):
        f = os.path.join(eng, rel)
        try:
            t = open(f, encoding="utf-8").read()
            for a, b in pairs:
                t = t.replace(a, b)
            open(f, "w", encoding="utf-8").write(t)
        except OSError as e:
            print("fps60:", e)


def _setup(kokoro=False):
    if not os.path.isdir(os.path.join(ROOT, ".git")):
        shutil.rmtree(ROOT, ignore_errors=True)
        _sh(["git", "clone", "-q", REPO, ROOT], timeout=600)
    _sh(["git", "-C", ROOT, "checkout", "-q", COMMIT])
    if not os.path.isdir(os.path.join(KIT, "node_modules", "playwright")):
        _sh(["npm", "install", "--silent", "--no-audit", "--no-fund"], cwd=KIT, timeout=900)
    _fps60()
    gsap = os.path.join(KIT, "vendor", "gsap.min.js")
    if not os.path.exists(gsap):
        _sh(["npm", "install", "--silent", "--no-save", "--no-audit", "--no-fund", "gsap@3.12.5"], cwd=KIT, timeout=600)
        os.makedirs(os.path.dirname(gsap), exist_ok=True)
        shutil.copy(os.path.join(KIT, "node_modules", "gsap", "dist", "gsap.min.js"), gsap)
    ready = "/var/tmp/devinity-anim-ready"          # this container already has Chrome and its libraries: skip the slow check
    try:
        chrome = open(ready).read().strip()
        if chrome and os.path.exists(chrome) and not kokoro:
            os.environ["CHROME"] = os.environ["HYPERFRAMES_BROWSER_PATH"] = chrome
            os.environ["NODE_PATH"] = os.path.join(KIT, "node_modules")
            return
    except OSError:
        pass
    # --with-deps needs root (GitHub, VPS). On Hugging Face the system libraries are already in the image.
    _sh(["npx", "--yes", "playwright", "install"] + (["--with-deps"] if os.geteuid() == 0 else []) + ["chromium"], cwd=KIT, timeout=1200)
    chrome = _sh(["node", "-e", "console.log(require('playwright').chromium.executablePath())"], cwd=KIT).strip()
    os.environ["CHROME"] = os.environ["HYPERFRAMES_BROWSER_PATH"] = chrome
    os.environ["NODE_PATH"] = os.path.join(KIT, "node_modules")
    try:
        open(ready, "w").write(chrome)
    except OSError:
        pass
    if kokoro:
        _sh(["pip", "install", "-q", "kokoro-onnx", "soundfile"], timeout=900)
        m = os.path.join(KIT, "models")
        os.makedirs(m, exist_ok=True)
        base = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
        for f in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
            if not os.path.exists(os.path.join(m, f)):
                _sh(["curl", "-fsSL", "--retry", "3", "-o", os.path.join(m, f), base + f], timeout=900)


# ---------------------------------------------------------------- free voice
def kokoro_voice(script, out, voice="am_michael", speed=1.08):
    """script text -> wav, English. The kit's own Kokoro settings (a small beat after the hook and questions)."""
    import numpy as np
    import soundfile as sf
    from kokoro_onnx import Kokoro
    k = Kokoro(os.path.join(KIT, "models", "kokoro-v1.0.onnx"), os.path.join(KIT, "models", "voices-v1.0.bin"))
    voice = voice if voice in KOKORO_VOICES else "am_michael"
    lines = [x.strip() for x in re.split(r"(?<=[.!?])\s+|\n+", script) if x.strip()]
    if not lines:
        raise RuntimeError("Write the script for the AI voice.")
    parts, sr = [], 24000
    for i, line in enumerate(lines):
        s, sr = k.create(line[:500], voice=voice, speed=speed, lang="en-us")
        a = np.where(np.abs(s) > 0.01)[0]
        if len(a):
            s = s[max(0, a[0] - int(.02 * sr)): a[-1] + int(.05 * sr)]
        parts += [s, np.zeros(int((0.24 if i == 0 or line.endswith(("?", "!")) else 0.12) * sr), dtype=s.dtype)]
    sf.write(out, np.concatenate(parts), sr)
    return out


# ---------------------------------------------------------------- quick skills (HyperFrames)
def _skill_doc(name):
    md = open(os.path.join(ROOT, "skills", name, "SKILL.md"), encoding="utf-8").read()
    desc = re.search(r"^description:\s*(.+)$", md, re.M)
    spec = re.search(r"^## Spec\s*\n(.*?)(?=^## )", md, re.S | re.M)
    tl = re.search(r"^Timeline:.*$", md, re.M)
    return (f"### {name}\n{desc.group(1).strip() if desc else ''}\n"
            + (spec.group(1).strip()[:1800] if spec else "") + ("\n" + tl.group(0)[:500] if tl else ""))


def plan_scenes(ask_gemini, opts, segs, total, allowed):
    lines = "\n".join(f"[{s['s']:.1f}-{s['e']:.1f}] {s['t']}" for s in segs)[:40000]
    docs = "\n\n".join(_skill_doc(n) for n in allowed)
    prompt = f"""You are a short-form video director. Turn this voice-over into animated scenes. Each scene is made
by ONE animation skill from the list below, filled in with a JSON spec (only the fields that skill documents).
{(SKILL_RULE + chr(10) + opts.get('skill', '')[:12000]) if opts.get('skill') else ''}
Topic and references from the member: {opts.get('topic', '')[:2000] or '(none)'}

Rules:
- Cover the whole voice-over ({total:.1f} s) with no gaps. Scenes are 3 to 7 seconds and cut on phrase ends.
- Pick the skill whose picture fits what is said (numbers -> graph, a trip or place -> map-route, space or scale
  -> kurzgesagt, a lesson or mindset -> minimalistic-graphics or dan-koe, a product -> breakdown, a funny fail
  -> sims / roblox / ps2, building something -> minecraft, a sad or patient story -> low-poly, a "why" question with
  a place -> vox, a journey or progress -> anthropic). Vary the skills, don't repeat one 3 times in a row
  unless only one skill is allowed.
- On-screen words in every spec must match what the voice says at that moment, in the voice-over's language,
  short (respect each field's character limits). Never invent statistics: use numbers that are said.
Return ONLY JSON: {{"title": "short catchy title", "description": "1-2 sentence caption", "hashtags": ["#..."],
"scenes": [{{"start": s, "end": s, "skill": "name", "spec": {{...}}}}]}}

SKILLS:
{docs}

VOICE-OVER:
{lines}"""
    out = ask_gemini(prompt)
    scenes, t = [], 0.0
    for sc in out.get("scenes", []):
        try:
            a, b = float(sc["start"]), float(sc["end"])
        except (KeyError, TypeError, ValueError):
            continue
        name = sc.get("skill") if sc.get("skill") in allowed else allowed[len(scenes) % len(allowed)]
        a = max(t, a)
        b = min(total, max(b, a + 1.5))
        if b - a < 1.2:
            continue
        scenes.append({"start": a, "end": b, "skill": name, "spec": sc.get("spec") if isinstance(sc.get("spec"), dict) else {}})
        t = b
    if not scenes:
        raise RuntimeError("The AI couldn't plan the scenes.")
    scenes[0]["start"] = 0.0
    for i in range(len(scenes) - 1):
        scenes[i]["end"] = scenes[i + 1]["start"]
    scenes[-1]["end"] = total
    return scenes, out


def _fit(src, dur, out, fps):
    """make a rendered scene exactly `dur` seconds: hold the last frame when it's short, speed up or trim when long"""
    d = _dur(src)
    vf = f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps={fps}"
    if d < dur:
        vf += f",tpad=stop_mode=clone:stop_duration={dur - d + 0.2:.3f}"
        pre = []
    elif d / dur <= 1.5:
        vf = f"setpts=PTS*{dur / d:.4f}," + vf
        pre = []
    else:
        pre = ["-ss", f"{d - dur * 1.5:.3f}"]            # keep the payoff at the end
        vf = f"setpts=PTS*{dur / (dur * 1.5):.4f}," + vf
    _sh(["ffmpeg", "-y", "-v", "error", *pre, "-i", src, "-an", "-vf", vf, "-t", f"{dur:.3f}", "-c:v", "libx264",
         "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p", out])


def render_quick(sc, i, work, fps):
    d = os.path.join(work, f"q{i:03d}")
    os.makedirs(d, exist_ok=True)
    name = sc["skill"]
    builder = os.path.join(ROOT, "skills", name, "build.py")
    out = os.path.join(work, f"part_{i:03d}.mp4")
    # A scene that hangs must not hold the whole video: 2D scenes get 7 min, 3D 15 min, the retry less.
    limit = 480 if name in THREE_D else 300
    tries = [(name, sc["spec"]), (name, {})]
    if name in THREE_D:                                # a 3D scene that won't finish: draw that one scene flat instead
        tries.append(("kurzgesagt", {}))
    for n, (name, spec) in enumerate(tries):            # the AI's spec, then the skill's own defaults, then 2D
        spec = {k: v for k, v in spec.items() if k not in ("out", "template", "hold")}
        builder = os.path.join(ROOT, "skills", name, "build.py")
        p = os.path.join(d, f"s.{name}.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False)
        try:
            _sh(["python3", builder, p], cwd=d, timeout=limit if n == 0 else limit // 2)
            mp4 = os.path.join(d, f"s.{name}.mp4")
            if os.path.exists(mp4):
                _fit(mp4, sc["end"] - sc["start"], out, fps)
                return out
        except Exception as e:  # noqa: BLE001
            print(f"scene {i} ({name}) failed:", str(e)[-600:])
    raise RuntimeError(f"scene {i} couldn't be rendered")


def quick_video(job, opts, segs, total, ask_gemini, update, work, fps):
    style = opts.get("anim", "mix")
    # Auto mix never picks the heavy 3D game looks: on the free server one 3D scene takes 10+ minutes.
    allowed = [q for q in QUICK if q not in THREE_D] if style == "mix" else [style]
    update(job, status="picking", progress=30, message="Planning the animated scenes…")
    scenes, meta = plan_scenes(ask_gemini, opts, segs, total, allowed)
    parts = [None] * len(scenes)
    done = [0]

    def one(i):
        parts[i] = render_quick(scenes[i], i, work, fps)
        done[0] += 1
        update(job, status="cutting", progress=38 + int(50 * done[0] / len(scenes)),
               message=f"Animating scene {done[0]} of {len(scenes)}…")
    # 3D scenes are heavy on the free 4-core server: 2 at a time, 2D ones 3 at a time
    workers = 2 if any(s["skill"] in THREE_D for s in scenes) else 3
    import threading
    import time as _t
    stop, t0 = threading.Event(), _t.time()

    def beat():                                        # the page keeps moving while a long scene renders
        while not stop.wait(30):
            m = int((_t.time() - t0) // 60)
            update(job, status="cutting", progress=38 + int(50 * done[0] / len(scenes)),
                   message=f"Animating scene {min(done[0] + 1, len(scenes))} of {len(scenes)}… ({m} min so far)")
    threading.Thread(target=beat, daemon=True).start()
    try:
        with ThreadPoolExecutor(workers) as ex:
            errs = [f.exception() for f in [ex.submit(one, i) for i in range(len(scenes))]]
    finally:
        stop.set()
    bad = [e for e in errs if e]
    if len(bad) > len(scenes) // 3:
        raise RuntimeError(f"{len(bad)} of {len(scenes)} scenes failed: {bad[0]}")
    for i, p in enumerate(parts):                       # a few failed scenes: stretch the previous one over them
        if p is None:
            src = parts[i - 1] if i and parts[i - 1] else next(x for x in parts if x)
            parts[i] = os.path.join(work, f"part_{i:03d}.mp4")
            _fit(src, scenes[i]["end"] - scenes[i]["start"], parts[i], fps)
    lst = os.path.join(work, "parts.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{p}'\n" for p in parts)
    silent = os.path.join(work, "silent.mp4")
    _sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", silent])
    used = sorted({s["skill"] for s in scenes})
    return silent, meta, f"{len(scenes)} animated scenes ({', '.join(used)})", False, None


# ---------------------------------------------------------------- engines (Gemini writes the shot list)
def _read(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def _code(ask_text, prompt):
    txt = ask_text(prompt)
    m = re.search(r"```(?:js|javascript)?\s*\n(.*?)```", txt, re.S)
    return (m.group(1) if m else txt).strip()


def _words(segs):
    out = []
    for li, s in enumerate(segs):
        for (a, b, w) in s["w"]:
            if w:
                out.append({"w": w, "s": a, "e": b, "line": li})
    return out


def stick_video(job, opts, segs, total, ask_text, update, work, fps):
    eng = os.path.join(ROOT, "skills", "stick-figure", "engine")
    d = os.path.join(work, "reel")
    shutil.copytree(os.path.join(eng, "template"), d)
    shutil.rmtree(os.path.join(d, "audio"), ignore_errors=True)
    words = _words(segs)
    web = os.path.join(d, "web")
    with open(os.path.join(web, "words.js"), "w", encoding="utf-8") as f:
        # captions off: no words for the caption drawer (WORDS is only used for captions)
        f.write("const WORDS=" + json.dumps(words if opts.get("captions", True) else [], ensure_ascii=False) + ";")
    with open(os.path.join(web, "warp.js"), "w") as f:
        f.write("window.WARP=null;")
    shutil.copy(os.path.join(ASSETS, "env2.js"), os.path.join(web, "env2.js"))
    mj = os.path.join(web, "main.js")              # draw the people after the rest of each shot
    mjs = open(mj, encoding="utf-8").read()
    if "flushActors" not in mjs:
        mjs = mjs.replace("s.draw(ctx, t - s.start, t);", "window.__ACTQ = []; s.draw(ctx, t - s.start, t); if (window.flushActors) flushActors(ctx);")
        # never a black/empty frame: a soft sky is always underneath; and a gentle camera push-in on every shot
        mjs = mjs.replace("ctx.fillStyle = '#000'; ctx.fillRect(0, 0, W, H);\n  ctx.save();",
                          "{ const g0 = ctx.createLinearGradient(0, 0, 0, H); g0.addColorStop(0, '#7cc4f0'); g0.addColorStop(1, '#f3e3c8'); "
                          "ctx.fillStyle = g0; ctx.fillRect(0, 0, W, H); }\n  "
                          "window.__Z = 1 + .045 * Math.min(1, Math.max(0, (t - s.start) / Math.max(.5, s.end - s.start)));\n  ctx.save();", 1)
        mjs = mjs.replace("out.drawImage(src, x, 0);", "{ const Z = window.__Z || 1; out.drawImage(src, x - W * (Z - 1) / 2, -H * (Z - 1) / 2, W * Z, H * Z); }", 1)
        open(mj, "w", encoding="utf-8").write(mjs)
    idx = os.path.join(web, "index.html")
    html = open(idx, encoding="utf-8").read()
    if "env2.js" not in html:
        html = html.replace('<script src="env.js"></script>', '<script src="env.js"></script><script src="env2.js"></script>')
        open(idx, "w", encoding="utf-8").write(html)
    lines = "\n".join(f"[{s['s']:.2f}-{s['e']:.2f}] {s['t']}" for s in segs)[:20000]
    skill = _read("skills", "stick-figure", "SKILL.md")
    base = f"""You write web/shots.js for a code-animated stick-figure explainer reel (1080x1920 canvas, 60 fps).
Read the skill, the drawing library and the example shots.js, then write a NEW shots.js for the member's voice-over.

SKILL:
{skill[:9000]}

{(SKILL_RULE + chr(10) + opts.get('skill', '')[:12000]) if opts.get('skill') else 'Member skill: (none)'}
Topic and references: {opts.get('topic', '')[:2000] or '(none)'}

lib.js:
{_read('skills', 'stick-figure', 'engine', 'template', 'web', 'lib.js')}

chars.js:
{_read('skills', 'stick-figure', 'engine', 'template', 'web', 'chars.js')}

env.js:
{_read('skills', 'stick-figure', 'engine', 'template', 'web', 'env.js')}

env2.js (everyday sets and props you should use: city, room, road, house, tree, jeep/car, phone, money, clock,
speech bubbles, arrows, rain, fire, trophy...):
{open(os.path.join(ASSETS, 'env2.js'), encoding='utf-8').read()}

EXAMPLE 1 shots.js (a pirate reel: study how rich each shot is, the camera moves and the acting):
{_read('skills', 'stick-figure', 'engine', 'template', 'web', 'shots.js')}

EXAMPLE 3 shots.js (how to use CAST + actor):
{open(os.path.join(ASSETS, 'example_cast.js'), encoding='utf-8').read()}

EXAMPLE 2 shots.js (an everyday story using env2.js):
{open(os.path.join(ASSETS, 'example_story.js'), encoding='utf-8').read()}

VOICE-OVER with timings (seconds) - {total:.2f} s total:
{lines}

Write the complete new shots.js:
- Same globals as the example (lib.js, chars.js, env.js functions; W, H, FPS). Start with `const SHOTS = [];` after any
  helper consts, then 8 to 16 `SHOTS.push({{start, end, tr, draw(ctx, lt, t)}})` covering 0 to {total:.2f} s with no gaps;
  the last shot ends at exactly {total:.2f}. tr is 'whip' or 'cut'.
- QUALITY like example 1: every shot is a full illustrated scene: a background (sky + city/hills/mountains or a
  room), a ground, 3+ props, and the characters acting out exactly what the voice says at that moment. Never an
  empty or plain background. Use applyCam with depth layers for parallax and a slow push-in or pan in every shot.
- Characters: a const CAST is ALREADY defined before your code (see CAST below). Draw people ONLY with
  actor(ctx, CAST.<name>, {{x, y, s, pose, t, face, flip, prop}}) where pose is stand | walk | run | point | cheer |
  sad | think | shrug | talk. Never redefine CAST, never call drawStick directly, never give a hat that isn't in CAST.
  s is 330-520 for a main character (never smaller than 250). Feet (y) between 1150 and 1500. They gesture, walk (walk cycles), react with faces (eyes/mouth/brows change on the
  words), and things move: cars drive, coins fall, clocks tick, rain falls. Use speech or thought bubbles
  sparingly. NO big title text on screen (no "VENICE NA?!" style headings).
- Use the story's real setting (e.g. a Filipino street with a jeep, a classroom, a kitchen) and draw any missing
  prop yourself in the same style (ink outline 5-6 px, flat colour + soft shade).
- Captions are drawn at y 1250-1420: keep faces, labels and any text OUT of that band.
- On-screen text: NO titles or big words. Only a small sign, label or speech bubble when the story needs it
  (text size under 70), at most one per shot, never overlapping, never on top of a character. No pie charts or dense infographics.
- Prefer the story world (houses, fields, roads, rooms) over flat single-colour backgrounds.
- Everything must be a function of time only: no Math.random (use rng(seed)), no state between frames.
- Never use ctx.filter (no blur, no drop-shadow): it makes rendering 200x slower. Show depth with lighter, hazier colours instead.
- START EVERY SHOT with a full ready-made set from env2.js: `const G = scene(ctx, '<kind>', t, {{night}});` after applyCam
  (kinds: street, city, room, kitchen, classroom, store, farm, park, beach, office, bedroom). It returns the ground y:
  put people's feet near G. Then add the story's own props on top. Never leave large plain single-colour areas.
- People are drawn automatically AFTER everything else in the shot (they can't be hidden by the ground), with real
  arms, legs, clothes, breathing and blinking. Keep them big (s 380-520) and fully on screen, feet between 1200 and 1500.
- Do not draw captions (main.js does). No DOM access. Plain JavaScript only.
Return ONLY the JavaScript code."""
    update(job, status="picking", progress=28, message="AI is casting the characters…")
    cast = _make_cast(opts, segs)
    cast_js = "const CAST = " + json.dumps(cast, ensure_ascii=False) + ";\n"
    base = base.replace("CAST below", "CAST = " + json.dumps(cast, ensure_ascii=False))
    update(job, status="picking", progress=30, message="AI is writing the animation…")
    code, err = _code(ask_text, base), ""
    for attempt in range(3):
        code = re.sub(r"(?m)^\s*(const|let|var)\s+CAST\s*=.*?;\s*$", "", code)
        with open(os.path.join(web, "shots.js"), "w", encoding="utf-8") as f:
            f.write(cast_js + code)
        err = _check_stick(d, eng, total)
        if not err:
            break
        print("shots.js check failed:", err[:600])
        update(job, status="picking", progress=32 + attempt * 2, message="Fixing the animation code…")
        code = _code(ask_text, base + f"\n\nYour previous shots.js failed with this error:\n{err[:2000]}\n\n"
                     f"Previous code:\n{code[:60000]}\n\nReturn the fixed complete shots.js only.")
    if err:
        raise RuntimeError("the animation code didn't run: " + err[:300])
    code = _review_stick(job, d, eng, total, ask_text, base, code, update)
    shots = int(_sh(["node", "-e", "const s=require('fs').readFileSync(process.argv[1],'utf8');"
                     "console.log((s.match(/SHOTS\\.push/g)||[]).length)", os.path.join(web, "shots.js")]).strip())
    n = max(1, min(_cpus(), int(_mem_mb() // 900)))   # one renderer per core, ~900 MB RAM each
    update(job, status="cutting", progress=40, message=f"Rendering {shots} animated shots…")
    _render_shots(job, d, eng, shots, n, update)
    segs_mp4 = sorted(glob.glob(os.path.join(d, "seg", "shot_??.mp4")))
    if len(segs_mp4) != shots:
        raise RuntimeError("some shots failed to render: " + open(os.path.join(d, "seg", "log0.txt")).read()[-400:])
    lst = os.path.join(d, "seg", "list.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{p}'\n" for p in segs_mp4)
    silent = os.path.join(work, "silent.mp4")
    _join_shots(lst, silent, fps, segs_mp4)
    audio = None
    try:
        audio = _stick_sound(d, segs, total, ask_gemini_json(ask_text), work)
    except Exception as e:  # noqa: BLE001
        print("sound mix failed, voice only:", str(e)[-400:])
    return silent, {}, f"stick-figure animation · {shots} shots" + (" · music + sound effects" if audio else ""), True, audio


def _frames(p):
    r = _sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets",
             "-of", "csv=p=0", p]).strip().strip(",")
    return int(r)


def _join_shots(lst, silent, fps, files):
    """Join the shots as they are (instant, no quality lost). Checked: every frame must be there, else encode again."""
    try:
        _sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", silent])
        if _frames(silent) == sum(_frames(p) for p in files):
            return
        print("quick join lost frames, encoding instead")
    except Exception as e:  # noqa: BLE001
        print("quick join off:", str(e)[-200:])
    _sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-r", str(fps), "-c:v", "libx264",
         "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p", silent])


SPLIT = {"site": "", "secret": "", "on": False}   # set by worker.py on the main GitHub server
HELPERS = 59                    # most extra GitHub servers for one video (the site gives fewer on GitHub Free)
# On a VPS (Contabo) the main server only joins: GitHub servers film every part, so a busy VPS never holds a video up.
ALL_GH = not os.environ.get("GITHUB_RUN_ID")


def _site_req(path, data=None, method=None, timeout=120):
    import urllib.request
    req = urllib.request.Request(SPLIT["site"] + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"User-Agent": "autoclip-worker"})
    req.add_unredirected_header("Authorization", "Bearer " + SPLIT["secret"])
    try:
        from worker import site_open                     # rides out the site restarting (502/503)
    except Exception:  # noqa: BLE001
        site_open = None
    with (site_open(req, timeout=timeout) if site_open else urllib.request.urlopen(req, timeout=timeout)) as r:
        return r.read()


PRE = {}


def prewarm(job, n):
    """Wake the GitHub servers while the AI is still writing: they need about a minute to start."""
    if not (SPLIT["on"] and SPLIT["site"]) or PRE.get("t"):
        return
    import threading
    jid = job if isinstance(job, str) else str(getattr(job, "id", job))

    def go():
        try:
            PRE["got"] = _request_helpers(jid, n)
        except Exception as e:  # noqa: BLE001
            print("early helpers off:", str(e)[:150])
    PRE["t"] = threading.Thread(target=go, daemon=True)
    PRE["t"].start()


def _request_helpers(jid, n):
    """-> (how many parts, which parts this server makes itself)"""
    import json as _j
    main = "gh" if os.environ.get("GITHUB_RUN_ID") else "vps" if os.environ.get("UPLOAD_RESULTS") == "1" else "local"
    body = {"job": jid, "n": n, "all": True, "main": main} if ALL_GH else {"job": jid, "n": n, "main": main}
    got = _j.loads(_site_req("/bridge/clipper/helpers", _j.dumps(body).encode(), timeout=120) or b"{}")
    if not got.get("started"):
        raise RuntimeError("no helpers")
    if ALL_GH:                                    # a VPS main: GitHub makes every part
        return int(got["parts"]), [int(k) for k in got.get("missing") or []]
    return int(got["started"]) + 1, [0]


def _helpers(jid, n):
    """The servers already woken by prewarm(), or new ones."""
    t = PRE.pop("t", None)
    if t:
        t.join(120)
        got = PRE.pop("got", None)
        if got:
            return got
    return _request_helpers(jid, n)


def _here(jid):
    """Names of the files waiting for this video (one small question instead of one per file), None = ask for each."""
    try:
        from worker import parts_here
        return parts_here(jid)
    except Exception:  # noqa: BLE001
        return None


def _render_ids(d, eng, ids, n):
    """Render the given shot numbers here with n Chrome windows."""
    os.makedirs(os.path.join(d, "seg"), exist_ok=True)
    procs = []
    for w in range(n):
        mine = ",".join(str(i) for i in ids[w::n])
        if mine:
            procs.append(subprocess.Popen(["node", os.path.join(eng, "tools", "render.js"), "segments", mine], cwd=d,
                                          stdout=open(os.path.join(d, "seg", f"log{w}.txt"), "a"), stderr=subprocess.STDOUT))
    for p in procs:
        p.wait()


def _shot_file(d, i):
    return os.path.join(d, "seg", f"shot_{i:02d}.mp4")


def _render_shots(job, d, eng, shots, n, update):
    """All shots of the video. On GitHub, a long video is split: HELPERS other GitHub servers render some shots
    at the same time and send them back; anything that doesn't come back in time is rendered here."""
    ids = list(range(shots))
    parts = HELPERS + 1
    if not (SPLIT["on"] and SPLIT["site"] and shots >= 6):
        _render_ids(d, eng, ids, n)
        return
    import tarfile
    jid = job if isinstance(job, str) else str(getattr(job, "id", job))
    try:
        tgz = os.path.join(os.path.dirname(d), "bundle.tgz")
        with tarfile.open(tgz, "w:gz") as t:
            t.add(d, arcname="reel", filter=lambda ti: None if "/seg" in ti.name else ti)
        _site_req(f"/bridge/clipper/part/{jid}/bundle.tgz", open(tgz, "rb").read(), timeout=300)
        parts, mine = _helpers(jid, min(HELPERS, max(2, shots)))      # one shot per server when there are enough
        print(f"split rendering: {parts} parts, this server renders {mine or 'none'}")
        update(job, status="cutting", progress=42, message=f"Rendering {shots} shots on {parts - len(mine) + (1 if mine else 0)} servers at once…")
    except Exception as e:  # noqa: BLE001
        print("split rendering off:", str(e)[:200])
        _render_ids(d, eng, ids, n)
        return
    for k in mine:                                   # my share(s)
        _render_ids(d, eng, ids[k::parts], n)
    want = [i for i in ids if not os.path.exists(_shot_file(d, i))]
    t0 = time.time()
    while want and time.time() - t0 < 420:         # wait for the helpers' shots (they start ~2 min later)
        here = _here(jid)
        for i in list(want):
            if here is not None and f"shot_{i:02d}.mp4" not in here:
                continue
            try:
                data = _site_req(f"/bridge/clipper/part/{jid}/shot_{i:02d}.mp4", timeout=120)
                with open(_shot_file(d, i), "wb") as f:
                    f.write(data)
                want.remove(i)
            except Exception:  # noqa: BLE001  (not there yet)
                pass
        if want:
            update(job, status="cutting", progress=40 + int(45 * (shots - len(want)) / shots),
                   message=f"Rendering on several servers… {shots - len(want)} of {shots} shots done")
            time.sleep(3)
    if want:
        print("helpers missed shots", want, "- rendering them here")
        _render_ids(d, eng, want, n)


def help_part(jid, part):
    """A helper GitHub server: get the scene bundle, render its share of the shots, send them back."""
    import tarfile
    k, of = (int(x) for x in part.split("/"))
    setup()
    work = os.path.abspath("anim_work")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    tgz = os.path.join(work, "bundle.tgz")
    for _ in range(90):
        try:
            open(tgz, "wb").write(_site_req(f"/bridge/clipper/part/{jid}/bundle.tgz", timeout=300))
            break
        except Exception:  # noqa: BLE001
            time.sleep(10)
    else:
        print("no bundle")
        return
    with tarfile.open(tgz) as t:
        t.extractall(work)
    d = os.path.join(work, "reel")
    eng = os.path.join(ROOT, "skills", "stick-figure", "engine")
    shots = int(_sh(["node", "-e", "const s=require('fs').readFileSync(process.argv[1],'utf8');"
                     "console.log((s.match(/SHOTS\\.push/g)||[]).length)", os.path.join(d, "web", "shots.js")]).strip())
    mine = list(range(shots))[k::of]
    n = max(1, min(_cpus(), int(_mem_mb() // 900)))
    print(f"helper {k}/{of}: shots {mine}")
    for j in range(0, len(mine), max(1, n)):           # send each shot as soon as it's ready
        now = mine[j:j + max(1, n)]
        _render_ids(d, eng, now, n)
        for i in now:
            f = _shot_file(d, i)
            if os.path.exists(f):
                _site_req(f"/bridge/clipper/part/{jid}/shot_{i:02d}.mp4", open(f, "rb").read(), timeout=300)


def ask_gemini_json(ask_text):
    return ASK_JSON.get("f")


ASK_JSON = {}


CAST_ASK = {}


def _make_cast(opts, segs):
    """The same people, the same look, in every shot (the AI picks them once from the story)."""
    story = " ".join(x["t"] for x in segs)[:3000]
    try:
        out = CAST_ASK["f"](f"""Pick the recurring characters for an animated stick-figure story.
Story: {story}
Topic notes: {opts.get('topic', '')[:800]}
{(SKILL_RULE + chr(10) + opts.get('skill', '')[:6000]) if opts.get('skill') else 'Style notes: (none)'}
For each character (max 5): a short id (lowercase, no spaces), shirt colour: one of red, blue, yellow, green, navy,
purple or a hex colour, and a hat: one of none, salakot, cap, hardhat, hair, longhair, hijab (use hair/longhair for
people with no hat; salakot for a Filipino farmer; hardhat for engineers/workers), optional hatCol hex.
Return ONLY JSON: {{"cast": [{{"id": "david", "cols": "navy", "hat": "salakot", "hatCol": "#d9b46a"}}]}}""")
        cast = {}
        for c in out.get("cast", [])[:5]:
            cid = re.sub(r"[^a-z0-9_]", "", str(c.get("id", "")).lower())[:20] or f"p{len(cast)}"
            cols = c.get("cols", "blue")
            if isinstance(cols, str) and cols.startswith("#"):
                cols = [cols, cols]
            hat = c.get("hat", "hair")
            cast[cid] = {"cols": cols if isinstance(cols, (str, list)) else "blue",
                         "hat": hat if hat in ("none", "salakot", "cap", "hardhat", "hair", "longhair", "hijab") else "hair"}
            if isinstance(c.get("hatCol"), str) and c["hatCol"].startswith("#"):
                cast[cid]["hatCol"] = c["hatCol"][:9]
        if cast:
            return cast
    except Exception as e:  # noqa: BLE001
        print("cast failed:", e)
    return {"main": {"cols": "navy", "hat": "hair"}, "friend": {"cols": "red", "hat": "longhair"}}


def _stills(d, eng, times):
    shutil.rmtree(os.path.join(d, "stills"), ignore_errors=True)
    _sh(["node", os.path.join(eng, "tools", "render.js"), "stills", ",".join(f"{t:.2f}" for t in times)], cwd=d, timeout=600)
    return sorted(glob.glob(os.path.join(d, "stills", "*.jpg")))


def _timed(secs, fn, *a):
    """Run fn but give up after secs (the slow answer is simply ignored)."""
    import queue
    import threading
    q = queue.Queue()
    threading.Thread(target=lambda: q.put(_try(fn, *a)), daemon=True).start()
    try:
        ok, val = q.get(timeout=secs)
    except queue.Empty:
        raise TimeoutError(f"took over {secs} s") from None
    if not ok:
        raise val
    return val


def _try(fn, *a):
    try:
        return True, fn(*a)
    except Exception as e:  # noqa: BLE001
        return False, e


def _review_stick(job, d, eng, total, ask_text, base, code, update):
    """Gemini looks at frames of its own animation and improves it once (empty scenes, bad framing)."""
    try:
        update(job, status="picking", progress=36, message="AI is checking how the animation looks…")
        n_shots = len(re.findall(r"SHOTS\.push", code))
        if n_shots >= 6:
            prewarm(job, min(HELPERS, n_shots))
        imgs = _stills(d, eng, [total * k for k in (.06, .22, .38, .55, .72, .9)])
        small = []
        for i, im in enumerate(imgs):
            o = os.path.join(d, f"rv_{i}.jpg")
            _sh(["ffmpeg", "-v", "error", "-y", "-i", im, "-vf", "scale=540:-1", "-q:v", "4", o])
            small.append(o)
        better = _timed(240, _code, lambda p: ask_text(p, small), base + f"""

Here is your current shots.js:
{code[:60000]}

The attached pictures are frames of it at {', '.join(f'{total * k:.1f}s' for k in (.06, .22, .38, .55, .72, .9))}.
Review them like an art director and fix every one of these: a person with a missing body or limbs, a character
whose look changes between shots (must always be the same CAST entry), two texts overlapping or text on a person,
text inside the caption band (y 1250-1420), empty or flat single-colour backgrounds, characters too small or cut
off, scenes that don't show what the voice says, nothing moving. Then return the improved
complete shots.js (same timings), fixing every problem. Return ONLY the code.""")
        better = re.sub(r"(?m)^\s*(const|let|var)\s+CAST\s*=.*?;\s*$", "", better)
        cast_line = open(os.path.join(d, "web", "shots.js"), encoding="utf-8").read().split("\n", 1)[0]
        with open(os.path.join(d, "web", "shots.js"), "w", encoding="utf-8") as f:
            f.write(cast_line + "\n" + better)
        if not _check_stick(d, eng, total):
            return better
        print("reviewed code failed its check, keeping the first version")
    except Exception as e:  # noqa: BLE001
        print("review skipped:", str(e)[-300:])
    cast_line = open(os.path.join(d, "web", "shots.js"), encoding="utf-8").read().split("\n", 1)[0]
    with open(os.path.join(d, "web", "shots.js"), "w", encoding="utf-8") as f:
        f.write((cast_line + "\n" if cast_line.startswith("const CAST") else "") + code)
    return code


def _stick_sound(d, segs, total, ask_json, work):
    import sys
    sys.path.insert(0, ASSETS)
    import sound
    spans = json.loads(_sh(["node", "-e", "const fs=require('fs');const vm=require('vm');const c={};vm.createContext(c);"
                            "for(const f of ['lib.js','chars.js','env.js','env2.js','words.js','warp.js','shots.js'])"
                            "{try{vm.runInContext(fs.readFileSync('web/'+f,'utf8').replace(/^const |^let /gm,'var '),c)}catch(e){}}"
                            "console.log(JSON.stringify((c.SHOTS||[]).map(s=>[s.start,s.end,s.tr])))"], cwd=d).strip() or "[]")
    whips = [e for (_, e, tr) in spans[:-1] if tr == "whip"]
    cues, mood = [], "playful"
    if ask_json:
        lines = "\n".join(f"[{s['s']:.2f}-{s['e']:.2f}] {s['t']}" for s in segs)[:8000]
        shots = "\n".join(f"shot {i}: {a:.2f}-{b:.2f}" for i, (a, b, _) in enumerate(spans))
        out = ask_json(f"""Add cartoon sound effects to this animated story reel. Voice-over:
{lines}
Shots:
{shots}
Pick the background music mood (playful, warm, tense or epic) and 8-25 sound effects on the key moments
(impacts, reveals, jokes, things appearing). Kinds: {', '.join(sound.KINDS)}.
Return ONLY JSON: {{"mood": "playful", "sfx": [{{"t": seconds, "kind": "pop"}}]}}""")
        cues, mood = out.get("sfx") or [], out.get("mood") or "playful"
    return sound.mix(os.path.join(work, "voice_in.wav"), total, whips, cues, mood, os.path.join(work, "mix.wav"))


def _check_stick(d, eng, total):
    """load the page and draw a few frames; returns the first error or ''"""
    js = """const {chromium}=require('playwright');(async()=>{const b=await chromium.launch({executablePath:process.env.CHROME,
args:['--allow-file-access-from-files']});const p=await b.newPage({viewport:{width:1080,height:1920}});const errs=[];
p.on('pageerror',e=>errs.push(e.message));await p.goto('file://'+process.cwd()+'/web/index.html');
try{const n=await p.evaluate(()=>window.TOTAL_FRAMES);if(!n)errs.push('TOTAL_FRAMES is empty: SHOTS missing?');
for(const f of [0,.13,.31,.5,.69,.87,.99].map(k=>Math.floor(k*(n-1)))){await p.evaluate(f=>{renderFrame(f)},f);}
const spans=await p.evaluate(()=>SHOTS.map(s=>[s.start,s.end]));const last=spans[spans.length-1][1];
if(Math.abs(last-%TOTAL%)>1.5)errs.push('the last shot ends at '+last+' but the voice-over is %TOTAL% s');}
catch(e){errs.push(String(e.message||e));}console.log(JSON.stringify(errs));await b.close();})();""".replace("%TOTAL%", f"{total:.2f}")
    try:
        out = _sh(["node", "-e", js], cwd=d, timeout=300)
        errs = json.loads(out.strip().splitlines()[-1])
        return "; ".join(errs[:3])
    except Exception as e:  # noqa: BLE001
        return str(e)[-800:]


def zach_video(job, opts, segs, total, ask_text, update, work, fps):
    if total > ENGINE_3D_MAX + 1:
        raise RuntimeError(f"3D cartoon works with voice-overs up to {ENGINE_3D_MAX} s on the free server")
    eng = os.path.join(ROOT, "skills", "zach-d-films", "engine")
    d = os.path.join(work, "z3d")
    shutil.copytree(eng, d)
    os.symlink(os.path.join(KIT, "node_modules"), os.path.join(d, "node_modules"))
    caps, cur = [], []
    for w in _words(segs):                       # 1-3 word captions, like the example
        if cur and (len(cur) >= 3 or len(" ".join(x["w"] for x in cur + [w])) > 16 or cur[-1]["w"][-1:] in ".,?!"):
            caps.append([round(cur[0]["s"], 2), " ".join(x["w"] for x in cur).strip(".,")])
            cur = []
        cur.append(w)
    if cur:
        caps.append([round(cur[0]["s"], 2), " ".join(x["w"] for x in cur).strip(".,"), round(cur[-1]["e"] + .3, 2)])
    if not opts.get("captions", True):              # member turned captions off
        caps = []
    lines = "\n".join(f"[{s['s']:.2f}-{s['e']:.2f}] {s['t']}" for s in segs)[:20000]
    src = lambda n: _read("skills", "zach-d-films", "engine", "src", n)  # noqa: E731
    base = f"""You write src/shots.js for a three.js 3D cartoon explainer (Zack D. Films style), 9:16.
SKILL:
{_read('skills', 'zach-d-films', 'SKILL.md')[:8000]}

{(SKILL_RULE + chr(10) + opts.get('skill', '')[:12000]) if opts.get('skill') else 'Member skill: (none)'}
Topic and references: {opts.get('topic', '')[:2000] or '(none)'}

human.js:
{src('human.js')}

props.js:
{src('props.js')}

anim.js:
{src('anim.js')}

materials.js:
{src('materials.js')}

main.js (makeStage, renderAt):
{src('main.js')}

EXAMPLE shots.js (armour vs bullet, for style and API use only):
{src('shots.js')}

VOICE-OVER with timings - {total:.2f} s:
{lines}

Write the complete new src/shots.js with the same imports and exports as the example:
- `export const DURATION = {total:.2f};`
- `export const CAPTIONS = __CAPTIONS__;` exactly like that (it is filled in for you)
- `export const FADES = [];` (or a few dips to black between ideas)
- 6 to 12 shot functions and `export const SHOTS = [...]` covering 0 to DURATION with no gaps (the last ends at DURATION + 1).
- Each shot shows what the voice says then, with makeHuman people (any outfit name from human.js), props from
  props.js or simple new meshes you build with THREE, slow-motion beats and camera moves. update(t) is a pure
  function of t. No Math.random, no DOM, no network.
- No on-screen title text or big words (no 3D text headings); captions are added separately.
Return ONLY the JavaScript code."""
    update(job, status="picking", progress=30, message="AI is writing the 3D animation…")
    code, err = _code(ask_text, base), ""
    for attempt in range(3):
        with open(os.path.join(d, "src", "shots.js"), "w", encoding="utf-8") as f:
            f.write(code.replace("__CAPTIONS__", json.dumps(caps, ensure_ascii=False)))
        err = _check_zach(d, total)
        if not err:
            break
        print("3D shots.js check failed:", err[:600])
        code = _code(ask_text, base + f"\n\nYour previous code failed with:\n{err[:2000]}\n\nPrevious code:\n{code[:60000]}"
                     "\n\nReturn the fixed complete shots.js only (keep `export const CAPTIONS = __CAPTIONS__;`).")
    if err:
        raise RuntimeError("the 3D animation code didn't run: " + err[:300])
    update(job, status="cutting", progress=40, message="Rendering the 3D animation (this one is slow)…")
    n, env = 3, dict(os.environ, GL="swiftshader")
    step = total / n
    procs = [subprocess.Popen(["node", "render.mjs", "video", f"z{k}.mp4", "24", f"{k * step:.3f}", f"{min(total, (k + 1) * step):.3f}"],
                              cwd=d, env=env, stdout=open(os.path.join(d, f"log{k}.txt"), "w"), stderr=subprocess.STDOUT) for k in range(n)]
    for p in procs:
        p.wait()
    parts = [os.path.join(d, f"z{k}.mp4") for k in range(n)]
    if not all(os.path.exists(p) and os.path.getsize(p) > 1000 for p in parts):
        raise RuntimeError("3D render failed: " + open(os.path.join(d, "log0.txt")).read()[-400:])
    lst = os.path.join(d, "list.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{p}'\n" for p in parts)
    silent = os.path.join(work, "silent.mp4")
    _sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-vf", f"scale={W}:{H}:flags=lanczos,fps={fps}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p", silent])
    return silent, {}, "3D cartoon animation", True, None


def _cuts(frames, parts):
    return [round(frames * i / parts) for i in range(parts + 1)]


def _blocky_split(job, story, work, fps, procs, update):
    """Share the 3D filming with other GitHub servers: each films one stretch of frames, this server joins them."""
    import blockyvid
    frames = blockyvid.frames_of(story, fps)
    if frames < 600:                                      # under 10 s: not worth it
        return None
    jid = job if isinstance(job, str) else str(getattr(job, "id", job))
    try:
        sf = blockyvid.save_story(story, work, fps)
        _site_req(f"/bridge/clipper/part/{jid}/blocky_story.json", open(sf, "rb").read(), timeout=120)
        parts, mine = _helpers(jid, min(HELPERS, max(2, frames // 180)))
    except Exception as e:  # noqa: BLE001
        print("blocky split off:", str(e)[:200])
        return None
    print(f"blocky split: {parts} parts, this server films {mine or 'none (only joins)'}")
    update(job, status="cutting", progress=42, message=f"Filming the 3D scenes on {parts - len(mine) + (1 if mine else 0)} servers at once…")
    cuts = _cuts(frames, parts)
    outs = [os.path.join(work, f"blk_part_{k:02d}.mp4") for k in range(parts)]
    for k in mine:                                        # my stretch(es)
        blockyvid.film_range(sf, cuts[k], cuts[k + 1], fps, outs[k], work, procs, None, f"p{k:02d}")
    want = [k for k in range(parts) if k not in mine]
    t0 = time.time()
    while want and time.time() - t0 < 900:
        here = _here(jid)
        for k in list(want):
            if here is not None and f"blk_part_{k:02d}.mp4" not in here:
                continue
            try:
                data = _site_req(f"/bridge/clipper/part/{jid}/blk_part_{k:02d}.mp4", timeout=120)
                with open(outs[k], "wb") as f:
                    f.write(data)
                want.remove(k)
            except Exception:  # noqa: BLE001  (not there yet)
                pass
        if want:
            update(job, status="cutting", progress=45 + int(40 * (parts - len(want)) / parts),
                   message=f"Filming on {parts} servers… {parts - len(want)} of {parts} parts done")
            time.sleep(3)
    for k in want:                                        # a helper never came back: film that part here
        print("blocky helper missed part", k)
        blockyvid.film_range(sf, cuts[k], cuts[k + 1], fps, outs[k], work, procs, None, f"p{k:02d}")
    silent = os.path.join(work, "blocky_silent.mp4")
    blockyvid.join(outs, silent, work, "final")
    return silent


def help_blocky(jid, part):
    """A helper GitHub server: film one stretch of a blocky 3D story and send it back."""
    import blockyvid
    k, of = (int(x) for x in part.split("/"))
    setup()
    work = os.path.abspath("anim_work")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    import json as _j
    story = _j.loads(_site_req(f"/bridge/clipper/part/{jid}/blocky_story.json", timeout=120))
    fps = int(story.get("fps", 60))
    sf = blockyvid.save_story(story, work, fps)
    cuts = _cuts(blockyvid.frames_of(story, fps), of)
    out = os.path.join(work, f"blk_part_{k:02d}.mp4")
    procs = max(1, min(_cpus(), int(_mem_mb() // 700)))
    print(f"blocky helper {k}/{of}: frames {cuts[k]}-{cuts[k + 1]}")
    blockyvid.film_range(sf, cuts[k], cuts[k + 1], fps, out, work, procs, None, f"h{k:02d}")
    _site_req(f"/bridge/clipper/part/{jid}/blk_part_{k:02d}.mp4", open(out, "rb").read(), timeout=300)


def blocky_video(job, opts, segs, total, ask_json, update, work, fps):
    """Animation tab: blocky 3D story (the AI directs the shots, the blocky engine films them)."""
    import blockyvid
    update(job, status="picking", progress=32, message="The AI is directing the 3D scenes…")
    if total >= 10:
        prewarm(job, min(HELPERS, max(2, int(total * fps) // 180)))
    story = blockyvid.plan(ask_json, segs, total, opts)
    update(job, status="cutting", progress=40, message=f"Filming {len(story['shots'])} 3D shots in 1080p 60 fps…")
    procs = max(1, min(_cpus(), int(_mem_mb() // 700)))
    msg = (lambda a, n: update(job, status="cutting", progress=40 + int(45 * a / max(1, n)),
                               message=f"Filming the 3D scenes… {int(100 * a / max(1, n))}%"))
    silent = _blocky_split(job, story, work, fps, procs, update) if SPLIT["on"] and SPLIT["site"] else None
    if silent is None:
        silent = blockyvid.render(story, work, fps, msg, procs=procs)
    return silent, {}, f"blocky 3D story · {len(story['shots'])} shots", True, None


def _check_zach(d, total):
    js = """import {chromium} from 'playwright';import http from 'node:http';import fs from 'node:fs';import path from 'node:path';
const R=process.cwd();const s=http.createServer((q,r)=>{const p=path.join(R,decodeURIComponent(q.url.split('?')[0]));
fs.readFile(p,(e,d)=>{if(e){r.writeHead(404);r.end();return;}r.writeHead(200,{'content-type':p.endsWith('.js')?'text/javascript':p.endsWith('.html')?'text/html':'application/octet-stream'});r.end(d);});}).listen(0,'127.0.0.1');
await new Promise(o=>s.once('listening',o));const b=await chromium.launch({...(process.env.CHROME?{executablePath:process.env.CHROME}:{}),args:['--use-angle=swiftshader','--enable-unsafe-swiftshader','--ignore-gpu-blocklist']});
const p=await b.newPage({viewport:{width:720,height:1280}});const errs=[];p.on('pageerror',e=>errs.push(e.message));
p.on('console',m=>{if(m.type()==='error'&&!/Failed to load resource/.test(m.text()))errs.push(m.text());});
try{await p.goto('http://127.0.0.1:'+s.address().port+'/index.html?render=1');await p.waitForFunction(()=>window.renderAt&&window.ready,null,{timeout:60000});
for(const k of [0,.2,.4,.6,.8,.98]){await p.evaluate(t=>window.renderAt(t),k*%TOTAL%);}}catch(e){errs.push(String(e.message||e));}
console.log(JSON.stringify(errs));await b.close();s.close();""".replace("%TOTAL%", f"{total:.2f}")
    with open(os.path.join(d, "_check.mjs"), "w") as f:
        f.write(js)
    try:
        out = _sh(["node", "_check.mjs"], cwd=d, timeout=600)
        return "; ".join(json.loads(out.strip().splitlines()[-1])[:3])
    except Exception as e:  # noqa: BLE001
        return str(e)[-800:]


# ---------------------------------------------------------------- the whole video
def build(job, audio, opts, segs, total, ask_gemini, ask_text, update, outdir, reel_ass):
    style = opts.get("anim", "mix")
    fps = 60                                  # always 1080p at 60 fps
    work = os.path.abspath("anim_work")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    update(job, status="picking", progress=22, message="Getting the animation tools ready…")
    setup()
    ASK_JSON["f"] = ask_gemini
    CAST_ASK["f"] = ask_gemini
    _sh(["ffmpeg", "-v", "error", "-y", "-i", audio, "-ac", "1", "-ar", "44100", os.path.join(work, "voice_in.wav")])
    # If the chosen look fails: the 2D scene mix, then the stick-figure engine (no image service needed).
    tries = list(dict.fromkeys([style, "mix", "stick-figure"]))
    last = None
    for s in tries:
        try:
            if s == "stick-figure":
                silent, meta, desc, own_caps, mixed = stick_video(job, opts, segs, total, ask_text, update, work, fps)
            elif s == "blocky":
                silent, meta, desc, own_caps, mixed = blocky_video(job, opts, segs, total, ask_gemini, update, work, fps)
            elif s == "zach-d-films":
                silent, meta, desc, own_caps, mixed = zach_video(job, opts, segs, total, ask_text, update, work, fps)
            else:
                silent, meta, desc, own_caps, mixed = quick_video(job, dict(opts, anim=s), segs, total, ask_gemini, update, work, fps)
            break
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"animation style {s} failed:", str(e)[-800:])
            update(job, status="picking", progress=30, message="That animation style failed, trying the scene mix…")
    else:
        raise RuntimeError(f"animation failed: {last}")
    update(job, status="cutting", progress=90, message="Adding your voice…")
    aspect = opts.get("aspect", "9:16")
    ow, oh = {"16:9": (1920, 1080), "1:1": (1080, 1080)}.get(aspect, (W, H))      # caption layout (1080p)
    q = int(opts.get("quality") or 1080) if str(opts.get("quality") or "1080") in ("1080", "1440", "2160") else 1080
    fw, fh = (int(round(ow * q / 1080)) // 2 * 2, int(round(oh * q / 1080)) // 2 * 2)   # real size: 1080p, 2K or 4K
    if aspect != "9:16":                          # the skills draw 9:16: put it on a blurred copy of itself
        fc = (f"[0:v]split[a][b];[a]scale={fw}:{fh}:force_original_aspect_ratio=increase,crop={fw}:{fh},boxblur=30:3[bg];"
              f"[b]scale=-2:{fh}:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
    else:
        fc = f"[0:v]scale={fw}:{fh}:flags=lanczos" if q > 1080 else "[0:v]null"
    if opts.get("captions", True) and not own_caps:
        ass = os.path.join(work, "c.ass")
        with open(ass, "w", encoding="utf-8") as f:
            f.write(reel_ass([x for s in segs for x in s["w"]], 0, total, ow, oh))   # libass scales it to the real size
        fc += f",subtitles={ass}"
    name = "skill_video.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", silent, "-i", mixed or audio, "-filter_complex", fc + "[v]",
           "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-preset", os.environ.get("ENC_PRESET", "fast"), "-crf", "17",
           "-r", str(fps), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
           os.path.join(outdir, name)]
    _sh(cmd, timeout=1800)
    return [{"file": name, "raw": "", "title": (meta.get("title") or opts.get("topic", "")[:80] or "Skill video")[:120],
             "score": 0, "dur": round(total, 1), "hook": "", "description": str(meta.get("description") or desc)[:600],
             "hashtags": [h for h in meta.get("hashtags", []) if isinstance(h, str)][:8], "start": 0, "end": total}]
