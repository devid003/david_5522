"""Skill video: a member's .skill (or prompt) + topic + their own voice-over -> a finished animated video.

  1. Whisper listens to the voice-over (word timings).
  2. Gemini plans scenes that follow the skill's style, timed to the words.
  3. One AI picture per scene (Cloudflare FLUX, then Pollinations; a plain styled card if both fail).
  4. ffmpeg animates each picture (zoom / pan), adds word-by-word captions and the voice, 1080p at 30 or 60 fps.
Max 2 minutes of audio so the free runner stays fast.
"""
import base64
import json
import os
import random
import re
import subprocess
import time
import urllib.parse
import urllib.error
import urllib.request

import styles

MAX_SECONDS = 90
SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}


def _sh(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-700:])
    return r.stdout


def plan(ask_gemini, skill, topic, segs, total, n_hint):
    lines = "\n".join(f"[{s['s']:.1f}-{s['e']:.1f}] {s['t']}" for s in segs)[:60000]
    prompt = f"""You are a video director. Follow this SKILL exactly (style, characters, colors, rules):
---- SKILL START ----
{skill[:20000]}
---- SKILL END ----
TOPIC / REFERENCES from the member: {topic[:3000] or '(none)'}

Below is the member's voice-over ({total:.1f} s) with timestamps. Split it into about {n_hint} scenes that cover the
whole voice-over with no gaps (each 2-6 s, cut on sentence or phrase ends). For each scene write ONE image prompt in
the SKILL's visual style that shows what is being said at that moment, keeping characters consistent between scenes.
If the skill does not say the visual style, use: "3D Pixar-style animated film still, soft cinematic lighting,
shallow depth of field, rich colors, expressive cartoon characters". Describe every recurring character ONCE in
"characters" (species, colors, clothes, size) and repeat that exact description in every prompt where they appear.
Return ONLY JSON: {{"style": "one line describing the shared look to add to every prompt",
"characters": "fixed description of each recurring character",
"scenes": [{{"start": s, "end": s, "prompt": "detailed image prompt", "motion": "zoom_in|zoom_out|pan_left|pan_right|pan_up|still",
"text": "optional 1-4 word on-screen text or empty"}}]}}

VOICE-OVER:
{lines}"""
    out = ask_gemini(prompt)
    scenes, t = [], 0.0
    for sc in out.get("scenes", []):
        try:
            a, b = float(sc["start"]), float(sc["end"])
        except (KeyError, TypeError, ValueError):
            continue
        a = max(t, a)
        b = min(total, max(b, a + 1.0))
        if b - a < 0.8:
            continue
        scenes.append({"start": a, "end": b, "prompt": str(sc.get("prompt") or topic)[:900],
                       "motion": str(sc.get("motion") or "zoom_in"), "text": str(sc.get("text") or "")[:40]})
        t = b
    if not scenes:
        raise RuntimeError("The AI couldn't plan scenes for this voice-over.")
    scenes[0]["start"] = 0.0
    for i in range(len(scenes) - 1):           # no gaps: each scene runs until the next one starts
        scenes[i]["end"] = scenes[i + 1]["start"]
    scenes[-1]["end"] = total
    look = (str(out.get("style") or "") + ". " + str(out.get("characters") or "")).strip(". ")[:600]
    return scenes, look


_GIMG = {"model": None, "tried": False}


def _gemini_image_model(key):
    if _GIMG["tried"]:
        return _GIMG["model"]
    _GIMG["tried"] = True
    try:
        req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                     headers={"x-goog-api-key": key})
        with urllib.request.urlopen(req, timeout=30) as r:
            ms = [m["name"].split("/", 1)[-1] for m in json.loads(r.read()).get("models", [])
                  if "generateContent" in (m.get("supportedGenerationMethods") or []) and "image" in m["name"]
                  and "imagen" not in m["name"]]
        ms.sort(key=lambda n: ("preview" not in n, n), reverse=True)
        _GIMG["model"] = ms[0] if ms else None
        print("gemini image model:", _GIMG["model"])
    except Exception as e:  # noqa: BLE001
        print("gemini image list:", str(e)[:200])
    return _GIMG["model"]


def _gemini(cfg, prompt, w, h, out, ref=None):
    key = cfg.get("gemini_key")
    model = _gemini_image_model(key) if key else None
    if not model:
        return False
    ratio = "9:16" if h > w else ("16:9" if w > h else "1:1")
    parts = []
    if ref and os.path.exists(ref):
        with open(ref, "rb") as f:
            parts.append({"inline_data": {"mime_type": "image/png", "data": base64.b64encode(f.read()).decode()}})
        parts.append({"text": "Keep the same characters, look and style as this reference picture. New scene: "})
    parts.append({"text": f"{prompt}. Aspect ratio {ratio}. No text, no captions, no watermark."})
    body = {"contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": ratio}}}
    for attempt in range(2):
        try:
            req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                         data=json.dumps(body).encode(), method="POST",
                                         headers={"x-goog-api-key": key, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                j = json.loads(r.read())
            for p in j["candidates"][0]["content"]["parts"]:
                d = p.get("inlineData") or p.get("inline_data")
                if d and d.get("data"):
                    with open(out, "wb") as f:
                        f.write(base64.b64decode(d["data"]))
                    return True
            return False
        except urllib.error.HTTPError as e:
            print("gemini image:", e.code, e.read(300).decode("utf-8", "replace")[:200])
            if e.code in (429, 503) and attempt == 0:
                import time
                time.sleep(20)
                continue
            if e.code in (400, 403, 404):
                _GIMG["model"] = None        # not on this key's free plan: stop trying
            return False
        except Exception as e:  # noqa: BLE001
            print("gemini image:", str(e)[:200])
            return False
    return False


def _cloudflare(cfg, prompt, w, h, out):
    acct, tok = cfg.get("cf_account"), cfg.get("cf_token")
    if not (acct and tok):
        return False
    req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/flux-1-schnell",
                                 data=json.dumps({"prompt": prompt, "steps": 6}).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            j = json.loads(r.read())
        b64 = (j.get("result") or {}).get("image")
        if not b64:
            return False
        with open(out, "wb") as f:
            f.write(base64.b64decode(b64))
        return True
    except Exception as e:  # noqa: BLE001
        print("cloudflare image:", str(e)[:200])
        return False


def _pollinations(cfg, prompt, w, h, out, seed):
    key = cfg.get("pollinations_key")
    q = urllib.parse.urlencode({"width": w, "height": h, "seed": seed, "model": "flux", "nologo": "true", "private": "true"})
    url = "https://gen.pollinations.ai/image/" + urllib.parse.quote(prompt[:900], safe="") + "?" + q
    req = urllib.request.Request(url, headers={"Accept": "image/*", **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=150) as r:
            if not (r.headers.get("Content-Type") or "").startswith("image/"):
                return False
            with open(out, "wb") as f:
                f.write(r.read())
        return True
    except Exception as e:  # noqa: BLE001
        print("pollinations image:", str(e)[:200])
        return False


def _card(text, w, h, out, seed):
    col = random.Random(seed).choice(["0x1d2b53", "0x3b1f4f", "0x14403a", "0x4a2a12"])
    with open(f"card_{seed}.txt", "w", encoding="utf-8") as f:
        f.write(styles.wrap(text or " ", 22))
    _sh(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={col}:s={w}x{h}", "-frames:v", "1", "-vf",
         f"drawtext=fontfile={styles.FONT}:textfile=card_{seed}.txt:fontsize={int(min(w, h) * 0.07)}:fontcolor=white:"
         f"x=(w-text_w)/2:y=(h-text_h)/2:line_spacing=14", out])


_MONID = {"ep": None, "tried": False}


MONID_NOTE = []
MONID_DONE = []           # one entry per picture really drawn with the member's own key


def _monid_call(key, path, body, timeout=120):
    req = urllib.request.Request("https://api.monid.ai" + path, data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                          "User-Agent": "devinity-worker"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:            # Monid says why in {code, message}: keep it, not just "400"
        body = e.read(2000).decode("utf-8", "replace")
        try:
            j = json.loads(body)
            why = str(j.get("message") or j.get("error") or j.get("code") or body)[:200]
        except Exception:  # noqa: BLE001
            why = body[:200]
        raise MonidError(e.code, why) from None


class MonidError(Exception):
    def __init__(self, code, why):
        super().__init__(f"HTTP {code}: {why}")
        self.code, self.why = code, why


def _monid_inputs(key, ep):
    """Which input fields this image tool accepts (asked once), so we never send one it refuses."""
    if "fields" in _MONID:
        return _MONID["fields"]
    names = set()
    try:
        res = _monid_call(key, "/v1/inspect", {"provider": ep[0], "endpoint": ep[1]}, timeout=60)

        def keys(x):
            if isinstance(x, dict):
                props = x.get("properties")
                if isinstance(props, dict):
                    names.update(props.keys())
                for v in x.values():
                    keys(v)
            elif isinstance(x, list):
                for v in x:
                    keys(v)
        keys(res)
        print("monid image inputs:", sorted(names)[:20])
    except Exception as e:  # noqa: BLE001
        print("monid inspect:", str(e)[:200])
    _MONID["fields"] = names
    return names


def _walk(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)
    else:
        yield x


def _monid_endpoint(key):
    """Find OpenAI's (ChatGPT) text-to-image endpoint on Monid once. Nothing else is used."""
    if _MONID["tried"]:
        return _MONID["ep"]
    _MONID["tried"] = True
    try:
        res = _monid_call(key, "/v1/discover", {"query": "openai gpt image generate image from text prompt"})
        cands = []
        for it in _walk_items(res):
            prov, ep = str(it.get("provider", "")), str(it.get("endpoint", ""))
            txt = (prov + " " + ep + " " + str(it.get("name", "")) + " " + str(it.get("description", ""))).lower()
            # ChatGPT (OpenAI GPT Image) only: no other image tool on Monid
            if prov and ep and "openai" in prov.lower() and "image" in txt \
                    and not any(b in txt for b in ("edit", "upscale", "remove", "video", "variation")):
                cands.append((0, prov, ep))
        cands.sort()
        _MONID["ep"] = (cands[0][1], cands[0][2]) if cands else None
        print("monid image endpoint:", _MONID["ep"])
    except Exception as e:  # noqa: BLE001
        print("monid discover:", str(e)[:200])
    return _MONID["ep"]


def _walk_items(x):
    if isinstance(x, dict):
        if "provider" in x and "endpoint" in x:
            yield x
        for v in x.values():
            yield from _walk_items(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk_items(v)


def _monid(cfg, prompt, w, h, out):
    """Member's own Monid key: draws the picture with ChatGPT images (OpenAI GPT Image) through Monid only."""
    key = cfg.get("monid_key")
    if not key:
        return False
    if _MONID.get("down", 0) >= 2:          # Monid failed twice: don't make every picture wait for it
        return False
    ep = _monid_endpoint(key)
    if not ep:
        MONID_NOTE.append("Monid: no ChatGPT image tool found for this key")
        return False
    size = "1024x1536" if h > w else ("1536x1024" if w > h else "1024x1024")
    try:
        fields = _monid_inputs(key, ep)
        # what each GPT Image setting should be when the tool needs it
        defaults = {"size": size, "quality": "medium", "n": 1, "background": "auto", "output_format": "png",
                    "moderation": "auto", "output_compression": 90, "style": "vivid", "response_format": "b64_json"}
        inp = {"prompt": prompt[:3800], "size": size, "quality": "medium"}
        if fields:                                        # the tool listed its settings: send only those it knows
            for k in [k for k in inp if k != "prompt" and k not in fields and len(fields) > 2]:
                inp.pop(k)
        for _try in range(3):
            try:
                res = _monid_call(key, "/v1/run", {"provider": ep[0], "endpoint": ep[1], "input": inp}, timeout=150)
                break
            except MonidError as e:
                if e.code != 400 or _try == 2:
                    raise
                need = re.findall(r"body\.(\w+): Invalid input: expected \w+, received undefined", e.why)
                bad = re.findall(r"body\.(\w+): (?:Unrecognized|Invalid option|Invalid enum|Invalid input: expected (?!\w+, received undefined))", e.why)
                changed = False
                for k in need:                            # a setting the tool requires: add it
                    if k in defaults and k not in inp:
                        inp[k], changed = defaults[k], True
                for k in bad:                             # a setting it refuses: drop it
                    if k in inp and k != "prompt":
                        inp.pop(k)
                        changed = True
                if not changed:
                    raise
                print("monid image: adjusted the settings (" + e.why[:120] + ")")
                _MONID["fields"] = set(inp)
        for _ in range(30):                               # async tools: wait for the result
            if str(res.get("status", "")).upper() in ("COMPLETED", "FAILED", "BLOCKED", "STOPPED", "TIMED_OUT"):
                break
            time.sleep(4)
            res = _monid_call(key, f"/v1/runs/{res.get('runId')}", None)
        if str(res.get("status", "")).upper() != "COMPLETED":
            why = f"{res.get('status')} {str(res.get('providerResponse') or res.get('reason') or res.get('error') or '')[:160]}"
            print("monid image:", why)
            MONID_NOTE.append("Monid: " + why)
            _MONID["down"] = _MONID.get("down", 0) + 1
            return False
        for v in _walk(res.get("output")):
            if not isinstance(v, str):
                continue
            if v.startswith("http") and any(e in v.lower() for e in (".png", ".jpg", ".jpeg", ".webp", "image")):
                with urllib.request.urlopen(urllib.request.Request(v, headers={"User-Agent": "devinity-worker"}), timeout=120) as r, \
                        open(out, "wb") as f:
                    f.write(r.read())
                return True
            if len(v) > 2000 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", v[:4000]):
                with open(out, "wb") as f:
                    f.write(base64.b64decode(v))
                return True
            if v.startswith("data:image"):
                with open(out, "wb") as f:
                    f.write(base64.b64decode(v.split(",", 1)[1]))
                return True
        print("monid image: no picture in the answer")
        MONID_NOTE.append("Monid: answered without a picture")
    except Exception as e:  # noqa: BLE001
        print("monid image:", str(e)[:200])
        MONID_NOTE.append("Monid: " + str(e)[:160])
    _MONID["down"] = _MONID.get("down", 0) + 1
    return False


def image(cfg, prompt, w, h, out, seed, ref=None, card_text="", cards=True):
    """Gemini (keeps characters the same using the first picture), then Cloudflare, then Pollinations,
    then a plain card, so a scene is never missing."""
    if cfg.get("pic_first") == "pollinations" and cfg.get("pollinations_key") and _pollinations(cfg, prompt, w, h, out, seed):
        return "ai"                                  # the member picked Pollinations (owner's key: no watermark)
    if cfg.get("monid_key") and _monid(cfg, prompt, w, h, out):
        MONID_DONE.append(out)
        return "ai"
    if _gemini(cfg, prompt, w, h, out, ref) \
            or _cloudflare(cfg, prompt, w, h, out) or _pollinations(cfg, prompt, w, h, out, seed):
        return "ai"
    if not cards:
        return "none"
    _card(card_text, w, h, out, seed)          # never print the picture prompt on screen
    return "card"


def scene_clip(img, sc, w, h, fps, out):
    d = max(0.5, sc["end"] - sc["start"])
    n = max(2, int(round(d * fps)))
    p = "on/%d" % (n - 1)                       # 0 -> 1 over the scene
    m = sc["motion"]
    z = {"zoom_in": f"1.02+0.09*{p}", "zoom_out": f"1.11-0.09*{p}"}.get(m, "1.08")
    x = {"pan_left": f"(iw-iw/zoom)*(1-{p})", "pan_right": f"(iw-iw/zoom)*{p}"}.get(m, "(iw-iw/zoom)/2")
    y = {"pan_up": f"(ih-ih/zoom)*(1-{p})"}.get(m, "(ih-ih/zoom)/2") + f"+(ih-ih/zoom)*0.06*sin(on/{fps}*1.6)"
    if m == "still":
        z = "1.02"
    vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
          f"zoompan=z='{z}':x='{x}':y='{y}':d={n}:s={w}x{h}:fps={fps},"
          f"fade=t=in:st=0:d=0.18,fade=t=out:st={max(0, d - 0.18):.2f}:d=0.18,format=yuv420p")
    _sh(["ffmpeg", "-y", "-loop", "1", "-i", img, "-vf", vf, "-frames:v", str(n), "-r", str(fps),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", out])


class PicturesDown(RuntimeError):
    """No AI picture service is answering: better to animate in code than to show plain text cards."""


def build(job, audio, opts, segs, total, ask_gemini, cfg, update, outdir, allow_cards=False):
    w, h = SIZES.get(opts.get("aspect", "9:16"), SIZES["9:16"])
    fps = 60                                  # always 1080p at 60 fps
    scenes, look = plan(ask_gemini, opts.get("skill", ""), opts.get("topic", ""), segs, total, max(4, int(total / 3.5)))
    made = {"ai": 0, "card": 0}
    imgs = [f"scene_{i:03d}.png" for i in range(len(scenes))]

    def draw(i, ref):
        p = scenes[i]["prompt"] + (", " + look if look else "") + ", no text, no letters, no words"
        return image(cfg, p, w, h, imgs[i], 1000 + i, ref, scenes[i].get("text", ""), cards=False)

    # 1) the first picture alone: it fixes the characters and the look for all the others
    update(job, status="cutting", progress=40, message=f"Drawing scene 1 of {len(scenes)}…")
    first = draw(0, None)
    if first != "ai" and not allow_cards:
        raise PicturesDown("AI picture services are busy")
    made[first if first == "ai" else "card"] += 1
    ref = imgs[0] if first == "ai" else None
    # 2) the rest three at a time (much faster), each copying the first picture's characters and style
    from concurrent.futures import ThreadPoolExecutor
    done_n = [1]
    def one(i):
        k = draw(i, ref)
        done_n[0] += 1
        update(job, status="cutting", progress=40 + int(45 * done_n[0] / len(scenes)),
               message=f"Drawing scene {done_n[0]} of {len(scenes)}…")
        return i, k
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, range(1, len(scenes))))
    good = [0] if first == "ai" else []
    for i, k in res:
        if k == "ai":
            good.append(i)
    for i, k in sorted(res):
        if k == "ai":
            made["ai"] += 1
        elif good:                                   # a missing picture: reuse the nearest good one (new camera move)
            src = min(good, key=lambda g: abs(g - i))
            import shutil
            shutil.copy(imgs[src], imgs[i])
            scenes[i]["motion"] = ["zoom_out", "pan_left", "pan_right", "zoom_in"][i % 4]
            made["ai"] += 1
        else:
            _card(scenes[i].get("text", ""), w, h, imgs[i], 1000 + i)
            made["card"] += 1
    if first != "ai":
        if good:
            import shutil
            shutil.copy(imgs[good[0]], imgs[0])
        else:
            _card(scenes[0].get("text", ""), w, h, imgs[0], 1000)
    parts = []
    for i, sc in enumerate(scenes):
        part = f"part_{i:03d}.mp4"
        scene_clip(imgs[i], sc, w, h, fps, part)
        parts.append(part)
    mon = ""
    if cfg.get("monid_key"):                         # tell the member what their own key really paid for
        mon = f" · {len(MONID_DONE)} of {len(scenes)} drawn with your Monid key"
        if len(MONID_DONE) < len(scenes):
            update(job, status="cutting", progress=87, message=f"⚠️ {len(MONID_DONE)} of {len(scenes)} pictures came from your Monid key, "
                   "the rest are free pictures" + (f" ({MONID_NOTE[0][:140]})" if MONID_NOTE else ""))
    update(job, status="cutting", progress=88, message="Putting it together with your voice…")
    with open("parts.txt", "w") as f:
        f.writelines(f"file '{p}'\n" for p in parts)
    _sh(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "parts.txt", "-c", "copy", "video.mp4"])
    vf = []
    if opts.get("captions", True):
        rng = random.Random(job)
        with open("sv.ass", "w", encoding="utf-8") as f:
            words = [x for s in segs for x in s["w"]]
            txt = styles.reel_ass(words, 0, total, w, h) if opts.get("caption_look", "reel") == "reel" else styles.caption_ass(words, 0, total, rng).replace(f"PlayResX: {styles.W}", f"PlayResX: {w}").replace(
                f"PlayResY: {styles.H}", f"PlayResY: {h}")
            f.write(txt)
        vf.append("subtitles=sv.ass")
    q = int(opts.get("quality") or 1080) if str(opts.get("quality") or "1080") in ("1080", "1440", "2160") else 1080
    if q > 1080:                              # 2K / 4K: scale up first, the captions (laid out at 1080p) scale with it
        vf.insert(0, f"scale={int(round(w * q / 1080)) // 2 * 2}:{int(round(h * q / 1080)) // 2 * 2}:flags=lanczos")
    name = "skill_video.mp4"
    cmd = ["ffmpeg", "-y", "-i", "video.mp4", "-i", audio]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", os.environ.get("ENC_PRESET", "medium"), "-crf", "17", "-r", str(fps),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
            os.path.join(outdir, name)]
    _sh(cmd)
    return [{"file": name, "raw": "", "title": opts.get("topic", "")[:80] or "Skill video", "score": 0,
             "dur": round(total, 1), "hook": "", "description": f"{len(scenes)} scenes · {made['ai']} AI pictures"
             + mon + (f" · {made['card']} text cards (image service was busy)" if made["card"] else ""), "hashtags": [],
             "start": 0, "end": total}]
