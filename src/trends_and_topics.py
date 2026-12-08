"""Trending topic discovery and queue management.

Free, no-key sources only:
  - Reddit JSON feeds: r/todayilearned, r/psychology (public JSON, no key)
  - Wikipedia Featured content / Current Events API (no key)
  - Google Trends daily RSS (no key)

Candidates are stored in topics/queue.json. Used topic hashes are logged
in topics/history.json so a topic is never repeated.

All network access is best-effort with short timeouts: if every source is
unreachable the queue simply keeps whatever it already has, and the
pipeline falls back to a built-in evergreen topic list.
"""

import hashlib
import json
import os
import random
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

try:
    import requests
except ImportError:  # pragma: no cover - requests is in requirements.txt
    requests = None

HEADERS = {"User-Agent": "daily-shorts-generator/1.0 (open-source research bot)"}
REQUEST_TIMEOUT = 12

REDDIT_SUBREDDITS = ["todayilearned", "psychology"]
WIKIPEDIA_FEATURED_URL = (
    "https://api.wikimedia.org/feed/v1/wikipedia/en/featured/{date}"
)
GOOGLE_TRENDS_RSS = "https://trends.google.com/trends/trendingsearches/daily/rss?geo=US"

# Evergreen fallback topics in the niche, used only when every live source
# fails. They still go through the same dedup history, so they never repeat.
EVERGREEN_TOPICS = [
    {"title": "The Baader-Meinhof phenomenon: why you suddenly notice something everywhere",
     "source": "evergreen", "url": "", "summary": "Frequency illusion explained."},
    {"title": "The placebo effect: how belief alone can change the body",
     "source": "evergreen", "url": "", "summary": "Expectation changes real physiology."},
    {"title": "The Library of Alexandria: what was actually lost",
     "source": "evergreen", "url": "", "summary": "History's most famous lost library."},
    {"title": "Why your brain remembers embarrassing moments for decades",
     "source": "evergreen", "url": "", "summary": "Negativity bias and flashbulb memory."},
    {"title": "The Voynich manuscript: the book nobody can read",
     "source": "evergreen", "url": "", "summary": "A 600-year-old undeciphered mystery."},
    {"title": "The Dunning-Kruger effect: why beginners overestimate themselves",
     "source": "evergreen", "url": "", "summary": "Confidence vs competence curve."},
    {"title": "The Antikythera mechanism: an ancient Greek computer",
     "source": "evergreen", "url": "", "summary": "2,000-year-old analog computer."},
    {"title": "Why time feels faster as you get older",
     "source": "evergreen", "url": "", "summary": "Novelty, routine, and memory compression."},
    {"title": "The Stroop effect: why your brain stumbles on mismatched words",
     "source": "evergreen", "url": "", "summary": "Reading vs colour naming conflict."},
    {"title": "How the first computer bug was a real moth",
     "source": "evergreen", "url": "", "summary": "Grace Hopper and the Harvard Mark II."},
]


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def topics_dir():
    return os.path.join(repo_root(), "topics")


def queue_path():
    return os.path.join(topics_dir(), "queue.json")


def history_path():
    return os.path.join(topics_dir(), "history.json")


def topic_hash(text):
    """Stable hash used for dedup. Normalise case/whitespace/punctuation."""
    norm = re.sub(r"[^a-z0-9 ]", "", (text or "").lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def load_queue():
    return _load_json(queue_path(), [])


def save_queue(queue):
    _save_json(queue_path(), queue)


def load_history():
    data = _load_json(history_path(), {})
    if isinstance(data, list):  # tolerate the old list format
        return {"used_hashes": data}
    return data


def save_history(history):
    _save_json(history_path(), history)


def is_used(text, history=None):
    history = history if history is not None else load_history()
    return topic_hash(text) in set(history.get("used_hashes", []))


def mark_used(text, history=None):
    history = history if history is not None else load_history()
    used = set(history.get("used_hashes", []))
    used.add(topic_hash(text))
    history["used_hashes"] = sorted(used)
    history["last_used"] = {"topic": text, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    save_history(history)
    return history


def _get_json(url):
    if requests is None:
        return None
    try:
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:  # network down, rate limited, bad JSON, ...
        print(f"[trends] fetch failed {url}: {exc}")
        return None


def _get_text(url):
    if requests is None:
        return None
    try:
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        return resp.text
    except Exception as exc:
        print(f"[trends] fetch failed {url}: {exc}")
        return None


def fetch_reddit(subreddit, limit=10):
    """Top posts of the day from a subreddit's public JSON feed."""
    url = f"https://www.reddit.com/r/{subreddit}/top.json?t=day&limit={limit}"
    data = _get_json(url)
    topics = []
    if not data:
        return topics
    for child in data.get("data", {}).get("children", []):
        post = child.get("data", {})
        title = (post.get("title") or "").strip()
        if len(title) < 25 or post.get("over_18"):
            continue
        topics.append({
            "title": re.sub(r"^TIL ", "", title),
            "source": f"reddit r/{subreddit}",
            "url": "https://www.reddit.com" + post.get("permalink", ""),
            "summary": (post.get("selftext") or "")[:300],
        })
    return topics


def fetch_wikipedia_featured():
    """Today's Wikipedia featured article + 'on this day' events."""
    today = time.strftime("%Y/%m/%d", time.gmtime())
    data = _get_json(WIKIPEDIA_FEATURED_URL.format(date=today))
    topics = []
    if not data:
        return topics
    tfa = data.get("tfa") or {}
    if tfa.get("title"):
        topics.append({
            "title": tfa.get("displaytitle") or tfa["title"],
            "source": "wikipedia featured",
            "url": (tfa.get("content_urls") or {}).get("desktop", {}).get("page", ""),
            "summary": (tfa.get("extract") or "")[:300],
        })
    for event in (data.get("onthisday") or [])[:5]:
        text = (event.get("text") or "").strip()
        if len(text) < 25:
            continue
        year = event.get("year")
        title = f"{text} ({year})" if year else text
        topics.append({
            "title": title,
            "source": "wikipedia on-this-day",
            "url": "",
            "summary": text,
        })
    return topics


def fetch_google_trends_rss():
    """Google Trends daily trending searches (US) via public RSS."""
    text = _get_text(GOOGLE_TRENDS_RSS)
    topics = []
    if not text:
        return topics
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        print(f"[trends] RSS parse failed: {exc}")
        return topics
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        if len(title) < 3:
            continue
        desc = (item.findtext("description") or "").strip()
        topics.append({
            "title": title,
            "source": "google trends",
            "url": item.findtext("link") or "",
            "summary": re.sub(r"<[^>]+>", "", desc)[:300],
        })
    return topics


def discover_topics():
    """Fetch from every free source, dedup by hash, return fresh candidates."""
    candidates = []
    seen = set()
    for fetcher in (
        lambda: fetch_reddit("todayilearned"),
        lambda: fetch_reddit("psychology"),
        fetch_wikipedia_featured,
        fetch_google_trends_rss,
    ):
        try:
            for topic in fetcher():
                h = topic_hash(topic["title"])
                if h in seen or is_used(topic["title"]):
                    continue
                seen.add(h)
                candidates.append(topic)
        except Exception as exc:  # one source failing must not kill discovery
            print(f"[trends] source error: {exc}")
    if not candidates:
        history = load_history()
        candidates = [t for t in EVERGREEN_TOPICS if not is_used(t["title"], history)]
        random.shuffle(candidates)
    return candidates


def refresh_queue(limit=20):
    """Fetch fresh topics and append the new ones to topics/queue.json."""
    queue = load_queue()
    queued_hashes = {topic_hash(t.get("title", "")) for t in queue}
    added = 0
    for topic in discover_topics():
        if topic_hash(topic["title"]) in queued_hashes:
            continue
        topic["discovered_at"] = time.strftime("%Y-%m-%d", time.gmtime())
        queue.append(topic)
        queued_hashes.add(topic_hash(topic["title"]))
        added += 1
        if len(queue) >= limit:
            break
    save_queue(queue[:limit])
    print(f"[trends] queue refreshed: +{added} new, {len(queue[:limit])} total")
    return queue[:limit]


def pick_next_topic():
    """Pop the oldest unused topic from the queue (marks it used)."""
    queue = load_queue()
    history = load_history()
    while queue:
        topic = queue.pop(0)
        if is_used(topic.get("title", ""), history):
            continue
        mark_used(topic["title"], history)
        save_queue(queue)
        return topic
    # Queue empty: refresh once, then try again; else fall back to evergreen.
    refresh_queue()
    queue = load_queue()
    if queue:
        return pick_next_topic()
    for topic in EVERGREEN_TOPICS:
        if not is_used(topic["title"], history):
            mark_used(topic["title"], history)
            return topic
    print("[trends] every known topic used — clearing history to restart the cycle")
    save_history({"used_hashes": []})
    return EVERGREEN_TOPICS[0]


if __name__ == "__main__":
    refresh_queue()
    print(json.dumps(load_queue()[:5], indent=2))
