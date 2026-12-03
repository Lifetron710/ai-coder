<!-- Author: Minh Tan Do | Student ID: 13874884 -->
<!-- Project: SWE 119 AI Coder (swe119-ai-coder) -->
<!-- File: README.md — Setup, architecture, MCP roles, usage tracking, and replay guide. -->

# SWE 119 AI Coder (`swe119-ai-coder`)

**AI Coder** is a batteries-included multi-agent software engineering system built with the **Model Context Protocol (MCP)** and **Google Gemini** (`GEMINI_MODEL`, default `gemini-4-hydrogen`). Users paste or upload requirement specifications (`.md`, `.txt`, `.pdf`, `.docx`) in a Streamlit GUI and receive a complete, deterministic Python package, runnable offline example (`example.py`), traced `pytest` suite (`≥10` test cases, target `12`, release threshold `≥80%` passing), copyable run instructions, and an audited per-model API usage report (`usage.json`).

---

## System Architecture

Every agent communicates with run artifacts exclusively through a dedicated **stdio MCP server** (`python -m ai_coder.mcp_server`) launched per agent instance with run-directory confinement and role-enforced write permissions:

```text
+-----------------------------------------------------------------------------+
|                         Streamlit GUI (app.py)                              |
|   Upload .md/.txt/.pdf/.docx or paste brief -> Live Progress -> 7 Tabs      |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
|                     Coordinator (ai_coder/coordinator.py)                   |
|   RunStore (runs/<run-id>/)  |  InstrumentedLLMClient + Round-Robin KeyPool |
+--------+-----------------------+-------------------------+------------------+
         |                       |                         |
         | stdio MCP             | 2-3 parallel            | stdio MCP
         | (role=orchestrator)   | stdio MCP sessions      | (role=testing)
         v                       v (role=coding)           v
+-------------------+   +------------------------+   +------------------------+
| orchestrator_agent|   | coding_agent_1 .. _3   |   |     testing_agent      |
| Reads brief.md    |-->| Parallel DAG execution |<=>| Writes >=10 pytest     |
| Publishes         |   | Implements owned files |   | cases (target 12) +    |
| build_plan.json & |   | Fixes integration &    |   | APP_BUG vs TEST_BUG    |
| build_plan.md     |   | triaged APP_BUG items  |   | triage (max 3 retries) |
+-------------------+   +------------------------+   +-----------+------------+
                                                                 |
                                                                 v
                        +-----------------------------------------------------+
                        |            Shared Runner (ai_coder/runner.py)       |
                        | Scrubbed child env (API keys stripped), timeouts:   |
                        |   1. python example.py                              |
                        |   2. python -m pytest tests --junitxml=...          |
                        +-----------------------------------------------------+
```

---

## Agent Roles & MCP Permissions

All agents share the configured Gemini model (`GEMINI_MODEL`) through one `InstrumentedLLMClient`, while each agent instance connects to its own role-bound `mcp_server.py` subprocess over `stdio`:

| Agent | Instances | Model | Reads via MCP | Publishes (Write Scope) via MCP | Denied Writes |
| --- | --- | --- | --- | --- | --- |
| `orchestrator_agent` | 1 | `GEMINI_MODEL` | `brief.md` | `build_plan.json`, `build_plan.md` | Everything else (cannot touch `project/**`) |
| `coding_agent` | 2–3 parallel workers (`coding_agent_1..3`) | `GEMINI_MODEL` | `brief.md`, `build_plan.json`, dependency & context files under `project/**` | `project/**` *except* `project/tests/**` (further scoped per task ownership) | `project/tests/**`, `build_plan.*`, `reports/**` |
| `testing_agent` | 1 | `GEMINI_MODEL` | `brief.md`, `build_plan.json`, all `project/**` files | `project/tests/**`, `reports/test_plan*.json`, `reports/triage_*.json` | Application source (`project/**` outside `tests/`), `build_plan.*` |

> **Security & Isolation:** All roles are blocked from reading any `.env*` path (`READ_DENY = ["**/.env*", "**/.env*/**"]`), paths are validated against traversal/symlinks via `safe_join`, and every tool invocation (success or failure) is appended to `runs/<run-id>/mcp_audit.jsonl`.

### Bundled MCP Tools (`ai_coder/mcp_server.py`)

| MCP Tool | Arguments | Return Format | Purpose |
| --- | --- | --- | --- |
| `read_artifact` | `path: str` | UTF-8 `str` | Read a run-relative POSIX artifact (`brief.md`, `build_plan.json`, `project/...`). |
| `write_artifact` | `path: str, content: str` | JSON `{"ok": true, "path": "...", "bytes": N}` | Atomically write a UTF-8 file (up to 1 MiB) if allowed by the server's startup `--role`. |
| `list_artifacts` | `prefix: str = ""` | JSON list of POSIX `str` paths | List readable run-relative artifacts matching `prefix` (excluding caches and snapshots). |

---

## Bounded Test-Fix Loop & Failure Triage

After `coding_agent` workers implement the task DAG and pass baseline `integration_check` (`compileall`, package import, and `python example.py`), `TestFixLoop` (`ai_coder/test_loop.py`) drives verification:

1. **Suite Generation & Static Audit (Attempt 0):** `testing_agent` generates a deterministic, offline `pytest` suite targeting **12 tests** (minimum **10** runnable cases). `code_inspect.audit_tests` scans ASTs to reject tautologies (`assert True`, `assert x == x`), missing assertions, `pytest.skip`/`xfail`, network imports (`socket`, `urllib`, `requests`), or long sleeps. If `< 10` tests are collected or static issues exist, `extend_suite` repairs them before scoring Attempt 0.
2. **Release Threshold & Retries:** The goal is **≥80% of collected tests passing** with a valid suite (`≥10` tests, 0 audit violations). Up to **3 repair retries** run (`attempt_1` .. `attempt_3`).
3. **Failure Triage (`APP_BUG` vs `TEST_BUG`):** On every failing attempt, `testing_agent.triage()` cross-checks each failure against `brief.md` and `build_plan.json`:
   - **`APP_BUG`:** Traceable requirement violation in application code (`confidence >= 0.6`). Routed to `CodingWorkerPool.run_fixes` grouped by owning task; overlapping file edits are merged automatically. Workers can return evidence-backed `disputes` if a bug report contradicts the specification.
   - **`TEST_BUG` / `AMBIGUOUS` / `ENVIRONMENT`:** Hallucinated assertion, wrong derivation, or overly strict formatting check in the test itself. Fixed directly in `project/tests/**` by `testing_agent` (only applied if the updated test file compiles and passes `audit_tests`), so `coding_agent` never chases a flawed test.
4. **Best-So-Far Snapshot Rollback:** Every attempt snapshots `project/` (both app code and tests together) under `runs/<run-id>/snapshots/attempt_<n>/`. If 80% is not reached after 3 retries—or if a later retry regresses—the strongest snapshot is automatically restored (`state = "below_threshold"`).

---

## Installation

Requires **Python 3.11** (Python `≥3.10` is required by `mcp`).

### Option A: `venv` (Standard Python)

```bash
python3.11 -m venv .venv
# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate

python -m pip install -r requirements.txt
```

### Option B: Conda

```bash
conda create -n swe119 python=3.11 -y
conda activate swe119
python -m pip install -r requirements.txt
```

---

## Model Credentials & Key Pool Configuration

1. Copy `.env.example` to `.env` in the repository root:
   ```bash
   # Windows (PowerShell):
   Copy-Item .env.example .env
   # macOS / Linux:
   cp .env.example .env
   ```
2. Edit `.env` to confirm `GEMINI_MODEL` and provide up to four student Gemini API keys:
   ```ini
   GEMINI_MODEL=gemini-4-hydrogen
   GEMINI_API_KEY_STUDENT_1=your-real-key-1
   GEMINI_API_KEY_STUDENT_2=your-real-key-2
   GEMINI_API_KEY_STUDENT_3=your-real-key-3
   GEMINI_API_KEY_STUDENT_4=your-real-key-4
   ```
   *(Placeholder values starting with `<` or `YOUR` and blank entries are treated as unset.)*
3. **Round-Robin Quota Spreading:** `KeyPool` (`ai_coder/key_pool.py`) rotates consecutive LLM calls across all configured student keys (`student_1` … `student_4`) in round-robin order. On HTTP `429` rate limits, that key enters exponential cooldown (`30s` up to `300s`) while requests fail over to ready keys; `401`/`403` invalid keys are disabled for the run. Raw API keys are **never** logged, written to artifacts, or shown in the GUI—only labels `student_1..student_4`.
4. Verify your local installation and optionally ping each configured key:
   ```bash
   python scripts/check_setup.py
   python scripts/check_setup.py --ping
   ```

---

## Running the Streamlit GUI

```bash
streamlit run app.py
```

- **Without API keys:** The app loads cleanly, flags that no keys are configured, disables **Generate**, and lets you browse, inspect, download, and execute any saved run under **Past runs** in the sidebar.
- **With API keys:** Upload `.md`/`.txt`/`.pdf`/`.docx` requirement files (or click **Load Daily Digest sample** / paste requirements), click **Generate**, watch per-agent progress live, and inspect the 7 results tabs (**Overview**, **Source**, **Tests**, **Run instructions**, **Run example and tests**, **Model usage**, **Logs**).

---

## Replaying a Saved Run from a Clean Checkout (No Keys Needed)

Both the Streamlit GUI and the CLI use the shared runner (`ai_coder/runner.py`) to execute `python example.py` followed by `python -m pytest tests` inside `runs/<run-id>/project/` with model credentials scrubbed from the child environment:

```bash
python scripts/run_project.py <demo-run-id>
```

Use `--no-save` to inspect output without updating `execution_output.json` / `execution_output.txt`. If `<demo-run-id>` does not exist, the script lists all available run IDs in `runs/`.

---

## Model Usage Tracking

All LLM calls across `orchestrator_agent`, `coding_agent_1..3`, and `testing_agent` pass through a single `InstrumentedLLMClient` backed by `UsageTracker` (`ai_coder/usage.py`):

- **`runs/<run-id>/usage.json`** follows the exact course schema:
  ```json
  {
    "gemini-4-hydrogen": {
      "numApiCalls": 11,
      "totalTokens": 28450
    }
  }
  ```
- **What is counted:** Every physical request dispatched to the provider—including transient HTTP retries, JSON schema/syntax repair re-asks, and failed attempts—increments `numApiCalls`. Token counts (`totalTokens`) are summed **strictly from provider `usage_metadata` responses** and are **never estimated or fabricated**.
- **Partial usage handling:** If a provider response omits `usage_metadata` (`ok_no_usage`) or a connection drops after dispatch (`error_unknown_usage`), `usage_meta.json` sets `"partial": true` and lists the affected `partial_call_ids`, `run_log.jsonl` records a `usage_partial` event with the `call_id`, and the GUI displays a warning banner on the **Model usage** tab.
- **Per-key & per-agent telemetry:** `key_usage.json` records `numApiCalls` and `totalTokens` per `student_1..student_4` label; `usage_meta.json` records `by_agent` totals and individual `CallRecord` entries.

---

## Run Directory Layout

```text
runs/<run-id>/                       # YYYYMMDD-HHMMSS-<6-hex>
  brief.md                           # Combined requirement text submitted by user
  input_manifest.json                # Per-file ingestion metadata & warnings
  build_plan.json / build_plan.md    # Validated requirement & task DAG plan
  project/                           # Standalone generated Python package
    <package>/__init__.py, __main__.py, *.py
    fixtures/*.json                  # Offline fixtures used by example.py
    example.py                       # Non-interactive deterministic demo (<30s)
    requirements.txt                 # pytest
    README.md                        # Copyable setup, live launch, example, test cmds
    tests/test_*.py                  # >=10 deterministic pytest cases
  reports/
    task_assignments.json            # Task -> coding_agent_1..3 worker mapping
    integration_check.json           # Compile, import, and example check output
    test_plan.json                   # Test ID -> REQ/EDGE traceability & derivations
    junit_attempt_<n>.xml            # Per-attempt JUnit XML reports
    test_attempt_<n>.json            # Per-attempt summary & static audit findings
    triage_attempt_<n>.json          # APP_BUG / TEST_BUG verdicts & confidence
    test_loop_summary.json           # Attempt history, best_attempt, triage_totals
    junit_final.xml                  # Final verification JUnit XML
  snapshots/attempt_<n>/             # Git-ignored full project/ copies for rollback
  execution_output.json / .txt       # Shared runner output & pass-rate summary
  usage.json / usage_meta.json / key_usage.json
  run_log.jsonl / mcp_audit.jsonl / status.json
```

---

## Running AI Coder's Own Tests & Offline E2E Smoke Check

`pytest.ini` restricts collection to `tests/` (`norecursedirs = runs .git .venv`) so generated projects under `runs/` are never mixed into AI Coder's own unit tests:

```bash
# Run all unit & integration tests offline:
python -m pytest -q

# Run full offline Coordinator + MCP + worker pool + triage smoke check (FakeTransport):
python scripts/smoke_e2e.py
```

*(Note: `smoke_e2e.py` uses `FakeTransport` with model ID `fake-model` strictly to verify pipeline wiring offline—never use its numbers for demos or reports.)*

---

## Troubleshooting

- **HTTP 429 / Resource Exhausted:** Configure all four `GEMINI_API_KEY_STUDENT_1..4` keys in `.env` so `KeyPool` spreads concurrent `coding_agent` requests across four quotas. Increase `AI_CODER_KEY_COOLDOWN_S` (default `30`) in `.env` if rate limits persist.
- **Generate button disabled / Missing keys:** Verify `.env` exists in the repo root and keys do not begin with `<` or `YOUR`. Run `python scripts/check_setup.py` to confirm which `student_1..4` labels loaded.
- **Windows file locking or process cleanup:** `run_store.py` uses non-blocking `msvcrt` byte-range locks beyond EOF so concurrent MCP child processes safely append to `mcp_audit.jsonl`, and `runner.py` terminates timed-out child trees with `taskkill /PID ... /T /F`. Use Python 3.11 from a single environment (`conda activate swe119` or `.venv`).
- **Command or LLM timeouts:** Override defaults via environment variables in `.env` if needed: `AI_CODER_LLM_TIMEOUT_S=240`, `AI_CODER_EXAMPLE_TIMEOUT_S=60`, `AI_CODER_PYTEST_TIMEOUT_S=180`, `AI_CODER_MCP_TIMEOUT_S=30`.

---

## Team Members & File Ownership

| Member | Name | Student ID | Owned Files |
| --- | --- | --- | --- |
| Student 1 (`[P1]`) | `<STUDENT_1_NAME>` | `<STUDENT_1_ID>` | `requirements.txt`, `.env.example`, `.gitignore`, `pytest.ini`, `ai_coder/__init__.py`, `config.py`, `events.py`, `key_pool.py`, `usage.py`, `llm_client.py`, `run_store.py`, `permissions.py`, `mcp_server.py`, `mcp_client.py`, `scripts/check_setup.py`, `tests/fakes.py`, `tests/test_key_pool.py`, `tests/test_usage.py`, `tests/test_mcp.py` |
| Student 2 (`[P2]`) | `<STUDENT_2_NAME>` | `<STUDENT_2_ID>` | `ai_coder/plan_schema.py`, `ai_coder/worker_pool.py`, `ai_coder/agents/__init__.py`, `base.py`, `prompts.py`, `orchestrator_agent.py`, `coding_agent.py`, `tests/test_plan_schema.py`, `tests/test_worker_pool.py` |
| Student 3 (`[P3]`) | `<STUDENT_3_NAME>` | `<STUDENT_3_ID>` | `ai_coder/code_inspect.py`, `ai_coder/runner.py`, `ai_coder/test_loop.py`, `ai_coder/coordinator.py`, `ai_coder/agents/testing_prompts.py`, `ai_coder/agents/testing_agent.py`, `scripts/run_project.py`, `tests/test_runner.py`, `tests/test_test_loop.py` |
| Student 4 (`[P4]`) | Minh Tan Do | 13874884 | `app.py`, `ai_coder/doc_ingest.py`, `ai_coder/gui_helpers.py`, `scripts/smoke_e2e.py`, `tests/test_doc_ingest.py`, `README.md`, `examples/daily_digest_requirements.md`, `docs/REPORT_OUTLINE.md`, `docs/DEMO_SCRIPT.md` |

---

## Course Submission Checklist (SWE 119)

- [ ] GitHub repository shared with all 4 group members and both TAs (`chohn1@uci.edu` and `yunyad1@uci.edu`).
- [ ] Every teammate's commits appear in the GitHub commit history, and all `<STUDENT_N_NAME>` / `<STUDENT_N_ID>` placeholders are filled in.
- [ ] Every code file has an author header (name + student ID) and comments/docstrings on every function/method.
- [ ] Clean-checkout demo run committed under `runs/<demo-run-id>/` (with `!/runs/<demo-run-id>/` added to `.gitignore`, excluding `snapshots/`) and verified via `python scripts/run_project.py <demo-run-id>`.
- [ ] Single `.zip` archive downloaded from GitHub (**Code → Download ZIP**).
- [ ] `.mp4` demo video showing GUI requirement input, code + test generation, runnable execution (`≥10` tests, `≥8` passing / `≥80%`), and the `usage.json` model usage report (see `docs/DEMO_SCRIPT.md`).
- [ ] Written report (`≥2` pages, exported as a single `.pdf`) covering Introduction, System Design & Workflow, Model Roles & MCP Tools, Error Handling, and Reflection (see `docs/REPORT_OUTLINE.md`).
- [ ] Individual peer evaluation form submitted by every group member.
