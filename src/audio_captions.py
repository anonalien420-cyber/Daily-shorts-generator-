"""Free TTS voiceover, audio ducking and kinetic captions.

- Narration: edge-tts (free Microsoft neural voices, e.g.
  en-US-ChristopherNeural / en-US-AriaNeural). Word-boundary timings are
  collected from the stream when available, so captions can be truly
  word-by-word. Offline fallback: a silent track of the right length so
  the pipeline never dies for lack of a voice.
- Music: CC0 beats dropped into assets/music/ (the folder ships empty;
  see its README). Mixed under the narration with ffmpeg sidechain
  ducking (voice ducks the music automatically).
- Captions: 2-3 word bold, outlined, color-highlighted kinetic captions
  burned into the center safe zone via an ASS subtitle track + ffmpeg,
  plus a plain .srt export.
"""

import asyncio
import json
import math
import os
import random
import subprocess
import wave

DEFAULT_VOICE = "en-US-ChristopherNeural"
ALT_VOICE = "en-US-AriaNeural"
MUSIC_VOLUME = 0.18  # music level under ducking
HIGHLIGHT_COLOR = "FFD23F"  # yellow highlight for key words (ASS BGR: FFFF00-ish)
CAPTION_FONT = "DejaVu Sans"

# Timings are computed from the narration text when edge-tts word
# boundaries are unavailable: words are spread evenly across each beat.
WORDS_PER_MINUTE = 160


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def assets_dir():
    return os.path.join(repo_root(), "assets")


def format_timestamp(seconds):
    """SRT timestamp: HH:MM:SS,mmm"""
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_ass_time(seconds):
    """ASS timestamp: H:MM:SS.cc"""
    cs = int(round(seconds * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def chunk_words(words, size=3):
    """Split a word list into 2-3 word caption chunks."""
    chunks = []
    i = 0
    while i < len(words):
        take = size if len(words) - i > size else len(words) - i
        if len(words) - i == size + 1:  # avoid a 1-word orphan chunk
            take = 2
        chunks.append(words[i:i + take])
        i += take
    return chunks


def beat_word_timings(beats):
    """Approximate per-word (start, end) timings for every beat.

    Words are spread evenly across the beat duration. Returns a list of
    (start_sec, end_sec, word) tuples for the whole script.
    """
    timings = []
    t = 0.0
    for beat in beats:
        dur = float(beat.get("duration_sec", 4.0))
        words = (beat.get("narration", "")).split()
        if words:
            per_word = dur / len(words)
            for j, word in enumerate(words):
                timings.append((t + j * per_word, t + (j + 1) * per_word, word))
        t += dur
    return timings


def build_srt(beats, word_timings=None):
    """Build SRT text: 2-3 word chunks, one entry per chunk."""
    if word_timings is None:
        word_timings = beat_word_timings(beats)
    entries = []
    idx = 1
    i = 0
    while i < len(word_timings):
        chunk = word_timings[i:i + 3]
        if len(word_timings) - i == 4:  # avoid 1-word orphan
            chunk = word_timings[i:i + 2]
        start = format_timestamp(chunk[0][0])
        end = format_timestamp(chunk[-1][1])
        text = " ".join(w for _, _, w in chunk)
        entries.append(f"{idx}\n{start} --> {end}\n{text}\n")
        idx += 1
        i += len(chunk)
    return "\n".join(entries)


def build_ass(beats, word_timings=None, font=CAPTION_FONT):
    """Build an ASS subtitle file for kinetic captions.

    Bold white text, thick black outline, highlight words in yellow.
    Centered in the middle third of the frame (safe zone for 9:16).
    """
    if word_timings is None:
        word_timings = beat_word_timings(beats)
    highlight_words = set()
    for beat in beats:
        for w in (beat.get("on_screen_highlight", "")).split():
            highlight_words.add(w.strip(",.!?").upper())
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Caption,{font},72,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,4,0,2,80,80,700,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n"
    )
    events = []
    i = 0
    while i < len(word_timings):
        chunk = word_timings[i:i + 3]
        if len(word_timings) - i == 4:
            chunk = word_timings[i:i + 2]
        start = format_ass_time(chunk[0][0])
        end = format_ass_time(chunk[-1][1])
        parts = []
        for _, _, word in chunk:
            clean = word.strip(",.!?").upper()
            if clean in highlight_words:
                parts.append(f"{{\\c&H00{HIGHLIGHT_COLOR[::-1]}&}}{word}{{\\c&H00FFFFFF&}}")
            else:
                parts.append(word)
        text = " ".join(parts)
        events.append(f"Dialogue: 0,{start},{end},Caption,,0,0,0,,{text}")
        i += len(chunk)
    return header + "\n".join(events) + "\n"


def _silent_wav(path, duration_sec, sample_rate=24000):
    """Write a silent WAV of the given length (offline TTS fallback)."""
    n_frames = int(duration_sec * sample_rate)
    with wave.open(path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * n_frames)
    return path


def _edge_tts_sync(text, voice, out_path):
    """Run edge-tts in its own event loop; returns (ok, word_boundaries)."""
    import edge_tts

    boundaries = []

    async def _run():
        communicate = edge_tts.Communicate(text, voice)
        with open(out_path, "wb") as fh:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    fh.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    boundaries.append((chunk["offset"] / 10_000_000,
                                       chunk["duration"] / 10_000_000,
                                       chunk["text"]))

    asyncio.run(_run())
    return bool(boundaries)


def synthesize_narration(script, out_path, voice=None):
    """Generate narration audio for a script.

    Returns (audio_path, word_timings_or_None). Falls back to a silent
    track of the script's total duration when edge-tts is unavailable.
    """
    voice = voice or os.environ.get("EDGE_TTS_VOICE", DEFAULT_VOICE)
    total_dur = sum(float(b.get("duration_sec", 4.0)) for b in script["beats"])
    text = " ".join(b.get("narration", "") for b in script["beats"])
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    try:
        import edge_tts  # noqa: F401
        boundaries = _edge_tts_sync(text, voice, out_path)
        if os.path.exists(out_path) and os.path.getsize(out_path) > 1024:
            print(f"[audio] narration via edge-tts ({voice}): {out_path}")
            timings = None
            if boundaries:
                timings = [(s, s + d, w) for s, d, w in boundaries]
            return out_path, timings
        raise RuntimeError("edge-tts produced no audio")
    except Exception as exc:
        print(f"[audio] edge-tts failed ({exc}); using silent fallback track")
        _silent_wav(out_path, total_dur)
        return out_path, None


def find_music():
    """Pick a random CC0 track from assets/music/ (mp3/wav/ogg)."""
    music_dir = os.path.join(assets_dir(), "music")
    if not os.path.isdir(music_dir):
        return None
    tracks = [os.path.join(music_dir, f) for f in os.listdir(music_dir)
              if f.lower().endswith((".mp3", ".wav", ".ogg", ".m4a"))]
    return random.choice(tracks) if tracks else None


def build_mix_command(narration, music, out_path):
    """ffmpeg command mixing narration + ducked music (or narration only)."""
    if music and os.path.exists(music):
        # sidechaincompress: the narration ducks the music under speech.
        filt = (
            "[1:a]volume=0.35,apad[bg];"
            "[0:a][bg]sidechaincompress=threshold=0.03:ratio=8:"
            "attack=20:release=250:makeup=2[mix]"
        )
        return ["ffmpeg", "-y", "-i", narration, "-i", music,
                "-filter_complex", filt, "-map", "[mix]",
                "-c:a", "aac", "-b:a", "192k", "-shortest", out_path]
    return ["ffmpeg", "-y", "-i", narration,
            "-c:a", "aac", "-b:a", "192k", out_path]


def mix_audio(narration, music, out_path):
    cmd = build_mix_command(narration, music, out_path)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if result.returncode != 0:
        print(result.stderr[-1500:])
        raise RuntimeError("audio mix failed")
    return out_path


def burn_captions(video_path, ass_path, out_path):
    """Burn ASS captions into the video (center safe zone)."""
    fontsdir = os.path.join(assets_dir(), "fonts")
    vf = f"ass={ass_path}"
    if os.path.isdir(fontsdir):
        vf = f"ass={ass_path}:fontsdir={fontsdir}"
    cmd = ["ffmpeg", "-y", "-i", video_path, "-vf", vf,
           "-c:a", "copy", "-c:v", "libx264", "-pix_fmt", "yuv420p", out_path]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        print(result.stderr[-1500:])
        raise RuntimeError("caption burn failed")
    return out_path


if __name__ == "__main__":
    import sys
    from script_generator import build_fallback_script
    script = build_fallback_script({"title": sys.argv[1] if len(sys.argv) > 1
                                    else "The Baader-Meinhof phenomenon"})
    print(build_srt(script["beats"])[:600])
