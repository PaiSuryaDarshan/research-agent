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

1. Start in the foreground. Replace `<topic>` with the user's topic. Remove double quotes inside the topic before wrapping it in double quotes. Keep the run folder from the `Run folder:` line. Use forward slashes in paths. If the command fails, go to step 6.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe run \"<topic>\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=False, pty=False)
   ```

2. Show the anchor and copy the numbered research questions and queries exactly as printed. Say "I'll open an approval window on your screen: click OK to approve or Cancel." Then start the command in the background using the actual run folder.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe run --resume \"<run folder>\" --approve", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=True, pty=False)
   process(action="poll", session_id="<session ID>")
   process(action="log", session_id="<session ID>")
   ```

3. If the user wants changes, translate them into one `scope` command. Use the numbers from the last printed scope. Wait for any approval job to exit before changing the scope. Run the command, show the printed scope, then go back to step 2 for pop-up approval.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe scope \"<run folder>\" --add-query \"carbon capture sorbent stability\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=False, pty=False)
   ```

4. Keep the session ID and poll at most once per minute. Read the log once at completion if the poll omits the output. On success, report only the CLI summary lines and stop. If the CLI pauses for approval again, go back to step 2.

5. On exit code 3, tell the user the scope wasn't approved and ask what they want to change. For requested changes, follow step 3.

6. On exit code 2, show the CLI error. If it reported a run folder, read `<run folder>/state.json` and report any step marked `failed`. Use the command below only if the user asks to retry a failed run. Monitor it as in step 4.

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
