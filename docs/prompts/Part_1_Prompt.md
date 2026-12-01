# PART 1 of 4 — Foundation layer (author: Student 1)

Implement the foundation that every other part imports. Attached: both spec documents. No earlier code exists yet.

## Files to produce
requirements.txt, .env.example, .gitignore, pytest.ini, runs/.gitkeep (say "empty file"), ai_coder/__init__.py, ai_coder/config.py, ai_coder/events.py, ai_coder/key_pool.py, ai_coder/usage.py, ai_coder/llm_client.py, ai_coder/run_store.py, ai_coder/permissions.py, ai_coder/mcp_server.py, ai_coder/mcp_client.py, scripts/check_setup.py, tests/fakes.py, tests/test_key_pool.py, tests/test_usage.py, tests/test_mcp.py.

## Detailed requirements

### requirements.txt / .env.example / .gitignore / pytest.ini
- requirements.txt: the packages from the Tech stack (lower bounds only), with a header comment.
- .env.example (commented):
  ```
  GEMINI_MODEL=gemini-4-hydrogen   # placeholder: confirm exact Gemini 4 Hydrogen model ID
  GEMINI_API_KEY_STUDENT_1=<STUDENT_1_GEMINI_API_KEY>
  GEMINI_API_KEY_STUDENT_2=<STUDENT_2_GEMINI_API_KEY>
  GEMINI_API_KEY_STUDENT_3=<STUDENT_3_GEMINI_API_KEY>
  GEMINI_API_KEY_STUDENT_4=<STUDENT_4_GEMINI_API_KEY>
  ```
  plus optional overrides for numeric settings (e.g. `AI_CODER_MAX_TEST_RETRIES=3`).
- .gitignore: `.env`, `__pycache__/`, `.venv/`, `.pytest_cache/`, `runs/*/snapshots/`, `*.pyc`. Do NOT ignore `runs/` itself (a demo run is committed for clean-checkout replay).
- pytest.ini: `testpaths = tests`, `norecursedirs = runs .git .venv`, `asyncio`-free (tests call `asyncio.run` themselves; do not depend on pytest-asyncio).

### config.py
- `load_settings()`: `dotenv.load_dotenv(repo_root/".env")` without overriding real env vars; `repo_root` = parent of the `ai_coder` package. Read the 4 key env vars in order and build `api_keys` with labels `student_1..4`, skipping unset or placeholder values (empty, starting with `<`, or starting with `YOUR` case-insensitive). Optional `AI_CODER_*` env overrides for numeric fields (parse safely; ignore invalid values with a logged warning). If `require_keys` and no keys → `ValueError` with a helpful message naming the env vars. Log a warning if fewer than 4 keys are configured (usage cannot be spread evenly).
- `scrubbed_env()` as in the contract. It is used by the MCP client (server subprocess) and the runner (generated code).

### events.py
`ProgressEvent`, `ProgressCallback`, and `StageError` exactly as in the contract. Add `def emit(cb, event)` that calls `cb` if not None and swallows and logs callback exceptions, so a GUI bug can never kill a run.

### key_pool.py — spreading usage across the 4 student keys
- Strict round-robin cursor across keys, guarded by `threading.Lock`, so consecutive requests (including concurrent requests from parallel workers) rotate student_1 → 2 → 3 → 4 → 1.
- `mark_rate_limited`: cooldown = `cooldown_s * 2**(consecutive_429s-1)`, capped at 300 s; reset the counter on the next success (add `mark_success(label)`).
- `mark_invalid`: permanently disabled for this process (401/403/invalid key).
- Comment clearly why round-robin is used (even spread across student quotas, which the report must explain).

### usage.py — model usage tracking (graded; comment heavily)
- `numApiCalls` += 1 for EVERY request actually sent to the provider: retries, JSON-repair re-asks, and failed requests all count. Comment this rule at the increment site.
- Tokens: use `total_tokens` if present; else the sum of whichever of prompt/output tokens are present; else add 0 and mark the call as missing usage. Never estimate tokens.
- Partial rules: `ok_no_usage` (response received, no usage metadata) → partial. `error_unknown_usage` (timeout/connection drop after sending; the provider may have billed) → partial. `error` (provider returned an HTTP error such as 429/400/500) → counted call, 0 tokens, not partial. Record each partial call ID.
- Files written atomically (temp file + `os.replace`) on every `record`:
  - `usage.json`: EXACTLY `{"<model_id>": {"numApiCalls": int, "totalTokens": int}}` — nothing else in this file.
  - `usage_meta.json`: `{"partial": bool, "partial_call_ids": [...], "by_agent": {...}, "calls": [CallRecord dicts]}`.
  - `key_usage.json`: per label `{"numApiCalls", "totalTokens"}` — demonstrates the spread across student keys.
- Thread-safe (`threading.Lock`). `load()` tolerates missing/corrupt files and returns empty structures.

### llm_client.py — the ONE instrumented client all agents share
- `GeminiTransport.send`: uses `client.aio.models.generate_content` with `GenerateContentConfig` (set `response_mime_type="application/json"` only when `json_mode`), wrapped in `asyncio.wait_for(timeout_s)`. Map exceptions to `TransportError`:
  - 429 or RESOURCE_EXHAUSTED → rate_limited + retryable
  - 401/403, or 400 mentioning an API key → invalid_key
  - 5xx → retryable
  - other 4xx → not retryable
  - `asyncio.TimeoutError` / connection errors → retryable + unknown_usage
  
  Extract usage from `resp.usage_metadata` defensively (it may be None; fields may be None; `total` falls back to prompt + candidates + thoughts). If `resp.text` is None/empty, treat it as a retryable error with usage still recorded (usage was received).
- `InstrumentedLLMClient.generate`: loop up to `llm_max_attempts`. Each attempt:
  1. Acquire a lease and sleep `wait_s`.
  2. Generate a `call_id` (`<agent>-<8 hex>`).
  3. Send, then IMMEDIATELY record a `CallRecord` (success or failure) before deciding anything else.
  4. Log a `llm_call` event to RunLogger (label, status, tokens; never the key, never full prompts — first 200 chars max).
  5. On rate limit, mark the key and rotate. On an invalid key, disable it and rotate without consuming an attempt more than once per key. On retryable errors, exponential backoff with jitter (1 s, 2 s, 4 s…).
  6. On a non-retryable error, raise `LLMError`.
  
  If all attempts fail, raise `LLMError`. If `logger` sees a missing-usage response, log a `usage_partial` event with the call_id.
- `generate_json`: call `generate(json_mode=True)`; parse by stripping ``` fences and extracting the outermost JSON object/array; run `validator`. If parsing or validation fails, re-ask (counted as a new API call) with the error list and the instruction to return corrected JSON only, up to `max_repairs`. Then raise `LLMError`.
- Default `key_pool` = `KeyPool(settings.api_keys, settings.key_cooldown_s)`; default `transport` = `GeminiTransport()`.

### run_store.py
- `new_run_id()`: local time `YYYYMMDD-HHMMSS-` + `secrets.token_hex(3)`.
- `safe_join`: reject empty paths, absolute paths, `..` segments, Windows drive letters, NUL bytes, and resolved paths outside the base.
- `RunStore.create`: makes the dirs, writes `brief.md`, `input_manifest.json`, `status.json` (state running, stage "created"), and logs `run_created`.
- `snapshot_project(label)`: `shutil.copytree` into `snapshots/<label>` (replace if exists), ignoring `__pycache__` and `.pytest_cache`. `restore_snapshot`: replace `project/` atomically enough (copy to temp, swap).
- `list_runs`: reads each run's status.json and build_plan.json (project_name) defensively.

### permissions.py
Implement `glob_match` yourself (regex translation: `**/` matches zero or more directories, `*` does not cross `/`, `?` matches one char). Allow/deny tables exactly as in the MCP design. `can_read` denies `.env*` and anything outside the run. Include doctest-style examples in docstrings.

### mcp_server.py (the bundled MCP server)
- argparse: `--run-dir` (must exist), `--role` (choices), `--agent-name`.
- FastMCP tools `read_artifact`, `write_artifact`, `list_artifacts` with docstrings (FastMCP exposes these to clients as tool descriptions).
- Enforce `safe_join`, `can_read`/`can_write`, UTF-8 text only, max 1 MB per write, atomic write, auto-create parent dirs. `list_artifacts` excludes `snapshots/`, `__pycache__`, and `.pytest_cache`.
- Violations raise `ValueError` with a clear message (FastMCP returns it as `isError`). Append every call (ok or denied) to `mcp_audit.jsonl` as `{ts, agent, role, tool, path, ok, bytes, error}`.
- Logging goes to stderr only. `if __name__ == "__main__": main()` runs `mcp.run()`.

### mcp_client.py
- `ArtifactClient.__aenter__`: build `StdioServerParameters(command=sys.executable, args=["-m","ai_coder.mcp_server","--run-dir",str(run_dir.resolve()),"--role",role,"--agent-name",agent_name], env=scrubbed_env(), cwd=str(repo_root))`, then enter `stdio_client` and `ClientSession` via `contextlib.AsyncExitStack`, and `initialize()` with a timeout. Document that it must be entered and exited in the same asyncio task.
- Each call is wrapped in `asyncio.wait_for(timeout_s)`. `res.isError` or an exception raises `HandoffError` with role/tool/path. Log `mcp_call` events.
- `read_optional` returns None when the server reports "not found" (use a recognizable message prefix such as `NOT_FOUND:` raised by the server).

### scripts/check_setup.py
CLI that loads settings, prints the model ID and which key LABELS are configured, verifies that `mcp`, `google.genai`, and `streamlit` import, and with `--ping` sends one tiny request per configured key through `InstrumentedLLMClient` with a `UsageTracker(None)` and prints per-label success plus the usage dict. Exits nonzero on failure. Never prints keys.

### tests/fakes.py and unit tests (offline, no network, no API keys)
- `FakeTransport(script)`: `script` is either a list of responses or a callable `(agent_hint_from_system_instruction, prompt) -> str | TransportError`. Supports configurable usage numbers, a `None`-usage mode, and failure injection. It records which api_key labels were used.
- test_key_pool: round-robin order; cooldown skip; invalid key disabled; all disabled raises.
- test_usage: exact usage.json shape; retries counted; missing usage → partial with call_id; `error` not partial; `key_usage` spread across 4 labels after 8 calls.
- test_mcp: spawn the real server over stdio against a `tmp_path` run dir. Coding role cannot write `project/tests/x.py` (HandoffError). Testing role can. Path traversal `../x` rejected. Read/write round trip. Audit file written. Use `asyncio.run` inside tests.

## Done criteria
`pip install -r requirements.txt && python -m pytest -q` passes offline; `python scripts/check_setup.py` works without keys (reports none configured, exit code 1) and with keys.