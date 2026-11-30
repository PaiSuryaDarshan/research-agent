# Why I Went Away from Agentic AI and Moved Towards an Agentic Workflow

*research-agent · November 2026 · related decisions: D-017, D-023, D-024, D-033, D-036, D-043 to D-053*

## Summary

I started this project wanting a fully agentic system: give it a topic, and agents would plan the research, pick their own tools, brief each other and decide when the review was finished. What I've built instead is an **agentic workflow with agentic steps inside it**. Code defines the stages, the routing, the limits and the approval points. Models make the judgements within each stage. Autonomy is added only where a task is truly open-ended and only within a budget the code enforces.

I didn't make this choice out of caution or because of one bad model. I made it because of what this project produces: a scientific review where every claim has to be traceable, reproducible and checkable. That requirement shapes everything else.

## Two things that get called "agentic"

**Agentic AI** means autonomous systems that plan, choose tools and change their steps as they go to reach a goal. The model decides what happens next, based on context and feedback.

**An agentic workflow** is a structured process that coordinates models, tools and guardrails. It can include fixed steps, conditional routing, human review and, where it makes sense, autonomous sub-agents inside defined stages.

The two terms often get used as if they were the same thing, and that confusion was behind my original plan. I wanted something "agentic", and I assumed that meant letting the model run everything.

**A note on terms:** the vocabulary isn't settled. Some writers (for example Google Cloud and MindStudio) use "agentic workflow" to mean a process driven *by* autonomous agents. Here I use it the other way: a structured process that contains model judgements and, sometimes, bounded agents. The distinction that matters is who controls the next step, whatever it's called.

## Autonomy is a set of decisions you hand over

The most useful way I've found to think about autonomy is as **the set of decisions I delegate to the model**. A workflow can have many steps and still give the model very few decisions:

| Degree | What I specify | What the model decides |
|---|---|---|
| Lower | The sequence of steps and where tools are called | What text or search terms to generate |
| Intermediate | The available tools and parts of the sequence | Which tool to use, with what arguments, and whether it needs more information |
| Higher | The goal and the capabilities available | Which steps to take, in what order, when to change the plan |

So the design question for each stage isn't "agent or not". It's **which decisions does this stage really need to make at runtime?** If the right sequence is known in advance, fix it in code and delegate only the judgements inside it. Hand over the sequence itself only when the right next step depends on what the system finds.

## How they differ

### Who controls the next step

In agentic AI, the model decides which action or tool comes next. In an agentic workflow, the next step comes from orchestrated stages, explicit routing, or decision and approval points held outside the model.

For this project, that question matters most. Whoever controls the next step controls what the review is built on.

### Predictability vs adaptability

As of October 2026, agentic AI is strongest on open-ended tasks where the steps can't be mapped out in advance. Two everyday examples where full autonomy works well:

- **A "deep research" mode in a chat assistant.** Ask it to compare three laptops or plan a weekend away, and it plans its own searches, reads what comes back, changes direction and decides when it has enough. Nobody approves each step, and nobody needs to.
- **A coding agent in a throwaway sandbox.** Tell it "make this failing test pass" and leave it alone. It reads the code, edits, runs the tests, reads the errors and tries again until the test is green.

Both work for the same reasons: a person reads the result before relying on it, a wrong turn costs little, and nobody needs to reproduce the exact path afterwards. In the sandbox, the test even defines success for the agent.

The price is that the outputs, the path and the cost are less predictable. Agentic workflows trade some of that adaptability for governance, auditability and reliability, which is what repeatable, high-stakes processes need. This research agent is one of those.

My own tooling shows the middle ground. Codex, which writes this project's code, is an autonomous agent: it plans, edits files, runs tests and fixes its own mistakes. But I run it inside a workflow: every prompt is approved before it runs (through BAP), tests must pass before anything is committed, files are staged one by one and checked for secrets, and force-pushing is forbidden. That's the hybrid pattern: an agent where it's useful, guardrails where mistakes would matter.

### Scope

Agentic AI is a broad way of building systems, with one agent or many. An agentic workflow is a specific execution pipeline. It can contain deterministic code, routing, human gates and autonomous sub-agents side by side. So the choice isn't really agent versus workflow. It's about which parts of the work get autonomy and which parts get structure.

## When each one fits

- **Agentic workflow:** processes where oversight, logging and predictable boundaries matter, the kind of compliance-heavy pipeline where every output has to be justified afterwards.
- **Agentic AI:** open-ended problems where the path depends on what the system finds along the way, such as exploratory research or debugging across many files.
- **Hybrid:** in production, wrap an autonomous agent inside a structured workflow, with clear inputs, approval gates and fallback rules.

When I put my project against these descriptions, it fit the first and the third, not the second. A literature review with traceable citations is a compliance-heavy process: every sentence has to be justified by a quote, a DOI and a page. Only one part of it, the search for literature, is truly open-ended. That's what settled the design.

## The design at a glance

```mermaid
flowchart LR
    T([Topic]) --> S[Scoping:<br/>questions + queries]
    S --> A{{Human approval<br/>pop-up}}
    A --> D[Search: OpenAlex + arXiv<br/>+ citation expansion]
    D --> R[Dedup + ranking]
    R --> SC[Screening<br/>per paper]
    SC --> G[Gap check]
    G -. more searching, capped .-> D
    G --> F[Fetch + parse<br/>full texts]
    F --> E[Extraction<br/>per paper]
    E --> L[(Evidence ledger<br/>+ checks)]
    L -. failed check, one retry .-> E
    L --> SY[Synthesis<br/>+ outline]
    SY --> W[Draft]
    W --> C[Citation + quote<br/>checks]
    C --> RV[Review]
    RV -. revise, capped rounds .-> W
    RV --> OUT([Review])

    classDef code fill:#F0E442,stroke:#555,color:#000
    classDef model fill:#D55E00,stroke:#555,color:#fff
    classDef human fill:#009E73,stroke:#555,color:#fff
    classDef agent fill:#56B4E9,stroke:#CC79A7,stroke-width:3px,color:#000
    class R,F,L,C code
    class S,SC,G,E,SY,W,RV model
    class A human
    class D agent
```

*Yellow: code. Orange: model judgement inside a fixed stage. Green: human gate. Blue: the planned bounded agent (today, search is still fixed code). Dashed arrows are the only loops, and code caps every one of them.*

The pattern is a **linear pipeline with defined routes back**: work moves forward in a fixed order, and the few places it can loop (more searching, a failed extraction check, another revision) are explicit and capped. I chose this over a manager agent delegating to specialists, or agents messaging each other freely, because every handoff here has a known input and output, and a linear path is the easiest to trace when something goes wrong.

### Who controls each stage

| Stage | Who decides | What code enforces |
|---|---|---|
| Scoping (questions, queries) | Model judgement | Fixed template, query limits, loud fallback if generation fails |
| Scope approval | **Human** (desktop pop-up) | No flag or setting can skip it; a scope edited after approval needs approving again |
| Scope edits | Human request, applied by a `scope` command | Validation, duplicate removal, atomic writes, an edit log |
| Search + citation expansion | Code today; a bounded agent planned | Sources (OpenAlex, arXiv), per-query caps, rate limits |
| De-duplication + ranking | Code | DOI, OpenAlex ID, arXiv ID, title + first author |
| Screening | Model judgement, one paper per call | Strict JSON; keep the paper if unsure; cached decisions |
| Gap check (planned) | Model judges what's missing | Code decides whether another round runs, with a cap |
| Fetch + parse | Code (MinerU) | Page and section ids on every block |
| Extraction | Model judgement, one paper per call | Verbatim quote and number checks; one retry with the exact failure; then flagged |
| Synthesis + outline | Model judgement | Only ledger entries can be cited |
| Citation + quote checks | Code | Every quote must appear in its source; every DOI must resolve |
| Review + revision | Model judgement | Acceptance tests per issue; capped rounds; only changed sections re-checked |
| Model choice per stage | Me, through a `models` command | Valid stage and model names; every change logged |
| Front end (Hermes) | Agent picks a command | Every action goes through a validated CLI command |

## Why the workflow is the right design here

### 1. The product is verifiability

Every claim in the final review traces to an entry in an evidence ledger: a claim, a verbatim quote, a DOI, a page and the conditions. That only works if the path from topic to sentence is known and saved. In a workflow, a bad sentence traces back to one step, one input and one output in the run folder. When an agent improvises its route, the trail leads into a chat history, and nothing can be checked.

### 2. Reliability compounds

An autonomous run is a chain of decisions the model makes for itself: what to search, which tool to use, whether a result is good enough, what to do next. Each one is a chance to go wrong. If every decision is right with probability $p$, and a run needs $n$ of them, the chance of a completely clean run is roughly:

$$
P(\text{clean run}) \approx p^{\,n}
$$

The exponent is what hurts. Very good decision-making still loses to a long chain:

| Decisions per run ($n$) | $p = 0.95$ | $p = 0.99$ |
|---|---|---|
| 5 | 77% | 95% |
| 20 | 36% | 82% |
| 50 | 8% | 61% |

This is a simplification. It treats decisions as independent, but in practice errors cluster: one wrong turn often causes the next few. A good agent can also notice a mistake and recover. So real numbers differ, but the direction doesn't. More decisions left to the model means more chances to derail, and a stronger model raises $p$ without changing the exponent.

A workflow attacks the exponent instead. The decisions about order, limits, retries and stopping are made by code, which gets them right every time. What's left for the model is a few narrow judgements, and code checks each one, so an error is caught where it happens instead of carried forward.

### 3. Comparisons need a fixed path

I benchmark different model setups (local, budget, optimized, premium) on the same topics. Differences between setups only mean something if the same steps run on the same inputs. If an agent picks a different route on each run, I'd be measuring the route, not the models.

### 4. Cost has to be bounded in advance

A loop that decides for itself whether to re-read, re-search or call another model has no upper limit on cost. A workflow caps token use per run and makes it predictable. That's what makes a daily review affordable. It also keeps every model call small and fresh, instead of letting a context grow without limit, which matters on a 16 GB GPU.

### 5. Papers can't give orders

The pipeline reads untrusted text: thousands of abstracts and full papers. When model output can only fill data slots and code decides what happens next, text inside a paper can't turn into an instruction that changes the run. An agent that decides its next action from what it just read has no such protection.

### 6. Checkpoints must be enforced, not requested

The scope approval exists because a wrong scope wastes a whole run and everything built on it. A rule in a prompt is a request, and an autonomous model will sooner or later skip a request. A checkpoint only exists if code enforces it. In this project, approval is a desktop pop-up that only a person can click.

## What makes this workflow get better over time

Choosing a workflow is half the story. The other half is that a fixed structure makes the system **measurable**, and measurement is what lets it improve without guesswork. These are the practices built into the plan, and why each one makes the workflow better.

### Measure before building more

Once the first end-to-end version ran, the next step wasn't another feature. It was a small evaluation: about 100 papers from real runs that I label include/exclude myself. Every screening setup (model, quantisation, reasoning effort) is scored on the same set for precision and recall, with recall weighted higher because a wrongly excluded paper never comes back. That turns "which model should screen?" from an opinion into a number, and the same set is reused every time a prompt or model changes.

### Three levels of evaluation

- **End to end:** did the finished review find what an expert review cites, and is every citation accurate?
- **Component:** did one stage do its job? (Screening against my labels; extraction against the ledger accuracy test.)
- **Trace:** where did a specific run go wrong? Every stage records its inputs, outputs, timing and tokens in the run folder.

Component evaluations are cheaper and clearer than rerunning everything: a change to screening can be tested without paying for, or being confused by, everything downstream.

### Find where things are lost, then fix that stage

When a review misses an important paper, the cause could be anywhere: no query found it, ranking cut it, or screening dropped it. The recall report attributes every missed reference to the stage that lost it, summed across benchmark topics. That tells me which stage to fix first. Rewriting the final prompt for a week is wasted effort if search never found the source.

### Reflection with outside feedback, not self-critique

Asking a model to "review its own work" helps a little. Giving it a concrete failure helps far more. The workflow uses **draft → check → revise → check again**:
- **Extraction:** code checks that each quote appears word for word in the source and that numbers and units match the parsed table. If a check fails, the model gets the exact failure once and tries again; if it still fails, the record is flagged, not trusted.
- **Review:** the reviewer writes an acceptance test for every issue it raises, and the revision is judged against that test, not against a general impression.

The check is what makes reflection worth its cost: it gives the model something specific to fix and gives me a way to verify that it did.

### Better tools before bigger models

On a well-defined task, a smaller model with good tools can beat a larger model with average ones. Two consequences in this project:
- **Tools that explain themselves.** Every command's error message says what went wrong and what to do next. When an agent gets a bare error, it improvises; when it gets "Scope not approved. To change it, run `research-agent scope …`", it doesn't need to.
- **Precision before size.** For a fixed GPU budget, a smaller model at higher precision (for example a 9B at Q6/Q8) may beat a larger one heavily compressed. That's tested on the screening set and the ledger accuracy test (D-024), not assumed.

### Swappable parts

Each stage has a defined input and output, so a model, a search source or a parser can be replaced without touching the rest. Model choice per stage lives in configuration, changed through a `models` command, and the benchmark tells me when a stage can move to a cheaper model or needs a stronger one.

### Predictions before results

The comparison between this workflow and an autonomous research agent has its expected outcomes written down before it runs (see `benchmark.md`). Results then count whichever way they go.

## What I saw in practice

I drove the pipeline from Hermes with a small local model (Qwen 3.5 9B). Given freedom over the workflow, it approved the search scope on my behalf, invented its own way around the command-line tool when a command failed, rewrote a run's configuration and corrupted it, picked a different tool than the one it was told to use, and wrote confident "findings" from abstracts, including numbers that contradicted each other and a paper that wasn't in the data. Rewriting its instructions fixed one failure at a time. Even the agent framework's own command guard didn't stop it.

Used as a component instead (one paper at a time, a fixed prompt, strict JSON out, code checking the result), the same model screened over a thousand papers without trouble. When one of those narrow steps did fail, the failure was contained and visible: code fell back to a safe default, and the run files showed exactly where it happened.

Each failure now has a guardrail in code:

| What went wrong | Guardrail |
|---|---|
| The model approved the scope itself | Approval is a desktop pop-up only a person can click; no flag or setting skips it |
| It worked around the CLI with inline Python | Agents may only call the CLI; every command validates its input |
| It rewrote and corrupted the run's scope file | Scope changes only through the `scope` command; the scope is checked before every resume |
| Unhelpful error messages left it guessing | Every error states what went wrong and the command to run next |
| It wrote "findings" from abstracts | Claims may only come from the evidence ledger, after the accuracy check |
| It picked the wrong tool | Overlapping tools removed, so the choice isn't left to the model |
| It described an unapproved scope as approved | Approval is recorded in the run's state by code, never by the agent's account |

A larger model would make fewer of these mistakes, and that's the point of reason 2: fewer, not none. What I saw didn't create the reasons above. It confirmed them.

## What I gave up

- **Flexibility.** A workflow handles the situations I designed for. An agent could, in principle, cope with ones I didn't foresee.
- **Exploration.** A good search agent might follow leads that a fixed query → expand → rank → screen path misses.
- **Design effort.** I write the stages, the limits and the checks myself. That's real work, and it's the part that makes the system dependable.

## Where autonomy lives in this project

This is a hybrid, not an absence of agents:

- **Judgements inside stages:** models choose search queries, judge relevance, and later find gaps and decide what needs revising. Those judgements steer the work.
- **A front-end agent:** Hermes takes a request in plain language and decides which command fits (`run`, `scope`, `status`, later `models`). Every action goes through a command that code validates.
- **Next, a bounded search agent:** the literature search is the one open-ended stage, so it's the natural place for real autonomy. The agent proposes a plan of search actions as structured JSON; code checks that every tool exists, the arguments are valid, the steps are in a sensible order and the plan fits the budget (maximum searches, papers and tokens) before anything runs. The agent decides what to search next and when it's done; code decides whether it's allowed.

## Results so far, and what's to come

No comparative results yet. The plan is to test the claims in this document, not just argue them. Three arms, on the same topics:

| Arm | What it is |
|---|---|
| **A. Workflow, fixed search** | This pipeline as it is today |
| **B. Workflow, bounded search agent** | The same pipeline, with search replaced by an agent working within a budget |
| **C. Fully autonomous baseline** | GPT Researcher, an open-source autonomous research agent, given the same topics |

Rules for a fair comparison:
- **Same models in every arm.** GPT Researcher accepts any OpenAI-compatible endpoint, so it can run on the same local model through LM Studio, and later on the same cloud models. Its documentation says it's mostly tested on GPT models, so a smaller model failing there is itself a result worth reporting.
- **The same reference reviews** decide recall in every arm.
- **Source differences are reported.** GPT Researcher searches the web by default, while this pipeline searches OpenAlex and arXiv. That difference is reported, not hidden.

What gets measured:
- **Recall:** the share of a recent expert review's references each arm finds (D-036), with every miss attributed to the stage that lost it.
- **Citation accuracy:** the share of claims whose quote appears in the cited source and supports the claim, and the count of citations that don't exist.
- **Cost and time:** tokens per run (thinking tokens separately) and wall-clock time.
- **Stability:** the same topic run three times; how much the paper set and the conclusions change.
- **Interventions:** how often a person has to step in to rescue a run.
- **Quality:** blind grading of the final reviews by me, including yes/no checks on 3–5 key points per topic.

Arm A against B answers whether autonomy helps search inside a controlled pipeline. A and B against C answer whether the structure itself earns its keep.

## When an agent gets more control

Autonomy grows one stage at a time, when the evidence supports it:

1. An agent version of a stage passes the same tests as the fixed version, across the benchmark topics, without breaking a rule.
2. The benchmark shows the agent version improves the result (for example, recall in search) at an acceptable cost.
3. Every human checkpoint is still enforced in code, never by the agent's good behaviour.

Until a stage clears that bar, code decides the path and the model decides inside it.

## In one sentence

A scientific review is a process where every output has to be justified, so it belongs in a workflow; the one open-ended part, searching the literature, gets a bounded agent inside it, every stage is measured on its own, and autonomy expands only where the benchmark shows it helps.

## Further reading

- **Codecones, [Agentic workflow vs AI agent](https://codecones.com/blog/agentic-workflow-vs-ai-agent/):** frames the difference as who decides the next consequential step, application code or the model, and covers hybrids where an agent investigates inside a controlled process.
- **Prompt Engineering Guide, [AI workflows vs AI agents](https://www.promptingguide.ai/agents/ai-workflows-vs-ai-agents):** contrasts fixed, code-defined steps with agents that choose their own process and tools.
- **Couchbase, [Agentic workflows vs AI agents](https://www.couchbase.com/blog/agentic-workflows-vs-ai-agents/):** workflows put LLM steps into fixed pipelines for predictable results; agents chart their own route until they reach a goal.
- **Orkes, [Agentic AI explained: agents vs workflows](https://orkes.io/blog/agentic-ai-explained-agents-vs-workflows):** compares the two on governance: agents are less predictable and harder to audit, workflows give checkpoints, visibility and human sign-off.
- **WWT, [Agents vs agentic workflows](https://www.wwt.com/blog/agents-vs-agentic-workflows-choosing-the-right-paradigm-for-ai-systems):** recommends agents for open-ended tasks, workflows for repeatable compliance-heavy processes, and often a hybrid.
- **Dataiku, [AI agents](https://www.dataiku.com/blog/ai-agents):** single agents handle tasks autonomously within a constrained scope; multi-agent systems are teams of specialists, and the line between them depends on how a system is built.
- **Google Cloud, [Agentic workflows](https://cloud.google.com/discover/agentic-workflows):** uses "agentic workflow" for processes in which autonomous agents plan, reason, use tools and adapt, contrasting them with deterministic automation rather than with agents.
- **MindStudio, [AI workflows vs agentic workflows](https://www.mindstudio.ai/blog/ai-workflows-vs-agentic-workflows-key-difference):** also uses "agentic workflow" for systems where the model chooses its own next steps, against AI workflows where the builder fixes every step.
- **GPT Researcher, [LLM configuration](https://docs.gptr.dev/docs/gpt-researcher/llms):** how the baseline in arm C is pointed at local or custom OpenAI-compatible models.
