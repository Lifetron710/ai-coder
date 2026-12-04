# AI Coder

AI Coder is a UCI SWE 119 team project. It takes a software brief through a Streamlit interface and produces a runnable Python project, a pytest suite, and a model usage report. The [course requirements](docs/assignment/SWE119_Final_Project_Requirement.md), [AI Coder specification](docs/specs/AI_Coder_Spec.md), and [Part 4 implementation prompt](docs/prompts/Part_4_Prompt.md) describe the deliverables.

## Quick start

From the repository root, create a Python 3.11 virtual environment and install the dependencies.

```sh
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m streamlit run app.py --server.maxUploadSize 10
```

On Windows PowerShell, create the environment with `py -3.11 -m venv .venv` and activate it with `.\.venv\Scripts\Activate.ps1`. If shell activation is unavailable, use `.\.venv\Scripts\python.exe -m streamlit run app.py --server.maxUploadSize 10` and the same interpreter for install and test commands.

Open the local URL printed by Streamlit. Saved runs are viewable without credentials. Add your DeepSeek key to generate a new project. Replay works without a key.

### Set up DeepSeek

Copy `.env.example` to `.env` and set `DEEPSEEK_API_KEY` to your own key. Set `DEEPSEEK_API_KEY_BACKUP` only if you have a second key. The default model is `deepseek-flash`. Set `DEEPSEEK_MODEL` to use another model.

Run `python scripts/check_setup.py` to check setup. Add `--ping` to test the key with a live request.

## Use the GUI

1. In **Workspace**, paste requirements or upload one or more MD, TXT, PDF, or DOCX files. Each file can be up to 10 MB. The startup option sets the server limit, and document ingestion also enforces it. The editor shows extracted text in upload order. Check the per-file warnings, especially for scanned PDFs with no text layer. Edit the brief as needed.
2. **Load Daily Digest Sample** fills the editor with the [sample requirements](examples/daily_digest_requirements.md). Use the team's assigned functional requirements for the graded demo. For a smaller first live test, upload the [Word Counter brief](examples/word_counter_requirements.md).
3. Click **Generate Project**. Each submission creates a new run. Follow the orchestration, coding workers, integration, testing, and repair progress. Generation can succeed, return a best-so-far version below the threshold, or report the stage that stopped. The execution report separately shows the Runner exit code and test outcome.
4. Open **Overview** for requirements, task assignments, and test history. Browse **Source**, **Tests**, and **Run instructions**. Use **Run example and tests** to execute the saved project where the runner is available. Check **Model usage** and **Logs** for usage totals, call IDs, and MCP activity.
5. Use **Download project (.zip)** for the generated project and **Download usage.json** for the original per-model report. Reopen a saved run from **Past runs** in the sidebar.

## Architecture

```text
Streamlit GUI --> Coordinator
                     |
                     +--> MCP artifact server (one stdio session per agent)
                     |      |-- Orchestrator --> task plan
                     |      |-- Coding pool (2-3 workers) --> source + example
                     |      `-- Testing Agent <--> coding fixes (through Coordinator)
                     |
                     `--> Runner --> example + pytest results
```

The Coordinator schedules coding tasks according to the plan's dependencies and runs integration checks before testing. Agents exchange artifacts through the bundled server and client. The server limits access to the current run and checks each agent's role before writing. The Runner is local Python code.

| Agent | Reads through MCP | May write through MCP | Model |
| --- | --- | --- | --- |
| Orchestrator | Requirements brief | `build_plan.json`, `build_plan.md` | Backend-configured model |
| Coding workers | Plan, assigned files and relevant context, application bug reports | Files in `project/` outside `project/tests/` | Backend-configured model |
| Testing Agent | Brief, plan, source and public interfaces, test and failure artifacts | `project/tests/`, `reports/test_plan*.json`, `reports/triage_*.json` | Backend-configured model |

| MCP tool | Purpose |
| --- | --- |
| `read_artifact(path)` | Read an allowed text artifact using a run-relative path. |
| `write_artifact(path, content)` | Save text to a path permitted for the agent's role. |
| `list_artifacts(prefix)` | Discover accessible paths in the run. |

The test loop checks for at least **10 collected tests** and **80% passing**. If the brief asks for `scripts/run_all_tests.py`, the runner also checks that it passes. It allows the initial attempt plus up to **three repair rounds** by default. The Testing Agent corrects `TEST_BUG` assertions and sends `APP_BUG` findings to coding workers. The run records ambiguous findings and restores the best available project-and-tests snapshot if the threshold is missed. Integration or model failures can leave partial results available in the GUI.

### Runs and usage

```text
runs/<run-id>/
  brief.md, input_manifest.json, build_plan.json, build_plan.md, status.json
  project/                     source, example.py, tests/, README.md, requirements.txt
  reports/                     task assignments, test plan, attempts, triage, JUnit, test-loop summary
  snapshots/                   intermediate project and test snapshots
  execution_output.json, execution_output.txt
  usage.json, usage_meta.json, key_usage.json
  run_log.jsonl, mcp_audit.jsonl
```

The shared instrumented client counts dispatched model calls, including retries and requests that fail after dispatch. It sums provider-reported token counts. `usage.json` maps each model ID to `numApiCalls` and `totalTokens`. Per-key and per-agent breakdowns are stored separately. When usage is partial, the GUI lists affected call IDs from `usage_meta.json` for cross-checking against the run log.

## Tests and replay

```sh
python -m pytest -q
python -m pytest -q tests/test_doc_ingest.py
python scripts/smoke_e2e.py
```

The smoke test uses a self-contained Score Board fixture, real MCP handoffs, and `FakeTransport` to exercise generation and repair. The default command cleans up the temporary artifacts. `--keep` prints a temporary run path for inspection. Its usage numbers are scripted. The test checks that configured fixture labels account for the reported calls and tokens, whichever labels the backend selects.

To replay a run from a fresh checkout, the checkout must contain the full Runner and the selected run must be present under `runs/`. Substitute a saved run ID.

```sh
python scripts/run_project.py <run-id> --no-save
```

The Runner executes `example.py` and pytest in the generated project directory without making model calls. Omit `--no-save` to update the reports. Check the generated README for application launch and dependency instructions. Runs and snapshots are ignored by default. A clean-checkout demo replay still needs an approved, reviewed run in the submission repository. Use a targeted run exception and keep snapshots out of the archive.

### Troubleshooting

- **Generate is disabled:** Check the backend revision, model key configuration, and sidebar message. Saved artifact browsing remains available.
- **Rate limit or invalid key:** Check provider quota and the attempted key label in the run log. If the backend supports failover, configure another permitted personal key.
- **Timeout or failed stage:** Review the stage banner, Logs, and execution output. A saved report may still be available. Use the timeout settings in the current backend's `.env.example` where applicable.
- **Runner is unavailable:** Load the full Part 3 backend to execute projects. The GUI can display execution reports already present on disk.

## Group 3

| Student Name     | Student ID | GitHub      | Work                                                                     |
| ---------------- | ---------- | ----------- | ------------------------------------------------------------------------ |
| Tony Yuxiang Pan | 11233108   | Lifetron710 | MCP setup, model usage, DeepSeek backend, coordinator, and testing agent |
| Minh Tan Do      | 13874884   | Yowleer     | Planning, coding agents, worker pool, and plan schema                    |
| Helin Yin        | 96091720   | ChrisBigYin | Example smoke test, GUI test plan fix, and MCP integration fixes         |
| Nanfang Yang     | 14544976   | Nanfang3025 | Streamlit GUI, document input, sample briefs, and demo tools             |

Share the repo with Dr. Zimmermann, Yunyan Ding, and Ha Na Cho. Put Group3 in the GitHub repo name and in the ZIP, MP4, and PDF file names. Each person also submits the peer evaluation.
