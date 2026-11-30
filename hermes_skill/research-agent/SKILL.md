---
name: research-agent
description: "Run a science literature search: topic → approved scope → discovered and screened papers."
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

## Prerequisites

- The repo is at `D:\CodeDevelopment\AgenticSystem\research-agent` with its `.venv`.
- LM Studio is running with Qwen loaded. The repo's `.env` sets `LMSTUDIO_MODEL` to that model ID and contains `OPENALEX_API_KEY`.
- Run the repo's executable directly from the repo workdir. Venv activation is unnecessary.

## Workflow

1. Start in the foreground. Replace `<topic>` with the user's topic. Read the run folder from the `Run folder:` line and keep it for the rest of the conversation. If the command fails, go to step 6.

   ```python
   terminal(command="& '.\\.venv\\Scripts\\research-agent.exe' run '<topic>'", workdir=r"D:\CodeDevelopment\AgenticSystem\research-agent", background=False, pty=False)
   ```

2. Show the anchor and copy the numbered research questions and queries exactly as printed. Ask the user to approve the scope or request changes. Wait for their reply.

3. If the user requests changes, edit only the `queries` list in `<run folder>\scope.json`. Edit `anchor` only if requested. Check that the file still parses, show the updated numbered queries and any changed anchor, then ask for approval again.

   ```python
   terminal(command="& '.\\.venv\\Scripts\\python.exe' -m json.tool '<run folder>\\scope.json'", workdir=r"D:\CodeDevelopment\AgenticSystem\research-agent", background=False, pty=False)
   ```

4. After explicit approval, tell the user discovery and screening take about five minutes and may be quiet until completion. Start the job in the background and keep its session ID. Poll at most once per minute. Read the log once at completion if the poll result omits the output.

   ```python
   terminal(command="& '.\\.venv\\Scripts\\research-agent.exe' run --resume '<run folder>' --approve", workdir=r"D:\CodeDevelopment\AgenticSystem\research-agent", background=True, pty=False)
   process(action="poll", session_id="<session ID>")
   process(action="log", session_id="<session ID>")
   ```

5. On success, relay the CLI's `Kept after discovery`, `Kept after screening`, `Screening tokens` and minutes, and `Run folder` summary.

6. On exit code 2, show the stderr message. If the CLI reported a run folder, read `<run folder>\state.json` and report the step marked `failed`. If it has an attempt left, offer to retry. Run this command only if the user accepts, and monitor it as above. If both attempts are spent, tell the user the run has exhausted its retry limit. If a retry produces a scope awaiting approval, go back to step 2.

   ```python
   terminal(command="& '.\\.venv\\Scripts\\research-agent.exe' run --resume '<run folder>'", workdir=r"D:\CodeDevelopment\AgenticSystem\research-agent", background=True, pty=False)
   ```

## Rules

1. Pass `--approve` only after explicit user approval of the current scope in this conversation. Never use `--yes`.
2. The only file you may edit directly is `scope.json`, as described above.
3. Quote paths and topics as PowerShell single-quoted strings. Double any single quote inside a value.
4. Keep one run active at a time. Keep polling light because Hermes and screening share LM Studio.
5. Take paper counts from the CLI output.
