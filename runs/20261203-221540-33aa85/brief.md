===== FILE: Daily_Digest_Spec.md =====
# Daily Digest

The Daily Digest gives readers a short summary of the most important recent news in their chosen categories. Build a runnable Python application with a simple Streamlit page, an offline example, and a pytest suite.

## Reader workflow

Choose Science, Technology, or both. Choose a story limit from 1 to 5 and Brief or Standard detail. Click Generate Digest to see the results. Default to both categories, 3 stories, and Brief. Each result shows a headline, publication time, a short summary, and links to the sources.

## Functional requirements

| ID | Requirement |
| --- | --- |
| DD-01 | Accept Science, Technology, or both. Fetch only feeds for the chosen categories and show only those categories in the digest. |
| DD-02 | Use BBC News and The Guardian RSS feeds. Use publisher-provided descriptions for summaries. Show a warning for an unavailable feed and keep results from the remaining feeds. |
| DD-03 | Include only articles published in the last 24 hours as of the recorded run time. Include the exact cutoff, exclude future timestamps, and compare times in UTC. |
| DD-04 | Deduplicate repeated URLs. Group matching headlines after case and punctuation normalization. Keep the distinct source links for each story. |
| DD-05 | Rank stories by distinct publisher count, then newest publication time, then normalized headline. Apply the reader's story limit after ranking. |
| DD-06 | Brief shows one available summary sentence. Standard shows up to three available sentences. Prefer the newest article's description and keep source links in both modes. |
| DD-07 | Reject missing categories, invalid story limits, and invalid detail settings with a clear message. Show an explanation when no eligible stories remain. |
| DD-08 | Make live and fixture mode available in the Streamlit page. Both use the same parsing, filtering, ranking, and summary code. Bundle fixtures and a fixed reference time for repeatable offline operation. |
| DD-09 | Include a non-interactive `example.py` that prints a fixture digest and exits successfully. Include a README with setup, Streamlit launch, example, and pytest commands. |

## Feed inputs

| Category | BBC News | The Guardian |
| --- | --- | --- |
| Science | https://feeds.bbci.co.uk/news/science_and_environment/rss.xml | https://www.theguardian.com/science/rss |
| Technology | https://feeds.bbci.co.uk/news/technology/rss.xml | https://www.theguardian.com/technology/rss |

Use the Python standard library for HTTP, RSS, and digest logic. Use a finite timeout for each request. Skip an item if its headline, URL, or timestamp is missing or invalid. Use Streamlit for the page and pytest for tests. Put a thin `app.py` at the project root, use absolute package imports there, and launch with `python -m streamlit run app.py` from that directory. The application has no provider key requirement.

## Acceptance checks

Use fixtures and a fixed clock. Include 12 runnable checks covering:

1. Science-only selection.
2. Both categories in one digest.
3. The story limit applied after ranking.
4. Brief output with one sentence and a source link.
5. Standard output with up to three sentences and source links.
6. The exact 24-hour boundary.
7. Exclusion of stale and future articles.
8. Deduplication of URLs and grouping of matching headlines.
9. Ranking by publisher count and deterministic tie-breaking.
10. An unavailable feed with a warning and surviving results.
11. Invalid input with a readable error.
12. An empty digest with an explanation.

Also use Streamlit AppTest to open the root `app.py`, click Generate Digest in fixture mode, and check that a fixture headline is displayed without errors.

Run the test suite with `python -m pytest tests` from the generated project directory. Tests and `example.py` use only bundled files.
