# Build Plan: Daily Digest

- **Package:** `daily_digest`
- **Launch Command:** `python -m daily_digest --help`
- **Dependencies:** `pytest`, `streamlit`

## Summary

A runnable Python application that fetches BBC News and The Guardian RSS feeds for Science and Technology, filters articles to the last 24 hours in UTC, deduplicates and groups stories, ranks them deterministically, and presents Brief or Standard summaries through a Streamlit page, an offline example, and a pytest suite.

## Requirements

| ID | Priority | Description | Source Quote |
| --- | --- | --- | --- |
| REQ-01 | must | Accept Science, Technology, or both. Fetch only feeds for the chosen categories and show only those categories in the digest. | DD-01 \| Accept Science, Technology, or both. Fetch only feeds for the chosen categories and show only those categories in the digest. |
| REQ-02 | must | Use BBC News and The Guardian RSS feeds. Use publisher-provided descriptions for summaries. Show a warning for an unavailable feed and keep results from the remaining feeds. | DD-02 \| Use BBC News and The Guardian RSS feeds. Use publisher-provided descriptions for summaries. Show a warning for an unavailable feed and keep results from the remaining feeds. |
| REQ-03 | must | Include only articles published in the last 24 hours as of the recorded run time. Include the exact cutoff, exclude future timestamps, and compare times in UTC. | DD-03 \| Include only articles published in the last 24 hours as of the recorded run time. Include the exact cutoff, exclude future timestamps, and compare times in UTC. |
| REQ-04 | must | Deduplicate repeated URLs. Group matching headlines after case and punctuation normalization. Keep the distinct source links for each story. | DD-04 \| Deduplicate repeated URLs. Group matching headlines after case and punctuation normalization. Keep the distinct source links for each story. |
| REQ-05 | must | Rank stories by distinct publisher count, then newest publication time, then normalized headline. Apply the reader's story limit after ranking. | DD-05 \| Rank stories by distinct publisher count, then newest publication time, then normalized headline. Apply the reader's story limit after ranking. |
| REQ-06 | must | Brief shows one available summary sentence. Standard shows up to three available sentences. Prefer the newest article's description and keep source links in both modes. | DD-06 \| Brief shows one available summary sentence. Standard shows up to three available sentences. Prefer the newest article's description and keep source links in both modes. |
| REQ-07 | must | Reject missing categories, invalid story limits, and invalid detail settings with a clear message. Show an explanation when no eligible stories remain. | DD-07 \| Reject missing categories, invalid story limits, and invalid detail settings with a clear message. Show an explanation when no eligible stories remain. |
| REQ-08 | must | Make live and fixture mode available in the Streamlit page. Both use the same parsing, filtering, ranking, and summary code. Bundle fixtures and a fixed reference time for repeatable offline operation. | DD-08 \| Make live and fixture mode available in the Streamlit page. Both use the same parsing, filtering, ranking, and summary code. Bundle fixtures and a fixed reference time for repeatable offline operation. |
| REQ-09 | must | Include a non-interactive example.py that prints a fixture digest and exits successfully. Include a README with setup, Streamlit launch, example, and pytest commands. | DD-09 \| Include a non-interactive `example.py` that prints a fixture digest and exits successfully. Include a README with setup, Streamlit launch, example, and pytest commands. |

## Assumptions

- **ASM-01** (REQ-03, REQ-08): The fixed reference time for fixture mode is stored as a UTC ISO-8601 string in a bundled JSON fixture and injected into the filtering function.
- **ASM-02** (REQ-02, REQ-06): Publisher-provided descriptions are split into sentences using a simple period-based splitter; empty descriptions produce no summary sentences.
- **ASM-03** (REQ-04): Headline normalization removes punctuation and collapses whitespace, then lowercases the result for grouping.
- **ASM-04** (REQ-01, REQ-07): The Streamlit page uses a radio selector for categories (Science, Technology, Both), a number input for story limit, and a radio selector for detail (Brief, Standard).
- **ASM-05** (REQ-01, REQ-02): Feed URLs are defined as constants in a feeds module and are the only live network endpoints.
- **ASM-06** (REQ-08, REQ-09): The root app.py is a thin Streamlit wrapper that imports the package and calls the same digest pipeline used by example.py and tests.

## Edge Cases

- **EDGE-01** (REQ-03): An article exactly 24 hours before the recorded run time is included. — Expected: The article passes the time filter because the cutoff is inclusive.
- **EDGE-02** (REQ-03): An article with a timestamp in the future is excluded. — Expected: The article is filtered out and does not appear in the digest.
- **EDGE-03** (REQ-04): Two articles share the same URL. — Expected: Only one copy is kept, and its source link appears once.
- **EDGE-04** (REQ-04): Two articles have headlines that differ only by punctuation or case. — Expected: They are grouped into one story with distinct source links.
- **EDGE-05** (REQ-02): One feed is unavailable or times out. — Expected: A warning is recorded and articles from the remaining feeds are still processed.
- **EDGE-06** (REQ-07): No eligible articles remain after filtering. — Expected: The digest returns an empty result with a human-readable explanation.
- **EDGE-07** (REQ-07): Story limit is outside 1 to 5, categories are missing, or detail is not Brief/Standard. — Expected: A clear validation error is raised or displayed.
- **EDGE-08** (REQ-06): A description contains fewer sentences than requested by the detail mode. — Expected: All available sentences are used, up to the mode maximum.

## Input / Output Formats

- **Article**: A normalized article record parsed from an RSS item.
  - Example: `{"headline": "New battery breakthrough", "url": "https://example.com/story", "published_utc": "2025-01-01T12:00:00+00:00", "description": "First sentence. Second sentence.", "publisher": "BBC News", "category": "Science"}`
- **DigestStory**: A grouped and ranked story ready for display.
  - Example: `{"headline": "New battery breakthrough", "normalized_headline": "new battery breakthrough", "publisher_count": 2, "newest_published_utc": "2025-01-01T12:00:00+00:00", "source_links": ["https://example.com/story", "https://example.org/story"], "summary_sentences": ["First sentence.", "Second sentence."]}`
- **DigestResult**: The final digest returned to the UI or example.
  - Example: `{"stories": [{"headline": "New battery breakthrough", "published_utc": "2025-01-01T12:00:00+00:00", "summary": "First sentence.", "source_links": ["https://example.com/story"]}], "warnings": [], "explanation": null}`

## Public Interface

| Module | Symbol | Kind | Signature | Requirements |
| --- | --- | --- | --- | --- |
| `daily_digest/models.py` | `Article` | class | `class Article` | REQ-02, REQ-03, REQ-04 |
| `daily_digest/models.py` | `DigestStory` | class | `class DigestStory` | REQ-04, REQ-05, REQ-06 |
| `daily_digest/models.py` | `DigestResult` | class | `class DigestResult` | REQ-02, REQ-07 |
| `daily_digest/feeds.py` | `FEED_URLS` | class | `class FEED_URLS` | REQ-01, REQ-02 |
| `daily_digest/parser.py` | `parse_feed` | function | `def parse_feed(xml_text: str, publisher: str, category: str) -> list[Article]` | REQ-02, REQ-03 |
| `daily_digest/fetcher.py` | `fetch_feed` | function | `def fetch_feed(url: str, timeout: float = 10.0) -> str` | REQ-02 |
| `daily_digest/filtering.py` | `filter_recent_articles` | function | `def filter_recent_articles(articles: list[Article], now_utc: datetime, hours: int = 24) -> list[Article]` | REQ-03 |
| `daily_digest/dedupe.py` | `deduplicate_and_group` | function | `def deduplicate_and_group(articles: list[Article]) -> list[DigestStory]` | REQ-04 |
| `daily_digest/ranking.py` | `rank_stories` | function | `def rank_stories(stories: list[DigestStory]) -> list[DigestStory]` | REQ-05 |
| `daily_digest/summarize.py` | `summarize_story` | function | `def summarize_story(story: DigestStory, detail: str) -> DigestStory` | REQ-06 |
| `daily_digest/digest.py` | `build_digest` | function | `def build_digest(categories: list[str], story_limit: int, detail: str, now_utc: datetime, feed_loader: Callable[[str], str] \| None = None) -> DigestResult` | REQ-01, REQ-02, REQ-03, REQ-04, REQ-05, REQ-06, REQ-07 |
| `daily_digest/fixtures.py` | `load_fixture_articles` | function | `def load_fixture_articles(path: str \| Path \| None = None) -> list[Article]` | REQ-08 |
| `daily_digest/fixtures.py` | `load_fixture_reference_time` | function | `def load_fixture_reference_time(path: str \| Path \| None = None) -> datetime` | REQ-08 |

## External Services & Local Fixtures

- **BBC News Science RSS**: fixture `daily_digest/fixtures/bbc_science.xml` (live strategy: urllib.request with timeout, launch command only)
- **BBC News Technology RSS**: fixture `daily_digest/fixtures/bbc_technology.xml` (live strategy: urllib.request with timeout, launch command only)
- **The Guardian Science RSS**: fixture `daily_digest/fixtures/guardian_science.xml` (live strategy: urllib.request with timeout, launch command only)
- **The Guardian Technology RSS**: fixture `daily_digest/fixtures/guardian_technology.xml` (live strategy: urllib.request with timeout, launch command only)
- **Fixture metadata**: fixture `daily_digest/fixtures/fixture_metadata.json` (live strategy: bundled file only)

## Task Breakdown

| Wave | Task | Title | Depends On | Files | Requirements |
| --- | --- | --- | --- | --- | --- |
| 1 | T1 | Core models and feed configuration | — | `daily_digest/models.py`, `daily_digest/feeds.py` | REQ-01, REQ-02, REQ-04, REQ-05, REQ-06, REQ-07 |
| 2 | T2 | RSS parsing and HTTP fetching | T1 | `daily_digest/parser.py`, `daily_digest/fetcher.py` | REQ-02, REQ-03 |
| 2 | T3 | Filtering, deduplication, and ranking | T1 | `daily_digest/filtering.py`, `daily_digest/dedupe.py`, `daily_digest/ranking.py` | REQ-03, REQ-04, REQ-05 |
| 3 | T4 | Summarization and digest orchestration | T2, T3 | `daily_digest/summarize.py`, `daily_digest/digest.py` | REQ-01, REQ-02, REQ-03, REQ-04, REQ-05, REQ-06, REQ-07 |
| 4 | T5 | Fixture loading and package entry point | T1, T4 | `daily_digest/fixtures.py`, `daily_digest/__main__.py`, `daily_digest/__init__.py` | REQ-08 |
| 5 | T6 | Integration artifacts: Streamlit app, example, README, requirements, and fixtures | T5 | `app.py`, `example.py`, `README.md`, `requirements.txt`, `daily_digest/fixtures/bbc_science.xml`, `daily_digest/fixtures/bbc_technology.xml`, `daily_digest/fixtures/guardian_science.xml`, `daily_digest/fixtures/guardian_technology.xml`, `daily_digest/fixtures/fixture_metadata.json` | REQ-08, REQ-09 |

## Test Strategy

- **Target test count:** 12
- **Focus areas:**
  - REQ-01 Science-only selection
  - REQ-01 both categories in one digest
  - REQ-05 story limit applied after ranking
  - REQ-06 Brief output with one sentence and a source link
  - REQ-06 Standard output with up to three sentences and source links
  - REQ-03 exact 24-hour boundary
  - REQ-03 exclusion of stale and future articles
  - REQ-04 deduplication of URLs and grouping of matching headlines
  - REQ-05 ranking by publisher count and deterministic tie-breaking
  - REQ-02 unavailable feed with a warning and surviving results
  - REQ-07 invalid input with a readable error
  - REQ-07 empty digest with an explanation
  - REQ-08 Streamlit AppTest opens root app.py, clicks Generate Digest in fixture mode, and checks a fixture headline is displayed without errors
