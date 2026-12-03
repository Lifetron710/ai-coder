# PART 4 of 4 — GUI, ingestion, documentation, end-to-end check (author: Student 4)

Attached: both spec documents. Pasted below: config.py, events.py, usage.py, run_store.py, runner.py, coordinator.py, tests/fakes.py (and the plan schema in the Shared Context). Use them exactly. At the end, also review the pasted code for integration mismatches and list them.

## Files to produce
app.py, ai_coder/doc_ingest.py, ai_coder/gui_helpers.py, scripts/smoke_e2e.py, tests/test_doc_ingest.py, README.md, examples/daily_digest_requirements.md, docs/REPORT_OUTLINE.md, docs/DEMO_SCRIPT.md.

## doc_ingest.py
- `ingest_files`: for each (name, bytes):
  - `.md`/`.txt`: UTF-8, falling back to UTF-8-sig then cp1252
  - `.pdf`: `pypdf.PdfReader(io.BytesIO(data))`, page texts joined
  - `.docx`: `docx.Document(io.BytesIO(data))`, paragraphs plus table rows joined with " | "
  - Reject other types and >10 MB files with a manifest error (do not crash).
  
  Combine as `===== FILE: <name> =====\n<text>\n` in upload order. Return the text and manifest. Warn in the manifest if extracted text is empty (e.g. a scanned PDF).

## gui_helpers.py
`zip_project(project_dir) -> bytes` (excluding caches); `file_language(path)` for `st.code`; `format_command_result`; `load_run_view(run_dir)` → dict with status, plan, files, usage (`UsageTracker.load`), test loop summary, task assignments, execution output, and the last 200 log lines; `worker_table(events)`.

## app.py (Streamlit; `streamlit run app.py`)
- `st.set_page_config(page_title="AI Coder", layout="wide")`. Load settings with `require_keys=False`. The sidebar shows the model ID, configured key LABELS (e.g. "primary configured, backup optional"), and a warning when no keys are configured (Generate disabled). It never shows key values.
- **Describe:**
  - `st.file_uploader(accept_multiple_files=True, type=["md","txt","pdf","docx"], on_change=_on_upload, key="uploads")`. The `_on_upload` callback calls `ingest_files` and writes the text into `st.session_state["brief_text"]`. Do this in a callback, not after the text_area is instantiated, which raises a Streamlit error.
  - `st.text_area("Requirements", key="brief_text", height=320)`.
  - A "Load Daily Digest sample" button that fills the text from `examples/daily_digest_requirements.md` (also via callback).
  - **Generate** button. Empty or whitespace input → `st.error` ("Please describe the application or upload requirement documents"). Over `max_brief_chars` → error.
- **Generate:** create `Coordinator(settings, progress=cb)` and call `generate_sync`. Inside `st.status("Generating…", expanded=True)`, keep one `st.empty()` placeholder per agent: orchestrator_agent, coding_agent_1..3 (show only the instantiated workers), testing_agent, runner. The progress callback updates each with state icon, current task/attempt, and message. Show a live "Test loop" line ("Attempt 1/3 — 75% (9/12)"). On completion set the status label/state (complete/error) and store `current_run_id` in session_state. Each Generate click = new run.
- **Results** (for `current_run_id`, or a run picked in the sidebar "Past runs" selectbox from `RunStore.list_runs`, which enables replay without keys):
  - Banner: succeeded (green), below_threshold (yellow: "best-so-far version from attempt N returned after 3 retries"), failed (red: "Generation stopped at stage: X", while completed files and usage are still shown).
  - Tabs:
    1. **Overview**: plan summary; the requirements table; the task breakdown table showing task → assigned worker, depends_on, files; the test-loop history table (attempt, collected, passed, pass %, APP_BUG/TEST_BUG/AMBIGUOUS counts) with `st.bar_chart` of the pass %.
    2. **Source**: file selectbox (excluding tests) + `st.code`.
    3. **Tests**: test files + `reports/test_plan.json` (test → REQ IDs) + the latest triage verdicts table.
    4. **Run instructions**: render the project README.md.
    5. **Run example and tests**: button → `run_project(run_dir, settings, save=True)` inside a spinner. Show example output (`st.code`), exit codes, metrics (collected/passed/failed/errors/pass %/threshold met), failure details in expanders, and timeouts flagged.
    6. **Model usage**: `st.json(usage)` showing the exact usage.json; if partial → `st.warning` listing the partial call IDs ("see run log"); per-key table using the labels saved in `key_usage.json` and per-agent table; download button for usage.json.
    7. **Logs**: tail of run_log.jsonl and mcp_audit.jsonl.
  - "Download project (.zip)" button.
- Wrap rendering in try/except so one broken artifact shows an error box rather than crashing the page.

## scripts/smoke_e2e.py (offline end-to-end check using FakeTransport)
It runs the full Coordinator pipeline in a temporary runs dir with a scripted FakeTransport covering the orchestrator plan, 3 coding tasks + integration task, a 12-test suite, one triage round, and one fix. Then it asserts:
- state is succeeded
- `usage.json` has the exact shape
- `key_usage.json` attributes the scripted successful calls to `primary`
- `execution_output.json` exists
- `run_project` exit 0

Label it clearly in the output: "FAKE MODEL — for pipeline verification only, never use for demo/report numbers". Model ID `fake-model`. Delete the temp dir unless `--keep`.

## README.md (root) must cover
- Overview and architecture diagram (ASCII): GUI → Coordinator → MCP server (per-agent stdio sessions) → orchestrator_agent → 2–3 coding_agent workers → testing_agent ⇄ coding_agent loop → runner.
- Agent roles table (reads/writes via MCP, permissions, model). MCP tools table. Test-fix loop explanation (≥10 tests, 80%, 3 retries, best-so-far, APP_BUG vs TEST_BUG triage).
- Installation (venv, `pip install -r requirements.txt`, Python 3.11). Credentials: copy `.env.example` → `.env`, set your personal `DEEPSEEK_API_KEY`, optionally set `DEEPSEEK_API_KEY_BACKUP`, and confirm `DEEPSEEK_MODEL`. Explain primary-first key selection and the optional live check; `python scripts/check_setup.py --ping`.
- Startup: `streamlit run app.py`.
- Replay from a clean checkout: `python scripts/run_project.py <demo-run-id>` (no keys needed).
- Usage tracking: what is counted and how partial is handled.
- Run folder layout. Running AI Coder's own tests (`python -m pytest`) and `scripts/smoke_e2e.py`. Troubleshooting (429s, missing keys, Windows notes, timeouts).
- Team table with placeholders (Student 1–4: name, ID, owned files). Submission checklist (TAs chohn1@uci.edu and yunyad1@uci.edu added to the repo, ZIP, MP4 demo, ≥2-page PDF report, peer evaluation, per-student commits).

## examples/daily_digest_requirements.md
A detailed SAMPLE requirement document for the Daily Digest paragraph from AI_Coder_Spec.md: numbered functional requirements (preferences by category, curation/ranking of the day's top stories, concise summaries, digest length limits, persistence of preferences, input validation, offline fixture news source), data formats, edge cases, and non-functional notes. Mark it at the top: "SAMPLE — replace with the team's signed-up functional requirements for the graded demo." Design it so a 12-test suite is natural.

## docs/REPORT_OUTLINE.md and docs/DEMO_SCRIPT.md
- Report outline mapped to the required sections (Introduction; System design & workflow incl. input parsing and data flow; Model roles & tools incl. MCP usage and why; Error handling/fault tolerance incl. key failover, stage stops, best-so-far, triage; Reflection). Include bullet prompts and which artifacts and figures to pull from a run (task_assignments, test_loop_summary, usage.json, key_usage.json). Target ≥2 pages and PDF output.
- Demo script (MP4): step-by-step shot list that follows the course requirements: input requirements through the GUI → generation with agent progress → generated code + tests → Run example and tests showing ≥10 tests, ≥8 passing → model usage report → (optional) replay via CLI.

## Final integration review (after the files)
List every mismatch you notice between the pasted Part 1–3 code and the contracts (names, signatures, file paths, status values), with the exact fix for each.

## Done criteria
`python -m pytest -q` and `python scripts/smoke_e2e.py` pass offline. `streamlit run app.py` loads without keys (Generate disabled, past runs viewable) and works end-to-end with keys.