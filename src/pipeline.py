"""Daily pipeline orchestrator.

One run = one Short:
  1. trends_and_topics: refresh the queue, pick the next unused topic
  2. script_generator: topic -> validated JSON script (LLM or fallback)
  3. cartoon_animator: one flat-cartoon image per beat -> animated video
  4. audio_captions: edge-tts narration + ducked music + kinetic captions
  5. auto_poster: package into output/YYYY-MM-DD/<slug>/ and post

Every stage degrades gracefully: offline fallbacks for topics/scripts/
images/audio, dry-run posting when a platform is not configured. The run
only hard-fails when no video can be rendered at all.

Usage:
    python -m src.pipeline                 # full daily run
    python -m src.pipeline --dry-run       # render + package, no uploads
    python -m src.pipeline --topic "The placebo effect"
    python -m src.pipeline --skip-post     # render + package only
"""

import argparse
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import audio_captions, auto_poster, cartoon_animator  # noqa: E402
from src import script_generator, trends_and_topics  # noqa: E402


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(topic_title=None, dry_run=False, skip_post=False, date_str=None):
    date_str = date_str or time.strftime("%Y-%m-%d", time.gmtime())
    if dry_run:
        os.environ["DRY_RUN"] = "true"

    # 1. Topic -------------------------------------------------------------
    if topic_title:
        topic = {"title": topic_title, "source": "manual", "url": "", "summary": ""}
        trends_and_topics.mark_used(topic_title)
    else:
        trends_and_topics.refresh_queue()
        topic = trends_and_topics.pick_next_topic()
    log(f"Topic: {topic['title']} (source: {topic.get('source', '?')})")

    work_dir = os.path.join(repo_root(), "output", date_str, "work")
    os.makedirs(work_dir, exist_ok=True)

    # 2. Script ------------------------------------------------------------
    script = script_generator.generate_script(topic)
    script_path = os.path.join(work_dir, "script.json")
    with open(script_path, "w", encoding="utf-8") as fh:
        json.dump(script, fh, indent=2, ensure_ascii=False)
    log(f"Script: {script['topic_slug']} — {script['estimated_duration_sec']}s, "
        f"{len(script['beats'])} beats")

    # 3. Images ------------------------------------------------------------
    images_dir = os.path.join(work_dir, "images")
    images = cartoon_animator.generate_beat_images(script, images_dir)
    log(f"Images: {len(images)} beat images ready")

    # 4. Audio -------------------------------------------------------------
    narration_path = os.path.join(work_dir, "narration.mp3")
    narration_path, word_timings = audio_captions.synthesize_narration(
        script, narration_path)
    music = audio_captions.find_music()
    mixed_path = os.path.join(work_dir, "audio_mix.m4a")
    try:
        audio_captions.mix_audio(narration_path, music, mixed_path)
        log(f"Audio: mixed (music: {music or 'none'})")
    except Exception as exc:
        log(f"Audio mix failed ({exc}); using narration only")
        mixed_path = narration_path

    # 5. Video -------------------------------------------------------------
    raw_video = os.path.join(work_dir, "video_raw.mp4")
    cartoon_animator.render_video(images, script["beats"], mixed_path, raw_video)
    log(f"Video rendered: {raw_video}")

    # 6. Captions ----------------------------------------------------------
    srt_path = os.path.join(work_dir, "captions.srt")
    ass_path = os.path.join(work_dir, "captions.ass")
    timings = word_timings or audio_captions.beat_word_timings(script["beats"])
    with open(srt_path, "w", encoding="utf-8") as fh:
        fh.write(audio_captions.build_srt(script["beats"], timings))
    with open(ass_path, "w", encoding="utf-8") as fh:
        fh.write(audio_captions.build_ass(script["beats"], timings))
    final_video = os.path.join(work_dir, "video.mp4")
    try:
        audio_captions.burn_captions(raw_video, ass_path, final_video)
        log("Captions burned in")
    except Exception as exc:
        log(f"Caption burn failed ({exc}); using video without burned captions")
        final_video = raw_video

    # 7. Thumbnail + package ----------------------------------------------
    thumb_path = os.path.join(work_dir, "thumbnail.png")
    cartoon_animator.make_thumbnail(images[0], thumb_path)
    out_dir, metadata = auto_poster.package_output(
        script, final_video, thumb_path, date_str=date_str)
    for extra in ("script.json", "captions.srt"):
        src = os.path.join(work_dir, extra)
        if os.path.exists(src):
            import shutil
            shutil.copyfile(src, os.path.join(out_dir, extra))

    # 8. Post ---------------------------------------------------------------
    results = {}
    if not skip_post:
        results = auto_poster.post_all(out_dir, metadata, os.path.join(out_dir, "video.mp4"))
    else:
        log("Posting skipped (--skip-post)")

    log(f"DONE: {out_dir}")
    return {"out_dir": out_dir, "script": script, "results": results}


def main():
    parser = argparse.ArgumentParser(description="Daily Shorts pipeline")
    parser.add_argument("--topic", default=None, help="Override topic title")
    parser.add_argument("--dry-run", action="store_true",
                        help="Render and package, but do not upload")
    parser.add_argument("--skip-post", action="store_true",
                        help="Render and package only")
    parser.add_argument("--date", default=None, help="Output date YYYY-MM-DD")
    args = parser.parse_args()
    try:
        result = run(topic_title=args.topic, dry_run=args.dry_run,
                     skip_post=args.skip_post, date_str=args.date)
        print(json.dumps({"status": "ok", "out_dir": result["out_dir"],
                          "results": result["results"]}, indent=2))
        return 0
    except Exception:
        traceback.print_exc()
        try:
            auto_poster.notify_webhook(
                "Daily Shorts pipeline FAILED:\n" + traceback.format_exc()[-1500:])
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
