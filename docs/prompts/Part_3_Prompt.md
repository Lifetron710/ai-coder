# PART 3 of 4 — Testing agent, test-fix loop, runner, coordinator (author: Student 3)

Attached: both spec documents. Pasted below: Part 1 files (config, events, llm_client, usage, run_store, mcp_client, tests/fakes.py) and Part 2 files (agents/base.py, agents/coding_agent.py, plan_schema.py, worker_pool.py, agents/orchestrator_agent.py). Use them exactly.

## Files to produce
ai_coder/code_inspect.py, ai_coder/runner.py, ai_coder/agents/testing_prompts.py, ai_coder/agents/testing_agent.py, ai_coder/test_loop.py, ai_coder/coordinator.py, scripts/run_project.py, tests/test_runner.py, tests/test_test_loop.py.

## runner.py (shared by GUI and scripts/run_project.py)
- `run_command`: `subprocess.Popen` with `cwd=project_dir`, `env=scrubbed_env()` (credentials removed; comment this), `stdout/stderr=PIPE`, `text=True`, `encoding="utf-8"`, `errors="replace"`, and its own process group (POSIX `start_new_session=True`; Windows `CREATE_NEW_PROCESS_GROUP`). Use `communicate(timeout=...)`. On timeout, kill the process tree, collect partial output, and set `timed_out=True` and `exit_code=124`. Truncate stored output to 200 KB with a marker.
- `run_example`: `[sys.executable, "example.py"]`.
- `run_tests`: `[sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider", f"--junitxml={junit_path}"]`. Parse the JUnit XML with `xml.etree.ElementTree`:
  - passed/failed/errors/skipped per testcase
  - `failures[]` with test_id `file::name`, kind (failure|error), message, traceback (trimmed to 4 KB)
  - `collected` = number of testcases, plus a collection error if the XML has an error testcase without a name
  - `pass_rate` = passed / collected (0.0 if collected == 0). Skipped counts as NOT passing; comment why ("80% of collected cases passing").
  
  If the XML is missing (crash or timeout), fall back to parsing pytest's summary line, and failing that, all zeros.
- `count_tests`: `pytest --collect-only -q`; count lines containing `::`.
- `integration_check(project_dir, package, settings)`:
  - required files exist
  - `python -m compileall -q .`
  - `python -c "import <package>"`
  - `run_example`
  
  Returns `{"ok", "missing_files", "compile", "import", "example"}` (CommandResults as dicts) and is saved to `reports/integration_check.json` by the caller.
- `run_project(run_dir, settings, save=True)`: run the example, then the tests (junit at `reports/junit_final.xml`); `exit_code` is nonzero if either failed or the pass rate is below the threshold. Hmm — the spec says nonzero only if either command fails, so implement EXACTLY that, and add `meets_threshold` inside the saved JSON. When `save=True`, write `execution_output.json` (all fields) and a human-readable `execution_output.txt`.

## code_inspect.py
- `extract_public_interface`: parse every `.py` under `<package>/` with `ast`. Collect public top-level functions, classes, and their public methods, with reconstructed signatures (`ast.unparse` of args and return annotations). Skip files with syntax errors and report them as `{"module", "error"}`.
- `audit_tests`: AST-scan `tests/test_*.py`. Flag:
  - a test with no `assert` and no `pytest.raises`
  - `assert True` / constant asserts / `assert x == x`
  - `pytest.skip`/`skipif`/`xfail` usage
  - imports outside the standard library, pytest, the application package, and any supported runtime dependencies declared in the plan
  - `socket`/`urllib`/`requests` usage
  - `time.sleep` > 1 s
  - bare `except:` swallowing inside tests
- `interface_drift`: list plan interface items missing or with different parameter names in the implementation.

## agents/testing_prompts.py — system instructions (detailed; embed the following)

### TEST_WRITER_SYSTEM:
- Write a pytest suite of `target_count` (≥10, normally 12) independent, deterministic tests that verify the REQUIREMENTS via the build plan's public_interface, cross-checked against the IMPLEMENTED interface supplied (exact names/signatures). Every expected value must be derivable from the requirement text, the edge cases, or fixture data the test itself creates or reads from `tests/fixtures/`. Include the derivation in a comment above each non-trivial assert.
- Coverage: each "must" REQ at least once; at least 2 edge-case/validation tests; at least 1 test of the example-facing workflow.
- Banned: network, wall-clock, randomness without a seed, sleep, skip/xfail, tautologies, asserting unspecified exact wording or formatting, dict ordering assumptions, float equality without `pytest.approx`.
- Each test docstring cites REQ/EDGE IDs.
- Output JSON `{"files":[{"path":"tests/...","content":"..."}], "test_plan":[{"test_id","req_ids","derivation"}]}`.

### TRIAGE_SYSTEM — embed verbatim, then add the output schema:
> "You are the testing_agent performing FAILURE TRIAGE. For every failing or erroring test decide whether the defect is in the APPLICATION CODE (APP_BUG) or in the TEST ITSELF (TEST_BUG). You wrote these tests, so you are biased: assume your own test is wrong until you prove otherwise.
> Source-of-truth order: (1) the requirement documents in brief.md, (2) build_plan.json requirements, assumptions, edge cases and public_interface, (3) fixture data. Neither the current application behavior nor the current test is a source of truth.
> For each failure, in order:
> 1. Traceability: find the REQ/EDGE IDs the test claims to verify. If none exist, or the asserted behavior is not stated or clearly implied by a requirement, edge case or assumption → TEST_BUG (hallucinated expectation).
> 2. Independent derivation: recompute the expected value step by step from the requirement text and fixture data and write the derivation. If it differs from the test's asserted value → TEST_BUG.
> 3. Interface check: if the test calls a name, signature, argument order, return shape or exception type not declared in the build plan's public_interface → TEST_BUG. If the plan declares it but the implementation lacks it or differs → APP_BUG (interface drift).
> 4. Test mechanics: wrong fixture path, missing fixture file, dependence on time/randomness/ordering/working directory/shared state, float equality without tolerance, expecting a specific exception type or message the requirements do not specify, over-strict string formatting → TEST_BUG.
> 5. Only when the test is traceable, the derivation matches, the mechanics are sound, and the application's actual result contradicts the quoted requirement → APP_BUG. Quote the requirement and state expected vs actual precisely, naming the file and function.
> 6. Missing third-party modules, timeouts or environment problems → ENVIRONMENT (fix the test side if the cause is in the test; otherwise report to the application side).
> 7. Genuinely ambiguous requirement → AMBIGUOUS: rewrite the test to assert only properties the requirement guarantees and record the interpretation. Never send a bug report for an ambiguity.
> Rules: an APP_BUG with confidence < 0.6 must be treated as AMBIGUOUS. Never weaken a test into a tautology, never add skip/xfail, never delete a test without replacing it with a valid test for the same requirement, and keep the suite at or above the minimum test count. Re-examine any APP_BUG that the coding_agent disputed with requirement evidence; if you were wrong, fix the test. If a test has been classified differently in two previous attempts, rewrite it to assert only guaranteed properties."
>
> Output JSON: `{"verdicts":[{"test_id","classification":"APP_BUG|TEST_BUG|ENVIRONMENT|AMBIGUOUS","confidence":0-1,"req_ids":[],"requirement_quote","derivation","expected","actual","target_file","target_symbol","bug_report"}], "test_file_updates":[{"path":"tests/...","content":"<full file>"}], "summary": "..."}`

## agents/testing_agent.py
- `write_suite`: read brief, plan, and app source (via MCP `list_artifacts("project/")` + `read_many`, excluding tests). Write the test files and `tests/fixtures/*` under `project/tests/`, plus `reports/test_plan.json`. Validate paths start with `tests/` and Python compiles (one repair round).
- `extend_suite`: add tests until ≥ needed, and fix audit problems.
- `triage`: build the prompt from failures (test_id, kind, message, trimmed traceback), the full source of each failing test file, the app files referenced in tracebacks (plus the interface), the plan, prior history per test_id, and disputes. Validate the JSON:
  - every failure gets exactly one verdict
  - classifications are valid
  - APP_BUG has target_file within the project and not in tests
  - updates are only under `tests/`
  
  Apply `test_file_updates` via MCP only if each updated file compiles AND passes `audit_tests` checks (otherwise skip it and log). Save `reports/triage_attempt_<n>.json` and return the verdict dict plus `applied_updates` and `rejected_updates`.

## test_loop.py — the internal testing loop (core grading logic; comment every step)
```
attempt 0:
  testing_agent.write_suite → count_tests; while count < min_tests (max 2 extend calls): extend_suite
  audit_tests problems → one extend_suite call to fix them
  run_tests → AttemptRecord(0) → snapshot "attempt_0" → save reports/test_attempt_0.json
retries = 0
while not meets(record) and retries < settings.max_test_retries:      # max 3 retries
  retries += 1
  verdicts = testing_agent.triage(...)
  app_bugs = [v for v in verdicts if v.classification == "APP_BUG"]   # ONLY these reach coding_agent
  group app_bugs by owner task (plan_schema.file_owner(target_file)); one work_item per owner:
      files = that task's files; context_files = interface modules + failing test file (read-only evidence)
  pool.run_fixes(plan, work_items, stage="test_loop")  (parallel across the 2–3 workers)
  collect disputes → passed to the next triage
  run_tests → AttemptRecord(retries) → snapshot f"attempt_{retries}" → save report
meets(r) = r.valid_suite and r.pass_rate >= settings.pass_threshold
valid_suite = collected >= min_tests and no audit problems
best = select_best(history): prefer valid suites; then highest pass_rate; then most passed; then latest attempt
if best is not the latest: store.restore_snapshot(best.snapshot_label)   # app+tests restored together
write reports/test_loop_summary.json {history, best_attempt, met_threshold, threshold, max_retries, triage totals}
```
- Emit ProgressEvents for every step, e.g. "Attempt 2/3: 9/12 passing (75%) — 2 APP_BUG, 1 TEST_BUG".
- If an LLMError/HandoffError/StageError happens during a retry, stop the loop, restore the best snapshot so far, write the summary with `"interrupted": stage`, and re-raise as `StageError("test_loop", ...)` so the coordinator reports the stage while the best project stays runnable.

## coordinator.py
`generate(brief, input_manifest)`:
1. `load` settings (already given). Create a `RunStore`, `UsageTracker(run_dir)`, the shared `InstrumentedLLMClient` (pass `transport` through for tests), and `RunLogger`.
2. Stage `orchestrator`: open `ArtifactClient(role="orchestrator", agent_name="orchestrator_agent")` and call `OrchestratorAgent.plan()`.
3. Stage `coding`: `CodingWorkerPool.run_tasks(plan)`.
4. Stage `integration`: `integration_check`; up to `max_integration_fixes` rounds. Route failures to the owner task by parsing the last traceback frame inside `project/`, falling back to the task owning `example.py`. Missing files go to their owner. Each round calls `pool.run_fixes(kind="integration")`.
5. Stage `testing`/`test_loop`: open `ArtifactClient(role="testing", agent_name="testing_agent")` and run `TestFixLoop.run(plan)`.
6. Stage `finalize`: `run_project(save=True)`.

Final state:
- `succeeded` if the threshold is met
- `below_threshold` if the best-so-far version is returned
- `failed` on a StageError: set status.json `{state:"failed", stage, failed_stage, message}`, flush usage, keep all files, and return the RunResult (don't raise)

Always call `tracker.flush()` in `finally`. Include `partial_usage = tracker.is_partial()`. Every stage transition goes to status.json + run_log + ProgressEvent. Each agent's `ArtifactClient` is opened/closed inside the coroutine that uses it. `generate_sync` = `asyncio.run(self.generate(...))`.

## scripts/run_project.py
`python scripts/run_project.py <run-id> [--no-save]`: load settings with `require_keys=False` (replay needs no keys), open the run, call `run_project`, and print example output, test summary (collected/passed/failed/errors, pass %, threshold met), and failure details. Exit with `ExecutionResult.exit_code`. Clear error if the run ID doesn't exist (list the available runs).

## Tests (offline)
- test_runner: build a tiny project in tmp_path (package + example.py + 10 tests, 8 passing). Assert the summary counts, pass_rate 0.8, credentials absent in the child env (a test prints `os.environ` keys and checks that `DEEPSEEK_API_KEY`, set in the parent, is missing), a timeout handled with partial output, and a nonzero exit when the example fails.
- test_test_loop: FakeTransport scenario where attempt 0 has 1 TEST_BUG + 2 APP_BUG, triage routes only APP_BUG to coding, the fixed suite passes ≥80% at attempt 1, and the loop stops. A second scenario never reaches 80% → exactly 3 retries, and the best snapshot (not the last) is restored. A third scenario: a triage update that turns a test into `assert True` is rejected by the audit.

## Done criteria
All tests pass offline. `python scripts/run_project.py <id>` works on a run produced with FakeTransport.