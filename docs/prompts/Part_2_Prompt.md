# PART 2 of 4 — Orchestrator + parallel coding workers (author: Minh Tan Do)

Attached: both spec documents. Pasted below this prompt are the Part 1 files: config.py, events.py, llm_client.py, usage.py (signatures), run_store.py, permissions.py, mcp_client.py, tests/fakes.py. Use them exactly. If anything there conflicts with the contracts, report it under "Contract change requests".

## Files to produce
ai_coder/agents/__init__.py, ai_coder/agents/base.py, ai_coder/agents/prompts.py, ai_coder/agents/orchestrator_agent.py, ai_coder/agents/coding_agent.py, ai_coder/plan_schema.py, ai_coder/worker_pool.py, tests/test_plan_schema.py, tests/test_worker_pool.py.

## plan_schema.py
`validate_build_plan(plan)` returns a list of human-readable errors (empty = valid). Check:
- `package` is a lowercase identifier and not a stdlib module name (check `sys.stdlib_module_names`).
- Requirement IDs are unique and match `REQ-\d+`. Each requirement has non-empty `source_quote`. `assumptions`/`edge_cases` reference existing REQ IDs.
- `public_interface` modules live under `<package>/`, each entry has `req_ids` and a `signature` starting with `def `/`class `/`async def `.
- 2–8 tasks with unique IDs. Every file is project-relative, has no `..`, is not under `tests/`, and is owned by EXACTLY one task. `depends_on` references existing IDs and the graph is acyclic.
- Required files are all owned: `<package>/__init__.py`, `<package>/__main__.py`, `example.py`, `README.md`, `requirements.txt`, every public_interface module, and each `external_services[].fixture`.
- Every "must" requirement is covered by some task's `req_ids`.
- `dependencies` contains only the supported names `pytest`, `mcp`, and `streamlit`. Declare `mcp` and `streamlit` when the brief requires them.
- `test_strategy.target_count` ≥ 10.

Also implement `render_build_plan_md` (readable Markdown: summary, requirements table, assumptions, edge cases, interface, task table with dependencies), `task_waves` (Kahn's algorithm levels), `file_owner`, and `required_files`.

## agents/base.py
`BaseAgent` stores its collaborators. `ask_json` delegates to `llm.generate_json(agent=self.name, ...)`. `read`/`write` delegate to the ArtifactClient (run-relative paths). Add helper `project_path(rel) -> "project/" + rel`. Log agent events through RunLogger.

## agents/prompts.py — write the system instructions as module constants (detailed, explicit, model-agnostic)

### ORCHESTRATOR_SYSTEM must instruct DeepSeek to:
- Act as a lead engineer reading DETAILED requirement documents (possibly several files concatenated with `===== FILE: name =====` separators). The documents are the only source of truth. Extract every functional requirement as a REQ with a verbatim `source_quote`. Never invent features. Put interpretations in `assumptions` with the REQs they affect.
- Design a small, testable Python package using the standard library and declared runtime dependencies that follows the generated-project rules (paste those rules into the prompt verbatim).
- Define a precise `public_interface` (exact signatures, return shapes, exceptions) that is DETERMINISTIC and testable without network: injectable `now`, data paths, and fixture-backed service adapters.
- DYNAMICALLY decompose the work into 2–8 tasks sized for parallel workers. Group by cohesive modules. Maximize parallelism (independent tasks in the first wave). Every file has exactly one owner. Put the integration artifacts (`__main__.py`, `example.py`, `README.md`, `requirements.txt`, example fixtures) in a final task that depends on the core tasks. The worker writes `requirements.txt` directly from the validated plan. Each task gets acceptance criteria and the interface items it must implement.
- Return ONLY JSON matching the build_plan schema (embed the schema in the prompt).

`build_orchestrator_prompt(brief: str) -> str` wraps the brief in clear delimiters.

### CODING_SYSTEM must instruct DeepSeek to:
- Act as one of several parallel workers. Implement ONLY the assigned task's files, exactly matching the plan's public_interface signatures. Import other tasks' modules only through their declared interface (their code may not exist yet if not a dependency).
- Write complete, runnable code using the standard library and declared runtime dependencies with docstrings, input validation per the edge cases, and the generated-file header line.
- If the task owns `example.py`: non-interactive, fixture-only, deterministic, exits 0.
- If it owns `README.md`: copyable setup/launch/example/test commands.
- Return JSON `{"files":[{"path": "<project-relative>", "content": "<full file>"}], "notes": "..."}`. Return only files it owns.

### CODING_FIX_SYSTEM (embed this verbatim and expand it):
> "You fix APPLICATION code. The requirements and build plan are the source of truth — NOT the tests. You receive bug reports that the testing_agent classified as APP_BUG, each with a requirement quote, expected-vs-actual, and the failing test as read-only evidence. Change behavior ONLY to satisfy the quoted requirement. Never special-case test inputs, never hard-code expected values, never change public signatures in the build plan. If a report contradicts the requirements or build plan, do NOT change the code; return a dispute `{test_id, reason, req_ids, quote}`. For integration failures (import errors, crashes in example.py) fix the root cause in your allowed files. Return JSON `{"files":[...full contents of changed files only...], "disputes":[...], "notes":"..."}`."

## agents/orchestrator_agent.py
`plan()`:
1. Read `brief.md` via MCP. If longer than `settings.max_brief_chars`, raise `StageError("orchestrator", ...)`.
2. Call `ask_json(ORCHESTRATOR_SYSTEM, prompt, validator=validate_build_plan)`. This gives one automatic repair round through `generate_json`. If it is still invalid, run one more explicit repair call listing the validator errors.
3. Normalize: set `test_strategy.target_count = max(settings.target_tests, value)`; ensure `"pytest"` is in dependencies.
4. Write `build_plan.json` (indent 2) and `build_plan.md` via MCP, and return the plan.

## agents/coding_agent.py
- `implement_task`: read `brief.md` and `build_plan.json`, plus the existing files of the task's dependency tasks (via `read_many`; tolerate missing). Build a prompt containing the task, the full interface, the relevant REQ texts, assumptions, edge cases, and the dependency code.
- Validate the response: every path must be in `task["files"]`, content non-empty, and Python files must compile (`compile(src, path, "exec")`); on a syntax error, run one repair call with the error. Files outside ownership are rejected (logged, not written). Missing owned files trigger one follow-up call asking only for them.
- Write each file via MCP to `project/<path>` and return the list.
- `fix(plan, work_item)`: same validation, restricted to `work_item["files"]`. Context = allowed files + `context_files` (read-only) + the reports. Return changed_files, disputes, notes.

## worker_pool.py — dynamic delegation to 2–3 worker instances
- `worker_count(plan)` = `min(max_coding_workers, max(min_coding_workers, max wave width))`, so the result is always 2 or 3.
- `run_tasks(plan)`:
  1. Create an `asyncio.Queue` of ready tasks (dependencies satisfied).
  2. Spawn N worker coroutines named `coding_agent_1..N`. Each opens its OWN `ArtifactClient(role="coding", agent_name=name)` inside its own coroutine and builds its own `CodingAgent` sharing the single `InstrumentedLLMClient`. It repeatedly takes a ready task, emits ProgressEvent(stage="coding", agent=name, state="started", data={"task_id":..}), runs `implement_task`, marks the task done, and enqueues newly-ready dependents.
  3. Workers exit when all tasks are done. Use sentinel values or a done-counter with `asyncio.Condition`, and avoid deadlock when a task fails.
  4. On the first failure (LLMError/HandoffError/validation), cancel the other workers cleanly, record which tasks completed, and raise `StageError("coding", "...task T3 on coding_agent_2...", cause)`.
  5. Persist `reports/task_assignments.json` (`task → worker`, timing, files) for the GUI and report.
- `run_fixes(plan, work_items, stage)`: the same N-worker pattern over a queue of work items. Disputes and changed files are aggregated into a list of result dicts `{work_item_id, worker, changed_files, disputes, notes}`. Items touching the same file must be serialized: merge them into one item before queueing.
- Emit progress events for idle/working/done/failed per worker so the GUI can show each worker.

## Tests (offline, FakeTransport + real MCP server in tmp run dirs)
- test_plan_schema: a valid sample plan passes. Duplicate file ownership, a cycle, missing required files, an unsupported dependency, and an uncovered "must" REQ each fail with a specific message. Check the `task_waves` order.
- test_worker_pool: with a 4-task plan (3 independent + 1 integration task depending on all), the fake transport returns valid files per task. Assert `worker_count == 3`, all files written under `project/`, the dependency order respected (the integration task starts after the others), usage counted for each call, and healthy calls attributed to `primary` in `key_usage.json`. Failure injection → `StageError` with stage "coding" and completed files retained.

## Done criteria
`python -m pytest -q` passes offline, including the Part 1 tests.