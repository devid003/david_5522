"""VPS clip worker: does the same job as the GitHub Action, but on your own server, with no queue.

It asks the website for the next job, runs `worker.py run <job>` in its own folder, copies the finished videos to
LOCAL_CLIPS_DIR (shared with the website), then reports done / failed. Stop requests from the website kill the job.
Finished videos older than KEEP_DAYS are deleted.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = (os.environ.get("SITE_URL") or "http://web:8000").rstrip("/")
SECRET = os.environ.get("CLIPPER_SECRET", "")
WORK = os.environ.get("WORK_DIR", "/work")
CLIPS = os.environ.get("LOCAL_CLIPS_DIR", "/data/clips")
def _auto_workers(cpus=None, ram_mb=None) -> int:
    """Videos at once for a strong helper server: one per CPU, if the RAM can hold them.

    Dave's Contabo is 4 CPU / 7.8 GB, so 4 videos at once (each gets a fair CPU/RAM
    share through the _busy file; a lone video still gets every CPU). About 1.6 GB of
    RAM per video keeps 4K/Chrome jobs from being killed for memory.
    """
    if cpus is None:
        try:
            q, p = open("/sys/fs/cgroup/cpu.max").read().split()
            cpus = max(1, int(int(q) / int(p))) if q != "max" else (os.cpu_count() or 1)
        except Exception:  # noqa: BLE001
            cpus = os.cpu_count() or 1
    if ram_mb is None:
        try:
            v = open("/sys/fs/cgroup/memory.max").read().strip()
            ram_mb = int(v) / 1048576 if v != "max" else 0
        except Exception:  # noqa: BLE001
            ram_mb = 0
        if not ram_mb:
            try:
                for ln in open("/proc/meminfo"):
                    if ln.startswith("MemTotal:"):
                        ram_mb = int(ln.split()[1]) / 1024
                        break
            except Exception:  # noqa: BLE001
                ram_mb = 0
    by_ram = max(1, int(ram_mb // 1600)) if ram_mb else cpus
    return max(1, min(8, cpus, by_ram))


try:
    WORKERS = max(1, int(os.environ.get("WORKERS", "2")))
except ValueError:
    WORKERS = 2
LITE = os.environ.get("LITE") == "1"       # the website's own small VPS: only small shares of a video, one at a time
if LITE:
    WORKERS = 1
elif os.environ.get("HELPER_NAME", "").strip():
    # A named helper (Contabo …) is a strong server bought for videos: use all its CPUs.
    # The old installer wrote WORKERS=2 into helper.env even on 4 CPUs, and that file is
    # never rewritten by the auto-update — so the machine size wins over the stale value.
    # Set WORKERS_CAP in helper.env to hold it below the CPU count on purpose.
    WORKERS = max(WORKERS, _auto_workers())
    try:
        _cap = int(os.environ.get("WORKERS_CAP", "") or 0)
    except ValueError:
        _cap = 0
    if _cap > 0:
        WORKERS = max(1, min(WORKERS, _cap))
KEEP_DAYS = 3
JOB_LIMIT = 170 * 60
HAND_OVER = int(os.environ.get("HAND_OVER_AFTER", "0") or 0)   # helper mode: not done by then -> GitHub takes over
UPLOAD = os.environ.get("UPLOAD_RESULTS", "") == "1"     # Hugging Face: no shared disk with the website
PORT = int(os.environ.get("PORT", "0") or 0)              # Hugging Face needs a web page to stay "running"


def _stats() -> dict:
    mem = {}
    try:
        for ln in open("/proc/meminfo"):
            k, v = ln.split(":", 1)
            mem[k] = int(v.split()[0])
    except Exception:  # noqa: BLE001
        pass
    tot = mem.get("MemTotal", 0)
    ram = round(100 * (tot - mem.get("MemAvailable", tot)) / tot) if tot else 0
    try:
        cpu = min(100, round(100 * os.getloadavg()[0] / (os.cpu_count() or 1)))
    except OSError:
        cpu = 0
    try:
        du = shutil.disk_usage("/")
        disk = round(100 * du.used / du.total)
    except OSError:
        disk = 0
    return {"ram": ram, "cpu": cpu, "disk": disk, "ram_mb": tot // 1024, "cores": os.cpu_count() or 1}


BUSY_NOW = {"n": 0}


def beat_loop():
    """Tell the website this helper is alive (shown on the owner's Overview). Only a helper with its own name does this."""
    label = os.environ.get("HELPER_NAME", "").strip()
    if not label:
        return
    while True:
        try:
            day = [m for t, m in DONE if time.time() - t < 86400]
            body = dict(_stats(), label=label, jobs=BUSY_NOW["n"], slots=WORKERS, done_today=len(day),
                        avg_min=round(sum(day) / len(day), 1) if day else 0, done_total=len(DONE))
            req = urllib.request.Request(SITE + "/bridge/clipper/server-beat", data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": "Bearer " + SECRET, "Content-Type": "application/json",
                                                  "User-Agent": "vps-worker"})
            urllib.request.urlopen(req, timeout=20).read()
        except Exception as e:  # noqa: BLE001
            print("status beat failed:", str(e)[:80], flush=True)
        time.sleep(60)


def serve_health():
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Devinity video worker is running")

        def log_message(self, *a):
            pass
    HTTPServer(("0.0.0.0", PORT), H).serve_forever()


def ask(path):
    req = urllib.request.Request(SITE + path, headers={"Authorization": "Bearer " + SECRET, "User-Agent": "vps-worker"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def worker(*args, cwd=None, timeout=None, env=None):
    return subprocess.run([sys.executable, os.path.join(HERE, "worker.py"), *args], cwd=cwd, timeout=timeout,
                          env=dict(os.environ, **(env or {})))


RUNNING = os.path.join(CLIPS, "_running.json")
_RUN_LOCK = threading.Lock()


def _running(add=None, drop=None) -> list:
    """Jobs this helper is making right now, kept on disk so a restart can hand them to GitHub."""
    with _RUN_LOCK:
        try:
            cur = json.load(open(RUNNING))
        except Exception:  # noqa: BLE001
            cur = []
        if add and add not in cur:
            cur.append(add)
        if drop:
            cur = [x for x in cur if x != drop]
        if add or drop:
            try:
                json.dump(cur, open(RUNNING, "w"))
            except OSError:
                pass
        return cur


def hand_over(reason):
    """Give every unfinished job to GitHub (the helper is stopping or just restarted)."""
    for jid in _running():
        try:
            ask(f"/bridge/clipper/vps-requeue?job={jid}")
            print(f"[{jid}] handed to GitHub ({reason})", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[{jid}] hand over failed: {e}", flush=True)
        _running(drop=jid)


def run_part(item):
    """Help another server with the same video (some clips or animation shots), like a GitHub helper."""
    jid, part = item.split("#", 1)
    d = os.path.join(WORK, f"{jid}_p{part.replace('/', '-')}")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    print(f"[{jid}] helping with part {part}", flush=True)
    try:
        subprocess.run(([ "nice", "-n", "15"] if LITE else []) + [sys.executable, os.path.join(HERE, "worker.py"), "part", jid, part], cwd=d,
                       timeout=900 if LITE else 3600)
    except Exception as e:  # noqa: BLE001
        print(f"[{jid}] part {part} failed: {e}", flush=True)
    shutil.rmtree(d, ignore_errors=True)


DONE = []          # (finished at, minutes) of videos this helper finished, for the Overview "is it worth it" line


def run_job(jid):
    if "#" in jid:
        return run_part(jid)
    _running(add=jid)
    try:
        _run_job(jid)
    finally:
        _running(drop=jid)


def _run_job(jid):
    _t0 = time.time()
    d = os.path.join(WORK, jid)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    print(f"[{jid}] start", flush=True)
    try:
        urllib.request.urlopen(urllib.request.Request(
            SITE + "/bridge/clipper/callback", data=json.dumps({"job": jid, "status": "starting"}).encode(), method="POST",
            headers={"Authorization": "Bearer " + SECRET, "Content-Type": "application/json"}), timeout=20)
    except Exception as e:  # noqa: BLE001
        print(f"[{jid}] starting callback failed: {e}", flush=True)
    p = subprocess.Popen((["nice", "-n", "10"] if LITE else []) + [sys.executable, os.path.join(HERE, "worker.py"), "run", jid], cwd=d, start_new_session=True)
    t0, stopped, prog = time.time(), False, 0
    asked = time.time()
    while p.poll() is None:
        time.sleep(1)                      # notice right away when the video is ready
        if time.time() - asked < 8:
            continue
        asked = time.time()
        try:
            st = ask(f"/bridge/clipper/vps-cancelled?job={jid}")
            stopped = stopped or bool(st.get("stop"))
            prog = int(st.get("progress") or prog)
        except Exception:  # noqa: BLE001
            pass
        # Hand over only while the video is still early (before rendering, under 40 %). A video that is already
        # rendering or adding the voice finishes here: starting again on GitHub would take longer.
        el = time.time() - t0
        slow = HAND_OVER and ((el > HAND_OVER and prog < 40) or el > HAND_OVER * 3)
        if stopped or slow or time.time() - t0 > JOB_LIMIT:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            if slow and not stopped:
                p.wait()
                try:
                    ask(f"/bridge/clipper/vps-requeue?job={jid}&why=slow")
                    print(f"[{jid}] taking too long here, handed to GitHub", flush=True)
                except Exception as e:  # noqa: BLE001
                    print(f"[{jid}] hand over failed: {e}", flush=True)
                    worker("fail", jid, cwd=d, timeout=120)
                shutil.rmtree(d, ignore_errors=True)
                return
            break
    p.wait()
    if not stopped and p.returncode == 0:
        out = os.path.join(d, "out")
        files = [f for f in (os.listdir(out) if os.path.isdir(out) else []) if f.endswith(".mp4")]
        ok = True
        if UPLOAD:                        # remote worker (Hugging Face): send the videos to the website
            def send(f):
                try:
                    with open(os.path.join(out, f), "rb") as fh:   # stream disk->network, never whole file in RAM
                        req = urllib.request.Request(f"{SITE}/bridge/clipper/upload/{jid}/{f}", data=fh, method="POST",
                                                     headers={"Authorization": "Bearer " + SECRET, "Content-Type": "video/mp4",
                                                              "Content-Length": str(os.fstat(fh.fileno()).st_size)})
                        try:
                            from worker import site_open        # waits out the site restarting
                        except Exception:  # noqa: BLE001
                            site_open = None
                        (site_open(req, timeout=900) if site_open else urllib.request.urlopen(req, timeout=900)).read()
                    return True
                except Exception as e:  # noqa: BLE001
                    print(f"[{jid}] upload of {f} failed: {e}", flush=True)
                    return False
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(3) as ex:                  # three files at a time: the ocean is far, the line is wide
                ok = all(list(ex.map(send, files)))
        else:
            dest = os.path.join(CLIPS, jid)
            os.makedirs(dest, exist_ok=True)
            for f in files:
                shutil.move(os.path.join(out, f), os.path.join(dest, f))
        if not ok:
            worker("fail", jid, cwd=d, timeout=120)
            shutil.rmtree(d, ignore_errors=True)
            return
        worker("finish", jid, cwd=d, timeout=120)
        print(f"[{jid}] done", flush=True)
        DONE.append((time.time(), (time.time() - _t0) / 60))
        del DONE[:-500]
    elif not stopped:
        rc = p.returncode
        why = ("ran out of memory (the system stopped it)" if rc in (-9, 137) else
               "was stopped by a server restart or update" if rc in (-15, 143) else "")
        worker("fail", jid, cwd=d, timeout=120, env={"FAIL_WHY": why} if why else None)
        print(f"[{jid}] failed", flush=True)
    else:
        print(f"[{jid}] stopped by the member", flush=True)
    shutil.rmtree(d, ignore_errors=True)


def cleanup():
    cut = time.time() - KEEP_DAYS * 86400
    for name in os.listdir(CLIPS) if os.path.isdir(CLIPS) else []:
        p = os.path.join(CLIPS, name)
        if os.path.isdir(p) and os.path.getmtime(p) < cut:
            shutil.rmtree(p, ignore_errors=True)


def main():
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(CLIPS, exist_ok=True)
    if PORT:
        threading.Thread(target=serve_health, daemon=True).start()
    print(f"VPS clip worker: {WORKERS} at a time, site {SITE}" + (" (light helper: small shares only)" if LITE else ""), flush=True)
    try:                                   # get the animation tools ready once, before the first job
        if LITE:
            raise RuntimeError("not needed on the light helper")
        sys.path.insert(0, HERE)
        import animskills
        animskills.setup(kokoro=True)
        print("animation tools ready", flush=True)
    except Exception as e:  # noqa: BLE001
        print("animation tools setup later:", str(e)[-300:], flush=True)
    for _ in range(30):                      # after a restart: jobs that were cut off go to GitHub
        try:
            hand_over("restarted")
            break
        except Exception:  # noqa: BLE001
            time.sleep(10)

    def _stop(*_a):                          # docker stop / update: hand the running jobs over, then exit
        hand_over("stopping")
        os._exit(0)
    signal.signal(signal.SIGTERM, _stop)
    busy, last_clean, linked = [], 0, None
    threading.Thread(target=beat_loop, daemon=True).start()
    while True:
        busy = [t for t in busy if t.is_alive()]
        BUSY_NOW["n"] = len(busy)
        try:                               # every video here reads this to take its fair share of CPU / RAM
            with open(os.path.join(WORK, "_busy"), "w") as f:
                f.write(str(max(1, len(busy))))
        except OSError:
            pass
        if time.time() - last_clean > 3600:
            cleanup()
            last_clean = time.time()
        if len(busy) < WORKERS:
            try:
                jid = ask("/bridge/clipper/vps-next" + ("?lite=1" if LITE else "")).get("job", "")
                if linked is not True:
                    print("✅ connected to the website, waiting for videos", flush=True)
                    linked = True
            except Exception as e:  # noqa: BLE001
                print("website not reachable:", e, flush=True)
                linked = False
                jid = ""
                time.sleep(10)
            if jid:
                print(f"🎬 new video: {jid}", flush=True)
                t = threading.Thread(target=run_job, args=(jid,), daemon=True)
                t.start()
                busy.append(t)
                continue
        time.sleep(3)


if __name__ == "__main__":
    main()
