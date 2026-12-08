# Engineering decisions

How research-agent is built: stack, repo, workflow. What the system *is* lives in `design_decisions.md`; how we test it lives in `benchmark.md`. Decision numbers run in one sequence across all three files. Newest at the bottom. Never delete an entry: if a decision changes, add a new one that says which entry it replaces.

### D-001 — Claude writes Codex prompts and owns the docs; Codex never commits
- **Decision:** I talk to Claude; Claude writes Codex prompts (GOAL / CONTEXT / TASK / CONSTRAINTS / DONE WHEN) ending in a PowerShell `git add -A / git commit -m "<type>: <summary>" / git push` block. Claude hands over full replacement files for the project docs. No AGENTS.md, no OpenCode.
- **Why:** my standard workflow; I keep control of every commit and the docs stay consistent.
- **Rejected:** not recorded
- **Date:** 2026-11-25

### D-002 — Public repo, for my CV
- **Decision:** public GitHub repo. PDFs, parsed text, API keys, model files and run outputs are gitignored.
- **Why:** CV project, like BAP and boardgen.
- **Rejected:** private repo
- **Date:** 2026-11-25

### D-003 — Python
- **Decision:** Python package `research_agent` under `src/`.
- **Why:** MinerU, scholarly search clients and the LM Studio / provider APIs are all easy to use from Python.
- **Rejected:** TypeScript/Node
- **Date:** 2026-11-25

### D-004 — Triggered through a Hermes skill that calls a CLI
- **Decision:** a `research-agent` command line tool does the work; a Hermes skill calls it.
- **Why:** Hermes stays the daily interface; the CLI keeps the pipeline testable and usable without Hermes, including when Qwen is unloaded.
- **Rejected:** CLI only; scheduled daily run (can be added later)
- **Date:** 2026-11-25

### D-005 — Named research-agent, not litreview-agent
- **Decision:** repo, package and CLI are named `research-agent` / `research_agent`.
- **Why:** it's a science research agent, not only a literature-review tool.
- **Rejected:** litreview-agent (first working name)
- **Date:** 2026-11-25

### D-006 — Five root docs, one decision numbering
- **Decision:** `plan.md`, `design_decisions.md` (what the system is), `engineering_decisions.md` (how it's built), `benchmark.md` (how we test it, with its own "Benchmark decisions" section), `inspirations_from_prior_work.md`. Decisions are numbered D-001, D-002, … in one sequence across all files.
- **Why:** keeps design, engineering and testing apart without anything being written twice; a D-number means the same thing everywhere.
- **Rejected:** one decisions file for everything
- **Date:** 2026-11-25

### D-027 — Own repo, not a folder in the Anjali (agent system) repo
- **Decision:** research-agent lives in its own fresh public repo `research-agent`, separate from the Anjali multi-agent system repo. Shared pieces (Hermes, LM Studio client code) are duplicated for now rather than imported.
- **Why:** a standalone repo is a clearer CV piece (own README, benchmark and cost story), and keeps its five docs and decision log apart from Anjali's. It reuses little Anjali code so far.
- **Rejected:** a `research_agent/` folder inside the Anjali repo (buried on the CV, mixed decision logs; could be split out later with `git subtree split`)
- **Date:** 2026-11-25

### D-029 — Project docs live in `docs/`, not the repo root (replaces the location part of D-006)
- **Decision:** the five project docs (`plan.md`, `design_decisions.md`, `engineering_decisions.md`, `benchmark.md`, `inspirations_from_prior_work.md`), `cost_model.md` and the whiteboard images all live in `docs/`. The repo root keeps only `README.md`, config and code folders; the README links into `docs/`. D-006's split into five docs and one decision numbering still stands.
- **Why:** a tidy root reads better on GitHub for a CV repo; all documentation in one place.
- **Rejected:** five docs in the repo root (D-006's original location)
- **Date:** 2026-11-25

### D-030 — Discovery starts with OpenAlex; candidates saved as JSONL per run
- **Decision:** the first discovery source is the OpenAlex works search (free API key in `.env` as `OPENALEX_API_KEY`, required since 2026-02-13). Each run writes `data/runs/<timestamp>_<slug>/candidates.jsonl` (one de-duplicated paper per line, keyed by normalised DOI, else OpenAlex id) plus `run.json` (topic, queries, counts, API calls). Semantic Scholar, Crossref, arXiv and ChemRxiv come later behind the same candidate format.
- **Why:** OpenAlex has the broadest free coverage, abstracts and reference lists in one call, which citation expansion needs next. A search call costs $0.001 against a free $1/day budget, so a topic costs about a cent. JSONL is easy to diff, append and read back; `data/` is gitignored, so no paper metadata enters the repo.
- **Rejected:** all five sources at once (more code before anything is tested); a database (not needed yet)
- **Date:** 2026-11-25

### D-034 — Doc changes go inside Codex prompts (replaces the hand-over part of D-001)
- **Decision:** Claude no longer hands over replacement doc files. Each Codex prompt that changes docs has a DOC EDITS section with exact, word-for-word edits (append this text / replace this line with that line) for files in `docs/`. Codex applies them verbatim and touches nothing else in `docs/`. Claude keeps the claude.ai Project copies in sync. Codex still never commits (D-001).
- **Why:** downloading and dropping in files every step was tedious; one paste now covers code and docs.
- **Rejected:** full replacement files (D-001's original hand-over); letting Codex write doc text itself (docs would drift from the decisions made with Claude)
- **Date:** 2026-11-25

### D-045 — Control flow lives in Python code, never in prompts or model choices
- **Decision:** everything that decides *what happens next* is plain Python in `pipeline.py` and the agent modules: step order, loop caps, stop rules (`if new_papers < threshold: break`), which sections go to re-check (diff old vs new draft), retries, resuming, and which model a step uses (setup config). An LLM call is a function: fixed template + data in → strict JSON out → validated by code → retried if invalid. No model is ever asked "what should we do next?". Design side: D-009, D-043.
- **Why:**
  - **Reliability:** a 9B model forgets counts, thresholds and which sections it changed; an `if` statement doesn't. Each call is one narrow, checkable question, which is where small models are reliable.
  - **Context:** each call gets a small, fresh context (one abstract, one paper chunk, one section) instead of a growing chat history, so the 9B stays inside 64K on a 16 GB GPU.
  - **Reproducibility:** same inputs, same path. Two runs on one topic differ only in model outputs, not in which steps ran, so benchmark differences (D-017, D-018) are real.
  - **Traceability:** a bad report traces to one step, one input and one output saved in the run folder; nothing hides inside a model's improvised plan.
  - **Testability:** the controller, stop rules and checks are unit-tested with fake model outputs, without a GPU or an API key.
  - **Resumability:** saved state per step means a crash, a stopped run or an unloaded Qwen (GPU needed for MinerU or a simulation) resumes where it stopped (D-035 caching, D-039).
  - **Cost control:** token use per run is predictable and capped, because no model can decide to loop, re-read or call a cloud step again. That's what makes the cost model (D-015, D-026) hold.
  - **Safety:** text from a paper can't become an instruction that changes the run, since model outputs only fill data slots.
  - **Swappable models:** a step's model changes in config without touching the logic, so a step can move local ↔ cloud based on the benchmark.
- **Rejected:** an LLM orchestrator choosing the next step; Hermes Bot Mode bots handing off over @mentions; letting a model decide when a loop is done (it judges *what* is missing; code decides *whether* another round runs)
- **Date:** 2026-11-27

### D-047 — Codex commits and pushes in BAP jobs (replaces the commit part of D-001 and "Codex still never commits" in D-034)
- **Decision:** prompts go to Codex through BAP after I approve them. Codex runs the tests, stages only the intended files by path, checks the staged list for `.env`, `data/`, PDFs, model files and personal data, then commits with my git identity and pushes. No force-push, amend or rebase. If the tests fail, it stops without committing.
- **Why:** copy-pasting commit blocks was the slowest part of every step; the checks keep the public repo clean without me in the loop for each commit.
- **Rejected:** me committing by hand (D-001's original rule); `git add -A` (could stage run data or secrets)
- **Date:** 2026-11-30

### D-048 — Agents act only through validated CLI commands; errors state the next command
- **Decision:** Hermes (and any later agent) changes nothing directly: no file edits, no inline Python, no importing modules. Every action is a CLI command that validates its input (`run`, `scope`, `status`, later `models`). Every error message says what went wrong and which command to run next. Each step records its timing and tokens in the run's state.
- **Why:** in the first live tests, Qwen 9B rewrote `scope.json` with `python -c` (corrupting it) and improvised after bare errors such as `'query_details'`. A validated command can't corrupt state, and an error that names the next command leaves nothing to improvise. Timing and tokens per step are the start of traces for error analysis.
- **Rejected:** stricter wording in the skill alone (tried four times; each fixed one failure); letting agents edit run files
- **Date:** 2026-11-30

### D-049 — Parse PDFs with MinerU only; no vision-model transcription
- **Decision:** full texts are parsed by MinerU. A vision LLM is not used to transcribe pages.
- **Why:** born-digital PDFs already contain their text; MinerU extracts it character for character and returns page positions, which the verbatim quote checks and ledger locations need. A vision model retypes text from an image and can reword sentences or misread numbers, which breaks the quote check. It is also much slower (every word is generated as output).
- **Rejected:** Qwen vision transcription; a parser comparison now (MinerU trusted; revisit only if extraction checks show parsing errors)
- **Note:** a vision model may still check extracted tables against the page image later.
- **Date:** 2026-11-30

### D-057 — Full doc files from Claude, committed by me; Project copies always synced (replaces D-034)
- **Decision:** Claude hands over full replacement files for `plan.md`, `design_decisions.md` and `engineering_decisions.md`; I review, place and commit them myself. An approved Codex job may still change a doc, and then Codex commits it with the code (D-047). Whichever route changes a doc, Claude updates its claude.ai Project copy to match the repo.
- **Why:** decisions D-050 to D-056 were written by Codex and never reached the Project copies, so Claude was working from files missing seven decisions and couldn't hand over safe replacements. Full files are quicker for me to check and drop in than edit lists.
- **Rejected:** exact edits inside every Codex prompt (D-034; the Project copies drifted); me editing every doc by hand
- **Date:** 2026-12-01

### D-058 — Doc changes as exact edits applied by Codex; Claude syncs its copy (replaces D-057)
- **Decision:** Claude writes only the changes to `plan.md`, the decision logs and `inspirations_from_prior_work.md`, as exact edits: append this entry, replace this quoted section with this text, mark D-0xx as replaced by D-0yy. Codex applies them word for word at the end of that phase's job, in a separate `docs:` commit; it never writes doc content itself. A replace edit whose quoted text doesn't match exactly once is skipped and reported. Codex reports the sha256 of each changed file; Claude applies the same edits to its local copy and uploads it to Project Docs. At the start of a session that touches the docs I attach the current `docs/` files; before tagging a release I upload the docs for Claude to check against its copy and Project Docs. Full rewrites happen only when I ask or when a doc needs a big restructure.
- **Why:** retyping whole files cost Claude output on every change. Closing phase 5c changed about 30 lines but meant retyping about 14,000 tokens, about 90% of it unchanged, and the decision log only grows. Codex reads files cheaply, writes small edits and runs on my Codex plan. D-034 tried edits inside prompts before, but the Project copies drifted; the exact-match rule, the hashes, the sync step and the pre-tag check close that gap.
- **Rejected:** full replacement files on every change (D-057; the cost grows with the log); Project Docs as the only copy (no edit-in-place, so it still needs full rewrites); separate BAP jobs just for docs
- **Date:** 2026-12-01

### D-059 — Step 7 paused; Step 8 onwards uses the current local setup
- **Decision:** Step 7 (screening test set) pauses at its last stage (7c results, 7d production decision) and is finished later. Step 8 onwards runs with the current default local setup (Qwen in LM Studio, same quantisation and settings as now). No model changes until Step 7 is done.
- **Why:** I'm short on time, and labelling and benchmarking shouldn't hold up the pipeline. Step 8 doesn't depend on screening accuracy: screening already runs and keeps papers when unsure, so the open risk is only how many relevant papers it wrongly drops.
- **Rejected:** finishing Step 7 before Step 8
- **Date:** 2026-12-08

### D-060 — MinerU setup copied verbatim from parser-benchmark-reboot and reproduced
- **Decision:** the MinerU CUDA setup (runner `p2_mineru_standard_cuda`: MinerU 4.2.2, hybrid backend, standard tier, llama.cpp b10000 serving MinerU2.5-Pro-2605-1.2B Q8_0) is copied byte for byte into `mineru_setup/` (19 files, sha256-checked, from parser-benchmark-reboot commit 5d0807a). It runs in its own venv as a subprocess; research-agent's venv gets no heavy dependencies. No submodule and no path dependency on the source repo. Reproduction on the same 44 inputs (`mineru_setup/REPRODUCTION.md`): 44/44 completed; 35/44 outputs byte-identical and the other 9 at 99.5–99.996% markdown similarity; the 26 headline inputs run detached were 3.2% slower than the source (Tier B 3.13 vs 2.80 s/page, Tier C 12.69 vs 12.10 s/page); peak VRAM +5.3 GB.
- **Why:** MinerU was the best parser in my benchmark (accuracy 0.823, 5.2 s/page on CUDA). Copying instead of rebuilding keeps the measured setup; reproducing it proves the copy works on this machine before anything is built on it.
- **Rejected:** rebuilding the setup from scratch; linking to the other repo (git submodule or path dependency)
- **Note:** MinerU output isn't fully deterministic between runs, hence parse-once (D-062). The headline gap (6.68 vs 5.20 s/page) came mostly from the first 3 inputs, which ran inside a Codex turn.
- **Date:** 2026-12-08

### D-063 — GPU sharing: parse refuses on a busy GPU; LM Studio handling is opt-in; time-boxed calls
- **Decision:** by default `parse` (alone or inside `run`) never loads or unloads models. If LM Studio or another process holds the GPU, or more than 6 GB is in use, it refuses (exit code 4) and tells me to unload my model and rerun. Automatic unload → MinerU → reload of the same models is kept behind `--manage-lmstudio` (off by default; Hermes never uses it), with `research-agent lmstudio-restore <run>` for recovery. Every subprocess gets stdin closed and a timeout, and on timeout the whole process tree is killed and the MinerU llama-server shut down. Inside `run`, parse is time-boxed so each call fits Hermes's per-command timeout (the skill passes 1,500 s) and `run --resume` continues. Long GPU batches launched from BAP run as detached, resumable background processes with a progress file, because BAP turns end at 10 minutes.
- **Why:** MinerU needs about 5.5 GB and Qwen needs most of the rest of the 16 GB card, so they can't share it. The first automatic unload/reload job hung for about 70 minutes and left an orphan MinerU server; a refusal with a clear next step can't hang and never leaves Hermes without its model.
- **Rejected:** automatic unload/reload as the default (hung once, cause unknown); running Qwen and MinerU together (doesn't fit in VRAM); waiting on BAP's own timeout (it didn't catch the hang)
- **Date:** 2026-12-08

### D-065 — Codex sandbox elevated; per-run pytest temp folders
- **Decision:** the Codex Windows sandbox runs elevated, and pytest temp folders go per run under `.pytest_runs/` (commit 4a9fca8).
- **Why:** Python 3.14 creates temp folders with `0o700` permissions, which the unelevated sandbox couldn't read, so tests failed for reasons unrelated to the code.
- **Rejected:** not recorded
- **Date:** 2026-12-08
