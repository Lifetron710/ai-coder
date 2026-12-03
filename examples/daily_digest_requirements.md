SAMPLE — replace with the team's signed-up functional requirements for the graded demo.

# Daily Digest — sample requirements

Build a Python application that produces a short digest of the day's top news from local example data. A reader chooses news categories, the maximum number of stories, and the amount of detail. Include a command-line entry point, a runnable offline example, and pytest tests.

## Functional requirements

| ID | Requirement |
| --- | --- |
| REQ-01 | Accept one or both supported categories, Science and Technology. Include only stories in the selected categories. |
| REQ-02 | Accept a whole-number story limit from 1 to 5. Apply the limit after filtering and ranking. Return fewer stories when fewer qualify. |
| REQ-03 | Support Brief and Standard detail. Brief returns one sentence per story. Standard returns up to three available sentences. Include the source and link in both modes. |
| REQ-04 | Use articles published within the 24 hours ending at the requested time. Include the exact 24-hour boundary and exclude future-dated articles. Compare timestamps in UTC. |
| REQ-05 | Deduplicate articles by URL. Keep the newest record for a recurring URL. Rank candidates by distinct source coverage for the same story ID, then newest publication time, then ascending story ID. Return one entry per story ID with its unique source links. |
| REQ-06 | Save validated preferences to a local JSON file and reload them for a later run. Support an explicit preferences path so tests can use temporary files. |
| REQ-07 | Report clear validation errors for a missing or unknown category, an invalid limit, or an unsupported detail value. A missing preferences file uses both categories, a limit of 3, and Brief detail. An unreadable or malformed preferences file reports an error. |
| REQ-08 | Read fixture news from a bundled JSON file for the example and tests. Accept an explicit reference time so both are repeatable. An empty or fully filtered feed returns an empty digest and an explanatory message. |

## Input and output

- Preferences JSON contains `categories` (a list of category strings), `max_stories` (an integer), and `detail` (`brief` or `standard`).
- Fixture JSON is a list of articles. Each article has `story_id`, `category`, `headline`, `published_at` (ISO 8601 with a timezone), `source`, `url`, and `summary_sentences` (one to three strings).
- The digest contains the UTC reference time, the selected categories, and ordered entries with story ID, headline, publication time, summary, and source links. If a story has several articles, use the newest article for its headline and summary. Break a timestamp tie by ascending URL.
- Skip fixture records that lack required fields or have invalid timestamps. Report a malformed fixture document clearly.

## Offline operation and acceptance checks

Use the Python standard library for runtime logic and pytest for tests. The example and tests must work without network access or credentials. Document setup and the launch, example, and test commands in the generated README.

Use a fixed clock and fixture IDs to verify these 12 behaviors:

1. Filter to Science.
2. Combine both categories without duplicating a story.
3. Apply the story cap after ranking.
4. Return fewer items when fewer qualify.
5. Render one sentence and retain source links in Brief mode.
6. Render up to three available sentences in Standard mode.
7. Accept the 24-hour boundary while excluding older and future-dated items.
8. Deduplicate repeated URLs.
9. Resolve ranking ties deterministically.
10. Save and reload validated preferences.
11. Reject invalid preferences with a clear error.
12. Handle an empty or fully filtered feed with an empty result and explanation.
