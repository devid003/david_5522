"""Studio Link: members keep Blender or Roblox Studio open on their own computer, chat with an AI on the website,
and the AI's code runs right away in their Blender / Roblox Studio through a small add-on / plugin.

The add-on and plugin ask the website for new commands every second or two (with the member's own link key),
run them, and send back the result and a short list of what is in the scene, so the AI knows what to change next.
"""
import datetime as dt
import json
import re
import secrets

from sqlalchemy import DateTime, Integer, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

import chatbox
import db

TARGETS = {"blender": "Blender", "roblox": "Roblox Studio"}


class StudioKey(db.Base):
    __tablename__ = "studio_keys"
    username: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), index=True)
    blender_seen: Mapped[dt.datetime] = mapped_column(DateTime, nullable=True)
    roblox_seen: Mapped[dt.datetime] = mapped_column(DateTime, nullable=True)
    blender_scene: Mapped[str] = mapped_column(Text, default="")
    roblox_scene: Mapped[str] = mapped_column(Text, default="")


class StudioCmd(db.Base):
    __tablename__ = "studio_cmds"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    target: Mapped[str] = mapped_column(String(10))
    ask: Mapped[str] = mapped_column(Text, default="")        # what the member asked
    reply: Mapped[str] = mapped_column(Text, default="")      # the AI's short answer
    code: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="hold")   # hold | queued | sent | done | error
    result: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)
    sent_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=True)
    done_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=True)


db.Base.metadata.create_all(db.engine, tables=[StudioKey.__table__, StudioCmd.__table__])
for _col in ("sent_at", "done_at"):                    # when it was picked up / finished (for the console times)
    try:
        with db.engine.begin() as _c:
            from sqlalchemy import text as _t
            _c.execute(_t(f"ALTER TABLE studio_cmds ADD COLUMN {_col} TIMESTAMP"))
    except Exception:  # noqa: BLE001  (already there)
        pass


def link_key(user: str, new: bool = False) -> str:
    with db.Session() as s:
        row = s.get(StudioKey, user)
        if row is None:
            row = StudioKey(username=user, key=secrets.token_urlsafe(24))
            s.add(row)
        elif new:
            row.key = secrets.token_urlsafe(24)
        s.commit()
        return row.key


def user_for_key(key: str) -> str:
    """The member this add-on key belongs to, but only while they still have Studio Link access."""
    if not key or len(key) < 20:
        return ""
    with db.Session() as s:
        row = s.scalars(select(StudioKey).where(StudioKey.key == key)).first()
        user = row.username if row else ""
    if not user:
        return ""
    import toolkeys
    try:
        acct = db.get_web_user(user)
        import gateway
        owner = int(getattr(acct, "discord_user_id", 0) or 0) in getattr(gateway, "OWNER_IDS", set())
    except Exception:  # noqa: BLE001
        owner = False
    return user if owner or toolkeys.has_access("st", user) else ""


def status(user: str) -> dict:
    with db.Session() as s:
        row = s.get(StudioKey, user)
        now = dt.datetime.utcnow()
        out = {}
        for t in TARGETS:
            seen = getattr(row, f"{t}_seen", None) if row else None
            out[t] = {"online": bool(seen and (now - seen).total_seconds() < 15),
                      "scene": (getattr(row, f"{t}_scene", "") if row else "")[:3000]}
        return out


def history(user: str, target: str, n: int = 40) -> list:
    with db.Session() as s:
        rows = s.scalars(select(StudioCmd).where(StudioCmd.username == user, StudioCmd.target == target)
                         .order_by(StudioCmd.id.desc()).limit(n)).all()
        iso = (lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else "")
        return [{"id": r.id, "ask": r.ask, "reply": r.reply, "code": r.code, "status": r.status,
                 "result": r.result[:4000], "model": r.model, "at": iso(r.created_at), "sent": iso(r.sent_at),
                 "done": iso(r.done_at)} for r in reversed(rows)]


BLENDER_RULES = """You control the member's open Blender (4.x) by writing ONE Python script that runs inside Blender with bpy.
Rules: the script must run as is (import bpy and anything else it needs), change the CURRENT scene (don't wipe it unless asked),
give new objects clear names, use materials with colours, set keyframes for animation (scene.frame_start/end), add a camera
and light when the scene has none. Never touch files outside Blender, never use os/subprocess/network/delete files.
print() a short summary at the end."""

ROBLOX_RULES = """You control the member's open Roblox Studio by writing ONE Luau script that runs inside Studio (plugin context, edit mode).
Rules: build or change things in workspace (or ServerScriptService / StarterGui etc. by creating Script/LocalScript/ModuleScript
instances and setting .Source for game logic), give everything clear names, anchor parts that must not fall, use
ChangeHistoryService:SetWaypoint at the end so the member can undo. Use TweenService or Script code for animation.
Never use HttpService or require asset IDs. print() a short summary at the end."""

SHAPE = """
Answer in this exact shape:
<one or two short sentences for the member, in the language they wrote in>
```{lang}
<the full script>
```
If they only ask a question and nothing needs to change, answer without code."""


ASK_RULES = """You are a friendly {app} teacher inside the Devinity website. The member asks questions about {app}
(how to do something, what a tool does, errors, scripting, add-ons, pip packages, rendering, animation, game design).
Answer clearly and step by step, always in clear, simple English. Use short lists. You may show small code examples in
```{lang}``` blocks, but they are only examples: nothing runs. If they want you to actually change their scene, tell them to
switch to Build mode. You can see what is in their scene below."""


def ask_ai(user: str, target: str, text: str, model: str, auto: bool, mode: str = "build") -> dict:
    target = target if target in TARGETS else "blender"
    st = status(user)[target]
    past = history(user, target, 8)
    hist = []
    for h in past:
        hist.append({"role": "user", "text": h["ask"]})
        hist.append({"role": "ai", "text": (h["reply"] + ("\n```\n" + h["code"][:6000] + "\n```" if h["code"] else "")
                                            + (f"\n[Result in {TARGETS[target]}: {h['result'][:800]}]" if h["result"] else ""))})
    scene = st["scene"] or "(unknown: the add-on has not sent the scene yet)"
    hist.append({"role": "user", "text": f"What is in my {TARGETS[target]} right now:\n{scene[:3000]}\n\nMy request: {text}"})
    lang = "python" if target == "blender" else "lua"
    if mode == "ask":
        answer, used = chatbox.call(model, hist, ASK_RULES.replace("{app}", TARGETS[target]).replace("{lang}", lang))
        with db.Session() as s:
            row = StudioCmd(username=user, target=target, ask="💬 " + text[:4000], reply=answer[:8000], code="",
                            status="done", model=used)
            s.add(row)
            s.commit()
            return {"id": row.id, "reply": answer, "code": "", "status": "done", "model": used}
    rules = (BLENDER_RULES if target == "blender" else ROBLOX_RULES) + SHAPE.replace("{lang}", lang)
    answer, used = chatbox.call(model, hist, rules)
    m = re.search(r"```[a-zA-Z]*\n(.*?)```", answer, re.S)
    code = m.group(1).strip() if m else ""
    reply = re.sub(r"```.*?```", "", answer, flags=re.S).strip() or ("Done. Check your " + TARGETS[target] + "." if code else answer)
    with db.Session() as s:
        row = StudioCmd(username=user, target=target, ask=text[:4000], reply=reply[:4000], code=code[:60000],
                        status=("queued" if auto else "hold") if code else "done", model=used)
        s.add(row)
        s.commit()
        cid = row.id
    return {"id": cid, "reply": reply, "code": code, "status": ("queued" if auto else "hold") if code else "done", "model": used}


def looks_like_code(text: str, target: str) -> bool:
    t = text.strip()
    if t.count("\n") < 3:
        return False
    if target == "blender":
        return "import bpy" in t or t.count("bpy.") >= 3
    return bool(re.search(r"\b(Instance\.new|game:GetService|workspace\.|local\s+\w+\s*=)", t))


def add_script(user: str, target: str, code: str, auto: bool, name: str = "") -> dict:
    """The member pasted or attached a ready script: run it as is (no AI)."""
    target = target if target in TARGETS else "blender"
    with db.Session() as s:
        row = StudioCmd(username=user, target=target, ask=("📄 " + name if name else "📄 Pasted script"),
                        reply="Your script" + (" is running in " + TARGETS[target] + "." if auto else " is ready. Press Run."),
                        code=code[:200000], status="queued" if auto else "hold", model="your script")
        s.add(row)
        s.commit()
        return {"id": row.id, "reply": row.reply, "code": row.code, "status": row.status, "model": row.model}


PIP_CODE = r"""import subprocess, sys
args = {args!r}
try:
    import pip  # noqa
except ImportError:
    subprocess.run([sys.executable, "-m", "ensurepip", "--user"], capture_output=True, text=True)
r = subprocess.run([sys.executable, "-m", "pip"] + args, capture_output=True, text=True)
print(("$ pip " + " ".join(args) + "\n" + r.stdout)[-3500:])
if r.returncode:
    print(r.stderr[-1500:])
    raise RuntimeError("pip failed (code %d)" % r.returncode)
"""


def console_cmd(user: str, target: str, line: str) -> dict:
    """The console box: `pip install x` / `pip list` (Blender), or one line of Python (Blender) / Luau (Roblox)."""
    target = target if target in TARGETS else "blender"
    line = line.strip()[:4000]
    parts = line.split()
    if parts and parts[0] in ("pip", "pip3") and target == "blender":
        args = parts[1:] or ["list"]
        if args[0] not in ("install", "uninstall", "list", "show", "freeze"):
            return {"ok": False, "message": "Only pip install / uninstall / list / show / freeze work here."}
        if args[0] == "install" and "--user" not in args:
            args.insert(1, "--user")
        if args[0] == "uninstall" and "-y" not in args:
            args.insert(1, "-y")
        code = PIP_CODE.replace("{args!r}", repr(args))
    elif parts and parts[0] in ("pip", "pip3"):
        return {"ok": False, "message": "pip works only in Blender. Roblox Studio runs Luau, not Python."}
    elif target == "blender":
        # one expression: print its value; statements run as they are
        try:
            compile(line, "<console>", "eval")
            code = f"__r = ({line})\nprint(repr(__r))"
        except SyntaxError:
            code = line
    else:
        code = line if line.startswith(("print", "local", "for", "if", "game", "workspace", "--")) or "=" in line else f"print({line})"
    with db.Session() as s:
        row = StudioCmd(username=user, target=target, ask="$ " + line, reply="", code=code, status="queued", model="console")
        s.add(row)
        s.commit()
        return {"ok": True, "id": row.id}


def run_cmd(user: str, cid: int, code: str = None) -> bool:
    """The member pressed Run (optionally after editing the code)."""
    with db.Session() as s:
        row = s.get(StudioCmd, cid)
        if row is None or row.username != user or not row.code:
            return False
        if code is not None and code.strip():
            row.code = code[:200000]
        row.status, row.result, row.sent_at, row.done_at = "queued", "", None, None
        s.commit()
        return True


def poll(key: str, target: str, scene: str = "") -> dict:
    """The add-on / plugin checks in: remember it is online, hand it the next command."""
    user = user_for_key(key)
    if not user or target not in TARGETS:
        return {"ok": False, "error": "bad key"}
    with db.Session() as s:
        row = s.get(StudioKey, user)
        now = dt.datetime.utcnow()
        dirty = False
        seen = getattr(row, f"{target}_seen", None)
        if seen is None or (now - seen).total_seconds() > 10:     # "online" only needs a fresh time now and then
            setattr(row, f"{target}_seen", now)
            dirty = True
        if scene and scene[:6000] != (getattr(row, f"{target}_scene", "") or ""):
            setattr(row, f"{target}_scene", scene[:6000])
            dirty = True
        cmd = s.scalars(select(StudioCmd).where(StudioCmd.username == user, StudioCmd.target == target,
                                                StudioCmd.status == "queued").order_by(StudioCmd.id)).first()
        out = {"ok": True, "user": user}
        if cmd:
            cmd.status, cmd.sent_at = "sent", now
            out.update(id=cmd.id, code=cmd.code)
            dirty = True
        if dirty:
            s.commit()
        return out


def result(key: str, cid: int, ok: bool, text: str, scene: str = "") -> bool:
    user = user_for_key(key)
    if not user:
        return False
    with db.Session() as s:
        row = s.get(StudioCmd, cid)
        if row is None or row.username != user:
            return False
        row.status, row.result, row.done_at = ("done" if ok else "error"), (text or "")[:6000], dt.datetime.utcnow()
        k = s.get(StudioKey, user)
        if scene and k:
            setattr(k, f"{row.target}_scene", scene[:6000])
        s.commit()
        return True


def clear(user: str, target: str) -> None:
    with db.Session() as s:
        for r in s.scalars(select(StudioCmd).where(StudioCmd.username == user, StudioCmd.target == target)).all():
            s.delete(r)
        s.commit()


# ---------- the add-on and plugin the member installs ----------

def blender_addon(site: str, key: str) -> str:
    return BLENDER_ADDON.replace("__SITE__", site.rstrip("/")).replace("__KEY__", key)


def roblox_plugin(site: str, key: str) -> str:
    return ROBLOX_PLUGIN.replace("__SITE__", site.rstrip("/")).replace("__KEY__", key)


BLENDER_ADDON = r'''bl_info = {"name": "Devinity Studio Link", "author": "Devinity", "version": (1, 2), "blender": (3, 0, 0),
           "location": "View3D > Sidebar > Devinity", "description": "Run what you ask the Devinity website AI", "category": "Development"}
import bpy, json, threading, traceback, io, contextlib, time, urllib.request

SITE = "__SITE__"
KEY = "__KEY__"
_state = {"on": False, "busy": False, "last": "Not connected", "job": None,
          "dirty": True, "sent_at": 0.0, "active_at": 0.0}


def _mark_dirty(*_a):
    _state["dirty"] = True          # cheap: only flips a flag; the scene list is built later, and rarely


def _scene():
    sc = bpy.context.scene
    lines = [f"Scene '{sc.name}', frames {sc.frame_start}-{sc.frame_end}, fps {sc.render.fps}"]
    for o in list(sc.objects)[:80]:
        d = getattr(o, "data", None)
        mats = ",".join(m.name for m in getattr(d, "materials", [])[:4] if m) if d is not None else ""
        lines.append(f"- {o.name} ({o.type}) at {tuple(round(v, 2) for v in o.location)}" + (f" mats:{mats}" if mats else "")
                     + (" animated" if o.animation_data and o.animation_data.action else ""))
    return "\n".join(lines)


def _post(path, data):
    req = urllib.request.Request(SITE + path, data=json.dumps(data).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "devinity-blender"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"{}")


def _fetch(scene):
    try:
        res = _post("/bridge/studio/poll", {"key": KEY, "target": "blender", "scene": scene})
        _state["last"] = "Connected as " + res.get("user", "?") if res.get("ok") else "Wrong link key"
        if res.get("code"):
            _state["job"] = res
    except Exception as e:
        _state["last"] = "Can't reach the website: " + str(e)[:60]
    _state["busy"] = False


def _tick():
    if not _state["on"]:
        return None
    now = time.time()
    job = _state.get("job")
    _state["job"] = None
    if job:
        _state["active_at"] = now
        out = io.StringIO()
        ok = True
        try:
            win = bpy.context.window_manager.windows[0] if bpy.context.window_manager.windows else None
            area = next((a for a in (win.screen.areas if win else []) if a.type == "VIEW_3D"), None)
            over = {"window": win, "screen": win.screen, "area": area,
                    "region": next((r for r in area.regions if r.type == "WINDOW"), None)} if win and area else {}
            with contextlib.redirect_stdout(out), bpy.context.temp_override(**over):
                exec(compile(job["code"], "devinity_ai", "exec"), {"bpy": bpy, "__name__": "__main__"})
        except Exception:
            ok = False
            out.write(traceback.format_exc()[-1500:])
        txt = out.getvalue()[-3000:] or ("Done." if ok else "Error.")
        sc = _scene()
        _state["dirty"], _state["sent_at"] = False, now
        threading.Thread(target=lambda: _post("/bridge/studio/result", {"key": KEY, "id": job["id"], "ok": ok,
                                                                        "text": txt, "scene": sc}), daemon=True).start()
    if not _state["busy"]:
        _state["busy"] = True
        # build the scene list only when something changed (and at most every 10 s), never on every check
        sc = ""
        if _state["dirty"] and now - _state["sent_at"] > 10:
            sc = _scene()
            _state["dirty"], _state["sent_at"] = False, now
        threading.Thread(target=_fetch, args=(sc,), daemon=True).start()
    # quick checks right after you used it, slower when idle (less work for Blender and the website)
    return 1.0 if now - _state["active_at"] < 120 else 3.0


class DEVINITY_OT_toggle(bpy.types.Operator):
    bl_idname = "devinity.toggle"
    bl_label = "Connect / Disconnect"

    def execute(self, context):
        _state["on"] = not _state["on"]
        if _state["on"]:
            _state["dirty"], _state["sent_at"], _state["active_at"] = True, 0.0, time.time()
            if not bpy.app.timers.is_registered(_tick):        # never two timers at once
                bpy.app.timers.register(_tick, first_interval=0.3)
        else:
            _state["last"] = "Disconnected"
        return {"FINISHED"}


class DEVINITY_PT_panel(bpy.types.Panel):
    bl_label = "Devinity Studio Link"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Devinity"

    def draw(self, context):
        col = self.layout.column()
        col.operator("devinity.toggle", text="Disconnect" if _state["on"] else "Connect to Devinity",
                     icon="LINKED" if _state["on"] else "UNLINKED")
        col.label(text=_state["last"])
        col.label(text="Then chat on the website.")


def register():
    bpy.utils.register_class(DEVINITY_OT_toggle)
    bpy.utils.register_class(DEVINITY_PT_panel)
    if _mark_dirty not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_mark_dirty)


def unregister():
    _state["on"] = False
    if _mark_dirty in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_mark_dirty)
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    bpy.utils.unregister_class(DEVINITY_PT_panel)
    bpy.utils.unregister_class(DEVINITY_OT_toggle)
'''


ROBLOX_PLUGIN = r'''-- Devinity Studio Link (Roblox Studio plugin). Save this file into your Plugins folder
-- (Studio: Plugins tab > Plugins Folder), then restart Studio and press the "Devinity" button.
-- When Studio asks to allow HTTP requests to the Devinity website, press Allow.
local HttpService = game:GetService("HttpService")
local ChangeHistoryService = game:GetService("ChangeHistoryService")
local SITE = "__SITE__"
local KEY = "__KEY__"

local toolbar = plugin:CreateToolbar("Devinity")
local button = toolbar:CreateButton("Devinity", "Connect to the Devinity website AI", "rbxassetid://4458901886")
local on = false
local dirty, sentAt, activeAt = true, 0, 0

-- only flip a flag when something changes; the scene list is built later, and rarely
local function markDirty() dirty = true end
for _, svc in ipairs({workspace, game:GetService("ServerScriptService"), game:GetService("StarterGui"),
	game:GetService("ReplicatedStorage"), game:GetService("StarterPlayer")}) do
	svc.ChildAdded:Connect(markDirty)
	svc.ChildRemoved:Connect(markDirty)
end

local function scene()
	local lines = {}
	for _, svc in ipairs({workspace, game:GetService("ServerScriptService"), game:GetService("StarterGui"),
		game:GetService("ReplicatedStorage"), game:GetService("StarterPlayer")}) do
		local n = 0
		for _, c in ipairs(svc:GetChildren()) do
			if n >= 40 then break end
			if not c:IsA("Terrain") and not c:IsA("Camera") then
				local s = svc.Name .. "/" .. c.Name .. " (" .. c.ClassName .. ")"
				if c:IsA("BasePart") then
					s = s .. string.format(" at %.1f,%.1f,%.1f", c.Position.X, c.Position.Y, c.Position.Z)
				end
				table.insert(lines, s)
				n = n + 1
			end
		end
	end
	return table.concat(lines, "\n")
end

local function post(path, data)
	local ok, res = pcall(function()
		return HttpService:PostAsync(SITE .. path, HttpService:JSONEncode(data), Enum.HttpContentType.ApplicationJson)
	end)
	if not ok then
		warn("[Devinity] " .. tostring(res))
		return nil
	end
	return HttpService:JSONDecode(res)
end

local function runCode(id, code)
	local logs = {}
	local env = setmetatable({print = function(...)
		local t = {}
		for i, v in ipairs({...}) do t[i] = tostring(v) end
		table.insert(logs, table.concat(t, " "))
		print(...)
	end}, {__index = getfenv(1)})
	local fn, err = nil, nil
	if loadstring then
		local good, f, e = pcall(loadstring, code)
		if good then fn, err = f, e end
	end
	local ok, msg
	if fn then
		setfenv(fn, env)
		ok, msg = pcall(fn)
	else
		-- loadstring is off in plugins on some versions: run it as a ModuleScript instead
		local m = Instance.new("ModuleScript")
		m.Name = "DevinityAI_" .. tostring(id)
		m.Source = "return function()\n" .. code .. "\nend"
		m.Parent = game:GetService("ServerStorage")
		ok, msg = pcall(function() require(m)() end)
		m:Destroy()
	end
	ChangeHistoryService:SetWaypoint("Devinity AI " .. tostring(id))
	dirty, sentAt, activeAt = false, os.clock(), os.clock()
	local text = table.concat(logs, "\n")
	if not ok then text = text .. "\nERROR: " .. tostring(msg or err) end
	post("/bridge/studio/result", {key = KEY, id = id, ok = ok and true or false, text = text ~= "" and text or "Done.", scene = scene()})
end

button.Click:Connect(function()
	on = not on
	button:SetActive(on)
	dirty, sentAt, activeAt = true, 0, os.clock()
	print(on and "[Devinity] Connected. Chat on the website." or "[Devinity] Disconnected.")
end)

task.spawn(function()
	while true do
		local now = os.clock()
		if on then
			local sc = ""
			if dirty and now - sentAt > 10 then          -- send the scene only when it changed (at most every 10 s)
				sc = scene()
				dirty, sentAt = false, now
			end
			local res = post("/bridge/studio/poll", {key = KEY, target = "roblox", scene = sc})
			if res and res.code then
				runCode(res.id, res.code)
			end
		end
		-- quick checks right after you used it, slower when idle
		task.wait((on and now - activeAt < 120) and 1 or 3)
	end
end)
'''
