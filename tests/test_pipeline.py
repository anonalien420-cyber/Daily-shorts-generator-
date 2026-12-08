"""Unit tests for the Daily Shorts Generator.

Run:  python -m unittest discover -s tests -v
No network, no API keys, no paid services needed. Tests that need
optional heavy deps (moviepy, edge-tts) are skipped when absent.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import audio_captions, auto_poster, cartoon_animator  # noqa: E402
from src import script_generator, trends_and_topics  # noqa: E402


class TestTopics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        patcher = mock.patch.object(trends_and_topics, "topics_dir",
                                    return_value=self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_hash_is_stable_and_case_insensitive(self):
        a = trends_and_topics.topic_hash("The Placebo Effect!")
        b = trends_and_topics.topic_hash("the placebo effect")
        self.assertEqual(a, b)
        self.assertNotEqual(a, trends_and_topics.topic_hash("Something else"))

    def test_queue_roundtrip(self):
        trends_and_topics.save_queue([{"title": "Test topic", "source": "x"}])
        self.assertEqual(trends_and_topics.load_queue()[0]["title"], "Test topic")

    def test_mark_used_then_is_used(self):
        self.assertFalse(trends_and_topics.is_used("The placebo effect"))
        trends_and_topics.mark_used("The placebo effect")
        self.assertTrue(trends_and_topics.is_used("The placebo effect"))
        self.assertTrue(trends_and_topics.is_used("THE PLACEBO EFFECT"))

    def test_pick_next_skips_used_topics(self):
        trends_and_topics.save_queue([
            {"title": "Used topic", "source": "x"},
            {"title": "Fresh topic", "source": "x"},
        ])
        trends_and_topics.mark_used("Used topic")
        picked = trends_and_topics.pick_next_topic()
        self.assertEqual(picked["title"], "Fresh topic")
        self.assertTrue(trends_and_topics.is_used("Fresh topic"))

    def test_evergreen_fallback_never_repeats(self):
        seen = set()
        for _ in range(3):
            topic = trends_and_topics.pick_next_topic()
            self.assertNotIn(topic["title"], seen)
            seen.add(topic["title"])


class TestScriptGenerator(unittest.TestCase):
    def setUp(self):
        self.topic = {"title": "The placebo effect: how belief changes the body",
                      "summary": ""}
        self.script = script_generator.build_fallback_script(self.topic)

    def test_fallback_script_is_valid(self):
        errors = script_generator.validate_script(self.script)
        self.assertEqual(errors, [], f"fallback invalid: {errors}")

    def test_fallback_shape(self):
        self.assertEqual(len(self.script["beats"]), 11)
        total_words = sum(len(b["narration"].split()) for b in self.script["beats"])
        self.assertTrue(105 <= total_words <= 130, total_words)
        total_dur = sum(b["duration_sec"] for b in self.script["beats"])
        self.assertTrue(35 <= total_dur <= 55, total_dur)
        self.assertEqual(self.script["hook_type"], "callout")

    def test_banned_opening_is_rejected(self):
        bad = json.loads(json.dumps(self.script))
        bad["beats"][0]["narration"] = "Did you know your brain hides things from you daily?"
        errors = script_generator.validate_script(bad)
        self.assertTrue(any("banned opening" in e for e in errors), errors)

    def test_banned_ending_is_rejected(self):
        bad = json.loads(json.dumps(self.script))
        bad["beats"][-1]["narration"] = "Thanks for watching, see you next time everyone."
        errors = script_generator.validate_script(bad)
        self.assertTrue(any("banned ending" in e for e in errors), errors)

    def test_missing_style_suffix_is_rejected(self):
        bad = json.loads(json.dumps(self.script))
        bad["beats"][3]["image_prompt"] = "a nice picture of a brain"
        errors = script_generator.validate_script(bad)
        self.assertTrue(any("house style" in e for e in errors), errors)

    def test_bad_camera_motion_is_rejected(self):
        bad = json.loads(json.dumps(self.script))
        bad["beats"][0]["camera_motion"] = "spin_around"
        errors = script_generator.validate_script(bad)
        self.assertTrue(any("camera_motion" in e for e in errors), errors)

    def test_youtube_title_length_rule(self):
        bad = json.loads(json.dumps(self.script))
        bad["metadata"]["youtube_title"] = "x" * 60
        errors = script_generator.validate_script(bad)
        self.assertTrue(any("youtube_title" in e for e in errors), errors)

    def test_generate_script_offline_path(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GROQ_API_KEY", None)
            script = script_generator.generate_script(self.topic)
        self.assertEqual(script_generator.validate_script(script), [])

    def test_slugify(self):
        self.assertEqual(script_generator.slugify("Hello, World! Test"),
                         "hello-world-test")
        self.assertTrue(len(script_generator.slugify("x" * 100)) <= 50)


class TestCartoonAnimator(unittest.TestCase):
    def test_pollinations_url(self):
        url = cartoon_animator.pollinations_url("a red brain, flat 2D", seed=42)
        self.assertIn("image.pollinations.ai", url)
        self.assertIn("seed=42", url)
        self.assertIn("width=1080", url)
        self.assertIn("height=1920", url)

    def test_fallback_art_is_1080x1920_png(self):
        tmp = tempfile.mkdtemp()
        try:
            dest = os.path.join(tmp, "art.png")
            cartoon_animator.fallback_art("test prompt", dest, seed=7)
            self.assertTrue(os.path.exists(dest))
            from PIL import Image
            with Image.open(dest) as img:
                self.assertEqual(img.size, (1080, 1920))
                self.assertEqual(img.mode, "RGB")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_fallback_art_is_deterministic(self):
        tmp = tempfile.mkdtemp()
        try:
            a = os.path.join(tmp, "a.png")
            b = os.path.join(tmp, "b.png")
            cartoon_animator.fallback_art("same prompt", a, seed=3)
            cartoon_animator.fallback_art("same prompt", b, seed=3)
            with open(a, "rb") as fa, open(b, "rb") as fb:
                self.assertEqual(fa.read(), fb.read())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_zoompan_exprs_cover_all_motions(self):
        for motion in script_generator.CAMERA_MOTIONS:
            expr = cartoon_animator.build_zoompan_expr(motion, frames=120)
            self.assertIn("z=", expr)
            self.assertIn("x=", expr)

    def test_ffmpeg_command_builds(self):
        beats = [{"duration_sec": 3.5, "camera_motion": "zoom_in"},
                 {"duration_sec": 4.0, "camera_motion": "pan_left"}]
        cmd = cartoon_animator.build_ffmpeg_command(
            ["img1.png", "img2.png"], beats, None, "out.mp4")
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-filter_complex", cmd)
        joined = " ".join(cmd)
        self.assertIn("zoompan", joined)
        self.assertIn("concat=n=2", joined)
        self.assertIn("out.mp4", joined)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_render_two_beats_with_ffmpeg(self):
        tmp = tempfile.mkdtemp()
        try:
            img1 = os.path.join(tmp, "b1.png")
            img2 = os.path.join(tmp, "b2.png")
            cartoon_animator.fallback_art("one", img1, seed=1)
            cartoon_animator.fallback_art("two", img2, seed=2)
            beats = [{"duration_sec": 1.0, "camera_motion": "zoom_in"},
                     {"duration_sec": 1.0, "camera_motion": "float_bob"}]
            out = os.path.join(tmp, "out.mp4")
            cartoon_animator.render_with_ffmpeg([img1, img2], beats, None, out)
            self.assertTrue(os.path.exists(out))
            self.assertGreater(os.path.getsize(out), 10_000)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestAudioCaptions(unittest.TestCase):
    def test_format_timestamp(self):
        self.assertEqual(audio_captions.format_timestamp(0), "00:00:00,000")
        self.assertEqual(audio_captions.format_timestamp(61.5), "00:01:01,500")
        self.assertEqual(audio_captions.format_timestamp(3661.25), "01:01:01,250")

    def test_chunk_words_no_orphan(self):
        for n in range(1, 12):
            chunks = audio_captions.chunk_words([f"w{i}" for i in range(n)])
            # No 1-word chunk unless the input itself is a single word.
            self.assertTrue(all(1 <= len(c) <= 3 for c in chunks), f"n={n}: {chunks}")
            if n > 1:
                self.assertTrue(all(len(c) >= 2 for c in chunks), f"n={n}: {chunks}")
            self.assertEqual(sum(len(c) for c in chunks), n)

    def test_srt_structure(self):
        script = script_generator.build_fallback_script(
            {"title": "The placebo effect"})
        srt = audio_captions.build_srt(script["beats"])
        self.assertIn("-->", srt)
        self.assertIn("00:00:00,000", srt)
        # Every narration word must appear somewhere in the captions.
        for beat in script["beats"]:
            for word in beat["narration"].split():
                self.assertIn(word.strip(",.!?"), srt)

    def test_ass_has_bold_style_and_dialogue(self):
        script = script_generator.build_fallback_script(
            {"title": "The placebo effect"})
        ass = audio_captions.build_ass(script["beats"])
        self.assertIn("[V4+ Styles]", ass)
        self.assertIn("Dialogue:", ass)
        self.assertIn("Bold", ass)

    def test_mix_command_without_music(self):
        cmd = audio_captions.build_mix_command("n.mp3", None, "out.m4a")
        self.assertNotIn("sidechaincompress", " ".join(cmd))
        self.assertIn("n.mp3", cmd)

    def test_mix_command_with_music_ducks(self):
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as fh:
            music = fh.name
        try:
            cmd = audio_captions.build_mix_command("n.mp3", music, "out.m4a")
            self.assertIn("sidechaincompress", " ".join(cmd))
        finally:
            os.unlink(music)

    def test_silent_narration_fallback(self):
        script = script_generator.build_fallback_script(
            {"title": "The placebo effect"})
        tmp = tempfile.mkdtemp()
        try:
            out = os.path.join(tmp, "narr.mp3")
            with mock.patch.dict(os.environ, {"EDGE_TTS_VOICE": "en-US-AriaNeural"}):
                path, timings = audio_captions.synthesize_narration(script, out)
            self.assertTrue(os.path.exists(path))
            self.assertGreater(os.path.getsize(path), 1000)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestAutoPoster(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        patcher = mock.patch.object(auto_poster, "output_root",
                                    return_value=self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.script = script_generator.build_fallback_script(
            {"title": "The placebo effect"})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_package_output_creates_metadata(self):
        video = os.path.join(self.tmp, "v.mp4")
        thumb = os.path.join(self.tmp, "t.png")
        open(video, "wb").write(b"fake")
        open(thumb, "wb").write(b"fake")
        out_dir, meta = auto_poster.package_output(
            self.script, video, thumb, date_str="2026-12-08")
        self.assertTrue(os.path.exists(os.path.join(out_dir, "video.mp4")))
        self.assertTrue(os.path.exists(os.path.join(out_dir, "thumbnail.png")))
        self.assertTrue(os.path.exists(os.path.join(out_dir, "metadata.json")))
        self.assertIn("youtube_title", meta)
        self.assertIn("#Shorts", meta["youtube_title"])

    def test_post_all_dry_run_never_touches_network(self):
        video = os.path.join(self.tmp, "v.mp4")
        open(video, "wb").write(b"fake-video-bytes")
        out_dir, meta = auto_poster.package_output(
            self.script, video, None, date_str="2026-12-08")
        with mock.patch.dict(os.environ, {"DRY_RUN": "true"}):
            results = auto_poster.post_all(out_dir, meta, video)
        for platform in ("youtube", "tiktok", "instagram"):
            self.assertEqual(results[platform]["status"], "dry-run")

    def test_unconfigured_platforms_report_not_configured(self):
        video = os.path.join(self.tmp, "v.mp4")
        open(video, "wb").write(b"fake-video-bytes")
        out_dir, meta = auto_poster.package_output(
            self.script, video, None, date_str="2026-12-08")
        env = {"DRY_RUN": "false", "ENABLE_YOUTUBE": "true",
               "ENABLE_TIKTOK": "true", "ENABLE_INSTAGRAM": "true"}
        with mock.patch.dict(os.environ, env, clear=False):
            for key in ("YT_TOKEN_B64", "YT_CLIENT_SECRETS_B64",
                        "TIKTOK_ACCESS_TOKEN", "IG_ACCESS_TOKEN"):
                os.environ.pop(key, None)
            # No token.json on disk in this temp repo root either.
            with mock.patch.object(auto_poster, "_load_yt_credentials",
                                  return_value=(None, None)):
                results = auto_poster.post_all(out_dir, meta, video)
        self.assertEqual(results["youtube"]["status"], "not-configured")
        self.assertEqual(results["tiktok"]["status"], "not-configured")
        self.assertEqual(results["instagram"]["status"], "not-configured")


if __name__ == "__main__":
    unittest.main()
