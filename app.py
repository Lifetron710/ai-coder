# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: app.py — Streamlit GUI entry point for multi-agent generation, inspection, and offline replay.
"""Interactive Streamlit interface for SWE 119 AI Coder (`streamlit run app.py`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import streamlit as st

from ai_coder.config import KEY_ENV_NAMES, Settings, load_settings
from ai_coder.coordinator import Coordinator, RunResult
from ai_coder.doc_ingest import ingest_files
from ai_coder.events import ProgressEvent
from ai_coder.gui_helpers import (
    STATE_ICONS,
    build_task_breakdown_rows,
    build_test_loop_rows,
    file_language,
    format_command_result,
    load_run_view,
    read_project_file_safe,
    zip_project,
)
from ai_coder.run_store import RunStore
from ai_coder.runner import run_project

_NONE_RUN_OPTION = "— Select a past run —"
_SAMPLE_REL_PATH = Path("examples") / "daily_digest_requirements.md"


def _init_session_state() -> None:
    """Initialize Streamlit session_state keys before any widgets are instantiated."""
    st.session_state.setdefault("brief_text", "")
    st.session_state.setdefault("upload_manifest", [])
    st.session_state.setdefault("upload_feedback", [])
    st.session_state.setdefault("current_run_id", "")

    # Synchronize the sidebar past-runs picker before widget creation if a new run completed.
    if "_sync_picker_to" in st.session_state:
        st.session_state["past_run_picker"] = st.session_state.pop("_sync_picker_to")


def _on_upload() -> None:
    """Ingest uploaded files inside the uploader callback and populate ``brief_text``.

    Writing ``st.session_state['brief_text']`` inside ``on_change`` executes prior to
    ``st.text_area`` instantiation, preventing Streamlit widget state mutation errors.
    """
    uploaded_objs = st.session_state.get("uploads") or []
    if not uploaded_objs:
        st.session_state["upload_manifest"] = []
        st.session_state["upload_feedback"] = []
        return

    pairs: list[tuple[str, bytes]] = []
    for item in uploaded_objs:
        pairs.append((item.name, item.getvalue()))

    combined_text, manifest = ingest_files(pairs)
    st.session_state["upload_manifest"] = manifest
    st.session_state["brief_text"] = combined_text

    feedback: list[tuple[str, str]] = []
    for entry in manifest:
        if entry.get("error"):
            feedback.append(("error", str(entry["error"])))
        elif entry.get("warning"):
            feedback.append(("warning", str(entry["warning"])))
    st.session_state["upload_feedback"] = feedback


def _on_load_sample(repo_root: Path) -> None:
    """Populate ``brief_text`` from ``examples/daily_digest_requirements.md`` via callback."""
    sample_path = repo_root / _SAMPLE_REL_PATH
    try:
        content = sample_path.read_text(encoding="utf-8")
    except OSError as exc:
        st.session_state["upload_feedback"] = [
            ("error", f"Could not load sample file {sample_path.name}: {exc}")
        ]
        return

    st.session_state["brief_text"] = content
    st.session_state["upload_manifest"] = [
        {
            "name": sample_path.name,
            "type": "md",
            "chars": len(content),
            "error": None,
            "warning": None,
        }
    ]
    st.session_state["upload_feedback"] = []


def _on_select_past_run() -> None:
    """Switch the active Results view when the user picks a saved run in the sidebar."""
    choice = st.session_state.get("past_run_picker", _NONE_RUN_OPTION)
    if choice and choice != _NONE_RUN_OPTION:
        st.session_state["current_run_id"] = str(choice)


def _build_submission_manifest(brief: str) -> list[dict[str, Any]]:
    """Build ``input_manifest.json`` entries matching the submitted brief."""
    uploaded_manifest = list(st.session_state.get("upload_manifest") or [])
    if uploaded_manifest:
        return uploaded_manifest
    return [
        {
            "name": "pasted_brief.md",
            "type": "md",
            "chars": len(brief),
            "error": None,
            "warning": None,
        }
    ]


def _render_sidebar(settings: Settings) -> list[dict[str, Any]]:
    """Render model configuration, safe student key labels, and past-run selector.

    Never inspects, prints, or exposes raw API key strings; only checks whether each
    ``student_1..student_4`` label is present in ``settings.api_keys``.

    Args:
        settings: Current application settings loaded with ``require_keys=False``.

    Returns:
        Newest-first list of saved run metadata dicts from :meth:`RunStore.list_runs`.
    """
    configured_labels = {label for label, _ in settings.api_keys}
    all_labels = [f"student_{idx}" for idx in range(1, len(KEY_ENV_NAMES) + 1)]

    with st.sidebar:
        st.header("Configuration")
        st.markdown(f"**Model ID:** `{settings.model_id}`")

        st.subheader("API Key Pool")
        badge_parts = [
            f"`{label}` {'✓' if label in configured_labels else '✗'}"
            for label in all_labels
        ]
        st.markdown(" · ".join(badge_parts))
        st.caption(
            f"{len(configured_labels)}/{len(all_labels)} student keys configured "
            "(requests rotate round-robin across configured keys)."
        )

        if not configured_labels:
            st.warning(
                "No Gemini API keys are configured (`GEMINI_API_KEY_STUDENT_1..4`). "
                "**Generate** is disabled, but you can still inspect and replay past runs below."
            )

        st.divider()
        st.subheader("Past runs")
        runs = RunStore.list_runs(settings.runs_dir)
        run_ids = [r["run_id"] for r in runs]
        labels_by_id: dict[str, str] = {_NONE_RUN_OPTION: _NONE_RUN_OPTION}
        for item in runs:
            rid = item["run_id"]
            proj = f" · {item['project_name']}" if item.get("project_name") else ""
            state = item.get("state", "unknown")
            labels_by_id[rid] = f"{rid} [{state}]{proj}"

        options = [_NONE_RUN_OPTION, *run_ids]
        current_id = st.session_state.get("current_run_id", "")
        if "past_run_picker" not in st.session_state:
            st.session_state["past_run_picker"] = (
                current_id if current_id in run_ids else _NONE_RUN_OPTION
            )
        elif st.session_state["past_run_picker"] not in options:
            st.session_state["past_run_picker"] = _NONE_RUN_OPTION

        st.selectbox(
            "Inspect or replay a saved run",
            options=options,
            format_func=lambda opt: labels_by_id.get(opt, opt),
            key="past_run_picker",
            on_change=_on_select_past_run,
        )

    return runs


def _format_agent_line(
    agent_label: str,
    state: str,
    message: str,
    detail: str = "",
) -> str:
    """Format a single live agent row for ``st.status`` placeholders."""
    icon = STATE_ICONS.get(state, "•")
    suffix = f" *({detail})*" if detail else ""
    clean_msg = message.strip() or state
    return f"{icon} **`{agent_label}`**{suffix} — {clean_msg}"


def _run_generation_with_live_status(
    settings: Settings,
    brief: str,
    input_manifest: list[dict[str, Any]],
) -> RunResult:
    """Execute ``Coordinator.generate_sync`` while updating per-agent placeholders live.

    Shows one ``st.empty()`` slot per active agent (``orchestrator_agent``, only the
    instantiated ``coding_agent_1..3`` workers, ``testing_agent``, and ``runner``)
    plus a live ``Test loop`` progress line.
    """
    with st.status("Generating…", expanded=True) as status_box:
        agent_slots: dict[str, Any] = {
            "orchestrator_agent": st.empty(),
            "coding_agent_1": st.empty(),
            "coding_agent_2": st.empty(),
            "coding_agent_3": st.empty(),
            "testing_agent": st.empty(),
            "runner": st.empty(),
        }
        test_loop_slot = st.empty()

        # Render static pipeline agents initially; coding_agent_1..3 appear only when instantiated.
        agent_states: dict[str, tuple[str, str, str]] = {
            "orchestrator_agent": ("pending", "Waiting to analyze brief…", ""),
            "testing_agent": ("pending", "Waiting for implementation…", ""),
            "runner": ("pending", "Waiting for verification checks…", ""),
        }
        for name, (st_name, msg, det) in agent_states.items():
            agent_slots[name].markdown(_format_agent_line(name, st_name, msg, det))

        def _update_agent(name: str, state: str, message: str, detail: str = "") -> None:
            if name not in agent_slots:
                return
            agent_states[name] = (state, message, detail)
            agent_slots[name].markdown(_format_agent_line(name, state, message, detail))

        def _on_progress(event: ProgressEvent) -> None:
            data = event.data or {}

            # Instantiate coding_agent_1..N slots dynamically once worker_count is known.
            if event.stage == "coding" and isinstance(data.get("worker_count"), int):
                for idx in range(1, data["worker_count"] + 1):
                    wname = f"coding_agent_{idx}"
                    if wname not in agent_states:
                        _update_agent(wname, "pending", "Worker initialized, awaiting task…")

            detail_parts: list[str] = []
            if data.get("task_id"):
                detail_parts.append(f"task {data['task_id']}")
            elif data.get("work_item_id"):
                detail_parts.append(f"fix {data['work_item_id']}")
            if event.attempt is not None:
                detail_parts.append(f"attempt {event.attempt}")
            detail_str = ", ".join(detail_parts)

            if event.agent in agent_slots:
                _update_agent(event.agent, event.state, event.message, detail_str)

            # Coordinator emits finalize completion & stage failures under agent='coordinator'.
            if event.stage == "finalize" and event.state == "done":
                _update_agent("runner", "done", event.message, detail_str)
            elif event.state == "failed" and event.agent == "coordinator":
                stage_to_agent = {
                    "orchestrator": "orchestrator_agent",
                    "integration": "runner",
                    "testing": "testing_agent",
                    "test_loop": "testing_agent",
                    "finalize": "runner",
                }
                mapped = stage_to_agent.get(event.stage)
                if mapped and agent_states.get(mapped, ("", "", ""))[0] != "failed":
                    _update_agent(mapped, "failed", event.message, detail_str)

            # Update the live Test loop summary line whenever test counts are reported.
            if event.stage in {"testing", "test_loop"} and "collected" in data and "passed" in data:
                att = event.attempt if event.attempt is not None else 0
                max_ret = settings.max_test_retries
                collected = int(data.get("collected", 0) or 0)
                passed = int(data.get("passed", 0) or 0)
                raw_rate = float(data.get("pass_rate", 0.0) or 0.0)
                pct = round(raw_rate * 100)
                triage_counts = data.get("triage_counts")
                triage_note = ""
                if isinstance(triage_counts, dict):
                    parts = [
                        f"{cnt} {lbl}"
                        for lbl in ("APP_BUG", "TEST_BUG", "AMBIGUOUS", "ENVIRONMENT")
                        if (cnt := int(triage_counts.get(lbl, 0) or 0)) > 0
                    ]
                    if parts:
                        triage_note = f" · Triage: {', '.join(parts)}"
                test_loop_slot.info(
                    f"**Test loop:** Attempt {att}/{max_ret} — {pct}% ({passed}/{collected}){triage_note}"
                )

        coordinator = Coordinator(settings, progress=_on_progress)
        result = coordinator.generate_sync(brief, input_manifest)

        if result.state == "succeeded":
            status_box.update(
                label=f"Generation complete — Run {result.run_id} succeeded",
                state="complete",
                expanded=False,
            )
        elif result.state == "below_threshold":
            status_box.update(
                label=(
                    f"Generation complete (below threshold, best attempt restored) — "
                    f"Run {result.run_id}"
                ),
                state="complete",
                expanded=False,
            )
        else:
            stage_label = result.failed_stage or "unknown"
            status_box.update(
                label=f"Generation stopped at stage '{stage_label}' — Run {result.run_id}",
                state="error",
                expanded=True,
            )

        return result


def _render_banner(view: dict[str, Any], settings: Settings) -> None:
    """Render the top-of-results status banner for succeeded, below_threshold, or failed runs."""
    status = view.get("status") or {}
    state = str(status.get("state") or "unknown")
    stage = str(status.get("failed_stage") or status.get("stage") or "unknown")
    message = str(status.get("message") or "")
    best_attempt = status.get("best_attempt")
    raw_rate = status.get("pass_rate")
    rate_str = f" ({float(raw_rate) * 100:.1f}% passing)" if isinstance(raw_rate, (int, float)) else ""

    if state == "succeeded":
        st.success(f"**Run succeeded.** {message}".strip())
    elif state == "below_threshold":
        attempt_label = best_attempt if best_attempt is not None else 0
        st.warning(
            f"**Below {settings.pass_threshold:.0%} pass threshold:** best-so-far version "
            f"from attempt {attempt_label} returned after {settings.max_test_retries} retries"
            f"{rate_str}. {message}".strip()
        )
    elif state == "failed":
        st.error(
            f"**Generation stopped at stage: `{stage}`.** {message}\n\n"
            "Completed files, logs, and model usage recorded prior to the failure are preserved below."
        )
    else:
        st.info(f"**Run state:** `{state}` (stage: `{stage}`). {message}".strip())


def _render_overview_tab(view: dict[str, Any]) -> None:
    """Render Tab 1 (Overview): plan summary, requirements, task breakdown, and test-loop chart."""
    plan = view.get("plan") or {}
    if not plan:
        st.info("No `build_plan.json` artifact is available for this run.")
        return

    st.subheader(str(plan.get("project_name") or "Generated Project"))
    meta_cols = st.columns(3)
    meta_cols[0].markdown(f"**Package:** `{plan.get('package', '—')}`")
    entry = plan.get("entry_point") if isinstance(plan.get("entry_point"), dict) else {}
    meta_cols[1].markdown(f"**Launch:** `{entry.get('launch_command', '—')}`")
    deps = plan.get("dependencies") or []
    meta_cols[2].markdown(
        f"**Dependencies:** {', '.join(f'`{d}`' for d in deps) if deps else 'stdlib only'}"
    )
    if plan.get("summary"):
        st.write(plan["summary"])

    st.markdown("#### Requirements")
    reqs = plan.get("requirements") or []
    if isinstance(reqs, list) and reqs:
        req_rows = [
            {
                "ID": str(r.get("id", "")),
                "Priority": str(r.get("priority", "")),
                "Requirement": str(r.get("text", "")),
                "Source Quote": str(r.get("source_quote", "")),
            }
            for r in reqs
            if isinstance(r, dict)
        ]
        st.dataframe(req_rows, use_container_width=True, hide_index=True)
    else:
        st.caption("No structured requirements listed.")

    assumptions = plan.get("assumptions") or []
    edge_cases = plan.get("edge_cases") or []
    if assumptions or edge_cases:
        with st.expander("Assumptions & Edge Cases"):
            if assumptions:
                st.markdown("**Assumptions**")
                for item in assumptions:
                    if isinstance(item, dict):
                        rids = ", ".join(item.get("req_ids") or [])
                        st.markdown(f"- **{item.get('id', 'ASM')}** ({rids}): {item.get('text', '')}")
            if edge_cases:
                st.markdown("**Edge Cases**")
                for item in edge_cases:
                    if isinstance(item, dict):
                        rids = ", ".join(item.get("req_ids") or [])
                        st.markdown(
                            f"- **{item.get('id', 'EDGE')}** ({rids}): {item.get('text', '')} "
                            f"→ *{item.get('expected_behavior', '')}*"
                        )

    st.markdown("#### Task Breakdown & Parallel Worker Assignments")
    task_rows = build_task_breakdown_rows(plan, view.get("task_assignments") or {})
    if task_rows:
        st.dataframe(task_rows, use_container_width=True, hide_index=True)
    else:
        st.caption("No task assignments recorded yet.")

    st.markdown("#### Test-Fix Loop History")
    loop_summary = view.get("test_loop_summary") or {}
    loop_rows = build_test_loop_rows(loop_summary)
    if loop_rows:
        st.dataframe(loop_rows, use_container_width=True, hide_index=True)
        st.caption("Pass rate (%) across test-fix attempts")
        st.bar_chart(loop_rows, x="Attempt", y="Pass %")
    else:
        st.caption("No test-fix loop attempts recorded for this run.")


def _render_source_tab(view: dict[str, Any]) -> None:
    """Render Tab 2 (Source): generated non-test files with syntax highlighting."""
    source_files: list[str] = view.get("source_files") or []
    run_dir: Path = view["run_dir"]
    if not source_files:
        st.info("No source files have been generated under `project/` for this run.")
        return

    selected = st.selectbox(
        "Select source file",
        options=source_files,
        key=f"src_select_{view['run_id']}",
    )
    if selected:
        content = read_project_file_safe(run_dir, selected)
        st.code(content, language=file_language(selected), line_numbers=True)


def _render_tests_tab(view: dict[str, Any]) -> None:
    """Render Tab 3 (Tests): test files, test_plan traceability, and latest triage verdicts."""
    test_files: list[str] = view.get("test_files") or []
    run_dir: Path = view["run_dir"]

    if test_files:
        selected = st.selectbox(
            "Select test file",
            options=test_files,
            key=f"test_select_{view['run_id']}",
        )
        if selected:
            content = read_project_file_safe(run_dir, selected)
            st.code(content, language=file_language(selected), line_numbers=True)
    else:
        st.info("No files under `project/tests/` are present for this run.")

    st.markdown("#### Requirement Traceability (`reports/test_plan.json`)")
    test_plan = view.get("test_plan") or {}
    planned_tests = test_plan.get("tests") if isinstance(test_plan, dict) else None
    if isinstance(planned_tests, list) and planned_tests:
        plan_rows = [
            {
                "Test ID": str(item.get("test_id", "")),
                "Requirement IDs": ", ".join(str(r) for r in (item.get("req_ids") or [])),
                "Expected Value Derivation": str(item.get("derivation", "")),
            }
            for item in planned_tests
            if isinstance(item, dict)
        ]
        st.dataframe(plan_rows, use_container_width=True, hide_index=True)
    else:
        st.caption("No `reports/test_plan.json` entries recorded.")

    st.markdown("#### Latest Failure Triage Verdicts")
    latest_triage = view.get("latest_triage") or {}
    verdicts = latest_triage.get("verdicts") if isinstance(latest_triage, dict) else None
    if isinstance(verdicts, list) and verdicts:
        att = latest_triage.get("attempt", "?")
        st.caption(f"From `reports/triage_attempt_{att}.json`: {latest_triage.get('summary', '')}")
        verdict_rows = [
            {
                "Test ID": str(v.get("test_id", "")),
                "Classification": str(v.get("classification", "")),
                "Confidence": v.get("confidence", ""),
                "REQ IDs": ", ".join(str(r) for r in (v.get("req_ids") or [])),
                "Target File": str(v.get("target_file", "") or "—"),
                "Expected": str(v.get("expected", "")),
                "Actual": str(v.get("actual", "")),
                "Report / Fix": str(v.get("bug_report", "")),
            }
            for v in verdicts
            if isinstance(v, dict)
        ]
        st.dataframe(verdict_rows, use_container_width=True, hide_index=True)
    else:
        st.caption("No failure triage verdicts were needed or recorded for this run.")


def _render_instructions_tab(view: dict[str, Any]) -> None:
    """Render Tab 4 (Run instructions): generated project README and CLI replay command."""
    run_id = view["run_id"]
    st.markdown("#### Replay via Repository Runner (No API Keys Needed)")
    st.code(f"python scripts/run_project.py {run_id}", language="bash")

    st.markdown("#### Generated Project `README.md`")
    readme_text = str(view.get("project_readme") or "")
    if readme_text.strip():
        st.markdown(readme_text)
    else:
        st.info("No `project/README.md` file was generated for this run.")


def _render_execution_tab(view: dict[str, Any], settings: Settings) -> None:
    """Render Tab 5 (Run example and tests): live execution button and detailed test metrics."""
    run_dir: Path = view["run_dir"]
    run_id: str = view["run_id"]
    has_project = bool(view.get("files"))

    if st.button(
        "▶️ Run example and tests",
        key=f"exec_btn_{run_id}",
        type="primary",
        disabled=not has_project,
    ):
        with st.spinner("Running `python example.py` and `python -m pytest tests` in scrubbed environment…"):
            run_project(run_dir, settings, save=True)
        view.update(load_run_view(run_dir))

    exec_out = view.get("execution_output") or {}
    if not exec_out:
        st.info("Click **Run example and tests** to execute `example.py` and the `pytest` suite.")
        return

    example_data = exec_out.get("example") if isinstance(exec_out.get("example"), dict) else {}
    tests_data = exec_out.get("tests") if isinstance(exec_out.get("tests"), dict) else {}
    summary = exec_out.get("summary") if isinstance(exec_out.get("summary"), dict) else {}

    if example_data.get("timed_out"):
        st.error(
            f"⏱️ `example.py` timed out after {settings.example_timeout_s}s "
            f"(exit code {example_data.get('exit_code', 124)})."
        )
    if tests_data.get("timed_out"):
        st.error(
            f"⏱️ `pytest` timed out after {settings.pytest_timeout_s}s "
            f"(exit code {tests_data.get('exit_code', 124)})."
        )

    collected = int(summary.get("collected", 0) or 0)
    passed = int(summary.get("passed", 0) or 0)
    failed = int(summary.get("failed", 0) or 0)
    errors = int(summary.get("errors", 0) or 0)
    raw_rate = float(summary.get("pass_rate", 0.0) or 0.0)
    meets_threshold = bool(
        exec_out.get(
            "meets_threshold",
            collected >= settings.min_tests and raw_rate >= settings.pass_threshold,
        )
    )

    mcols = st.columns(6)
    mcols[0].metric("Collected", collected)
    mcols[1].metric("Passed", passed)
    mcols[2].metric("Failed", failed)
    mcols[3].metric("Errors", errors)
    mcols[4].metric("Pass %", f"{raw_rate * 100:.1f}%")
    mcols[5].metric("Threshold Met", "Yes" if meets_threshold else "No")

    exit_cols = st.columns(3)
    exit_cols[0].markdown(f"**Example exit code:** `{example_data.get('exit_code', '—')}`")
    exit_cols[1].markdown(f"**Pytest exit code:** `{tests_data.get('exit_code', '—')}`")
    exit_cols[2].markdown(f"**Overall runner exit code:** `{exec_out.get('exit_code', '—')}`")

    st.markdown("#### `example.py` Output")
    st.code(format_command_result(example_data), language="text")

    st.markdown("#### `pytest` Suite Output")
    st.code(format_command_result(tests_data), language="text")

    failures = summary.get("failures") if isinstance(summary.get("failures"), list) else []
    if failures:
        st.markdown(f"#### Failure & Error Details ({len(failures)})")
        for idx, item in enumerate(failures, start=1):
            if not isinstance(item, dict):
                continue
            tid = str(item.get("test_id", f"test_{idx}"))
            kind = str(item.get("kind", "failure")).upper()
            msg = str(item.get("message", ""))
            with st.expander(f"[{kind}] {tid} — {msg[:100]}"):
                st.markdown(f"**Message:** `{msg}`")
                tb = str(item.get("traceback") or "")
                if tb:
                    st.code(tb, language="python")


def _render_usage_tab(view: dict[str, Any]) -> None:
    """Render Tab 6 (Model usage): exact usage.json, partial warnings, key & agent tables."""
    usage_bundle = view.get("usage") or {}
    usage_json = usage_bundle.get("usage") if isinstance(usage_bundle.get("usage"), dict) else {}
    meta = usage_bundle.get("meta") if isinstance(usage_bundle.get("meta"), dict) else {}
    keys_usage = usage_bundle.get("keys") if isinstance(usage_bundle.get("keys"), dict) else {}

    if meta.get("partial"):
        partial_ids = meta.get("partial_call_ids") or []
        ids_str = ", ".join(f"`{cid}`" for cid in partial_ids) if partial_ids else "(unknown call ID)"
        st.warning(
            f"⚠️ **Partial token usage total:** One or more model responses lacked provider "
            f"usage metadata. Affected call ID(s): {ids_str} (see `run_log.jsonl` in the Logs tab)."
        )

    st.markdown("#### Model Usage Report (`usage.json`)")
    st.json(usage_json)

    raw_usage_bytes = (json.dumps(usage_json, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    st.download_button(
        label="⬇️ Download usage.json",
        data=raw_usage_bytes,
        file_name=f"usage_{view['run_id']}.json",
        mime="application/json",
        key=f"dl_usage_{view['run_id']}",
    )

    col_keys, col_agents = st.columns(2)
    with col_keys:
        st.markdown("#### Usage by Student Key Label (`key_usage.json`)")
        all_labels = [f"student_{i}" for i in range(1, len(KEY_ENV_NAMES) + 1)]
        extra_labels = [k for k in sorted(keys_usage) if k not in all_labels]
        key_rows = []
        for label in [*all_labels, *extra_labels]:
            stats = keys_usage.get(label) if isinstance(keys_usage.get(label), dict) else {}
            key_rows.append({
                "Key Label": label,
                "numApiCalls": int(stats.get("numApiCalls", 0) or 0),
                "totalTokens": int(stats.get("totalTokens", 0) or 0),
            })
        st.dataframe(key_rows, use_container_width=True, hide_index=True)

    with col_agents:
        st.markdown("#### Usage by Agent (`usage_meta.json`)")
        by_agent = meta.get("by_agent") if isinstance(meta.get("by_agent"), dict) else {}
        if by_agent:
            agent_rows = [
                {
                    "Agent": agent_name,
                    "numApiCalls": int((stats or {}).get("numApiCalls", 0) or 0),
                    "totalTokens": int((stats or {}).get("totalTokens", 0) or 0),
                }
                for agent_name, stats in sorted(by_agent.items())
                if isinstance(stats, dict)
            ]
            st.dataframe(agent_rows, use_container_width=True, hide_index=True)
        else:
            st.caption("No per-agent calls recorded.")


def _render_logs_tab(view: dict[str, Any]) -> None:
    """Render Tab 7 (Logs): trailing 200 JSONL lines of run_log.jsonl and mcp_audit.jsonl."""
    log_lines: list[str] = view.get("log_lines") or []
    mcp_lines: list[str] = view.get("mcp_audit_lines") or []

    st.markdown(f"#### Coordinator & Agent Log (`run_log.jsonl` — last {len(log_lines)} lines)")
    if log_lines:
        st.code("\n".join(log_lines), language="json")
    else:
        st.caption("No `run_log.jsonl` entries found.")

    st.markdown(f"#### MCP Tool Audit Log (`mcp_audit.jsonl` — last {len(mcp_lines)} lines)")
    if mcp_lines:
        st.code("\n".join(mcp_lines), language="json")
    else:
        st.caption("No `mcp_audit.jsonl` entries found.")


def _render_results_section(run_id: str, settings: Settings) -> None:
    """Load and render the complete Results view with fault-isolated tabs and ZIP download."""
    run_dir = settings.runs_dir / run_id
    if not run_dir.is_dir():
        st.warning(f"Run directory `{run_id}` was not found under `{settings.runs_dir}`.")
        return

    try:
        view = load_run_view(run_dir)
    except Exception as exc:
        st.error(f"Failed to load run `{run_id}`: {exc}")
        return

    st.divider()
    header_col, dl_col = st.columns([3, 1])
    with header_col:
        proj_title = (view.get("plan") or {}).get("project_name") or "Run Artifacts"
        st.header(f"Results — {proj_title} (`{run_id}`)")
    with dl_col:
        try:
            project_files = view.get("files") or []
            zip_bytes = zip_project(view["project_dir"]) if project_files else b""
            st.download_button(
                label="📦 Download project (.zip)",
                data=zip_bytes,
                file_name=f"{run_id}_project.zip",
                mime="application/zip",
                disabled=not project_files,
                use_container_width=True,
                key=f"dl_zip_{run_id}",
            )
        except Exception as exc:
            st.error(f"Could not build project ZIP: {exc}")

    try:
        _render_banner(view, settings)
    except Exception as exc:
        st.error(f"Error rendering run status banner: {exc}")

    tab_names = [
        "Overview",
        "Source",
        "Tests",
        "Run instructions",
        "Run example and tests",
        "Model usage",
        "Logs",
    ]
    tabs = st.tabs(tab_names)

    renderers = [
        lambda: _render_overview_tab(view),
        lambda: _render_source_tab(view),
        lambda: _render_tests_tab(view),
        lambda: _render_instructions_tab(view),
        lambda: _render_execution_tab(view, settings),
        lambda: _render_usage_tab(view),
        lambda: _render_logs_tab(view),
    ]
    for tab, name, render_fn in zip(tabs, tab_names, renderers):
        with tab:
            try:
                render_fn()
            except Exception as exc:
                st.error(f"Failed to render **{name}** tab due to a malformed artifact: {exc}")


def main() -> None:
    """Render the SWE 119 AI Coder Streamlit application."""
    st.set_page_config(page_title="AI Coder", layout="wide")
    _init_session_state()

    settings = load_settings(require_keys=False)
    has_keys = bool(settings.api_keys)
    _render_sidebar(settings)

    st.title("SWE 119 AI Coder")
    st.caption(
        "Multi-agent Python application & test generator communicating via Model Context Protocol (MCP)."
    )

    st.subheader("1. Describe the Application")
    st.file_uploader(
        "Upload requirement documents (.md, .txt, .pdf, .docx)",
        accept_multiple_files=True,
        type=["md", "txt", "pdf", "docx"],
        on_change=_on_upload,
        key="uploads",
    )

    for level, msg in st.session_state.get("upload_feedback") or []:
        if level == "error":
            st.error(msg)
        else:
            st.warning(msg)

    manifest_preview = st.session_state.get("upload_manifest") or []
    if manifest_preview:
        with st.expander(f"Ingested document manifest ({len(manifest_preview)} file(s))"):
            st.dataframe(manifest_preview, use_container_width=True, hide_index=True)

    btn_col1, btn_col2 = st.columns([1, 4])
    with btn_col1:
        st.button(
            "📄 Load Daily Digest sample",
            on_click=_on_load_sample,
            args=(settings.repo_root,),
            use_container_width=True,
        )

    st.text_area(
        "Requirements",
        key="brief_text",
        height=320,
        placeholder=(
            "Paste your software description and functional requirements here, "
            "or upload .md / .txt / .pdf / .docx specification files above…"
        ),
    )

    generate_clicked = st.button(
        "🚀 Generate",
        type="primary",
        disabled=not has_keys,
    )

    if generate_clicked:
        brief_raw = str(st.session_state.get("brief_text") or "")
        if not brief_raw.strip():
            st.error("Please describe the application or upload requirement documents")
        elif len(brief_raw) > settings.max_brief_chars:
            st.error(
                f"Requirements text is {len(brief_raw):,} characters, which exceeds the "
                f"maximum allowed length of {settings.max_brief_chars:,} characters."
            )
        else:
            submission_manifest = _build_submission_manifest(brief_raw)
            try:
                run_res = _run_generation_with_live_status(
                    settings, brief_raw, submission_manifest
                )
                st.session_state["current_run_id"] = run_res.run_id
                st.session_state["_sync_picker_to"] = run_res.run_id
            except Exception as exc:
                st.error(f"Unexpected coordinator failure: {exc}")

    active_run_id = str(st.session_state.get("current_run_id") or "")
    if active_run_id:
        _render_results_section(active_run_id, settings)


if __name__ == "__main__":
    main()
