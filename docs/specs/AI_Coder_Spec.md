# SWE 119 AI Coder

**Repository** `swe119-ai-coder` · **Release target** December 2, 2026 · **Submission** December 3, 2026

The AI Coder turns a plain-language prompt into a runnable Python project. A developer describes the application in a Streamlit GUI and receives source files, a pytest suite, and instructions for running both.

## Daily Digest example

> The Daily Digest is a news software application that provides users with a curated summary of the most important news stories of the day. Users can customize their preferences and receive a concise digest of the latest news in their chosen categories.

Paste this paragraph into the prompt box and select **Generate**. For the graded demo, the assignment also asks for the team’s functional requirements. Enter those in the same box alongside the description.

## User workflow

1. **Describe the application.** Type or paste a prompt and select **Generate**. A short description can express the requested behaviors directly. A developer with an existing text or Markdown file can upload it to populate the same box. The GUI flags empty input.
2. **Generate the project.** The GUI shows which agent is working and saves each completed stage under a unique run ID. Each submission starts a fresh run, even when it revises an earlier brief.
3. **Inspect and run.** The results page displays the generated source, tests, and run instructions and offers the project as a download. **Run example and tests** executes a non-interactive example followed by the test suite. The page shows the example output, test counts, failure details, and the run’s model usage report.

## Agent workflow and MCP

A Python coordinator starts the bundled Model Context Protocol (MCP) server over standard input/output and stores the submitted brief under a new run ID. It then schedules three agents in sequence. Each agent uses an MCP client to call the server’s `read_artifact` and `write_artifact` tools. The coordinator starts the next agent once the preceding agent has published its output.

| Agent | Reads through MCP | Publishes through MCP |
| --- | --- | --- |
| Requirements | The submitted brief | A build plan containing the requested behaviors, input and output formats, edge cases, and a public interface for the generated program. |
| Code | The brief and build plan | Python source implementing the brief, the program’s entry point, dependencies, a runnable example, and application launch instructions. |
| Test | The brief, build plan, and implemented public interface | A pytest suite with representative inputs, expected outputs, fixtures, and the test command. Expected values come from the specified behavior and fixture data. |

The agents may share one model. Each has its own instructions and can publish only its stage’s artifacts. The MCP server confines artifact reads and writes to the current run. The Requirements agent uses the submitted text as its source and records any implementation assumptions in the build plan.

## Generated project and execution

Each run lives in `runs/<run-id>/`. Its `project/` directory contains the application, `example.py`, `tests/`, dependency declarations, and a README with copyable setup, launch, and test commands. The original brief, build plan, execution output, and `usage.json` sit alongside the project.

The GUI and the repository command `python scripts/run_project.py <run-id>` use the same runner. It runs `python example.py` and `python -m pytest tests` in the generated project, captures each command’s output and exit status, and returns a nonzero status if either fails. The example and tests use local fixtures for external services so a saved run can be replayed. The generated README also gives the command for starting the application with live inputs.

Each generated suite contains at least 10 runnable cases. The release threshold is 80% of collected cases passing. The Daily Digest demo targets 12 cases, which requires at least 10 passes.

## Model usage and failures

All three agents make model requests through one instrumented client. For each run, `usage.json` maps each model ID to an object with numeric fields `numApiCalls` and `totalTokens`. The client counts every request sent, including retries, and sums token usage from provider responses across agents using that model. If a response lacks usage data, the GUI marks the total as partial and identifies the affected call in the run log.

If a model request or MCP handoff fails, generation stops at the affected stage. The GUI identifies the stage and retains completed files and usage data. The runner gives each command a timeout and preserves its output on failure. Generated processes run in their own working directory with model credentials excluded from their environment.

## Delivery

The repository includes the GUI, coordinator, agents, MCP client and server, runner, and dependency declarations. The root README covers installation, model credentials, startup, and replaying a run from a clean checkout. Each code file carries its author’s name and student ID in a header comment. Function and method comments explain their purpose and key implementation choices, including how usage is counted.

The team shares the GitHub repository with the TAs and submits its ZIP, an MP4 demo, and a PDF report of at least two pages. The demo follows the submitted prompt through generated code, execution, test results, and model usage. The report covers the system’s purpose, workflow, model roles and MCP tools, error handling, and lessons learned. Each teammate contributes through their own commits and completes the peer evaluation.
