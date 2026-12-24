"""AI reframe (like Opus Clip): follow the speaker's face when turning a wide video into 9:16.

Faces are found a few times per second with OpenCV, the crop window glides smoothly towards the biggest face,
and the frames are piped straight into ffmpeg (which adds the audio and captions). If no face is ever found,
the crop stays in the middle.
"""
import os
import subprocess

import cv2
import numpy as np

_CASCADE = None


def _faces(gray):
    global _CASCADE
    if _CASCADE is None:
        _CASCADE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    h = gray.shape[0]
    return _CASCADE.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=6, minSize=(int(h * 0.08), int(h * 0.08)))


def track(src, a, b, every=0.33):
    """[(t, center_x_fraction)] for the clip, smoothed so the camera moves like a person filming."""
    cap = cv2.VideoCapture(src)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    pts, t = [], a
    while t < b:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, fr = cap.read()
        if not ok:
            break
        small = cv2.resize(fr, (640, int(fr.shape[0] * 640 / fr.shape[1])))
        fs = _faces(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
        if len(fs):
            x, y, w, h = max(fs, key=lambda f: f[2] * f[3])
            pts.append((t - a, (x + w / 2) / small.shape[1]))
        t += every
    cap.release()
    if not pts:
        return [(0.0, 0.5)], fps
    # fill gaps, then smooth (slow ease towards each new position; ignore tiny moves)
    out, cur = [], pts[0][1]
    for tt, x in pts:
        if abs(x - cur) > 0.06:
            cur += (x - cur) * 0.35
        out.append((tt, cur))
    return out, fps


def render(src, a, b, out_w, out_h, vf_after, out_path, fps_out=30):
    """Crop a moving 9:16 window that follows the face, then encode with ffmpeg (audio + extra filters)."""
    pts, fps = track(src, a, b)
    cap = cv2.VideoCapture(src)
    cap.set(cv2.CAP_PROP_POS_MSEC, a * 1000)
    sw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    sh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cw = min(sw, int(sh * out_w / out_h)) // 2 * 2
    ts = np.array([p[0] for p in pts])
    xs = np.array([p[1] for p in pts])
    cmd = ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{out_w}x{out_h}", "-r", f"{fps:.3f}", "-i", "-",
           "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", src, "-map", "0:v", "-map", "1:a?"]
    if vf_after:
        cmd += ["-vf", vf_after]
    cmd += ["-r", str(fps_out), "-c:v", "libx264", "-preset", os.environ.get("ENC_PRESET", "medium"), "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags", "+faststart", out_path]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    n = int((b - a) * fps)
    try:
        for k in range(n):
            ok, fr = cap.read()
            if not ok:
                break
            cx = float(np.interp(k / fps, ts, xs)) * sw
            x0 = int(min(max(cx - cw / 2, 0), sw - cw))
            p.stdin.write(cv2.resize(fr[:, x0:x0 + cw], (out_w, out_h), interpolation=cv2.INTER_AREA if cw > out_w else cv2.INTER_LANCZOS4).tobytes())
    finally:
        cap.release()
        p.stdin.close()
        err = p.stderr.read().decode("utf-8", "replace")
        p.wait()
    if p.returncode:
        raise RuntimeError(err[-600:])
    return len(pts) > 1
