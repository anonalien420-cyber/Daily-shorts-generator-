"""Free-tier multi-platform auto-poster.

Packages each day's output into output/YYYY-MM-DD/<slug>/:
  video.mp4, thumbnail.png, metadata.json

Modular, toggleable uploaders via .env flags:
  ENABLE_YOUTUBE=true   YouTube Data API v3 (free daily quota)
  ENABLE_TIKTOK=true    TikTok Content Posting API (Direct Post)
  ENABLE_INSTAGRAM=true Instagram Graph API (Reels container publish)

Rules:
- Dry-run when a platform is not configured: the ready-to-post package
  is saved and the run reports it instead of failing the pipeline.
- A platform failure never kills the run: it is logged, reported via
  webhook, and the other platforms continue.
- YouTube privacy is PUBLIC for Shorts by design of this channel
  (the user asked for auto-posting); every upload is logged with its URL.
"""

import base64
import json
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

YOUTUBE_CATEGORY_EDUCATION = "27"
YOUTUBE_UPLOAD_URL = ("https://www.googleapis.com/upload/youtube/v3/videos"
                      "?uploadType=resumable&part=snippet,status")
TIKTOK_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
IG_GRAPH_BASE = "https://graph.facebook.com/v19.0"
CHUNK = 8 * 1024 * 1024


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def output_root():
    return os.path.join(repo_root(), "output")


def _env_flag(name, default=False):
    return os.environ.get(name, "true" if default else "false").lower() == "true"


# ---------------------------------------------------------------------------
# Packaging
# ---------------------------------------------------------------------------

def package_output(script, video_path, thumbnail_path, date_str=None):
    """Copy artefacts into output/YYYY-MM-DD/<slug>/ and write metadata.json."""
    date_str = date_str or time.strftime("%Y-%m-%d", time.gmtime())
    slug = script["topic_slug"]
    out_dir = os.path.join(output_root(), date_str, slug)
    os.makedirs(out_dir, exist_ok=True)
    dest_video = os.path.join(out_dir, "video.mp4")
    dest_thumb = os.path.join(out_dir, "thumbnail.png")
    if video_path and os.path.exists(video_path) and video_path != dest_video:
        shutil.copyfile(video_path, dest_video)
    if thumbnail_path and os.path.exists(thumbnail_path) and thumbnail_path != dest_thumb:
        shutil.copyfile(thumbnail_path, dest_thumb)
    meta = script.get("metadata", {})
    metadata = {
        "date": date_str,
        "topic_slug": slug,
        "hook_type": script.get("hook_type"),
        "estimated_duration_sec": script.get("estimated_duration_sec"),
        "youtube_title": meta.get("youtube_title"),
        "youtube_description": (
            f"{meta.get('youtube_title', '')}\n\n"
            "A mind-bending fact, animated. #Shorts\n\n"
            "#psychology #history #futuretech #mindblown #facts"
        ),
        "tiktok_caption": meta.get("tiktok_caption"),
        "instagram_caption": meta.get("instagram_caption"),
        "tags": meta.get("tags", []),
        "beats": script.get("beats", []),
        "platforms": {},
    }
    with open(os.path.join(out_dir, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump(metadata, fh, indent=2, ensure_ascii=False)
    print(f"[poster] packaged: {out_dir}")
    return out_dir, metadata


def _save_metadata(out_dir, metadata):
    with open(os.path.join(out_dir, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump(metadata, fh, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Webhook notifier
# ---------------------------------------------------------------------------

def notify_webhook(message):
    """Send a status message to Discord and/or Telegram webhooks (if set)."""
    sent = []
    if not requests:
        return sent
    discord_url = os.environ.get("DISCORD_WEBHOOK_URL", "")
    if discord_url:
        try:
            resp = requests.post(discord_url, json={"content": message[:1900]}, timeout=15)
            sent.append(("discord", resp.status_code))
        except Exception as exc:
            print(f"[notify] discord failed: {exc}")
    bot = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if bot and chat:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{bot}/sendMessage",
                json={"chat_id": chat, "text": message[:4000]}, timeout=15)
            sent.append(("telegram", resp.status_code))
        except Exception as exc:
            print(f"[notify] telegram failed: {exc}")
    return sent


# ---------------------------------------------------------------------------
# YouTube Shorts (Data API v3)
# ---------------------------------------------------------------------------

def _decode_b64_secret(name, out_path):
    value = os.environ.get(name)
    if not value:
        return False
    with open(out_path, "wb") as fh:
        fh.write(base64.b64decode(value))
    return True


def _refresh_yt_token(token, secrets):
    client = secrets.get("installed") or secrets.get("web") or {}
    data = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "refresh_token": token["refresh_token"],
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data)
    with urllib.request.urlopen(req) as resp:
        fresh = json.load(resp)
    token["access_token"] = fresh["access_token"]
    with open(os.path.join(repo_root(), "token.json"), "w", encoding="utf-8") as fh:
        json.dump(token, fh)
    return token["access_token"]


def _youtube_resumable_upload(access_token, video, title, description, tags):
    """Direct resumable upload (urllib only) — no googleapiclient needed."""
    meta = {"snippet": {"title": title, "description": description,
                        "categoryId": YOUTUBE_CATEGORY_EDUCATION, "tags": tags},
            "status": {"privacyStatus": "public"}}
    size = os.path.getsize(video)
    init = urllib.request.Request(
        YOUTUBE_UPLOAD_URL, data=json.dumps(meta).encode(),
        headers={"Authorization": f"Bearer {access_token}",
                 "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Type": "video/mp4",
                 "X-Upload-Content-Length": str(size)}, method="POST")
    with urllib.request.urlopen(init) as resp:
        session_url = resp.headers["Location"]
    uploaded = 0
    with open(video, "rb") as fh:
        while uploaded < size:
            chunk = fh.read(CHUNK)
            end = uploaded + len(chunk) - 1
            req = urllib.request.Request(
                session_url, data=chunk, method="PUT",
                headers={"Content-Type": "video/mp4",
                         "Content-Length": str(len(chunk)),
                         "Content-Range": f"bytes {uploaded}-{end}/{size}"})
            try:
                with urllib.request.urlopen(req) as resp:
                    result = json.load(resp)
            except urllib.error.HTTPError as exc:
                if exc.code == 308:
                    received = exc.headers.get("Range", "")
                    uploaded = int(received.split("-")[1]) + 1 if received else uploaded
                    fh.seek(uploaded)
                    continue
                raise
            uploaded = size
    return result["id"]


def _load_yt_credentials():
    root = repo_root()
    _decode_b64_secret("YT_TOKEN_B64", os.path.join(root, "token.json"))
    _decode_b64_secret("YT_CLIENT_SECRETS_B64", os.path.join(root, "client_secrets.json"))
    token_path = os.path.join(root, "token.json")
    secrets_path = os.path.join(root, "client_secrets.json")
    if not os.path.exists(token_path) or not os.path.exists(secrets_path):
        return None, None
    with open(token_path, encoding="utf-8") as fh:
        token = json.load(fh)
    with open(secrets_path, encoding="utf-8") as fh:
        secrets = json.load(fh)
    return token, secrets


def upload_youtube(video_path, metadata):
    """Upload a Short. Returns (status, detail)."""
    if not _env_flag("ENABLE_YOUTUBE", True):
        return "skipped", "ENABLE_YOUTUBE=false"
    title = metadata["youtube_title"]
    description = metadata["youtube_description"]
    tags = metadata.get("tags", [])
    if os.environ.get("DRY_RUN") == "true":
        return "dry-run", f"would upload '{title}' ({os.path.getsize(video_path)} bytes)"
    token, secrets = _load_yt_credentials()
    if not token:
        return "not-configured", ("no YouTube OAuth token — set YT_TOKEN_B64 and "
                                  "YT_CLIENT_SECRETS_B64 repo secrets; package saved")
    try:
        access_token = _refresh_yt_token(token, secrets)
        # Prefer the official client when installed; else direct upload.
        try:
            from googleapiclient.discovery import build
            from googleapiclient.http import MediaFileUpload
            from google.oauth2.credentials import Credentials
            creds = Credentials(token["access_token"],
                                refresh_token=token["refresh_token"],
                                client_id=secrets.get("installed", {}).get("client_id"),
                                client_secret=secrets.get("installed", {}).get("client_secret"),
                                token_uri="https://oauth2.googleapis.com/token")
            youtube = build("youtube", "v3", credentials=creds)
            body = {"snippet": {"title": title, "description": description,
                                "categoryId": YOUTUBE_CATEGORY_EDUCATION, "tags": tags},
                    "status": {"privacyStatus": "public"}}
            request = youtube.videos().insert(
                part="snippet,status", body=body,
                media_body=MediaFileUpload(video_path, mimetype="video/mp4",
                                           resumable=True, chunksize=CHUNK))
            response = None
            while response is None:
                _, response = request.next_chunk()
            video_id = response["id"]
        except ImportError:
            video_id = _youtube_resumable_upload(access_token, video_path,
                                                 title, description, tags)
        url = f"https://www.youtube.com/shorts/{video_id}"
        print(f"[poster] YouTube uploaded: {url}")
        return "uploaded", url
    except Exception as exc:
        return "failed", f"YouTube upload error: {exc}"


# ---------------------------------------------------------------------------
# TikTok Content Posting API
# ---------------------------------------------------------------------------

def upload_tiktok(video_path, metadata):
    """Direct Post via the TikTok Content Posting API.

    Falls back to the ready-to-post package when no token is configured.
    """
    if not _env_flag("ENABLE_TIKTOK", True):
        return "skipped", "ENABLE_TIKTOK=false"
    token = os.environ.get("TIKTOK_ACCESS_TOKEN", "")
    caption = metadata.get("tiktok_caption", "")
    if os.environ.get("DRY_RUN") == "true":
        return "dry-run", f"would post to TikTok: '{caption[:80]}'"
    if not token or requests is None:
        return "not-configured", ("no TIKTOK_ACCESS_TOKEN — package saved at "
                                  "output/<date>/<slug>/ for manual posting")
    try:
        size = os.path.getsize(video_path)
        init = requests.post(
            TIKTOK_INIT_URL,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json; charset=UTF-8"},
            json={"post_info": {"title": caption[:2200],
                                "privacy_level": "PUBLIC_TO_EVERYONE",
                                "disable_duet": False, "disable_comment": False,
                                "disable_stitch": False},
                  "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                                  "chunk_size": CHUNK, "total_chunk_count": max(1, -(-size // CHUNK))}},
            timeout=30)
        init.raise_for_status()
        data = init.json()["data"]
        upload_url = data["upload_url"]
        # Chunked PUT upload.
        with open(video_path, "rb") as fh:
            for i in range(max(1, -(-size // CHUNK))):
                chunk = fh.read(CHUNK)
                resp = requests.put(
                    upload_url,
                    headers={"Content-Type": "video/mp4",
                             "Content-Range": f"bytes {i * CHUNK}-{i * CHUNK + len(chunk) - 1}/{size}"},
                    data=chunk, timeout=120)
                resp.raise_for_status()
        publish_id = data["publish_id"]
        print(f"[poster] TikTok Direct Post accepted, publish_id={publish_id}")
        return "uploaded", f"TikTok publish_id={publish_id}"
    except Exception as exc:
        return "failed", f"TikTok post error: {exc}"


# ---------------------------------------------------------------------------
# Instagram Reels (Graph API)
# ---------------------------------------------------------------------------

def upload_instagram(video_path, metadata):
    """Reels container publish flow (Business/Creator accounts).

    Needs a publicly accessible video URL (IG_VIDEO_URL) — Instagram pulls
    the video from that URL. Without one, the package is saved for manual
    posting and the run reports it.
    """
    if not _env_flag("ENABLE_INSTAGRAM", True):
        return "skipped", "ENABLE_INSTAGRAM=false"
    token = os.environ.get("IG_ACCESS_TOKEN", "")
    user_id = os.environ.get("IG_USER_ID", "")
    video_url = os.environ.get("IG_VIDEO_URL", "")
    caption = metadata.get("instagram_caption", "")
    if os.environ.get("DRY_RUN") == "true":
        return "dry-run", f"would publish Reel: '{caption[:80]}'"
    if not (token and user_id and video_url) or requests is None:
        missing = [n for n, v in (("IG_ACCESS_TOKEN", token), ("IG_USER_ID", user_id),
                                  ("IG_VIDEO_URL", video_url)) if not v]
        return "not-configured", (f"missing {', '.join(missing)} — package saved at "
                                  "output/<date>/<slug>/ for manual posting")
    try:
        create = requests.post(
            f"{IG_GRAPH_BASE}/{user_id}/media",
            data={"media_type": "REELS", "video_url": video_url,
                  "caption": caption, "access_token": token}, timeout=60)
        create.raise_for_status()
        creation_id = create.json()["id"]
        # Poll until the container is ready, then publish.
        for _ in range(20):
            status = requests.get(
                f"{IG_GRAPH_BASE}/{creation_id}",
                params={"fields": "status_code", "access_token": token}, timeout=30)
            if status.json().get("status_code") == "FINISHED":
                break
            time.sleep(10)
        publish = requests.post(
            f"{IG_GRAPH_BASE}/{user_id}/media_publish",
            data={"creation_id": creation_id, "access_token": token}, timeout=60)
        publish.raise_for_status()
        media_id = publish.json()["id"]
        url = f"https://www.instagram.com/reel/{media_id}/"
        print(f"[poster] Instagram Reel published: {url}")
        return "uploaded", url
    except Exception as exc:
        return "failed", f"Instagram publish error: {exc}"


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def post_all(out_dir, metadata, video_path):
    """Run every enabled uploader. Never raises — returns status dict."""
    results = {}
    for name, fn in (("youtube", upload_youtube),
                     ("tiktok", upload_tiktok),
                     ("instagram", upload_instagram)):
        try:
            status, detail = fn(video_path, metadata)
        except Exception as exc:  # a platform must never kill the run
            status, detail = "failed", f"{name} error: {exc}"
        results[name] = {"status": status, "detail": detail}
        print(f"[poster] {name}: {status} — {detail}")
    metadata["platforms"] = results
    _save_metadata(out_dir, metadata)
    lines = [f"Daily Short: {metadata.get('youtube_title', '')}"]
    for name, res in results.items():
        lines.append(f"- {name}: {res['status']} — {res['detail']}")
    notify_webhook("\n".join(lines))
    return results


if __name__ == "__main__":
    import sys
    video = sys.argv[1] if len(sys.argv) > 1 else "output/video.mp4"
    meta = {"youtube_title": "Test #Shorts",
            "youtube_description": "Test",
            "tiktok_caption": "Test #a #b #c #d",
            "instagram_caption": "Test #a #b #c #d #e",
            "tags": ["test"]}
    print(post_all("output", meta, video) if os.path.exists(video)
          else "no video file; nothing to post")
