"""Live graphics use of this computer for the Studio Link page. Runs in its OWN small process, never inside Blender.

Started by dv.monitor() with Blender's own Python; the website's address, the link key and Blender's process number come in the environment.
Reads what Windows' Task Manager reads (GPU Engine counters): how busy each graphics chip is, and how much of that is Blender.
Also the hardware protection while a video is rendering: it keeps the graphics chip and the processor under 90% (Brake), and tells the
renderer to go much slower when it is warm or to wait when it is hot (Guard). Always on, nothing to press. Stops by itself when nobody
looks and nothing renders, or Blender is closed.
"""
import collections
import http.client
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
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


# ---------------------------------------------------------------- NVIDIA: temperature, and everything else when Windows gives nothing
class Nvml:
    """Straight from the driver (nvml.dll is part of it): no extra program."""

    def __init__(self):
        import ctypes as c

        class Use(c.Structure):
            _fields_ = [("gpu", c.c_uint), ("memory", c.c_uint)]

        class Mem(c.Structure):
            _fields_ = [("total", c.c_ulonglong), ("free", c.c_ulonglong), ("used", c.c_ulonglong)]
        try:
            self.lib = c.CDLL("nvml.dll" if WIN else "libnvidia-ml.so.1")
        except OSError:
            self.lib = c.CDLL(os.path.join(os.environ.get("ProgramW6432", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvml.dll")) if WIN else None
        L, dev = self.lib, c.c_void_p
        for name, args in (("nvmlInit_v2", []), ("nvmlShutdown", []), ("nvmlDeviceGetCount_v2", [c.POINTER(c.c_uint)]), ("nvmlDeviceGetHandleByIndex_v2", [c.c_uint, c.POINTER(dev)]),
                           ("nvmlDeviceGetName", [dev, c.c_char_p, c.c_uint]), ("nvmlDeviceGetTemperature", [dev, c.c_int, c.POINTER(c.c_uint)]),
                           ("nvmlDeviceGetUtilizationRates", [dev, c.POINTER(Use)]), ("nvmlDeviceGetMemoryInfo", [dev, c.POINTER(Mem)])):
            f = getattr(L, name)
            f.argtypes, f.restype = args, c.c_int
        if L.nvmlInit_v2():
            raise OSError("no NVIDIA driver")
        self.c, self.Use, self.Mem, self.cards, n = c, Use, Mem, [], c.c_uint()
        L.nvmlDeviceGetCount_v2(c.byref(n))
        for i in range(min(8, n.value)):
            h, name = dev(), c.create_string_buffer(96)
            if L.nvmlDeviceGetHandleByIndex_v2(i, c.byref(h)) == 0:
                L.nvmlDeviceGetName(h, name, 96)
                self.cards.append((i, h, name.value.decode(errors="replace") or "NVIDIA"))
        if not self.cards:
            raise OSError("no NVIDIA card")

    def read(self):
        c, L, out = self.c, self.lib, []
        for i, h, name in self.cards:
            t, u, m = c.c_uint(), self.Use(), self.Mem()
            ok = [f(h, *a) == 0 for f, a in ((L.nvmlDeviceGetTemperature, (0, c.byref(t))), (L.nvmlDeviceGetUtilizationRates, (c.byref(u),)), (L.nvmlDeviceGetMemoryInfo, (c.byref(m),)))]
            if any(ok):
                out.append({"id": f"nv{i}", "name": name, "kind": "gpu", "use": float(u.gpu), "blender": -1, "mem": m.used / 1048576, "memtotal": m.total / 1048576, "temp": float(t.value)})
        return out

    def stop(self):
        self.lib.nvmlShutdown()


class Smi:
    """The same numbers from NVIDIA's own small program, when the driver can't be asked directly."""

    def __init__(self):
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


def nvidia():
    for make in (Nvml, Smi):
        try:
            return make()
        except Exception:
            continue
    return None


# ---------------------------------------------------------------- hardware protection
class Heat:
    """How hot the computer itself is, when it tells (many laptops do). 0 = it does not say."""

    def __init__(self):
        self.p = None
        if WIN:
            try:
                self.p = Pdh()
                if not self.p.add("fine", r"\Thermal Zone Information(*)\High Precision Temperature"):
                    self.p.add("rough", r"\Thermal Zone Information(*)\Temperature")
                self.p.collect()
            except Exception:
                self.p = None

    def read(self):
        t = []
        try:
            if WIN and self.p and self.p.collect():
                t = [v / 10 - 273.15 for _, v in self.p.read("fine")] or [v - 273.15 for _, v in self.p.read("rough")]
            elif not WIN:
                import glob
                for z in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
                    with open(z) as f:
                        t.append(int(f.read()) / 1000)
        except Exception:
            pass
        return max([x for x in t if 15 < x < 115] or [0])


class Guard:
    """Heat. 0 = fine, 2 = warm: much slower, 3 = hot: wait until it is cooler."""
    CARD = (80, 86, 75)                                       # graphics card in °C: warm, hot, cool again
    BODY = (90, 97, 85)                                       # processor / laptop in °C

    def __init__(self):
        self.level, self.since, self.free = 0, 0.0, 0.0
        self.card = collections.deque(maxlen=12)              # use of the graphics card lately
        self.job, self.sum, self.n, self.top = None, 0.0, 0, 0

    def step(self, now, card, body):
        warm, hot = (card >= self.CARD[i] or body >= self.BODY[i] for i in (0, 1))
        cool = card < self.CARD[2] and body < self.BODY[2]
        if hot and now >= self.free or self.level == 3 and not cool and now >= self.free:
            new = 3
        elif warm or self.level in (2, 3) and not cool:
            new = 2
        else:
            new = 0
        if new == 3 and self.level == 3 and now - self.since > 180:         # never wait forever: a sensor can be stuck
            new, self.free = 2, now + 90
        if new != self.level:
            self.level, self.since = new, now
        return new

    def count(self, job, use):
        """Average and highest use of this render (the first seconds, when it only loads, are not counted)."""
        if job != self.job:
            self.job, self.sum, self.n, self.top = job, 0.0, -6, 0
        self.n += 1
        if self.n > 0:
            self.sum, self.top = self.sum + use, max(self.top, use)
        return round(self.sum / self.n) if self.n > 0 else 0


class Proc:
    """One hidden Blender that renders. It can be put to rest for a moment; the Blender the member works in is never touched."""

    def __init__(self, pid):
        self.pid = pid
        if WIN:
            import ctypes as c
            k, n = c.WinDLL("kernel32", use_last_error=True), c.WinDLL("ntdll")
            k.OpenProcess.argtypes, k.OpenProcess.restype = [c.c_ulong, c.c_int, c.c_ulong], c.c_void_p
            k.CloseHandle.argtypes = n.NtSuspendProcess.argtypes = n.NtResumeProcess.argtypes = [c.c_void_p]
            n.NtSuspendProcess.restype = n.NtResumeProcess.restype = c.c_long
            if not exe_of(pid).startswith(("blender", "python")):
                raise OSError("not a renderer")
            self.k, self.n, self.h = k, n, k.OpenProcess(0x0800, 0, pid)            # only the right to pause and go on
            if not self.h:
                raise OSError("no access")
        else:
            os.kill(pid, 0)

    def stop(self):
        if WIN:
            return self.n.NtSuspendProcess(self.h) == 0
        try:
            os.kill(self.pid, signal.SIGSTOP)
            return True
        except OSError:
            return False

    def go(self):
        if WIN:
            self.n.NtResumeProcess(self.h)
            return
        try:
            os.kill(self.pid, signal.SIGCONT)
        except OSError:
            pass

    def close(self):
        self.go()
        if WIN and self.h:
            self.k.CloseHandle(self.h)
            self.h = None


class Brake:
    """Keeps this computer under 90%. Every second the renderer gets a short rest; the closer to the limit, the longer the rest."""
    TOP, NEAR, EASY, MOST = 90, 86, 82, 0.5

    def __init__(self):
        self.last, self.long = collections.deque(maxlen=8), collections.deque(maxlen=16)
        self.part, self.rest, self.deep, self.frames, self.calm = 0.2, 0.0, 0, False, 60      # rest a second, rest between frames, …, seconds since it was near the limit
        self.want, self.procs, self.end, self.age = [], {}, False, 0

    def job(self, pids):
        """Which hidden Blenders are rendering now."""
        if pids and not self.want:                            # a new render starts carefully, never at full speed
            self.last.clear()
            self.long.clear()
            self.part, self.rest, self.deep, self.frames, self.calm, self.age = 0.3, 0.0, 0, False, 60, 0
        self.want = pids

    def steer(self, use, heat):
        """Once a second: use = the busiest of GPU, iGPU and CPU in the last second."""
        self.last.append(use)
        self.long.append(use)
        top = max(self.last)
        self.age += 1
        self.calm = 0 if use >= 76 and self.age > 6 else self.calm + 1          # (loading the scene at the start does not count)
        if self.age == 6 and top < self.EASY:                 # it has loaded, and there is room
            self.part = min(self.part, 0.2)
        if not self.frames:
            if use >= self.TOP:
                self.part += 0.10
            elif use >= self.NEAR:
                self.part += 0.04
            elif len(self.last) == 8 and top < self.EASY:     # one busy shot is often followed by another: let go very slowly in the first minute
                self.part -= 0.002 if self.calm < 60 else 0.02 if top > 60 else 0.05
            self.part = min(self.MOST, max(0.0, self.part))
            # a card that got the work of a whole frame at once does not notice the short rests: then rest between the frames
            self.deep = self.deep + 1 if self.part >= self.MOST and top >= self.TOP else 0
            if self.deep >= 10:
                self.frames, self.part, self.rest = True, 0.15, 0.2
        else:
            avg = sum(self.long) / len(self.long)
            self.rest = min(0.8, max(0.15, self.rest + (0.03 if avg >= self.NEAR else -0.01 if avg < self.EASY else 0)))
        return max(self.part, self.MOST) if heat else self.part

    def _open(self):
        for pid in [p for p in self.procs if p not in self.want]:
            self.procs.pop(pid).close()
        for pid in self.want:
            if pid not in self.procs:
                try:
                    self.procs[pid] = Proc(pid)
                except OSError:
                    pass
        return list(self.procs.values())

    def turn(self, heat):
        """Runs in its own thread. heat() = is it warm?"""
        while not self.end:
            procs, part = self._open(), max(self.part, self.MOST) if heat() else self.part
            if not procs or part < 0.03:
                time.sleep(0.1)
                continue
            time.sleep(1 - part)
            still = [p for p in procs if p.stop()]
            try:
                time.sleep(part)
            finally:
                for p in still:
                    p.go()

    def close(self):
        self.end = True
        for p in list(self.procs.values()):                   # never leave a renderer asleep
            p.close()


def protect(guard, brake, path, now, rows, busy, ram, body, on):
    """What the renderer reads between two frames. `on` = the render that is running now ({} = none)."""
    parts = [({"gpu": "GPU", "igpu": "iGPU"}.get(g["kind"], "graphics"), g["use"]) for g in rows] + [("CPU", busy)]
    top = max(parts, key=lambda x: x[1])
    card = max([g.get("temp", 0) for g in rows] or [0])
    main = next((g for g in rows if g["kind"] == "gpu"), None)
    guard.card.append(main["use"] if main else -1)
    level = guard.step(now, card, body)
    brake.job([p for p in on.get("pids", []) if isinstance(p, int) and p > 4 and p not in (os.getpid(), int(os.environ.get("DV_PID") or 0))])
    part = brake.steer(top[1], level >= 2) if brake.want else 0
    d = {"at": now, "level": level, "what": top[0], "use": round(top[1]), "temp": round(card), "body": round(body), "ram": round(ram), "cpu": round(busy),
         "gpu": round(sum(guard.card) / len(guard.card)) if main else -1, "free": round(main["memtotal"] - main["mem"]) if main and main["memtotal"] else -1,
         "brake": round(part * 100), "rest": round(brake.rest, 2), "avg": guard.count(on.get("job"), top[1]) if brake.want else 0, "top": round(guard.top)}
    try:
        with open(path + ".new", "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(path + ".new", path)
    except OSError:                                           # the renderer is reading it right now: next second
        pass
    return d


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


def tell(site, todo, say):
    """The internet work: slow internet never delays the protection."""
    while True:
        data = todo.get()
        try:
            a = site.post(data)
            say.update(go=bool(a.get("go")), every=10 if a.get("slow") else 2, fails=0)
        except Exception:
            say["fails"] += 1


def awake(on):
    """Nobody has to press anything, so nobody may be there: ask Windows not to fall asleep in the middle of a render. No setting is changed."""
    if WIN:
        import ctypes as c
        c.WinDLL("kernel32").SetThreadExecutionState(c.c_uint(0x80000001 if on else 0x80000000))


def rendering(path, last=None):
    """The open Blender writes this file every second or so while something renders: which hidden Blenders, which job."""
    try:
        if not path or time.time() - os.path.getmtime(path + ".on") > 30:
            return {}
        with open(path + ".on", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except OSError:
        return {}
    except ValueError:                                        # it is being written right now
        return last or {}


def ears(brake):
    """The open Blender holds the other end of this line. When it closes, or wants to start this program again, the line ends: stop properly,
    so no renderer stays asleep and nothing is left running."""
    try:
        while os.read(0, 64):
            pass
    except OSError:
        pass
    brake.end = True


def main():
    site, pid, path, errors = Site(os.environ["DV_SITE"], os.environ["DV_KEY"]), int(os.environ.get("DV_PID") or 0), os.environ.get("DV_GUARD", ""), []
    gpu, cpu, heat, guard, brake, nv, no_nv, quiet = best(errors), WinCpu() if WIN else NixCpu(), Heat(), Guard(), Brake(), None, False, 0
    hands = threading.Thread(target=brake.turn, args=(lambda: guard.level >= 2,), daemon=True)
    hands.start()
    if os.environ.get("DV_PIPE"):
        threading.Thread(target=ears, args=(brake,), daemon=True).start()
    todo, say = queue.Queue(maxsize=3), {"go": True, "every": 2, "fails": 0}
    threading.Thread(target=tell, args=(site, todo, say), daemon=True).start()
    cpu.read()
    batch, n, empty, rows, on, up = [], 0, 0, [], {}, False
    try:
        while True:
            t0 = time.time()
            time.sleep(1.0)
            on = rendering(path, on)
            if bool(on.get("pids")) != up:
                up = not up
                awake(up)
            try:
                rows = gpu.read() if gpu else []
            except Exception as e:
                errors.append(f"{type(e).__name__}: {e}"[:160])
                rows, gpu = [], None
            # NVIDIA is asked only while it helps (asking keeps a sleeping card awake and uses battery)
            quiet = 0 if on or not rows or any(kind_of(g["name"]) == "gpu" and g["use"] > 10 for g in rows) else quiet + 1
            if quiet == 0 and nv is None and not no_nv:
                nv = nvidia()
                no_nv = nv is None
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
            if path:
                protect(guard, brake, path, time.time(), rows, busy, ram, heat.read(), on)
            batch.append({"t": round(t0, 1), "gpus": [{k: round(v, 1) if isinstance(v, float) else v for k, v in g.items()} for g in rows[:4]], "cpu": round(busy, 1), "ram": round(ram, 1)})
            if len(batch) >= (say["every"] if say["go"] else 10):
                try:
                    todo.put_nowait({"samples": batch[-10:], "error": "; ".join(errors[-3:]) if empty > 6 else ""})
                except queue.Full:
                    pass
                batch = []
            n += 1
            if brake.end or not on and (not say["go"] or say["fails"] > 8) or n % 5 == 0 and not alive(pid):
                break
    finally:
        brake.end = True
        hands.join(2)
        brake.close()
        if nv:
            nv.stop()


if __name__ == "__main__":
    main()
