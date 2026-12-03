# AI Coder final report outline

Write at least two pages and submit one PDF. Use the five sections in the [SWE 119 original requirements](assignment/SWE119_Final_Project_Requirement.md). Add the team names and student IDs, and identify the integrated revision, dated live run ID, and backend used for any reported experiment.

## 1. Introduction

- State the goal of turning assigned functional requirements into an executable Python application, runnable tests, launch instructions, and a model usage report.
- Introduce Daily Digest as the assigned software brief if confirmed by the team. Describe the reader's choices and the expected digest output.
- Explain what the GUI gives a developer to inspect, download, and rerun.

## 2. System design and workflow description

- Describe Streamlit input, multi-file extraction (MD, TXT, PDF, DOCX), the per-file size limit, the editable combined brief, and the upload manifest.
- Trace the run from `brief.md` and `input_manifest.json` through the Coordinator, requirements and dependency plan, parallel coding tasks, integration checks, generated tests, and the Runner.
- Explain how requirement IDs connect the brief, `build_plan.json`, source, and `reports/test_plan.json`. Show how GUI progress callbacks and saved artifacts support live status and history.
- Include an architecture figure showing the per-agent MCP sessions and who produces each artifact. Use `reports/task_assignments.json` to show one real task dependency and worker assignment.

## 3. Model roles and tools

- Identify the actual provider and model ID from the verified run. Explain what the Orchestrator, coding workers, and Testing Agent were each asked to do and how the Coordinator delegated tasks.
- Explain why the bundled MCP server uses run-relative paths and role-specific permissions. Describe `list_artifacts`, `read_artifact`, and `write_artifact`. Trace one handoff using `mcp_audit.jsonl` and the corresponding plan or source artifact.
- Explain how the instrumented client counts dispatched requests and provider-reported tokens. Include the live run's `usage.json` with `numApiCalls` and `totalTokens` per model. Use `key_usage.json` to discuss key labels and `usage_meta.json` for per-agent totals and any partial-usage call IDs. Exclude credential values.

## 4. Error handling

- Describe empty, oversized, unreadable, and scanned document handling. Explain what the GUI shows when credentials or the backend are unavailable.
- Describe the selected backend's retry, rate-limit, and key failover policy. Explain how the Coordinator reports a failed stage and the GUI keeps completed artifacts available.
- Explain how the Runner records timeouts, exit status, output, and pytest failure details. Describe the threshold of at least 10 collected tests and 80% passing, the three-retry limit, and restoration of the best snapshot.
- Illustrate `APP_BUG` versus `TEST_BUG` with a documented triage decision. Explain how ambiguous findings are handled. Use `reports/test_loop_summary.json` and `reports/triage_attempt_*.json` to show the actual sequence of test attempts and `execution_output.json` to report final execution.

## 5. Reflection

- Discuss what worked, what did not, and what changed during integration. Examples include branch-dependent configuration, preserving GUI behavior with a missing backend, and updating live progress without restarting generation.
- Discuss limits of document extraction, model-generated code and assertions, and any live-run reliability or provider constraints actually observed.
- If useful, cite the completed offline checks as engineering validation. The `main` worktree at `ab026fa` passed **61** repository tests. The `4-api-flow` worktree at `0621688` passed **66** repository tests. A real Coordinator and Runner using scripted `FakeTransport` improved the generated **Score Board fixture from 9/12 to 12/12**. These are offline results. Exclude scripted token totals and call counts from the course model-usage evidence.
- Add the outcome of the final **live** Daily Digest run after it exists. Record any gaps honestly and separate what the team verified from planned improvements.
