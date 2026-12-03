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

Copy `.env.example` to `.env` and set `GEMINI_API_KEY` to your own Gemini key. Leave `GEMINI_API_KEY_BACKUP` blank unless you have a second personal key. Requests use the primary whenever it is available. A configured backup takes over if the primary is missing, rate-limited, or rejected as invalid. Run `python scripts/check_setup.py` to check your configuration locally.

The default model is `gemini-3.8-flash`. Set `GEMINI_MODEL` in your environment or `.env` to override it.

Generated runs are ignored by default. To include a demo for replay, add an exception for its run ID in `.gitignore`. The snapshots rule excludes intermediate attempts.
