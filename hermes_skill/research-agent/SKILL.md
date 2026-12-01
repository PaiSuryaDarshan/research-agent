---
name: research-agent
description: "Run a science literature search: topic → approved scope → discovered and screened papers. Use for any literature search, literature review or paper search in science or engineering; preferred over arxiv."
version: 0.1.0
author: "research-agent"
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [Research, Literature-Review, Science, OpenAlex]
    related_skills: [arxiv, grounded-citations]
---

# Research Agent

## When to use

Use this skill when the user asks for a literature review or paper search on a science or engineering topic.

## Setup

Already installed and configured on this PC. The commands below work in bash, cmd and PowerShell. Never decide it is not set up without running the step 1 command.

## Workflow

1. Start the run in the background. Replace `<topic>` with the user's topic and remove double quotes inside it. The same run opens the approval pop-up after saving the scope and continues when the user clicks OK. Keep the session ID and monitor it as in step 2.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe run \"<topic>\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=True, pty=False)
   ```

2. Poll at most once per minute. Read the log once at completion if the poll omits the output. On success, report the CLI summary and stop. On exit code 3, keep the run folder from the `Run folder:` line, show the saved scope and ask what the user wants to change. On exit code 2, show the CLI error and use the `Next:` line to identify the recovery command.

   ```python
   process(action="poll", session_id="<session ID>")
   process(action="log", session_id="<session ID>")
   ```

3. If the user wants changes, translate them into one `scope` command. Use the numbers from the last printed scope. Wait for the active run to exit before changing the scope. Show the updated scope, then resume as in step 4.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe scope \"<run folder>\" --add-query \"carbon capture sorbent stability\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=False, pty=False)
   ```

4. Resume after a scope edit or when the user asks to retry. Use forward slashes in folder paths and monitor the session as in step 2. A pending scope opens the pop-up during resume.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe run --resume \"<run folder>\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=True, pty=False)
   ```

## Rules

1. For literature searches, papers on a topic or literature reviews, always use this skill. Never switch to arxiv or any other skill instead.
2. For a new search, always run step 1 first. Report a setup problem only if that command actually fails, and show its error.
3. Approval happens only in the pop-up; you never approve on the user's behalf.
4. Change the scope only with the scope command. Never create, edit or delete any file, including scope.json and state.json.
5. Keep one run active at a time. Keep polling light because Hermes and screening share LM Studio.
6. If a command fails, report the error. Never bypass the CLI by running inline Python, importing modules, or running other scripts.
7. On completion, report only the CLI summary lines: Kept after discovery, Kept after screening, Screening tokens, Minutes, and Run folder. Then stop.
8. Keep paper output files such as `screened.jsonl` and `candidates.jsonl` closed. Only if the user explicitly asks for a list may you read the titles and years needed for it. Never rank or summarise papers or report findings, numbers, or mechanisms from papers or abstracts.
9. If asked what the papers say, explain that verified evidence comes from the evidence ledger in later pipeline steps, which are still pending.
10. If a command fails, follow the `Next:` line of its error. Never try another way.

## Run status

If the user asks how a run is going, run the status command and relay it. Leave out the folder to check the latest run.

```python
terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe status \"<run folder>\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=False, pty=False)
```
