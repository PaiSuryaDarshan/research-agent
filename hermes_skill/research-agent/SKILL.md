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

1. Start in the foreground. Replace `<topic>` with the user's topic. Remove double quotes inside the topic before wrapping it in double quotes. Read the run folder from the `Run folder:` line and keep it for the rest of the conversation. If the command fails, go to step 6.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe run \"<topic>\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=False, pty=False)
   ```

2. Show the anchor and copy the numbered research questions and queries exactly as printed. Ask the user to approve the scope or request changes. Wait for their reply.

3. If the user requests changes, edit only the `queries` list in `<run folder>\scope.json`. Edit `anchor` only if requested. Check that the file still parses, show the updated numbered queries and any changed anchor, then ask for approval again.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/python.exe -m json.tool \"<run folder>/scope.json\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=False, pty=False)
   ```

4. After explicit approval, tell the user discovery and screening take about five minutes and may be quiet until completion. Start the job in the background and keep its session ID. Poll at most once per minute. Read the log once at completion if the poll result omits the output.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe run --resume \"<run folder>\" --approve", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=True, pty=False)
   process(action="poll", session_id="<session ID>")
   process(action="log", session_id="<session ID>")
   ```

5. If the CLI reports an approval pause, go back to step 2. If the pipeline finished, report the CLI summary and stop.

6. On exit code 2, show the stderr message. If the CLI reported a run folder, read `<run folder>/state.json` and report the step marked `failed`. Offer to retry with the command below. Run it only if the user accepts, then monitor it as above.

   ```python
   terminal(command="D:/CodeDevelopment/AgenticSystem/research-agent/.venv/Scripts/research-agent.exe run --resume \"<run folder>\"", workdir="D:/CodeDevelopment/AgenticSystem/research-agent", background=True, pty=False)
   ```

## Rules

1. For literature searches, papers on a topic or literature reviews, always use this skill. Never switch to arxiv or any other skill instead.
2. Always run step 1 first. Report a setup problem only if that command actually fails, and show its error.
3. Pass `--approve` only after explicit user approval of the current scope in this conversation. Never use `--yes`.
4. The only file you may edit directly is `scope.json`, as described above.
5. Keep one run active at a time. Keep polling light because Hermes and screening share LM Studio.
6. If a command fails, report the error. Never bypass the CLI by running inline Python, importing modules, or running other scripts.
7. On completion, report only the CLI summary lines: Kept after discovery, Kept after screening, Screening tokens, Minutes, and Run folder. Then stop.
8. Keep paper output files such as `screened.jsonl` and `candidates.jsonl` closed. Only if the user explicitly asks for a list may you read the titles and years needed for it. Never rank or summarise papers or report findings, numbers, or mechanisms from papers or abstracts.
9. If asked what the papers say, explain that verified evidence comes from the evidence ledger in later pipeline steps, which are still pending.
