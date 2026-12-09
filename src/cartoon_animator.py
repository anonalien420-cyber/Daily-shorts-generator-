"""Flat 2D cartoon scene generation and animation.

Image backends, in order per beat:
  1. Pollinations.ai free no-key URL API (no account, no key)
  2. Hugging Face Inference free tier (HF_API_TOKEN, optional)
  3. Procedural Pillow geometric flat-art fallback (always works offline)

Every image prompt carries the house style suffix so the look stays
consistent across beats. Animation uses MoviePy when installed, otherwise
a pure-ffmpeg zoompan path (ffmpeg is a system dependency in CI and is
present on most machines). Key subjects stay in the center 9:16 safe zone.
"""

import hashlib
import json
import math
import os
import random
import subprocess
import urllib.parse

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

try:
    from script_generator import HOUSE_STYLE
except ImportError:  # pragma: no cover - standalone use
    HOUSE_STYLE = (
        "flat 2D vector cartoon illustration, bold clean black outlines, "
        "vibrant modern editorial color palette, minimal cel shading, "
        "expressive character acting, centered composition with clear margins "
        "for 9:16 vertical framing, no text, no watermarks"
    )

try:
    from src import puppet_animator as _puppet
except ImportError:  # pragma: no cover - standalone / top-level import
    try:
        import puppet_animator as _puppet
    except ImportError:
        _puppet = None

WIDTH = 1080
HEIGHT = 1920
FPS = 30

POLLINATIONS_BASE = "https://image.pollinations.ai/prompt/"
HF_API_URL = "https://api-inference.huggingface.co/models/black-forest-labs/FLUX.1-schnell"

# Vibrant flat palettes for the procedural fallback artist.
PALETTES = [
    {"bg": "#FFD23F", "a": "#FF5D8F", "b": "#3EC1D3", "c": "#2E294E", "d": "#FFFFFF"},
    {"bg": "#6C5CE7", "a": "#FFD23F", "b": "#00B894", "c": "#FF7675", "d": "#FFFFFF"},
    {"bg": "#00B894", "a": "#FDCB6E", "b": "#0984E3", "c": "#2D3436", "d": "#FFFFFF"},
    {"bg": "#FF7675", "a": "#74B9FF", "b": "#FDCB6E", "c": "#2D3436", "d": "#FFFFFF"},
    {"bg": "#0984E3", "a": "#FF7675", "b": "#FDCB6E", "c": "#2D3436", "d": "#FFFFFF"},
]


def pollinations_url(prompt, seed, width=WIDTH, height=HEIGHT):
    """Build a Pollinations.ai image URL for a prompt (no key needed)."""
    encoded = urllib.parse.quote(prompt)
    params = urllib.parse.urlencode({
        "width": width, "height": height, "seed": seed,
        "model": "flux", "nologo": "true",
    })
    return f"{POLLINATIONS_BASE}{encoded}?{params}"


def fetch_image(url, dest, timeout=60):
    """Download an image URL to dest. Returns True on success."""
    if requests is None:
        return False
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        if len(resp.content) < 1024 or not resp.headers.get("content-type", "").startswith("image"):
            return False
        with open(dest, "wb") as fh:
            fh.write(resp.content)
        return True
    except Exception as exc:
        print(f"[animator] image fetch failed: {exc}")
        return False


def hf_generate(prompt, dest, timeout=120):
    """Hugging Face Inference free tier (needs HF_API_TOKEN)."""
    token = os.environ.get("HF_API_TOKEN", "")
    if not token or requests is None:
        return False
    try:
        resp = requests.post(
            HF_API_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"inputs": prompt},
            timeout=timeout,
        )
        resp.raise_for_status()
        if len(resp.content) < 1024:
            return False
        with open(dest, "wb") as fh:
            fh.write(resp.content)
        return True
    except Exception as exc:
        print(f"[animator] HF inference failed: {exc}")
        return False


def fallback_art(prompt, dest, seed=0):
    """Procedural flat-art scene with Pillow. Deterministic per seed.

    Bold geometric shapes, thick black outlines, vibrant flat palette,
    a simple expressive character, 1080x1920. This is the offline safety
    net when every image endpoint is unreachable.
    """
    from PIL import Image, ImageDraw

    rng = random.Random(seed)
    pal = PALETTES[seed % len(PALETTES)]
    img = Image.new("RGB", (WIDTH, HEIGHT), pal["bg"])
    draw = ImageDraw.Draw(img)
    outline = (20, 20, 30)
    ow = 10  # outline width

    # Sun / moon in the top third.
    cx, cy, r = rng.randint(200, 880), rng.randint(180, 420), rng.randint(120, 200)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=pal["a"], outline=outline, width=ow)
    # Rays.
    for ang in range(0, 360, 45):
        rad = math.radians(ang)
        x1, y1 = cx + int((r + 20) * math.cos(rad)), cy + int((r + 20) * math.sin(rad))
        x2, y2 = cx + int((r + 80) * math.cos(rad)), cy + int((r + 80) * math.sin(rad))
        draw.line([x1, y1, x2, y2], fill=outline, width=ow)

    # Rolling hills.
    for i, col in enumerate((pal["b"], pal["c"])):
        y0 = 1250 + i * 220
        draw.ellipse([-300, y0, WIDTH + 300, y0 + 700], fill=col, outline=outline, width=ow)

    # Random flat buildings / shapes in the mid-ground.
    for _ in range(rng.randint(3, 5)):
        x = rng.randint(60, WIDTH - 260)
        w, h = rng.randint(140, 220), rng.randint(220, 420)
        y = 1180 - h + rng.randint(-40, 40)
        col = rng.choice([pal["a"], pal["b"], pal["d"]])
        draw.rectangle([x, y, x + w, y + h], fill=col, outline=outline, width=ow)
        # Windows.
        for wx in range(x + 25, x + w - 30, 55):
            for wy in range(y + 30, y + h - 40, 70):
                draw.rectangle([wx, wy, wx + 28, wy + 34], fill=pal["c"])

    # Simple expressive character, centered in the safe zone.
    ch_x, ch_y = WIDTH // 2, 1330
    draw.rounded_rectangle([ch_x - 130, ch_y, ch_x + 130, ch_y + 330],
                           radius=60, fill=pal["a"], outline=outline, width=ow)
    draw.ellipse([ch_x - 110, ch_y - 220, ch_x + 110, ch_y], fill=pal["d"],
                 outline=outline, width=ow)  # white circular face
    # Eyes + smile.
    for ex in (ch_x - 48, ch_x + 48):
        draw.ellipse([ex - 16, ch_y - 150, ex + 16, ch_y - 118], fill=outline)
    draw.arc([ch_x - 55, ch_y - 110, ch_x + 55, ch_y - 40], 20, 160,
             fill=outline, width=8)
    # Thin line arms raised in surprise.
    draw.line([ch_x - 130, ch_y + 80, ch_x - 230, ch_y - 60], fill=outline, width=ow)
    draw.line([ch_x + 130, ch_y + 80, ch_x + 230, ch_y - 60], fill=outline, width=ow)
    # Floating shapes from the prompt, for variety.
    for _ in range(rng.randint(4, 7)):
        x, y = rng.randint(80, WIDTH - 80), rng.randint(560, 1150)
        s = rng.randint(30, 70)
        col = rng.choice([pal["a"], pal["b"], pal["d"]])
        shape = rng.choice(["circle", "triangle", "star"])
        if shape == "circle":
            draw.ellipse([x - s, y - s, x + s, y + s], fill=col, outline=outline, width=6)
        elif shape == "triangle":
            draw.polygon([(x, y - s), (x - s, y + s), (x + s, y + s)],
                         fill=col, outline=outline)
        else:
            draw.rectangle([x - s, y - s, x + s, y + s], fill=col, outline=outline, width=6)

    img.save(dest, "PNG")
    return dest


def _beat_seed(script, beat_number):
    raw = f"{script.get('topic_slug', 'topic')}:{beat_number}"
    return int(hashlib.sha256(raw.encode()).hexdigest()[:8], 16)


def generate_beat_images(script, out_dir):
    """Generate one image per beat. Returns list of image paths."""
    os.makedirs(out_dir, exist_ok=True)
    images = []
    for beat in script["beats"]:
        n = beat["beat_number"]
        dest = os.path.join(out_dir, f"beat_{n:02d}.png")
        if os.path.exists(dest):
            images.append(dest)
            continue
        prompt = beat.get("image_prompt", "")
        seed = _beat_seed(script, n)
        ok = False
        if not os.environ.get("SKIP_IMAGE_API"):
            ok = fetch_image(pollinations_url(prompt, seed), dest)
        if not ok:
            ok = hf_generate(prompt, dest)
        if not ok:
            print(f"[animator] beat {n}: endpoints unavailable, using Pillow fallback")
            fallback_art(prompt, dest, seed=seed)
        images.append(dest)
        print(f"[animator] beat {n}: {dest}")
    return images


# ---------------------------------------------------------------------------
# Animation
# ---------------------------------------------------------------------------

def build_zoompan_expr(motion, frames):
    """ffmpeg zoompan x/y/z expressions for a camera motion.

    frames = number of output frames for the beat (duration * FPS).
    The image is pre-scaled 2x so zooms/pans have headroom.
    """
    frames = max(frames, 1)
    if motion == "zoom_in":
        return "z='min(zoom+0.0015,1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
    if motion == "zoom_out":
        return ("z='if(eq(on,0),1.12,max(zoom-0.0015,1.0))':"
                "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'")
    if motion == "pan_left":
        return (f"z='1.06':x='(iw-iw/zoom)*on/{frames}':"
                "y='ih/2-(ih/zoom/2)'")
    if motion == "pan_right":
        return (f"z='1.06':x='(iw-iw/zoom)*(1-on/{frames})':"
                "y='ih/2-(ih/zoom/2)'")
    if motion == "shake_impact":
        return ("z='1.08':x='(iw-iw/zoom)/2+10*sin(on*1.2)':"
                "y='(ih-ih/zoom)/2+8*cos(on*1.5)'")
    # float_bob (default)
    return ("z='1.05':x='iw/2-(iw/zoom/2)':"
            "y='(ih-ih/zoom)/2+15*sin(on*0.15)'")


def build_ffmpeg_command(images, beats, audio_path, out_path):
    """Build the ffmpeg command that animates stills into the final video.

    Each beat becomes a zoompan segment at 2x resolution; segments are
    concatenated and the mixed audio track is mapped in. Each image is fed
    as a SINGLE input frame and zoompan emits exactly `duration * FPS`
    output frames for it (d=frames), so segment durations are exact.
    """
    inputs = []
    filters = []
    for i, (img, beat) in enumerate(zip(images, beats)):
        dur = float(beat.get("duration_sec", 4.0))
        frames = max(int(dur * FPS), 1)
        inputs += ["-i", img]
        expr = build_zoompan_expr(beat.get("camera_motion", "float_bob"), frames)
        filters.append(
            f"[{i}:v]scale={WIDTH*2}:{HEIGHT*2},"
            f"zoompan={expr}:d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS},"
            f"format=yuv420p,settb=AVTB[v{i}]"
        )
    concat = "".join(f"[v{i}]" for i in range(len(images)))
    filters.append(f"{concat}concat=n={len(images)}:v=1:a=0,format=yuv420p[vout]")
    cmd = ["ffmpeg", "-y"] + inputs
    if audio_path and os.path.exists(audio_path):
        cmd += ["-i", audio_path]
    cmd += ["-filter_complex", ";".join(filters),
            "-map", "[vout]"]
    if audio_path and os.path.exists(audio_path):
        cmd += ["-map", f"{len(images)}:a", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out_path]
    return cmd


def render_with_ffmpeg(images, beats, audio_path, out_path):
    cmd = build_ffmpeg_command(images, beats, audio_path, out_path)
    print(f"[animator] rendering with ffmpeg: {out_path}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        print(result.stderr[-2000:])
        raise RuntimeError("ffmpeg render failed")
    return out_path


def render_with_moviepy(images, beats, audio_path, out_path):
    """MoviePy path (used when moviepy is installed)."""
    from moviepy.editor import (AudioFileClip, ImageClip, concatenate_videoclips)

    clips = []
    for img, beat in zip(images, beats):
        dur = float(beat.get("duration_sec", 4.0))
        motion = beat.get("camera_motion", "float_bob")
        clip = ImageClip(img).set_duration(dur)
        if motion == "zoom_in":
            clip = clip.resize(lambda t: 1 + 0.04 * t)
        elif motion == "zoom_out":
            clip = clip.resize(lambda t: 1.12 - 0.04 * t)
        elif motion == "float_bob":
            clip = clip.set_position(lambda t: ("center", 8 * math.sin(t * 1.5)))
        elif motion == "shake_impact":
            clip = clip.set_position(lambda t: (6 * math.sin(t * 12), 4 * math.cos(t * 15)))
        clips.append(clip)
    video = concatenate_videoclips(clips, method="compose")
    if audio_path and os.path.exists(audio_path):
        video = video.set_audio(AudioFileClip(audio_path))
    video.write_videofile(out_path, fps=FPS, codec="libx264",
                          audio_codec="aac", threads=4, logger=None)
    return out_path


def render_video(images, beats, audio_path, out_path):
    """Render the final vertical video. Returns the output path.

    Puppet path first: each beat gets a real animated puppet composited
    over its scene still (motion from the beat's action words, idle
    otherwise). Any beat whose puppet render fails falls back to the
    Ken Burns stills path — the run never fails over one beat. If the
    puppet module is unavailable (or DISABLE_PUPPET=1), the whole video
    renders as stills, exactly as before.
    """
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if puppet_enabled():
        try:
            return render_video_with_puppets(images, beats, audio_path, out_path)
        except Exception as exc:
            print(f"[animator] puppet render failed ({exc}); "
                  "falling back to stills-only render")
    try:
        import moviepy  # noqa: F401
        return render_with_moviepy(images, beats, audio_path, out_path)
    except ImportError:
        return render_with_ffmpeg(images, beats, audio_path, out_path)


def puppet_enabled():
    """True when the puppet module imported and puppetry is not disabled."""
    return _puppet is not None and os.environ.get("DISABLE_PUPPET") != "1"


def render_beat_segment(beat, image_path, work_dir, index):
    """Render one beat to a video segment.

    Returns (kind, path): ("video", mp4) when the puppet rendered, or
    ("image", still path) when puppetry is off or the beat's puppet
    render failed — the caller animates stills with zoompan instead.
    """
    if puppet_enabled():
        try:
            out = os.path.join(work_dir, f"beat_{index:02d}_puppet.mp4")
            # Camera-free frames (render size RW x RH): the mixed ffmpeg
            # concat applies the beat's camera_motion with a crop filter,
            # which is far faster than a Pillow crop+resize per frame.
            _puppet.render_beat_clip(beat, image_path, out, camera=False)
            motion, _expr = _puppet.pick_motion_for_beat(beat)
            print(f"[animator] beat {index}: puppet ({motion})")
            return ("video", out)
        except Exception as exc:
            print(f"[animator] beat {index}: puppet failed ({exc}); "
                  "stills fallback")
    return ("image", image_path)


def build_video_camera_filter(motion, duration):
    """ffmpeg camera move for a VIDEO segment (puppet clip).

    Two filters do what zoompan cannot on video: zoompan is a
    still-image filter whose zoom state does not advance across video
    frames (verified: first/last frame identical), and crop/scale w/h
    expressions reject frame variables (`t`) at init time. The working
    recipe is scale with eval=frame (w/h re-evaluated per frame) plus a
    center crop for the pan/shake offsets:
      1. scale to 1080x1920 (normalize the RW x RH puppet frames),
      2. scale by a per-frame zoom factor Z (eval=frame),
      3. crop the center 1080x1920 window, offset by X/Y for pan/shake.
    Z follows the same curves as build_zoompan_expr.
    """
    dur = max(float(duration), 0.1)
    if motion == "zoom_in":
        z = f"(1+0.10*t/{dur})"
        x, y = "(iw-ow)/2", "(ih-oh)/2"
    elif motion == "zoom_out":
        z = f"(1.10-0.10*t/{dur})"
        x, y = "(iw-ow)/2", "(ih-oh)/2"
    elif motion == "pan_left":
        z = "1.06"
        x, y = f"(iw-ow)*t/{dur}", "(ih-oh)/2"
    elif motion == "pan_right":
        z = "1.06"
        x, y = f"(iw-ow)*(1-t/{dur})", "(ih-oh)/2"
    elif motion == "shake_impact":
        z = "1.08"
        x = "(iw-ow)/2+12*sin(2*PI*1.5*t)"
        y = "(ih-oh)/2+8*cos(2*PI*1.8*t)"
    else:  # float_bob (default)
        z = "1.05"
        x, y = "(iw-ow)/2", "(ih-oh)/2+15*sin(2*PI*0.4*t)"
    return (f"scale={WIDTH}:{HEIGHT},"
            f"scale=w='iw*{z}':h='ih*{z}':eval=frame,"
            f"crop={WIDTH}:{HEIGHT}:x='{x}':y='{y}'")


def build_mixed_ffmpeg_command(segments, beats, audio_path, out_path):
    """ffmpeg command mixing puppet video segments and stills segments.

    segments: list of (kind, path) aligned with beats; kind "video" is an
    already-rendered puppet mp4 at render size (RW x RH, no camera move
    baked in — the beat's camera_motion is applied here with
    build_video_camera_filter: scale eval=frame + crop, the only
    combination that animates a zoom on video), kind "image" is a still
    animated with the existing zoompan path. All segments are
    concatenated at 1080x1920 / 30fps, then the mixed audio track is
    mapped in.
    """
    inputs = []
    filters = []
    for i, ((kind, path), beat) in enumerate(zip(segments, beats)):
        dur = float(beat.get("duration_sec", 4.0))
        inputs += ["-i", path]
        if kind == "image":
            frames = max(int(dur * FPS), 1)
            expr = build_zoompan_expr(beat.get("camera_motion", "float_bob"), frames)
            filters.append(
                f"[{i}:v]scale={WIDTH*2}:{HEIGHT*2},"
                f"zoompan={expr}:d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS},"
                f"format=yuv420p,settb=AVTB[v{i}]"
            )
        else:
            camera = build_video_camera_filter(
                beat.get("camera_motion", "float_bob"), dur)
            filters.append(
                f"[{i}:v]{camera},"
                f"format=yuv420p,settb=AVTB,"
                f"trim=duration={dur},setpts=PTS-STARTPTS[v{i}]"
            )
    concat = "".join(f"[v{i}]" for i in range(len(segments)))
    filters.append(f"{concat}concat=n={len(segments)}:v=1:a=0,format=yuv420p[vout]")
    cmd = ["ffmpeg", "-y"] + inputs
    if audio_path and os.path.exists(audio_path):
        cmd += ["-i", audio_path]
    cmd += ["-filter_complex", ";".join(filters), "-map", "[vout]"]
    if audio_path and os.path.exists(audio_path):
        cmd += ["-map", f"{len(segments)}:a", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out_path]
    return cmd


def render_video_with_puppets(images, beats, audio_path, out_path, work_dir=None):
    """Render the final video with a puppet segment per beat.

    Puppet segments are rendered to a temp dir (cleaned up afterwards);
    beats that fail render as zoompan stills. Returns the output path.
    """
    import shutil
    import tempfile

    own_dir = work_dir is None
    tmp = work_dir or tempfile.mkdtemp(prefix="puppet_segments_")
    os.makedirs(tmp, exist_ok=True)
    try:
        segments = [
            render_beat_segment(beat, img, tmp, i + 1)
            for i, (img, beat) in enumerate(zip(images, beats))
        ]
        cmd = build_mixed_ffmpeg_command(segments, beats, audio_path, out_path)
        print(f"[animator] rendering mixed puppet/stills video: {out_path}")
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        if result.returncode != 0:
            print(result.stderr[-2000:])
            raise RuntimeError("ffmpeg mixed render failed")
        return out_path
    finally:
        if own_dir:
            shutil.rmtree(tmp, ignore_errors=True)


def make_thumbnail(image_path, out_path):
    """1080x1920 thumbnail from the first beat image (center-cropped)."""
    from PIL import Image
    img = Image.open(image_path).convert("RGB")
    w, h = img.size
    target_ratio = WIDTH / HEIGHT
    if w / h > target_ratio:  # too wide: crop sides
        new_w = int(h * target_ratio)
        x0 = (w - new_w) // 2
        img = img.crop((x0, 0, x0 + new_w, h))
    else:  # too tall: crop top/bottom
        new_h = int(w / target_ratio)
        y0 = (h - new_h) // 2
        img = img.crop((0, y0, w, y0 + new_h))
    img = img.resize((WIDTH, HEIGHT))
    img.save(out_path, "PNG")
    return out_path


if __name__ == "__main__":
    import sys
    from script_generator import build_fallback_script
    script = build_fallback_script({"title": sys.argv[1] if len(sys.argv) > 1
                                    else "The Baader-Meinhof phenomenon"})
    out_dir = os.path.join("output", "preview", "images")
    images = generate_beat_images(script, out_dir)
    print(json.dumps(images, indent=2))
