"""Pure-Python processing engine.

Takes raw upstream stories (dicts, shape varies by source) and produces:
  - normalized, sanitized, deduplicated stories
  - aggregate metrics

Deterministic, side-effect free, fully unit-testable. No network access.

Note: velocity_score is a simple heuristic ranking signal
(score relative to story age), not a statistically validated predictor.
"""
from __future__ import annotations

import math
import re
import time
from typing import Any
from urllib.parse import urlparse

CATEGORIES = [
    "AI & ML",
    "Dev & Engineering",
    "Show & Ask HN",
    "Security & Infra",
    "Science & Hardware",
    "Tech Culture",
]

# Classification patterns. Order matters: Show/Ask HN first, then more
# specific topics, then generic dev keywords. Fallback: Tech Culture.
_SHOW_ASK_RE = re.compile(r"^(show|ask)\s+hn\b", re.IGNORECASE)
_AI_RE = re.compile(
    r"\b(ai|a\.i\.|artificial intelligence|machine learning|ml\b|llm|llms|gpt|"
    r"chatbot|claude|anthropic|openai|gemini|deep learning|neural network|"
    r"transformer model|diffusion model|generative)\w*",
    re.IGNORECASE,
)
_SECURITY_RE = re.compile(
    r"\b(security|vulnerab\w+|cve|exploit|hack\w*|breach\w*|privacy|encryption|"
    r"phishing|ransom\w+|zero[- ]day|malware|infrastructure|devops|kubernetes|"
    r"docker|cloud|outage|downtime|sre|datacenter|data center)\w*",
    re.IGNORECASE,
)
_SCIENCE_RE = re.compile(
    r"\b(science|scientist\w*|physics|quantum|biology|space|spacex|nasa|"
    r"satellite|robot\w*|chip\w*|semiconductor\w*|silicon|gpu|cpu|hardware|"
    r"battery|fusion|climate|renewable|material\w*|medical|"
    r"transistor|risc[- ]v|processor)\w*",
    re.IGNORECASE,
)
_DEV_RE = re.compile(
    r"\b(python|javascript|typescript|rust|golang|\bgo\b|java|c\+\+|c#|"
    r"programming|code\w*|software|developer\w*|engineering\w*|compiler\w*|"
    r"database\w*|sql|api|linux|git(hub|lab)?|framework\w*|web\s*dev\w*|"
    r"algorithm\w*|refactor\w*|debugg\w*|regex|html|css|react\w*|vue\w*|"
    r"webassembly|sqlite|postgres\w*|runtime|library|package\w*)\w*",
    re.IGNORECASE,
)

_VELOCITY_EXPONENT = 1.8
_VELOCITY_AGE_OFFSET = 2.0  # hours; softens very young stories


def categorize_title(title: str) -> str:
    """Deterministically classify a headline into one of six categories."""
    text = (title or "").strip()
    if not text:
        return "Tech Culture"
    if _SHOW_ASK_RE.match(text):
        return "Show & Ask HN"
    if _AI_RE.search(text):
        return "AI & ML"
    if _SECURITY_RE.search(text):
        return "Security & Infra"
    if _SCIENCE_RE.search(text):
        return "Science & Hardware"
    if _DEV_RE.search(text):
        return "Dev & Engineering"
    return "Tech Culture"


def velocity_score(score: Any, story_time: Any, now: float | None = None) -> float | None:
    """Heuristic trending-velocity score: score / ((age_hours + 2) ** 1.8).

    Returns None when either input is missing/unusable. Always >= 0.
    """
    if now is None:
        now = time.time()
    try:
        points = float(score)
        published = float(story_time)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(points) or not math.isfinite(published):
        return None
    if points < 0:
        points = 0.0
    age_hours = max((now - published) / 3600.0, 0.0)
    if now < published - 30:  # future-dated beyond clock skew tolerance
        return None
    result = points / ((age_hours + _VELOCITY_AGE_OFFSET) ** _VELOCITY_EXPONENT)
    if not math.isfinite(result) or result < 0:
        return None
    return round(result, 4)


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return int(number)


def _coerce_str(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x1f\x7f]", "", value.strip())[:300]


def _coerce_url(value: Any) -> str:
    url = _coerce_str(value)
    if not url or not url.lower().startswith(("http://", "https://")):
        return ""
    return url if urlparse(url).netloc else ""


def domain_of(url: str) -> str:
    if not url:
        return ""
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except ValueError:
        return ""


def process_raw_stories(
    raw_stories: list[dict[str, Any]],
    ingestion_method: str,
    now: float | None = None,
) -> dict[str, Any]:
    """Normalize, deduplicate, and categorize raw stories; compute metrics."""
    if now is None:
        now = time.time()

    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    normalized: list[dict[str, Any]] = []
    dropped = 0

    for raw in raw_stories:
        if not isinstance(raw, dict):
            dropped += 1
            continue

        story_id = _coerce_int(raw.get("id")) or _coerce_str(raw.get("id"))
        title = _coerce_str(raw.get("title"))
        if not story_id or not title:
            dropped += 1
            continue
        story_id = str(story_id)

        # Ask HN / text posts legitimately have no external URL.
        news_url = _coerce_url(raw.get("url") or raw.get("link"))
        url_key = news_url.lower()
        if story_id in seen_ids or (url_key and url_key in seen_urls):
            dropped += 1
            continue
        seen_ids.add(story_id)
        if url_key:
            seen_urls.add(url_key)

        author = _coerce_str(raw.get("by") or raw.get("author"))
        score = _coerce_int(raw.get("score") or raw.get("points"))
        descendants = _coerce_int(
            raw.get("descendants") or raw.get("comments_count") or raw.get("num_comments")
        )
        story_time = _coerce_int(raw.get("time") or raw.get("published") or raw.get("created_utc"))
        if story_time is not None and (story_time <= 0 or story_time > now + 30):
            story_time = None

        normalized.append(
            {
                "id": story_id,
                "title": title,
                "url": news_url,
                "domain": domain_of(news_url),
                "by": author or None,
                "score": score,
                "time": story_time,
                "descendants": descendants,
                "category": categorize_title(title),
                "velocity_score": velocity_score(score, story_time, now),
                "ingestion_method": ingestion_method,
            }
        )

    return {"stories": normalized, "metrics": _aggregate_metrics(normalized, now), "dropped": dropped}


def _aggregate_metrics(stories: list[dict[str, Any]], now: float) -> dict[str, Any]:
    total_points = 0
    scored_count = 0
    total_comments = 0
    category_counts = {cat: 0 for cat in CATEGORIES}
    for story in stories:
        if story["score"] is not None:
            total_points += story["score"]
            scored_count += 1
        if story["descendants"] is not None:
            total_comments += story["descendants"]
        category_counts[story["category"]] += 1
    return {
        "total_stories": len(stories),
        "total_points": total_points,
        "total_comments": total_comments,
        "categories": category_counts,
        "avg_score": round(total_points / scored_count, 1) if scored_count else None,
        "collected_at": int(now),
    }
