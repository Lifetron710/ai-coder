<!-- Author: Minh Tan Do | Student ID: 13874884 -->
<!-- Project: SWE 119 AI Coder (swe119-ai-coder) -->
<!-- File: docs/REPORT_OUTLINE.md — Outline and artifact guide for the >=2-page written PDF report. -->

# SWE 119 Final Project — Written Report Outline

> **Deliverable Requirement:** Minimum **2 full pages** (single-spaced or 1.15-spaced, 10–11 pt font, exported as **one PDF**). Cover all five required sections below and ground every claim in concrete artifacts from your team's graded demo run (`runs/<demo-run-id>/`).

---

## Recommended Title Block
- **Project Title:** SWE 119 AI Coder — Multi-Agent Code & Test Generation over MCP
- **Course:** SWE 119: Engineering AI Software (Fall 2026, UC Irvine)
- **Team Members:** `<STUDENT_1_NAME>` (`<STUDENT_1_ID>`), `<STUDENT_2_NAME>` (`<STUDENT_2_ID>`), `<STUDENT_3_NAME>` (`<STUDENT_3_ID>`), Minh Tan Do (`13874884`)
- **Repository URL & Demo Run ID:** `swe119-ai-coder` · Demo Run: `<demo-run-id>`

---

## Section 1 — Introduction (~0.35 pages)
**Goal:** Explain the purpose of AI Coder and the problem it solves.
- **Prompts to address:**
  - What is AI Coder's end-to-end value proposition? *(Turning multi-document natural-language functional specifications into a standalone, deterministic, standard-library Python package with an offline runnable example, traced `pytest` suite, and audited token usage report.)*
  - Which application domain did the team sign up for on the class sheet, and what key functional requirements were provided as input?
  - Why use a role-separated multi-agent pipeline with automated test triage rather than a single monolithic prompt? *(Separating architectural decomposition, parallel module implementation, and adversarial requirement-based testing prevents self-confirming bugs.)*

---

## Section 2 — System Design and Workflow Description (~0.65 pages)
**Goal:** Detail how input is parsed and how data flows step-by-step from GUI submission to verified output.
- **Prompts to address:**
  1. **Document Ingestion & Input Parsing (`ai_coder/doc_ingest.py` & `app.py`):**
     - How `.md`/`.txt` (UTF-8 → UTF-8-sig → Windows-1252 fallback), `.pdf` (`pypdf` page extraction), and `.docx` (`python-docx` paragraphs + `" | "` table cells) are combined with `===== FILE: <name> =====` markers into `brief.md` alongside `input_manifest.json`.
  2. **Stage-by-Stage Pipeline (`ai_coder/coordinator.py`):**
     - **Run Reservation (`RunStore.create`):** Unique `YYYYMMDD-HHMMSS-<6hex>` directory isolating `brief.md`, `project/`, `reports/`, and `snapshots/`.
     - **Stage 1 — Orchestration (`orchestrator_agent`):** Extracts `REQ-01…`, explicit `assumptions`, `edge_cases`, `public_interface`, and a validated 2–8 task dependency DAG (`plan_schema.validate_build_plan`, Kahn's algorithm `task_waves`).
     - **Stage 2 — Parallel Implementation (`CodingWorkerPool`):** Dynamically spawns 2–3 `coding_agent` workers that pull ready tasks as dependencies finish, enforcing strict per-task file ownership.
     - **Stage 3 — Integration Verification (`runner.integration_check`):** Checks required files, `compileall`, package import, and `python example.py` (with up to 2 targeted owner-routed fix rounds).
     - **Stage 4 & 5 — Suite Creation & Bounded Test-Fix Loop (`TestFixLoop`):** Generates `≥10` (target `12`) `pytest` cases, runs AST static audit (`code_inspect.audit_tests`), executes `pytest` via JUnit XML, and runs up to 3 triaged repair rounds targeting `≥80%` pass rate.
     - **Stage 6 — Finalize & Replay (`runner.run_project`):** Writes `execution_output.json`/`.txt` and supports API-key-free CLI replay (`python scripts/run_project.py <run-id>`).
- **Artifacts / Figures to include:**
  - Architecture diagram (adapt from `README.md` or screenshot the GUI **Overview** tab).
  - Table or snippet from `runs/<demo-run-id>/reports/task_assignments.json` showing parallel worker allocation (`coding_agent_1..3`), task durations, and owned files.

---

## Section 3 — Model Roles, Tools, and MCP Integration (~0.55 pages)
**Goal:** Explain each agent's role, how responsibilities are delegated, what tools they use, and how/why MCP is used.
- **Prompts to address:**
  - **Shared Model & Instrumented Client:** All agents use `GEMINI_MODEL` via one `InstrumentedLLMClient` (`llm_client.py`) and `UsageTracker` (`usage.py`), recording every dispatched call (including retries and JSON repairs) and summing provider-reported `usage_metadata` tokens without estimation.
  - **Agent Specialization:**
    - `orchestrator_agent`: Requirement extraction, interface contract design, and acyclic task decomposition.
    - `coding_agent_1..3`: Scoped implementation of owned modules (`CODING_SYSTEM`) and requirement-grounded defect repair (`CODING_FIX_SYSTEM`) with dispute capability.
    - `testing_agent`: Requirement-traced test authoring (`TEST_WRITER_SYSTEM`), static audit extension (`TEST_EXTENDER_SYSTEM`), and adversarial failure classification (`TRIAGE_SYSTEM`).
  - **How & Why MCP Is Used (`mcp_server.py`, `mcp_client.py`, `permissions.py`):**
    - One stdio `FastMCP` server subprocess per agent instance (`--run-dir`, `--role`, `--agent-name`) opened and closed inside that agent's own `asyncio` task.
    - Exposes `read_artifact`, `write_artifact`, and `list_artifacts`.
    - **Why MCP matters here:** Enforces least-privilege artifact boundaries outside the LLM prompt (`orchestrator` can only write `build_plan.*`; `coding` cannot touch `project/tests/**`; `testing` cannot touch application source; `.env*` is unreadable), prevents cross-run leakage, and produces a tamper-evident `mcp_audit.jsonl` handoff trace.
- **Artifacts / Figures to include:**
  - Exact `runs/<demo-run-id>/usage.json` JSON block, `key_usage.json` table showing round-robin distribution across `student_1..student_4`, and `by_agent` breakdown from `usage_meta.json`.
  - Sample lines from `runs/<demo-run-id>/mcp_audit.jsonl` showing cross-agent handoffs.

---

## Section 4 — Error Handling and Fault Tolerance (~0.45 pages)
**Goal:** Show every mechanism that keeps AI Coder resilient to model, protocol, test, and subprocess faults.
- **Prompts to address:**
  1. **Multi-Key Failover & Cooldowns (`KeyPool`):** Round-robin key leasing, exponential backoff (`30s`–`300s`) on HTTP `429` rate limits, permanent disablement on `401`/`403` invalid keys, and strict credential redaction in errors/logs.
  2. **Schema, Syntax & Static Test Guards:** JSON repair re-asks (`generate_json`), `compile()` syntax repair in `CodingAgent`/`TestingAgent`, and AST `audit_tests` blocking tautologies, `pytest.skip`/`xfail`, and network calls before candidate test updates are written.
  3. **`APP_BUG` vs `TEST_BUG` Triage & Dispute Loop:** Prevents coding workers from corrupting valid application logic to satisfy hallucinated test assertions; low-confidence (`< 0.6`) `APP_BUG` verdicts downgrade to `AMBIGUOUS`.
  4. **Atomic Writes, Snapshots & Best-So-Far Recovery:** `atomic_write_text` temp-file swaps, cross-process file locking on Windows/POSIX logs, per-attempt `project/` snapshots, and automatic restoration of the highest-scoring valid attempt if 3 retries do not hit 80% or an exception interrupts `test_loop`.
  5. **Stage-Stop Preservation & Subprocess Sandboxing:** `StageError` stops cleanly at the failed stage while retaining completed files and `usage.json`; `runner.py` strips `GEMINI`/`GOOGLE`/`API_KEY`/`TOKEN`/`SECRET`/`PASSWORD` env vars and kills hung process trees after per-command timeouts (`124`).
- **Artifacts / Figures to include:**
  - `runs/<demo-run-id>/reports/test_loop_summary.json` (pass-rate progression across attempts and `triage_totals`) and an example verdict from `reports/triage_attempt_1.json` (if retries occurred).

---

## Section 5 — Reflection (~0.35 pages)
**Goal:** Candidly evaluate limitations, engineering challenges, what went well, and what didn't.
- **Prompts to address:**
  - **What went well:** Clean 4-part interface contracts (`Shared_Context.md`), deterministic offline `FakeTransport` testing (`smoke_e2e.py`), parallel coding waves cutting wall-clock latency, and MCP permission enforcement catching out-of-scope writes.
  - **Challenges encountered:** Coordinating AnyIO cancel scopes across parallel stdio MCP clients, preventing subtle interface drift between parallel wave-0 tasks, designing unbiased failure triage prompts, and handling cross-platform subprocess/locking quirks on Windows.
  - **Current limitations & future improvements:**Generated projects are constrained to Python stdlib + `pytest` (no third-party PyPI installs inside runs); static `interface_drift` checks parameter names rather than full runtime behavioural types; sequential triage rounds could incorporate finer-grained coverage metrics.

---

## Pre-Submission Report Checklist
- [ ] Length is **at least 2 full pages** (excluding cover page if any).
- [ ] All five required headings from `SWE119_Final_Project_Requirement.md` are clearly labeled.
- [ ] `usage.json` numbers in the report come from a real Gemini run (`GEMINI_MODEL`), **never** from `smoke_e2e.py` (`fake-model`).
- [ ] Exported as a **single PDF** file.
