# AI Coder: Implementation Prompts for Opus 5.5 (Chatbot), in 4 Parts

## How to use these prompts

1. **Order:** run Part 1, then 2, then 3, then 4. Each part builds on the code from the part before it.
2. **Attach** `docs/assignment/SWE119 Final Project.pdf` and `docs/specs/AI_Coder_Spec.md` to every chat.
3. **Paste the Shared Context block** at the top of every part. Opus can't see your repository, so this block holds the shared contracts that keep the four parts consistent.
4. **Paste earlier code** where a part asks for it. Each part lists which files it needs.
5. **Ownership:** each part maps to one student (Part 1 = Student 1, and so on). That student commits those files, which gives each person their own commit history as the course requires.
6. **Long answers:** if Opus stops at `<<CONTINUE…>>`, reply `continue`.
7. **Fixing errors:** after pasting each part into the repo, run its verification commands. If something fails, use the fix-up prompt at the end.

---

## Shared Context (paste at the top of every part)

````markdown
# AI Coder — SHARED CONTEXT (read fully before writing any code)

You are a senior Python engineer helping a 4-person UC Irvine SWE 119 team build **AI Coder** (repository `swe119-ai-coder`, release target Dec 2 2026, submission Dec 3 2026). The work is split into 4 parts; each part is generated in a chat and committed by a different student. You CANNOT run code, so the code must work on first run: follow the interface contracts below EXACTLY, use only the library APIs described here (or ones you are certain exist), and self-review before answering.

## Source documents (attached)
- `docs/assignment/SWE119 Final Project.pdf` — course requirements. Authoritative.
- `docs/specs/AI_Coder_Spec.md` — product spec. Follow it EXCEPT where "Changes" below override it (everything about the Requirements agent is replaced).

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
  reports/  integration_check.json  junit_attempt_<n>.xml  test_attempt_<n>.json
            triage_attempt_<n>.json  test_loop_summary.json  test_plan.json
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
class GeminiTransport: ...   # implements Transport with google-genai; caches one genai.Client per key
class LLMError(RuntimeError):
    def __init__(self, agent: str, call_id: str, detail: str): ...
@dataclass
class LLMResult: text: str; call_id: str; key_label: str; attempts: int; total_tokens: int | None
class InstrumentedLLMClient:
    def __init__(self, settings: Settings, tracker: UsageTracker, key_pool: KeyPool | None = None,
                 logger: "RunLogger | None" = None, transport: Transport | None = None): ...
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
def ingest_files(files: list[tuple[str, bytes]]) -> tuple[str, list[dict]]   # combined text, manifest [{"name","type","chars","error"}]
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
````

---

## Part 1: Foundation: config, key rotation, instrumented Gemini client, usage tracking, run store, MCP server and client (Student 1)

````markdown
[PASTE SHARED CONTEXT ABOVE THIS LINE]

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
````

---

## Part 2: orchestrator_agent, coding_agent workers (2–3 in parallel), plan schema (Student 2)

````markdown
[PASTE SHARED CONTEXT ABOVE THIS LINE]

# PART 2 of 4 — Orchestrator + parallel coding workers (author: Student 2)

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
- `dependencies` ⊆ {"pytest"}.
- `test_strategy.target_count` ≥ 10.

Also implement `render_build_plan_md` (readable Markdown: summary, requirements table, assumptions, edge cases, interface, task table with dependencies), `task_waves` (Kahn's algorithm levels), `file_owner`, and `required_files`.

## agents/base.py
`BaseAgent` stores its collaborators. `ask_json` delegates to `llm.generate_json(agent=self.name, ...)`. `read`/`write` delegate to the ArtifactClient (run-relative paths). Add helper `project_path(rel) -> "project/" + rel`. Log agent events through RunLogger.

## agents/prompts.py — write the system instructions as module constants (detailed, explicit, model-agnostic)

### ORCHESTRATOR_SYSTEM must instruct Gemini to:
- Act as a lead engineer reading DETAILED requirement documents (possibly several files concatenated with `===== FILE: name =====` separators). The documents are the only source of truth. Extract every functional requirement as a REQ with a verbatim `source_quote`. Never invent features. Put interpretations in `assumptions` with the REQs they affect.
- Design a small, testable, stdlib-only Python package that follows the generated-project rules (paste those rules into the prompt verbatim).
- Define a precise `public_interface` (exact signatures, return shapes, exceptions) that is DETERMINISTIC and testable without network: injectable `now`, data paths, and fixture-backed service adapters.
- DYNAMICALLY decompose the work into 2–8 tasks sized for parallel workers. Group by cohesive modules. Maximize parallelism (independent tasks in the first wave). Every file has exactly one owner. Put the integration artifacts (`__main__.py`, `example.py`, `README.md`, `requirements.txt`, example fixtures) in a final task that depends on the core tasks. Each task gets acceptance criteria and the interface items it must implement.
- Return ONLY JSON matching the build_plan schema (embed the schema in the prompt).

`build_orchestrator_prompt(brief: str) -> str` wraps the brief in clear delimiters.

### CODING_SYSTEM must instruct Gemini to:
- Act as one of several parallel workers. Implement ONLY the assigned task's files, exactly matching the plan's public_interface signatures. Import other tasks' modules only through their declared interface (their code may not exist yet if not a dependency).
- Write complete, runnable stdlib-only code with docstrings, input validation per the edge cases, and the generated-file header line.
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
- test_plan_schema: a valid sample plan passes. Duplicate file ownership, a cycle, missing required files, a non-stdlib dependency, and an uncovered "must" REQ each fail with a specific message. Check the `task_waves` order.
- test_worker_pool: with a 4-task plan (3 independent + 1 integration task depending on all), the fake transport returns valid files per task. Assert `worker_count == 3`, all files written under `project/`, the dependency order respected (the integration task starts after the others), usage counted for each call, and `key_usage` labels rotated. Failure injection → `StageError` with stage "coding" and completed files retained.

## Done criteria
`python -m pytest -q` passes offline, including the Part 1 tests.
````

---

## Part 3: testing_agent, triage, test-fix loop, runner, coordinator (Student 3)

````markdown
[PASTE SHARED CONTEXT ABOVE THIS LINE]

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
  - imports of non-stdlib modules other than pytest and the package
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
- test_runner: build a tiny project in tmp_path (package + example.py + 10 tests, 8 passing). Assert the summary counts, pass_rate 0.8, credentials absent in the child env (a test prints `os.environ` keys and checks that `GEMINI_API_KEY_STUDENT_1`, set in the parent, is missing), a timeout handled with partial output, and a nonzero exit when the example fails.
- test_test_loop: FakeTransport scenario where attempt 0 has 1 TEST_BUG + 2 APP_BUG, triage routes only APP_BUG to coding, the fixed suite passes ≥80% at attempt 1, and the loop stops. A second scenario never reaches 80% → exactly 3 retries, and the best snapshot (not the last) is restored. A third scenario: a triage update that turns a test into `assert True` is rejected by the audit.

## Done criteria
All tests pass offline. `python scripts/run_project.py <id>` works on a run produced with FakeTransport.
````

---

## Part 4: Streamlit GUI, document ingestion, README, demo and report assets, end-to-end smoke test (Student 4)

````markdown
[PASTE SHARED CONTEXT ABOVE THIS LINE]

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
- `st.set_page_config(page_title="AI Coder", layout="wide")`. Load settings with `require_keys=False`. The sidebar shows the model ID, configured key LABELS (e.g. "student_1 ✓ … student_4 ✗"), and a warning when no keys are configured (Generate disabled). It never shows key values.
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
    6. **Model usage**: `st.json(usage)` showing the exact usage.json; if partial → `st.warning` listing the partial call IDs ("see run log"); per-key table (student_1..4) and per-agent table; download button for usage.json.
    7. **Logs**: tail of run_log.jsonl and mcp_audit.jsonl.
  - "Download project (.zip)" button.
- Wrap rendering in try/except so one broken artifact shows an error box rather than crashing the page.

## scripts/smoke_e2e.py (offline end-to-end check using FakeTransport)
It runs the full Coordinator pipeline in a temporary runs dir with a scripted FakeTransport covering the orchestrator plan, 3 coding tasks + integration task, a 12-test suite, one triage round, and one fix. Then it asserts:
- state is succeeded
- `usage.json` has the exact shape
- `key_usage.json` shows ≥2 labels used
- `execution_output.json` exists
- `run_project` exit 0

Label it clearly in the output: "FAKE MODEL — for pipeline verification only, never use for demo/report numbers". Model ID `fake-model`. Delete the temp dir unless `--keep`.

## README.md (root) must cover
- Overview and architecture diagram (ASCII): GUI → Coordinator → MCP server (per-agent stdio sessions) → orchestrator_agent → 2–3 coding_agent workers → testing_agent ⇄ coding_agent loop → runner.
- Agent roles table (reads/writes via MCP, permissions, model). MCP tools table. Test-fix loop explanation (≥10 tests, 80%, 3 retries, best-so-far, APP_BUG vs TEST_BUG triage).
- Installation (venv, `pip install -r requirements.txt`, Python 3.11). Credentials: copy `.env.example` → `.env`, fill `GEMINI_API_KEY_STUDENT_1..4`, confirm `GEMINI_MODEL`; explain round-robin key spreading; `python scripts/check_setup.py --ping`.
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
````

---

## Fix-up prompt template (use with any part)

````markdown
[PASTE SHARED CONTEXT]
You produced Part <N> earlier (relevant files pasted below). Running `<command>` gives this error:
<paste full traceback/output>
Diagnose the root cause, then output ONLY the corrected files in full (same output protocol). Do not change any interface contract; if the fix requires one, explain it under "Contract change requests" instead.
````

---

## Notes

- **Model ID:** I don't know the exact API string for "Gemini 4 Hydrogen." The prompts use `gemini-4-hydrogen` as a placeholder read from `GEMINI_MODEL`, so confirm the real ID in Google AI Studio and change only `.env`.
- **Spreading the four keys:** requests rotate through `student_1` to `student_4` one at a time. A key that gets rate-limited is paused for a while, and an invalid key is dropped. `key_usage.json` records how many calls and tokens went to each key, so the report can show the split. `usage.json` keeps exactly the format the course requires.
- **Retries:** "3 retries maximum" means one initial test run plus up to 3 repair rounds, so at most 4 test runs. If 80% isn't reached, the best version (app and tests together) is restored.
- **Stopping fake tests from winning:**
  - The testing_agent sorts each failure as an app bug or a bad test, checking against the requirement IDs and working out the expected value itself.
  - Only app bugs are sent to coding_agent, and coding_agent can push back with a quote from the requirements.
  - A code check rejects test edits that make a test trivial, skip it, or drop the suite below 10 tests.
- **Fake-model checks:** the offline tests and `smoke_e2e.py` use a fake model only to check the pipeline. Never use their numbers in the demo or report, since the course forbids fabricated usage figures.
- **Clean-checkout replay:** commit one real Daily Digest run (without `snapshots/`) so that `python scripts/run_project.py <run-id>` works from a fresh clone, as `AI_Coder_Spec.md` requires.
