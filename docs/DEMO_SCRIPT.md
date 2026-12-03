<!-- Author: Minh Tan Do | Student ID: 13874884 -->
<!-- Project: SWE 119 AI Coder (swe119-ai-coder) -->
<!-- File: docs/DEMO_SCRIPT.md — Step-by-step shot list for recording the graded MP4 demo video. -->

# SWE 119 AI Coder — Demo Video Script (`.mp4`)

> **Course Requirements Covered:**
> 1. Video format must be **`.mp4`** (no strict length or voiceover requirement, though brief captions or narration help clarity; target **3–5 minutes**).
> 2. Clearly show:
>    - **(i)** Taking in the team's signed-up functional requirements through the Streamlit GUI.
>    - **(ii)** Generating the application code and corresponding `pytest` test cases over MCP.
>    - **(iii)** Running the generated code and test cases (`≥10` test cases collected, `≥8` / `≥80%` passing).
>    - **(iv)** Displaying the generated model usage tracking report (`usage.json`).

---

## Pre-Recording Setup (Before Pressing Record)

1. **Confirm environment & credentials:**
   ```bash
   conda activate swe119
   python scripts/check_setup.py --ping
   ```
   Verify `GEMINI_MODEL` and `student_1` … `student_4` keys report `OK` (the GUI never displays raw keys).
2. **Prepare your signed-up requirement document:**
   - Have your team's signed-up software description + numbered functional requirements ready as a `.md`/`.pdf`/`.docx` file (do **not** submit the placeholder `SAMPLE` header from `examples/daily_digest_requirements.md` unless Daily Digest is your signed-up spec with your team's finalized requirements).
3. **Launch Streamlit cleanly:**
   ```bash
   streamlit run app.py
   ```
   Set browser zoom to `100%`–`110%` in 1080p so code, tables, and JSON numbers are crisp in the `.mp4` recording.
4. **Configure screen recorder (OBS Studio / Xbox Game Bar / QuickTime):**
   - Output container: **`.mp4`** (`H.264`, `1920x1080`, `30 fps`).

---

## Step-by-Step Shot List

### Shot 1 — Sidebar Configuration & Requirement Input (0:00 – 0:45)
1. Show the **AI Coder** Streamlit page and **Configuration** sidebar:
   - Point out the active `Model ID` and configured key labels (`student_1 ✓ · student_2 ✓ · student_3 ✓ · student_4 ✓` — zero raw secrets shown).
2. In **1. Describe the Application**:
   - Upload your team's functional requirements file (`.md`, `.txt`, `.pdf`, or `.docx`) using the file uploader—or paste the description + functional requirements into the **Requirements** box.
   - Briefly expand **Ingested document manifest** (if uploaded) and scroll through the populated **Requirements** text area so the grader can read the input specification and numbered requirements.

### Shot 2 — Live Multi-Agent Generation via MCP (0:45 – 2:00)
1. Click **🚀 Generate**.
2. Keep the **`Generating…`** status box expanded on screen as stages progress:
   - `orchestrator_agent` analyzing `brief.md` and publishing `build_plan.json` + `build_plan.md`.
   - Parallel `coding_agent_1..3` workers implementing tasks concurrently according to the dependency DAG.
   - `runner` completing the baseline compile/import/`example.py` integration check.
   - `testing_agent` writing the `pytest` suite and updating the live **Test loop** bar (`Attempt 0/3 — ...`, plus any `APP_BUG` / `TEST_BUG` triage retry if triggered).
   - Completion banner showing the new `run_id` and `Run succeeded` status.
   *(Tip: If LLM generation takes >60s, you may keep it uncut or speed up the middle wait at 2x while keeping every stage transition clearly visible.)*

### Shot 3 — Inspect Generated Plan, Source Code, Tests & Instructions (2:00 – 3:00)
1. **Overview tab:**
   - Scroll through the extracted **Requirements** table, **Task Breakdown & Parallel Worker Assignments** (`coding_agent_1..3`), and **Test-Fix Loop History** table + pass-rate bar chart.
2. **Source tab:**
   - Select 2–3 generated Python modules (including `<package>/core.py` or equivalent and `example.py`) to show clean docstrings, generated headers, and requirement implementation.
3. **Tests tab:**
   - Open `tests/test_*.py` to show the `def test_*` functions with `REQ-*` docstrings and `# Derivation:` comments.
   - Scroll down to **Requirement Traceability (`reports/test_plan.json`)** (and **Latest Failure Triage Verdicts** if a retry ran).
4. **Run instructions tab:**
   - Show the copyable setup, live launch, `python example.py`, and `python -m pytest tests` commands in the generated `README.md`.

### Shot 4 — Execute Generated Application & Test Suite (3:00 – 3:45)
1. Switch to the **Run example and tests** tab.
2. Click **▶️ Run example and tests** and wait for the spinner to complete.
3. Clearly pause on:
   - **Metrics row:** `Collected` (`≥ 10`, e.g., `12`), `Passed` (`≥ 8` / `≥ 80%`, e.g., `12/12` or `11/12`), `Pass %`, `Threshold Met: Yes`, and exit codes (`0`).
   - **`example.py` Output:** Scroll through the non-interactive application output printed from local fixtures.
   - **`pytest` Suite Output:** Show the `pytest` pass summary (and expand a failure detail box if any non-blocking failure occurred).

### Shot 5 — Model Usage Tracking Report & Logs (3:45 – 4:30)
1. Switch to the **Model usage** tab:
   - Pause clearly on **Model Usage Report (`usage.json`)** showing `{"<model_id>": {"numApiCalls": ..., "totalTokens": ...}}`.
   - Show **Usage by Student Key Label (`key_usage.json`)** demonstrating round-robin call distribution across `student_1..student_4` and **Usage by Agent (`usage_meta.json`)**.
2. Briefly click the **Logs** tab to show `run_log.jsonl` and `mcp_audit.jsonl` (proving `read_artifact` / `write_artifact` MCP tool handoffs).
3. Point out the **📦 Download project (.zip)** button at the top right of Results.

### Shot 6 *(Optional Bonus — 15 seconds)* — Clean CLI Replay Without API Keys
1. Switch to a terminal in the repository root and run:
   ```bash
   python scripts/run_project.py <run-id>
   ```
2. Show `example.py` output, `Test Summary` (`Collected`, `Passed`, `Pass rate`, `MET`), and exit status `0`.
