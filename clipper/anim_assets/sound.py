"""Music and sound effects made in code, for the stick-figure engine (no samples, no keys).
Synth recipes adapted from claude-animation-skills (MIT, Artem Novitckii).

    mix(voice_wav, total, whips, cues, mood, out_wav)
cues: [{"t": seconds, "kind": one of KINDS}]   mood: playful | tense | warm | epic
"""
import numpy as np
import soundfile as sf
from scipy import signal

SR = 44100
KINDS = ("whoosh", "thud", "pop", "boing", "sparkle", "tick", "chime", "clang", "heartbeat", "riser", "scribble", "tweet")
rng = np.random.default_rng(3)


def T(n):
    return np.arange(n) / SR


def bp(x, lo, hi, order=2):
    b, a = signal.butter(order, [lo / (SR / 2), min(hi / (SR / 2), .99)], "band")
    return signal.lfilter(b, a, x)


def lp(x, f, order=2):
    b, a = signal.butter(order, f / (SR / 2), "low")
    return signal.lfilter(b, a, x)


def hp(x, f, order=2):
    b, a = signal.butter(order, f / (SR / 2), "high")
    return signal.lfilter(b, a, x)


def place(buf, x, at, g=1.0):
    i = int(at * SR)
    j = min(len(buf), i + len(x))
    if 0 <= i < len(buf):
        buf[i:j] += x[:j - i] * g


def whoosh(dur=.35, up=True):
    n = int(dur * SR); x = rng.standard_normal(n); t = T(n)
    lo, hi = bp(x, 250, 1200), bp(x, 1500, 6000); k = np.linspace(0, 1, n) if up else np.linspace(1, 0, n)
    return (lo * (1 - k) + hi * k) * np.sin(np.pi * np.clip(t / dur, 0, 1)) ** 1.5 * 1.6


def thud(f0=70, dur=.35, g=1):
    n = int(dur * SR); t = T(n); f = f0 * (1 + 1.5 * np.exp(-t * 30))
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 12) + lp(rng.standard_normal(n), 900) * np.exp(-t * 40) * .6
    return x * g


def clang(f0=520, dur=1.0):
    n = int(dur * SR); t = T(n); x = np.zeros(n)
    for k, (r, a, d) in enumerate([(1, 1, 5), (2.76, .6, 7), (5.4, .4, 10), (8.9, .25, 14), (1.5, .5, 6)]):
        x += a * np.sin(2 * np.pi * f0 * r * t + k) * np.exp(-t * d)
    return x * .5 + hp(rng.standard_normal(n), 2000) * np.exp(-t * 60) * .4 + thud(90, dur, .7)[:n]


def pluck(f, dur=.5):
    n = int(dur * SR); p = max(2, int(SR / f)); buf = rng.uniform(-1, 1, p)
    reps = int(np.ceil(n / p)); cur = buf.copy(); chunks = []
    for _ in range(reps):
        chunks.append(cur.copy()); cur = .5 * (cur + np.roll(cur, -1)) * .995
    return np.concatenate(chunks)[:n]   # Karplus-Strong, one period at a time


def chime(f=1760, dur=.8):
    n = int(dur * SR); t = T(n)
    return (np.sin(2 * np.pi * f * t) + .5 * np.sin(2 * np.pi * f * 2.01 * t) + .3 * np.sin(2 * np.pi * f * 3 * t)) * np.exp(-t * 6) * np.minimum(1, t / .003) * .5


def sparkle():
    out = np.zeros(int(.7 * SR))
    for i, f in enumerate([2093, 2637, 3136, 4186]):
        place(out, chime(f, .5) * .5, i * .05)
    return out


def tick():
    n = int(.04 * SR); t = T(n)
    return hp(rng.standard_normal(n), 3000) * np.exp(-t * 200) * .8 + np.sin(2 * np.pi * 2400 * t) * np.exp(-t * 150) * .4


def pop(f=600):
    n = int(.12 * SR); t = T(n); fr = f * (1 + 20 * t)
    return np.sin(2 * np.pi * np.cumsum(fr) / SR) * np.exp(-t * 40)


def boing(f=220, dur=.5):
    n = int(dur * SR); t = T(n); fr = f * (1 + .35 * np.sin(2 * np.pi * 9 * t) * np.exp(-t * 3)) * (1 + t)
    return np.sin(2 * np.pi * np.cumsum(fr) / SR) * np.exp(-t * 5) * .6


def tweet():
    out = np.zeros(int(1.2 * SR))
    for i in range(4):
        n = int(.1 * SR); t = T(n); fr = 3200 + 900 * np.sin(2 * np.pi * 30 * t)
        place(out, np.sin(2 * np.pi * np.cumsum(fr) / SR) * np.sin(np.pi * t / .1) * .25, i * .25)
    return out


def scribble(dur=.18):
    n = int(dur * SR); t = T(n)
    return bp(rng.standard_normal(n), 1500, 6000) * (.5 + .5 * np.sin(2 * np.pi * 30 * t)) * np.sin(np.pi * t / dur) * .5


def riser(dur=2.5):
    n = int(dur * SR); t = T(n); f = 200 * (2 ** (t / dur * 2.5))
    return (np.sin(2 * np.pi * np.cumsum(f) / SR) * .3 + bp(rng.standard_normal(n), 800, 5000) * .3 * (t / dur)) * (t / dur) ** 2


def heartbeat():
    out = np.zeros(int(.8 * SR)); place(out, thud(55, .3, .8), 0); place(out, thud(50, .3, .6), .22); return out


SFX = {"whoosh": (lambda: whoosh(.4), .35), "thud": (lambda: thud(65, .4), .5), "pop": (lambda: pop(550), .35),
       "boing": (lambda: boing(280, .45), .35), "sparkle": (sparkle, .3), "tick": (tick, .35), "chime": (lambda: chime(1320, 1.0), .3),
       "clang": (lambda: clang(500), .5), "heartbeat": (heartbeat, .45), "riser": (lambda: riser(2.5), .4),
       "scribble": (scribble, .45), "tweet": (tweet, .5)}


def midi(m):
    return 440 * 2 ** ((m - 69) / 12)


_PC = {}


def pizz(m, dur=.45):
    k = (m, round(dur, 2))
    if k not in _PC:
        x = pluck(midi(m), dur); t = T(len(x))
        x = bp(x, 180, 3500) * np.exp(-t * 7)
        _PC[k] = x / (np.max(np.abs(x)) + 1e-9)
    return _PC[k]


def glock(m, dur=1.0):
    n = int(dur * SR); t = T(n); f = midi(m)
    x = np.sin(2 * np.pi * f * t) + .35 * np.sin(2 * np.pi * f * 2.76 * t) * np.exp(-t * 6)
    return x * np.exp(-t * 3.5) * np.minimum(1, t / .002) * .5


def pad(ms, dur):
    n = int(dur * SR); t = T(n); x = np.zeros(n)
    for m in ms:
        for d in (-.004, 0, .005):
            ph = np.cumsum(np.full(n, midi(m) * (1 + d))) / SR; x += 2 * (ph % 1) - 1
    x = lp(x / (len(ms) * 3), 1100)
    return x * np.minimum(1, t / .5) * np.minimum(1, (dur - t) / .5)


MOODS = {  # (bpm, progression [(root, chord)], glock motif, pad?)
    "playful": (104, [(38, (62, 65, 69)), (43, (62, 67, 71)), (38, (62, 65, 69)), (45, (61, 64, 67))], True, False),
    "warm": (84, [(36, (60, 64, 67)), (43, (59, 62, 67)), (45, (60, 64, 69)), (41, (60, 65, 69))], True, True),
    "tense": (92, [(38, (62, 65, 69)), (39, (63, 67, 70)), (38, (62, 65, 69)), (37, (61, 65, 68))], False, True),
    "epic": (100, [(38, (62, 66, 69)), (43, (62, 67, 71)), (45, (61, 64, 69)), (38, (62, 66, 69))], True, True),
}
MOTIF = [(0, 74), (.5, 77), (1, 81), (2, 79), (2.5, 77), (3, 76)]


def music(total, mood):
    bpm, prog, gl, pd = MOODS.get(mood, MOODS["playful"])
    beat = 60 / bpm; out = np.zeros(int((total + 1) * SR)); t = 0.0; bar = 0
    while t < total - .05:
        root, ch = prog[bar % 4]
        place(out, pizz(root), t, .9); place(out, pizz(root + 7), t + 2 * beat, .7)
        for bt in (1, 3):
            for m in ch:
                place(out, pizz(m - 12, .3), t + bt * beat, .25)
        if pd:
            place(out, pad(ch, min(4 * beat, total - t + .3)), t, .35)
        if gl and bar % 2 == 0:
            for bt, m in MOTIF:
                place(out, glock(m), t + bt * beat, .3)
        t += 4 * beat; bar += 1
    return out


def mix(voice_wav, total, whips, cues, mood, out_wav):
    v, sr = sf.read(voice_wav, always_2d=False)
    if v.ndim > 1:
        v = v.mean(axis=1)
    if sr != SR:
        v = signal.resample_poly(v, SR, sr)
    n = max(len(v), int(total * SR)) + SR
    sfx = np.zeros(n)
    for w in whips:
        place(sfx, whoosh(.36), max(0, w - .22), .35)
    for c in cues[:80]:
        k = SFX.get(str(c.get("kind", "")))
        try:
            at = float(c.get("t", -1))
        except (TypeError, ValueError):
            continue
        if k and 0 <= at < total:
            place(sfx, k[0](), at, k[1])
    mus = music(total, mood)[:n]
    mus = np.pad(mus, (0, n - len(mus)))
    vv = np.pad(v, (0, n - len(v)))
    env = np.convolve(np.abs(vv), np.ones(int(.25 * SR)) / int(.25 * SR), "same")      # duck the music under the voice
    duck = 1 - .55 * np.clip(env / (np.max(env) * .25 + 1e-9), 0, 1)
    m = mus / (np.max(np.abs(mus)) + 1e-9) * .16 * duck
    s = sfx / (np.max(np.abs(sfx)) + 1e-9) * .38 if np.any(sfx) else sfx
    o = vv / (np.max(np.abs(vv)) + 1e-9) * .9 + m + s
    o = o / max(1.0, np.max(np.abs(o)) / .98)
    sf.write(out_wav, o.astype(np.float32), SR)
    return out_wav
