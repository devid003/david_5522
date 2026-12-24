"""Live graphics use of this computer for the Studio Link page. Runs in its OWN small process, never inside Blender.

Started by dv.monitor() with Blender's own Python; the website's address, the link key and Blender's process number come in the environment.
Reads what Windows' Task Manager reads (GPU Engine counters): how busy each graphics chip is, and how much of that is Blender.
Stops by itself when nobody is looking at the page or Blender is closed. Sends numbers only.
"""
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

WIN = os.name == "nt"
HIDE = {"creationflags": 0x08000000} if WIN else {}
INST = re.compile(r"pid_(\d+)_luid_0x([0-9A-Fa-f]+)_0x([0-9A-Fa-f]+)_phys_(\d+)_eng_(\d+)(?:_engtype_(.*))?")
MEMI = re.compile(r"luid_0x([0-9A-Fa-f]+)_0x([0-9A-Fa-f]+)_phys_(\d+)")


def kind_of(name):
    n = str(name).lower()
    if any(w in n for w in ("basic render", "llvmpipe", "software", "remote display", "virtual", "parsec", "idd")):
        return "none"
    if any(w in n for w in ("nvidia", "geforce", "quadro", "rtx", "gtx", "radeon rx", "radeon pro", "apple m")) or re.search(r"arc.*\b[ab]\d{3}", n):
        return "gpu"
    if any(w in n for w in ("intel", "uhd", "iris", "radeon", "vega", "adreno")):
        return "igpu"
    return "unknown"


# ---------------------------------------------------------------- Windows
class Pdh:
    """Windows performance counters through pdh.dll."""

    def __init__(self, lib=None):
        import ctypes as c
        self.c, w = c, c.c_ulong
        self.lib = lib or c.WinDLL("pdh.dll")

        class Value(c.Structure):
            _fields_ = [("status", w), ("number", c.c_double)]          # the double sits on an 8-byte border, like in pdh.h

        class Item(c.Structure):
            _fields_ = [("name", c.c_wchar_p), ("value", Value)]
        self.Item = Item
        P, H = c.POINTER, c.c_void_p
        for name, args in (("PdhOpenQueryW", [c.c_wchar_p, H, P(H)]), ("PdhAddEnglishCounterW", [H, c.c_wchar_p, H, P(H)]), ("PdhAddCounterW", [H, c.c_wchar_p, H, P(H)]),
                           ("PdhCollectQueryData", [H]), ("PdhGetFormattedCounterArrayW", [H, w, P(w), P(w), H])):
            f = getattr(self.lib, name)
            f.argtypes, f.restype = args, w
        self.q = H()
        if self.lib.PdhOpenQueryW(None, None, c.byref(self.q)):
            raise OSError("no counters")
        self.n = {}

    def add(self, key, path):
        h = self.c.c_void_p()
        r = self.lib.PdhAddEnglishCounterW(self.q, path, None, self.c.byref(h)) and self.lib.PdhAddCounterW(self.q, path, None, self.c.byref(h))
        if r == 0:
            self.n[key] = h
        return r == 0

    def collect(self):
        return self.lib.PdhCollectQueryData(self.q) == 0

    def read(self, key):
        c, size, count = self.c, self.c.c_ulong(0), self.c.c_ulong(0)
        h = self.n.get(key)
        if h is None:
            return []
        for _ in range(3):                                   # programs start and stop between the two calls: ask again
            r = self.lib.PdhGetFormattedCounterArrayW(h, 0x200 | 0x8000, c.byref(size), c.byref(count), None)
            if r != 0x800007D2 or not size.value:            # PDH_MORE_DATA
                return []
            buf = c.create_string_buffer(size.value + 4096)
            size.value += 4096
            r = self.lib.PdhGetFormattedCounterArrayW(h, 0x200 | 0x8000, c.byref(size), c.byref(count), buf)
            if r == 0:
                items = c.cast(buf, c.POINTER(self.Item))
                return [(items[i].name or "", items[i].value.number) for i in range(count.value) if items[i].value.status in (0, 1)]
            size.value = 0
        return []


def adapters():
    """The number Windows gives each graphics chip (LUID) → its name and memory."""
    out = {}
    for ask in (from_registry, from_dxgi):                   # dxgi last: it knows the numbers of today, the registry also keeps old ones
        try:
            out.update(ask())
        except Exception:
            pass
    return out


def from_dxgi():
    import ctypes as c

    class Desc(c.Structure):                                  # DXGI_ADAPTER_DESC1
        _fields_ = [("name", c.c_wchar * 128), ("ids", c.c_uint * 4), ("mem", c.c_size_t * 3), ("low", c.c_uint), ("high", c.c_int), ("flags", c.c_uint)]
    call = lambda o, n, *a: c.WINFUNCTYPE(c.c_long, c.c_void_p, *a)(c.cast(o, c.POINTER(c.POINTER(c.c_void_p))).contents[n])
    guid = (c.c_ubyte * 16)(0x78, 0xAE, 0x0A, 0x77, 0x6F, 0xF2, 0xBA, 0x4D, 0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87)     # IDXGIFactory1
    f, out = c.c_void_p(), {}
    if c.WinDLL("dxgi.dll").CreateDXGIFactory1(c.byref(guid), c.byref(f)) or not f:
        return out
    try:
        for i in range(16):
            a, d = c.c_void_p(), Desc()
            if call(f, 12, c.c_uint, c.c_void_p)(f, i, c.byref(a)) or not a:                # EnumAdapters1
                break
            if call(a, 10, c.c_void_p)(a, c.byref(d)) == 0:                                 # GetDesc1
                out[(d.high & 0xFFFFFFFF) << 32 | d.low] = (d.name + (" (software)" if d.flags & 2 else ""), int(d.mem[0]))
            call(a, 2)(a)                                                                   # Release
    finally:
        call(f, 2)(f)
    return out


def from_registry():
    import winreg
    out, root = {}, r"SOFTWARE\Microsoft\DirectX"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as k:
        for i in range(200):
            try:
                sub = winreg.EnumKey(k, i)
            except OSError:
                break
            try:
                with winreg.OpenKey(k, sub) as r:
                    luid, name = winreg.QueryValueEx(r, "AdapterLuid")[0], winreg.QueryValueEx(r, "Description")[0]
                    try:
                        mem = winreg.QueryValueEx(r, "DedicatedVideoMemory")[0]
                    except OSError:
                        mem = 0
                    luid, mem = (int.from_bytes(v[:8], "little") if isinstance(v, bytes) else int(v or 0) for v in (luid, mem))
                    out[luid & 0xFFFFFFFFFFFFFFFF] = (str(name), mem)
            except (OSError, ValueError, TypeError):
                continue
    return out


def exe_of(pid):
    import ctypes as c
    k = c.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes, k.OpenProcess.restype = [c.c_ulong, c.c_int, c.c_ulong], c.c_void_p
    k.QueryFullProcessImageNameW.argtypes = [c.c_void_p, c.c_ulong, c.c_wchar_p, c.POINTER(c.c_ulong)]
    k.CloseHandle.argtypes = [c.c_void_p]
    h = k.OpenProcess(0x1000, 0, pid)
    if not h:
        return ""
    try:
        n, buf = c.c_ulong(1024), c.create_unicode_buffer(1024)
        return os.path.basename(buf.value).lower() if k.QueryFullProcessImageNameW(h, 0, buf, c.byref(n)) else ""
    finally:
        k.CloseHandle(h)


def sum_engines(rows, names, mem, is_blender):
    """Counter rows → one entry per graphics chip. Like Task Manager: a chip is as busy as its busiest engine."""
    eng, bl = {}, {}
    for name, v in rows:
        m = INST.match(name)
        if not m or not 0 <= v <= 1000:
            continue
        luid = int(m.group(2), 16) << 32 | int(m.group(3), 16)
        key = (luid, m.group(4), m.group(5))
        eng[key] = eng.get(key, 0) + v
        if v > 0.3 and is_blender(int(m.group(1))):
            bl[key] = bl.get(key, 0) + v
    used = {}
    for name, v in mem:
        m = MEMI.match(name)
        if m:
            luid = int(m.group(1), 16) << 32 | int(m.group(2), 16)
            used[luid] = used.get(luid, 0) + v
    out = []
    for luid in sorted({k[0] for k in eng} | set(used)):
        n, total = names.get(luid, ("", 0))
        kind = kind_of(n)
        if kind == "none" or (not n and max([v for k, v in eng.items() if k[0] == luid] or [0]) < 0.5):
            continue                                          # screen-sharing and "basic" adapters are not graphics chips
        out.append({"id": f"{luid:x}", "name": n or "Graphics", "kind": kind, "use": min(100, max([v for k, v in eng.items() if k[0] == luid] or [0])),
                    "blender": min(100, max([v for k, v in bl.items() if k[0] == luid] or [0])), "mem": used.get(luid, 0) / 1048576, "memtotal": total / 1048576})
    out.sort(key=lambda g: {"gpu": 0, "igpu": 1}.get(g["kind"], 2))
    return out


class WinGpu:
    def __init__(self):
        self.p = Pdh()
        if not self.p.add("use", r"\GPU Engine(*)\Utilization Percentage"):
            raise OSError("Windows has no GPU counters")
        self.p.add("mem", r"\GPU Adapter Memory(*)\Dedicated Usage")
        self.p.collect()
        self.names, self.who, self.at = adapters(), {}, time.time()

    def blender(self, pid):
        if pid not in self.who:
            if len(self.who) > 3000:
                self.who.clear()
            self.who[pid] = exe_of(pid).startswith("blender")
        return self.who[pid]

    def read(self):
        if not self.p.collect():
            return []
        if time.time() - self.at > 60:
            self.names, self.at = adapters(), time.time()
            self.who.clear()
        return sum_engines(self.p.read("use"), self.names, self.p.read("mem"), self.blender)


class WinCpu:
    def __init__(self):
        import ctypes as c

        class Mem(c.Structure):
            _fields_ = [("n", c.c_ulong), ("load", c.c_ulong)] + [(x, c.c_ulonglong) for x in "abcdefg"]
        self.c, self.k, self.Mem, self.last = c, c.WinDLL("kernel32"), Mem, None

    def read(self):
        c = self.c
        t = [c.c_ulonglong() for _ in range(3)]
        self.k.GetSystemTimes(*[c.byref(x) for x in t])
        now, old = [x.value for x in t], self.last
        self.last = now
        m = self.Mem()
        m.n = c.sizeof(m)
        self.k.GlobalMemoryStatusEx(c.byref(m))
        busy = 0
        if old:
            idle, total = now[0] - old[0], now[1] - old[1] + now[2] - old[2]          # kernel time includes idle time
            busy = 100 * (total - idle) / total if total else 0
        return busy, m.load


# ---------------------------------------------------------------- Linux and macOS
class NixCpu:
    last = None

    def read(self):
        busy = ram = 0
        try:
            with open("/proc/stat") as f:
                v = [int(x) for x in f.readline().split()[1:9]]
            now = (v[3] + v[4], sum(v))
            if self.last and now[1] > self.last[1]:
                busy = 100 * (1 - (now[0] - self.last[0]) / (now[1] - self.last[1]))
            self.last = now
            with open("/proc/meminfo") as f:
                m = {k: int(x.split()[0]) for k, x in (ln.split(":", 1) for ln in f)}
            ram = 100 * (1 - m["MemAvailable"] / m["MemTotal"])
        except Exception:
            try:
                busy = min(100, 100 * os.getloadavg()[0] / (os.cpu_count() or 1))
            except OSError:
                pass
        return busy, ram


class NixGpu:
    def __init__(self):
        import glob
        self.cards = [d for d in glob.glob("/sys/class/drm/card?/device") if os.path.exists(d + "/gpu_busy_percent")]
        if not self.cards and sys.platform != "darwin":
            raise OSError("no counters")

    def read(self):
        out = []
        for d in self.cards:
            try:
                with open(d + "/gpu_busy_percent") as f:
                    out.append({"id": d, "name": "AMD Radeon", "kind": "unknown", "use": float(f.read()), "blender": -1, "mem": 0, "memtotal": 0})
            except (OSError, ValueError):
                pass
        if sys.platform == "darwin":
            t = subprocess.run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True, timeout=8).stdout
            m, n = re.search(r'"Device Utilization %"=(\d+)', t), re.search(r'"model" = "([^"]+)"', t)
            if m:
                name = n.group(1) if n else "Mac graphics"
                out.append({"id": "mac", "name": name, "kind": kind_of(name), "use": float(m.group(1)), "blender": -1, "mem": 0, "memtotal": 0})
        return out


# ---------------------------------------------------------------- NVIDIA's own tool: temperature, and the fallback when Windows gives nothing
class Nvidia:
    def __init__(self):
        import threading
        exe = "nvidia-smi"
        if WIN:
            p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
            exe = p if os.path.exists(p) else exe
        self.rows, self.p = {}, subprocess.Popen(
            [exe, "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits", "-l", "2"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True, **HIDE)
        threading.Thread(target=self._follow, daemon=True).start()

    def _follow(self):
        for ln in self.p.stdout:
            v = [x.strip() for x in ln.split(",")]
            if len(v) >= 6:
                f = [float(x) if re.fullmatch(r"-?[\d.]+", x) else 0 for x in v[2:6]]
                self.rows[v[0]] = {"id": "nv" + v[0], "name": v[1], "kind": "gpu", "use": f[0], "blender": -1, "mem": f[1], "memtotal": f[2], "temp": f[3]}

    def read(self):
        return list(self.rows.values())

    def stop(self):
        try:
            self.p.kill()
        except Exception:
            pass


# ---------------------------------------------------------------- the loop
def alive(pid):
    """Is Blender still open?"""
    if not pid:
        return True
    if WIN:
        import ctypes as c
        k = c.WinDLL("kernel32")
        k.OpenProcess.restype = c.c_void_p
        k.WaitForSingleObject.argtypes, k.CloseHandle.argtypes = [c.c_void_p, c.c_ulong], [c.c_void_p]
        h = k.OpenProcess(0x00100000, 0, pid)
        if not h:
            return False
        r = k.WaitForSingleObject(h, 0)
        k.CloseHandle(h)
        return r == 0x102                                     # still running
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Site:
    """One connection that stays open."""

    def __init__(self, url, key):
        self.u, self.key, self.c = urllib.parse.urlsplit(url), key, None

    def post(self, data):
        body = json.dumps(dict(data, key=self.key)).encode()
        for again in (True, False):
            try:
                if self.c is None:
                    self.c = (http.client.HTTPSConnection if self.u.scheme == "https" else http.client.HTTPConnection)(self.u.netloc, timeout=20)
                self.c.request("POST", "/bridge/studio/gpu", body, {"Content-Type": "application/json", "User-Agent": "devinity-gpu"})
                r = self.c.getresponse()
                raw = r.read()
                return json.loads(raw or b"{}") if r.status == 200 else {"go": r.status >= 500}
            except Exception:
                try:
                    self.c.close()
                except Exception:
                    pass
                self.c = None
                if not again:
                    raise


def best(errors):
    try:
        return WinGpu() if WIN else NixGpu()
    except Exception as e:
        errors.append(f"{type(e).__name__}: {e}"[:160])
        return None


def main(rounds=0):
    site, pid, errors = Site(os.environ["DV_SITE"], os.environ["DV_KEY"]), int(os.environ.get("DV_PID") or 0), []
    gpu, cpu, nv, no_nv, quiet = best(errors), WinCpu() if WIN else NixCpu(), None, False, 0
    cpu.read()
    batch, fails, n, empty = [], 0, 0, 0
    try:
        while True:
            t0 = time.time()
            time.sleep(1.0)
            try:
                rows = gpu.read() if gpu else []
            except Exception as e:
                errors.append(f"{type(e).__name__}: {e}"[:160])
                rows, gpu = [], None
            # NVIDIA's own tool runs only while it helps (it would keep a sleeping card awake and use battery)
            quiet = 0 if not rows or any(kind_of(g["name"]) == "gpu" and g["use"] > 10 for g in rows) else quiet + 1
            if quiet == 0 and nv is None and not no_nv:
                try:
                    nv = Nvidia()
                except Exception:
                    no_nv = True
            elif quiet > 30 and nv:
                nv.stop()
                nv = None
            nvr = nv.read() if nv else []
            if rows:                                          # add the temperature (and memory size) to the NVIDIA card
                for g in rows:
                    m = next((x for x in nvr if x["name"].lower() in g["name"].lower() or g["name"].lower() in x["name"].lower()), None)
                    if m:
                        g["temp"], g["memtotal"] = m["temp"], m["memtotal"] or g["memtotal"]
            else:
                rows = nvr
            empty = 0 if rows else empty + 1
            busy, ram = cpu.read()
            batch.append({"t": round(t0, 1), "gpus": [{k: round(v, 1) if isinstance(v, float) else v for k, v in g.items()} for g in rows[:4]], "cpu": round(busy, 1), "ram": round(ram, 1)})
            if len(batch) >= 2:
                try:
                    a = site.post({"samples": batch, "error": "; ".join(errors[-3:]) if empty > 6 else ""})
                    fails = 0
                    if not a.get("go"):
                        break
                except Exception:
                    fails += 1
                    if fails > 8:
                        break
                    time.sleep(min(10, 1 + fails))
                batch = []
            n += 1
            if n % 5 == 0 and not alive(pid) or rounds and n >= rounds:
                break
    finally:
        if nv:
            nv.stop()


if __name__ == "__main__":
    main()
