"""Real 2D flat-cartoon puppet animation (CPU-only, Pillow + ffmpeg).

This is REAL character animation, not Ken Burns on stills: characters are
built from flat vector parts drawn with Pillow in the house style — white
circular faces, thick black outlines, flat solid colors, thin black line
limbs — as separate RGBA layers (head, torso, upper/forearms, hands,
thighs, shins, feet, props). Each layer pivots around its joint, so a
small motion language (walk, wave, point, jump, nod, ...) can pose the
puppet frame by frame. Puppets are composited OVER the still scene plates
(Pollinations.ai / HF / Pillow fallback) in the foreground center safe
zone, and the beat's camera_motion (zoom/pan/shake/float) is applied on
top of the puppet motion.

Why not Manim? Manim is a heavyweight animation framework (LaTeX, Cairo,
large dependency tree, slow scene builds) that is fragile on CPU-only
GitHub Actions runners and would dominate the daily run's install time.
This module is ~600 lines of Pillow + a single ffmpeg pipe: no new
dependencies, deterministic, and fast enough for a daily cron.

Why not MoviePy for the puppet path? MoviePy is installed in CI but NOT
required here: frames are rendered with Pillow and streamed as raw RGB
straight into ffmpeg, which keeps the puppet path working even where
MoviePy is missing (e.g. a bare local checkout).

Layout (design coordinates, 1080x1920; everything is drawn at
RENDER_SCALE = 1.12 for camera headroom, then cropped/resized back):
  - ground line (feet): y = 1820, character ~890px tall
  - head: white circle r=130, face center y ~1060 (above the caption band)
  - torso: 300x330 rounded rect, neck y = 1160, hips y = 1490
  - limbs: upper arm / forearm+hand (165 + 150), thigh / shin+foot (165 + 165)

Expressions are graphic swaps (eyes / brows / mouth variants), never
lip-sync: the narrator voice is separate, and faces change on beat
boundaries or choreography cues.

Public API:
  - RIGS / get_rig(name)             built-in character rigs
  - EXPRESSIONS                       named face presets
  - MOTIONS / pick_motion_for_beat()  motion language + beat mapping
  - render_frame(bg, rig, pose, ...) one composited 1080x1920 frame
  - render_beat_frames(beat, bg, ...) frames for one beat (PIL or PNG)
  - render_beat_clip(beat, bg, out)  one beat encoded to mp4 via ffmpeg
  - render_choreography(...)          multi-motion sequence inside a beat
"""

import math
import os
import subprocess
import sys

from PIL import Image, ImageDraw

WIDTH = 1080
HEIGHT = 1920
FPS = 30
RENDER_SCALE = 1.12
RW = int(round(WIDTH * RENDER_SCALE))    # 1210
RH = int(round(HEIGHT * RENDER_SCALE))   # 2150

OUTLINE = (20, 20, 30)          # near-black outline color
OUTLINE_W = 10                  # outline width at design scale

# Character geometry (design coordinates, 1080x1920).
GROUND_Y = 1820
HEAD_R = 130
TORSO_W, TORSO_H = 300, 330
UPPER_ARM, FOREARM = 165, 150
THIGH, SHIN = 165, 165
NECK_Y = GROUND_Y - THIGH - SHIN - TORSO_H   # 1160
HIP_Y = GROUND_Y - THIGH - SHIN              # 1490
SHOULDER_DX, SHOULDER_DY = 135, 55
HIP_DX = 70


def S(v):
    """Design coordinate -> render coordinate."""
    return int(round(v * RENDER_SCALE))


def _rot_vec(length, angle_deg):
    """Endpoint offset of a limb of `length` pointing down from its joint,
    rotated by `angle_deg` (positive = toward screen-right). Matches
    PIL Image.rotate(+angle) on a downward-drawn layer (verified)."""
    rad = math.radians(angle_deg)
    return (length * math.sin(rad), length * math.cos(rad))


def _smoothstep(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------------------
# Character rigs
# ---------------------------------------------------------------------------

class CharacterRig:
    """A puppet's look. Add a new character by adding one entry to RIGS."""

    def __init__(self, name, shirt, pants, hair, hair_style="spiky",
                 shoes="#FF5D8F", glasses=False, detail="stripe",
                 skin="#FFFFFF", scale=1.0):
        self.name = name
        self.shirt = shirt
        self.pants = pants
        self.hair = hair
        self.hair_style = hair_style   # "spiky" | "short" | "bun"
        self.shoes = shoes
        self.glasses = glasses
        self.detail = detail           # "stripe" | "coat" | "bowtie"
        self.skin = skin               # white circular face per house style
        self.scale = scale


RIGS = {
    "host": CharacterRig(
        "host", shirt="#3EC1D3", pants="#2E294E", hair="#1A1A2E",
        hair_style="spiky", shoes="#FF5D8F", detail="stripe"),
    "scientist": CharacterRig(
        "scientist", shirt="#FFFFFF", pants="#2D3436", hair="#8D8D8D",
        hair_style="short", shoes="#0984E3", glasses=True, detail="coat"),
    "expert": CharacterRig(
        "expert", shirt="#FFD23F", pants="#0984E3", hair="#6B4226",
        hair_style="bun", shoes="#2E294E", glasses=True, detail="bowtie"),
}


def get_rig(name):
    """Return a rig by name, falling back to 'host'."""
    if isinstance(name, CharacterRig):
        return name
    return RIGS.get((name or "host").lower(), RIGS["host"])


# ---------------------------------------------------------------------------
# Expressions (graphic swaps — eyes / brows / mouth variants)
# ---------------------------------------------------------------------------

EXPRESSIONS = {
    "neutral":   {"eyes": "normal",    "brows": "neutral", "mouth": "smile"},
    "happy":     {"eyes": "happy",     "brows": "raised",  "mouth": "grin"},
    "surprised": {"eyes": "surprised", "brows": "raised",  "mouth": "open"},
    "excited":   {"eyes": "happy",     "brows": "raised",  "mouth": "open"},
    "thinking":  {"eyes": "side",      "brows": "worried", "mouth": "flat"},
    "worried":   {"eyes": "normal",    "brows": "worried", "mouth": "frown"},
    "wink":      {"eyes": "wink",      "brows": "raised",  "mouth": "smile"},
}

EYE_VARIANTS = ["normal", "happy", "surprised", "wink", "side", "closed"]
BROW_VARIANTS = ["neutral", "raised", "worried", "angry"]
MOUTH_VARIANTS = ["smile", "grin", "open", "flat", "frown"]


# ---------------------------------------------------------------------------
# Part layers (cached per rig / expression — drawn once, rotated per frame)
# ---------------------------------------------------------------------------

_LAYER_CACHE = {}


def _new_layer(w, h):
    img = Image.new("RGBA", (S(w), S(h)), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def _draw_eyes(draw, hx, hy, variant, rig):
    """Eyes centered on (hx, hy) in design coords. hx/hy are head-center."""
    ow = max(2, S(OUTLINE_W) // 2)
    for side in (-1, 1):
        ex = hx + side * S(48)
        ey = hy - S(10)
        if variant == "normal":
            draw.ellipse([ex - S(14), ey - S(20), ex + S(14), ey + S(20)],
                         fill=OUTLINE)
        elif variant == "happy":  # closed happy arcs (cap shape)
            draw.arc([ex - S(16), ey - S(22), ex + S(16), ey + S(14)],
                     180, 360, fill=OUTLINE, width=S(8))
        elif variant == "surprised":  # big round eyes
            draw.ellipse([ex - S(26), ey - S(28), ex + S(26), ey + S(28)],
                         fill=(255, 255, 255, 255), outline=OUTLINE, width=ow)
            draw.ellipse([ex - S(11), ey - S(12), ex + S(11), ey + S(12)],
                         fill=OUTLINE)
        elif variant == "wink":
            if side < 0:
                draw.ellipse([ex - S(14), ey - S(20), ex + S(14), ey + S(20)],
                             fill=OUTLINE)
            else:
                draw.arc([ex - S(16), ey - S(22), ex + S(16), ey + S(14)],
                         180, 360, fill=OUTLINE, width=S(8))
        elif variant == "side":  # glancing sideways
            draw.ellipse([ex - S(22), ey - S(24), ex + S(22), ey + S(24)],
                         fill=(255, 255, 255, 255), outline=OUTLINE, width=ow)
            draw.ellipse([ex + S(2), ey - S(12), ex + S(20), ey + S(12)],
                         fill=OUTLINE)
        elif variant == "closed":  # content closed eyes (cup shape)
            draw.arc([ex - S(16), ey - S(14), ex + S(16), ey + S(22)],
                     0, 180, fill=OUTLINE, width=S(8))


def _draw_brows(draw, hx, hy, variant):
    ow = S(8)
    for side in (-1, 1):
        ex = hx + side * S(48)
        by = hy - S(72)
        if variant == "neutral":
            draw.line([ex - S(22), by, ex + S(22), by], fill=OUTLINE, width=ow)
        elif variant == "raised":
            draw.arc([ex - S(24), by - S(14), ex + S(24), by + S(16)],
                     180, 360, fill=OUTLINE, width=ow)
        elif variant == "worried":  # inner ends up
            draw.line([ex - side * S(22), by + S(4), ex + side * S(20), by - S(12)],
                      fill=OUTLINE, width=ow)
        elif variant == "angry":  # inner ends down
            draw.line([ex - side * S(22), by - S(12), ex + side * S(20), by + S(4)],
                      fill=OUTLINE, width=ow)


def _draw_mouth(draw, hx, hy, variant):
    my = hy + S(55)
    ow = S(8)
    if variant == "smile":
        draw.arc([hx - S(45), my - S(20), hx + S(45), my + S(20)],
                 0, 180, fill=OUTLINE, width=ow)
    elif variant == "grin":  # open smile, white fill
        draw.pieslice([hx - S(50), my - S(25), hx + S(50), my + S(25)],
                      0, 180, fill=(255, 255, 255, 255),
                      outline=OUTLINE, width=ow)
    elif variant == "open":  # surprised "o"
        draw.ellipse([hx - S(22), my - S(22), hx + S(22), my + S(22)],
                     fill=OUTLINE)
    elif variant == "flat":
        draw.line([hx - S(35), my, hx + S(35), my], fill=OUTLINE, width=ow)
    elif variant == "frown":
        draw.arc([hx - S(45), my - S(20), hx + S(45), my + S(20)],
                 180, 360, fill=OUTLINE, width=ow)


def _draw_hair(draw, hx, hy, rig):
    """Hair on top of the head circle (head center hx, hy)."""
    r = S(HEAD_R)
    if rig.hair_style == "spiky":
        # Triangular spikes around the top arc of the head.
        for ang in (205, 235, 265, 295, 325):
            rad = math.radians(ang)
            bx, by = hx + r * math.cos(rad), hy + r * math.sin(rad)
            tipx, tipy = hx + (r + S(38)) * math.cos(rad), hy + (r + S(38)) * math.sin(rad)
            rad2 = math.radians(ang + 16)
            bx2, by2 = hx + r * math.cos(rad2), hy + r * math.sin(rad2)
            draw.polygon([(bx, by), (tipx, tipy), (bx2, by2)],
                         fill=rig.hair, outline=OUTLINE)
    elif rig.hair_style == "short":  # bowl-cut cap over the top half
        draw.pieslice([hx - r, hy - r, hx + r, hy + r], 180, 360,
                      fill=rig.hair)
    elif rig.hair_style == "bun":
        draw.pieslice([hx - r, hy - r, hx + r, hy + r], 180, 360,
                      fill=rig.hair)
        draw.ellipse([hx - S(28), hy - r - S(42), hx + S(28), hy - r + S(14)],
                     fill=rig.hair, outline=OUTLINE, width=max(2, S(OUTLINE_W) // 2))


def draw_head_layer(rig, expression="neutral"):
    """Head+face layer. Pivot (neck joint) at layer center-bottom area.

    Canvas 360x420 design units; pivot at (180, 300); head center
    (180, 190), radius 130. Cached per (rig, expression).
    """
    key = ("head", rig.name, expression)
    if key in _LAYER_CACHE:
        return _LAYER_CACHE[key]
    expr = EXPRESSIONS.get(expression, EXPRESSIONS["neutral"])
    img, draw = _new_layer(360, 420)
    hx, hy = S(180), S(190)
    r = S(HEAD_R)
    ow = max(2, S(OUTLINE_W))
    # Ears.
    for side in (-1, 1):
        draw.ellipse([hx + side * r - S(18), hy - S(18),
                      hx + side * r + S(18), hy + S(18)],
                     fill=rig.skin, outline=OUTLINE, width=ow // 2)
    # White circular face.
    draw.ellipse([hx - r, hy - r, hx + r, hy + r],
                 fill=rig.skin, outline=OUTLINE, width=ow)
    _draw_hair(draw, hx, hy, rig)
    # Re-draw the head outline so hair never eats it.
    draw.ellipse([hx - r, hy - r, hx + r, hy + r], outline=OUTLINE, width=ow)
    _draw_brows(draw, hx, hy, expr["brows"])
    _draw_eyes(draw, hx, hy, expr["eyes"], rig)
    _draw_mouth(draw, hx, hy, expr["mouth"])
    if rig.glasses:
        for side in (-1, 1):
            ex = hx + side * S(48)
            ey = hy - S(10)
            draw.ellipse([ex - S(36), ey - S(34), ex + S(36), ey + S(34)],
                         outline=OUTLINE, width=max(2, S(6)))
        draw.line([hx - S(12), hy - S(10), hx + S(12), hy - S(10)],
                  fill=OUTLINE, width=max(2, S(6)))
    _LAYER_CACHE[key] = (img, (180, 300))
    return _LAYER_CACHE[key]


def draw_torso_layer(rig):
    """Torso layer. Pivot (neck joint) at (220, 60) of a 440x420 canvas."""
    key = ("torso", rig.name)
    if key in _LAYER_CACHE:
        return _LAYER_CACHE[key]
    img, draw = _new_layer(440, 420)
    ow = max(2, S(OUTLINE_W))
    x0, y0, x1, y1 = S(70), S(60), S(370), S(390)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=S(55),
                           fill=rig.shirt, outline=OUTLINE, width=ow)
    # Neck opening.
    draw.ellipse([S(195), S(48), S(245), S(92)], fill=rig.skin,
                 outline=OUTLINE, width=ow // 2)
    if rig.detail == "stripe":
        draw.rectangle([x0, S(210), x1, S(258)], fill="#FFD23F")
        draw.line([x0, S(210), x1, S(210)], fill=OUTLINE, width=ow // 2)
        draw.line([x0, S(258), x1, S(258)], fill=OUTLINE, width=ow // 2)
    elif rig.detail == "coat":  # lab coat: center line + pocket
        draw.line([S(220), S(95), S(220), y1], fill=OUTLINE, width=ow // 2)
        draw.rectangle([S(255), S(240), S(330), S(300)], fill="#FFFFFF",
                       outline=OUTLINE, width=ow // 2)
    elif rig.detail == "bowtie":
        cx = S(220)
        cy = S(120)
        draw.polygon([(cx, cy), (cx - S(42), cy - S(22)), (cx - S(42), cy + S(22))],
                     fill="#FF5D8F", outline=OUTLINE)
        draw.polygon([(cx, cy), (cx + S(42), cy - S(22)), (cx + S(42), cy + S(22))],
                     fill="#FF5D8F", outline=OUTLINE)
        draw.ellipse([cx - S(12), cy - S(12), cx + S(12), cy + S(12)],
                     fill="#FF5D8F", outline=OUTLINE, width=ow // 2)
    _LAYER_CACHE[key] = (img, (220, 60))
    return _LAYER_CACHE[key]


def _capsule(draw, x, y_top, y_bottom, half_w, fill):
    ow = max(2, S(OUTLINE_W))
    draw.rounded_rectangle([x - half_w, y_top, x + half_w, y_bottom],
                           radius=half_w, fill=fill, outline=OUTLINE, width=ow)


def draw_upper_arm_layer(rig):
    """Pivot (shoulder) at (110, 60) of a 220x420 canvas; limb points down."""
    key = ("upper_arm", rig.name)
    if key in _LAYER_CACHE:
        return _LAYER_CACHE[key]
    img, draw = _new_layer(220, 420)
    _capsule(draw, S(110), S(60), S(225), S(28), rig.shirt)
    _LAYER_CACHE[key] = (img, (110, 60))
    return _LAYER_CACHE[key]


def draw_forearm_layer(rig):
    """Pivot (elbow) at (110, 50) of a 220x400 canvas; ends in a flat hand."""
    key = ("forearm", rig.name)
    if key in _LAYER_CACHE:
        return _LAYER_CACHE[key]
    img, draw = _new_layer(220, 400)
    ow = max(2, S(OUTLINE_W))
    _capsule(draw, S(110), S(50), S(200), S(26), rig.skin)
    draw.ellipse([S(80), S(190), S(140), S(250)], fill=rig.skin,
                 outline=OUTLINE, width=ow)
    _LAYER_CACHE[key] = (img, (110, 50))
    return _LAYER_CACHE[key]


def draw_thigh_layer(rig):
    """Pivot (hip) at (110, 50) of a 220x420 canvas; limb points down."""
    key = ("thigh", rig.name)
    if key in _LAYER_CACHE:
        return _LAYER_CACHE[key]
    img, draw = _new_layer(220, 420)
    _capsule(draw, S(110), S(50), S(215), S(30), rig.pants)
    _LAYER_CACHE[key] = (img, (110, 50))
    return _LAYER_CACHE[key]


def draw_shin_layer(rig, side="right"):
    """Pivot (knee) at (130, 50) of a 260x420 canvas; ends in a flat foot
    pointing outward (screen-right for the right leg, left for the left)."""
    key = ("shin", rig.name, side)
    if key in _LAYER_CACHE:
        return _LAYER_CACHE[key]
    img, draw = _new_layer(260, 420)
    ow = max(2, S(OUTLINE_W))
    _capsule(draw, S(130), S(50), S(215), S(26), rig.pants)
    direction = 1 if side == "right" else -1
    fx0 = S(130) - S(12) if direction > 0 else S(130) - S(70)
    fx1 = S(130) + S(70) if direction > 0 else S(130) + S(12)
    draw.rounded_rectangle([fx0, S(205), fx1, S(245)], radius=S(18),
                           fill=rig.shoes, outline=OUTLINE, width=ow)
    _LAYER_CACHE[key] = (img, (130, 50))
    return _LAYER_CACHE[key]


# ---------------------------------------------------------------------------
# Props (small layers held in the front hand)
# ---------------------------------------------------------------------------

def draw_prop_layer(prop):
    """Prop layer; pivot is the grip point. Cached per prop name."""
    key = ("prop", prop)
    if key in _LAYER_CACHE:
        return _LAYER_CACHE[key]
    ow = max(2, S(OUTLINE_W) // 2)
    if prop == "pointer":
        img, draw = _new_layer(60, 320)
        draw.line([S(30), S(310), S(30), S(20)], fill="#8D5A2B", width=S(12))
        draw.ellipse([S(18), S(8), S(42), S(32)], fill="#FF5D8F",
                     outline=OUTLINE, width=ow)
        pivot = (30, 280)
    elif prop == "magnifier":
        img, draw = _new_layer(220, 300)
        draw.ellipse([S(30), S(20), S(190), S(180)], fill=(255, 255, 255, 120),
                     outline=OUTLINE, width=max(2, S(OUTLINE_W)))
        draw.line([S(150), S(165), S(195), S(275)], fill="#2E294E", width=S(16))
        pivot = (170, 230)
    elif prop == "book":
        img, draw = _new_layer(220, 180)
        draw.rounded_rectangle([S(20), S(30), S(200), S(160)], radius=S(12),
                               fill="#FFD23F", outline=OUTLINE, width=ow)
        draw.line([S(110), S(30), S(110), S(160)], fill=OUTLINE, width=ow)
        draw.line([S(40), S(70), S(95), S(70)], fill=OUTLINE, width=max(2, S(4)))
        draw.line([S(40), S(100), S(95), S(100)], fill=OUTLINE, width=max(2, S(4)))
        pivot = (110, 150)
    else:  # unknown prop -> nothing
        img, draw = _new_layer(10, 10)
        pivot = (5, 5)
    _LAYER_CACHE[key] = (img, pivot)
    return _LAYER_CACHE[key]


PROPS = ["pointer", "magnifier", "book"]


# ---------------------------------------------------------------------------
# Poses and the motion language
# ---------------------------------------------------------------------------

def base_pose(x=WIDTH // 2, ground_y=GROUND_Y, expression="neutral"):
    """A neutral standing pose. All angles in degrees; 0 = limb straight
    down, positive = swung toward screen-right."""
    return {
        "x": x, "ground_y": ground_y, "bob": 0.0, "lean": 0.0,
        "head_tilt": 0.0,
        "shoulder_l": 0.0, "elbow_l": 8.0,
        "shoulder_r": 0.0, "elbow_r": 8.0,
        "hip_l": 0.0, "knee_l": 0.0,
        "hip_r": 0.0, "knee_r": 0.0,
        "expression": expression, "scale": 1.0, "prop": None,
    }


def _idle(t, dur, pose):
    sec = t * dur
    pose["bob"] = -5 * math.sin(2 * math.pi * 0.9 * sec)
    pose["head_tilt"] = 3 * math.sin(2 * math.pi * 0.45 * sec)
    pose["shoulder_l"] = 4 * math.sin(2 * math.pi * 0.9 * sec)
    pose["shoulder_r"] = -4 * math.sin(2 * math.pi * 0.9 * sec)
    return pose


def _walk(t, dur, pose):
    sec = t * dur
    ph = 2 * math.pi * 2.4 * sec
    pose["hip_l"] = 28 * math.sin(ph)
    pose["hip_r"] = -28 * math.sin(ph)
    pose["knee_l"] = 35 * max(0.0, -math.sin(ph))
    pose["knee_r"] = 35 * max(0.0, math.sin(ph))
    pose["shoulder_l"] = -18 * math.sin(ph)
    pose["shoulder_r"] = 18 * math.sin(ph)
    pose["elbow_l"] = pose["elbow_r"] = 12.0
    pose["bob"] = -8 * abs(math.cos(ph))
    pose["lean"] = 4.0
    pose["expression"] = "happy"
    return pose


def _run(t, dur, pose):
    sec = t * dur
    ph = 2 * math.pi * 3.6 * sec
    pose["hip_l"] = 38 * math.sin(ph)
    pose["hip_r"] = -38 * math.sin(ph)
    pose["knee_l"] = 50 * max(0.0, -math.sin(ph))
    pose["knee_r"] = 50 * max(0.0, math.sin(ph))
    pose["shoulder_l"] = -35 * math.sin(ph)
    pose["shoulder_r"] = 35 * math.sin(ph)
    pose["elbow_l"] = pose["elbow_r"] = 25.0
    pose["bob"] = -12 * abs(math.cos(ph))
    pose["lean"] = 10.0
    pose["expression"] = "excited"
    return pose


def _wave(t, dur, pose):
    sec = t * dur
    pose["shoulder_r"] = 150.0
    pose["elbow_r"] = -20 + 25 * math.sin(2 * math.pi * 3.0 * sec)
    pose["shoulder_l"] = 8.0
    pose["head_tilt"] = 8.0
    pose["bob"] = -4 * math.sin(2 * math.pi * 1.2 * sec)
    pose["expression"] = "happy"
    return pose


def _point(t, dur, pose):
    pose["shoulder_r"] = 90.0   # arm horizontal, pointing screen-right
    pose["elbow_r"] = -5.0
    pose["shoulder_l"] = -20.0  # other hand on hip
    pose["elbow_l"] = 80.0
    pose["head_tilt"] = 6.0
    pose["expression"] = "excited"
    return pose


def _nod(t, dur, pose):
    sec = t * dur
    pose["head_tilt"] = -10 + 12 * math.sin(2 * math.pi * 2.2 * sec)
    pose["expression"] = "happy"
    return pose


def _shake(t, dur, pose):
    sec = t * dur
    pose["head_tilt"] = 12 * math.sin(2 * math.pi * 2.5 * sec)
    pose["expression"] = "worried"
    return pose


def _jump(t, dur, pose):
    pose["bob"] = -130 * 4 * t * (1 - t)   # one big parabola over the beat
    pose["shoulder_l"] = pose["shoulder_r"] = 150.0
    pose["elbow_l"] = pose["elbow_r"] = -20.0
    pose["knee_l"] = pose["knee_r"] = 35.0
    pose["expression"] = "surprised"
    return pose


def _bounce(t, dur, pose):
    pose["bob"] = -45 * abs(math.sin(3 * math.pi * t))
    pose["shoulder_l"] = pose["shoulder_r"] = 120.0
    pose["elbow_l"] = pose["elbow_r"] = -15.0
    pose["expression"] = "happy"
    return pose


def _arm_raise(t, dur, pose):
    pose["shoulder_l"] = pose["shoulder_r"] = -160.0
    pose["elbow_l"] = pose["elbow_r"] = -10.0
    pose["bob"] = -6 * math.sin(2 * math.pi * 1.0 * t * dur)
    pose["expression"] = "excited"
    return pose


def _slide(t, dur, pose):
    # Horizontal glide; x is driven by the choreography's x_from/x_to.
    pose["hip_l"] = 8.0
    pose["hip_r"] = -8.0
    pose["knee_l"] = pose["knee_r"] = 15.0
    pose["shoulder_l"] = -15.0
    pose["shoulder_r"] = 15.0
    pose["lean"] = 6.0
    return pose


def _look(t, dur, pose):
    pose["head_tilt"] = 12.0
    pose["lean"] = 4.0
    pose["expression"] = "thinking"
    return pose


# motion name -> function(phase t in [0,1], duration sec, pose) -> pose
MOTIONS = {
    "idle": _idle, "walk": _walk, "run": _run, "wave": _wave,
    "point": _point, "nod": _nod, "shake": _shake, "jump": _jump,
    "bounce": _bounce, "arm_raise": _arm_raise, "slide": _slide,
    "look": _look,
}

# Motion defaults: (expression) — overridden by choreography / beat key.
MOTION_EXPRESSIONS = {
    "idle": "neutral", "walk": "happy", "run": "excited", "wave": "happy",
    "point": "excited", "nod": "happy", "shake": "worried", "jump": "surprised",
    "bounce": "happy", "arm_raise": "excited", "slide": "neutral",
    "look": "thinking",
}

# Action words in narration / image_prompt -> motion (first match wins).
MOTION_KEYWORDS = [
    (("run", "running", "dash", "rush", "sprint"), "run"),
    (("walk", "walking", "stroll", "march", "step"), "walk"),
    (("wave", "waving", "hello", "hi there"), "wave"),
    (("point", "pointing"), "point"),
    (("jump", "jumping", "leap", "hop"), "jump"),
    (("bounce", "bouncing"), "bounce"),
    (("nod", "nodding", "agree"), "nod"),
    (("shake", "shaking head", "no way", "refuse"), "shake"),
    (("slide", "sliding", "glide", "float across"), "slide"),
    (("raise", "raising", "cheer", "celebrat", "hands up"), "arm_raise"),
    (("look", "looking", "glance", "notice", "noticing", "spot"), "look"),
]


def pick_motion_for_beat(beat):
    """Map a script beat to (motion, expression).

    Explicit beat["motion"] wins; otherwise scan narration + image_prompt
    for action words; default is idle with a head tilt.
    Returns (motion_name, expression_name).
    """
    if isinstance(beat, dict) and beat.get("motion") in MOTIONS:
        motion = beat["motion"]
        return motion, beat.get("expression") or MOTION_EXPRESSIONS[motion]
    text = ""
    if isinstance(beat, dict):
        text = ((beat.get("narration") or "") + " " +
                (beat.get("image_prompt") or "")).lower()
    for words, motion in MOTION_KEYWORDS:
        if any(w in text for w in words):
            return motion, MOTION_EXPRESSIONS[motion]
    return "idle", "neutral"


def pose_for_motion(motion, t, duration, x=None, expression=None):
    """Build a pose for `motion` at phase t in [0,1] of a segment of
    `duration` seconds. `x` overrides the character's center x."""
    fn = MOTIONS.get(motion, _idle)
    pose = base_pose()
    if x is not None:
        pose["x"] = x
    pose = fn(max(0.0, min(1.0, t)), duration, pose)
    if expression:
        pose["expression"] = expression
    elif motion in MOTION_EXPRESSIONS:
        # Motion functions already set their expression; keep it unless
        # the caller passed one explicitly.
        pass
    return pose


# ---------------------------------------------------------------------------
# Frame composition
# ---------------------------------------------------------------------------

def _place(frame, layer, pivot, joint, angle_deg, cache_key=None):
    """Rotate `layer` around `pivot` (design coords, layer space) and paste
    it onto `frame` so the pivot lands on `joint` (design coords).

    Rotations use BILINEAR resampling (flat cartoon art does not need
    BICUBIC) and are cached in 2-degree buckets — joint angles repeat
    every motion cycle, so after the first cycle a beat's poses are
    nearly free.
    """
    if angle_deg:
        if cache_key is not None:
            layer = _rotate_cached(cache_key, layer, angle_deg, pivot)
        else:
            layer = layer.rotate(angle_deg, resample=Image.BILINEAR,
                                 center=(S(pivot[0]), S(pivot[1])))
    frame.alpha_composite(
        layer, (S(joint[0]) - S(pivot[0]), S(joint[1]) - S(pivot[1])))


_ROTATE_CACHE = {}


def _rotate_cached(cache_key, layer, angle_deg, pivot):
    """Rotate `layer` by `angle_deg` (quantized to 2 degrees) around
    `pivot`, memoised per (cache_key, angle bucket)."""
    bucket = round(angle_deg / 2.0)
    key = (cache_key, bucket)
    hit = _ROTATE_CACHE.get(key)
    if hit is not None:
        return hit
    if len(_ROTATE_CACHE) > 512:  # bound memory; a beat re-warms quickly
        _ROTATE_CACHE.clear()
    rotated = layer.rotate(bucket * 2.0, resample=Image.BILINEAR,
                           center=(S(pivot[0]), S(pivot[1])))
    _ROTATE_CACHE[key] = rotated
    return rotated


def compose_character(frame, rig, pose):
    """Draw the posed puppet onto `frame` (an RGBA image at render size).
    `frame` is modified in place. Returns the frame."""
    rig = get_rig(rig)
    ground = pose["ground_y"] + pose["bob"]
    cx = pose["x"]
    neck = (cx, ground - THIGH - SHIN - TORSO_H)
    hip_y = ground - THIGH - SHIN
    shoulder_l = (cx - SHOULDER_DX, neck[1] + SHOULDER_DY)
    shoulder_r = (cx + SHOULDER_DX, neck[1] + SHOULDER_DY)
    hip_l = (cx - HIP_DX, hip_y)
    hip_r = (cx + HIP_DX, hip_y)

    # Soft ground shadow (characters may cast ground shadows).
    shadow = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.ellipse([S(cx - 190), S(ground - 8), S(cx + 190), S(ground + 34)],
               fill=(20, 20, 30, 70))
    frame.alpha_composite(shadow)

    # Forward kinematics for chained limbs.
    def joint_end(joint, length, angle):
        dx, dy = _rot_vec(length, angle)
        return (joint[0] + dx, joint[1] + dy)

    elbow_l = joint_end(shoulder_l, UPPER_ARM, pose["shoulder_l"])
    elbow_r = joint_end(shoulder_r, UPPER_ARM, pose["shoulder_r"])
    knee_l = joint_end(hip_l, THIGH, pose["hip_l"])
    knee_r = joint_end(hip_r, THIGH, pose["hip_r"])

    # Painter's order: back arm, back leg, torso, front leg, head,
    # front arm, prop.
    layer, pivot = draw_upper_arm_layer(rig)
    _place(frame, layer, pivot, shoulder_l, pose["shoulder_l"],
           cache_key=("upper_arm", rig.name))
    layer, pivot = draw_thigh_layer(rig)
    _place(frame, layer, pivot, hip_l, pose["hip_l"],
           cache_key=("thigh", rig.name))
    layer, pivot = draw_torso_layer(rig)
    _place(frame, layer, pivot, neck, pose["lean"],
           cache_key=("torso", rig.name))
    layer, pivot = draw_shin_layer(rig, "right")
    _place(frame, layer, pivot, knee_r, pose["hip_r"] + pose["knee_r"],
           cache_key=("shin", rig.name, "right"))
    layer, pivot = draw_shin_layer(rig, "left")
    _place(frame, layer, pivot, knee_l, pose["hip_l"] + pose["knee_l"],
           cache_key=("shin", rig.name, "left"))
    layer, pivot = draw_head_layer(rig, pose["expression"])
    _place(frame, layer, pivot, neck, pose["head_tilt"],
           cache_key=("head", rig.name, pose["expression"]))
    layer, pivot = draw_forearm_layer(rig)
    _place(frame, layer, pivot, elbow_l,
           pose["shoulder_l"] + pose["elbow_l"],
           cache_key=("forearm", rig.name))
    layer, pivot = draw_forearm_layer(rig)
    _place(frame, layer, pivot, elbow_r,
           pose["shoulder_r"] + pose["elbow_r"],
           cache_key=("forearm", rig.name))
    if pose.get("prop"):
        hand = joint_end(elbow_r, FOREARM,
                         pose["shoulder_r"] + pose["elbow_r"])
        layer, pivot = draw_prop_layer(pose["prop"])
        _place(frame, layer, pivot, hand,
               pose["shoulder_r"] + pose["elbow_r"],
               cache_key=("prop", pose["prop"]))
    return frame


# ---------------------------------------------------------------------------
# Camera motion (applied on top of puppet motion, in render coordinates)
# ---------------------------------------------------------------------------

def camera_window(motion, t, duration):
    """Crop window (x0, y0, x1, y1) in render coords for camera `motion`
    at phase t in [0,1]. Mirrors cartoon_animator.build_zoompan_expr."""
    if motion == "zoom_in":
        s = 1.0 + 0.10 * t
        ox = oy = 0.0
    elif motion == "zoom_out":
        s = 1.10 - 0.10 * t
        ox = oy = 0.0
    elif motion == "pan_left":
        s = 1.06
        ox = (RW - RW / s) * t
        oy = 0.0
    elif motion == "pan_right":
        s = 1.06
        ox = (RW - RW / s) * (1 - t)
        oy = 0.0
    elif motion == "shake_impact":
        s = 1.08
        ox = S(12) * math.sin(2 * math.pi * 1.5 * t * duration)
        oy = S(8) * math.cos(2 * math.pi * 1.8 * t * duration)
    else:  # float_bob (default)
        s = 1.05
        ox = 0.0
        oy = S(15) * math.sin(2 * math.pi * 0.4 * t * duration)
    win_w, win_h = RW / s, RH / s
    x0 = (RW - win_w) / 2 + ox
    y0 = (RH - win_h) / 2 + oy
    x0 = max(0.0, min(RW - win_w, x0))
    y0 = max(0.0, min(RH - win_h, y0))
    return (int(x0), int(y0), int(x0 + win_w), int(y0 + win_h))


def apply_camera(frame, motion, t, duration):
    """Crop + resize a render-size frame to the final 1080x1920 output."""
    box = camera_window(motion, t, duration)
    return frame.crop(box).resize((WIDTH, HEIGHT), Image.BICUBIC)


# ---------------------------------------------------------------------------
# Beat rendering
# ---------------------------------------------------------------------------

def build_choreography(beat, rig_name="host"):
    """One-segment choreography for a beat: motion from the beat's action
    words, idle otherwise. A segment is a dict with motion, start/end
    fractions, optional expression, x_from/x_to, rig, prop."""
    motion, expression = pick_motion_for_beat(beat)
    seg = {"motion": motion, "start": 0.0, "end": 1.0,
           "expression": expression, "rig": rig_name}
    if motion in ("walk", "run"):
        # Walk/run in from off-frame left to center.
        seg["x_from"] = -260
        seg["x_to"] = WIDTH // 2
    elif motion == "slide":
        seg["x_from"] = WIDTH // 2 - 280
        seg["x_to"] = WIDTH // 2 + 280
    if isinstance(beat, dict) and beat.get("prop") in PROPS:
        seg["prop"] = beat["prop"]
    return [seg]


def _segment_at(choreography, t):
    """Active choreography segment for phase t in [0,1]."""
    for seg in choreography:
        if seg["start"] <= t < seg["end"]:
            return seg
    return choreography[-1]


def pose_at(choreography, t, duration):
    """Pose for phase t in [0,1] of a beat of `duration` seconds."""
    seg = _segment_at(choreography, t)
    span = max(seg["end"] - seg["start"], 1e-6)
    local_t = (t - seg["start"]) / span
    pose = pose_for_motion(seg["motion"], local_t, duration * span,
                           expression=seg.get("expression"))
    if "x_from" in seg and "x_to" in seg:
        pose["x"] = seg["x_from"] + (seg["x_to"] - seg["x_from"]) * _smoothstep(local_t)
    if seg.get("prop"):
        pose["prop"] = seg["prop"]
    pose["_rig"] = seg.get("rig", "host")
    return pose


def render_frame(bg_render, choreography, t, duration, camera_motion,
                 camera=True):
    """One frame: background + posed puppet (+ camera motion on top).

    With camera=True (default) the frame is cropped/resized to the
    final 1080x1920. With camera=False the raw render-size frame
    (RW x RH) is returned — the pipeline uses this and lets ffmpeg apply
    the camera move (much faster than a Pillow resize per frame).
    """
    pose = pose_at(choreography, t, duration)
    rig = get_rig(pose.pop("_rig", "host"))
    frame = bg_render.convert("RGBA")
    compose_character(frame, rig, pose)
    if not camera:
        return frame.convert("RGB")
    return apply_camera(frame, camera_motion, t, duration).convert("RGB")


def _load_bg_render(bg_path):
    bg = Image.open(bg_path).convert("RGB")
    if bg.size != (RW, RH):
        bg = bg.resize((RW, RH), Image.BICUBIC)
    return bg


def render_beat_frames(beat, bg_path, out_dir=None, rig_name="host",
                       choreography=None, fps=FPS, camera=True):
    """Render every frame of one beat.

    Returns a list of PIL Images (RGB). With camera=True (default)
    they are 1080x1920; with camera=False they are RW x RH and the
    camera move is left to ffmpeg. If `out_dir` is given, frames are
    also written as PNG files there and the returned list holds the file
    paths instead.
    """
    duration = float(beat.get("duration_sec", 4.0)) if isinstance(beat, dict) else 4.0
    camera_motion = beat.get("camera_motion", "float_bob") if isinstance(beat, dict) else "float_bob"
    choreography = choreography or build_choreography(beat, rig_name)
    bg = _load_bg_render(bg_path)
    n_frames = max(int(round(duration * fps)), 1)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    results = []
    for i in range(n_frames):
        t = i / n_frames
        frame = render_frame(bg, choreography, t, duration, camera_motion,
                             camera=camera)
        if out_dir:
            path = os.path.join(out_dir, f"frame_{i:04d}.png")
            frame.save(path, "PNG")
            results.append(path)
        else:
            results.append(frame)
    return results


def encode_frames_to_mp4(frames, out_path, fps=FPS, frame_size=(WIDTH, HEIGHT)):
    """Stream PIL RGB frames to ffmpeg (rawvideo pipe) and encode mp4."""
    import tempfile
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    fw, fh = frame_size
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{fw}x{fh}", "-r", str(fps), "-i", "-",
           "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-r", str(fps), "-movflags", "+faststart", out_path]
    # NOTE: do NOT use proc.communicate() after closing stdin — it tries
    # to flush the closed pipe (ValueError). Drain stderr via a temp file.
    with tempfile.TemporaryFile(mode="w+") as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=err)
        try:
            for frame in frames:
                proc.stdin.write(frame.convert("RGB").tobytes())
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except (BrokenPipeError, ValueError):
                pass
            try:
                proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if proc.returncode != 0:
            err.seek(0)
            raise RuntimeError(
                f"ffmpeg puppet encode failed: {err.read()[-1500:]}")
    return out_path


def render_beat_clip(beat, bg_path, out_path, rig_name="host",
                     choreography=None, fps=FPS, camera=True):
    """Render one full beat (puppet over background + camera motion) to an
    mp4 file. Frames are streamed to ffmpeg; no PNGs touch disk.

    camera=True (default): the camera move is baked in with Pillow
    and the clip is 1080x1920. camera=False: frames are emitted at
    render size (RW x RH) with no camera move — the caller (the mixed
    ffmpeg concat in cartoon_animator) applies the beat's camera_motion
    with ffmpeg, which is much faster than a Pillow resize per frame.
    """
    duration = float(beat.get("duration_sec", 4.0)) if isinstance(beat, dict) else 4.0
    camera_motion = beat.get("camera_motion", "float_bob") if isinstance(beat, dict) else "float_bob"
    choreography = choreography or build_choreography(beat, rig_name)
    bg = _load_bg_render(bg_path)
    n_frames = max(int(round(duration * fps)), 1)

    def _frames():
        for i in range(n_frames):
            yield render_frame(bg, choreography, i / n_frames, duration,
                               camera_motion, camera=camera)

    frame_size = (WIDTH, HEIGHT) if camera else (RW, RH)
    return encode_frames_to_mp4(_frames(), out_path, fps=fps,
                                frame_size=frame_size)


def render_choreography(beat, bg_path, out_path, segments, rig_name="host",
                        camera=True):
    """Render one beat from an explicit multi-motion choreography —
    e.g. walk in (0-40%), wave (40-75%), surprised idle (75-100%).
    `segments` is a list of dicts: motion, start, end (fractions),
    optional expression, x_from, x_to, rig, prop."""
    return render_beat_clip(beat, bg_path, out_path, rig_name=rig_name,
                            choreography=segments, camera=camera)


if __name__ == "__main__":
    # Quick visual check: render one frame of each motion to ./output.
    import sys
    from PIL import Image as _Image
    bg = _Image.new("RGB", (WIDTH, HEIGHT), "#FFD23F")
    bg_path = "/tmp/puppet_bg.png"
    bg.save(bg_path)
    beat = {"duration_sec": 3.5, "camera_motion": "float_bob",
            "narration": "test", "image_prompt": "test"}
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/puppet_frames"
    for motion in MOTIONS:
        frames = render_beat_frames(
            beat, bg_path, out_dir=os.path.join(out, motion),
            choreography=[{"motion": motion, "start": 0.0, "end": 1.0,
                           "expression": MOTION_EXPRESSIONS[motion]}])
        print(motion, "->", len(frames), "frames")
    print("done:", out)
