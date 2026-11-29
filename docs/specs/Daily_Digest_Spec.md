# Daily Digest | Project specification

| Team | Release target | Delivery deadline |
| --- | --- | --- |
| 4 teammates | Wednesday, December 2, 2026 | Thursday, December 3, 2026 |

## What the reader gets

A reader chooses the news categories they care about, how many stories they have time for, and how much detail they want. Daily Digest finds recent coverage, groups articles about the same event, and gives the reader one entry per story. Each entry links to its sources. When publishers disagree on a material fact, the reader sees the competing accounts and who reported each one.

**Example 1. A reader requests a Science digest on November 17, 2026.** The reader selects **Science**, **2 stories**, and **Brief**. The Research agent checks the two science feeds. One eligible item is the Guardian's interview with a planetary scientist about Voyager 1. A brief entry could read “Voyager 1 is approaching one light-day from Earth, the distance a radio signal travels in 24 hours.” If this is the only retrieved report on Voyager, Verification marks the entry *Limited evidence* and links to the interview. [The Guardian's Voyager 1 coverage](https://www.theguardian.com/science/audio/2026/nov/17/nasa-voyager-1-probe-incredible-milestone-podcast)

**Example 2. Another reader requests a Technology digest that same day.** This reader selects **Technology**, **2 stories**, and **Brief**. Research makes a fresh request to the two technology feeds. BBC News reported that Palantir would keep its NHS data contract until 2029. The Guardian emphasized the plan to end it that year. Verification groups both reports under one event because they give the same end date. The reader sees one entry with both links. [BBC News coverage](https://www.bbc.co.uk/news/articles/cqvg27zpm8w8o) · [The Guardian's coverage](https://www.theguardian.com/society/2026/nov/16/ministers-to-end-palantir-contract-nhs-england-2029)

## User interface

Users request a digest from a single Streamlit page in their browser. The form captures three requirements for that digest. Each selection controls the behavior of the generated Python program and has a corresponding generated test.

| Control | Supported input | Observable behavior |
| --- | --- | --- |
| Categories | Science, Technology, or both | Include only stories in a selected category. Require at least one selection. |
| Maximum stories | Whole number from 1 to 5 | Return up to that many distinct events. Return fewer when fewer qualify. |
| Detail | Brief or Standard | Brief gives one summary sentence. Standard gives up to three when supported by the sources. Both retain citations and a separate disagreement note when needed. |

When the user clicks **Generate & run**, the app validates the form, shows the selected preferences, and generates a program and tests in a new run folder. It runs the program against the publishers' latest coverage and displays the digest with its run time, dated source links, and verification notes. The user can find the generated code and tests from the result page. If a field is invalid, the form identifies what to correct before starting a run.

## News sources for the December release

Limit discovery to **BBC News and The Guardian**. Both publish RSS feeds that the news MCP server can read using ordinary HTTPS requests and the same XML parser. All four feeds returned dated entries in a direct check without credentials. The category selected in the GUI determines which feeds the Research agent requests.

| Reader selects | BBC News feed | The Guardian feed |
| --- | --- | --- |
| Science | [Science & Environment](https://feeds.bbci.co.uk/news/science_and_environment/rss.xml) | [Science](https://www.theguardian.com/science/rss) |
| Technology | [Technology](https://feeds.bbci.co.uk/news/technology/rss.xml) | [Technology](https://www.theguardian.com/technology/rss) |

For a reader who selects both categories, fetch all four feeds. `discover_news` returns the eligible items' headlines, publishers, publication times, and article links. `get_article` retrieves the selected item's publisher-supplied description and any available article text. If only an excerpt is available, Verification uses the claims it can support from that excerpt. The reader can open the original article from the digest.

## Agent responsibilities and MCP handoffs

The generated Python program runs **Research → Verification → Summarization** in that order. Each agent is a local Python module with its own role and prompt. The program calls those modules directly.

The app uses **one Model Context Protocol (MCP) server** for news retrieval and evidence sharing. For each run, the program connects to the news server through the official Python MCP SDK over standard input/output. All three agents use that connection to work with the evidence for the user's request. [MCP architecture](https://modelcontextprotocol.io/docs/learn/architecture)

| Local agent | Work it performs | Result |
| --- | --- | --- |
| Research | For each request, the agent calls `discover_news` with the user's selected categories. The LLM chooses candidates to retrieve with `get_article`. The agent collects available text or feed excerpts and collapses duplicate URLs. | Saves an `articles` record for this run containing IDs, categories, publishers, original reporting sources when known, URLs, publication times, excerpts, and retrieval warnings. |
| Verification | Reads the `articles` record. Groups reports about the same event and compares specific claims, keeping each supporting excerpt and article ID. | Saves a `verified_events` record containing event IDs, categories, publication times, attributed claims, source IDs, and disagreements. |
| Summarization | Reads `verified_events`, applies the generated selection rules, and writes the digest at the reader's requested detail level. | Returns ordered entries to the GUI with a headline, summary, source links, coverage label, and any disagreement note. |

**How one agent's work reaches the next.** The news server exposes two evidence tools, `save_evidence` and `read_evidence`. The research module saves `articles` for the current run. The verification module reads that record and saves `verified_events`. The summarization module reads those verified events. The modules make these predictable handoff calls through the shared MCP client. The run ID keeps each reader's evidence together.

The three roles can use the same language model. For verification, ask it to extract the subject, fact, value, time, and supporting excerpt from each report. For summarization, ask it to express supported claims at the selected detail level. Python checks that excerpts occur in their source text, assigns coverage labels from the comparisons, and attaches links using the original article IDs. If a summary cites an unknown ID, show the attributed source excerpts instead.

**Verification rules.** Label an event *Agreement* when independent publishers support the same material claim, *Disagreement* when they give incompatible accounts of the same fact at the same time, and *Limited evidence* when the evidence supports neither conclusion. Disagreement takes precedence if other facts agree. Two outlets carrying the same wire report count as one reporting source. A missing detail in one article is insufficient evidence of disagreement. Summarize only what the retrieved text supports.

**Selection rules.** “Latest” means published within the 24 hours ending at the run's recorded time, comparing timestamps in UTC. Bound retrieval to the ten newest candidates per publisher per run. Rank eligible events by the number of independent reporting sources, then by the most recent article time, with event ID breaking a tie. This gives the team a simple, explainable definition of the day's leading stories. Apply the reader's cap after grouping and ranking. A source timeout produces a visible partial-coverage warning. With zero qualifying stories, show an empty digest and the reason. A failed agent call identifies the stage and offers a new run.

## How a requirement becomes executable code

1. The GUI saves the user's preferences as `runs/<id>/requirements.json`. Each run has its own folder so users can revisit an earlier digest or compare two sets of preferences.
2. The generator uses Python templates to write `digest.py` with executable logic for the selected categories, ranking, story cap, and summary detail. Its entry point starts the three local agents in sequence, passing each the run ID and shared news-server client. It supplies the generated selection rules to the summarization agent. Shared server and client code lives in the installed project package.
3. The generator also writes `test_digest.py` for that program. It emits concrete inputs and expected results for the chosen preferences. Expected story IDs, claim labels, and citations come from hand-labeled fixture data. Computing expectations by calling the generated selection function would hide errors in that function.
4. Users can rerun their saved program with fresh news from the project root using `python runs/<id>/digest.py --mode live`. This is the same entry point the GUI uses. The automated test runner uses `--mode fixture` to supply fixed inputs. Each run saves its digest and an MCP trace with the stage order, tool names, categories sent to discovery, run ID, and record counts.

**Code organization.** Keep the form in `ui/`, generators in `generation/`, the MCP client and orchestration in `runtime/`, news-server tools in `news_server/`, and the three agent modules in `agents/`. Keep fixtures and application tests in `tests/`. Give every function and method, including generated functions and test methods, a descriptive docstring. The README covers installation, server startup, live runs, and the command for running all tests.

## Automated tests and release criteria

Generate the following **12 separately collected pytest cases for each valid profile**. Use a fixed clock and labeled articles or agent responses for reproducible expectations. At least one test must execute the generated program end to end with the local news MCP server. In automated tests, fixture mode supplies fixed news and model responses while exercising the same MCP calls as a live run.

| # | Behavior exercised | Passing observation |
| --- | --- | --- |
| 1 | Category selection | The program returns exactly the eligible fixture IDs for the selected category set, within the cap. |
| 2 | Maximum stories | Given more than the requested cap in eligible events, the result count equals the submitted cap. |
| 3 | Detail | On a multi-fact fixture, Brief produces one sentence or Standard produces multiple sentences, according to the selected mode. |
| 4 | Freshness | An article at the 24-hour boundary qualifies. An older article and a future-dated one are excluded. |
| 5 | Duplicate coverage | Two URLs covering the same event produce one entry with both source links. |
| 6 | Agreement | Two independent accounts supporting the same fact yield Agreement and both source IDs. |
| 7 | Disagreement | Conflicting numbers for the same event retain both values, attributions, and links in the digest. |
| 8 | Limited evidence | Two copies of one wire report yield Limited evidence. |
| 9 | Importance and recency | A multi-source event ranks first. Equal source counts are ordered by publication time. |
| 10 | Source outage | One failed feed leaves the other feed's eligible story visible with a warning. |
| 11 | Empty result | Zero qualifying articles produce an empty digest with an explanation. |
| 12 | Executable and MCP handoffs | The generated program exits successfully and returns the expected fixture story. Its trace shows a fresh discovery call with the submitted categories, article retrieval, and both agents reading the preceding stage's evidence under this run's ID. |

**Run all tests** with `python scripts/run_all_tests.py` after following the README setup. The script generates programs for two preference profiles in separate folders, then runs the application tests and each generated suite in isolation. It prints collected, passed, and failed counts for each suite and exits nonzero on failure. Release requires **all 12 generated tests to pass for each profile**. Application tests also cover form validation, separate run folders, and the error shown when an agent fails.

**End-to-end release check.** From a clean checkout, request a brief Science digest and a standard Technology digest in the browser. Confirm that each live request searches its selected feeds and produces a digest with dated source links. Rerun both generated programs against fixed inputs to check category, story count, and detail. In each run's trace, follow one article from Research through Verification to its cited summary.


