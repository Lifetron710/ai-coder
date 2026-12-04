# Author: Nanfang Yang | Student ID: 14544976
"""Streamlit workspace for generating and replaying AI Coder projects."""

from __future__ import annotations

from contextlib import contextmanager
from html import escape
from importlib import import_module
from pathlib import Path

import streamlit as st

from ai_coder import config
from ai_coder.config import Settings, load_settings
from ai_coder.doc_ingest import EMPTY_TEXT, MAX_UPLOAD_MB, UPLOAD_TYPES, ingest_files
from ai_coder.events import ProgressEvent
from ai_coder.gui_helpers import file_language, format_command_result, load_run_view, pack_project_files
from ai_coder.run_store import RunStore, safe_join

SAMPLE_PATH = Path(__file__).resolve().parent / "examples" / "daily_digest_requirements.md"

STYLE = """
<style>
.stMainBlockContainer { max-width: 84rem; padding-top: 2.5rem; padding-bottom: 4rem; }
[data-testid="stSidebar"] [data-testid="stSidebarContent"] { padding-top: .85rem; }
.st-key-requirements_card, .st-key-progress_card {
    padding: 1.25rem 1.35rem; border-radius: 1rem;
}
.st-key-requirements_card [data-testid="stHeading"],
.st-key-progress_card [data-testid="stHeading"] { margin-bottom: -.35rem; }
.ac-header { padding: 1.4rem 1.65rem; margin-bottom: .65rem; border-radius: 1rem;
    background: #edf2ff; color: #192b52; border: 1px solid #dce5fb; }
.ac-header h1 { color: inherit; font-size: clamp(1.9rem, 3vw, 2.65rem); line-height: 1.12;
    letter-spacing: -.045em; padding: 0; margin: .25rem 0 .4rem; }
.ac-header p { margin: 0; color: #43577d; }
.ac-mode { color: #3658a7; font-size: .77rem; font-weight: 700; letter-spacing: .07em;
    text-transform: uppercase; }
.ac-step { display: flex; gap: .65rem; align-items: baseline; padding: .46rem 0;
    border-bottom: 1px solid rgba(104, 126, 163, .22); }
.ac-step:last-child { border-bottom: 0; }
.ac-step-mark { font-weight: 700; color: #7383a0; min-width: 1rem; }
.ac-done { color: #16764b; } .ac-failed { color: #b73540; }
.ac-step small { display: block; opacity: .8; line-height: 1.35; }
[role="tablist"] { flex-wrap: wrap; gap: .15rem 1rem; }
</style>
"""


def replace_brief(text: str) -> None:
    """Remount the editor with its new initial value across Streamlit versions."""
    st.session_state.brief_seed = text
    st.session_state.brief_revision = st.session_state.get("brief_revision", 0) + 1
    st.session_state.brief_text = text


def load_sample() -> None:
    """Load the repository's sample requirements into the editor."""
    try:
        brief = SAMPLE_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        st.session_state.sample_error = "The Daily Digest sample could not be loaded."
        return
    replace_brief(brief)
    st.session_state.pop("sample_error", None)
    st.session_state.input_manifest = []
    st.session_state.pop("uploaded_brief", None)


def _on_upload() -> None:
    """Extract uploaded files before the editor is rendered and keep their manifest."""
    uploads = st.session_state.get("uploads", [])
    brief, manifest = ingest_files([(upload.name, upload.getvalue()) for upload in uploads])
    previous = st.session_state.get("uploaded_brief")
    if brief or (previous and st.session_state.get("brief_text") == previous):
        replace_brief(brief)
    st.session_state.uploaded_brief = brief
    st.session_state.input_manifest = manifest
    st.session_state.pop("sample_error", None)


def load_backend_entry(module_name: str, name: str) -> tuple:
    """Distinguish a missing entry point from a dependency that failed to import."""
    try:
        module = import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name:
            return None, f"{name} is unavailable in this checkout."
        return None, f"{name} could not load because a backend dependency is missing."
    except ImportError:
        return None, f"{name} could not load because a backend import failed."
    entry = getattr(module, name, None)
    if not callable(entry):
        return None, f"{name} is unavailable in this checkout."
    return entry, None


def select_saved_run() -> None:
    """Let an explicit history selection take precedence over the current generation."""
    st.session_state.pop("current_run_id", None)
    st.session_state.pop("generation_events", None)
    st.session_state.pop("generation_outcome", None)


def sidebar(settings: Settings) -> str | None:
    """Show backend configuration labels and saved runs."""
    with st.sidebar:
        st.subheader("AI Coder")
        st.caption("Generate Python projects and tests from software requirements.")
        st.divider()
        st.subheader("Configuration")
        st.caption("Model ID")
        st.code(settings.model_id, language=None)
        labels = [label for label, _ in settings.api_keys]
        st.caption("Model API keys")
        if labels:
            st.write(", ".join(labels) + " configured")
        else:
            st.warning("No model API keys configured.")
        if env_names := getattr(config, "KEY_ENV_NAMES", ()):
            st.caption("Environment variables: " + ", ".join(env_names))
        st.divider()
        try:
            runs = RunStore.list_runs(settings.runs_dir)
        except OSError:
            st.warning("Saved runs are currently unavailable.")
            return None
        if not runs:
            st.subheader("Past runs")
            st.caption("No saved runs yet.")
            return None
        summaries = {run["run_id"]: run for run in runs}
        return st.selectbox(
            "Past runs", list(summaries), index=None, placeholder="Choose a saved run",
            format_func=lambda run_id: f'{summaries[run_id]["project_name"] or "Run"} · {run_id}',
            key="saved_run", on_change=select_saved_run,
        )


def show_input(settings: Settings, backend_error: str | None) -> str | None:
    """Render the editor and return a validated brief when generation is requested."""
    with st.container(border=True, key="requirements_card"):
        st.subheader("Requirements input")
        st.caption("Describe the application or import your requirements.")
        st.file_uploader("Upload requirement documents", type=UPLOAD_TYPES,
                         accept_multiple_files=True,
                         key="uploads", on_change=_on_upload)
        st.caption(f"Maximum {MAX_UPLOAD_MB} MB per file. Text is imported in upload order.")
        manifest = st.session_state.get("input_manifest", [])
        imported = sum(entry["chars"] > 0 for entry in manifest)
        if imported:
            st.success(f"Imported {imported} requirement document(s).")
        for entry in manifest:
            if entry["error"]:
                message = f'{entry["name"]}: {entry["error"]}'
                if entry["error"] == EMPTY_TEXT:
                    st.warning(message)
                else:
                    st.error(message)
        if message := st.session_state.get("sample_error"):
            st.error(message)
        revision = st.session_state.get("brief_revision", 0)
        brief = st.text_area("Requirements", value=st.session_state.get("brief_seed", ""),
                             key=f"brief_editor_{revision}", height=320,
                             placeholder="Describe the workflows, inputs, and expected behavior…")
        st.session_state.brief_text = brief
        over_limit = len(brief) > settings.max_brief_chars
        st.caption(f"{len(brief):,} / {settings.max_brief_chars:,} characters")
        if over_limit:
            st.error("The brief exceeds the maximum number of characters.")
        sample_column, action_column = st.columns(2)
        sample_column.button("Load Daily Digest Sample", on_click=load_sample, use_container_width=True)
        reason = backend_error
        if reason is None and not settings.api_keys:
            reason = "Configure a model API key before generating a project."
        if action_column.button("Generate Project", type="primary", disabled=reason is not None,
                                use_container_width=True, help=reason):
            if not brief.strip():
                st.error("Please describe the application or upload requirement documents.")
            elif not over_limit:
                return brief
        if reason:
            st.caption(reason)
    return None


def render_progress_event(event: ProgressEvent, status, slots: dict, max_retries: int) -> None:
    """Update the placeholder for this real backend agent or pipeline stage."""
    stage_labels = {"integration": "Integration", "test_loop": "Test and repair loop", "finalize": "Runner"}
    agent_labels = {"orchestrator_agent": "Orchestrator Agent", "testing_agent": "Testing Agent",
                    "runner": "Runner", "coordinator": "Coordinator"}
    key = event.agent
    if key.startswith("coding_agent_"):
        title = f"Coding Worker {key.removeprefix('coding_agent_')}"
    elif event.stage in stage_labels:
        key, title = event.stage, stage_labels[event.stage]
    else:
        title = agent_labels.get(key, key)
    if key not in slots:
        slots[key] = status.empty()
    state_label = {"done": "Complete", "failed": "Failed"}.get(event.state, "In progress")
    marker = {"done": "✓", "failed": "×"}.get(event.state, "◉")
    detail = [state_label]
    if task := event.data.get("task_id") or event.data.get("work_item_id"):
        detail.append(f"Task {task}")
    if event.attempt is not None and event.stage in {"testing", "test_loop"}:
        detail.append(f"Attempt {event.attempt}/{max_retries}")
    if event.message:
        detail.append(event.message)
    slots[key].html(
        f'<div class="ac-step"><span class="ac-step-mark ac-{escape(event.state)}" aria-hidden="true">'
        f'{marker}</span><div><strong>{escape(title)}</strong>'
        f'<small>{escape(" · ".join(detail))}</small></div></div>'
    )
    data = event.data
    if all(field in data for field in ("collected", "passed", "pass_rate")):
        if "metrics" not in slots:
            slots["metrics"] = status.empty()
        slots["metrics"].caption(
            f'Test loop · Attempt {event.attempt}/{max_retries} · '
            f'{data["pass_rate"]:.0%} ({data["passed"]}/{data["collected"]} passed)'
        )


def show_files(files: dict[str, bytes], *, tests: bool) -> None:
    """Offer source and test files in separate code browsers."""
    names = sorted(name for name in files if name.startswith("tests/") == tests)
    if not names:
        st.caption("No test files available." if tests else "No source files available.")
        return
    selected = st.selectbox("Test file" if tests else "Source file", names)
    try:
        text = files[selected].decode("utf-8")
    except UnicodeError:
        st.info("This file is available in the project ZIP.")
    else:
        st.code(text, language=file_language(selected), line_numbers=True)


def show_table(rows: list[dict], empty: str) -> None:
    """Render a consistent read-only table or its empty state."""
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.caption(empty)


@contextmanager
def result_section(label: str):
    """Keep a failed renderer local to one result section."""
    try:
        yield
    except Exception:
        st.error(f"{label} could not be displayed.")


def show_overview(view: dict) -> None:
    """Show requirements, task assignments, and test-loop metrics independently."""
    plan = view["plan"]
    st.write(plan.get("summary") or "The build plan is unavailable.")
    with result_section("Requirements"):
        st.markdown("**Requirements**")
        show_table([{"ID": item["id"], "Requirement": item["text"]}
                    for item in plan.get("requirements", [])], "No requirements extracted.")
    with result_section("Task assignments"):
        st.markdown("**Task assignments**")
        assignments = view["assignments"].get("tasks", {})
        show_table([{"Task": f'{task["id"]} · {task["title"]}',
                     "Worker": assignments.get(task["id"], {}).get("worker", "Pending"),
                     "Depends on": ", ".join(task.get("depends_on", [])),
                     "Files": ", ".join(task.get("files", []))}
                    for task in plan.get("tasks", [])], "No tasks available.")
    with result_section("Test-loop history"):
        st.markdown("**Test loop**")
        history = view["loop"].get("history", [])
        show_table([{"Attempt": row["attempt"], "Collected": row["collected"], "Passed": row["passed"],
                     "Pass rate": f'{row["pass_rate"]:.0%}',
                     **{label: row.get("triage_counts", {}).get(label, 0)
                        for label in ("APP_BUG", "TEST_BUG", "AMBIGUOUS")}}
                    for row in history], "No test attempts available.")
        if history:
            st.bar_chart({"Attempt": [f'{row["attempt"]}' for row in history],
                          "Pass rate (%)": [round(100 * row["pass_rate"], 1) for row in history]},
                         x="Attempt", y="Pass rate (%)", color="#3c63c8", height=185)


def show_execution(view: dict, run_dir: Path, settings: Settings, runner, runner_error: str | None) -> None:
    """Ask the Runner to replay and display the backend's saved execution report."""
    execution = view["execution"]
    execution_text = view["execution_text"]
    if st.button("Run example and tests", disabled=runner is None, help=runner_error):
        try:
            with st.spinner("Running the example and tests…"):
                runner(run_dir, settings, save=True)
                updated = load_run_view(run_dir)
            execution = updated["execution"]
            execution_text = updated["execution_text"]
        except Exception:
            st.error("The runner could not execute this project.")
    if runner_error:
        st.caption(runner_error)
    if not execution:
        if execution_text:
            st.code(execution_text, language=None)
        else:
            st.caption("No execution report is available.")
        return

    exit_code = execution.get("exit_code")
    if execution.get("meets_threshold"):
        st.success("Release threshold met.")
    elif exit_code == 0:
        st.warning("Example and tests ran, but the release threshold was missed.")
    elif exit_code is not None:
        st.warning(f"Execution exited with code {exit_code}. See the example and pytest output.")
    with result_section("Test summary"):
        summary = execution.get("summary", {})
        columns = st.columns(5)
        for column, label, field in zip(columns[:4], ("Collected", "Passed", "Failed", "Errors"),
                                         ("collected", "passed", "failed", "errors")):
            column.metric(label, summary.get(field, "—"))
        rate = summary.get("pass_rate")
        columns[4].metric("Pass rate", f"{rate:.0%}" if rate is not None else "—")
        if "meets_threshold" in execution:
            st.caption("Release threshold met." if execution["meets_threshold"] else "Release threshold missed.")
    for label, field in (("Example", "example"), ("Pytest", "tests"), ("Release check", "release_check")):
        if execution.get(field) is None:
            continue
        with result_section(f"{label} output"):
            command = execution.get(field, {})
            st.markdown(f'**{label}** · Exit code {command.get("exit_code", "—")}')
            if command.get("timed_out"):
                st.warning(f"{label} timed out.")
            if output := format_command_result(command):
                st.code(output, language=None)
    with result_section("Failure details"):
        for failure in execution.get("summary", {}).get("failures", []):
            with st.expander(failure.get("test_id", "Test failure")):
                st.code(failure.get("traceback") or failure.get("message", ""), language=None)


def show_usage(view: dict) -> None:
    """Show and download the backend report independently of its optional breakdowns."""
    usage = view["usage"]
    if view["usage_file"] is None:
        st.caption("No model usage report is available.")
        return
    with result_section("Model usage report"):
        st.json(usage["usage"], expanded=True)
        st.download_button("Download usage.json", view["usage_file"], file_name="usage.json",
                           mime="application/json")
    metadata = usage.get("meta", {})
    with result_section("Usage completeness"):
        if metadata.get("partial"):
            ids = ", ".join(metadata.get("partial_call_ids", []))
            st.warning(f"Token counts are partial. See the run log for {ids or 'affected calls'}.")
    key_col, agent_col = st.columns(2)
    for column, heading, amounts in ((key_col, "Per key", usage["keys"]),
                                     (agent_col, "Per agent", metadata.get("by_agent", {}))):
        with column, result_section(heading):
            st.markdown(f"**{heading}**")
            show_table([{"Label": label, "Calls": value["numApiCalls"], "Tokens": value["totalTokens"]}
                        for label, value in amounts.items()], "No breakdown available.")


def show_results(view: dict, run_dir: Path, settings: Settings, runner, runner_error: str | None) -> None:
    """Show seven result tabs with errors isolated to the affected artifact sections."""
    run_id = run_dir.name
    heading, download = st.columns([3, 1], vertical_alignment="center")
    heading.subheader("Project results")
    heading.caption(f'{view["plan"].get("project_name", "Saved project")} · {run_id}')
    files = view["files"]
    if files:
        with download, result_section("Project ZIP"):
            st.download_button("Download project (.zip)", pack_project_files(files),
                               file_name=f"{run_id}.zip", mime="application/zip")
    status = view["status"]
    state = status.get("state")
    if state == "succeeded":
        st.success("Generation succeeded.")
    elif state == "below_threshold":
        attempts = view["loop"].get("retries_used")
        retries = f" after {attempts} retries" if isinstance(attempts, int) else ""
        st.warning(f'Below target{retries}. Showing the best available version '
                   f'from attempt {status.get("best_attempt", "—")}.')
    elif state == "failed":
        st.error(f'Generation stopped at stage: {status.get("failed_stage", status.get("stage", "Unknown"))}.')
    else:
        st.info(status.get("message") or "Run status is unavailable.")
    if view.get("errors"):
        st.warning("Some files could not be read: " + ", ".join(view["errors"]))

    overview, source, tests, instructions, execution, usage, logs = st.tabs(
        ["Overview", "Source", "Tests", "Run instructions", "Run example and tests", "Model usage", "Logs"]
    )
    with overview, result_section("Overview"):
        show_overview(view)
    with source, result_section("Source"):
        show_files(files, tests=False)
    with tests:
        with result_section("Test files"):
            show_files(files, tests=True)
        with result_section("Test plan"):
            st.markdown("**Test plan and requirement coverage**")
            show_table(view["test_plan"].get("tests", []), "No test plan available.")
        with result_section("Triage verdicts"):
            st.markdown("**Latest triage verdicts**")
            show_table(view["triage"].get("verdicts", []), "No triage results available.")
    with instructions, result_section("Run instructions"):
        if "README.md" in files:
            st.markdown(files["README.md"].decode("utf-8"))
        else:
            st.caption("No project README available.")
    with execution, result_section("Execution"):
        show_execution(view, run_dir, settings, runner, runner_error)
    with usage, result_section("Model usage"):
        show_usage(view)
    with logs:
        for name, tail in view["logs"].items():
            with result_section(name):
                st.markdown(f"**{name}**")
                if tail:
                    st.code(tail, language="json")
                else:
                    st.caption("No log entries available.")


def update_progress_status(status, outcome: str) -> None:
    """Show the backend generation outcome using the Streamlit status widget."""
    labels = {
        "succeeded": ("Generation complete", "complete"),
        "below_threshold": ("Generation complete · below test threshold", "complete"),
        "failed": ("Generation stopped", "error"),
    }
    label, state = labels.get(outcome, ("Generation status unavailable", "error"))
    status.update(label=label, state=state)


def generate_project(settings: Settings, coordinator, brief: str, status) -> None:
    """Send the brief and manifest to the Coordinator and display real callbacks."""
    events = []
    slots = {}
    st.session_state.generation_events = events
    st.session_state.pop("current_run_id", None)

    def on_progress(event: ProgressEvent) -> None:
        """Record and render one real backend event."""
        events.append(event)
        render_progress_event(event, status, slots, settings.max_test_retries)

    try:
        result = coordinator(settings, progress=on_progress).generate_sync(
            brief, st.session_state.get("input_manifest", []),
        )
    except Exception:
        # Keep raw backend exceptions out of the GUI.
        outcome = "failed"
        status.error("The backend could not complete generation.")
    else:
        st.session_state.current_run_id = result.run_id
        outcome = result.state
    st.session_state.generation_outcome = outcome
    update_progress_status(status, outcome)


def main() -> None:
    """Run the workspace with the backend entry points available in this checkout."""
    st.set_page_config(page_title="AI Coder", page_icon=":material/code:", layout="wide",
                       initial_sidebar_state="auto")
    settings = load_settings(require_keys=False)
    coordinator, coordinator_error = load_backend_entry("ai_coder.coordinator", "Coordinator")
    runner, runner_error = load_backend_entry("ai_coder.runner", "run_project")
    backend_error = " ".join(issue for issue in (coordinator_error, runner_error) if issue) or None
    st.html(STYLE)
    selected_run = sidebar(settings)
    st.html(
        '<header class="ac-header"><span class="ac-mode">Project workspace</span><h1>AI Coder</h1>'
        '<p>Turn software requirements into a runnable Python project and test suite.</p></header>'
    )
    editor, progress = st.columns([1.65, 1], gap="large")
    with editor:
        brief = show_input(settings, backend_error)
    with progress, st.container(border=True, key="progress_card"):
        st.subheader("Agent progress")
        if brief is not None:
            status = st.status("Generating…", expanded=True)
            generate_project(settings, coordinator, brief, status)
        elif outcome := st.session_state.get("generation_outcome"):
            status = st.status("Generation", expanded=True)
            slots = {}
            for event in st.session_state.get("generation_events", []):
                render_progress_event(event, status, slots, settings.max_test_retries)
            update_progress_status(status, outcome)
        else:
            st.caption("Awaiting generation")
    run_id = st.session_state.get("current_run_id")
    if not st.session_state.get("generation_outcome"):
        run_id = run_id or selected_run
    if run_id:
        try:
            run_dir = safe_join(settings.runs_dir, run_id)
            show_results(load_run_view(run_dir), run_dir, settings, runner, runner_error)
        except (OSError, ValueError, UnicodeError):
            st.error("This saved run could not be opened.")
    else:
        st.subheader("Project results")
        st.info("Generate a project or choose a saved run to inspect its artifacts.")


if __name__ == "__main__":
    main()
