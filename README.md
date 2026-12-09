# Daily Automated 2D Flat Cartoon Shorts Generator & Auto-Poster

A **complete, zero-cost, open-source** Python pipeline that produces one
**9:16 vertical (1080×1920), 35–55 second** flat-cartoon Short every day
and auto-posts it to **YouTube Shorts, TikTok, and Instagram Reels**.

**Niche:** Mind-Bending Psychology, Hidden History & Future Tech Facts —
fast-paced, curiosity-gap explainers with bold flat 2D cartoon visuals,
energetic narration, and kinetic captions.

**Cost: $0.** Every step uses free open-source libraries or free-tier
APIs. No paid subscriptions anywhere. Anything that needs a key has a
free tier and a graceful offline fallback.

---

## How it works

```
Daily cron (08:00 UTC) / manual trigger
  1. trends_and_topics.py   Reddit r/todayilearned + r/psychology,
                            Wikipedia Featured, Google Trends RSS
                            -> topics/queue.json (never repeats a topic)
  2. script_generator.py    Gemini free tier -> Groq free tier ->
                            offline template fallback
                            -> strict JSON: hook + 10-12 beats + loop ending
  3. cartoon_animator.py    Pollinations.ai (no key) -> HF free tier ->
                            Pillow procedural flat-art fallback
                            -> **puppet_animator.py: real 2D puppet
                            characters walk / wave / point / jump over
                            the stills**, camera motion on top, 9:16
  4. audio_captions.py      edge-tts (free Microsoft neural voices)
                            + CC0 music ducked under speech
                            + kinetic captions burned in + .srt export
  5. auto_poster.py         package output/YYYY-MM-DD/<slug>/
                            -> YouTube Shorts / TikTok / Instagram Reels
                            -> Discord/Telegram webhook report
```

## Quick start (local)

```bash
git clone https://github.com/<you>/daily-shorts-generator.git
cd daily-shorts-generator
pip install -r requirements.txt
# ffmpeg is a system dependency:
#   macOS: brew install ffmpeg | Ubuntu: sudo apt install ffmpeg
cp .env.example .env          # fill in the free keys you have (all optional)
python -m src.pipeline --dry-run     # render + package, no uploads
python -m src.pipeline --topic "The placebo effect"
```

Run the tests:

```bash
python -m unittest discover -s tests -v
```

## Project layout

```
.
├── .github/workflows/daily-pipeline.yml   daily cron + manual trigger
├── src/
│   ├── trends_and_topics.py   free trend discovery + dedup queue
│   ├── script_generator.py    LLM script engine + offline fallback
│   ├── cartoon_animator.py    scene images + video render (puppet/stills)
│   ├── puppet_animator.py     real 2D puppet characters + motion language
│   ├── audio_captions.py      edge-tts + ducking + kinetic captions
│   ├── auto_poster.py         YouTube / TikTok / Instagram uploaders
│   └── pipeline.py            orchestrator (python -m src.pipeline)
├── assets/
│   ├── music/                 drop CC0 beats here (ships empty)
│   └── fonts/                 optional OFL display font (DejaVu default)
├── topics/
│   ├── queue.json             discovered topics awaiting use
│   └── history.json           used-topic hashes (never repeats)
├── output/                    daily packages (git-ignored)
└── tests/
    ├── test_pipeline.py       unit tests (no network, no keys)
    └── test_puppet.py         puppet rig / motion / render tests
```

## Free API keys & tokens — step-by-step

Everything below is free. The pipeline works with **none** of them
(offline fallbacks + dry-run posting), but each one you add makes the
output better. Add them as **GitHub repo secrets** (Settings → Secrets
and variables → Actions) for the daily workflow, or to `.env` locally.

### 1. Script generation — Gemini free tier (recommended) or Groq free tier

**Google Gemini (free tier)** — `GEMINI_API_KEY`
1. Go to https://aistudio.google.com/app/apikey
2. Sign in with Google → **Create API key** → copy it.
3. Free tier: generous daily request quota for `gemini-2.0-flash`.

**Groq (free tier)** — `GROQ_API_KEY`
1. Go to https://console.groq.com/keys
2. Sign in → **Create API Key** → copy it.
3. Free tier covers the small daily request volume easily.

If neither key is set, the pipeline uses the built-in offline template
script generator (always schema-valid, just less varied).

### 2. Image generation — Pollinations.ai (no key) + Hugging Face (optional)

**Pollinations.ai** — no key, no account. The pipeline calls
`https://image.pollinations.ai/prompt/...` directly. If it times out,
the Pillow procedural flat-art fallback draws the scene instead.

**Hugging Face Inference free tier** — `HF_API_TOKEN` (optional)
1. https://huggingface.co/settings/tokens → **New token** (read-only).
2. Free tier includes FLUX.1-schnell image inference.

### 3. Voiceover — edge-tts (no key)

No key or account. `edge-tts` uses Microsoft's free neural voices.
Default voice: `en-US-ChristopherNeural` (energetic male);
`en-US-AriaNeural` is the alternate. Set `EDGE_TTS_VOICE` in `.env`
to change it. If edge-tts is unreachable, a silent track of the right
length is generated so the render still completes.

### 4. YouTube Shorts — YouTube Data API v3 (free quota)

Daily quota (10,000 units) covers one Short upload a day easily.

1. https://console.cloud.google.com → create a project → enable
   **YouTube Data API v3** (APIs & Services → Library).
2. **Credentials → Create Credentials → OAuth client ID**
   (Desktop app) → download `client_secrets.json`.
3. Run the OAuth flow once locally to get a refresh token
   (e.g. with `google-auth-oauthlib` or the OAuth Playground) and save
   the resulting authorized-user JSON as `token.json`.
4. In GitHub repo secrets, add:
   - `YT_TOKEN_B64` = base64 of `token.json`
   - `YT_CLIENT_SECRETS_B64` = base64 of `client_secrets.json`
   ```bash
   base64 -w0 token.json
   base64 -w0 client_secrets.json
   ```
   Locally you can also drop `token.json` + `client_secrets.json` in
   the repo root (they are git-ignored).

### 5. TikTok — Content Posting API (free developer app)

1. https://developers.tiktok.com → **My apps → Create an app**
   (Content Posting API product) → get it approved for your account.
2. Complete the OAuth2 flow for your TikTok account with the
   `video.upload` scope and copy the access token.
3. Add repo secret `TIKTOK_ACCESS_TOKEN`.
4. Without a token, the pipeline saves the ready-to-post package and
   reports it — upload it manually from the TikTok app.

### 6. Instagram Reels — Instagram Graph API (free, Meta Developer)

1. https://developers.facebook.com → create an app → add the
   **Instagram Graph API** product.
2. Connect a **Business or Creator** Instagram account and a Facebook
   Page; grant `instagram_basic`, `instagram_content_publish`.
3. Get a long-lived access token (`IG_ACCESS_TOKEN`) and your
   Instagram user ID (`IG_USER_ID`).
4. Instagram pulls the video from a public URL: set `IG_VIDEO_URL` to
   where the finished video is hosted (the workflow artifact, a free
   static host, or a temporary public link). Without it, the package is
   saved for manual posting.

### 7. Notifications — Discord / Telegram webhook (free)

**Discord:** Server Settings → Integrations → Webhooks → New Webhook →
copy URL → `DISCORD_WEBHOOK_URL`.

**Telegram:** message @BotFather → /newbot → copy the token
(`TELEGRAM_BOT_TOKEN`); message the bot once, then get your chat id
from `https://api.telegram.org/bot<TOKEN>/getUpdates`
(`TELEGRAM_CHAT_ID`).

## Daily automation

`.github/workflows/daily-pipeline.yml` runs at **08:00 UTC daily**
plus a manual **Run workflow** button (with optional topic override
and dry-run flag). Each run:

- runs the unit tests first (pipeline stops if they fail),
- generates and posts the day's Short,
- uploads the finished package as an Actions artifact (30-day retention),
- commits the updated `topics/queue.json` + `topics/history.json` so
  topics never repeat across runs,
- sends a Discord/Telegram report with upload links or errors.

## Script format (the contract)

Every script is validated against this schema before rendering:

```json
{
  "topic_slug": "short-kebab-case-slug",
  "hook_type": "paradox | callout | hidden_truth",
  "estimated_duration_sec": 45,
  "metadata": {
    "youtube_title": "Catchy curiosity-gap title under 55 chars #Shorts",
    "tiktok_caption": "Punchy 1-line hook + 4 targeted hashtags",
    "instagram_caption": "2-line micro-story + question + 5 hashtags",
    "tags": ["psychology", "mindblown", "facts", "animation", "didyouknow"]
  },
  "beats": [{
    "beat_number": 1,
    "duration_sec": 3.5,
    "narration": "Spoken line for TTS (10-14 words max).",
    "on_screen_highlight": "2-3 KEY WORDS",
    "camera_motion": "shake_impact",
    "sfx_cue": "whoosh_impact",
    "image_prompt": "Scene + flat 2D vector cartoon illustration, bold clean black outlines, vibrant modern editorial color palette, minimal cel shading, expressive character acting, centered composition with clear margins for 9:16 vertical framing, no text, no watermarks"
  }]
}
```

Retention rules baked into the validator: pattern-interrupt hook in
0–3s (banned openings rejected), 10–12 beats, 105–130 words total,
seamless loop ending (no "follow for more" / "like and subscribe"),
unique scene per beat, house style suffix on every image prompt.

## Puppet animation (real character movement)

Stills with pan/zoom are not animation — so every beat gets a **real
2D puppet character** moving in the foreground, composited over the
scene still. It is 100% programmatic: Pillow draws the character from
flat vector parts (white circular face, thick black outlines, flat
solid colors, thin black line limbs), each part is its own RGBA layer
pivoted on its joint, and a small motion language poses the puppet
frame by frame. Frames are streamed as raw RGB straight into ffmpeg —
no MoviePy needed for this path, no GPU, no paid API.

**How a beat is animated:** `cartoon_animator.render_video` renders
each beat as a puppet segment (`puppet_animator.render_beat_clip`),
then concatenates the segments with ffmpeg. The motion comes from the
beat's action words — `pick_motion_for_beat` scans the narration and
image prompt for walk / wave / point / jump / nod / run / look / slide
/ raise / shake / bounce, and defaults to an idle bob + head tilt when
no action matches. The beat's `camera_motion` (zoom/pan/shake/float)
is applied on top of the puppet motion. If a beat's puppet render
fails, that beat falls back to the Ken Burns stills path — the run
never fails over one beat. Set `DISABLE_PUPPET=1` to render the whole
video as stills.

**Motions:** idle, walk, run, wave, point, nod, shake, jump, bounce,
arm_raise, slide, look. **Expressions** (graphic face swaps, never
lip-sync): neutral, happy, surprised, excited, thinking, worried,
wink — each with its own eye / eyebrow / mouth variants.
**Rigs:** `host` (teal shirt), `scientist` (lab coat + glasses),
`expert` (yellow shirt + glasses). **Props:** pointer, magnifier,
book (held in the front hand).

**How to add a new character rig** — one entry in `RIGS` in
`src/puppet_animator.py`:

```python
"robot": CharacterRig(
    "robot", shirt="#B8B8B8", pants="#2E294E", hair="#FF5D8F",
    hair_style="spiky", shoes="#3EC1D3", glasses=False, detail="stripe"),
```

Fields: `shirt`, `pants`, `hair`, `hair_style` (`spiky` | `short` |
`bun`), `shoes`, `glasses` (True/False), `detail` (`stripe` | `coat` |
`bowtie`), `skin` (default white, per house style). The rig is picked
per beat with `build_choreography(beat, rig_name)`.

**How to add a motion** — write a function in
`src/puppet_animator.py` that takes `(t, duration, pose)` (t in [0,1]
across the beat) and sets joint angles on the pose dict
(`shoulder_l/r`, `elbow_l/r`, `hip_l/r`, `knee_l/r`, `head_tilt`,
`lean`, `bob`, `expression`), then register it:

```python
def _dance(t, dur, pose):
    pose["shoulder_l"] = pose["shoulder_r"] = -120.0
    pose["bob"] = -20 * abs(math.sin(3 * math.pi * t))
    pose["expression"] = "happy"
    return pose

MOTIONS["dance"] = _dance
MOTION_EXPRESSIONS["dance"] = "happy"
# Optional: make beats pick it up automatically:
MOTION_KEYWORDS.append((("dance", "dancing"), "dance"))
```

A beat can also request a motion directly with `"motion": "dance"` in
its JSON, and multi-motion sequences (walk in → wave → surprised) are
choreography lists — see `render_choreography()` and
`tests/test_puppet.py::TestPuppetRender::test_smoke_render_walk_wave_expression`.

**Why not Manim?** Manim is a heavyweight animation framework (LaTeX,
Cairo, a large dependency tree, slow scene builds) that is fragile on
CPU-only GitHub Actions runners and would dominate the daily run's
install time. The puppet system is Pillow + ffmpeg only — dependencies
the pipeline already has.

**Performance:** measured ~0.07–0.12s per frame on a small shared VM
(0.066s/frame on a quiet run, 0.12s/frame under load) — a full 45s
Short renders ~1,300 puppet frames in about 1.5–3 minutes, plus the
ffmpeg concat. The smoke test in `tests/test_puppet.py` prints the
measured seconds-per-frame on every run. The camera move is applied by
ffmpeg (`scale` with `eval=frame` + `crop` — the only combination that
animates a zoom on video; `zoompan` does not advance its zoom state
across video frames, and `crop`/`scale` w/h reject frame variables at
init), so Pillow never does a per-frame resize in the pipeline path.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Images look procedural / flat shapes | Pollinations.ai was unreachable — check network; the Pillow fallback is intentional, not a bug |
| No narration audio | edge-tts needs network; the silent fallback keeps the render going — check connectivity |
| YouTube upload says "not-configured" | Set `YT_TOKEN_B64` + `YT_CLIENT_SECRETS_B64` repo secrets |
| TikTok/Instagram say "not-configured" | Add the tokens above, or post the saved package manually |
| Workflow commits fail | The `GITHUB_TOKEN` needs write permission (default on) — check repo Settings → Actions → General |
| Tests fail on `render_two_beats` | ffmpeg must be installed (`sudo apt install ffmpeg`) |
| Puppet render is slow | Expected: ~0.05–0.10s/frame, ~1–2 min for a full Short. If it is far slower, check the runner CPU; `DISABLE_PUPPET=1` renders stills-only in seconds |
| Video has no moving character | Puppetry is off (`DISABLE_PUPPET=1` set) or the puppet module failed to import — check the render log for `[animator] puppet failed` lines |

## License

MIT — free to use, modify, and run. All generated content is yours.
