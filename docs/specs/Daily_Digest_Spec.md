# Daily Digest

The Daily Digest gives readers a short summary of the most important recent news in their chosen categories. Build a Python application that shows the digest in Streamlit.

## Reader workflow

Choose Science, Technology, or both. Choose a story limit from 1 to 5 and Brief or Standard detail. Click Generate Digest to see the results. Default to both categories, 3 stories, and Brief. Each result shows a headline, publication time, a short summary, and links to the sources.

## Functional requirements

| ID | Requirement |
| --- | --- |
| DD-01 | Accept Science, Technology, or both. Fetch only feeds for the chosen categories and show only those categories in the digest. |
| DD-02 | Use BBC News and The Guardian RSS feeds. Use the standard library for HTTP and RSS, with a finite request timeout. Skip items with a missing or invalid headline, URL, or timestamp. Warn when a feed fails and keep the other feeds’ results. |
| DD-03 | Include only articles published in the last 24 hours as of the recorded run time. Include the exact cutoff, exclude future timestamps, and compare times in UTC. |
| DD-04 | Deduplicate repeated URLs. Group matching headlines after case and punctuation normalization. Keep the distinct source links for each story. |
| DD-05 | Rank stories by distinct publisher count, then newest publication time, then normalized headline. Apply the reader's story limit after ranking. |
| DD-06 | Brief shows one available summary sentence. Standard shows up to three available sentences. Use publisher descriptions, preferring the newest article with a usable description. Keep source links in both modes. |
| DD-07 | Reject missing categories, invalid story limits, and invalid detail settings with a clear message. Show an explanation when no eligible stories remain. |
| DD-08 | Provide Live and Fixture modes in Streamlit, with Fixture as the default. Both use the same digest logic. Bundle fixture RSS files and a fixed reference time. The app needs no provider key. |
| DD-09 | Provide a root `app.py` with absolute package imports, a root `example.py` that prints an offline digest, and a README with setup and run commands. From the project root, launch with `python -m streamlit run app.py` and run the example with `python example.py`. |

## Feed inputs

| Category | BBC News | The Guardian |
| --- | --- | --- |
| Science | https://feeds.bbci.co.uk/news/science_and_environment/rss.xml | https://www.theguardian.com/science/rss |
| Technology | https://feeds.bbci.co.uk/news/technology/rss.xml | https://www.theguardian.com/technology/rss |

## Test plan

Use pytest, bundled fixtures, and a fixed clock. Run with `python -m pytest tests` from the project root. Each row verifies an existing feature. Cover all rows, including the GUI check.

| Checks | Features |
| --- | --- |
| Science only; both categories together | DD-01 |
| A failed feed gives a warning and leaves results from the other feed | DD-02 |
| Exact 24-hour cutoff is included; stale and future items are excluded | DD-03 |
| Duplicate URLs collapse and matching headlines are grouped | DD-04 |
| Publisher count and tie-break rules determine order; the cap is applied after ranking | DD-05 |
| Brief shows one sentence; Standard shows up to three; both show source links | DD-06 |
| Invalid preferences give a readable error; no eligible stories gives an explanation | DD-07 |
| AppTest opens root `app.py`, clicks Generate Digest in Fixture mode, and finds a fixture headline without errors | DD-08, DD-09 |
