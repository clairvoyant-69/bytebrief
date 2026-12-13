"""Processor unit tests: normalization, dedup, categories, velocity, metrics."""
import time

import pytest

from bytebrief.processor import (
    CATEGORIES,
    categorize_title,
    process_raw_stories,
    velocity_score,
)

NOW = 1_700_000_000.0


def _hn(i, title, **kw):
    return {
        "id": i, "title": title, "url": f"https://example.com/{i}", "by": "alice",
        "score": 100, "time": NOW - 3600, "descendants": 10, "type": "story",
        **kw,
    }


def test_show_hn_matches_before_generic_keywords():
    # "Show HN: I built an AI..." must land in Show & Ask HN, not AI & ML.
    assert categorize_title("Show HN: I built an AI code reviewer") == "Show & Ask HN"
    assert categorize_title("Ask HN: How do you learn rust?") == "Show & Ask HN"


def test_category_priority_and_fallback():
    assert categorize_title("Python 3.13 released with new features") == "Dev & Engineering"
    assert categorize_title("OpenAI ships new llm") == "AI & ML"
    assert categorize_title("Critical CVE exploited in the wild") == "Security & Infra"
    assert categorize_title("Quantum computing breakthrough") == "Science & Hardware"
    # fallback
    assert categorize_title("The strange politics of tech conferences") == "Tech Culture"


def test_all_titles_map_into_six_categories():
    for title in ("", "   ", "Random nonsense headline"):
        assert categorize_title(title) in CATEGORIES


def test_normalization_full_fields():
    result = process_raw_stories([_hn(1, "Hello computer world")], "tier1-json", NOW)
    story = result["stories"][0]
    assert story["id"] == "1"
    assert story["title"] == "Hello computer world"
    assert story["domain"] == "example.com"
    assert story["by"] == "alice"
    assert story["score"] == 100
    assert story["descendants"] == 10
    assert story["ingestion_method"] == "tier1-json"
    assert story["category"] in CATEGORIES
    assert isinstance(story["velocity_score"], float)


def test_missing_and_malformed_fields_do_not_crash():
    raw = [
        _hn(2, "ok story", score="not-a-number", time="later", descendants=None),
        None,
        42,
        _hn(3, ""),               # no title -> dropped
        {"id": "", "title": "no id"},  # dropped
        _hn(4, "future story", time=NOW + 10_000),
        _hn(5, "negative score", score=-5),
    ]
    processed = process_raw_stories(raw, "tier1-json", NOW)
    ids = [s["id"] for s in processed["stories"]]
    assert ids == ["2", "4", "5"] or set(ids) <= {"2", "4", "5"}
    assert processed["dropped"] >= 3
    assert processed["stories"][0]["score"] is None
    assert processed["stories"][1]["time"] is None


def test_documents_no_fabricated_scores():
    raw = [{"id": "x9", "title": "RSS story", "url": "https://a.com/1", "score": None,
            "time": None, "descendants": None}]
    story = process_raw_stories(raw, "tier2-rss", NOW)["stories"][0]
    assert story["score"] is None
    assert story["descendants"] is None
    assert story["velocity_score"] is None  # no fabricated engagement data


def test_duplicate_elimination_by_id_and_url():
    raw = [
        _hn(10, "First title", url="https://same.com/x"),
        _hn(10, "Second title", url="https://same.com/x"),  # same id
        _hn(11, "Third", url="https://same.com/x"),          # same URL
        _hn(12, "Fourth", url="https://other.com/y"),
    ]
    stories = process_raw_stories(raw, "t", NOW)["stories"]
    assert [s["id"] for s in stories] == ["10", "12"]


def test_velocity_formula_matches_documented_definition():
    score, published = 1000, NOW - 3600  # 1 hour old
    expected = 1000 / ((1 + 2) ** 1.8)
    got = velocity_score(score, published, NOW)
    assert got == pytest.approx(expected, rel=1e-3)


def test_velocity_none_and_clamping():
    assert velocity_score(None, NOW) is None
    assert velocity_score("junk", NOW - 100) is None
    assert velocity_score(-50, NOW - 60, NOW) == 0.0   # clamped to zero
    assert velocity_score(100, "old", NOW) is None


def test_metrics_aggregation():
    raw = [
        _hn(1, "A", score=100, descendants=10),
        _hn(2, "B", score=50, descendants=5),
        _hn(3, "C", score=None, descendants=None),
    ]
    out = process_raw_stories(raw, "t", NOW)
    m = out["metrics"]
    assert m["total_stories"] == 3
    assert m["total_points"] == 150  # None scores contribute nothing
    assert m["total_comments"] == 15
    assert m["avg_score"] == 75.0
    assert sum(m["categories"].values()) == 3
    assert list(m["categories"].keys()) == CATEGORIES
    assert m["collected_at"] == int(NOW)


def test_process_is_deterministic():
    raw = [_hn(i, f"Story {i}", score=i * 10) for i in range(5)]
    a = process_raw_stories(raw, "t", NOW)
    b = process_raw_stories(raw, "t", NOW)
    assert a["stories"] == b["stories"]
    assert a["metrics"] == b["metrics"]
