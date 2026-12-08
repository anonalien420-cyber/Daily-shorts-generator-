"""Free-tier viral script engine.

Turns a topic into a 40-50s high-retention script in the EXACT JSON schema
from the scriptwriter spec:
  topic_slug, hook_type (paradox | callout | hidden_truth),
  estimated_duration_sec, metadata (youtube_title, tiktok_caption,
  instagram_caption, tags), beats[] with beat_number, duration_sec,
  narration (10-14 words), on_screen_highlight (2-3 words),
  camera_motion, sfx_cue, image_prompt (with the house style suffix).

Backends, in order:
  1. Google Gemini API free tier (GEMINI_API_KEY)
  2. Groq free tier (GROQ_API_KEY)
  3. Offline template fallback (always works, always schema-valid)

Retention rules enforced by validate_script():
  - 0-3s pattern-interrupt hook; banned openings rejected
  - 10-12 beats of ~3-4s, 105-130 words total
  - seamless loop ending (no "follow for more" / "like and subscribe" /
    "thanks for watching"); final beat flows back into Beat 1
  - every beat has a unique scene illustration + house style suffix
"""

import json
import os
import re
import time

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

HOUSE_STYLE = (
    "flat 2D vector cartoon illustration, bold clean black outlines, "
    "vibrant modern editorial color palette, minimal cel shading, "
    "expressive character acting, centered composition with clear margins "
    "for 9:16 vertical framing, no text, no watermarks"
)

CAMERA_MOTIONS = ["zoom_in", "zoom_out", "pan_left", "pan_right",
                  "shake_impact", "float_bob"]
HOOK_TYPES = ["paradox", "callout", "hidden_truth"]
SFX_CUES = ["whoosh_impact", "pop", "clock_tick", "none"]

BANNED_OPENINGS = [
    "did you know", "have you ever wondered", "today we're talking about",
    "today we are talking about", "in this video", "hey guys", "hello",
    "welcome", "hi everyone",
]
BANNED_ENDINGS = [
    "follow for more", "like and subscribe", "thanks for watching",
    "don't forget to subscribe", "smash that like button",
]

GEMINI_URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
              "gemini-2.0-flash:generateContent")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "llama-3.3-70b-versatile"


def slugify(text, max_len=50):
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:max_len].strip("-") or "mind-bending-fact"


def _word_count(text):
    return len((text or "").split())


def _topic_short(title):
    """Two content words from the title, used as the fallback topic token."""
    words = re.findall(r"[A-Za-z][A-Za-z\-']+", (title or ""))
    stop = {"the", "a", "an", "why", "how", "what", "your", "you", "this"}
    content = [w for w in words if w.lower() not in stop]
    picked = (content[:2] or words[:2] or ["brain", "trick"])
    return "the " + " ".join(w.lower() for w in picked)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate_script(script):
    """Return a list of validation errors; empty list means valid."""
    errors = []
    if not isinstance(script, dict):
        return ["script is not a JSON object"]
    for key in ("topic_slug", "hook_type", "estimated_duration_sec",
                "metadata", "beats"):
        if key not in script:
            errors.append(f"missing key: {key}")
    if errors:
        return errors
    if script["hook_type"] not in HOOK_TYPES:
        errors.append(f"hook_type must be one of {HOOK_TYPES}")
    beats = script["beats"]
    if not isinstance(beats, list) or not 10 <= len(beats) <= 12:
        errors.append(f"beats must be a list of 10-12, got {len(beats) if isinstance(beats, list) else type(beats)}")
        return errors
    total_words = 0
    total_dur = 0.0
    for i, beat in enumerate(beats, 1):
        n = beat.get("beat_number")
        if n != i:
            errors.append(f"beat {i}: beat_number should be {i}, got {n}")
        dur = beat.get("duration_sec", 0)
        total_dur += dur if isinstance(dur, (int, float)) else 0
        if not isinstance(dur, (int, float)) or not 2.5 <= dur <= 4.5:
            errors.append(f"beat {i}: duration_sec must be 2.5-4.5, got {dur}")
        narration = beat.get("narration", "")
        wc = _word_count(narration)
        total_words += wc
        if not 8 <= wc <= 16:
            errors.append(f"beat {i}: narration must be 8-16 words, got {wc}")
        if beat.get("camera_motion") not in CAMERA_MOTIONS:
            errors.append(f"beat {i}: bad camera_motion {beat.get('camera_motion')}")
        if beat.get("sfx_cue") not in SFX_CUES:
            errors.append(f"beat {i}: bad sfx_cue {beat.get('sfx_cue')}")
        hl = beat.get("on_screen_highlight", "")
        if not 2 <= _word_count(hl) <= 3:
            errors.append(f"beat {i}: on_screen_highlight must be 2-3 words")
        prompt = beat.get("image_prompt", "")
        if "flat 2D vector cartoon" not in prompt:
            errors.append(f"beat {i}: image_prompt missing house style suffix")
        if "no text" not in prompt.lower():
            errors.append(f"beat {i}: image_prompt must say 'no text'")
    if not 105 <= total_words <= 130:
        errors.append(f"total narration words must be 105-130, got {total_words}")
    if not 35 <= total_dur <= 55:
        errors.append(f"total duration must be 35-55s, got {total_dur:.1f}")
    first = (beats[0].get("narration", "")).lower()
    for banned in BANNED_OPENINGS:
        if first.startswith(banned) or first.lstrip("“\"'").startswith(banned):
            errors.append(f"beat 1 uses banned opening: '{banned}'")
    last = (beats[-1].get("narration", "")).lower()
    for banned in BANNED_ENDINGS:
        if banned in last:
            errors.append(f"final beat uses banned ending: '{banned}'")
    meta = script.get("metadata", {})
    title = meta.get("youtube_title", "")
    if len(title) > 55 or "#Shorts" not in title:
        errors.append("youtube_title must be <=55 chars and include #Shorts")
    tiktok = meta.get("tiktok_caption", "")
    if len(re.findall(r"#\w+", tiktok)) < 4:
        errors.append("tiktok_caption needs at least 4 hashtags")
    insta = meta.get("instagram_caption", "")
    if len(re.findall(r"#\w+", insta)) < 5:
        errors.append("instagram_caption needs at least 5 hashtags")
    if not meta.get("tags"):
        errors.append("metadata.tags must not be empty")
    if abs(script.get("estimated_duration_sec", 0) - total_dur) > 2:
        errors.append("estimated_duration_sec does not match beat durations")
    return errors


# ---------------------------------------------------------------------------
# LLM backends
# ---------------------------------------------------------------------------

def build_llm_prompt(topic):
    title = topic.get("title", "")
    summary = topic.get("summary", "")
    return f"""You are an elite viral short-form video scriptwriter for 9:16 vertical
content (YouTube Shorts, TikTok, Instagram Reels) in the niche
"Mind-Bending Psychology, Hidden History & Future Tech Facts".

TOPIC: {title}
CONTEXT: {summary}

Write a 40-50 second (105-130 words total) animated explainer script with
10-12 distinct visual beats, 3-4 seconds per beat.

RETENTION RULES:
- Beat 1 is a 0-3s pattern-interrupt hook: start immediately in the middle
  of a shocking truth, paradox, or psychological glitch. Use a direct
  callout, a counter-intuitive paradox, or a hidden truth.
- BANNED OPENINGS: "Did you know", "Have you ever wondered",
  "Today we're talking about", "In this video", any greeting.
- Sentences punchy, conversational, under 14 words each. Every beat adds a
  new fact, example, or twist ("But here's where it gets weird...",
  "Even stranger..."). Simple everyday words, active verbs, zero jargon.
- Final beat: NEVER say "Follow for more", "Like and subscribe", or
  "Thanks for watching". End on a sharp realization or open loop whose
  final words flow naturally back into Beat 1's first sentence on replay.

VISUAL DIRECTION (flat 2D cartoon):
- Every beat gets a UNIQUE, varied scene illustration; never repeat a
  background or composition twice in a row. Describe concrete visual
  metaphors.
- Every image_prompt MUST end with this exact suffix:
  "{HOUSE_STYLE}"
- camera_motion must be one of: {CAMERA_MOTIONS}.
- sfx_cue must be one of: {SFX_CUES}.

Return ONLY valid JSON, no markdown fences, matching this schema exactly:
{{
  "topic_slug": "short-kebab-case-slug",
  "hook_type": "paradox | callout | hidden_truth",
  "estimated_duration_sec": 45,
  "metadata": {{
    "youtube_title": "Catchy curiosity-gap title under 55 chars #Shorts",
    "tiktok_caption": "Punchy 1-line hook + 4 targeted hashtags",
    "instagram_caption": "2-line micro-story + call-to-comment question + 5 hashtags",
    "tags": ["psychology", "mindblown", "facts", "animation", "didyouknow"]
  }},
  "beats": [
    {{
      "beat_number": 1,
      "duration_sec": 3.5,
      "narration": "Spoken line for TTS (10-14 words max).",
      "on_screen_highlight": "2-3 KEY WORDS",
      "camera_motion": "shake_impact",
      "sfx_cue": "whoosh_impact",
      "image_prompt": "Detailed scene description + {HOUSE_STYLE}"
    }}
  ]
}}"""


def _strip_fences(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_script_json(raw):
    return json.loads(_strip_fences(raw))


def call_gemini(topic):
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key or requests is None:
        return None
    try:
        resp = requests.post(
            f"{GEMINI_URL}?key={api_key}",
            json={"contents": [{"parts": [{"text": build_llm_prompt(topic)}]}]},
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return _parse_script_json(text)
    except Exception as exc:
        print(f"[script] Gemini failed: {exc}")
        return None


def call_groq(topic):
    api_key = os.environ.get("GROQ_API_KEY", "")
    if not api_key or requests is None:
        return None
    try:
        resp = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": GROQ_MODEL,
                "messages": [{"role": "user", "content": build_llm_prompt(topic)}],
                "response_format": {"type": "json_object"},
                "temperature": 0.9,
            },
            timeout=60,
        )
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        return _parse_script_json(text)
    except Exception as exc:
        print(f"[script] Groq failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Offline template fallback (always schema-valid)
# ---------------------------------------------------------------------------

def build_fallback_script(topic):
    title = topic.get("title", "A mind-bending fact")
    t = _topic_short(title)
    slug = slugify(title)
    scenes = [
        "giant cartoon brain with tiny workers deleting glowing memory orbs",
        "cross-section of a human head with a funnel filtering incoming thoughts",
        "wide-eyed cartoon character noticing a hidden pattern in a busy street",
        "magnifying glass making one tiny effect grow enormous over a city",
        "cartoon scientists in a bright lab pointing at a surprising chart",
        "confident expert in glasses shrugging as the same trick fools him",
        "giant stopwatch over a simple tabletop experiment with zero equipment",
        "cartoon brain at a fork in the road choosing the shortcut over the winding truth path",
        "character surrounded by wallpaper repeating the same pattern everywhere",
        "character trapped inside a circular maze that loops back on itself",
        "character pausing with a finger on the chin, a thought bubble looping back",
    ]
    narrations = [
        f"Your brain hides {t} from you, and here is why.",
        "It all starts with a simple glitch in how your mind filters reality.",
        f"Your brain sees {t} daily, but never tells you.",
        "But here is the weird part: attention makes it even stronger.",
        "Scientists tested this on hundreds of people, and the results shocked everyone.",
        "Even stranger, it works on experts who already know the trick.",
        "One famous experiment proved it in under sixty seconds, with zero equipment.",
        "The reason is simple: your brain loves shortcuts more than truth.",
        f"Once you notice {t}, you will see it everywhere.",
        "Here is the trap: knowing about it never makes it stop.",
        "So next time it happens, remember: your brain is hiding",
    ]
    highlights = [
        "BRAIN HIDES IT", "FILTER GLITCH", "YOU NEVER NOTICE",
        "ATTENTION AMPLIFIES", "SCIENCE SHOCKED", "EXPERTS FOOLED TOO",
        "60 SECOND PROOF", "SHORTCUTS WIN", "SEE IT EVERYWHERE",
        "KNOWING ISN'T ENOUGH", "IT NEVER STOPS",
    ]
    motions = ["shake_impact", "zoom_in", "pan_left", "zoom_out", "float_bob",
               "pan_right", "zoom_in", "shake_impact", "pan_left", "zoom_out",
               "float_bob"]
    sfx = ["whoosh_impact", "none", "pop", "whoosh_impact", "pop", "none",
           "clock_tick", "whoosh_impact", "pop", "none", "clock_tick"]
    durations = [3.5] + [4.0] * 10
    beats = []
    for i in range(11):
        beats.append({
            "beat_number": i + 1,
            "duration_sec": durations[i],
            "narration": narrations[i],
            "on_screen_highlight": highlights[i],
            "camera_motion": motions[i],
            "sfx_cue": sfx[i],
            "image_prompt": f"{scenes[i]}, {HOUSE_STYLE}",
        })
    total = sum(durations)
    short_title = re.sub(r"^(the|a|an|why|how|what)\s+", "", title, flags=re.I).strip()
    yt_title = (short_title[:44].rstrip(" .,:;") + " #Shorts")
    if len(yt_title) > 55:
        yt_title = (short_title[:42].rstrip(" .,:;") + " #Shorts")
    return {
        "topic_slug": slug,
        "hook_type": "callout",
        "estimated_duration_sec": round(total),
        "metadata": {
            "youtube_title": yt_title,
            "tiktok_caption": (
                f"Your brain hides {t} from you. Here's the proof. "
                "#psychology #mindblown #facts #brain"
            ),
            "instagram_caption": (
                f"Your brain has been hiding {t} from you all along.\n"
                "When did you first notice it? Tell me below. "
                "#psychology #mindblown #facts #brain #didyouknow"
            ),
            "tags": ["psychology", "mindblown", "facts", "animation", "didyouknow"],
        },
        "beats": beats,
    }


def generate_script(topic, llm=True):
    """Generate a script for a topic dict. Returns a validated script dict."""
    if llm:
        for backend in (call_gemini, call_groq):
            script = backend(topic)
            if script:
                errors = validate_script(script)
                if not errors:
                    print(f"[script] generated via {backend.__name__}")
                    return script
                print(f"[script] {backend.__name__} output invalid: {errors[:3]}")
    script = build_fallback_script(topic)
    errors = validate_script(script)
    if errors:  # pragma: no cover - fallback is constructed to be valid
        raise RuntimeError(f"fallback script invalid: {errors}")
    print("[script] generated via offline template fallback")
    return script


if __name__ == "__main__":
    import sys
    topic = {"title": sys.argv[1] if len(sys.argv) > 1 else
             "The Baader-Meinhof phenomenon", "summary": ""}
    script = generate_script(topic)
    print(json.dumps(script, indent=2))
