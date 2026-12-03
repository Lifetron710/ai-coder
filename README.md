# AI Coder

SWE 119 team project for generating a runnable Python application and tests from a software brief.

The [implementation prompt](docs/prompts/new_Opus_5.5_Prompt.md) lists the files each teammate owns and the order in which the four parts fit together.

| Path | Purpose |
| --- | --- |
| `docs/assignment/` | Course instructions and grading rubric |
| `docs/specs/` | AI Coder and Daily Digest specifications |
| `ai_coder/` | Python package, including agent implementations under `agents/` |
| `scripts/` | Command-line tools for setup checks and replay |
| `tests/` | AI Coder’s own test suite |
| `examples/` | Sample requirements for the GUI |
| `runs/` | Generated projects, test results, and model usage for each run |

Use Python 3.11 and install the dependencies with `python -m pip install -r requirements.txt` in your virtual environment.

For a new checkout, copy `.env.example` to `.env`. If you already have a `.env`, add `DEEPSEEK_API_KEY` and set it to your DeepSeek key. You can also set `DEEPSEEK_API_KEY_BACKUP` to a second key. Requests use the primary whenever it is available. The backup takes over if the primary is missing, rate-limited, or rejected.

Run `python scripts/check_setup.py` to check dependencies and key configuration locally. Add `--ping` to send one live request per configured key.

The default model is `deepseek-flash`. Set `DEEPSEEK_MODEL` in your environment or `.env` to override it.

## Generate and replay a project

From the repository root, call the coordinator with the application's requirements. Each call creates a run under `runs/`.

```python
from ai_coder.config import load_settings
from ai_coder.coordinator import Coordinator

result = Coordinator(load_settings()).generate_sync(
    "Build a word-count CLI that counts whitespace-separated words, including zero for empty input.",
    input_manifest=[],
)
print(result.run_id, result.state, result.message)
```

The coordinator runs integration checks, asks the testing agent for a pytest suite, and saves the best tested version. By default it requires at least 10 collected tests and an 80% pass rate, with up to three repair attempts. Inspect `reports/test_loop_summary.json` in the run directory for the attempt history.

Generated apps can declare the official MCP Python SDK (`mcp`) and Streamlit (`streamlit`) when required by the brief. AI Coder writes the declared packages and pytest to the generated app's `requirements.txt`. The runner uses the current Python environment. Generated examples and tests use fixture data and local MCP over stdio for offline checks.

When a brief calls for `scripts/run_all_tests.py`, AI Coder requires that script in the build plan and runs it as an offline release check. Generation succeeds only when the application tests and the release check pass.

Run `python scripts/run_project.py <run-id>` to execute the saved example, tests, and any project release check without API keys. Add `--no-save` to preserve the previous execution report.

Generated runs are ignored by default. To include a demo for replay, add an exception for its run ID in `.gitignore`. The snapshots rule excludes intermediate attempts.
