# research-agent

A science research agent designed to turn a topic into a rigorous review with traceable citations.

- **Research** discovers and screens papers, then extracts evidence for the ledger.
- **Analyst** identifies gaps, synthesizes evidence, and outlines the review.
- **Writer** drafts the review and makes targeted revisions.
- **Editor** verifies citations and quotations and reviews the draft against acceptance criteria.

The CLI takes a topic through scope approval, discovery, screening, full-text fetch, PDF parsing, and evidence extraction.

## Install and run

In PowerShell with Python 3.11 or later, run:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\research-agent.exe --help
.\.venv\Scripts\research-agent.exe run "Solid-state battery interfaces" --setup local
```

The available setups are `premium`, `optimized`, `budget`, and `local`. The default is `local`.

`run` pauses at the desktop pop-up for scope approval and reuses completed steps on
`research-agent run --resume <run-folder>`. After screening, it fetches up to
40 kept papers and parses the PDFs available in the library. Missing PDFs
are listed in `fetch_missing.csv` and don't block completion.

Unload Qwen in LM Studio for parsing. When parsing finishes, load Qwen again
and resume to extract evidence into the ledger. Both steps can take several
resume calls. Check `research-agent status <run-folder>` for extraction progress.
Hermes uses a tracked background call
with a 1,500-second budget and passes `--command-timeout 1500` to the CLI.
The pipeline reserves five minutes plus 625 seconds for in-flight work,
accounting for time already spent in the invocation. Without an
explicit budget, it reads the Hermes terminal timeout or uses a recorded
20-minute budget when the timeout is unavailable.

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
Pass `--max-minutes M` to stop starting new papers after M minutes, finish the
current paper, and return.
Run long batches in a terminal outside the 10-minute BAP job.

By default, parse leaves LM Studio alone and exits with code 4 when the GPU
is busy. Unload the model in LM Studio before retrying. Use
`--manage-lmstudio` on standalone `parse` to opt into saving, unloading, and
restoring the loaded models. If an opted-in parse leaves
`lmstudio_restore.json`, run `research-agent lmstudio-restore <run-folder>`.
The parser stops its owned subprocess tree if a paper times out.

Each successful parse stores `markdown.md`, `middle_json.json`,
`structured_content.json`, and provenance in
`data/library/<key>/mineru/`. The run's `parse.json` tracks progress.
Rerunning reuses complete output across runs unless you pass `--force`.

`provenance.jsonl` maps MinerU blocks to PDF pages, bounding boxes, enclosing
headings, and exact character offsets in the saved Markdown. Unmatched or
whitespace-normalised blocks retain their PDF location but have null offsets.
Relocated figures and captions get offsets only when their Markdown has a
unique, unclaimed literal match.
The per-paper `parse.json` records coverage and build time. Run
`research-agent provenance <run-folder> [--force]` to build indexes for
already parsed PDFs without running MinerU.

## Evidence ledger (v0)

### Extraction

Load Qwen in LM Studio yourself, then run `research-agent extract <run folder>`. Extraction reads MinerU's indexed text in section-sized chunks and checks each claim against its source. It retries failed checks once and keeps unresolved claims flagged. Each paper's records are stored under `data/library/<key>/ledger/`. The run contains `extract.json` for progress and `ledger.jsonl` plus `ledger_manifest.json` for the merged records and their sources.

Rerun the same command to continue from saved chunks. Use `--limit N` to consider the first N parsed papers, `--force` to rebuild the selected papers, `--max-minutes M` to stop starting new chunks after M minutes, or `--dry-run` to list chunk and token estimates without calling LM Studio.

Each JSONL row describes one claim. The draft schema lives in
[ledger/schema.py](src/research_agent/ledger/schema.py).

| Fields | Contents |
| --- | --- |
| `schema_version`, `record_id`, `paper_key`, `doi` | `ledger-v0` and stable claim and paper identifiers |
| `claim`, `claim_type`, `method` | Self-contained claim, category, and brief method |
| `quote`, `quote_location` | Extracted quote and exact or normalised match with Markdown offsets, block IDs, pages, section path, and boxes |
| `numbers`, `conditions` | Values, units, quantities, optional uncertainties, and experimental or computational context |
| `extractor` | Model, quantisation, prompt hash, and extraction time |
| `checks`, `flags`, `status` | Deterministic check results and review status |

Library records live in `data/library/<key>/ledger/<extractor_id>.jsonl`.
Run `research-agent ledger-check <run-folder>` to recheck existing records
and refresh `ledger.jsonl` and its source list, `ledger_manifest.json`.
Use `--extractor-id` to select one extractor's records. For a normalised
match, the offsets identify the verbatim span in the saved Markdown.

### Grading the ledger (D-023)

Run `research-agent ledger-sample <run-folder> --n 50 --seed 1` to sample both ok
and flagged ledger records into `grading/ledger_sample_v1.csv` and a Markdown
companion with the grading guide. Use `--out <new.csv>` to create another sheet.
Grade the CSV against the papers, then run `research-agent eval-ledger <csv>`.
It reports grade percentages, number-error rate, error counts, and the ok and
flagged breakdown, and writes a `.summary.json` file next to the CSV. The
provisional bar is at least 90% correct and at most 2% with a number error.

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
