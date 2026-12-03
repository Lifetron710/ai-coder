<!-- Author: Minh Tan Do | Student ID: 13874884 -->
<!-- Project: SWE 119 AI Coder (swe119-ai-coder) -->
<!-- File: examples/daily_digest_requirements.md — Sample Daily Digest requirement specification. -->

> **SAMPLE — replace with the team's signed-up functional requirements for the graded demo.**

# Daily Digest — Software Description & Functional Requirements

## Application Description

The Daily Digest is a news software application that provides users with a curated summary of the most important news stories of the day. Users can customize their preferences and receive a concise digest of the latest news in their chosen categories.

---

## Functional Requirements

- **REQ-01 (Category Preferences):** Users must be able to select one or more news categories from a supported catalog (`science`, `technology`, `business`, `world`, `health`), matched case-insensitively with leading/trailing whitespace ignored. Providing an empty category list or an unsupported category name must raise a `ValueError`.
- **REQ-02 (24-Hour Freshness Window):** Given a reference UTC timestamp `now` (ISO-8601 UTC string or `datetime`), only stories published within the trailing 24 hours (`now - 24 hours <= published_at <= now`) qualify for the daily digest. Stories older than 24 hours or dated strictly in the future (`published_at > now`) must be excluded.
- **REQ-03 (Duplicate Story Consolidation):** Articles sharing the same canonical URL (after trimming whitespace and trailing slashes) or the same `event_id` must be grouped into a single story entry that retains all distinct source links/publishers and uses the earliest/primary headline with the most recent publication timestamp among its reports.
- **REQ-04 (Importance & Recency Ranking):** Qualifying story entries must be ranked deterministically first by number of distinct reporting publishers descending, then by editorial `importance_score` (`0.0` to `10.0`) descending, then by most recent `published_at` descending, with `story_id` ascending breaking any remaining tie.
- **REQ-05 (Digest Length Cap):** Users must be able to configure `max_stories` as an integer between `1` and `10` inclusive (default `5`). The curated digest returns at most `max_stories` ranked entries (or fewer if fewer qualify). Passing `max_stories < 1` or `max_stories > 10` must raise a `ValueError`.
- **REQ-06 (Concise Summary Formatting & Word Limit):** Users must be able to choose a summary detail mode of `"brief"` (1 sentence, capped at `30` words, appending `"..."` when truncated) or `"standard"` (up to 3 sentences, capped at `80` words). Unsupported detail modes must raise a `ValueError`.
- **REQ-07 (Preference Persistence):** User preferences (`categories`, `max_stories`, `detail_mode`) must be savable to and loadable from a local JSON file path supplied by the caller (`save_preferences(prefs, path)` and `load_preferences(path)`), validating loaded fields with the same rules as `REQ-01`, `REQ-05`, and `REQ-06`.
- **REQ-08 (Empty Digest Handling):** When zero articles match the selected categories and 24-hour freshness window, generating and rendering the digest must succeed without error, returning an empty `entries` list and a human-readable explanation (`"No qualifying stories found for the selected categories in the last 24 hours."`).
- **REQ-09 (Article Input Validation):** Loading or normalizing articles must validate that every article record provides non-empty `id`, `title`, `category`, `publisher`, `url`, `published_at` (valid ISO-8601 timestamp), and `summary`/`content`, and a finite numeric `importance_score` in `[0.0, 10.0]`. Malformed records must raise `ValueError` (or be skipped with a recorded warning when `strict=False`).
- **REQ-10 (Offline Fixture Source & Live Feed Adapter):** External news retrieval must sit behind a clean adapter interface:
  - A **fixture-backed source** reading `fixtures/sample_articles.json` (default for `example.py` and all automated `pytest` tests—no network calls).
  - A **live RSS/JSON source** using Python's `urllib.request` invoked only when launched explicitly from the CLI entry point (`python -m daily_digest --live ...`).

---

## Data Formats

### 1. Input Article Object (`fixtures/sample_articles.json`)
```json
{
  "id": "art-001",
  "event_id": "evt-voyager-lightday",
  "title": "Voyager 1 Approaches One Light-Day From Earth",
  "category": "science",
  "publisher": "The Guardian",
  "url": "https://example.org/science/voyager-1-light-day",
  "published_at": "2026-12-02T14:30:00Z",
  "importance_score": 9.4,
  "summary": "NASA engineers report that Voyager 1 is nearing the distance a radio signal travels in 24 hours. Telemetry remains stable across deep-space antennas."
}
```

### 2. User Preferences JSON
```json
{
  "categories": ["science", "technology"],
  "max_stories": 5,
  "detail_mode": "brief"
}
```

### 3. Curated Digest Output Structure
```json
{
  "generated_at": "2026-12-02T18:00:00Z",
  "categories": ["science", "technology"],
  "detail_mode": "brief",
  "entries": [
    {
      "story_id": "evt-voyager-lightday",
      "headline": "Voyager 1 Approaches One Light-Day From Earth",
      "category": "science",
      "publishers": ["BBC News", "The Guardian"],
      "source_urls": [
        "https://example.org/bbc/voyager-1",
        "https://example.org/science/voyager-1-light-day"
      ],
      "published_at": "2026-12-02T15:00:00Z",
      "importance_score": 9.4,
      "summary": "NASA engineers report that Voyager 1 is nearing the distance a radio signal travels in 24 hours."
    }
  ],
  "message": "Curated 1 story."
}
```

---

## Edge Cases & Expected Behavior

- **EDGE-01 (Exact 24-Hour Boundary):** An article published at `now - 24h` (`2026-12-01T18:00:00Z` when `now = 2026-12-02T18:00:00Z`) **is included**; `now - 24h - 1s` and `now + 1s` **are excluded**.
- **EDGE-02 (Invalid Preference Values):** Empty `categories`, unknown category `"astrology"`, `max_stories = 0`, `max_stories = 11`, or `detail_mode = "verbose"` each raise `ValueError`.
- **EDGE-03 (Duplicate Wire/URL Reports):** Two articles with identical URLs (differing only by trailing `/`) collapse into one entry without duplicating the URL in `source_urls`.
- **EDGE-04 (Overlong Single-Sentence Summary):** A 45-word first sentence in `"brief"` mode is truncated cleanly to 30 words ending with `"..."`.
- **EDGE-05 (Corrupt or Missing Preferences File):** Calling `load_preferences` on a missing path raises `FileNotFoundError`; malformed JSON or invalid fields raise `ValueError`.
- **EDGE-06 (Fewer Qualifying Stories Than Cap):** When `max_stories = 5` but only 2 fixture articles match the category and 24-hour window, all 2 stories are returned without padding or error.

---

## Non-Functional & Testability Constraints

1. **Standard Library Runtime:** Use only the Python 3.11 standard library (`json`, `datetime`, `pathlib`, `argparse`, `urllib.request`, `dataclasses`, `re`). `pytest` is the sole test dependency.
2. **Determinism:** Inject `now` into curation functions and pass `tmp_path` file paths into preference persistence functions so all tests run deterministically offline in `< 5` seconds.
3. **Target Test Suite (12 Cases):** Cover category filtering, invalid categories, 24h boundary inclusion/exclusion, duplicate consolidation, multi-source & score ranking, `max_stories` cap & bounds validation, `"brief"` vs `"standard"` summary limits, preference JSON round-trip persistence, empty digest formatting, malformed article validation, and end-to-end fixture execution.
