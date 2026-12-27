"""dv: Devinity's helpers inside Blender (3.6 and newer). The website sends this with every script, so it is always the newest.

1. Building blocks for low-poly 3D explainer videos: people, houses, trees, animals, flowing air / water / heat, labels, camera shots.
2. Rendering in a second, hidden Blender, so the open Blender never freezes: test stills, a quick preview, the HD video.
Times are always SECONDS. Z is up, the ground is z = 0, the front of a thing looks to -Y.
"""
import bpy
import bmesh
import json
import math
import os
import random
import shutil
import sys
import time
from mathutils import Vector

CTX = {"site": "", "key": "", "id": 0, "src": ""}            # filled in by the website's script
SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
COLORS = {"white": "#F4F1EA", "black": "#22252B", "gray": "#9AA0A6", "dark": "#3B3F46", "red": "#E5483A", "orange": "#F08A33", "yellow": "#F7C843",
          "green": "#6DB552", "darkgreen": "#3F7F3B", "lime": "#A5CF57", "blue": "#3E8EDE", "sky": "#8CC9F0", "navy": "#27476E", "teal": "#2FA79B",
          "purple": "#8A63C9", "pink": "#EE86A7", "brown": "#8A5A3A", "wood": "#B9834F", "sand": "#DDBE8B", "soil": "#A9744A", "grass": "#8CC063",
          "concrete": "#C9C6BF", "metal": "#AEB6BF", "skin": "#C98E63", "water": "#4FB3E0", "hot": "#F2553D", "cold": "#58B7F0", "cream": "#F3DFB6"}
MOODS = {"day": ("#4C9FE0", "#CFE8F7", "#FFF3DC", 3.6, 48, 0.75), "morning": ("#7FB8E6", "#FFE1BD", "#FFDDA8", 3.2, 24, 0.7),
         "sunset": ("#5E6FB5", "#FFB27A", "#FFB878", 3.4, 14, 0.6), "night": ("#0B1330", "#233765", "#9DB8FF", 0.9, 50, 0.35),
         "storm": ("#4A5765", "#8E9AA5", "#D5DEE8", 1.3, 60, 0.6), "studio": ("#E9EDF2", "#F7F8FA", "#FFFFFF", 2.8, 50, 0.9)}
_labels = []


# ---------------------------------------------------------------- small tools
def _scene():
    return bpy.context.scene


def _fps():
    return _scene().render.fps


def _f(t):
    return 1 + float(t) * _fps()


def rgb(c, a=1.0):
    """A colour name, "#RRGGBB" or (r, g, b) → what Blender wants."""
    if not isinstance(c, str):
        return tuple(c[:3]) + (a,)
    h = COLORS.get(c.lower(), c).lstrip("#")
    if len(h) != 6:
        h = "9AA0A6"
    v = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v) + (a,)


def mat(color="white", rough=0.75, glow=0.0, alpha=1.0, metal=0.0):
    """A plain colour material (made once, then reused)."""
    name = f"dv {color} {rough:.2f} {glow:.2f} {alpha:.2f} {metal:.2f}"
    m = bpy.data.materials.get(name)
    if m:
        return m
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")

    def put(keys, v):
        for k in keys:
            if k in b.inputs:
                b.inputs[k].default_value = v
                return
    put(["Base Color"], rgb(color))
    put(["Roughness"], rough)
    put(["Metallic"], metal)
    put(["Specular IOR Level", "Specular"], 0.25)
    if glow:
        put(["Emission Color", "Emission"], rgb(color))
        put(["Emission Strength"], glow)
    if alpha < 1:
        put(["Alpha"], alpha)
        try:
            m.surface_render_method = "BLENDED"
        except (AttributeError, TypeError):
            m.blend_method = "BLEND"
    m.diffuse_color = rgb(color, alpha)
    return m


def _put(o, loc, rot, parent):
    _scene().collection.objects.link(o)
    o.location = loc
    o.rotation_euler = [math.radians(a) for a in rot]
    if parent is not None:
        o.parent = parent
    return o


def _obj(name, bm, material, loc=(0, 0, 0), rot=(0, 0, 0), parent=None, smooth=False, bevel=0.0):
    me = bpy.data.meshes.new(name)
    bm.normal_update()
    bm.to_mesh(me)
    bm.free()
    if smooth:
        me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    if material is not None:
        me.materials.append(material if not isinstance(material, (str, tuple, list)) else mat(material))
    o = _put(bpy.data.objects.new(name, me), loc, rot, parent)
    if bevel:
        b = o.modifiers.new("soft edges", "BEVEL")
        b.width, b.segments, b.limit_method = bevel, 2, "ANGLE"
    return o


def group(name="group", loc=(0, 0, 0), rot=(0, 0, 0), parent=None):
    """An empty that holds other things: move, turn or show the group and everything in it follows."""
    o = bpy.data.objects.new(name, None)
    o.empty_display_size = 0.2
    return _put(o, loc, rot, parent)


def box(size=(1, 1, 1), loc=(0, 0, 0), color="white", rot=(0, 0, 0), parent=None, name="box", bevel=None, **k):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1)
    bmesh.ops.scale(bm, vec=size, verts=bm.verts)
    return _obj(name, bm, mat(color, **k), loc, rot, parent, bevel=min(size) * 0.12 if bevel is None else bevel)


def cylinder(r=0.5, h=1, loc=(0, 0, 0), color="white", rot=(0, 0, 0), parent=None, name="cylinder", top=None, sides=24, **k):
    """loc is its middle. top = radius at the top (0 = a cone)."""
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=sides, radius1=r, radius2=r if top is None else max(top, 0.0001), depth=h)
    for f in bm.faces:
        f.smooth = len(f.verts) == 4
    return _obj(name, bm, mat(color, **k), loc, rot, parent)


def ball(r=0.5, loc=(0, 0, 0), color="white", squash=(1, 1, 1), rot=(0, 0, 0), parent=None, name="ball", low=False, **k):
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=2 if low else 4, radius=r)
    bmesh.ops.scale(bm, vec=squash, verts=bm.verts)
    return _obj(name, bm, mat(color, **k), loc, rot, parent, smooth=not low)


def text(words, loc=(0, 0, 0), size=0.4, color="black", rot=(90, 0, 0), parent=None, depth=0.01, name="text", **k):
    """Words standing in the world, readable from the front (-Y)."""
    c = bpy.data.curves.new(name, "FONT")
    c.body, c.size, c.extrude, c.align_x, c.align_y = str(words), size, depth, "CENTER", "CENTER"
    c.offset = size * 0.012
    c.materials.append(mat(color, **k))
    return _put(bpy.data.objects.new(name, c), loc, rot, parent)


def _tube(points, r, material, name="line", parent=None):
    c = bpy.data.curves.new(name, "CURVE")
    c.dimensions, c.bevel_depth, c.bevel_resolution, c.use_fill_caps = "3D", r, 3, True
    s = c.splines.new("BEZIER")
    s.bezier_points.add(len(points) - 1)
    for p, xyz in zip(s.bezier_points, points):
        p.co = xyz
        p.handle_left_type = p.handle_right_type = "AUTO"
    c.materials.append(material)
    return _put(bpy.data.objects.new(name, c), (0, 0, 0), (0, 0, 0), parent)


def line(points, color="white", r=0.03, parent=None, **k):
    """A smooth pipe / wire / rope through the points."""
    return _tube(points, r, mat(color, **k), parent=parent)


# ---------------------------------------------------------------- installed asset rigs (Spring, Rain, Snow)
_ASSET_IDS = ("spring", "rain", "snow")


def _asset_id(o):
    """Which installed asset an object is, or "" (tagged on install; name/collection match for older installs)."""
    aid = str(o.get("dv_asset", "") or "").lower()
    if aid in _ASSET_IDS:
        return aid
    col = getattr(o, "instance_collection", None)
    names = (o.name.lower(), (col.name.lower() if col else ""))
    for aid in _ASSET_IDS:
        if any(n == aid or n.startswith(aid + " ") or n.startswith(aid + ".") or n == "ch-" + aid for n in names):
            return aid
    return ""


def _assets():
    """{asset id: root object} for the installed rigs in this scene (top-most object of each)."""
    out = {}
    for o in _scene().objects:
        aid = _asset_id(o)
        if aid and (aid not in out or o.parent is None):
            out[aid] = o
    return out


def _simplify_viewport(s):
    """Heavy rigs stay smooth while editing. Stills/preview use the Eevee proxy in _proxy(); HD keeps full quality."""
    r = s.render
    for k, v in (("use_simplify", True), ("simplify_subdivision", 0), ("simplify_subdivision_render", 6),
                 ("simplify_child_particles", 0.1), ("simplify_child_particles_render", 1.0)):
        if hasattr(r, k):
            try:
                setattr(r, k, v)
            except Exception:
                pass
    ev = getattr(s, "eevee", None)
    if ev is not None and hasattr(ev, "taa_samples"):          # viewport samples only; render samples are set per render
        try:
            ev.taa_samples = 8
        except Exception:
            pass



def _asset_objects():
    """Every object of the installed rigs: override hierarchy plus linked collection contents."""
    seen, stack = {}, list(_assets().values())
    while stack:
        o = stack.pop()
        if id(o) in seen:
            continue
        seen[id(o)] = o
        stack.extend(getattr(o, "children", ()) or ())
        col = getattr(o, "instance_collection", None)
        if col is not None:
            stack.extend(col.objects)
            for c in col.children:
                stack.extend(c.objects)
    return list(seen.values())


_HEAVY_MODS = {"PARTICLE_SYSTEM", "DISPLACE", "OCEAN", "FLUID", "CLOTH", "SOFT_BODY", "DYNAMIC_PAINT", "EXPLODE"}


def _proxy(s, kind):
    """Eevee proxy for test stills + preview of heavy rigs (Spring hair/subdivision made preview take ~32 min).

    Preview/stills: hair curves and particle/heavy modifiers off in the render, subdivision capped at 1,
    child particles near zero, no raytracing/GTAO/fast-GI/soft shadows. HD restores every original value,
    so the HD quality option is untouched. Only the hidden render copy is changed, never the open scene.
    Returns True when a heavy installed rig is visible (so preview can also drop scale/samples)."""
    objs = _asset_objects()
    heavy = any(not getattr(o, "hide_render", False) for o in objs)
    fast = kind in ("stills", "preview") and heavy
    saved = json.loads(s.get("dv_proxy_saved", "{}"))
    r = s.render
    for k, v in (("use_simplify", True),
                 ("simplify_subdivision_render", 1 if fast else 6),
                 ("simplify_child_particles_render", 0.05 if fast else 1.0),
                 ("simplify_volumes_render", 0.25 if fast else 1.0)):
        if hasattr(r, k):
            try:
                setattr(r, k, v)
            except Exception:
                pass
    ev = getattr(s, "eevee", None)
    if ev is not None:
        for k, v in (("use_raytracing", not fast), ("use_gtao", not fast), ("use_fast_gi", not fast),
                     ("use_soft_shadows", not fast), ("use_volumetric_lights", not fast),
                     ("shadow_cube_size", "512" if fast else "1024"),
                     ("shadow_cascade_size", "512" if fast else "1024")):
            if hasattr(ev, k):
                try:
                    setattr(ev, k, v)
                except Exception:
                    pass
    for o in objs:
        hair = getattr(o, "type", "") == "CURVES" or any(w in o.name.lower() for w in ("hair", "fur", "particle"))
        if hair and hasattr(o, "hide_render"):
            key = "obj:" + o.name
            saved.setdefault(key, bool(o.hide_render))
            o.hide_render = True if fast else saved[key]
        for m in getattr(o, "modifiers", ()) or ():
            key = f"mod:{o.name}:{m.name}"
            if m.type in _HEAVY_MODS and hasattr(m, "show_render"):
                saved.setdefault(key, bool(m.show_render))
                m.show_render = False if fast else saved[key]
            elif m.type == "SUBSURF":
                for attr in ("levels", "render_levels"):
                    if hasattr(m, attr):
                        saved.setdefault(key + ":" + attr, int(getattr(m, attr)))
                        setattr(m, attr, min(1, saved[key + ":" + attr]) if fast else saved[key + ":" + attr])
    s["dv_proxy_saved"] = json.dumps(saved)
    if fast:
        print("Fast Eevee proxy: hair/particles/heavy modifiers off for stills/preview; HD keeps full quality.")
    return heavy

def _layer_collection(col):
    def walk(lc):
        if lc.collection == col:
            return lc
        for c in lc.children:
            hit = walk(c)
            if hit:
                return hit
        return None
    return walk(bpy.context.view_layer.layer_collection)


def show_asset(name="spring"):
    """Show one installed rig clearly in the middle of the stage and hide the others (Rain hidden in a Spring scene).
    Call right after dv.start(). Spring stands at (0,-2.5,0), big and fully inside a 9:16 frame.
    Returns the shown object, or None when that asset is not installed in this scene."""
    want = str(name or "spring").strip().lower()
    s, found = _scene(), _assets()
    _simplify_viewport(s)
    shown = None
    for aid, o in found.items():
        o["dv_asset"] = aid
        col = bpy.data.collections.get("dv asset " + aid) or bpy.data.collections.new("dv asset " + aid)
        if col.name not in s.collection.children:
            s.collection.children.link(col)
        for c in list(o.users_collection):
            if c != col:
                c.objects.unlink(o)
        if o.name not in col.objects:
            col.objects.link(o)
        on = aid == want
        lc = _layer_collection(col)
        if lc is not None:                                      # hides/shows the whole rig, helpers included
            lc.exclude = not on
            lc.hide_viewport = not on
        o.hide_render = o.hide_viewport = not on
        if on:
            o.location = (0, -2.5, 0)
            o.rotation_euler = (0, 0, 0)
            shown = o
    if shown is not None:
        try:
            animate_asset(want)
        except Exception:
            pass
        print(f"{want.capitalize()} rig shown in the centre at (0,-2.5,0); other installed rigs hidden; viewport simplified.")
    return shown


def _rig_armatures(root):
    seen, stack, out = set(), [root], []
    while stack:
        o = stack.pop()
        if o is None or id(o) in seen:
            continue
        seen.add(id(o))
        if getattr(o, "type", "") == "ARMATURE" and getattr(o, "pose", None):
            out.append(o)
        stack.extend(getattr(o, "children", ()) or ())
        col = getattr(o, "instance_collection", None)
        if col is not None:
            stack.extend(col.objects)
            for c in col.children:
                stack.extend(c.objects)
    return out


def _bone(arm, words, side=""):
    """First pose bone whose name contains a word (and side marker when given)."""
    for b in arm.pose.bones:
        n = b.name.lower().replace("-", "_").replace(" ", "_")
        if side:
            marks = ("." + side, "_" + side, side + "_", "left" if side == "l" else "right")
            if not any(m in n for m in marks):
                continue
        if any(w in n for w in words):
            return b
    return None


def _key_bone(b, frame, rot=None, loc=None):
    try:
        if rot is not None:
            b.rotation_mode = "XYZ"
            b.rotation_euler = rot
            b.keyframe_insert("rotation_euler", frame=frame)
        if loc is not None:
            b.location = loc
            b.keyframe_insert("location", frame=frame)
    except Exception:
        pass


def animate_asset(name="spring", action="walk", seconds=None):
    """Animate an installed rig (Spring/Rain): walk cycle on its pose bones - root bob + forward,
    opposite leg/arm swing, head look-around, blink when eyelid bones exist. Falls back to a whole-rig
    bob/turn when no pose bones are found, so the character ALWAYS moves, never only the camera.
    Call right after dv.show_asset(name). Returns True when bones were keyframed."""
    want = str(name or "spring").strip().lower()
    root = _assets().get(want)
    if root is None:
        return False
    s = _scene()
    dur = float(seconds or max(1.0, (s.frame_end - s.frame_start + 1) / max(1, _fps())))
    base_loc = tuple(root.location)
    arms = _rig_armatures(root)
    keyed = 0
    step, t = 0.2, 0.0
    times = []
    while t <= dur + 0.001:
        times.append(round(t, 3)); t += step
    for arm in arms:
        parts = {
            "root": _bone(arm, ("root", "hips", "pelvis", "cog", "master")),
            "head": _bone(arm, ("head",)),
            "neck": _bone(arm, ("neck",)),
        }
        for side in ("l", "r"):
            parts["thigh" + side] = _bone(arm, ("thigh", "upper_leg", "upleg", "leg_fk", "leg"), side)
            parts["shin" + side] = _bone(arm, ("shin", "lower_leg", "lowleg", "calf"), side)
            parts["arm" + side] = _bone(arm, ("upper_arm", "uparm", "arm_fk", "shoulder", "arm"), side)
            parts["fore" + side] = _bone(arm, ("forearm", "lower_arm", "lowarm", "elbow"), side)
            parts["lid" + side] = _bone(arm, ("eyelid", "lid", "blink"), side)
        if not any(parts.values()):
            continue
        rest = {k: (tuple(b.rotation_euler) if b else None) for k, b in parts.items()}
        rest_loc = tuple(parts["root"].location) if parts["root"] else (0, 0, 0)
        for tt in times:
            f = _f(tt)
            ph = 2 * math.pi * tt / 0.8                     # one walk cycle = 0.8 s
            swing = 0.55 * math.sin(ph) if action == "walk" else 0.08 * math.sin(ph)
            bob = 0.045 * abs(math.sin(ph)) if action == "walk" else 0.015 * math.sin(ph)
            def rot(key, dx=0.0, dy=0.0, dz=0.0):
                b, r = parts.get(key), rest.get(key)
                if b is not None and r is not None:
                    _key_bone(b, f, rot=(r[0] + dx, r[1] + dy, r[2] + dz))
            if parts["root"] is not None:
                _key_bone(parts["root"], f, loc=(rest_loc[0], rest_loc[1], rest_loc[2] + bob))
            rot("thighl", dx=swing); rot("thighr", dx=-swing)
            rot("shinl", dx=max(0.0, -0.7 * math.sin(ph))); rot("shinr", dx=max(0.0, 0.7 * math.sin(ph)))
            rot("arml", dx=-0.8 * swing); rot("armr", dx=0.8 * swing)
            rot("forel", dx=-0.35 - 0.2 * math.sin(ph)); rot("forer", dx=-0.35 + 0.2 * math.sin(ph))
            look = 0.35 * math.sin(2 * math.pi * tt / 4.0)
            rot("head", dx=0.06 * math.sin(ph * 2), dz=look)
            rot("neck", dz=0.5 * look)
            blink = 1.0 if (tt % 3.2) < 0.2 else 0.0
            rot("lidl", dx=0.9 * blink); rot("lidr", dx=0.9 * blink)
            keyed += sum(1 for b in parts.values() if b is not None)
    # whole-rig move too: gentle forward walk toward camera + bob/turn (also the no-bones fallback)
    for tt in times:
        f = _f(tt)
        ph = 2 * math.pi * tt / 0.8
        try:
            root.location = (base_loc[0] + 0.05 * math.sin(ph), base_loc[1] - 0.25 * tt / dur,  # small forward step: stays in locked frame
                             base_loc[2] + 0.03 * abs(math.sin(ph)))
            root.keyframe_insert("location", frame=f)
            root.rotation_euler = (0, 0, 0.06 * math.sin(ph))
            root.keyframe_insert("rotation_euler", frame=f)
        except Exception:
            pass
    print(f"{want.capitalize()} rig animated ({action}): {keyed} bone keys + whole-rig move over {dur:.0f}s.")
    return keyed > 0


# ---------------------------------------------------------------- locked asset framing (Spring full body, never occluded)
ASSET_POS = (0.0, -2.5, 0.0)          # where show_asset() stands the rig
ASSET_CAM = {                          # style: (cam, look, cam2, look2) - character ~40-60% of 9:16 frame height
    "full":  ((0, -6.4, 1.55), (0, -2.5, 0.85), (0, -6.0, 1.5), (0, -2.5, 0.85)),
    "close": ((0, -5.3, 1.5), (0, -2.5, 0.88), (0, -5.2, 1.45), (0, -2.5, 0.88)),
    "wide":  ((0, -6.5, 2.4), (0, -2.4, 0.85), (0, -6.2, 2.2), (0, -2.4, 0.85)),
}


def _asset_shown():
    """True when an installed rig is visible in this scene (asset framing lock applies)."""
    return any(not getattr(o, "hide_render", False) for o in _assets().values())


def _clamp(v, lo, hi):
    return max(lo, min(hi, float(v)))


def _lock_cam(cam, look):
    """Clamp an AI-chosen camera into the locked asset framing: full body centre, head/feet/hands
    inside 9:16, caption space at the bottom. Angle variety stays, far/close/cut-off does not."""
    cam = (_clamp(cam[0], -1.2, 1.2), _clamp(cam[1], -7.0, -5.2), _clamp(cam[2], 1.2, 2.6))
    look = (_clamp(look[0], -0.4, 0.4), _clamp(look[1], -2.8, -2.2), _clamp(look[2], 0.8, 1.05))
    return cam, look


def asset_camera(t0, t1, style="full", name=""):
    """THE camera for an installed-rig scene (Spring): locked full-body framing, slow dolly.
    style="full" (default, ~45% of frame height), "close" (~58%), "wide" (establishing, still full body).
    Use this instead of dv.shot() in asset scenes; dv.shot() is clamped to the same framing anyway."""
    cam, look, cam2, look2 = ASSET_CAM.get(str(style or "full").lower(), ASSET_CAM["full"])
    return shot(t0, t1, cam, look, cam2, look2, name=name or f"asset {style}")


def _no_occlude(loc):
    """Environment never stands between the camera and the rig: in an asset scene a prop placed in
    front of her (y < -1, near centre) is moved behind her (y=1.5). Side props (|x| >= 2.4) stay."""
    x, y, z = float(loc[0]), float(loc[1]), float(loc[2]) if len(loc) > 2 else 0.0
    if _asset_shown() and y < -1.0 and abs(x) < 2.4:
        return (x, 1.5, z)
    return (x, y, z)


def _pine(loc, h, rnd, parent):
    """One snow pine: trunk + 3 dark cones + snow caps. Proxy-safe low poly."""
    g = group("pine", loc, parent=parent)
    cylinder(h * 0.035, h * 0.3, (0, 0, h * 0.15), "brown", parent=g, top=h * 0.025, sides=8)
    for i, (r, z) in enumerate(((0.30, 0.42), (0.23, 0.62), (0.15, 0.82))):
        cylinder(h * r, h * 0.42, (0, 0, h * z), "#2E5E4E" if i % 2 else "#24503F", parent=g, top=0.001, sides=10)
        cylinder(h * r * 0.55, h * 0.2, (0, 0, h * (z + 0.13)), "#EAF4FA", parent=g, top=0.001, sides=10)
    return g


def frozen_forest(seed=1, trees=16, snow=True):
    """Safe frozen forest for an asset scene: snow ground, snow pines BEHIND the character (y >= 0.5,
    side trees only at |x| >= 3), snow rocks, cool light, gentle falling snow. Nothing occludes her.
    Call after dv.start(..., mood="storm") and dv.show_asset("spring"). Never invent this from parts."""
    rnd, g = random.Random(seed), group("frozen forest")
    patch((0, 4, 0), (34, 30), "#E8F1F8", name="snow ground").parent = g
    patch((0, -2.5, 0.01), (7, 6), "#F4F9FC", name="snow clearing").parent = g
    for i in range(max(4, int(trees))):
        if i % 4 == 3:                                   # side framing trees, clear of the centre
            x = rnd.choice((-1, 1)) * rnd.uniform(3.0, 5.5)
            p = (x, rnd.uniform(-0.5, 2.5), 0)
        else:                                            # behind her
            p = (rnd.uniform(-9, 9), rnd.uniform(1.0, 13), 0)
            if abs(p[0]) < 1.6 and p[1] < 3:             # keep the centre backdrop open for the spirit
                p = (p[0] + (2.2 if p[0] >= 0 else -2.2), p[1], 0)
        _pine(p, rnd.uniform(3.2, 6.0), rnd, g)
    for i in range(7):
        r = rock((rnd.choice((-1, 1)) * rnd.uniform(2.6, 6), rnd.uniform(0.5, 6), 0), rnd.uniform(0.3, 0.7), "#C9D6E2")
        r.parent = g
    lamp((0, 6, 7), "#BFE0FF", 500, 2.0).parent = g     # cool moon/snow bounce from behind
    if snow:
        flakes = group("falling snow", (0, 0, 0), parent=g)
        for i in range(70):
            ball(rnd.uniform(0.025, 0.055), (rnd.uniform(-4.5, 4.5), rnd.uniform(-4, 6), rnd.uniform(0.4, 6.5)),
                 "#FFFFFF", parent=flakes, low=True, glow=0.4)
        dur = max(1.0, (_scene().frame_end - _scene().frame_start + 1) / max(1, _fps()))
        move(flakes, 0, dur, (0.7, 0, -2.4), ease="even")
        flakes.location = (0, 0, 0)
    print("Frozen forest ready: snow pines behind the character, centre clear, falling snow.")
    return g


def spirit(loc=(1.9, 0.6, 0), scale=1.0, color="#9FE8FF"):
    """Safe ancient spirit: glowing translucent figure BESIDE/BEHIND the character (never in front of
    her, never covering her), halo, glowing eyes, rising sparkles, gentle float. Call after
    dv.frozen_forest(). Never invent this from parts."""
    x, y, z = float(loc[0]), float(loc[1]), float(loc[2]) if len(loc) > 2 else 0.0
    if y < -0.5:                                         # never between camera and character
        y = 0.6
    if abs(x) < 1.3:                                     # never covering her in the centre
        x = 1.9 if x >= 0 else -1.9
    k = max(0.4, float(scale or 1.0))
    g = group("ancient spirit", (x, y, z))
    cylinder(0.62 * k, 2.1 * k, (0, 0, 1.05 * k), color, parent=g, top=0.22 * k, sides=16, alpha=0.5, glow=0.9, rough=0.3)
    ball(0.34 * k, (0, 0, 2.35 * k), color, parent=g, alpha=0.65, glow=1.1, rough=0.3)
    for side in (-1, 1):                                 # arms reaching out, glowing eyes facing camera (-Y)
        cylinder(0.09 * k, 1.1 * k, (side * 0.55 * k, 0, 1.75 * k), color, (0, side * 55, 0), g,
                 top=0.05 * k, sides=10, alpha=0.5, glow=0.9)
        ball(0.045 * k, (side * 0.12 * k, -0.30 * k, 2.42 * k), "#FFFFFF", parent=g, low=True, glow=2.0)
    halo = [(math.cos(a) * 0.5 * k, 0, 2.85 * k + math.sin(a) * 0.14 * k)
            for a in (2 * math.pi * i / 24 for i in range(25))]
    line(halo, color, 0.03 * k, parent=g, glow=1.6)
    lamp((0, -0.4, 2.0 * k), color, 120, 1.2).parent = g
    rnd = random.Random(str(loc))
    sparks = group("spirit sparkles", (0, 0, 0), parent=g)
    for i in range(26):
        ball(rnd.uniform(0.02, 0.05), (rnd.uniform(-0.9, 0.9) * k, rnd.uniform(-0.5, 0.5), rnd.uniform(0.2, 2.8) * k),
             color, parent=sparks, low=True, glow=1.8)
    dur = max(1.0, (_scene().frame_end - _scene().frame_start + 1) / max(1, _fps()))
    bob(g, 0, dur, 0.16 * k, 2.4)
    move(sparks, 0, dur, (0, 0, 0.9 * k), ease="even")
    sparks.location = (0, 0, 0)
    print(f"Ancient spirit ready beside the character at ({x:.1f},{y:.1f},0), glowing, floating.")
    return g



# ---------------------------------------------------------------- the stage
def start(seconds, size="9:16", mood="day", name="My video", ground="grass", clear=True):
    """Call this first: an empty stage with sky, sun and ground, the right size and length (30 frames a second)."""
    s = _scene()
    if clear:
        keep, stack = set(), [o for o in s.objects if _asset_id(o)]
        while stack:                                            # installed rigs + their whole hierarchy survive
            o = stack.pop()
            if id(o) not in keep:
                keep.add(id(o))
                stack.extend(o.children)
        for o in list(s.objects):
            if id(o) in keep:
                continue
            bpy.data.objects.remove(o, do_unlink=True)
        for m in list(s.timeline_markers):
            s.timeline_markers.remove(m)
        for store in (bpy.data.meshes, bpy.data.curves, bpy.data.cameras, bpy.data.lights, bpy.data.materials, bpy.data.actions):
            for d in list(store):
                if d.users == 0:
                    store.remove(d)
        _labels.clear()
    s.render.fps, s.render.fps_base = 30, 1.0
    s.render.frame_map_old = s.render.frame_map_new = 100
    s.frame_start, s.frame_end = 1, max(2, int(round(seconds * 30)))
    s.render.resolution_x, s.render.resolution_y = SIZES.get(size, SIZES["9:16"])
    s.render.resolution_percentage = 100
    s["dv_name"], s["dv_shots"] = str(name)[:60], "[]"
    _engine(s)
    sky(mood)
    if ground:
        g = cylinder(80, 0.4, (0, 0, -0.2), ground, sides=64, name="ground")
        g["dv_ground"] = 1
    if "spring" in _assets():                                   # Spring scene by default: girl centre, Rain hidden
        show_asset("spring")
    else:
        _simplify_viewport(s)
    return s


def _engine(s):
    for e in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            s.render.engine = e
            break
        except TypeError:
            continue
    s.view_settings.view_transform = "Standard"
    try:
        s.view_settings.look = "None"
    except TypeError:
        pass
    ev = s.eevee
    for k, v in (("use_gtao", True), ("gtao_distance", 0.6), ("use_shadows", True), ("use_soft_shadows", True), ("use_fast_gi", True),
                 ("use_raytracing", True), ("taa_samples", 8)):
        if hasattr(ev, k):
            try:
                setattr(ev, k, v)
            except Exception:
                pass


def sky(mood="day"):
    top, low, sun, power, angle, fill = MOODS.get(mood, MOODS["day"])
    s = _scene()
    w = bpy.data.worlds.get("dv sky") or bpy.data.worlds.new("dv sky")
    s.world = w
    w.use_nodes = True
    nt = w.node_tree
    nt.nodes.clear()
    N = nt.nodes.new
    co, sep, ramp, bg, out = N("ShaderNodeTexCoord"), N("ShaderNodeSeparateXYZ"), N("ShaderNodeValToRGB"), N("ShaderNodeBackground"), N("ShaderNodeOutputWorld")
    nt.links.new(co.outputs["Generated"], sep.inputs[0])
    nt.links.new(sep.outputs["Z"], ramp.inputs[0])
    nt.links.new(ramp.outputs[0], bg.inputs[0])
    nt.links.new(bg.outputs[0], out.inputs[0])
    ramp.color_ramp.elements[0].color, ramp.color_ramp.elements[1].color = rgb(low), rgb(top)
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[1].position = 0.0, 0.45
    bg.inputs[1].default_value = fill
    for o in [o for o in s.objects if o.type == "LIGHT" and o.name.startswith("sun")]:
        bpy.data.objects.remove(o, do_unlink=True)
    l = bpy.data.lights.new("sun", "SUN")
    l.color, l.energy, l.angle = rgb(sun)[:3], power, math.radians(2.5)
    return _put(bpy.data.objects.new("sun", l), (0, 0, 30), (90 - angle, 0, 35), None)


def lamp(loc, color="#FFD9A0", power=200, size=0.5):
    l = bpy.data.lights.new("lamp", "POINT")
    l.color, l.energy, l.shadow_soft_size = rgb(color)[:3], power, size
    return _put(bpy.data.objects.new("lamp", l), loc, (0, 0, 0), None)


# ---------------------------------------------------------------- ready-made things
def patch(loc=(0, 0, 0), size=(6, 4), color="soil", round_=True, name="patch"):
    """A flat piece of ground (soil, sand, concrete, a yard)."""
    bm = bmesh.new()
    n = 28 if round_ else 4
    rnd = random.Random(str(loc))
    vs = []
    for i in range(n):
        a = 2 * math.pi * (i + (0 if round_ else 0.5)) / n
        k = 1 + (rnd.uniform(-0.05, 0.05) if round_ else 0)
        e = 1 if round_ else math.sqrt(2)
        vs.append(bm.verts.new((math.cos(a) * size[0] / 2 * k * e, math.sin(a) * size[1] / 2 * k * e, 0)))
    top = bm.faces.new(vs)
    r = bmesh.ops.extrude_face_region(bm, geom=[top])
    bmesh.ops.translate(bm, vec=(0, 0, 0.03), verts=[v for v in r["geom"] if isinstance(v, bmesh.types.BMVert)])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return _obj(name, bm, mat(color, 0.95), (loc[0], loc[1], loc[2] + 0.002))


def pond(loc=(0, 0, 0), size=(6, 4)):
    g = group("pond", loc)
    a = patch((0, 0, 0), (size[0] + 0.8, size[1] + 0.8), "sand")
    b = patch((0, 0, 0.03), size, "water")
    b.data.materials[0] = mat("water", 0.08, 0.05)
    a.parent = b.parent = g
    return g


def road(a=(-10, 0, 0), b=(10, 0, 0), width=3):
    a, b = Vector(a), Vector(b)
    d = b - a
    g = group("road", (a + b) / 2, (0, 0, math.degrees(math.atan2(d.y, d.x))))
    box((d.length, width, 0.05), (0, 0, 0.02), "dark", parent=g, bevel=0)
    for i in range(int(d.length // 1.6)):
        box((0.8, 0.12, 0.02), (-d.length / 2 + 0.8 + i * 1.6, 0, 0.052), "yellow", parent=g, bevel=0)
    return g


def tree(loc=(0, 0, 0), h=4, color="green"):
    g, rnd = group("tree", _no_occlude(loc)), random.Random(str(loc))
    cylinder(h * 0.05, h * 0.5, (0, 0, h * 0.25), "brown", parent=g, top=h * 0.035, sides=8)
    for x, y, z, r in ((0, 0, 0.72, 0.26), (0.16, 0.05, 0.6, 0.19), (-0.15, -0.06, 0.58, 0.2), (0.02, 0.14, 0.86, 0.17)):
        ball(h * r, (h * x, h * y, h * z), color, (1, 1, 0.9), (0, 0, rnd.uniform(0, 90)), g, low=True)
    return g


def palm(loc=(0, 0, 0), h=5):
    g, rnd = group("palm", _no_occlude(loc)), random.Random(str(loc))
    lean = rnd.uniform(-0.12, 0.12) * h
    top = Vector((lean, 0, h))
    _tube([(0, 0, 0), (lean * 0.3, 0, h * 0.5), top], h * 0.026, mat("wood", 0.9), "trunk", g)
    for i in range(9):
        a, bm = 2 * math.pi * i / 9 + rnd.uniform(-0.15, 0.15), bmesh.new()
        L, prev = h * 0.42, None
        for k in range(6):
            u = k / 5
            x, z, w = L * u, L * (0.34 * u - 0.72 * u * u), L * 0.13 * math.sin(math.pi * min(1, u * 0.86 + 0.14))
            row = [bm.verts.new((x, -w, z - w * 0.45)), bm.verts.new((x, 0, z)), bm.verts.new((x, w, z - w * 0.45))]
            if prev:
                bm.faces.new((prev[0], row[0], row[1], prev[1]))
                bm.faces.new((prev[1], row[1], row[2], prev[2]))
            prev = row
        _obj("leaf", bm, mat("darkgreen" if i % 2 else "green", 0.8), top, (0, 0, math.degrees(a)), g)
    for i in range(3):
        ball(h * 0.028, top + Vector((math.cos(i * 2.1) * h * 0.04, math.sin(i * 2.1) * h * 0.04, -h * 0.03)), "brown", parent=g, low=True)
    return g


def bush(loc=(0, 0, 0), size=0.8, color="green"):
    g, rnd = group("bush", _no_occlude(loc)), random.Random(str(loc))
    for i in range(4):
        ball(size * rnd.uniform(0.4, 0.6), (rnd.uniform(-0.5, 0.5) * size, rnd.uniform(-0.4, 0.4) * size, size * 0.3), color, (1, 1, 0.85), parent=g, low=True)
    return g


def rock(loc=(0, 0, 0), size=0.6, color="gray"):
    rnd = random.Random(str(loc)); loc = _no_occlude(loc)
    return ball(size, (loc[0], loc[1], loc[2] + size * 0.25), color, (rnd.uniform(0.8, 1.2), rnd.uniform(0.7, 1), 0.6), (0, 0, rnd.uniform(0, 180)), low=True, name="rock")


def cloud(loc=(0, 10, 12), size=2):
    g, rnd = group("cloud", loc), random.Random(str(loc))
    for i in range(5):
        ball(size * rnd.uniform(0.45, 0.75), ((i - 2) * size * 0.55, rnd.uniform(-0.2, 0.2) * size, rnd.uniform(0, 0.25) * size), "#FFFFFF", (1, 0.8, 0.62), parent=g, glow=0.25)
    return g


def fence(a=(-4, 0, 0), b=(4, 0, 0), h=1, color="wood"):
    a, b = Vector(a), Vector(b)
    d = b - a
    g = group("fence", a, (0, 0, math.degrees(math.atan2(d.y, d.x))))
    n = max(1, int(d.length // 1.2))
    for i in range(n + 1):
        box((0.1, 0.1, h), (d.length * i / n, 0, h / 2), color, parent=g)
    for z in (0.4, 0.8):
        box((d.length, 0.05, 0.1), (d.length / 2, 0, h * z), color, parent=g)
    return g


def nature(spread=16, count=14, keep=6, seed=1, palms=True):
    """Trees, bushes and rocks around the stage; nothing nearer than `keep` metres from the middle, and the front stays open for the camera."""
    rnd, g = random.Random(seed), group("nature")
    for i in range(count):
        a, r = rnd.uniform(math.radians(-15), math.radians(195)), rnd.uniform(keep, spread)
        p = (math.cos(a) * r, math.sin(a) * r, 0)
        o = (palm(p, rnd.uniform(4, 6.5)) if palms and i % 3 == 0 else tree(p, rnd.uniform(2.6, 4.4), rnd.choice(("green", "darkgreen", "lime"))) if i % 3 == 1
             else bush(p, rnd.uniform(0.6, 1.1)) if i % 2 else rock(p, rnd.uniform(0.3, 0.7)))
        o.parent = g
    return g


def _roof(w, d, rise, over, color, parent, z, front=True):
    bm = bmesh.new()
    x, y, t = w / 2 + over, d / 2 + over, 0.12
    drop = rise * over / (w / 2)
    for side in (-1, 1):
        if side == 1 and not front:
            continue
        pts = [(0, -y, rise), (0, y, rise), (side * x, y, -drop), (side * x, -y, -drop)]
        lo = [bm.verts.new(p) for p in pts]
        hi = [bm.verts.new((p[0], p[1], p[2] + t)) for p in pts]
        for q in ((lo[0], lo[1], lo[2], lo[3]), (hi[3], hi[2], hi[1], hi[0]), *[(lo[i], hi[i], hi[(i + 1) % 4], lo[(i + 1) % 4]) for i in range(4)]):
            bm.faces.new(q)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return _obj("roof", bm, mat(color, 0.6), (0, 0, z), parent=parent)


def house(loc=(0, 0, 0), w=4, d=5, h=2.6, wall="cream", roof="red", kind="house", cut=False, rot=0):
    """kind: "house" (walls, door, windows) or "open" (posts, low wall and wire: a coop, a shed, a market stall).
    cut = True takes away the front wall, to look inside. The gable (triangle) side is the front."""
    g = group("house", _no_occlude(loc), (0, 0, rot))
    box((w + 0.5, d + 0.5, 0.2), (0, 0, 0.1), "concrete", parent=g, name="floor")
    z0, rise, t = 0.2, w * 0.32, 0.12
    if kind == "open":
        for x in (-1, 1):
            for i in range(4):
                box((0.14, 0.14, h), (x * w / 2, -d / 2 + d * i / 3, z0 + h / 2), "wood", parent=g)
            box((t, d, 0.6), (x * w / 2, 0, z0 + 0.3), wall, parent=g)
            for i in range(3):
                box((0.03, d, 0.03), (x * w / 2, 0, z0 + 0.95 + i * (h - 1) / 3), "metal", parent=g, bevel=0)
        for y in ((1,) if cut else (-1, 1)):
            box((w, t, 0.6), (0, y * d / 2, z0 + 0.3), wall, parent=g)
        for y in (-1, 1):
            box((w, 0.12, 0.14), (0, y * d / 2, z0 + h), "wood", parent=g)
    else:
        for x in (-1, 1):
            box((t, d, h), (x * w / 2, 0, z0 + h / 2), wall, parent=g)
            for y in (-0.22, 0.22):
                box((0.04, d * 0.18, h * 0.32), (x * (w / 2 + t / 2), y * d, z0 + h * 0.58), "sky", parent=g, rough=0.15)
        for y in ((1,) if cut else (-1, 1)):
            box((w, t, h), (0, y * d / 2, z0 + h / 2), wall, parent=g)
            bm = bmesh.new()
            v = [bm.verts.new(p) for p in ((-w / 2, 0, 0), (w / 2, 0, 0), (0, 0, rise))]
            bm.faces.new(v)
            _obj("gable", bm, mat(wall), (0, y * d / 2, z0 + h), parent=g)
        if not cut:
            box((w * 0.24, 0.06, h * 0.72), (0, -d / 2 - t / 2, z0 + h * 0.36), "brown", parent=g, name="door")
            for x in (-0.33, 0.33):
                box((w * 0.18, 0.05, h * 0.3), (x * w, -d / 2 - t / 2, z0 + h * 0.6), "sky", parent=g, rough=0.15)
    r = _roof(w, d, rise, 0.45, roof, g, z0 + h)
    g["dv_top"] = z0 + h + rise
    r["dv_part"] = "roof"
    return g


def person(loc=(0, 0, 0), shirt="blue", pants="navy", skin="skin", hair="black", h=1.7, rot=0, hat=None, name="person"):
    """A simple friendly character. Use walk(), wave() and point() to make it act."""
    g = group(name, loc, (0, 0, rot))
    k = h / 1.7
    for side, tag in ((-1, "R"), (1, "L")):
        leg = group("leg" + tag, (side * 0.11 * k, 0, 0.78 * k), parent=g)
        cylinder(0.085 * k, 0.7 * k, (0, 0, -0.36 * k), pants, parent=leg, top=0.1 * k, sides=14)
        ball(0.11 * k, (0, -0.05 * k, -0.71 * k), "black", (0.85, 1.45, 0.62), parent=leg)
        arm = group("arm" + tag, (side * 0.26 * k, 0, 1.24 * k), (0, side * -10, 0), g)
        cylinder(0.055 * k, 0.24 * k, (0, 0, -0.11 * k), shirt, parent=arm, top=0.075 * k, sides=12)
        cylinder(0.045 * k, 0.26 * k, (0, 0, -0.33 * k), skin, parent=arm, top=0.05 * k, sides=12)
        ball(0.065 * k, (0, 0, -0.48 * k), skin, parent=arm)
        ball(0.076 * k, (0, 0, 0), shirt, parent=arm)
        g["arm" + tag], g["leg" + tag] = arm.name, leg.name
    cylinder(0.2 * k, 0.5 * k, (0, 0, 1.03 * k), shirt, parent=g, top=0.235 * k)
    ball(0.235 * k, (0, 0, 1.28 * k), shirt, (1, 0.98, 0.42), parent=g)
    ball(0.2 * k, (0, 0, 0.79 * k), pants, (1, 1, 0.45), parent=g)
    cylinder(0.07 * k, 0.12 * k, (0, 0, 1.38 * k), skin, parent=g)
    head = group("head", (0, 0, 1.56 * k), parent=g)
    g["head"] = head.name
    ball(0.2 * k, (0, 0, 0), skin, (0.94, 0.94, 1.06), parent=head)
    ball(0.208 * k, (0, 0.035 * k, 0.05 * k), hair, (0.99, 0.95, 0.98), parent=head)
    ball(0.03 * k, (0, -0.195 * k, -0.02 * k), skin, parent=head)
    for x in (-1, 1):
        ball(0.027 * k, (x * 0.07 * k, -0.172 * k, 0.025 * k), "black", (0.9, 0.6, 1.25), parent=head, rough=0.2)
    box((0.075 * k, 0.012, 0.014 * k), (0, -0.183 * k, -0.082 * k), "#8C4A3A", parent=head)
    if hat:
        cylinder(0.36 * k, 0.2 * k, (0, 0, 0.17 * k), hat, parent=head, top=0.02)
    return g


def chicken(loc=(0, 0, 0), size=0.5, color="white", rot=0):
    g, s = group("chicken", loc, (0, 0, rot)), size / 0.5
    ball(0.2 * s, (0, 0, 0.3 * s), color, (0.82, 1.12, 0.85), parent=g)
    ball(0.15 * s, (0, 0.2 * s, 0.42 * s), color, (0.5, 0.75, 1.0), (-35, 0, 0), g)
    for x in (-1, 1):
        ball(0.13 * s, (x * 0.15 * s, 0.02 * s, 0.32 * s), color, (0.4, 1.1, 0.72), (12, 0, 0), g)
        cylinder(0.014 * s, 0.17 * s, (x * 0.07 * s, 0, 0.085 * s), "orange", parent=g, sides=6)
        box((0.07 * s, 0.12 * s, 0.015 * s), (x * 0.07 * s, -0.03 * s, 0.01 * s), "orange", parent=g)
    head = group("head", (0, -0.17 * s, 0.47 * s), parent=g)
    g["head"] = head.name
    cylinder(0.1 * s, 0.2 * s, (0, 0.03 * s, -0.05 * s), color, (18, 0, 0), head, top=0.07 * s)
    ball(0.088 * s, (0, 0, 0.07 * s), color, parent=head)
    cylinder(0.034 * s, 0.09 * s, (0, -0.115 * s, 0.06 * s), "orange", (90, 0, 0), head, top=0.0, sides=8)
    for i, z in enumerate((0.15, 0.17, 0.15)):
        ball(0.032 * s, (0, (-0.045 + i * 0.045) * s, z * s), "red", (0.5, 1, 1.2), parent=head)
    ball(0.028 * s, (0, -0.09 * s, 0.0), "red", (0.6, 0.7, 1.4), parent=head)
    for x in (-1, 1):
        ball(0.016 * s, (x * 0.072 * s, -0.045 * s, 0.085 * s), "black", parent=head, rough=0.1)
    return g


def fish(loc=(0, 0, 0), size=0.5, color="orange", rot=0):
    g, s = group("fish", loc, (0, 0, rot)), size
    ball(0.5 * s, (0, 0, 0), color, (0.36, 1, 0.56), parent=g)
    cylinder(0.3 * s, 0.34 * s, (0, 0.58 * s, 0), color, (90, 0, 0), g, top=0.03 * s, sides=4).scale = (0.18, 1, 1)
    cylinder(0.2 * s, 0.24 * s, (0, 0.02 * s, 0.32 * s), color, (-20, 0, 0), g, top=0.02, sides=4).scale = (0.15, 1, 1)
    for x in (-1, 1):
        ball(0.05 * s, (x * 0.13 * s, -0.33 * s, 0.07 * s), "black", parent=g, rough=0.1)
    return g


def car(loc=(0, 0, 0), color="red", rot=0):
    g = group("car", loc, (0, 0, rot))
    box((1.7, 3.8, 0.6), (0, 0, 0.62), color, parent=g, bevel=0.14)
    box((1.45, 1.9, 0.58), (0, 0.2, 1.15), "sky", parent=g, bevel=0.16, rough=0.15)
    box((1.4, 1.5, 0.08), (0, 0.2, 1.45), color, parent=g)
    for x in (-1, 1):
        for y in (-1.15, 1.15):
            cylinder(0.36, 0.26, (x * 0.8, y, 0.36), "black", (0, 90, 0), g)
            cylinder(0.18, 0.28, (x * 0.8, y, 0.36), "metal", (0, 90, 0), g)
        ball(0.12, (x * 0.58, -1.9, 0.68), "cream", (1, 0.4, 0.8), parent=g, glow=1.0)
    return g


def drum(loc=(0, 0, 0), color="blue", h=0.9, words=""):
    g = group("drum", loc)
    cylinder(h * 0.33, h, (0, 0, h / 2), color, parent=g)
    for z in (0.02, 0.35, 0.65, 0.98):
        cylinder(h * 0.35, h * 0.04, (0, 0, h * z), color, parent=g)
    if words:
        box((h * 0.52, 0.02, h * 0.2), (0, -h * 0.34, h * 0.5), "white", parent=g)
        text(words, (0, -h * 0.355, h * 0.5), h * 0.52 / max(4, len(words)) * 1.5, "navy", parent=g)
    return g


def sign(words, loc=(0, 0, 0), size=1.0, color="white", ink="navy", rot=0):
    """A board on two posts (the channel name, a shop name, a place)."""
    g = group("sign", loc, (0, 0, rot))
    w = max(1.2, 0.3 * len(str(words))) * size
    for x in (-1, 1):
        box((0.08 * size, 0.08 * size, 1.3 * size), (x * w * 0.38, 0.05, 0.65 * size), "wood", parent=g)
    box((w, 0.07 * size, 0.62 * size), (0, 0, 1.25 * size), color, parent=g, bevel=0.03)
    text(words, (0, -0.045 * size, 1.25 * size), 0.42 * size, ink, parent=g)
    return g


def thermometer(loc=(0, 0, 0), h=2.0, level=0.4, color="hot"):
    """fill(it, t0, t1, level) makes it rise or fall (0 to 1)."""
    g = group("thermometer", loc)
    box((h * 0.3, 0.06, h * 1.12), (0, 0.05, h * 0.56), "white", parent=g, bevel=0.05)
    cylinder(h * 0.05, h * 0.86, (0, -0.03, h * 0.6), "gray", parent=g)
    ball(h * 0.1, (0, -0.04, h * 0.15), color, parent=g, glow=0.4)
    f = group("level", (0, -0.05, h * 0.17), parent=g)
    cylinder(h * 0.054, h * 0.84, (0, 0, h * 0.42), color, parent=f, glow=0.4)
    f.scale = (1, 1, max(0.01, level))
    for i in range(6):
        box((h * 0.05, 0.02, 0.015), (h * 0.1, 0.0, h * (0.24 + i * 0.14)), "dark", parent=g, bevel=0)
    g["level"] = f.name
    return g


# ---------------------------------------------------------------- movement
class _ease:
    """Keys made inside use this kind of movement."""

    def __init__(self, kind):
        self.kind = {"smooth": "BEZIER", "even": "LINEAR", "pop": "BACK", "bounce": "BOUNCE", "cut": "CONSTANT"}.get(kind, "BEZIER")

    def __enter__(self):
        self.e = bpy.context.preferences.edit
        self.old, self.e.keyframe_new_interpolation_type = self.e.keyframe_new_interpolation_type, self.kind

    def __exit__(self, *a):
        self.e.keyframe_new_interpolation_type = self.old


def _all(o):
    return [o, *o.children_recursive]


def move(o, t0, t1, to, ease="smooth"):
    """Go from where it is to `to` between t0 and t1."""
    with _ease(ease):
        o.keyframe_insert("location", frame=_f(t0))
        o.location = to
        o.keyframe_insert("location", frame=_f(t1))
    return o


def turn(o, t0, t1, deg, axis="z", ease="smooth"):
    """Turn BY this many degrees."""
    with _ease(ease):
        o.keyframe_insert("rotation_euler", frame=_f(t0))
        o.rotation_euler["xyz".index(axis)] += math.radians(deg)
        o.keyframe_insert("rotation_euler", frame=_f(t1))
    return o


def resize(o, t0, t1, scale, ease="smooth"):
    with _ease(ease):
        o.keyframe_insert("scale", frame=_f(t0))
        o.scale = scale if hasattr(scale, "__len__") else (scale,) * 3
        o.keyframe_insert("scale", frame=_f(t1))
    return o


def pop(o, t, dur=0.45):
    """Appear with a little bounce at time t (hidden before)."""
    full = tuple(o.scale)
    show(o, t)
    with _ease("pop"):
        o.scale = [v * 0.01 for v in full]
        o.keyframe_insert("scale", frame=_f(t))
        o.scale = full
        o.keyframe_insert("scale", frame=_f(t + dur))
    return o


def show(o, t0, t1=None):
    """Only visible from t0 to t1 (the whole group)."""
    for x in _all(o):
        for t, hid in ((0, t0 > 0), (t0, False), (t1, True)):
            if t is None:
                continue
            x.hide_render = x.hide_viewport = hid
            x.keyframe_insert("hide_render", frame=_f(t))
            x.keyframe_insert("hide_viewport", frame=_f(t))
        x.hide_render = x.hide_viewport = False
    return o


def hide(o, t):
    for x in _all(o):
        for tt, hid in ((0, False), (t, True)):
            x.hide_render = x.hide_viewport = hid
            x.keyframe_insert("hide_render", frame=_f(tt))
            x.keyframe_insert("hide_viewport", frame=_f(tt))
        x.hide_render = x.hide_viewport = False
    return o


def bob(o, t0, t1, height=0.08, every=1.0):
    """Gently up and down (breathing, floating, pecking about)."""
    z, t, up = o.location.z, t0, False
    while t <= t1:
        o.location.z = z + (height if up else 0)
        o.keyframe_insert("location", index=2, frame=_f(t))
        t, up = t + every / 2, not up
    o.location.z = z
    return o


def fill(o, t0, t1, level):
    """A thermometer (or anything with a "level") rises or falls to level (0 to 1)."""
    f = bpy.data.objects.get(o.get("level", "")) or o
    with _ease("smooth"):
        f.keyframe_insert("scale", frame=_f(t0))
        f.scale = (1, 1, max(0.01, level))
        f.keyframe_insert("scale", frame=_f(t1))
    return o


def _limb(p, part):
    return bpy.data.objects[p[part]]


def _swing(o, t, deg, axis=0):
    o.rotation_euler[axis] = math.radians(deg)
    o.keyframe_insert("rotation_euler", index=axis, frame=_f(t))


def walk(p, t0, t1, to, face=True):
    """A person walks to `to`: turns that way, legs and arms swing."""
    d = Vector(to) - p.location
    if face and d.xy.length > 0.01:
        with _ease("smooth"):
            p.keyframe_insert("rotation_euler", index=2, frame=_f(max(0, t0 - 0.25)))
            p.rotation_euler[2] = math.atan2(d.y, d.x) + math.pi / 2
            p.keyframe_insert("rotation_euler", index=2, frame=_f(t0))
    move(p, t0, t1, to, "even")
    n = max(2, int(round((t1 - t0) / 0.36)))
    for i in range(n + 1):
        t, a = t0 + (t1 - t0) * i / n, 0 if i in (0, n) else (30 if i % 2 else -30)
        for part, k in (("legL", 1), ("legR", -1), ("armL", -0.8), ("armR", 0.8)):
            _swing(_limb(p, part), t, a * k)
    return p


def wave(p, t0, t1, arm="R"):
    """Raise a hand and wave."""
    a, side = _limb(p, "arm" + arm), 1 if arm == "R" else -1
    rest = math.degrees(a.rotation_euler[1])
    _swing(a, t0, rest, 1)
    n = max(2, int((t1 - t0) / 0.3))
    for i in range(1, n):
        _swing(a, t0 + (t1 - t0) * i / n, side * (140 if i % 2 else 165), 1)
    _swing(a, t1, rest, 1)
    return p


def point(p, t0, t1, arm="R", up=85):
    """Hold an arm out to the front (to point at or to use something) from t0 to t1."""
    a = _limb(p, "arm" + arm)
    for t, v in ((t0, 0), (t0 + 0.35, -up), (t1 - 0.35, -up), (t1, 0)):
        _swing(a, t, v)
    return p


def nod(p, t0, t1, deg=14, every=0.8):
    """Head goes up and down (a person agrees, a chicken pecks with deg=60)."""
    h, t, i = _limb(p, "head"), t0, 0
    while t <= t1:
        _swing(h, t, deg if i % 2 else 0)
        t, i = t + every / 2, i + 1
    _swing(h, t1, 0)
    return p


def flow(points, t0, t1, color="cold", count=7, speed=2.0, size=0.16, trail=True):
    """Arrows that keep moving along a path: wind, heat, water, electricity. speed = seconds one arrow needs for the path."""
    g = group("flow")
    c = _tube(points, size * 0.13, mat(color, 0.5, 0.6, 0.45), "path", g)
    c.data.use_path = True
    if not trail:
        c.hide_render = c.hide_viewport = True
    for i in range(count):
        a = cylinder(size * 0.55, size * 1.35, (0, 0, 0), color, parent=g, top=0.0, sides=12, glow=0.7, name="arrow")
        k = a.constraints.new("FOLLOW_PATH")
        k.target, k.use_fixed_location, k.use_curve_follow, k.forward_axis, k.up_axis = c, True, True, "FORWARD_Z", "UP_Y"
        t = t0 - speed * i / count
        while t < t1:
            with _ease("even"):
                k.offset_factor = 0.0
                k.keyframe_insert("offset_factor", frame=_f(t))
                k.offset_factor = 1.0
                k.keyframe_insert("offset_factor", frame=_f(t + speed) - 0.02)
            t += speed
    return show(g, t0, t1)


def arrow(a, b, color="yellow", t=0, r=0.07):
    """One solid arrow from a to b that pops in at time t."""
    a, b = Vector(a), Vector(b)
    d = b - a
    g = group("arrow", a)
    g.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
    L = d.length
    cylinder(r, L * 0.72, (0, 0, L * 0.36), color, parent=g, glow=0.4)
    cylinder(r * 2.6, L * 0.3, (0, 0, L * 0.85), color, parent=g, top=0.0, glow=0.4)
    return pop(g, t) if t else g


def smoke(loc, t0, t1, color="white", size=0.25, height=2.0, count=6):
    """Puffs that rise and fade: steam, smoke, dust."""
    g, rnd = group("smoke", loc), random.Random(str(loc))
    for i in range(count):
        b = ball(size, (0, 0, 0), color, parent=g, alpha=0.5, low=False)
        t = t0 + i * 0.35
        while t < t1:
            with _ease("cut"):
                b.location, b.scale = (rnd.uniform(-0.2, 0.2) * size, 0, 0), (0.1,) * 3
                b.keyframe_insert("location", frame=_f(t) - 0.5)
            with _ease("even"):
                b.keyframe_insert("location", frame=_f(t))
                b.keyframe_insert("scale", frame=_f(t))
                b.location, b.scale = (rnd.uniform(-1, 1) * size * 2, rnd.uniform(-1, 1) * size, height), (1.5,) * 3
                b.scale = (1.1,) * 3
                b.keyframe_insert("scale", frame=_f(t + 1.3))
                b.keyframe_insert("location", frame=_f(t + 2.1))
                b.scale = (0.02,) * 3
                b.keyframe_insert("scale", frame=_f(t + 2.1))
            t += count * 0.35
    return show(g, t0, t1)


# ---------------------------------------------------------------- camera and labels
def shot(t0, t1, cam, look, cam2=None, look2=None, lens=35, name=""):
    """One camera shot from t0 to t1. cam / look: where the camera is and what it looks at; cam2 / look2: where it slowly goes.
    In an installed-rig scene the camera is locked to full-body framing (see asset_camera)."""
    s = _scene()
    if _asset_shown() and s.render.resolution_y > s.render.resolution_x:
        cam, look = _lock_cam(cam, look)
        if cam2:
            cam2, look2 = _lock_cam(cam2, look2 or look)
    d = bpy.data.cameras.new("shot")
    d.lens, d.sensor_fit, d.clip_end = lens, "VERTICAL" if s.render.resolution_y > s.render.resolution_x else "AUTO", 400
    if d.sensor_fit == "VERTICAL":
        d.sensor_height = 36
    c = _put(bpy.data.objects.new(f"shot {t0:g}s", d), cam, (0, 0, 0), None)
    aim = group("look", look)
    k = c.constraints.new("TRACK_TO")
    k.target, k.track_axis, k.up_axis = aim, "TRACK_NEGATIVE_Z", "UP_Y"
    if cam2:
        move(c, t0, t1, cam2)
        c.location = cam
    if look2:
        move(aim, t0, t1, look2)
        aim.location = look
    m = s.timeline_markers.new((name or f"shot {t0:g}s")[:60], frame=int(round(_f(t0))))
    m.camera = c
    if s.camera is None or t0 == 0:
        s.camera = c
    lst = json.loads(s.get("dv_shots", "[]"))
    lst.append([t0, t1, c.name, name])
    s["dv_shots"] = json.dumps(sorted(lst))
    return c


def label(words, at, t0, t1, color="yellow", ink="black", size=1.0):
    """A name tag next to the thing at `at`. It always faces the camera, stays inside the picture and above the captions."""
    _labels.append((str(words), Vector(at), t0, t1, color, ink, size))


def _place_labels():
    from bpy_extras.object_utils import world_to_camera_view as view
    s = _scene()
    shots = json.loads(s.get("dv_shots", "[]"))
    now, used = s.frame_current, {}
    for words, at, t0, t1, color, ink, size in _labels:
        for a, b, cname, _n in shots:
            lo, hi = max(a, t0), min(b, t1)
            c = bpy.data.objects.get(cname)
            if hi - lo < 0.15 or c is None:
                continue
            s.frame_set(int(_f((lo + hi) / 2)))
            bpy.context.view_layer.update()
            u, v, _z = view(s, c, at)
            f = [p for p in c.data.view_frame(scene=s)]
            w, h = max(p.x for p in f) * 2, max(p.y for p in f) * 2
            dist, k = 1.0, 1.0 / -f[0].z                        # one metre in front of the camera
            w, h = w * k, h * k
            ts = w * 0.062 * size
            bw = min(w * 0.86, ts * (0.62 * len(words) + 1.1))
            ts = min(ts, bw / (0.62 * len(words) + 1.1))
            bh = ts * 1.75
            u, v = min(1 - bw / w / 2 - 0.05, max(bw / w / 2 + 0.05, u)), min(0.9, max(0.36, v + 0.07))
            for uu, vv, ww, aa, bb in used.get(cname, []):       # two tags must not cover each other
                if aa < hi and bb > lo and abs(vv - v) < bh / h * 1.15 and abs(uu - u) < (ww + bw / w) / 2:
                    v = vv - bh / h * 1.25 if vv - bh / h * 1.25 > 0.34 else vv + bh / h * 1.25
            used.setdefault(cname, []).append((u, v, bw / w, lo, hi))
            g = group("label", ((u - 0.5) * w, (v - 0.5) * h, -dist), parent=c)
            p = box((bw, bh, 0.004), (0, 0, -0.004), color, parent=g, bevel=0.0, glow=0.75, name="tag")
            b_ = p.modifiers.new("round", "BEVEL")
            b_.width, b_.segments, b_.affect = bh * 0.3, 5, "EDGES"
            b_.limit_method = "WEIGHT"
            try:
                at_ = p.data.attributes.new("bevel_weight_edge", "FLOAT", "EDGE")
                for e in p.data.edges:
                    q, r_ = p.data.vertices[e.vertices[0]].co, p.data.vertices[e.vertices[1]].co
                    at_.data[e.index].value = 1.0 if abs(q.z - r_.z) > 1e-6 else 0.0
            except Exception:
                p.modifiers.remove(b_)
            x = text(words, (0, -ts * 0.04, 0.001), ts, ink, (0, 0, 0), g, 0.0003, glow=0.0)
            for o in (p, x):
                o.visible_shadow = False if hasattr(o, "visible_shadow") else None
            pop(g, lo + 0.05, 0.3)
            if hi < shots[-1][1]:
                hide_at = [hi]
                for o in _all(g):
                    o.hide_render = o.hide_viewport = True
                    o.keyframe_insert("hide_render", frame=_f(hide_at[0]))
                    o.keyframe_insert("hide_viewport", frame=_f(hide_at[0]))
                    o.hide_render = o.hide_viewport = False
    s.frame_set(now)
    _labels.clear()


_done = {"ready": False}


def finish(voice=True, hd=0):
    """Call this last: puts the labels in place, checks the shots and shows the first picture.
    voice=False: this video has no voice-over on purpose. hd=60: the member asked for 60 frames a second."""
    s = _scene()
    shots = json.loads(s.get("dv_shots", "[]"))
    if not shots:
        shot(0, s.frame_end / s.render.fps, (0, -12, 6), (0, 0, 1.5))
    _place_labels()
    s.frame_set(1)
    try:
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    area.spaces[0].region_3d.view_perspective = "CAMERA"
                    area.spaces[0].shading.type = "MATERIAL"
    except Exception:
        pass
    s["dv_quiet"], s["dv_hd"] = 0 if voice else 1, int(hd) if hd in (30, 60) else 0
    if not voice:
        for k in ("dv_voice", "dv_words", "dv_voice_name"):
            if k in s:
                del s[k]
    _ready()


def _ready():
    """The line the website waits for: after it, the test stills, the preview and the HD video start by themselves."""
    s = _scene()
    shots, gaps, end = json.loads(s.get("dv_shots", "[]")), [], 0.0
    for a, b, _c, _n in shots:
        if a - end > 0.1:
            gaps.append(f"{end:g}-{a:g} s")
        end = max(end, b)
    total = s.frame_end / s.render.fps
    _done["ready"] = True
    print(f"Ready: {total:g} seconds, {len(shots)} shots, {len(s.objects)} objects." + (" No camera shot for: " + ", ".join(gaps) + "." if gaps else "")
          + (f" The last shot ends at {end:g} s but the video is {total:g} s." if abs(end - total) > 0.5 else "")
          + (" No voice-over on purpose." if s.get("dv_quiet") else "") + (f" HD at {s['dv_hd']} fps." if s.get("dv_hd") else ""))


def _after():
    """Runs after every script from the chat: a small change to a video (a colour, a label) also counts as a new version of it."""
    s = _scene()
    if _done["ready"] or "dv_name" not in s or not json.loads(s.get("dv_shots", "[]")):
        return
    if _labels:
        _place_labels()
    _ready()


# ---------------------------------------------------------------- this computer
def pc():
    """What renders on this computer: a real graphics card, or the small one inside the processor."""
    import platform
    out = {"os": platform.system(), "blender": bpy.app.version_string, "threads": os.cpu_count() or 0, "gpu": "", "kind": "unknown", "better": ""}
    try:
        import gpu
        out["gpu"] = str(gpu.platform.renderer_get())
    except Exception:
        pass
    out["kind"] = gpu_kind(out["gpu"])
    try:                                                 # a laptop with two: Blender may be using the slow one
        import addon_utils
        addon_utils.enable("cycles")
        pr = bpy.context.preferences.addons["cycles"].preferences
        names = []
        for t in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"):
            try:
                names += [d.name for d in pr.get_devices_for_type(t)]
            except Exception:
                pass
        big = next((n for n in names if gpu_kind(n) == "gpu"), "")
        if out["kind"] != "gpu" and big:
            out["better"] = big
    except Exception:
        pass
    return out


def gpu_kind(name):
    n = str(name).lower()
    if not n:
        return "unknown"
    if any(w in n for w in ("llvmpipe", "softpipe", "software", "basic render", "swiftshader")):
        return "none"
    if any(w in n for w in ("nvidia", "geforce", "quadro", "rtx", "gtx", "tesla", "radeon rx", "radeon pro", "apple m")) or ("arc" in n.split("/")[0] and any(
            w in n for w in ("a310", "a350", "a370", "a380", "a550", "a580", "a730", "a750", "a770", "b570", "b580"))):
        return "gpu"
    if any(w in n for w in ("intel", "uhd", "iris", "radeon", "vega", "adreno", "mali")):
        return "integrated"
    return "unknown"


# ---------------------------------------------------------------- talking to the website
def _post(what, data, raw=None, timeout=60):
    import urllib.request
    head = {"User-Agent": "devinity-blender"}
    if raw is None:
        body, head["Content-Type"] = json.dumps(dict(data, key=CTX["key"])).encode(), "application/json"
    else:
        body = raw
        head.update({"Content-Type": "application/octet-stream", "X-Studio-Key": CTX["key"], "X-Studio-Info": json.dumps(data)})
    with urllib.request.urlopen(urllib.request.Request(CTX["site"] + "/bridge/studio/" + what, data=body, headers=head), timeout=timeout) as r:
        return r.read()


def _home():
    name = "".join(c if c.isalnum() or c in " -_" else "" for c in str(_scene().get("dv_name", "My video"))).strip() or "My video"
    base = os.path.join(os.path.expanduser("~"), "Videos")
    d = os.path.join(base if os.path.isdir(base) else os.path.expanduser("~"), "Devinity", name)
    os.makedirs(d, exist_ok=True)
    return d


def hello():
    """Tell the website about this computer."""
    p = pc()
    s = _scene()
    p["seconds"], p["size"] = round(s.frame_end / s.render.fps, 1) if "dv_name" in s else 0, [s.render.resolution_x, s.render.resolution_y]
    _post("pc", {"pc": p})
    print(f"{p['gpu'] or 'Unknown graphics'} · {p['threads']} CPU threads · Blender {p['blender']}")
    if p["better"]:
        print(f"This computer also has {p['better']}, but Blender is not using it.")


_mon = {"p": None}


def _guard():
    return os.path.join(bpy.app.tempdir or os.path.expanduser("~"), "devinity_guard.json")


def _put_json(path, d):
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(path + ".tmp", path)
    except OSError:                                          # the other program is reading it: next time
        pass


def _wake(pids):
    """The hardware protection gives a renderer short rests. If the watching program was closed in the middle of one, let the renderer go on."""
    for pid in pids:
        try:
            if os.name == "nt":
                import ctypes as c
                k, n = c.WinDLL("kernel32"), c.WinDLL("ntdll")
                k.OpenProcess.argtypes, k.OpenProcess.restype = [c.c_ulong, c.c_int, c.c_ulong], c.c_void_p
                k.CloseHandle.argtypes = n.NtResumeProcess.argtypes = [c.c_void_p]
                h = k.OpenProcess(0x0800, 0, pid)
                if h:
                    n.NtResumeProcess(h)
                    k.CloseHandle(h)
            else:
                import signal
                os.kill(pid, signal.SIGCONT)
        except Exception:
            pass


def monitor(src):
    """Start the small program that tells the page how busy the graphics chips are and protects them (its own process, so Blender never waits)."""
    import sys
    import threading
    path = os.path.join(bpy.app.tempdir or os.path.expanduser("~"), "devinity_gpu.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(src)
    v = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    own = [os.path.join(sys.prefix, *x) for x in (("bin", "python.exe"), ("python.exe",), ("bin", v), ("bin", "python3"))] + [sys.executable or ""]
    tries = [[x, "-I", path] for x in own if os.path.isfile(x) and os.path.basename(x).lower().startswith("python")][:1]
    if bpy.app.binary_path:
        tries.append([bpy.app.binary_path, "-b", "--factory-startup", "-P", path])          # Blender itself can run it too
    _mon["how"] = tries, dict(os.environ, DV_SITE=CTX["site"], DV_KEY=CTX["key"], DV_PID=str(os.getpid()), DV_GUARD=_guard(), DV_PIPE="1")
    err = _look_again()
    if err:
        threading.Thread(target=lambda: _post("gpu", {"samples": [], "error": err[:150]}), daemon=True).start()


def _look_again():
    """(Re)start it. Also called while something renders, when it stopped for any reason."""
    import subprocess
    p = _mon["p"]
    if p and p.poll() is None:                           # the website asks again only when it hears nothing
        try:
            p.stdin.close()                              # asks it to stop properly
            p.wait(4)
        except Exception:
            p.kill()
            p.wait()
        _wake(_run.get("pids", []))
    err, flags = "Python was not found", {"creationflags": 0x08000000 | 0x00004000} if os.name == "nt" else {}
    for cmd in _mon["how"][0]:
        try:
            _mon["p"] = subprocess.Popen(cmd, env=_mon["how"][1], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
            return ""
        except OSError as e:
            err = str(e)
    return err


def voice(name, words):
    """Download the voice-over made on the website and put its length on the video."""
    raw = _post("voice", {"name": name}, timeout=180)
    if len(raw) < 1000:
        raise RuntimeError("The voice-over could not be downloaded.")
    path = os.path.join(_home(), "voice" + os.path.splitext(name)[1])
    with open(path, "wb") as f:
        f.write(raw)
    s = _scene()
    s["dv_voice"], s["dv_words"], s["dv_voice_name"] = path, json.dumps(words), name
    end = words[-1][2] if words else 0
    print(f"Voice-over saved: {path} ({end:.1f} s)")


# ---------------------------------------------------------------- rendering in a hidden second Blender
def _sig():
    """A short number that changes when the scene changes, so an interrupted render only continues for the same video."""
    import zlib
    s, h = _scene(), 0
    dg = bpy.context.evaluated_depsgraph_get()
    for o in s.objects:
        e = o.evaluated_get(dg)
        bits = o.name + "".join(f"{v:.2f}" for row in e.matrix_world for v in row) + str(len(o.data.vertices) if o.type == "MESH" else 0) \
            + ",".join(m.name for m in getattr(o.data, "materials", None) or [] if m) + (o.data.body if o.type == "FONT" else "")
        h = zlib.crc32(bits.encode(), h)
    return f"{h:x}-{s.frame_end}-{s.render.resolution_x}-{len(bpy.data.actions)}-{s.get('dv_rev', 0)}"


_run = {"p": None, "stop": False}


def _halt(why):
    """Stop the hidden Blender. why: "member" = the member stopped it, "new" = a newer version of the video takes its place."""
    p = _run["p"]
    if not p or p.poll() is not None:
        return False
    _run["stop"] = True
    if _run.get("job"):
        _run["job"]["why"] = why
    p.terminate()
    _wake(_run.get("pids", []))
    try:
        p.wait(10)
    except Exception:
        p.kill()
    return True


def cancel():
    print("Stopped. It can go on later from where it stopped." if _halt("member") else "Nothing is rendering.")


def render(kind, captions=True, again=False, rev=0):
    """kind: stills, preview, hd30, hd60. Works in the background; Blender stays free to use.
    again: takes the place of a render that is still running. rev: only when the open scene is still that version of the video."""
    import subprocess
    import threading
    import zlib
    if _run["p"] and _run["p"].poll() is None:
        if not again:
            raise RuntimeError("A render is already running. Wait for it, or press Stop.")
        _halt("new")
    exe = bpy.app.binary_path or CTX.get("exe", "")
    if not exe:
        raise RuntimeError("Blender's own program was not found.")
    s = _scene()
    if rev and s.get("dv_rev") != rev:
        raise RuntimeError("Another scene is open in Blender now, so this video was not rendered. Open the video again, or run its script again.")
    if s.camera is None and not s.timeline_markers:
        raise RuntimeError("There is no camera yet. Run the script of your video first.")
    v = CTX.get("voice")
    if v and not s.get("dv_quiet") and (s.get("dv_voice_name") != v[0] or not os.path.exists(s.get("dv_voice", ""))):      # Blender was closed in between
        voice(*v)
    home = _home()
    work = os.path.join(home, "work")
    os.makedirs(work, exist_ok=True)
    name = f"{kind}-{zlib.crc32(_sig().encode()):08x}"       # frames of another version of the video are never mixed in
    frames = os.path.join(work, name)
    go_on = kind != "stills" and os.path.isdir(frames)
    for old in os.listdir(work):
        if os.path.isdir(os.path.join(work, old)) and old.split("-")[0] == kind and (old != name or not go_on):
            shutil.rmtree(os.path.join(work, old), ignore_errors=True)
    os.makedirs(frames, exist_ok=True)
    blend, src, job = (os.path.join(work, n) for n in ("render.blend", "dv_render.py", "job.json"))
    now = s.frame_current
    bpy.ops.wm.save_as_mainfile(filepath=blend, copy=True, compress=False)
    s.frame_set(now)
    with open(src, "w", encoding="utf-8") as f:
        f.write(CTX["src"])
    n = 1
    out = os.path.join(home, {"stills": "stills", "preview": "preview"}.get(kind, "HD") + f"_v{n}.mp4")
    while os.path.exists(out):
        n += 1
        out = os.path.join(home, os.path.basename(out).rsplit("_v", 1)[0] + f"_v{n}.mp4")
    info = {"kind": kind, "frames": frames, "out": out, "progress": os.path.join(work, "progress.json"), "captions": bool(captions),
            "seconds": round(s.frame_end / s.render.fps, 2), "guard": _guard(), "job": job, "two": os.environ.get("DV_TWO", "")}
    if os.path.exists(info["progress"]):
        os.remove(info["progress"])
    log = open(os.path.join(work, "log.txt"), "w", encoding="utf-8", errors="replace")
    flags = {"creationflags": 0x08000000 | 0x00004000} if os.name == "nt" else {}       # no black window, lower priority
    cmd = [exe] + ([] if CTX.get("exe") else ["-b", "--factory-startup", blend, "--python-exit-code", "1", "-P"]) + [src, "--", job]
    if CTX.get("exe"):
        cmd.append(blend)
    info["cmd"] = cmd
    with open(job, "w", encoding="utf-8") as f:
        json.dump(info, f)
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, **flags)
    ticket = {"why": ""}
    _run.update(p=p, stop=False, job=ticket, pids=[p.pid])
    _put_json(info["guard"] + ".on", {"pids": [p.pid], "job": CTX["id"]})               # from here on the hardware protection watches it
    if CTX.get("watch") and (time.time() - _read(info["guard"]).get("at", 0) > 5 or "brake" not in _read(info["guard"])):
        monitor(CTX["watch"])
    threading.Thread(target=_watch, args=(p, info, dict(CTX), log.name, ticket), daemon=True).start()
    print({"stills": "Rendering the test stills", "preview": "Rendering the preview"}.get(kind, "Rendering the HD video")
          + " in the background" + (" (continuing the render that was stopped)" if go_on else "") + ". You can keep using Blender. Files: " + home)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _watch(p, info, ctx, log, ticket):
    """Follows the hidden Blender and tells the website. Runs in a thread: never touches Blender's own data."""
    sent, last, hot, looked = set(), 0.0, 0, time.time()

    def tell(what, data, raw=None, timeout=60, tries=4):
        for n in range(tries):
            try:
                return _post(what, data, raw, timeout)
            except Exception as e:
                if n == tries - 1:
                    print("Devinity:", str(e)[:120])
                time.sleep(min(20, 1 + 2 * n))
        return b""
    while True:
        alive = p.poll() is None
        d, g, now = _read(info["progress"]), _read(info["guard"]), time.time()
        if _run["p"] is p:
            _run["pids"] = [p.pid] + ([d["second"]] if d.get("second") else [])
            _put_json(info["guard"] + ".on", {"pids": _run["pids"] if alive else [], "job": ctx["id"]})
        known = now - g.get("at", 0) < 8
        if known:
            hot = max(hot, g.get("temp", 0))
        elif alive and _run["p"] is p:                       # the protection is not answering: wake the renderer and start it again
            _wake(_run["pids"])
            if _mon.get("how") and now - looked > 15:
                looked = now
                _look_again()
        for f in d.get("files", []):
            if f not in sent and os.path.exists(f):
                sent.add(f)
                with open(f, "rb") as h:
                    tell("media", {"id": ctx["id"], "kind": "still", "name": os.path.basename(f), "n": len(sent)}, h.read())
        if now - last > 3 and d and alive:
            last = now
            tell("progress", {"id": ctx["id"], "kind": info["kind"], **{k: d.get(k, 0) for k in ("done", "total", "spf", "left", "step", "two")},
                              "guard": {k: g.get(k, 0) for k in ("level", "what", "use", "temp", "body", "brake")} if known else {"level": -1}}, tries=1)
        if not alive:
            break
        time.sleep(1.2)
    if ticket["why"] == "new":                               # a newer version of the video is rendering now: nothing to tell
        return
    d = _read(info["progress"])
    end = {"id": ctx["id"], "kind": info["kind"], "times": d.get("times", {}), "seconds": info["seconds"], "stopped": ticket["why"] == "member", "link": "", "error": "",
           "hot": hot, "avg": g.get("avg", 0) if known else 0, "top": g.get("top", 0) if known else 0}
    if d.get("ok") and info["kind"] == "preview":
        with open(info["out"], "rb") as h:
            raw = h.read()
        if len(raw) < 90e6:
            tell("media", {"id": ctx["id"], "kind": "preview", "name": "preview.mp4"}, raw, 900, 8)
        end["file"] = info["out"]
    elif d.get("ok") and info["kind"].startswith("hd"):
        end["file"] = info["out"]
        try:
            end["link"] = _to_drive(info["out"], ctx["id"], tell)
        except Exception as e:
            end["error"] = "The video is on your computer, but Google Drive did not take it: " + str(e)[:150]
    elif not d.get("ok") and not ticket["why"]:
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                lines = [x.strip() for x in f.read().splitlines() if x.strip()]
            end["error"] = (d.get("error") or next((x for x in reversed(lines) if "Error" in x), lines[-1] if lines else "The render stopped."))[:300]
        except Exception:
            end["error"] = "The render stopped."
    tell("finished", end, tries=25)                          # the website may be restarting right now: the next step waits for this


def _to_drive(path, cid, tell):
    """The website asks Google for an upload address; the video goes straight from this computer to the member's Drive."""
    import http.client
    import urllib.parse
    size = os.path.getsize(path)
    r = json.loads(_post("drive", {"id": cid, "name": os.path.basename(path), "size": size}) or b"{}")
    if not r.get("url"):
        raise RuntimeError(r.get("message") or "no upload address")
    u = urllib.parse.urlsplit(r["url"])
    c = (http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection)(u.netloc, timeout=600)
    c.putrequest("PUT", u.path + "?" + u.query)
    c.putheader("Content-Type", "video/mp4")
    c.putheader("Content-Length", str(size))
    c.endheaders()
    done, last = 0, 0.0
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            c.send(b)
            done += len(b)
            if time.time() - last > 4:
                last = time.time()
                tell("progress", {"id": cid, "kind": "drive", "done": done >> 20, "total": size >> 20, "spf": 0, "left": 0, "step": "Saving to your Google Drive"})
    a = c.getresponse()
    raw = a.read()
    if a.status not in (200, 201):
        raise RuntimeError(f"Google answered {a.status}")
    return json.loads(raw).get("webViewLink", "")


# ---------------------------------------------------------------- this part runs inside the hidden Blender
QUALITY = {"stills": (0.4, 12, 30), "preview": (0.5, 8, 15), "hd30": (1.0, 32, 30), "hd60": (1.0, 32, 60)}       # size, samples, frames a second


def _quality(s, kind):
    k, samples, fps = QUALITY[kind]
    if _proxy(s, kind) and kind in ("stills", "preview"):      # heavy rig: adaptive scale/samples, HD unchanged
        k, samples = (0.4, 4) if kind == "stills" else (0.35, 4)
    s["dv_render_scale"] = k
    s.render.resolution_percentage = int(k * 100)
    ev = s.eevee
    for name in ("taa_render_samples",):
        if hasattr(ev, name):
            setattr(ev, name, samples)
    if hasattr(ev, "use_raytracing"):
        ev.use_raytracing = kind.startswith("hd")
    s.render.use_persistent_data = True
    s.render.use_motion_blur = False
    im = s.render.image_settings
    if hasattr(im, "media_type"):
        im.media_type = "IMAGE"
    im.file_format, im.color_mode, im.quality = "JPEG", "RGB", 92
    s.render.use_file_extension = True
    return fps


def _cool(info, took, save=None):
    """Hardware protection, between two frames. The short rests inside a frame are given by gpu_watch.py; here only what they can't do."""
    g = _read(info.get("guard", ""))
    if time.time() - g.get("at", 0) > 12:                    # no numbers from this computer: always a rest, so the average stays under 90%
        time.sleep(min(3.0, took * 0.18))
        return
    level = g.get("level", 0)
    rest = max(g.get("rest", 0), 0.5 if level == 2 else 0)
    if rest:
        time.sleep(max(0.05, min(6.0, took * rest)))
    while level == 3:                                        # hot: wait until it is cooler
        if save:
            save(step="Cooling down")
        time.sleep(1)
        g = _read(info["guard"])
        level = g.get("level", 0) if time.time() - g.get("at", 0) < 12 else 0


class _Second:
    """A second renderer for the same video, so the processor and the graphics card both have work. Only while it really is faster and cool."""

    def __init__(self, info):
        heavy_preview = info.get("kind") in ("stills", "preview") and bool(_assets())
        self.i, self.p, self.state, self.t, self.before, self.told = info, None, "wait" if info.get("two") != "off" and not heavy_preview else "no", 0.0, 0.0, os.path.join(os.path.dirname(info["job"]), "second.json")

    def on(self):
        return bool(self.p and self.p.poll() is None)

    def start(self):
        import subprocess
        job = os.path.join(os.path.dirname(self.i["job"]), "job2.json")
        with open(job, "w", encoding="utf-8") as f:
            json.dump(dict(self.i, helper=self.told), f)
        if os.path.exists(self.told):
            os.remove(self.told)
        flags = {"creationflags": 0x08000000 | 0x00004000} if os.name == "nt" else {}
        self.p = subprocess.Popen([job if x == self.i["job"] else x for x in self.i["cmd"]], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)

    def stop(self):
        if self.on():
            self.p.kill()
        if self.p:
            self.p.wait()
        self.state = "no"

    def look(self, n, rate, left):
        """Called about once a second. rate = frames a second in the last while. True = the speed changed, measure again."""
        g, now = _read(self.i["guard"]), time.time()
        level = g.get("level", 0) if now - g.get("at", 0) < 12 else 0
        if self.state in ("try", "yes") and (level >= 2 or not self.on()):          # warm, or it stopped by itself
            self.stop()
            return True
        if self.state == "wait" and n >= 10 and rate:
            room = level == 0 and g.get("brake", 99) < 3 and 0 <= g.get("gpu", -1) < 70 and g.get("free", -1) > 1600 and g.get("ram", 100) < 75 and g.get("cpu", 100) < 70 and (os.cpu_count() or 1) >= 8
            if left > 90 and room or self.i.get("two") == "force":
                self.before, self.state, self.t = rate, "try", 0.0
                self.start()
        elif self.state == "try" and not self.t:
            if _read(self.told).get("n", 0) >= 2:
                self.t = now
                return True
        elif self.state == "try" and now - self.t > 25:
            if rate and rate < self.before * 1.1 and self.i.get("two") != "force":  # not faster: only more heat
                self.stop()
                return True
            self.state = "yes"
        return False


def _ears():
    """The Blender that started this hidden one holds the other end of the line. When it closes, this one closes too: a render nobody
    sees and nobody protects must not go on. The finished frames stay, so it can continue later."""
    import threading

    def wait():
        try:
            while os.read(0, 1):
                pass
        except OSError:
            pass
        os._exit(0)
    threading.Thread(target=wait, daemon=True).start()


def _help(s, info):
    """The second renderer: takes the next frame nobody took. Ends when the first one ends."""
    t = {"n": 0, "a": time.time()}

    def wrote(*_a):
        t["n"] += 1
        with open(info["helper"], "w") as f:
            json.dump({"n": t["n"]}, f)
        try:
            if time.time() - os.path.getmtime(info["progress"]) > 900:
                os._exit(0)
        except OSError:
            os._exit(0)
        _cool(info, time.time() - t["a"])
        t["a"] = time.time()
    _setup(s, info)
    bpy.app.handlers.render_write.append(wrote)
    bpy.ops.render.render(animation=True)


def _setup(s, info):
    base = s.render.fps
    fps = _quality(s, info["kind"])
    last = max(1, int(s.frame_end * fps / base))
    s.render.frame_map_old, s.render.frame_map_new = base, fps          # same movement, other frame rate
    s.frame_start, s.frame_end, s.frame_step = 1, last, 1
    s.render.filepath = os.path.join(info["frames"], "f_#####")
    s.render.use_overwrite, s.render.use_placeholder = False, True       # frames that are already there (or taken by the other one) are skipped
    return fps, last


def _worker(job):
    info = _read(job)
    _ears()
    if info.get("helper"):
        return _help(_scene(), info)
    s, kind = _scene(), info["kind"]
    st = {"ok": False, "done": 0, "total": 1, "spf": 0, "left": 0, "step": "Starting", "files": [], "times": {}, "two": False}

    def save(**k):
        st.update(k)
        tmp = info["progress"] + ".new"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f)
        for _ in range(20):
            try:
                os.replace(tmp, info["progress"])
                return
            except PermissionError:              # Windows: the other Blender is reading it right now
                time.sleep(0.05)
    save()
    try:
        if kind == "stills":
            _stills(s, info, save)
        else:
            _video(s, info, save, st)
        save(ok=True, step="Done")
    except Exception as e:
        save(error=f"{type(e).__name__}: {e}"[:300])
        raise


def _one(s, frame, path):
    s.frame_set(int(frame))
    cams = [m for m in s.timeline_markers if m.camera and m.frame <= frame]
    if cams:
        s.camera = max(cams, key=lambda m: m.frame).camera
    s.render.filepath = path
    t = time.time()
    bpy.ops.render.render(write_still=True)
    return time.time() - t


def _stills(s, info, save):
    shots = json.loads(s.get("dv_shots", "[]"))
    if shots:
        at = [1 + (a + (b - a) * 0.6) * s.render.fps for a, b, *_ in shots]
        if len(at) < 5:
            at = sorted(at + [1 + (a + (b - a) * 0.15) * s.render.fps for a, b, *_ in shots])
        if len(at) > 12:
            at = [at[round(i * (len(at) - 1) / 11)] for i in range(12)]
    else:
        at = [s.frame_start + (s.frame_end - s.frame_start) * (i + 0.5) / 8 for i in range(8)]
    _quality(s, "stills")
    files, times = [], []
    for i, f in enumerate(at):
        p = os.path.join(info["frames"], f"still_{i + 1:02d}.jpg")
        times.append(_one(s, min(s.frame_end, f), p))
        files.append(p)
        save(done=i + 1, total=len(at) + 1, step="Rendering test stills", files=list(files), left=round((len(at) - i) * times[-1]))
        _cool(info, times[-1], save)
    out = {}
    for kind in ("preview", "hd30"):                       # really measure one frame of each quality on this computer
        _quality(s, kind)
        tmp, mid = os.path.join(info["frames"], "measure.jpg"), at[len(at) // 2]
        _one(s, mid, tmp)
        out[kind] = round(min(_one(s, mid + 1, tmp), _one(s, mid + 2, tmp)), 3)
        save(done=len(at) + 1, total=len(at) + 1, step="Measuring the speed of this computer", times=out)


def _video(s, info, save, st):
    import collections
    kind = info["kind"]
    fps, last = _setup(s, info)

    def bad():
        ok = {e.name for e in os.scandir(info["frames"]) if e.name.endswith(".jpg") and os.path.getsize(e.path) >= 500}
        return [x for x in (f"f_{i:05d}.jpg" for i in range(1, last + 1)) if x not in ok]
    for f in bad():                                                      # cut off in the middle
        if os.path.exists(os.path.join(info["frames"], f)):
            os.remove(os.path.join(info["frames"], f))
    begin = last - len(bad())
    t = {"n": begin, "own": 0, "a": time.time(), "tick": 0.0, "from": 0.0}
    marks, two = collections.deque(maxlen=90), _Second(info)             # (when, frames that are ready), about one a second

    def wrote(*_a):
        now = time.time()
        t["own"] += 1
        if not t["from"]:                                                # the first frame also loads everything: not counted
            t["from"], begin_ = now, sum(e.name.endswith(".jpg") for e in os.scandir(info["frames"]))
            t["first"] = begin_
            marks.append((now, begin_))
        elif now - t["tick"] > 1:
            t["tick"] = now
            t["n"] = max(t["n"], sum(e.name.endswith(".jpg") for e in os.scandir(info["frames"])) - (1 if two.on() else 0))
            marks.append((now, t["n"]))
            rate = (marks[-1][1] - marks[0][1]) / max(0.001, marks[-1][0] - marks[0][0])
            left = (last - t["n"]) / rate * 1.04 if rate else 0
            if two.look(t["own"], rate, left):
                marks.clear()
                marks.append((now, t["n"]))
            save(done=min(t["n"], last), total=last, spf=round(1 / rate, 2) if rate else 0, left=round(left) if rate else st["left"], step="Rendering frames", two=two.state == "yes" and two.on(), second=two.p.pid if two.on() else 0)
        _cool(info, time.time() - t["a"], save)
        t["a"] = time.time()
    save(done=begin, total=last, step="Rendering frames")
    bpy.app.handlers.render_write.append(wrote)
    why = ""
    try:
        for _ in range(5):
            try:
                bpy.ops.render.render(animation=True)
            except RuntimeError as e:                                    # both wanted the same file at the same moment: go on with the rest
                why = str(e)[:200]
            try:
                if two.on():
                    two.p.wait(timeout=300)                              # it is finishing its last frame
            except Exception:
                pass
            two.stop()
            miss = bad()
            if not miss:
                break
            for f in miss:
                if os.path.exists(os.path.join(info["frames"], f)):
                    os.remove(os.path.join(info["frames"], f))
        else:
            raise RuntimeError(why or "Some frames could not be rendered.")
    finally:
        two.stop()
        bpy.app.handlers.render_write.remove(wrote)
    if t["own"] > 1:
        st["times"] = {kind: round((time.time() - t["from"]) / max(1, last - t["first"]), 3)}
    save(done=last, total=last, left=0, step="Putting the video together", two=False, second=0)
    _join(s, info, fps, last)
    if not os.path.exists(info["out"]) or os.path.getsize(info["out"]) < 1000:
        raise RuntimeError("The video file was not written.")
    shutil.rmtree(info["frames"], ignore_errors=True)


def _phrases(words):
    """2 or 3 words at a time, like short videos."""
    out, cur = [], []
    for w, a, b in words:
        if cur and (len(cur) >= 3 or len(" ".join(x[0] for x in cur)) + len(w) > 17 or a - cur[-1][2] > 0.45 or cur[-1][0][-1:] in ".!?"):
            out.append(cur)
            cur = []
        cur.append((w, a, b))
    if cur:
        out.append(cur)
    return [(" ".join(x[0] for x in c), c[0][1], max(c[-1][2], c[0][1] + 0.25)) for c in out]


def _join(src, info, fps, last):
    words = json.loads(src.get("dv_words", "[]"))
    snd = src.get("dv_voice", "")
    k = float(src.get("dv_render_scale", QUALITY[info["kind"]][0]))
    w, h = int(src.render.resolution_x * k) // 2 * 2, int(src.render.resolution_y * k) // 2 * 2
    s = bpy.data.scenes.new("join")
    s.render.fps, s.render.fps_base = fps, 1.0
    s.render.resolution_x, s.render.resolution_y, s.render.resolution_percentage = w, h, 100
    s.frame_start, s.frame_end = 1, last
    s.view_settings.view_transform = "Standard"
    ed = s.sequence_editor_create()
    strips = ed.strips if hasattr(ed, "strips") else ed.sequences
    d = info["frames"]
    im = strips.new_image("frames", os.path.join(d, "f_00001.jpg"), 1, 1)
    for i in range(2, last + 1):
        im.elements.append(f"f_{i:05d}.jpg")
    im.frame_final_duration = last
    if snd and os.path.exists(snd):
        strips.new_sound("voice", snd, 2, 1)
    font = None
    try:
        font = bpy.data.fonts.load(os.path.join(bpy.utils.system_resource("DATAFILES", path="fonts"), "Inter.woff2"))
    except Exception:
        pass
    if info.get("captions") and words:
        for i, (t, a, b) in enumerate(_phrases(words)):
            f0, f1 = 1 + int(a * fps), max(2 + int(a * fps), 1 + int(b * fps))
            if f0 >= last:
                break
            try:
                x = strips.new_effect("cap", "TEXT", 3, f0, length=f1 - f0)
            except TypeError:
                x = strips.new_effect("cap", "TEXT", 3, f0, frame_end=f1)
            x.text, x.font_size, x.color = t, w * 0.075, (1, 1, 1, 1)
            x.location = (0.5, 0.24)
            if font:
                x.font = font
            for a_, v in (("align_x", "CENTER"), ("anchor_x", "CENTER"), ("alignment_x", "CENTER"), ("anchor_y", "CENTER"), ("align_y", "CENTER"), ("use_bold", True),
                          ("use_outline", True), ("outline_color", (0.02, 0.02, 0.03, 1)), ("outline_width", 0.09), ("use_shadow", True), ("wrap_width", 0.9)):
                try:
                    setattr(x, a_, v)
                except Exception:
                    pass
            x.blend_type = "ALPHA_OVER"
    r = s.render
    if hasattr(r.image_settings, "media_type"):
        r.image_settings.media_type = "VIDEO"
    r.image_settings.file_format = "FFMPEG"
    f = r.ffmpeg
    f.format, f.codec = "MPEG4", "H264"
    f.constant_rate_factor = "HIGH" if info["kind"].startswith("hd") else "MEDIUM"
    f.ffmpeg_preset = "GOOD"
    f.gopsize = fps
    f.audio_codec, f.audio_bitrate, f.audio_channels = "AAC", 192, "STEREO"
    f.audio_mixrate = 48000
    r.use_file_extension = False
    r.use_sequencer, r.use_compositing = True, False
    r.filepath = info["out"]
    try:
        bpy.context.window.scene = s
    except Exception:
        pass
    with bpy.context.temp_override(scene=s):
        bpy.ops.render.render(animation=True, scene="join")


# ---------------------------------------------------------------- asset library (free CC-BY assets)
def install_asset(spec):
    """Download (once, cached), unzip safely, link the character collection into this scene,
    and make a library override so it can be posed. Official Blender files only."""
    import urllib.request
    import zipfile
    from pathlib import Path
    aid = "".join(c for c in str(spec.get("id", "custom")) if c.isalnum() or c in "-_") or "custom"
    name, credit = str(spec.get("name", "Asset")), str(spec.get("credit", ""))
    root = Path.home() / "Videos" / "Devinity" / "Assets" / aid
    root.mkdir(parents=True, exist_ok=True)
    src = str(spec.get("path", "") or "")
    if src:
        pack = Path(src).expanduser()
        if not pack.is_file():
            raise RuntimeError(f"That file is not on this computer: {src}")
    else:
        url = str(spec.get("url", ""))
        host = urllib.request.urlparse(url).hostname or ""
        if not url.startswith("https://") or not (host == "blender.org" or host.endswith(".blender.org")):
            raise RuntimeError("Only official Blender downloads (blender.org) can be installed automatically.")
        pack = root / ("asset.blend" if url.lower().split("?")[0].endswith(".blend") else "asset.zip")
        if pack.is_file() and pack.stat().st_size > 100000:
            print(f"📦 {name}: already downloaded (cached), {pack.stat().st_size // 1048576} MB.")
        else:
            part = pack.with_suffix(pack.suffix + ".part")
            print(f"⬇ Downloading {name} from Blender Studio… keep Blender open.")
            req = urllib.request.Request(url, headers={"User-Agent": "Devinity Studio Link"})
            got, shown = 0, -1
            with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                if total > 1600 * 1048576:
                    raise RuntimeError("That file is too big to install automatically.")
                while True:
                    chunk = r.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if got > 1600 * 1048576:
                        raise RuntimeError("That file is too big to install automatically.")
                    pct = int(got * 100 / total) if total else -1
                    if pct >= 0 and pct // 10 != shown:
                        shown = pct // 10
                        print(f"⬇ {name}: {pct}% ({got // 1048576} MB)")
            part.replace(pack)
            print(f"⬇ {name}: downloaded {got // 1048576} MB, cached in {root}.")
    if pack.suffix.lower() == ".zip":
        out = root / "files"
        blends = sorted(out.rglob("*.blend")) if out.is_dir() else []
        if not blends:
            out.mkdir(exist_ok=True)
            with zipfile.ZipFile(pack) as z:
                for m in z.infolist():
                    target = (out / m.filename).resolve()
                    if not str(target).startswith(str(out.resolve())):
                        raise RuntimeError("That ZIP contains an unsafe path, so it was not opened.")
                    z.extract(m, out)
            blends = sorted(out.rglob("*.blend"))
        if not blends:
            raise RuntimeError("No .blend file inside that ZIP.")
        blend = max(blends, key=lambda p: p.stat().st_size)
    else:
        blend = pack
    want = str(spec.get("collection", "") or "")
    with bpy.data.libraries.load(str(blend), link=True) as (data_from, data_to):
        names = list(data_from.collections)
        pick = [n for n in names if n == want] or [n for n in names if n.upper().startswith("CH")] or names[:1]
        data_to.collections = pick
    if not data_to.collections:
        raise RuntimeError(f"No collection found in {blend.name}.")
    col = data_to.collections[0]
    inst = bpy.data.objects.new(name, None)
    inst.instance_type = "COLLECTION"
    inst.instance_collection = col
    inst["dv_asset"] = aid
    bpy.context.scene.collection.objects.link(inst)
    note = "linked collection instance"
    try:
        for o in bpy.context.view_layer.objects:
            o.select_set(False)
        inst.select_set(True)
        bpy.context.view_layer.objects.active = inst
        over = inst.override_create()
        if over:
            note = "library override (ready to pose/animate)"
    except Exception as e:  # noqa: BLE001
        note = f"linked collection instance (override not made: {str(e)[:80]})"
    if credit:
        bpy.context.scene[f"dv_credit_{aid}"] = credit
    root = _assets().get(aid, inst)
    root["dv_asset"] = aid
    if aid not in _ASSET_IDS:
        _simplify_viewport(bpy.context.scene)
        where = "shown in the centre at (0,-2.5,0)"
        root.location = (0, -2.5, 0)
    elif aid == "spring" or "spring" not in _assets():
        show_asset(aid)                                         # centre stage, viewport simplified
        where = "shown in the centre at (0,-2.5,0)"
    else:
        show_asset("spring")                                    # Spring scene: Rain/Snow installed but hidden
        where = "installed but hidden (Spring is the shown rig; dv.show_asset('" + aid + "') swaps)"
    print(f"✅ {name} installed: {col.name} from {blend.name}, {note}, {where}.")
    if credit:
        print(f"Credit to include in your video: {credit} ({spec.get('license', 'CC-BY')})")
    print("Save your file, then reload it once so the rig scripts and materials settle.")


if __name__ == "__main__" and "--" in sys.argv:
    _args = sys.argv[sys.argv.index("--") + 1:]
    if len(_args) > 1:                                   # tests only: a Blender that is a Python package
        bpy.ops.wm.open_mainfile(filepath=_args[1])
    _worker(_args[0])
