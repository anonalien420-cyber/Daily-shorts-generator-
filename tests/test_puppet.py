"""Unit tests for the puppet animator (real 2D character animation).

Run:  python -m unittest discover -s tests -v
No network, no API keys, no paid services needed. Tests that need ffmpeg
are skipped when it is absent.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402
from src import cartoon_animator, puppet_animator  # noqa: E402
from src import script_generator  # noqa: E402


def _bg(tmp, seed=1):
    """A flat-art background plate (no network)."""
    path = os.path.join(tmp, f"bg_{seed}.png")
    cartoon_animator.fallback_art("test scene", path, seed=seed)
    return path


def _beat(duration=3.5, motion=None, narration="The brain plays tricks on you daily."):
    beat = {"beat_number": 1, "duration_sec": duration,
            "narration": narration, "on_screen_highlight": "BRAIN TRICKS",
            "camera_motion": "float_bob", "sfx_cue": "none",
            "image_prompt": "a cartoon brain, flat 2D vector cartoon"}
    if motion:
        beat["motion"] = motion
    return beat


def _ffprobe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=width,height,codec_type,codec_name",
         "-show_entries", "format=duration",
         "-of", "json", path],
        capture_output=True, text=True, timeout=60)
    return json.loads(out.stdout)


class TestRigs(unittest.TestCase):
    def test_builtin_rigs_have_all_fields(self):
        self.assertTrue(len(puppet_animator.RIGS) >= 2)
        for name, rig in puppet_animator.RIGS.items():
            self.assertEqual(rig.name, name)
            for field in ("shirt", "pants", "hair", "hair_style",
                          "shoes", "detail"):
                self.assertTrue(getattr(rig, field), f"{name}.{field}")

    def test_get_rig_falls_back_to_host(self):
        self.assertEqual(puppet_animator.get_rig("nope").name, "host")
        self.assertEqual(puppet_animator.get_rig("scientist").name, "scientist")

    def test_part_layers_are_nonempty_rgba(self):
        rig = puppet_animator.get_rig("host")
        parts = [
            puppet_animator.draw_head_layer(rig, "neutral"),
            puppet_animator.draw_torso_layer(rig),
            puppet_animator.draw_upper_arm_layer(rig),
            puppet_animator.draw_forearm_layer(rig),
            puppet_animator.draw_thigh_layer(rig),
            puppet_animator.draw_shin_layer(rig, "right"),
            puppet_animator.draw_shin_layer(rig, "left"),
        ]
        for layer, _pivot in parts:
            self.assertEqual(layer.mode, "RGBA")
            bbox = layer.getbbox()
            self.assertIsNotNone(bbox, "part layer is fully transparent")
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            self.assertGreater(w, 20)
            self.assertGreater(h, 20)

    def test_head_layer_pivot_is_the_neck(self):
        _layer, pivot = puppet_animator.draw_head_layer(
            puppet_animator.get_rig("host"), "neutral")
        self.assertEqual(pivot, (180, 300))


class TestExpressions(unittest.TestCase):
    def test_expression_swap_changes_the_face(self):
        rig = puppet_animator.get_rig("host")
        neutral, _ = puppet_animator.draw_head_layer(rig, "neutral")
        surprised, _ = puppet_animator.draw_head_layer(rig, "surprised")
        happy, _ = puppet_animator.draw_head_layer(rig, "happy")
        self.assertNotEqual(neutral.tobytes(), surprised.tobytes())
        self.assertNotEqual(neutral.tobytes(), happy.tobytes())
        self.assertNotEqual(surprised.tobytes(), happy.tobytes())

    def test_all_named_expressions_render(self):
        rig = puppet_animator.get_rig("host")
        for name in puppet_animator.EXPRESSIONS:
            layer, _ = puppet_animator.draw_head_layer(rig, name)
            self.assertIsNotNone(layer.getbbox(), f"empty face: {name}")

    def test_eye_brow_mouth_variants_are_known(self):
        for expr in puppet_animator.EXPRESSIONS.values():
            self.assertIn(expr["eyes"], puppet_animator.EYE_VARIANTS)
            self.assertIn(expr["brows"], puppet_animator.BROW_VARIANTS)
            self.assertIn(expr["mouth"], puppet_animator.MOUTH_VARIANTS)


class TestMotions(unittest.TestCase):
    def test_every_motion_returns_a_complete_pose(self):
        required = {"x", "ground_y", "bob", "lean", "head_tilt",
                    "shoulder_l", "elbow_l", "shoulder_r", "elbow_r",
                    "hip_l", "knee_l", "hip_r", "knee_r", "expression"}
        for name in puppet_animator.MOTIONS:
            pose = puppet_animator.pose_for_motion(name, 0.5, 3.5)
            self.assertTrue(required <= set(pose), f"{name} missing keys")
            for key in ("shoulder_l", "elbow_l", "shoulder_r", "elbow_r",
                        "hip_l", "knee_l", "hip_r", "knee_r", "head_tilt"):
                self.assertTrue(-180 <= pose[key] <= 180,
                                f"{name}.{key}={pose[key]}")

    def test_walk_changes_pose_over_time(self):
        a = puppet_animator.pose_for_motion("walk", 0.1, 3.5)
        b = puppet_animator.pose_for_motion("walk", 0.35, 3.5)
        self.assertNotAlmostEqual(a["hip_l"], b["hip_l"], places=2)
        self.assertNotAlmostEqual(a["hip_r"], b["hip_r"], places=2)

    def test_pick_motion_maps_action_words(self):
        cases = [
            ("He starts to walk across the room.", "walk"),
            ("She waves at the camera.", "wave"),
            ("He points at the chart.", "point"),
            ("The character jumps with joy.", "jump"),
            ("He nods in agreement.", "nod"),
            ("She runs down the street.", "run"),
            ("He looks at the pattern.", "look"),
        ]
        for narration, motion in cases:
            got, _expr = puppet_animator.pick_motion_for_beat(
                {"narration": narration, "image_prompt": ""})
            self.assertEqual(got, motion, narration)

    def test_pick_motion_defaults_to_idle(self):
        motion, expr = puppet_animator.pick_motion_for_beat(
            {"narration": "The brain filters reality quietly.",
             "image_prompt": "a giant brain"})
        self.assertEqual((motion, expr), ("idle", "neutral"))

    def test_explicit_motion_key_wins(self):
        motion, _ = puppet_animator.pick_motion_for_beat(
            {"narration": "He walks away.", "motion": "wave"})
        self.assertEqual(motion, "wave")


class TestProps(unittest.TestCase):
    def test_prop_layers_are_nonempty(self):
        for prop in puppet_animator.PROPS:
            layer, _pivot = puppet_animator.draw_prop_layer(prop)
            self.assertEqual(layer.mode, "RGBA")
            self.assertIsNotNone(layer.getbbox(), f"empty prop: {prop}")

    def test_prop_appears_in_frame(self):
        tmp = tempfile.mkdtemp()
        try:
            bg = _bg(tmp)
            beat = _beat(1.0)
            plain = puppet_animator.render_beat_frames(
                beat, bg, choreography=[{"motion": "idle", "start": 0.0,
                                         "end": 1.0, "expression": "neutral"}])
            with_prop = puppet_animator.render_beat_frames(
                beat, bg, choreography=[{"motion": "point", "start": 0.0,
                                         "end": 1.0, "expression": "excited",
                                         "prop": "pointer"}])
            self.assertNotEqual(plain[0].tobytes(), with_prop[0].tobytes())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestFrames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bg = _bg(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_frame_is_1080x1920_rgb(self):
        beat = _beat(1.0)
        frames = puppet_animator.render_beat_frames(beat, self.bg)
        self.assertEqual(len(frames), 30)
        self.assertEqual(frames[0].size, (1080, 1920))
        self.assertEqual(frames[0].mode, "RGB")

    def test_motion_changes_pixels_between_frames(self):
        beat = _beat(3.5)
        choreo = [{"motion": "walk", "start": 0.0, "end": 1.0,
                   "expression": "happy", "x_from": -260,
                   "x_to": puppet_animator.WIDTH // 2}]
        frames = puppet_animator.render_beat_frames(beat, self.bg,
                                                    choreography=choreo)
        early = frames[5].tobytes()
        mid = frames[50].tobytes()
        late = frames[100].tobytes()
        self.assertNotEqual(early, mid)
        self.assertNotEqual(mid, late)

    def test_idle_bob_changes_pixels(self):
        beat = _beat(2.0)
        frames = puppet_animator.render_beat_frames(
            beat, self.bg,
            choreography=[{"motion": "idle", "start": 0.0, "end": 1.0,
                           "expression": "neutral"}])
        self.assertNotEqual(frames[0].tobytes(), frames[15].tobytes())

    def test_expression_swap_changes_frame_pixels(self):
        beat = _beat(1.0)
        neutral = puppet_animator.render_beat_frames(
            beat, self.bg,
            choreography=[{"motion": "idle", "start": 0.0, "end": 1.0,
                           "expression": "neutral"}])
        surprised = puppet_animator.render_beat_frames(
            beat, self.bg,
            choreography=[{"motion": "idle", "start": 0.0, "end": 1.0,
                           "expression": "surprised"}])
        self.assertNotEqual(neutral[0].tobytes(), surprised[0].tobytes())

    def test_camera_window_stays_inside_render_frame(self):
        for motion in script_generator.CAMERA_MOTIONS:
            for t in (0.0, 0.5, 1.0):
                box = puppet_animator.camera_window(motion, t, 3.5)
                x0, y0, x1, y1 = box
                self.assertGreaterEqual(x0, 0)
                self.assertGreaterEqual(y0, 0)
                self.assertLessEqual(x1, puppet_animator.RW)
                self.assertLessEqual(y1, puppet_animator.RH)
                self.assertGreater(x1 - x0, 900)
                self.assertGreater(y1 - y0, 1600)

    def test_choreography_sequences_motions(self):
        beat = _beat(3.5)
        choreo = [
            {"motion": "walk", "start": 0.0, "end": 0.4,
             "expression": "happy", "x_from": -260,
             "x_to": puppet_animator.WIDTH // 2},
            {"motion": "wave", "start": 0.4, "end": 0.75,
             "expression": "happy"},
            {"motion": "idle", "start": 0.75, "end": 1.0,
             "expression": "surprised"},
        ]
        pose_walk = puppet_animator.pose_at(choreo, 0.2, 3.5)
        pose_wave = puppet_animator.pose_at(choreo, 0.6, 3.5)
        pose_idle = puppet_animator.pose_at(choreo, 0.9, 3.5)
        self.assertLess(pose_walk["x"], 200)          # still walking in
        self.assertEqual(pose_walk["expression"], "happy")
        self.assertAlmostEqual(pose_wave["shoulder_r"], 150, delta=1)
        self.assertEqual(pose_idle["expression"], "surprised")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class TestPuppetRender(unittest.TestCase):
    def test_smoke_render_walk_wave_expression(self):
        """One 3.5s beat: walk in, wave, change expression — rendered
        camera-free (pipeline path), then given its camera move by the
        same ffmpeg zoompan concat the pipeline uses. Verified with
        ffprobe: 1080x1920, ~3.5s, h264 video stream."""
        import time
        tmp = tempfile.mkdtemp()
        try:
            bg = _bg(tmp)
            beat = _beat(3.5, narration="Your brain hides the trick, watch closely.")
            beat["camera_motion"] = "zoom_in"
            choreo = [
                {"motion": "walk", "start": 0.0, "end": 0.4,
                 "expression": "happy", "x_from": -260,
                 "x_to": puppet_animator.WIDTH // 2},
                {"motion": "wave", "start": 0.4, "end": 0.75,
                 "expression": "happy"},
                {"motion": "idle", "start": 0.75, "end": 1.0,
                 "expression": "surprised"},
            ]
            seg = os.path.join(tmp, "seg.mp4")
            start = time.time()
            puppet_animator.render_beat_clip(beat, bg, seg, choreography=choreo,
                                             camera=False)
            render_s = time.time() - start
            # Camera-free segment is render size (RW x RH).
            seg_info = _ffprobe(seg)
            self.assertEqual(seg_info["streams"][0]["width"], puppet_animator.RW)
            self.assertEqual(seg_info["streams"][0]["height"], puppet_animator.RH)
            # Apply the camera move + concat exactly like the pipeline.
            out = os.path.join(tmp, "smoke.mp4")
            cmd = cartoon_animator.build_mixed_ffmpeg_command(
                [("video", seg)], [beat], None, out)
            result = subprocess.run(cmd, capture_output=True, text=True,
                                    timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            total = time.time() - start
            print(f"\n[smoke] puppet beat: {render_s:.1f}s render "
                  f"({render_s / 105:.3f}s/frame) + ffmpeg camera, "
                  f"{total:.1f}s total")
            self.assertTrue(os.path.exists(out))
            self.assertGreater(os.path.getsize(out), 10_000)
            info = _ffprobe(out)
            streams = info.get("streams", [])
            video = [s for s in streams if s.get("codec_type") == "video"]
            self.assertEqual(len(video), 1)
            self.assertEqual(video[0]["width"], 1080)
            self.assertEqual(video[0]["height"], 1920)
            self.assertEqual(video[0]["codec_name"], "h264")
            dur = float(info["format"]["duration"])
            self.assertAlmostEqual(dur, 3.5, delta=0.2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_camera_free_frames_are_render_size(self):
        tmp = tempfile.mkdtemp()
        try:
            bg = _bg(tmp)
            beat = _beat(1.0)
            frames = puppet_animator.render_beat_frames(beat, bg,
                                                        camera=False)
            self.assertEqual(len(frames), 30)
            self.assertEqual(frames[0].size,
                             (puppet_animator.RW, puppet_animator.RH))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ffmpeg_camera_progresses_on_video(self):
        """The ffmpeg camera move on a puppet video input must actually
        zoom: the character's bounding box is measurably wider in the
        last frame than in the first. Guards the ffmpeg camera path the
        pipeline relies on (zoompan cannot do this on video — its zoom
        state does not advance across frames — and crop/scale w/h reject
        frame variables at init, so the path is scale eval=frame +
        crop)."""
        tmp = tempfile.mkdtemp()
        try:
            # Solid background so the character can be isolated by color.
            bg_path = os.path.join(tmp, "solid.png")
            Image.new("RGB", (1080, 1920), "#FFD23F").save(bg_path)
            beat = {"beat_number": 1, "duration_sec": 2.0,
                    "narration": "x", "on_screen_highlight": "X Y",
                    "camera_motion": "zoom_in", "sfx_cue": "none",
                    "image_prompt": "x"}
            seg = os.path.join(tmp, "seg.mp4")
            puppet_animator.render_beat_clip(
                beat, bg_path, seg, camera=False,
                choreography=[{"motion": "point", "start": 0.0, "end": 1.0,
                               "expression": "neutral"}])
            out = os.path.join(tmp, "zoomed.mp4")
            cmd = cartoon_animator.build_mixed_ffmpeg_command(
                [("video", seg)], [beat], None, out)
            result = subprocess.run(cmd, capture_output=True, text=True,
                                    timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            widths = []
            for n, name in ((0, "first.png"), (59, "last.png")):
                png = os.path.join(tmp, name)
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", out,
                     "-vf", f"select=eq(n\\,{n})", "-frames:v", "1", png],
                    check=True, timeout=60)
                with Image.open(png) as img:
                    px = img.load()
                    xs = [x for y in range(0, 1920, 4)
                          for x in range(0, 1080, 4)
                          if max(abs(px[x, y][0] - 255),
                                 abs(px[x, y][1] - 210),
                                 abs(px[x, y][2] - 63)) > 40]
                widths.append(max(xs) - min(xs))
            print(f"\n[zoom] character width first={widths[0]} last={widths[1]}")
            # zoom_in gains ~0.0015/frame -> ~8.8% over 59 frames.
            self.assertGreater(widths[1], widths[0] * 1.05)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_mixed_ffmpeg_command_builds(self):
        beats = [{"duration_sec": 3.5, "camera_motion": "zoom_in"},
                 {"duration_sec": 4.0, "camera_motion": "pan_left"}]
        cmd = cartoon_animator.build_mixed_ffmpeg_command(
            [("video", "puppet.mp4"), ("image", "still.png")],
            beats, None, "out.mp4")
        self.assertEqual(cmd[0], "ffmpeg")
        joined = " ".join(cmd)
        self.assertIn("trim=duration=3.5", joined)
        self.assertIn("zoompan", joined)   # stills segments still zoompan
        self.assertIn("crop=", joined)     # video segments use crop camera
        self.assertIn("concat=n=2", joined)
        self.assertIn("out.mp4", joined)

    def test_puppet_failure_falls_back_to_stills(self):
        """A beat whose puppet render raises must still render as a
        zoompan still — the run never fails over one beat."""
        tmp = tempfile.mkdtemp()
        try:
            img1 = _bg(tmp, seed=1)
            img2 = _bg(tmp, seed=2)
            beats = [{"duration_sec": 1.0, "camera_motion": "zoom_in"},
                     {"duration_sec": 1.0, "camera_motion": "float_bob"}]
            fake = mock.Mock()
            fake.render_beat_clip.side_effect = RuntimeError("boom")
            with mock.patch.object(cartoon_animator, "_puppet", fake):
                out = os.path.join(tmp, "fallback.mp4")
                cartoon_animator.render_video_with_puppets(
                    [img1, img2], beats, None, out)
            self.assertTrue(os.path.exists(out))
            self.assertGreater(os.path.getsize(out), 10_000)
            info = _ffprobe(out)
            self.assertAlmostEqual(float(info["format"]["duration"]), 2.0,
                                   delta=0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_mixed_puppet_and_stills_concat(self):
        """One real puppet segment + one stills segment (second beat's
        puppet render fails on purpose) concatenate cleanly."""
        tmp = tempfile.mkdtemp()
        try:
            bg = _bg(tmp)
            img2 = _bg(tmp, seed=2)
            beats = [{"duration_sec": 1.0, "camera_motion": "float_bob"},
                     {"duration_sec": 1.0, "camera_motion": "zoom_in"}]
            real_render = puppet_animator.render_beat_clip
            calls = {"n": 0}

            def flaky(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("simulated puppet failure")
                return real_render(*args, **kwargs)

            with mock.patch.object(puppet_animator, "render_beat_clip", flaky):
                out = os.path.join(tmp, "mixed.mp4")
                cartoon_animator.render_video_with_puppets(
                    [bg, img2], beats, None, out,
                    work_dir=os.path.join(tmp, "work"))
            self.assertEqual(calls["n"], 2)
            self.assertTrue(os.path.exists(out))
            info = _ffprobe(out)
            self.assertAlmostEqual(float(info["format"]["duration"]), 2.0,
                                   delta=0.3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
