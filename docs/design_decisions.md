# Design decisions

What research-agent *is*: architecture, agents, model allocation. How it's built lives in `engineering_decisions.md`; how we test it lives in `benchmark.md`. Decision numbers run in one sequence across all three files.

## Architecture

![Pipeline](science_research_agent_whiteboard.png)
Live whiteboard: https://claude.ai/artifact/QoEpAaVBPE6A8E1Bw37TQj

**Core idea:** expensive reasoning is token-light; token-heavy reading needs only moderate reasoning. So heavy reading runs locally (costs GPU time, not money) and cloud models get small, compact inputs for the hard thinking.

**Shape:** Hermes is the only free-roaming agent. It calls the `research-agent` CLI, where a plain state machine (not an LLM) runs 14 steps grouped into four agents. Each LLM step is a fixed call: given input, given prompt, strict output format. The only loops are capped ones: discovery rounds and revision rounds.

### Steps by agent (default setup: optimized)
| Agent | Step | Runs on | Reasoning | Tokens |
|---|---|---|---|---|
| Research | Scoping & research questions | Cloud: DeepSeek V4 Pro | ★★★★★ | ★ |
| Research | Queries + citation expansion | Local LLM + search APIs | ★★★ | ★ |
| Research | Rank candidates (citation graph, recency, relevance) | Software | none | none |
| Research | Screen abstracts (keep if unsure) | Local LLM | ★★★ | ★★★ |
| Research | Gap check on clustered list → back to queries | Cloud: DeepSeek V4 Pro | ★★★★★ | ★★ |
| Research | Fetch · parse · index (MinerU) | Software (GPU) | none | none |
| Research | Per-paper extraction (full read) | Local LLM | ★★★ | ★★★★★ |
| Research | Extraction checks (units, tables vs page image) | Software | ★ | ★ |
| Research | **Evidence ledger** (data store) | Software | none | none |
| Analyst | Synthesis & outline | Cloud: Claude Sonnet 5.5 | ★★★★★ | ★★ |
| Writer | Draft main body | Local LLM | ★★★ | ★★ |
| Editor | Citation & quote checks (DOI resolves, quote in source) | Software | none | none |
| Editor | Scientific review (claims vs ledger, writes acceptance tests) | Cloud: Gemini 4 Argon | ★★★★★ | ★★★ |
| Writer | Targeted revision (affected sections only) | Local LLM | ★★★ | ★ |
| Editor | Re-check (pass/fail against acceptance tests) | Cloud: Gemini 3.8 Flash | ★★ | ★ |
| Writer | Finish: abstract, intro, conclusion | Local LLM | ★★ | ★ |

Scoping and gap check are listed under Research because they steer the search; they use cloud models because they are the hardest reasoning in that agent.

### Evidence ledger
The central data store. One record per extracted claim: claim, verbatim quote, DOI, section, page, numbers + units, conditions (e.g. functional/basis set, gas phase vs solvent, ΔG vs ΔE, computed vs experimental, temperature), method, paper id.
- The writer cites ledger ids; the reviewer checks claim-to-entry links instead of re-reading papers; a revision only touches the affected entries.
- Provenance without relying on AI summaries.
- Synthesis gets a *compact* ledger (claim, numbers, conditions, id); quotes and pages stay local for the free automatic checks.
- Its accuracy is measured directly (D-023) before anything is built on it.
Next design task: the exact schema.

### Discovery
Full-text access is solved (D-008), so coverage is a discovery problem.
1. Seed queries from the scoping questions → OpenAlex, Semantic Scholar, Crossref, arXiv, ChemRxiv.
2. Citation expansion, 1 hop backwards and forwards from the strongest seeds. This finds recent work no model's training data contains.
3. Rank by citation-graph position + recency + relevance (maths, not an LLM).
4. Local screening biased to recall.
5. Cloud gap check on a clustered list (titles + one line each), one round by default.
6. Stopping rule: stop when a new round adds few relevant papers.
Illustrative funnel: ~300 candidates → ~60 after screening → 30–40 read in full.

### Review loop
1. Software checks every citation and quote first.
2. Gemini 4 Argon reviews and writes an **acceptance test** per issue ("fixed when the claim is limited to gas-phase DFT results and cites L-14 and L-22, or is removed").
3. The writer revises only the affected sections.
4. Software compares the old and new text: any new sentence that cites nothing in the ledger fails automatically.
5. Gemini 3.8 Flash answers pass/fail per acceptance test. Unsure → escalate that one issue to Argon (the changed paragraph + its ledger entries + the test, ≈ $0.02).
6. Two revision rounds at most; anything still open goes to Argon or is flagged as unresolved in the final report, never silently accepted.
7. Approved → the writer finishes (abstract, intro, conclusion) from the reviewed body.

### Not yet decided (proposed)
- **Domain profiles and topic libraries:** the multi-domain goal is decided (D-028); how profiles work is not. Proposal: one engine; domain profiles (science first, then finance, CS, maths, business) hold sources, evidence rules, ledger fields, prompts, report template and review checklist; topics (e.g. keratin) hold scope, seed papers and a growing paper library. Extract the general design when a second profile exists. `profiles/science/` in the layout prepares for this.
- **RAG stance:** don't use retrieval for extraction (it only finds what you knew to ask); read every selected paper fully. RAG serves the writer and reviewer.
- Ledger schema; MinerU table/equation handling; extraction quantisation (Q4_K_M now, Q6_K / Q8_0 tested under D-024); GPU scheduling between Qwen, MinerU and simulations; remote access and remote GPU jobs (in the original brief, not designed yet).
- **Scheduled runs:** whether daily runs started by Hermes Scheduled jobs use a pre-approved scope or skip the scoping checkpoint (D-044).

## Decisions
Newest at the bottom. Never delete an entry: if a decision changes, add a new one that says which entry it replaces.

### D-007 — Minimum version: topic in, evidence ledger out
- **Decision:** build discovery → screening → acquire/parse → evidence ledger first, with no writing. The Analyst, Writer and Editor agents come after.
- **Why:** finding the right papers and extracting evidence with provenance are the foundation; a fluent report on top of a weak ledger is worthless.
- **Rejected:** discovery only; crude end-to-end thin slice
- **Date:** 2026-11-25

### D-008 — Full-text access is handled by me
- **Decision:** the pipeline assumes it can get any paper it needs (I have legal access). It doesn't design around paywalls.
- **Why:** my access covers it; coverage then depends on discovery, not access.
- **Rejected:** open-access-only design
- **Date:** 2026-11-25

### D-009 — Four agents on a plain-code pipeline
- **Decision:** Research, Analyst, Writer and Editor/reviewer agents, as on the whiteboard. A plain state machine runs the steps; each LLM step is a fixed call with a strict output format. Hermes is the only free-roaming agent.
- **Why:** I want the work organised as clear agents with a writer ↔ editor feedback loop. Fixed calls keep a 9B local model reliable, token counts predictable and each step testable.
- **Rejected:** 14 independent agents; an LLM orchestrator
- **Date:** 2026-11-25

### D-010 — The evidence ledger is the central data store
- **Decision:** every downstream step works from ledger records (claim, quote, DOI, section, page, numbers, conditions, method), not from raw papers or AI summaries.
- **Why:** provenance for every claim, cheap review (check links, not papers) and revisions that touch only affected entries.
- **Rejected:** summary-only notes
- **Date:** 2026-11-25

### D-011 — Local models everywhere except the highest-reasoning steps
- **Decision:** local models (currently Qwen 3.5 9B in LM Studio) run queries, screening, extraction, drafting, revision and finishing. Cloud models run only scoping, gap check, synthesis & outline, review and re-check.
- **Why:** keep recurring API cost minimal; the cloud steps are the token-light, reasoning-heavy ones.
- **Rejected:** one cloud agent doing the whole review
- **Note:** drafting is the riskiest local step; it gets a paragraph-level outline (claim + ledger ids per paragraph). If review keeps finding many problems, drafting is the first step to move to the cloud.
- **Date:** 2026-11-25

### D-012 — Claude only on synthesis & outline
- **Decision:** synthesis & outline → Claude Sonnet 5.5. Scoping and gap check → DeepSeek V4 Pro (off-peak).
- **Why:** I want Claude only on the most important step, and Claude picked synthesis: it decides the scientific quality of the whole report. Claude Sonnet 5.5 leads Gemini 4 Argon on Vals' science index (59.1% vs 55.4%) and on general reasoning indexes. Sonnet 5.5 costs the same as Sonnet 5 with a cheaper cache.
- **Rejected:** Claude on all cloud steps (more expensive, and Claude would review Claude)
- **Date:** 2026-11-25

### D-013 — Reviewer: Gemini 4 Argon
- **Decision:** scientific review → Gemini 4 Argon. It writes an acceptance test for every issue it raises.
- **Why:** must be a different model family from the synthesiser. Argon has the lowest hallucination rate among leading models on AA-Omniscience (15%) and led GPQA Diamond (96.5%, Nov 2026); catching unsupported claims is the reviewer's job.
- **Rejected:** GPT-6.2 Sol (earlier plan, dropped once Gemini's quality was checked); Claude (same family as the synthesiser)
- **Note:** Argon's price doubles on 2026-12-01 to $4 / $20 per million tokens; review is now the largest cloud cost.
- **Date:** 2026-11-25

### D-014 — Re-check: Gemini 3.8 Flash against acceptance tests, with escalation
- **Decision:** re-check → Gemini 3.8 Flash, answering pass/fail per acceptance test only. Unsure → escalate that issue to Argon. Max two revision rounds; open issues go to Argon or are flagged in the report. Software diff check catches new uncited claims.
- **Why:** cheaper wins when quality holds. Same family as the reviewer, so it judges by the same standards; closed pass/fail questions are where smaller models are reliable. Worst case (one escalation every report) is still cheaper than Argon re-checking everything.
- **Rejected:** GPT-6.2 Sol (same price as Sonnet, different judging standards); Argon re-check (≈ $0.03 more per report); DeepSeek V4 Pro (cheapest, but different family)
- **Date:** 2026-11-25

### D-015 — Cost levers: lean token budget + batch
- **Decision:** compact ledger for synthesis; reviewer gets only the cited entries plus a one-line index of the whole ledger; one gap-check round by default; batch APIs where available.
- **Why:** I asked to get below $0.50 per report; most of the cost was input tokens that weren't needed. Optimized setup: ≈ $0.27 per report, $0.14 with batch (see `cost_model.md`).
- **Rejected:** cutting synthesis output length or skipping review (they're where the quality comes from)
- **Date:** 2026-11-25

### D-016 — Optimized setup is the default until the benchmark says otherwise
- **Decision:** daily runs use the optimized setup (DeepSeek scoping/gap, Claude synthesis, Argon review, Flash re-check). The benchmark (`benchmark.md`) decides whether to move to premium, budget or a local-heavier mix.
- **Why:** best quality-per-cost guess before measurements exist.
- **Rejected:** not recorded
- **Date:** 2026-11-25

### D-025 — Batch only for synthesis (replaces the batch part of D-015)
- **Decision:** use the batch API for synthesis & outline only. Review, re-check, escalations, scoping and gap check run at the standard rate.
- **Why:** batch jobs can take up to 24 hours each. The review loop (review → revision → re-check → escalation) is sequential, so batching it would stretch a daily report over several days. Synthesis is a single call with nothing waiting on it in parallel. Optimized: ≈ $0.21 per report, not $0.14.
- **Rejected:** batch on every cloud step (too slow for daily reports); no batch at all (synthesis can wait)
- **Date:** 2026-11-25

### D-026 — Thinking tokens count as output; cap them; cost is a range until logged
- **Decision:** treat the output budgets in `benchmark.md` as visible output only. Thinking tokens are billed as output by Sonnet 5.5, Argon and DeepSeek V4 Pro, so cost per report is a range: optimized ≈ $0.27 (no thinking) to ≈ $0.54 (thinking triples output). Set an explicit thinking budget or effort level per cloud step where the API allows it, and log thinking tokens separately.
- **Why:** an estimate that ignores thinking tokens understates the largest cost items (synthesis and review output). The upper end is above the $0.50 target from D-015, so the cap matters; review is the first step to cap if logged costs run high.
- **Rejected:** assuming visible output only; turning thinking off on synthesis or review (that's where the quality comes from)
- **Date:** 2026-11-25

### D-028 — Multi-domain goal; science is the first and only profile for now
- **Decision:** the long-term scope is reviews in several domains: computational chemistry and chemical engineering first, later finance, CS, maths and business. Only the science profile is built until the minimum version (D-007) and the ledger accuracy test (D-023) pass. The repo description says this ("starting with … later …") so it never claims more than exists.
- **Why:** I want the agent and benchmark to be useful beyond chemistry; building one profile well first keeps the scope small, and chemistry is where I can grade quality as the domain expert (D-020).
- **Rejected:** claiming all domains in the description now (the repo would promise more than it has); chemistry-only forever
- **Date:** 2026-11-25

### D-031 — Citation expansion and ranking rules (first version)
- **Decision:** after search, expand one hop. Backward: fetch references cited by at least 2 search results (co-cited). Forward: for the 5 most-cited search results, fetch works citing them from the last 5 years, most-cited first, 50 each. Rank every candidate with a transparent weighted score saved per component: links to other candidates (graph position), citations per year (log), recency, and keyword overlap with the topic and queries. Keep the top 300. Each candidate records how it was found (`via`: search query, reference of, or citer of).
- **Why:** the first OpenAlex run showed landmark papers missing from search but repeated across the results' reference lists (co-citation finds them), and forward citations of classics find recent work. Saved score components make the ranking checkable; keyword overlap is a cheap relevance filter until screening (step 3).
- **Rejected:** expanding from every result (too many off-topic citers of classic papers); embedding relevance now (later, if keyword overlap proves weak); two hops (noise grows fast)
- **Date:** 2026-11-25

### D-032 — Abstract fallback: Semantic Scholar, then Crossref; record the source
- **Decision:** after ranking, fill missing abstracts for kept candidates: Semantic Scholar paper batch lookup by DOI (abstract, else its TLDR), then Crossref for what is still missing. Each candidate records `abstract_source` (openalex / semantic_scholar / s2_tldr / crossref / none). Candidates with no abstract stay in and are screened on title, biased to keep (step 3).
- **Why:** about 40% of the first OpenAlex results had no abstract, mostly from one publisher, and screening reads abstracts. A TLDR is a machine summary, so it is labelled separately and never used as evidence, only for screening.
- **Rejected:** dropping candidates without abstracts (would drop landmark papers); fetching full texts just for screening (expensive; full texts come at step 5)
- **Date:** 2026-11-25

### D-033 — Local-only until cloud keys are bought (temporarily replaces D-016)
- **Decision:** until I buy API keys, every LLM step (including scoping, gap check, synthesis, review and re-check) runs on Qwen in LM Studio, and the CLI default setup is `local`. The model layer builds the LM Studio client first; cloud clients (Anthropic, DeepSeek, Gemini) are built near the end, before the full benchmark. D-016 (optimized as default) comes back once keys exist.
- **Why:** no paid keys yet; the whole pipeline can be built and tested end to end for free. The local setup is one of the four benchmark setups (D-017) anyway, so nothing built now is throwaway.
- **Rejected:** buying keys now (not needed until cloud steps exist); stubbing cloud calls with fake outputs (tests nothing real)
- **Note:** expect weaker synthesis and review from a 9B model; judge them only after cloud setups exist. The ledger gate (D-023) is unaffected, since extraction was always local.
- **Date:** 2026-11-25

### D-035 — Screening: one local Qwen call per paper, strict JSON, keep if unsure
- **Decision:** `research-agent screen <run folder>` sends each candidate (title, year, venue, abstract with its source) to Qwen in LM Studio, one paper per call, temperature 0, JSON output: decision (include / exclude / unsure), reason (max 25 words). Include and unsure both go forward. Papers without an abstract can only be excluded when the title is clearly off-topic. Decisions are cached per paper so a stopped run resumes. Every excluded paper is written to `screening_excluded.csv` for me to skim.
- **Why:** one paper per call keeps a 9B model reliable and each decision traceable; keep-if-unsure protects recall, since a wrongly excluded paper never comes back while a wrongly kept one costs only reading time. Skimming the excluded list is the cheap check on false excludes until the discovery-recall test (step 4).
- **Rejected:** batching many papers per call (cross-talk between papers, harder to parse); excluding papers that have no abstract; a cloud model for screening (D-011, D-033)
- **Note:** the stopping rule (stop when a new round adds few relevant papers) waits until the gap check exists, since there is only one discovery round so far.
- **Date:** 2026-11-25

### D-037 — Rank by in-set citations; protect foundational papers (replaces the graph score in D-031)
- **Decision:** the graph score counts only how many candidates in the pool cite a paper (in-degree), log-scaled, instead of links in either direction. A paper cited by at least 3 search hits is marked foundational: it bypasses the top-300 cut and screening keeps it without a model call (decision include, reason "foundational: cited by N search hits"). Other weights unchanged.
- **Why:** the first recall test showed the cut removing classic method papers (Kissinger 1957, Coats–Redfern 1964, Ozawa 1966) and screening excluding Friedman's 1964 method paper, because their titles don't mention the topic. Counting out-links rewarded reviews with long reference lists; being cited by many on-topic papers is the real signal that a paper matters to the field. Search hits are topical by construction, so their citations are a safe test.
- **Rejected:** only raising the cap (keeps the wrong signal and adds screening work); only lowering the keyword weight (lets off-topic papers in); asking Qwen to recognise classic methods (a 9B model can't be relied on for that)
- **Date:** 2026-11-25

### D-040 — Foundational threshold scales with the number of search hits (replaces "at least 3" in D-037)
- **Decision:** a paper is foundational when at least max(3, ceil(0.06 × number of search hits)) search hits cite it; that is 8 for 124 hits. Foundational papers still bypass the cut and screening.
- **Why:** with a fixed threshold of 3 and five queries (124 hits), 198 papers became foundational and 428 of 498 kept candidates skipped screening, so screening stopped narrowing anything (485 kept). The classic method papers (Kissinger, Coats–Redfern, Ozawa, Flynn–Wall, Friedman) are cited by 9–19 search hits, so a threshold of 8 keeps them all. The threshold must grow with the number of hits, since more queries mean more citations to everything.
- **Rejected:** a fixed top-50 foundational list (ignores how strong the signal is); screening foundational papers anyway (Qwen excluded Friedman 1964 before)
- **Note:** tuned on one topic; the second-topic recall test (plan step 5) checks it.
- **Date:** 2026-11-25

### D-038 — Local query generation: research questions, then branch queries
- **Decision:** `research-agent queries "<topic>"` asks Qwen (temperature 0, strict JSON) for 3–5 research questions and 5–8 search queries of 3–8 words, each covering a different branch of the topic (methods, models, materials or systems, applications, foundational methods). Code enforces the rules: the topic itself is always a query, near-duplicate queries are dropped, word limits are checked. `discover` uses them automatically when no `--query` is given. The questions are saved in run.json and added to the screening criteria.
- **Why:** the recall test showed queries matter most: five hand-written branch queries raised recall 2.7× over the topic alone. Hermes gets only a topic, so query generation must be automatic. Research questions first give the queries a structure and later feed screening and the gap check. This is the local stand-in for the scoping step (D-033).
- **Rejected:** keeping hand-written queries (Hermes can't use them); one long query (one view of the topic); letting Qwen decide how many queries (unbounded)
- **Date:** 2026-11-25

### D-039 — Hermes integration early, growing with each step (moves the Hermes skill up from the end of the plan)
- **Decision:** once automatic queries pass the second-topic recall test, build a thin `research-agent run "<topic>"` on the plain state machine (queries → discover → screen, saved state, resumable) and the Hermes skill that calls it. Each later step (fetch, parse, extraction, ledger) is added to `run` as it's built.
- **Why:** Hermes is the daily interface (D-004). Wiring it early surfaces integration problems (paths, long runs, GPU sharing, output format) while they're cheap to fix, and every new step is usable from Hermes as soon as it exists.
- **Rejected:** wiring Hermes only at the end (integration surprises after everything is built)
- **Date:** 2026-11-25

### D-041 — Anchor every generated query to the topic; fixed branches (amends D-038)
- **Decision:** Qwen also returns an anchor: the 1–3 word system the topic is about (e.g. "biomass pyrolysis"). Code appends the anchor to any query that shares no word with it. Qwen writes 7 queries, one per fixed, topic-independent branch: analysis or measurement methods, model types, parameter estimation, components or sub-systems, data-driven methods, applications or scale-up, foundational methods of the field.
- **Why:** the first automatic run reached 8.1% kept recall against 11.8% for hand-written queries. Three of its five queries had no topic word ("distributed activation energy method", "thermogravimetric analysis data fitting", "lumped kinetic scheme optimization"), so they searched the whole field (coal, polymers), and one drifted to catalysis. Anchoring and fixed branches are topic-independent, so they don't fit the system to this one topic.
- **Rejected:** topic-specific query templates (overfits); accepting the gap (Hermes would get weaker discovery than a hand-run); a cloud model for queries now (D-033; cloud scoping returns at plan step 14)
- **Date:** 2026-11-25

### D-042 — Query terms from the literature itself: keyword feedback round (replaces the fixed branches of D-041; keeps its anchor rule)
- **Decision:** Qwen writes 5 free-form queries as in D-038, with the D-041 anchor rule. After those searches, the most frequent OpenAlex keywords across the search hits (weighted by keyword score, excluding words already in the queries) become up to 3 extra anchored queries, searched before expansion. Query strategies are compared on pool recall, since a bigger pool lowers recall after the fixed 300 cut.
- **Why:** fixed branches made Qwen echo the branch names ("analysis measurement methods characterize biomass pyrolysis") instead of naming techniques, and kept recall fell to 5.4%. A 9B model doesn't reliably know a field's technique names; the papers found in the first round do. Using their keywords (pseudo-relevance feedback, a standard search technique) needs no topic-specific rules.
- **Rejected:** few-shot examples of technique names (topic-specific); more queries from Qwen (more generic queries, bigger pool, harsher cut); waiting for cloud scoping (plan step 14) with weak discovery until then
- **Date:** 2026-11-25

### D-043 — Roles are fixed prompt templates; LLM-written content only in set slots; no Hermes bot chat (extends D-009)
- **Decision:** each agent role (Research, Analyst, Writer, Editor) is code with its own fixed prompt template(s), its own model and its own tools, and passes JSON or files to the next role, never chat. Code makes every control decision (stop rules, loop caps, which sections to re-check, retries); LLMs only make judgments inside a step (keep/drop, gaps, approve/revise). Only two steps write content that steers later steps, and only into fixed template slots: **scoping** (research questions, search terms, include/exclude rules, feeding screening, gap check and review) and **gap check** (the next round's search briefs). The pipeline is not rebuilt as Hermes Bot Mode bots (one Hermes profile per role, handing off with @mentions in a group chat), even though Hermes Desktop now offers that.
- **Why:** the topic changes every run ("leaching" vs "predictive leaching"), so scoping must adapt, but fixed templates stop drift between runs, keep every failure traceable to one step, stop text from a paper being treated as an instruction, and can be tuned and benchmarked one at a time. A 9B model coordinating over chat won't reliably follow "stop when few new papers" or "re-check only the changed sections", and full-paper reading would overflow a chatting bot's context; small fresh contexts per call keep it within 64K. It remains an agentic workflow: LLM judgments choose the path, code sets the limits.
- **Rejected:** Hermes Bot Mode bots @mentioning each other; LLMs writing full prompts for other roles (the fully autonomous multi-agent style: many times the tokens and needs a frontier model delegating)
- **Note:** autonomy can grow later where a benchmark shows it helps, first inside one step (e.g. query expansion as a bounded agent under the controller).
- **Date:** 2026-11-27

### D-044 — I approve the scope before a run searches (interactive runs)
- **Decision:** after scoping writes the research questions, search terms and include/exclude rules, the run pauses and shows them to me; nothing is searched until I approve or edit them.
- **Why:** ambiguous requests ("tell me about the Gini": economics or reactivity descriptors?) would otherwise waste a whole run on the wrong topic, and every later step is built on the scope. The checkpoint is cheap.
- **Rejected:** fully automatic scoping with no check
- **Note:** how scheduled runs handle this (pre-approved scope or no pause) is not decided yet.
- **Date:** 2026-11-27

### D-050 — Scope approval is a desktop pop-up only a person can click (extends D-044)
- **Decision:** `run --resume <folder> --approve` opens a Windows dialog showing the topic, anchor, questions and queries; the run continues only if I click OK. Cancel, a missing desktop session or any error counts as not approved (exit code 3). No flag, environment variable or setting skips it; `--yes` is removed until scheduled runs are designed. A scope edited after approval must be approved again. The approval is recorded in the run's state by code.
- **Why:** in live tests Hermes on Qwen 9B approved the scope itself twice, ignoring the skill's rules, and a Hermes config rule meant to block `--approve` didn't stop it. A model can type commands but can't click a desktop dialog, so the checkpoint holds whatever the agent does.
- **Rejected:** a rule in the skill (ignored); Hermes `approvals.deny` (didn't block it); me running the approval command by hand (works, but takes me out of the chat)
- **Date:** 2026-11-30

### D-051 — arXiv as a second search source, with preprint-aware de-duplication (amends D-030)
- **Decision:** every query also searches arXiv. arXiv hits are mapped to OpenAlex (by arXiv DOI or journal DOI) to get citation data; unmatched recent preprints get up to 15 reserved slots beyond the cap. De-duplication matches by DOI, OpenAlex id, arXiv id, then normalised title + first author + year within 2, keeping the published version and recording the others. Other preprint servers (ChemRxiv, engrXiv, …) get their own search only where counts of their DOIs in our pools show OpenAlex misses them.
- **Why:** I've had coverage problems with OpenAlex; in the first smoke test 7 of 20 arXiv hits had no OpenAlex match. Preprints and journal versions carry different DOIs, so DOI matching alone would count them twice. Measuring before adding each server avoids building searches nobody needs.
- **Rejected:** OpenAlex only; adding every preprint server at once
- **Date:** 2026-11-30

### D-052 — The bounded search agent is the first autonomous stage, built after cloud keys (extends the note in D-043)
- **Decision:** search becomes an agent only inside a budget: it returns a JSON plan of search actions; code checks every tool exists, the arguments are valid, the order makes sense and the plan fits the budget (maximum searches, papers, tokens) before running it. The agent decides what to search next and when it's done; code decides whether it's allowed. Built after cloud keys (plan step 15) and benchmarked as arm B against the fixed search (D-046).
- **Why:** search is the one open-ended stage, so it's where autonomy can pay off. A 9B model is unlikely to plan searches well, so building it before stronger models are available would mostly measure the model.
- **Rejected:** a fully autonomous research agent end to end (see `why_agentic_workflow.md`); building it on Qwen first
- **Date:** 2026-11-30

### D-054 — Screen up to 1000 candidates; a second cut comes before full texts (replaces the top-300 cap in D-031)
- **Decision:** discovery keeps the top 1000 ranked candidates (plus foundational papers and new-preprint slots) for screening. A second, stricter cut after screening decides which papers are read in full; it is designed together with full-text fetching and the gap check.
- **Why:** on the MOF topic, ranking cut 48–58% of the reference reviews' papers at cap 300. Raising the cap to 1000 roughly doubled candidate recall (18% → 39%, 22% → 46%). Screening is local, so the cost is GPU minutes (about 13 instead of 4), not money. Full-text reading can't scale to 1000 papers, hence the second cut.
- **Rejected:** cap 500 (recovers only 8–9 points); keeping 300 and relying on better ranking alone (ranking is being improved separately and measured)
- **Date:** 2026-11-30

### D-055 — No separate ChemRxiv or other preprint-server search for now (applies D-051)
- **Decision:** don't add dedicated searches for ChemRxiv, SSRN, Research Square, HAL or other repositories. Re-check with the `preprints` command on new topics.
- **Why:** on the MOF topic, OpenAlex alone returned 111 ChemRxiv papers and hundreds from other repositories, so it already covers them. arXiv added only 3–4 references to the pool there, so its value is re-checked on an arXiv-heavy topic before any further sources are added.
- **Rejected:** adding every preprint server now
- **Date:** 2026-11-30

### D-056 — Keep the current ranking weights; embeddings stay a candidate (relates to D-031, D-037, D-054)
- **Decision:** keep the default ranking weights. Weight combinations tuned on the MOF and biomass pools are not adopted. An embedding-similarity component remains a candidate; on the held-out MLIP pool: the cache was missing 1,874 of 1,994 vectors needed to measure embedding recall. Adopt it only if it helps on held-out topics without hurting others.
- **Why:** the best tuned weights raised MOF recall@1000 from 43% to 48% but cut biomass from 17% to 15% (overfitting to the tuning topics). Embeddings added about 1.5 points on MOF and held biomass level. With cap 1000, ranking is no longer the largest loss on MLIPs (8.6%); papers never found by search are (26.5%).
- **Rejected:** adopting the best grid weights; changing weights by impression
- **Note (2026-12-01):** grid weights 0.5/0/2/0.5 checked on 4 reference reviews: +5 points (MOF), +5.6 (MLIP reference 1), −2.2 (MLIP Chem Rev), −2 (biomass). Mixed, so the decision stands. Embeddings ≈ neutral.
- **Date:** 2026-11-30

### D-061 — Full texts: open-access fetch into a DOI-keyed library, drop folder for the rest
- **Decision:** `research-agent fetch <run>` downloads open-access PDFs for the run's top screened-in papers (include + unsure, foundational first; `--limit 40` is provisional until the second cut of D-054 is designed) into `data/library/<key>/` (key = DOI, else arXiv id, else OpenAlex id), shared across runs and never downloaded twice. It tries every open-access copy OpenAlex lists (repositories before publisher sites, then arXiv), accepts only real PDFs, and is polite (one request at a time per host, delays, retries on 429/5xx). Papers it can't get are listed in `fetch_missing.csv` with a filename; I save them into `data/library/_drop/` and rerun.
- **Why:** D-008: I have legal access to paywalled papers, so the pipeline fetches what's free and asks me for the rest instead of designing around paywalls. On the first 40-paper run, 16/40 were open access according to OpenAlex and 10 downloaded; the fallback across OA locations recovered 2 papers blocked by publishers.
- **Rejected:** only the first OA URL (missed blocked copies); scraping publisher sites or other paywall workarounds
- **Date:** 2026-12-08

### D-062 — Parse each paper once; per-block provenance index
- **Decision:** `research-agent parse <run>` runs MinerU once per library paper and keeps the outputs (markdown, middle JSON, structured content, parse.json with versions, input sha256 and timing) in `data/library/<key>/mineru/`, reused across runs and re-parsed only with `--force`. Each paper also gets `provenance.jsonl`: one row per block with page, bounding box (normalised to the page, plus page size in PDF points), section path, block type and character offsets into the markdown. A paper counts as parsed only once provenance exists. `research-agent provenance <run>` backfills it without the GPU.
- **Why:** the evidence ledger and later RAG must point back to the exact spot in the PDF, and MinerU's JSON already holds that, so building the index costs about 0.02 s per paper. Parsing once means every quote check sees the same text even though MinerU varies slightly between runs. On the first 10 papers, 95–100% of body blocks matched the markdown exactly (headers, footers and page numbers are left out of the markdown by design).
- **Rejected:** re-parsing on every run; changing MinerU to add provenance (not needed)
- **Date:** 2026-12-08

### D-064 — No separate PDF text-layer library; optional full-text triage dropped for now
- **Decision:** no PyMuPDF or other text-layer library in Step 8. MinerU's markdown is the text every LLM step reads, and the provenance index (D-062) locates quotes. The optional Qwen triage on introduction + conclusion (old 8c) is dropped for now. Revisit a text layer only if quote checks against MinerU text prove unreliable at the evidence-ledger step; if needed then, use pypdfium2 (Apache/BSD), measured once on the parser-benchmark pages.
- **Why:** a text layer would only duplicate what MinerU plus provenance already give. PyMuPDF is AGPL, which would bind this public CV repo. Parsing is cheap (about 3 s/page, roughly 25 GPU-minutes for 40 papers), so a triage filter saves little and can only lose papers, and testing it would need a labelled set.
- **Rejected:** PyMuPDF (AGPL); PyMuPDF inside the MinerU venv (a heavy environment for a millisecond task); Poppler/pdftotext (GPL); Qwen full-text triage
- **Date:** 2026-12-08
