# research-agent plan

A science research agent: give Hermes a topic and get a rigorous ~6-page review with traceable, verifiable citations, possibly one per day. Four agents (Research, Analyst, Writer, Editor/reviewer) run on a plain-code pipeline: an agentic workflow, with autonomy added only where the benchmark shows it helps (`docs/why_agentic_workflow.md`). Local models (Qwen in LM Studio) and local parsing (MinerU) do the heavy reading; cloud models do only the highest-reasoning steps, and only after the whole pipeline works locally. Public repo, for my CV.

## Current state
| What works | Where |
|---|---|
| Hermes + Qwen 3.5 9B in LM Studio, driving the pipeline through the research-agent skill (installed as a junction to `hermes_skill/research-agent/`) | local PC |
| `research-agent run`: queries → scope approval (desktop pop-up) → discover → screen, on a resumable state machine | `src/research_agent/pipeline.py`, `cli.py` |
| `scope` (safe query edits), `status` | `cli.py` |
| Discovery: OpenAlex + arXiv, one-hop citation expansion, de-duplication (DOI, OpenAlex id, arXiv id, title + first author), ranking with foundational papers and new-preprint slots | `agents/research/` |
| Screening: local Qwen, one call per paper, keep if unsure | `agents/research/screening.py` |
| Recall test against a reference review, with leakage guard | `benchmark_tools/recall.py` |
| Architecture, benchmark plan with pre-registered expectations, cost model | `docs/` |

## Order of work
1. ~~Repo skeleton~~ ✅ 2026-11-25
2. ~~Discovery: OpenAlex search, citation expansion, ranking, abstract fallback~~ ✅ 2026-11-25 (D-030, D-031, D-032, D-037)
3. ~~Screening: local Qwen, keep if unsure~~ ✅ 2026-11-25 (D-035)
4. ~~Query generation with keyword feedback round~~ ✅ 2026-11-25 (D-038, D-041, D-042)
5. ~~Discovery-recall validation on a second topic (MOFs: pool recall 57–64%)~~ ✅ 2026-11-25 (D-036)
6. `run` + Hermes skill, and making them safe ← **current**
   - 6a. ~~`run` on the state machine, Hermes skill, pop-up approval, `scope`, `status`, de-duplication, arXiv~~ ✅ 2026-11-30 (D-039, D-047, D-048, D-050, D-051)
   - 6b. Live Hermes test of `scope` and the pop-up
   - 6c. Error messages that state the next command; timing and tokens per step recorded in the run (D-048)
   - 6d. Measurements on the MOF topic: arXiv on vs off; cap 300 / 500 / 1000; every missed reference attributed to the stage that lost it; count of ChemRxiv and other preprint DOIs already reaching us through OpenAlex (D-051)
   - 6e. Docs: this plan, decisions D-047 to D-053, `why_agentic_workflow.md`, README link
   - 6f. Cap 1000 for screening (D-054); ranking experiment on saved pools; arXiv re-check on the interatomic-potentials topic; evaluator input fix
7. Screening test set (D-053): a tool samples ~100 papers from past runs; I label include/exclude (~1 hour); `research-agent eval-screening` scores precision and recall per setup (9B Q4 vs Q8, Med vs Ultra effort, 27B). Decides the screening model and quantisation.
8. Full texts: open-access PDFs plus a drop folder for the rest, downloaded in parallel → MinerU only (D-049) → sections with DOI / page / section ids
9. Evidence ledger: schema → local per-paper extraction (strict format + verbatim quote) → checks with one retry on the exact failure (quote not verbatim, number or unit not matching the parsed table), then flagged
   → **minimum version done: topic in, evidence ledger out**
10. Ledger accuracy test (D-023) with the quantisation comparison (D-024) → **gate: the Analyst isn't built until the ledger passes**
11. Model layer (D-033): model per stage in config; `research-agent models` to show and change it (so Hermes can switch models through a validated command)
12. Analyst: gap check (capped loop back to search) and synthesis & outline
13. Writer + Editor: draft → citation/quote checks → review with acceptance tests → targeted revision → re-check with escalation → finish
14. Buy API keys after checking current prices: DeepSeek V4 Flash behind Hermes, V4 Pro for scoping and gap check, Claude for synthesis, Gemini for review; cloud clients with thinking budgets (D-026) and batch for synthesis (D-025); default back to optimized (D-016)
15. Bounded search agent (D-052): JSON plan of search actions, validated by code against tools, arguments, order and budget
16. Full benchmark: setups × topic set; arms A (fixed workflow), B (bounded search agent), C (GPT Researcher on the same models) (D-046); blind grading by me, including yes/no key points per topic

More preprint servers (ChemRxiv, engrXiv and others) get their own search only where 6d shows OpenAlex misses them.

## Current step
Step 6: finish 6b–6e. All LLM steps local until step 14 (D-033).

## Folder layout
```
research-agent/
  src/research_agent/
    cli.py              # `research-agent` command (Hermes skill calls this)
    pipeline.py         # plain state machine: ordered steps, saved state, retries, approval gate
    agents/
      research/         # queries, discovery (OpenAlex, arXiv), dedup, ranking, screening; later acquisition, parsing, extraction
      analyst/          # gap check, synthesis & outline
      writer/           # draft, targeted revision, finish
      editor/           # citation/quote checks, review, re-check, escalation
    ledger/             # evidence ledger schema + storage
    llm/                # model clients + setup configs
    benchmark_tools/    # recall, screening eval
  profiles/science/     # prompts, report template, review checklist (config, not code)
  benchmark/            # topic set, labels, grading, results
  hermes_skill/         # Hermes skill that calls the CLI
  docs/                 # project docs (D-029)
  tests/
  data/                 # gitignored: pdfs, parsed text, index, runs
  README.md             # links into docs/
```

## How the docs work
Claude writes doc changes as exact edits inside Codex prompts (D-034). Codex applies them, runs the tests, commits and pushes by itself (D-047). Claude keeps the claude.ai Project copies in sync.
