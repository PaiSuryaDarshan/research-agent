# research-agent

A science research agent designed to turn a topic into a rigorous review with traceable citations.

- **Research** discovers and screens papers, then extracts evidence for the ledger.
- **Analyst** identifies gaps, synthesizes evidence, and outlines the review.
- **Writer** drafts the review and makes targeted revisions.
- **Editor** verifies citations and quotations and reviews the draft against acceptance criteria.

The minimum version is **topic in, evidence ledger out**. The current CLI is a stub.

## Install and run

In PowerShell with Python 3.11 or later, run:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\research-agent.exe --help
.\.venv\Scripts\research-agent.exe run "Solid-state battery interfaces" --setup local
```

The available setups are `premium`, `optimized`, `budget`, and `local`. The default is `local`.

## Fetching full texts

Run `research-agent fetch <run-folder> --limit 40` from the repository root
after screening. Fetch selects included and unsure papers by rank score, with
foundational papers first. The limit is provisional and defaults to 40.

The command reuses PDFs in `data/library/<key>/paper.pdf` across runs.
`meta.json` records the source and checksum. Keys use a filesystem-safe DOI
when available, then an arXiv or OpenAlex ID. For older runs, fetch uses
`OPENALEX_API_KEY` from `.env` or the environment to look up open-access URLs.

Check the run's `fetch_missing.csv` for missing papers and their suggested
filenames. Save PDFs you obtain separately in `data/library/_drop/` with
those filenames, then rerun the same command. See `fetch.json` for download
and drop-folder results.

## Parsing full texts (MinerU)

Build the copied setup as described in [the MinerU reproduction report](mineru_setup/REPRODUCTION.md)
and stop other GPU inference tools. Run
`research-agent parse <run-folder> --dry-run` to see which library PDFs would
be parsed, or `research-agent parse <run-folder> --limit 5` to parse up to five.
Run long batches in a terminal outside the 10-minute BAP job.

Parse saves the loaded LM Studio model settings, unloads the models, and
reloads and verifies them when MinerU exits. LM Studio can stay open. Use
`--no-lmstudio` to keep manual GPU management. If a parse was interrupted
and left `lmstudio_restore.json`, run
`research-agent lmstudio-restore <run-folder>`. If the installed tools
cannot report settings needed for an exact restore, parse leaves the models
loaded and asks you to unload them by hand.

Each successful parse stores `markdown.md`, `middle_json.json`,
`structured_content.json`, and provenance in
`data/library/<key>/mineru/`. The run's `parse.json` tracks progress.
Rerunning reuses complete output across runs unless you pass `--force`.

## Running tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

## Pipeline diagram

![Science research agent whiteboard](docs/science_research_agent_whiteboard.png)

[Open the SVG version of the whiteboard](docs/science_research_agent_whiteboard.svg).

## Project documents

- [Plan](docs/plan.md)
- [Why an agentic workflow, not a fully autonomous agent](docs/why_agentic_workflow.md)
- [Design decisions](design_decisions.md)
- [Engineering decisions](engineering_decisions.md)
- [Benchmark plan](benchmark.md)
- [Inspirations from prior work](inspirations_from_prior_work.md)
- [Cost model](docs/cost_model.md)
