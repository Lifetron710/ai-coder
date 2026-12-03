# AI Coder graded demo recording script

Record one MP4 showing a complete run with the team's assigned functional requirements. The [course instructions](assignment/SWE119_Final_Project_Requirement.md) require GUI input, generated code and tests, working execution, and actual model usage. There is no required runtime or voiceover.

## Prepare the recording

- Use the integrated checkout with a working Coordinator, Testing Agent and Runner. Set up the team's chosen backend using its `.env.example` and a permitted personal key. Verify a live run before recording. Keep the key and local `.env` out of the recording.
- Prepare the team's assigned **Daily Digest** functional requirements, including the expected category selection, ranking, and output behavior. The [bundled sample](../examples/daily_digest_requirements.md) is useful for rehearsal. Use the team's actual assigned brief in the graded recording.
- Use a genuine run's execution results and saved model usage for the recording. Score Board smoke runs using `FakeTransport` are offline verification.
- Start Streamlit from the integrated repository as described in the [README](../README.md). Zoom the browser so requirements, progress, code, and test counts are legible. Keep the generated run ID visible where possible.

## Recording sequence

| Scene | What to show | What to explain |
| --- | --- | --- |
| 1. Enter Daily Digest requirements | Upload the assigned document or paste the brief into **Requirements**. Show the extracted text, including representative functional requirements, then click **Generate Project**. | The editor is the final brief that will be saved for the run. |
| 2. Follow the agents | Show the Orchestrator, participating coding workers, integration checks, Testing Agent, and test-loop progress as they report. Open **Overview** to show the requirement list and task-to-worker assignments. | The Orchestrator plans dependencies, workers implement assigned files, and the Testing Agent validates behavior. Point to one MCP handoff in **Logs**. |
| 3. Inspect generated deliverables | In **Source**, open the entry point and a function implementing a visible Daily Digest requirement. In **Tests**, open a runnable case and its requirement ID mapping. Show **Run instructions**. | Connect the brief to actual source and assertions, and point out the commands the viewer can rerun. |
| 4. Execute Daily Digest and its tests | Click **Run example and tests**. Show the digest output, exit codes, collected/passed counts, and pass rate. If the example exercises only part of the app, also run the launch command shown in the generated README. Open a failure or triage detail if the live run produced one. | Show at least **10 collected tests**, at least **8 passing**, and **80% or higher**. If 12 tests are collected, at least 10 must pass. Use the counts shown by this run. |
| 5. Show model usage | Open **Model usage**, show the run's exact `usage.json`, and click **Download usage.json**. Show any partial-usage notice, if present. | Describe actual dispatched call counts and provider-reported tokens for each displayed model. Use this run's values. |
| 6. Download and find the run | Click **Download project (.zip)** and show the saved run in **Past runs**. If helpful, open the ZIP and point out the source, tests, and generated README. | The project download is the generated application bundle. The course repository ZIP is a separate submission item. |

Optional final shot from the integrated repository. Replace the placeholder with the recorded run ID and show the replay output.

```sh
python scripts/run_project.py <recorded-run-id> --no-save
```

## Review the MP4

- Verify that the requirements, generated files, working Daily Digest example, test metrics, and real usage report are legible in the exported video.
- Check that the run ID and artifacts correspond, the test threshold is met, and the video contains no credentials.
- Save the MP4 and retain the reviewed run artifacts for the report and, if approved for inclusion, clean-checkout replay.
