# AI Coder — SHARED CONTEXT (read fully before writing any code)

You are a senior Python engineer helping a 4-person UC Irvine SWE 119 team build **AI Coder** (repository `swe119-ai-coder`, release target Dec 2 2026, submission Dec 3 2026). The work is split into 4 parts; each part is generated in a chat and committed by a different student. You CANNOT run code, so the code must work on first run: follow the interface contracts below EXACTLY, use only the library APIs described here (or ones you are certain exist), and self-review before answering.

## Source documents (attached)
- `SWE119 Final Project Requirement.md` — course requirements. Authoritative.
- `AI_Coder_Spec.md` — product spec. Follow it EXCEPT where "Changes" below override it (everything about the Requirements agent is replaced).

## Changes that override AI_Coder_Spec.md
1. **Input:** users provide DETAILED requirement specifications/documents (one or more .md/.txt/.pdf/.docx files and/or pasted text). Uploaded files populate the same prompt box; the combined text is the brief.
2. **orchestrator_agent replaces requirement_agent.** It reads the brief, extracts requirement IDs (REQ-01…), assumptions, edge cases, public interface, and DYNAMICALLY breaks the work into tasks (a dependency DAG) that it delegates to a pool of **2–3 parallel `coding_agent` worker instances**. It publishes `build_plan.json` + `build_plan.md`.
3. **coding_agent (2–3 instances)** implement their assigned tasks in parallel (respecting dependencies), later fix APP_BUG reports.
4. **testing_agent** writes **≥10 test cases (target 12)**, then runs an **internal test-fix loop** with coding_agent: goal ≥80% of collected tests passing; **max 3 retries** (= initial run + up to 3 repair rounds). If 80% is not reached after 3 retries, the **best-so-far version** (app + tests snapshot) is restored and returned. On every failure the testing_agent must TRIAGE whether the cause is a bug in the **application code** (APP_BUG) or a bad assertion in the **test itself** (TEST_BUG), so coding_agent never chases a hallucinated test.
5. **Model:** every agent's brain is **Gemini 4 Hydrogen**, model ID read from env `GEMINI_MODEL` (default placeholder `gemini-4-hydrogen` — the team must confirm the exact API model string). Four API keys: `GEMINI_API_KEY_STUDENT_1` … `GEMINI_API_KEY_STUDENT_4`. Usage is **spread across the 4 keys** (round-robin per request, with cooldown/failover on rate limits). Keys are never logged or shown; only labels `student_1`…`student_4`.

## Non-negotiable requirements (from both documents)
- Multi-agent system that communicates through **MCP**; bundled MCP server (stdio) + client; "batteries-included" — runnable using only the README.
- Streamlit GUI: type/paste/upload requirements → **Generate** → shows which agent is working → results page shows generated source, tests, run instructions, ZIP download, **Run example and tests** button (example output, test counts, failure details), and the **model usage report**. Empty input is flagged. Every submission = fresh run with unique run ID.
- Runner shared by GUI and `python scripts/run_project.py <run-id>`: runs `python example.py` then `python -m pytest tests` inside the generated `project/`, captures output + exit status, per-command timeout, preserves output on failure, returns nonzero if either fails, generated processes run in their own working dir with **model credentials removed from the environment**.
- Generated suite ≥10 runnable tests, ≥80% of collected passing (demo: 12 tests, ≥10 pass). Example + tests use local fixtures for external services so saved runs replay offline.
- `usage.json` EXACTLY: `{"<model_id>": {"numApiCalls": <int>, "totalTokens": <int>}, ...}`. One instrumented client for all agents; count EVERY request sent (retries, JSON-repair re-asks, failed requests); tokens summed from provider responses only — **never estimated or fabricated**. A response lacking usage data → total is marked partial (in a separate meta file) and the affected call ID is identified in the run log. Tracking code must be clearly commented.
- If a model request or MCP handoff fails, generation stops at that stage; GUI names the stage; completed files and usage are retained.
- Every code file starts with an author header (name + student ID). Every function/method has a docstring/comment explaining purpose and key implementation choices (including how usage is counted).
- Vanilla Python files (no notebooks). Root README: installation, model credentials, startup, replaying a run from a clean checkout.

## Tech stack
- Python 3.11 (≥3.10 required by `mcp`). Packages (lower-bound pins only): `streamlit>=1.40`, `mcp>=1.2`, `google-genai>=1.0`, `python-dotenv>=1.0`, `pytest>=8.0`, `pypdf>=4.0`, `python-docx>=1.1`.
- Gemini SDK (`google-genai`), async usage:
  ```python
  from google import genai
  from google.genai import types, errors
  client = genai.Client(api_key=key)
  resp = await client.aio.models.generate_content(
      model=model_id, contents=prompt,
      config=types.GenerateContentConfig(system_instruction=sys_inst, temperature=0.2,
          max_output_tokens=N, response_mime_type="application/json"))  # json mode only when requested
  resp.text; um = resp.usage_metadata  # may be None
  um.total_token_count, um.prompt_token_count, um.candidates_token_count, um.thoughts_token_count  # any may be None
  # errors.APIError has .code (HTTP status); errors.ClientError = 4xx, errors.ServerError = 5xx
  ```
  Do not rely on `response_schema`; validate JSON in Python.
- MCP SDK:
  ```python
  # server
  from mcp.server.fastmcp import FastMCP
  mcp = FastMCP("ai-coder-artifacts")
  @mcp.tool()
  def read_artifact(path: str) -> str: ...
  mcp.run()  # stdio transport (default)
  # client
  from mcp import ClientSession, StdioServerParameters
  from mcp.client.stdio import stdio_client
  params = StdioServerParameters(command=sys.executable, args=[...], env={...}, cwd=str(repo_root))
  async with stdio_client(params) as (r, w):
      async with ClientSession(r, w) as session:
          await session.initialize()
          res = await session.call_tool("read_artifact", {"path": "brief.md"})
          res.isError; res.content[0].text
  ```
  A stdio MCP server must NEVER print to stdout (it corrupts the protocol): log to stderr or a file. Open and close each MCP client context inside the SAME asyncio task (anyio cancel-scope rule).

## MCP design (fixed)
- One bundled server module `ai_coder/mcp_server.py`, launched by the coordinator over stdio **once per agent instance**: `python -m ai_coder.mcp_server --run-dir <abs path> --role <orchestrator|coding|testing> --agent-name <name>`. Because the server is started with the run dir and role, it confines all reads/writes to the current run and enforces each role's write permissions (agents cannot spoof roles).
- Tools: `read_artifact(path) -> str`, `write_artifact(path, content) -> str` (JSON `{"ok":true,"path":..,"bytes":..}`), `list_artifacts(prefix="") -> str` (JSON list). Paths are RUN-RELATIVE POSIX paths (e.g. `project/daily_digest/core.py`).
- Write permissions: orchestrator → `build_plan.json`, `build_plan.md`; coding → `project/**` EXCEPT `project/tests/**`; testing → `project/tests/**`, `reports/test_plan*.json`, `reports/triage_*.json`. All roles may read everything in the run except `.env*`. The coordinator itself (not an agent) writes brief, status, reports, usage via `RunStore` directly.
- Every tool call is appended to `runs/<id>/mcp_audit.jsonl`.

## Repository layout and ownership  ([P1]=Student 1 … [P4]=Student 4)
```
swe119-ai-coder/
  README.md [P4]            requirements.txt [P1]     .env.example [P1]
  .gitignore [P1]           pytest.ini [P1]           app.py [P4]  (Streamlit entry)
  ai_coder/
    __init__.py [P1]  config.py [P1]  events.py [P1]  key_pool.py [P1]  usage.py [P1]
    llm_client.py [P1]  run_store.py [P1]  permissions.py [P1]  mcp_server.py [P1]  mcp_client.py [P1]
    plan_schema.py [P2]  worker_pool.py [P2]
    code_inspect.py [P3]  runner.py [P3]  test_loop.py [P3]  coordinator.py [P3]
    doc_ingest.py [P4]  gui_helpers.py [P4]
    agents/
      __init__.py [P2]  base.py [P2]  prompts.py [P2]  orchestrator_agent.py [P2]  coding_agent.py [P2]
      testing_prompts.py [P3]  testing_agent.py [P3]
  scripts/  check_setup.py [P1]  run_project.py [P3]  smoke_e2e.py [P4]
  tests/    fakes.py [P1]  test_key_pool.py [P1]  test_usage.py [P1]  test_mcp.py [P1]
            test_plan_schema.py [P2]  test_worker_pool.py [P2]
            test_runner.py [P3]  test_test_loop.py [P3]  test_doc_ingest.py [P4]
  examples/ daily_digest_requirements.md [P4]
  docs/     REPORT_OUTLINE.md [P4]  DEMO_SCRIPT.md [P4]
  runs/     .gitkeep  (one committed demo run for clean-checkout replay)
```
`pytest.ini` must set `testpaths = tests` and `norecursedirs = runs .git .venv` so AI Coder's own tests never collect generated projects.

## Run directory layout
```
runs/<run-id>/                    run-id = YYYYMMDD-HHMMSS-<6 hex>
  brief.md  input_manifest.json  build_plan.json  build_plan.md
  project/
    <package>/__init__.py  <package>/__main__.py  <package>/*.py
    fixtures/*.json              (used by example.py)
    example.py  requirements.txt  README.md
    tests/test_*.py  tests/conftest.py (optional)  tests/fixtures/*
  reports/  task_assignments.json  integration_check.json  junit_attempt_<n>.xml  junit_final.xml
            test_attempt_<n>.json  triage_attempt_<n>.json  test_loop_summary.json  test_plan.json
  snapshots/attempt_<n>/        (full copy of project/ per test attempt; git-ignored)
  execution_output.json  execution_output.txt
  usage.json  usage_meta.json  key_usage.json
  run_log.jsonl  mcp_audit.jsonl  status.json
```

## build_plan.json schema (produced by orchestrator, consumed by everyone)
Paths inside the plan are PROJECT-RELATIVE (e.g. `daily_digest/core.py`); add `project/` only for MCP calls.

```json
{
  "project_name": "Daily Digest",
  "package": "daily_digest",
  "summary": "one paragraph",
  "requirements": [{"id": "REQ-01", "text": "...", "source_quote": "verbatim quote from brief", "priority": "must|should"}],
  "assumptions": [{"id": "ASM-01", "text": "...", "req_ids": ["REQ-02"]}],
  "edge_cases": [{"id": "EDGE-01", "text": "...", "expected_behavior": "...", "req_ids": ["REQ-03"]}],
  "io_formats": [{"name": "Article", "description": "...", "example": "{...}"}],
  "public_interface": [{"module": "daily_digest/core.py", "name": "build_digest", "kind": "function|class|method",
                        "signature": "def build_digest(articles: list[dict], prefs: dict, limit: int = 5) -> dict",
                        "behavior": "...", "raises": ["ValueError: when limit < 1"], "req_ids": ["REQ-02"]}],
  "external_services": [{"name": "news feed", "fixture": "fixtures/sample_articles.json", "live_strategy": "urllib, launch command only"}],
  "entry_point": {"module": "daily_digest/__main__.py", "launch_command": "python -m daily_digest --help"},
  "dependencies": ["pytest"],
  "tasks": [{"id": "T1", "title": "...", "description": "...", "files": ["daily_digest/models.py"],
             "depends_on": [], "interface_items": ["build_digest"], "req_ids": ["REQ-01"], "acceptance": ["..."]}],
  "test_strategy": {"target_count": 12, "focus": ["REQ-01 happy path", "EDGE-01", "..."]}
}
```

## Generated-project rules (enforced by prompts and checks)
- Runtime: Python standard library only; tests: pytest only; `requirements.txt` lists `pytest`. No network in example/tests. External services sit behind an interface with a fixture-backed implementation (default for example/tests) and a live implementation (urllib) used only by the launch command.
- Time/randomness/storage are injectable (`now=` param, seeded RNG, file path params) so tests are deterministic and use `tmp_path`.
- `example.py`: non-interactive, deterministic, reads fixtures only, prints readable output, exits 0, runs <30 s.
- `README.md` (project): copyable setup, launch (live inputs), example, and test commands.
- Tests: `project/tests/test_*.py`; import the package by name; each test's docstring cites REQ/EDGE IDs; no skip/xfail; no tautologies; every test has an assert or `pytest.raises`.
- Each generated file starts with `# Generated by SWE 119 AI Coder (run <run_id>, task <task_id>, <agent_name>)`.

## Interface contracts (signatures are binding across parts)
```python
# ai_coder/config.py [P1]
KEY_ENV_NAMES = ("GEMINI_API_KEY_STUDENT_1", "GEMINI_API_KEY_STUDENT_2", "GEMINI_API_KEY_STUDENT_3", "GEMINI_API_KEY_STUDENT_4")
@dataclass(frozen=True)
class Settings:
    model_id: str; api_keys: tuple[tuple[str, str], ...]   # (("student_1", key), ...) only real keys
    repo_root: Path; runs_dir: Path
    min_coding_workers: int = 2; max_coding_workers: int = 3
    min_tests: int = 10; target_tests: int = 12; pass_threshold: float = 0.80
    max_test_retries: int = 3; max_integration_fixes: int = 2
    llm_max_attempts: int = 4; llm_timeout_s: float = 240.0; max_output_tokens: int = 32768
    temperature: float = 0.2; key_cooldown_s: float = 30.0
    example_timeout_s: int = 60; pytest_timeout_s: int = 180; mcp_timeout_s: float = 30.0
    max_brief_chars: int = 300_000
def load_settings(require_keys: bool = True) -> Settings        # loads .env via python-dotenv; values empty or starting with "<"/"YOUR" are treated as unset; raises ValueError if require_keys and none set
def scrubbed_env(extra: dict[str, str] | None = None) -> dict[str, str]  # os.environ minus any var whose NAME contains GEMINI, GOOGLE, API_KEY, TOKEN, SECRET, PASSWORD (case-insensitive); sets PYTHONDONTWRITEBYTECODE=1, PYTHONHASHSEED=0

# ai_coder/events.py [P1]
@dataclass
class ProgressEvent:
    stage: str      # "orchestrator"|"coding"|"integration"|"testing"|"test_loop"|"finalize"
    agent: str      # "orchestrator_agent"|"coding_agent_1..3"|"testing_agent"|"runner"|"coordinator"
    state: str      # "started"|"progress"|"done"|"failed"
    message: str = ""; attempt: int | None = None; data: dict = field(default_factory=dict)
ProgressCallback = Callable[[ProgressEvent], None]
class StageError(RuntimeError):
    def __init__(self, stage: str, message: str, cause: BaseException | None = None): ...
    # attributes: stage, message, cause

# ai_coder/key_pool.py [P1]
class NoKeyAvailableError(RuntimeError): ...
@dataclass(frozen=True)
class KeyLease: label: str; key: str; wait_s: float   # caller sleeps wait_s before using
class KeyPool:
    def __init__(self, keys: Sequence[tuple[str, str]], cooldown_s: float = 30.0, clock: Callable[[], float] = time.monotonic): ...
    def acquire(self) -> KeyLease            # round-robin over non-disabled keys; skips cooling keys; if all cooling, returns the soonest with wait_s>0; raises NoKeyAvailableError if all disabled
    def mark_rate_limited(self, label: str) -> None
    def mark_success(self, label: str) -> None
    def mark_invalid(self, label: str) -> None
    def labels(self) -> list[str]
    def status(self) -> dict[str, str]      # label -> "ready"|"cooling"|"disabled"

# ai_coder/usage.py [P1]
@dataclass
class CallRecord:
    call_id: str; timestamp: str; agent: str; model_id: str; key_label: str; attempt: int
    status: str     # "ok" | "ok_no_usage" | "error" | "error_unknown_usage"
    prompt_tokens: int | None; output_tokens: int | None; total_tokens: int | None; error: str | None = None
class UsageTracker:
    def __init__(self, run_dir: Path | None): ...
    def record(self, rec: CallRecord) -> None          # thread-safe; updates aggregates; flushes files if run_dir
    def usage_report(self) -> dict[str, dict[str, int]]  # EXACT usage.json structure
    def is_partial(self) -> bool
    def partial_call_ids(self) -> list[str]
    def by_key(self) -> dict[str, dict[str, int]]      # label -> {"numApiCalls","totalTokens"}
    def by_agent(self) -> dict[str, dict[str, int]]
    def flush(self) -> None                            # writes usage.json, usage_meta.json, key_usage.json
    @staticmethod
    def load(run_dir: Path) -> dict                    # {"usage": {...}, "meta": {...}, "keys": {...}}, tolerant of missing files

# ai_coder/llm_client.py [P1]
@dataclass
class RawResponse: text: str; prompt_tokens: int | None; output_tokens: int | None; total_tokens: int | None
class TransportError(Exception):
    def __init__(self, message: str, status_code: int | None, retryable: bool, rate_limited: bool, invalid_key: bool, unknown_usage: bool): ...
class Transport(Protocol):
    async def send(self, *, api_key: str, model_id: str, system_instruction: str, prompt: str,
                   json_mode: bool, temperature: float, max_output_tokens: int, timeout_s: float) -> RawResponse: ...
class GeminiTransport: ...   # implements Transport with google-genai; caches one genai.Client per key; exposes async aclose()
class LLMError(RuntimeError):
    def __init__(self, agent: str, call_id: str, detail: str): ...
@dataclass
class LLMResult: text: str; call_id: str; key_label: str; attempts: int; total_tokens: int | None
class InstrumentedLLMClient:
    def __init__(self, settings: Settings, tracker: UsageTracker, key_pool: KeyPool | None = None,
                 logger: "RunLogger | None" = None, transport: Transport | None = None): ...
    async def aclose(self) -> None
    async def generate(self, *, agent: str, system_instruction: str, prompt: str, json_mode: bool = False,
                       temperature: float | None = None, max_output_tokens: int | None = None) -> LLMResult
    async def generate_json(self, *, agent: str, system_instruction: str, prompt: str,
                            validator: Callable[[Any], list[str]] | None = None, max_repairs: int = 1) -> tuple[Any, LLMResult]

# ai_coder/run_store.py [P1]
def new_run_id() -> str
def safe_join(base: Path, rel: str) -> Path    # rejects absolute paths, drive letters, backslashes-as-escape, "..", symlink escape -> ValueError
class RunLogger:
    def __init__(self, run_dir: Path): ...
    def log(self, event: str, **fields: Any) -> None   # thread-safe JSONL append to run_log.jsonl with ISO timestamp
class RunStore:
    run_id: str; run_dir: Path; project_dir: Path; reports_dir: Path; snapshots_dir: Path; logger: RunLogger
    def __init__(self, runs_dir: Path, run_id: str): ...
    @classmethod
    def create(cls, runs_dir: Path, brief: str, input_manifest: list[dict]) -> "RunStore"
    @classmethod
    def open(cls, runs_dir: Path, run_id: str) -> "RunStore"    # FileNotFoundError if missing
    def write_text(self, rel: str, content: str) -> Path; def read_text(self, rel: str) -> str
    def write_json(self, rel: str, obj: Any) -> Path; def read_json(self, rel: str, default: Any = None) -> Any
    def exists(self, rel: str) -> bool
    def set_status(self, *, state: str, stage: str, message: str = "", **extra: Any) -> None  # status.json; state: running|succeeded|below_threshold|failed
    def snapshot_project(self, label: str) -> Path; def restore_snapshot(self, label: str) -> None
    def list_project_files(self) -> list[str]   # project-relative POSIX, sorted, excludes __pycache__/.pytest_cache
    @staticmethod
    def list_runs(runs_dir: Path) -> list[dict]  # newest first: {"run_id","created","state","stage","project_name"}

# ai_coder/permissions.py [P1]
ROLE_WRITE_ALLOW: dict[str, list[str]]; ROLE_WRITE_DENY: dict[str, list[str]]; READ_DENY: list[str]
def glob_match(pattern: str, path: str) -> bool   # own implementation; "**" matches any depth incl. zero dirs, "*" within one segment
def can_write(role: str, rel_path: str) -> bool
def can_read(role: str, rel_path: str) -> bool

# ai_coder/mcp_client.py [P1]
class HandoffError(RuntimeError):
    def __init__(self, role: str, tool: str, path: str, detail: str): ...
class ArtifactClient:
    def __init__(self, run_dir: Path, role: str, agent_name: str, logger: RunLogger | None = None, timeout_s: float = 30.0): ...
    async def __aenter__(self) -> "ArtifactClient"; async def __aexit__(self, *exc) -> None
    async def read(self, path: str) -> str
    async def read_optional(self, path: str) -> str | None
    async def write(self, path: str, content: str) -> None
    async def list(self, prefix: str = "") -> list[str]
    async def read_many(self, paths: Iterable[str]) -> dict[str, str]

# ai_coder/plan_schema.py [P2]
def validate_build_plan(plan: Any) -> list[str]
def render_build_plan_md(plan: dict) -> str
def task_waves(plan: dict) -> list[list[str]]
def file_owner(plan: dict, project_rel_path: str) -> str | None
def required_files(plan: dict) -> list[str]

# ai_coder/agents/base.py [P2]
class BaseAgent:
    role: ClassVar[str]
    def __init__(self, name: str, llm: InstrumentedLLMClient, artifacts: ArtifactClient, settings: Settings, logger: RunLogger, run_id: str): ...
    async def ask_json(self, system_instruction: str, prompt: str, validator: Callable[[Any], list[str]] | None = None) -> Any
    async def read(self, path: str) -> str; async def read_optional(self, path: str) -> str | None
    async def write(self, path: str, content: str) -> None

# ai_coder/agents/orchestrator_agent.py [P2]
class OrchestratorAgent(BaseAgent):   # role = "orchestrator"
    async def plan(self) -> dict

# ai_coder/agents/coding_agent.py [P2]
class CodingAgent(BaseAgent):         # role = "coding"
    async def implement_task(self, plan: dict, task: dict) -> list[str]   # returns project-relative files written
    async def fix(self, plan: dict, work_item: dict) -> dict              # -> {"changed_files": [...], "disputes": [...], "notes": str}
# work_item = {"id": str, "kind": "integration"|"app_bug", "files": [project-relative allowed files],
#              "reports": [triage verdict dicts], "error_output": str, "context_files": [project-relative read-only files]}

# ai_coder/worker_pool.py [P2]
class CodingWorkerPool:
    def __init__(self, *, settings: Settings, llm: InstrumentedLLMClient, store: RunStore, progress: ProgressCallback | None = None): ...
    def worker_count(self, plan: dict) -> int          # clamp(max wave width, 2, 3) -> always 2 or 3
    async def run_tasks(self, plan: dict) -> dict[str, list[str]]   # raises StageError("coding", ...)
    async def run_fixes(self, plan: dict, work_items: list[dict], stage: str) -> list[dict]  # raises StageError(stage, ...)

# ai_coder/code_inspect.py [P3]
def extract_public_interface(project_dir: Path, package: str) -> list[dict]   # AST: module, name, kind, signature
def audit_tests(project_dir: Path) -> list[dict]   # [{"file","test","problem"}]
def interface_drift(plan: dict, implemented: list[dict]) -> list[str]

# ai_coder/runner.py [P3]
@dataclass
class CommandResult: cmd: list[str]; exit_code: int; stdout: str; stderr: str; duration_s: float; timed_out: bool
@dataclass
class TestSummary: collected: int; passed: int; failed: int; errors: int; skipped: int; pass_rate: float; failures: list[dict]  # {"test_id","kind","message","traceback"}
@dataclass
class ExecutionResult: example: CommandResult; tests: CommandResult; summary: TestSummary; exit_code: int
def run_command(cmd: list[str], cwd: Path, timeout_s: int) -> CommandResult
def run_example(project_dir: Path, timeout_s: int) -> CommandResult
def run_tests(project_dir: Path, junit_path: Path, timeout_s: int) -> tuple[CommandResult, TestSummary]
def count_tests(project_dir: Path, timeout_s: int = 60) -> int
def integration_check(project_dir: Path, package: str, settings: Settings) -> dict
def run_project(run_dir: Path, settings: Settings, save: bool = True) -> ExecutionResult

# ai_coder/agents/testing_agent.py [P3]
class TestingAgent(BaseAgent):        # role = "testing"
    async def write_suite(self, plan: dict, implemented: list[dict]) -> list[str]
    async def extend_suite(self, plan: dict, implemented: list[dict], current: int, needed: int, problems: list[dict]) -> list[str]
    async def triage(self, plan: dict, implemented: list[dict], summary: TestSummary, attempt: int, history: list[dict], disputes: list[dict]) -> dict

# ai_coder/test_loop.py [P3]
@dataclass
class AttemptRecord: attempt: int; collected: int; passed: int; failed: int; errors: int; pass_rate: float; valid_suite: bool; triage_counts: dict; snapshot_label: str
@dataclass
class LoopOutcome: best_attempt: int; best: AttemptRecord; history: list[AttemptRecord]; met_threshold: bool
class TestFixLoop:
    def __init__(self, *, settings: Settings, store: RunStore, testing_agent: TestingAgent, pool: CodingWorkerPool, progress: ProgressCallback | None = None): ...
    async def run(self, plan: dict) -> LoopOutcome

# ai_coder/coordinator.py [P3]
@dataclass
class RunResult: run_id: str; state: str; failed_stage: str | None; message: str; best_attempt: int | None
                 pass_rate: float | None; usage: dict; partial_usage: bool
class Coordinator:
    def __init__(self, settings: Settings, progress: ProgressCallback | None = None, transport: Transport | None = None): ...
    async def generate(self, brief: str, input_manifest: list[dict]) -> RunResult
    def generate_sync(self, brief: str, input_manifest: list[dict]) -> RunResult   # asyncio.run wrapper

# ai_coder/doc_ingest.py [P4]
def ingest_files(files: list[tuple[str, bytes]]) -> tuple[str, list[dict]]   # combined text, manifest [{"name","type","chars","error","warning"}]
```

## Conventions
- Author header at the top of every file that supports comments:
  ```python
  # Author: <STUDENT_N_NAME> | Student ID: <STUDENT_N_ID>
  # Project: SWE 119 AI Coder (swe119-ai-coder)
  # File: <path> — <one-line purpose>
  ```
  N = the part's student number. Keep the angle-bracket placeholders.
- Google-style docstrings on every function, method, and class. Comments explain WHY (design choices), not just what.
- Type hints everywhere; `from __future__ import annotations`; `pathlib`; `logging` (never `print` except in CLI scripts and the Streamlit app).
- Never log, display, or write API keys. Only labels `student_1..4`.
- Cross-platform (Windows/macOS/Linux): use `sys.executable`, POSIX-style relative artifact paths, UTF-8 everywhere.

## Output protocol (for every part)
1. Start with a manifest table: path | purpose | author placeholder.
2. Then EVERY file in full: a heading `#### \`path\`` followed by one fenced code block. No "...", no "unchanged", no TODO stubs.
3. If you approach the output limit, finish the current file, print `<<CONTINUE: next file is <path>>>`, and stop. On "continue", resume with that file.
4. End with: (a) "How to verify this part" commands, (b) assumptions, (c) "Contract change requests" — if a contract seems wrong, say so here; NEVER silently change a contract.
5. Before answering, self-review: imports resolve, signatures match the contracts, async/sync usage is correct, no stdout prints in the MCP server, and every function has a docstring.