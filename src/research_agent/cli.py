import argparse
import csv
import math
import subprocess
import sys
from collections.abc import Sequence
from os.path import relpath
from pathlib import Path

import httpx
from dotenv import dotenv_values

from .agents.research.discovery import discover, save_run
from .agents.research.fetching import fetch_run
from .agents.research.models import DEFAULT_MAX_CANDIDATES, DEFAULT_SOURCES
from .agents.research.openalex import OpenAlexClient, OpenAlexError, openalex_key
from .agents.research.parsing import GpuBusy, ParseError, backfill_provenance, parse_run, restore_run_models
from .agents.research.queries import FALLBACK_WARNING, QueryPlan, arxiv_phrases, generate, normalize_query
from .agents.research.screening import screen_run
from .benchmark_tools.recall import cap_recall, measure_recall
from .benchmark_tools.preprints import count_preprints
from .benchmark_tools.rank_experiment import CAPS, experiment, load_pool, optional_embeddings
from .benchmark_tools.screening import (
    DEFAULT_LABELS, LabelError, evaluate_screening, evaluate_setup, sample_screening,
    screening_report, setup_labels, setup_summary,
)
from .llm.lmstudio import LMStudioError, local_client
from .ledger.extraction import NoLoadedModel, extract
from .ledger.grading import eval_ledger, ledger_sample
from .ledger.storage import ledger_check
from .llm.lmstudio_lifecycle import ModelLifecycleError, RestoreError
from .hermes_timeout import HERMES_SKILL_TIMEOUT
from .pipeline import Pipeline, PipelineError, ScopeError, StepFailed, _read_json


def _error(message: str | Exception, command: str, *, code: int = 2) -> int:
    cause = message.cause if isinstance(message, StepFailed) else message
    detail = "An HTTP request failed." if isinstance(message, httpx.HTTPError) else str(message)
    if isinstance(cause, LMStudioError):
        detail += " Start the LM Studio server and load the configured model before retrying."
    print(" ".join(detail.split()) or type(message).__name__, file=sys.stderr)
    print(f"Next: {command}", file=sys.stderr)
    return code


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(_error(message, f"{self.prog} --help"))


def _quote(value: str) -> str:
    return '"' + value.replace('"', '\\"') + '"'


def _folder_command(command: str, folder: Path, *, flags: str = "") -> str:
    try:
        relative = Path(relpath(folder)).as_posix()
    except ValueError:  # Windows paths on different drives cannot be made relative.
        return "research-agent status"
    return f"research-agent {command} {_quote(relative)}{flags}"


def _resolve_folder(folder: Path) -> Path:
    supplied = str(folder).replace("\\", "/")
    path = Path(supplied)
    if "/" not in supplied and not path.is_dir():
        path = Path("data/runs") / path
    resolved = path.resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Run folder not found: {supplied!r}. Use forward slashes in folder paths.")
    cwd = Path.cwd()
    return resolved.relative_to(cwd) if resolved.is_relative_to(cwd) else resolved


def _screen(args: argparse.Namespace) -> int:
    if args.limit is not None and args.limit < 1:
        return _error("--limit must be at least 1.", _folder_command("screen", args.folder, flags=" --limit 1"))

    def progress(done: int, total: int, cached: int) -> None:
        if done == 1 or done % 10 == 0 or done == total:
            print(f"Screened {done}/{total} ({cached} cached)", flush=True)

    try:
        with local_client() as client:
            stats = screen_run(
                args.folder, client,
                criteria=args.criteria, limit=args.limit, progress=progress,
            )
    except LMStudioError as error:
        flags = f" --criteria {_quote(args.criteria)}" if args.criteria is not None else ""
        if args.limit is not None:
            flags += f" --limit {args.limit}"
        return _error(error, _folder_command("screen", args.folder, flags=flags))
    except (OSError, ValueError, KeyError, TypeError):
        return _error("Could not read or write the screening run. Check its discovery files.", "research-agent status")
    print("Decisions: " + ", ".join(f"{name}={count}" for name, count in stats["decisions"].items()))
    print(f"Kept: {stats['kept']} | Errors: {stats['errors']} | Cached: {stats['cache_hits']}")
    print(f"Foundational included without screening: {stats['foundational_included']}")
    print(f"Model: {stats['model']} | Tokens in: {stats['tokens_in']} | Tokens out: {stats['tokens_out']} "
          f"| Total tokens: {stats['total_tokens']} | Minutes: {stats['minutes_taken']:.2f}")
    return 0


def _fetch(args: argparse.Namespace) -> int:
    retry = _folder_command("fetch", args.folder, flags=f" --limit {max(1, args.limit)}")
    try:
        report = fetch_run(args.folder, args.limit)
    except FileNotFoundError as error:
        if str(error).startswith("No screened.jsonl"):
            command = "run --resume" if (args.folder / "state.json").is_file() else "screen"
            return _error(error, _folder_command(command, args.folder))
        return _error(error, retry)
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError) as error:
        return _error(error, retry)
    missing = sum(report["missing"].values())
    print(f"Selected {report['selected']} | Already in library {report['already_in_library']} "
          f"| Downloaded {report['downloaded']} | From drop {report['from_drop']} | Missing {missing}")
    if report["lookup_error"]:
        print(f"OpenAlex lookup: {report['lookup_error']}")
    if missing:
        print("Missing: " + ", ".join(f"{reason}={count}" for reason, count in report["missing"].items()))
        print(f"See {args.folder / 'fetch_missing.csv'}. Save missing PDFs into data/library/_drop/ "
              f"as <key>.pdf, then rerun: {retry}")
    if report["drop"]:
        print(f"Drop-folder results: {args.folder / 'fetch.json'}")
    return 0


def _parse(args: argparse.Namespace) -> int:
    flags = " --force" if args.force else ""
    if args.dry_run:
        flags += " --dry-run"
    if args.manage_lmstudio:
        flags += " --manage-lmstudio"
    if args.limit is not None:
        flags += f" --limit {max(1, args.limit)}"
    if args.max_minutes is not None:
        if not math.isfinite(args.max_minutes) or args.max_minutes <= 0:
            return _error("--max-minutes must be a finite positive number.",
                          _folder_command("parse", args.folder, flags=flags))
        flags += f" --max-minutes {args.max_minutes:g}"
    retry = _folder_command("parse", args.folder, flags=flags)
    if not (args.folder / "fetch.json").is_file():
        return _error("No fetch.json was found for this run.", _folder_command("fetch", args.folder))
    try:
        report = parse_run(args.folder, limit=args.limit, force=args.force, dry_run=args.dry_run,
                           manage_lmstudio=args.manage_lmstudio, max_minutes=args.max_minutes)
    except KeyboardInterrupt:
        return _error("Parsing interrupted.", retry, code=130)
    except RestoreError as error:
        return _restore_error(error, args.folder)
    except GpuBusy as error:
        return _gpu_busy_error(error, retry)
    except (ParseError, ModelLifecycleError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return _error(error, retry)
    if args.dry_run:
        print(f"Would parse {report['selected']} PDF(s).")
        for row in report["papers"]:
            if row["status"] == "pending":
                pages = f" ({row['pages']} pages)" if row.get("pages") else ""
                print(f"  {row['key']}{pages}")
    else:
        print(f"Parsed {report['done']}/{report['selected']} PDF(s). Report: {args.folder / 'parse.json'}")
        if report["left"]:
            print(f"{report['left']} papers left; rerun: {retry}")
    print(f"Already parsed {report['skipped_already_parsed']} | Missing PDF {report['missing_pdf']}")
    if report["missing_pdf"]:
        print(f"Next: {_folder_command('fetch', args.folder)}")
    return 0


def _gpu_busy_error(error: GpuBusy, retry: str) -> int:
    print(f"{error} Unload your model in LM Studio, then run: {retry}", file=sys.stderr)
    return error.exit_code


def _restore_error(error: RestoreError, folder: Path) -> int:
    result = _error(error, _folder_command("lmstudio-restore", folder))
    if error.commands:
        print("Manual PowerShell commands for missing instances", file=sys.stderr)
        for command in error.commands:
            quoted = ["'" + arg.replace("'", "''") + "'" for arg in command[2:]]
            print("lms load " + " ".join(quoted), file=sys.stderr)
    return result


def _provenance(args: argparse.Namespace) -> int:
    if not (args.folder / "fetch.json").is_file():
        return _error("No fetch.json was found for this run.", _folder_command("fetch", args.folder))
    retry = _folder_command("provenance", args.folder, flags=" --force" if args.force else "")
    try:
        report = backfill_provenance(args.folder, force=args.force)
    except (ParseError, OSError, ValueError, KeyError, TypeError) as error:
        return _error(error, retry)
    print(f"Built {len(report['built'])} | Already indexed {report['already_indexed']} "
          f"| No complete MinerU parse {report['not_parsed']}")
    for row in report["built"]:
        print(f"  {row['key']}: {row['blocks']} blocks | {row['exact_match_percent']:.1f}% exact "
              f"| {row['build_seconds']:.3f} seconds")
    if report["built"]:
        times = [row["build_seconds"] for row in report["built"]]
        print(f"Build seconds per paper: mean {sum(times) / len(times):.3f} | max {max(times):.3f}")
    return 0


def _extract(args: argparse.Namespace) -> int:
    retry = _folder_command("extract", args.folder)
    if not (args.folder / "fetch.json").is_file():
        return _error("No fetch.json was found for this run.", _folder_command("fetch", args.folder))
    try:
        report = extract(args.folder, limit=args.limit, force=args.force, dry_run=args.dry_run,
                         max_minutes=args.max_minutes)
    except NoLoadedModel:
        print(f"No model loaded in LM Studio. Load Qwen, then run: {retry}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ParseError, LMStudioError) as error:
        return _error(error, retry)
    except KeyboardInterrupt:
        return _error("Extraction interrupted. Saved chunks can be reused.", retry, code=130)
    if args.dry_run:
        for paper in report["papers"]:
            print(f"{paper['paper_key']}: {paper['chunks']} chunk(s), ~{paper['estimated_tokens']} input tokens")
        print(f"Dry run: {len(report['papers'])} paper(s), {report['chunks_total']} chunk(s), "
              f"~{report['estimated_tokens']} input tokens (source text only).")
        return 0
    print(f"Extraction: {len(report['papers'])} paper(s), {report['chunks_done']}/{report['chunks_total']} chunks, "
          f"{report['claims_ok']} ok claim(s), {report['claims_flagged']} flagged claim(s).")
    if report["failures"]:
        return _error(f"{report['failures']} chunk(s) failed. See extract.json.", retry)
    if report["status"] == "paused":
        print(f"Extraction paused; rerun: {retry}")
        return 0
    if not report["papers"]:
        return _error("No parsed papers found.", _folder_command("parse", args.folder))
    print(f"Ledger: {args.folder / 'ledger.jsonl'}")
    return 0


def _ledger_sample(args: argparse.Namespace) -> int:
    if not (args.folder / "ledger.jsonl").is_file():
        return _error("No ledger.jsonl was found for this run.", _folder_command("extract", args.folder))
    try:
        report = ledger_sample(args.folder, n=args.n, seed=args.seed, out=args.out)
    except FileExistsError as error:
        return _error(error, _folder_command("ledger-sample", args.folder, flags=f" --n {args.n} --seed {args.seed} --out <new.csv>"))
    except (OSError, ValueError) as error:
        return _error(error, "research-agent ledger-sample --help")
    counts = report["status_counts"]
    print(f"Sampled {report['sampled']}/{report['available']} records "
          f"({counts.get('ok', 0)} ok, {counts.get('flagged', 0)} flagged).")
    print(f"CSV: {report['csv']} | Guide and records: {report['markdown']}")
    print(f"After grading, run: {_folder_command('eval-ledger', report['csv'])}")
    return 0


def _eval_ledger(args: argparse.Namespace) -> int:
    try:
        report, path = eval_ledger(args.csv)
    except (OSError, ValueError, csv.Error) as error:
        return _error(error, _folder_command("eval-ledger", args.csv))

    def print_scores(label: str, scores: dict) -> None:
        total = scores["records"]
        if total == 0:
            print(f"{label}: 0 records")
            return
        grades = " | ".join(f"{grade} {percent:.2f}%" for grade, percent in scores["grade_percent"].items())
        errors = ", ".join(f"{key}={count}" for key, count in scores["error_type_counts"].items())
        print(f"{label}: {total} records | {grades} | number errors {scores['number_error_percent']:.2f}%")
        print(f"Error types: {errors}")

    print_scores("Overall", report)
    for status, scores in report["by_status"].items():
        print_scores(status, scores)
    print(f"{report['verdict']} (at least 90% correct, at most 2% with a number error)")
    print(f"JSON: {path}")
    return 0


def _ledger_check(args: argparse.Namespace) -> int:
    if not (args.folder / "fetch.json").is_file():
        return _error("No fetch.json was found for this run.", _folder_command("fetch", args.folder))
    retry = _folder_command("ledger-check", args.folder)
    try:
        report = ledger_check(args.folder, extractor_id=args.extractor_id)
    except (ParseError, OSError, ValueError, KeyError, TypeError) as error:
        return _error(error, retry)
    print(f"Checked {report['records']} record(s) from {report['sources']} file(s); "
          f"{report['flagged']} flagged.")
    print("Flags: " + (", ".join(f"{key}={value}" for key, value in sorted(report["flags"].items())) or "none"))
    print(f"View: {args.folder / 'ledger.jsonl'} | Sources: {args.folder / 'ledger_manifest.json'}")
    return 0


def _lmstudio_restore(args: argparse.Namespace) -> int:
    try:
        restore_run_models(args.folder)
    except RestoreError as error:
        return _restore_error(error, args.folder)
    except (ModelLifecycleError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return _error(error, _folder_command("lmstudio-restore", args.folder))
    return 0


def _discover(args: argparse.Namespace) -> int:
    try:
        plan = generate(args.topic) if args.query is None else {
            "anchor": None, "questions": [], "queries": args.query,
            "query_details": [
                {"query": query, "branch": "manual", "anchor_appended": False} for query in args.query
            ],
        }
        queries = plan["queries"]
        candidates, stats = discover(
            args.topic, queries, args.max_per_query, expand=not args.no_expand,
            top_k=args.top_k, max_candidates=args.max_candidates, fill_abstracts=not args.no_abstracts,
            exclude=args.exclude,
            foundational_min=args.foundational_min,
            feedback_anchor=plan["anchor"],
            arxiv_query_phrases=arxiv_phrases(args.topic, plan),
            sources=("openalex",) if args.no_arxiv else DEFAULT_SOURCES,
        )
        folder = save_run(
            args.topic, queries, args.max_per_query, candidates, stats, questions=plan["questions"],
            query_source="auto" if args.query is None else "manual",
            anchor=plan["anchor"], query_details=plan["query_details"],
        )
    except (LMStudioError, OpenAlexError, httpx.HTTPError) as error:
        return _error(error, args.retry_command)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _error(f"Discovery could not finish: {error}", "research-agent discover --help")
    for query, hits in stats.per_query_hits.items():
        print(f"{query}: {hits} hits")
    for query, hits in stats.arxiv_hits.items():
        print(f"arXiv {query}: {hits} hits")
    print(f"arXiv: {sum(stats.arxiv_hits.values())} hits, {stats.arxiv_matched} matched, "
          f"{stats.arxiv_only_kept} arXiv-only kept")
    print(f"arXiv new-preprint slots: {stats.new_preprint_slots_used} | Calls: {stats.arxiv_calls} "
          f"| Failures: {stats.arxiv_failures} | OpenAlex mapping failures: {stats.arxiv_mapping_failures}")
    if stats.feedback_queries:
        print("Feedback queries (source | score | query)")
        for item in stats.feedback_queries:
            print(f"{item.source} | {item.score:.4f} | {item.query}")
    print(f"Search hits: {sum(stats.per_query_hits.values())}")
    print(f"Backward added: {stats.backward_added}")
    print(f"Forward added: {stats.forward_added}")
    print(f"After de-dup: {stats.total_after_dedup}")
    print("Duplicates merged: " + ", ".join(f"{rule}={count}" for rule, count in stats.duplicates_merged.items()))
    print(f"Kept: {stats.kept}")
    print(f"Foundational threshold: {stats.foundational_min}")
    print(f"Foundational: {stats.foundational_count} | Added beyond cap: {stats.foundational_added}")
    if stats.top_foundational:
        print("Top foundational papers (search citations | year | title)")
        for paper in stats.top_foundational:
            _print_paper_line(f"{paper.count} | {paper.year or '?'} | {paper.title}")
    print(f"Abstract coverage: {stats.abstracts_before}/{stats.kept} before, "
          f"{stats.abstracts_after}/{stats.kept} after")
    print("Abstract sources: " + ", ".join(f"{source}={count}" for source, count in stats.abstract_sources.items()))
    print(f"SEMANTIC_SCHOLAR_API_KEY found: {'yes' if stats.s2_key_found else 'no'}")
    print(f"API calls: {sum(stats.calls_per_api.values())} ("
          + ", ".join(f"{api}={count}" for api, count in stats.calls_per_api.items()) + ")")
    if stats.abstract_lookup_failures:
        print("Abstract lookups failed: "
              + ", ".join(f"{api}={count}" for api, count in stats.abstract_lookup_failures.items()))
    print(f"Output folder: {folder}")
    if candidates:
        print("Rank | Year | Citations | Title")
        for work in candidates[:10]:
            _print_paper_line(f"{work.rank} | {work.year or '?'} | {work.cited_by_count} | {work.title}")
    return 0


def _print_paper_line(text: str) -> None:
    # A redirected Windows stream may use a legacy code page.
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, errors="backslashreplace").decode(encoding))


def _queries(args: argparse.Namespace) -> int:
    try:
        plan = generate(args.topic)
    except (LMStudioError, OSError, ValueError) as error:
        return _error(error, args.retry_command if isinstance(error, LMStudioError) else "research-agent queries --help")
    _print_scope(plan)
    return 0


def _print_scope(plan: QueryPlan) -> None:
    if plan.get("query_source") == "fallback":
        print(FALLBACK_WARNING)
    print(f"Anchor: {plan['anchor'] or 'unavailable'}")
    print("Research questions")
    for number, question in enumerate(plan["questions"], start=1):
        print(f"{number}. {question}")
    print("Search queries")
    details = {detail["query"]: detail for detail in plan["query_details"]}
    for number, query in enumerate(plan["queries"], start=1):
        detail = details.get(query)
        if detail is None:
            print(f"{number}. {query}")
            continue
        appended = "yes" if detail["anchor_appended"] else "no"
        print(f"{number}. {query} [{detail['branch']}; anchor appended: {appended}]")


def _print_approval(folder: Path) -> None:
    print(f"Run folder: {folder}")
    quoted = str(folder)
    if any(character.isspace() for character in quoted):
        quoted = f'"{quoted}"'
    print(f"Approve with: research-agent run --resume {quoted}")


def _scope(args: argparse.Namespace) -> int:
    replacements = []
    for number, query in args.replace_query:
        try:
            replacements.append((int(number), query))
        except ValueError:
            return _error(f"--replace-query expects a query number, got {number!r}.",
                          _folder_command("scope", args.folder))
    try:
        plan = Pipeline(args.folder).edit_scope(
            add_queries=args.add_query, remove_queries=args.remove_query, replace_queries=replacements,
            anchor=args.set_anchor, add_questions=args.add_question, remove_questions=args.remove_question,
        )
    except ScopeError as error:
        return _error(error, _folder_command("scope", args.folder, flags=" --help"))
    except PipelineError as error:
        command = "status" if "only while" in str(error) else "scope"
        return _error(error, _folder_command(command, args.folder))
    except (OSError, ValueError, KeyError, TypeError):
        return _error("Could not read or save the run state. Check the run folder and use forward slashes.",
                      "research-agent status")
    anchor_words = set(normalize_query(plan["anchor"] or "").split())
    if anchor_words and any((args.add_query, args.remove_query, args.replace_query, args.set_anchor,
                             args.add_question, args.remove_question)):
        for number, query in enumerate(plan["queries"], 1):
            if anchor_words.isdisjoint(normalize_query(query).split()):
                print(f"Warning: query {number} contains no words from anchor {plan['anchor']!r}.", file=sys.stderr)
    _print_scope(plan)
    _print_approval(args.folder)
    return 0


def _latest_run() -> Path:
    runs = Path("data/runs")
    if runs.is_dir():
        # Pipeline folder names start with a sortable UTC timestamp.
        for folder in sorted(runs.iterdir(), reverse=True):
            try:
                if (folder / "state.json").is_file():
                    return folder
            except (OSError, ValueError):
                continue
    raise PipelineError("No saved pipeline runs found under data/runs.")


def _full_text_progress(folder: Path) -> tuple[list[str], int | None]:
    lines = []
    left = None
    if (fetch_path := folder / "fetch.json").is_file():
        fetch = _read_json(fetch_path)
        missing = sum(fetch["missing"].values())
        left = fetch["selected"] - missing
        lines.append(f"Fetch: selected {fetch['selected']} | downloaded {fetch['downloaded']} "
                     f"| already in library {fetch['already_in_library']} | missing {missing}")
        if missing:
            reasons = ", ".join(f"{reason}={count}" for reason, count in fetch["missing"].items())
            lines.append(f"Missing PDFs by reason: {reasons}")
            lines.append(f"Missing list: {(folder / 'fetch_missing.csv').as_posix()}")
            lines.append("Save PDFs in data/library/_drop/ as named in fetch_missing.csv, then rerun: "
                         + _folder_command("fetch", folder))
    if (parse_path := folder / "parse.json").is_file():
        parsed = _read_json(parse_path)
        left = parsed.get("left", parsed["selected"] - parsed["done"])
        count = parsed["done"] + parsed["skipped_already_parsed"]
        lines.append(f"Parse: {parsed['status']} | selected {parsed['selected']} | parsed {count} | left {left}")
    elif left is not None:
        lines.append(f"Parse: pending | parsed 0 | left {left}")
    if (extract_path := folder / "extract.json").is_file():
        extracted = _read_json(extract_path)
        papers = extracted["papers"]
        done = sum(paper["status"] in {"complete", "cached"} for paper in papers)
        lines.append(f"Extract: {extracted['status']} | papers {done}/{len(papers)} | "
                     f"claims ok {extracted['claims_ok']} | flagged {extracted['claims_flagged']} | "
                     f"chunk failures {extracted['failures']}")
    elif (folder / "parse.json").is_file():
        lines.append("Extract: pending")
    return lines, left


def _status(args: argparse.Namespace) -> int:
    try:
        run = Pipeline(args.folder if args.folder is not None else _latest_run())
        state = run.state
        steps = state["steps"]
        lines = [f"Topic: {state['topic']}", f"Run status: {state['status']}", "Steps:"]
        for name in state.get("step_order", steps):
            step = steps[name]
            seconds = step.get("seconds")
            duration = f"{seconds:.2f}" if seconds is not None else "-"
            line = (
                f"  {name}: {step['status']} | attempts: {step['attempts']} "
                f"| total_attempts: {step['total_attempts']} | error: {step.get('error') or '-'} "
                f"| seconds: {duration}"
            )
            if "calls" in step:
                line += (
                    f" | model: {step.get('model') or '-'} | tokens_in: {step['tokens_in']} "
                    f"| tokens_out: {step['tokens_out']} | calls: {step['calls']}"
                )
            lines.append(line)
            if name == "queries" and step.get("query_source") == "fallback":
                lines.append("  queries: fallback (see query_generation.json)")
        totals = {name: sum(step.get(name, 0) for step in steps.values())
                  for name in ("seconds", "tokens_in", "tokens_out", "calls")}
        lines.append(
            f"Totals: {totals['seconds']:.2f} seconds | tokens_in: {totals['tokens_in']} "
            f"| tokens_out: {totals['tokens_out']} | calls: {totals['calls']}"
        )
        approval = state.get("approval")
        lines.append(f"Approval: {approval['method']} at {approval['at']}" if approval else "Approval: none")
        lines.append(f"Scope edits: {len(state.get('scope_edits', []))}")
        for step, label in (("discover", "discovery"), ("screen", "screening")):
            kept = steps.get(step, {}).get("kept")
            if kept is not None:
                lines.append(f"Kept after {label}: {kept}")
        progress, _ = _full_text_progress(run.folder)
        lines.extend(progress)
        lines.append(f"Run folder: {run.folder}")
    except (PipelineError, OSError, ValueError, KeyError, TypeError) as error:
        if isinstance(error, FileNotFoundError):
            return _error("Run folder has no state.json. Use forward slashes for folder paths.",
                          "research-agent status")
        return _error(f"Could not read run status: {error}", "research-agent run --help")
    print("\n".join(lines))
    return 0


def _run(args: argparse.Namespace) -> int:
    pipeline = None
    if args.command_timeout is not None and args.command_timeout < 1:
        return _error("--command-timeout must be at least 1 second.", "research-agent run --help")
    try:
        if args.resume is None:
            pipeline = Pipeline.create(
                args.topic, args.setup or "local",
                max_per_query=50 if args.max_per_query is None else args.max_per_query,
                max_candidates=DEFAULT_MAX_CANDIDATES if args.max_candidates is None else args.max_candidates,
                criteria=args.criteria,
                no_arxiv=args.no_arxiv,
            )
        else:
            pipeline = Pipeline(args.resume)
        status = pipeline.run(command_timeout=args.command_timeout)
        if status == "approval_declined":
            _print_scope(pipeline.read_scope())
            print(f"Run folder: {pipeline.folder}")
            return _error("Scope not approved (pop-up cancelled or unavailable).",
                          _folder_command("scope", pipeline.folder), code=3)
        steps = pipeline.state["steps"]
        screened = steps["screen"]
        print(f"Kept after discovery: {steps['discover']['kept']}")
        arxiv = steps["discover"].get("arxiv", {})
        print(f"arXiv: {arxiv.get('hits', 0)} hits, {arxiv.get('matched', 0)} matched, "
              f"{arxiv.get('only_kept', 0)} arXiv-only kept")
        print(f"Kept after screening: {screened['kept']}")
        print(f"Screening tokens: {screened['total_tokens']} | Minutes: {screened['minutes_taken']:.2f}")
        progress, left = _full_text_progress(pipeline.folder)
        for line in progress:
            print(line)
        print(f"Run folder: {pipeline.folder}")
        if status in {"paused", "parsing_done"}:
            budget = pipeline.state["parse_budget"]
            timeout = args.command_timeout
            if budget["max_minutes"] == 0:
                timeout = HERMES_SKILL_TIMEOUT
                print("The terminal timeout is shorter than the safety reserve. "
                      f"Use a tracked background call with timeout={timeout}.")
            flags = f" --command-timeout {timeout}" if timeout is not None else ""
            resume = _folder_command("run --resume", pipeline.folder, flags=flags)
            if status == "parsing_done":
                print(f"Parsing done. Load Qwen in LM Studio, then run: {resume}")
            else:
                if steps["parse"]["status"] == "done":
                    label = "Extraction paused"
                else:
                    label = "Full-text work paused" if left is None else f"{left} papers left"
                print(f"{label}; rerun: {resume}")
    except Exception as error:
        if pipeline is None:
            if args.resume is not None:
                return _error("Could not read state.json in the run folder. Use forward slashes for folder paths.",
                              "research-agent status")
            return _error(f"Could not create the run: {error}", "research-agent run --help")
        if isinstance(error, ScopeError):
            return _error(error, _folder_command("scope", pipeline.folder, flags=" --help"))
        cause = error.cause if isinstance(error, StepFailed) else error
        if isinstance(cause, RestoreError):
            return _restore_error(cause, pipeline.folder)
        flags = f" --command-timeout {args.command_timeout}" if args.command_timeout is not None else ""
        retry = _folder_command("run --resume", pipeline.folder, flags=flags)
        if isinstance(cause, NoLoadedModel):
            print(f"No model loaded in LM Studio. Load Qwen, then run: {retry}", file=sys.stderr)
            return 2
        if isinstance(cause, GpuBusy):
            return _gpu_busy_error(cause, retry)
        return _error(error, retry)
    return 0


def _preprints(args: argparse.Namespace) -> int:
    try:
        candidates, pool = count_preprints(args.folder)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return _error(f"Could not count preprints: {error}", "research-agent preprints --help")
    print("Preprint server | Candidates | Pool")
    for name in sorted(candidates.keys() | (pool or {}).keys(), key=str.casefold):
        _print_paper_line(f"{name} | {candidates.get(name, 0)} | {pool.get(name, 0) if pool is not None else 'n/a'}")
    if not candidates and not pool:
        print("No identified preprint servers.")
    if pool is None:
        print("Pre-cut pool unavailable.")
    return 0


def _recall(args: argparse.Namespace) -> int:
    reference_flag = f" --reference {_quote(args.reference)}"
    retry = _folder_command("recall", args.folder, flags=reference_flag)
    if args.cap is not None:
        try:
            estimate = cap_recall(args.folder, args.reference, args.cap)
        except (OSError, ValueError, KeyError, TypeError) as error:
            return _error(f"Could not calculate offline cap recall: {error}", retry)
        value = estimate["recall_candidates"]
        print(f"Recall at cap {args.cap}: {'null' if value is None else format(value, '.2%')} "
              f"({estimate['found']}/{estimate['n_references']})")
        print("OpenAlex API calls: 0")
        return 0
    try:
        key = openalex_key(dotenv_values(Path(".env"), interpolate=False))
        with httpx.Client(timeout=30.0) as http:
            result, missed = measure_recall(args.folder, args.reference, OpenAlexClient(http, key))
    except (OpenAlexError, httpx.HTTPError) as error:
        return _error(error, retry)
    except (OSError, ValueError, KeyError, TypeError):
        return _error("Could not measure recall. Check the run folder, files, and reference DOI or OpenAlex ID.",
                      "research-agent recall --help")
    print(f"References: {result.n_references}")
    print(f"OpenAlex API calls: {result.api_calls}")
    for name in ("recall_pool", "recall_candidates", "recall_kept"):
        value = getattr(result, name)
        print(f"{name}: {'null' if value is None else format(value, '.2%')}")
    print("Reference attribution")
    for stage, stats in result.loss_attribution.items():
        share = stats["share"]
        print(f"{stage}: {stats['count']} ({format(share, '.2%') if share is not None else 'n/a'})")
    print(f"Leakage: {'yes' if result.leakage else 'no detected leakage'}")
    if result.leakage:
        locations = []
        if result.reference_in_candidates:
            locations.append("ranked candidates")
        elif result.reference_in_pool:
            locations.append("the pre-cut pool")
        if result.reference_in_search:
            locations.append("search hits before ranking")
        print("WARNING: Reference review was present in " + " and ".join(locations) + ".", file=sys.stderr)
    elif result.reference_in_search is None:
        print("WARNING: This older run has no complete pre-ranking search record.", file=sys.stderr)
    print("Most-cited references missed by candidates (year | citations | title)")
    for row in missed:
        _print_paper_line(f"{row.year or '?'} | {row.cited_by_count} | {row.title}")
    if result.recall_pool is not None:
        print("Most-cited references missed by the pool (year | citations | title)")
        for row in result.pool_missed:
            _print_paper_line(f"{row.year or '?'} | {row.cited_by_count} | {row.title}")
    print("Most-cited references found in the pool but cut")
    for row in result.cut_references:
        work = row.pool_work
        _print_paper_line(f"{work.rank} | {row.year or '?'} | {row.cited_by_count} | {row.title} | "
                          f"graph={work.graph:.4f}, cites_per_year={work.cites_per_year:.4f}, "
                          f"recency={work.recency:.4f}, keyword={work.keyword:.4f}")
    if not result.cut_references:
        print("None" if result.recall_pool is not None else "Pre-cut pool unavailable.")
    print("References excluded by screening (rank | year | title | reason)")
    for row in result.screening_dropped:
        _print_paper_line(f"{row.rank} | {row.year or '?'} | {row.title} | {row.screening_reason}")
    if not result.screening_dropped:
        print("None recorded." if (args.folder / "screening_excluded.csv").exists() else "Screening exclusions unavailable.")
    return 0


def _rank_experiment(args: argparse.Namespace) -> int:
    try:
        groups = {args.folder.resolve(): list(args.reference)}
        for folder, reference in args.compare:
            path = _resolve_folder(Path(folder)).resolve()
            groups.setdefault(path, []).append(reference)
        pools = [load_pool(folder, references) for folder, references in groups.items()]
        embeddings = None
        if args.embedding:
            embeddings, message = optional_embeddings(pools)
            print(message, flush=True)
        for result in experiment(pools, embeddings):
            print(result["variant"])
            for row in result["rows"]:
                scores = " | ".join(f"@{cap}: {score:.2%} (+{added}/-{removed})"
                                    for cap, score, (added, removed) in zip(CAPS, row["recall"], row["moves"], strict=True))
                _print_paper_line(f"  {row['folder']} / {row['reference']}: {scores}")
            for topic, scores in result["topics"].items():
                _print_paper_line(f"  Mean {topic}: " + " / ".join(f"{score:.2%}" for score in scores))
            if result["tradeoffs"]:
                print("  Cross-topic trade-off at caps " + ", ".join(map(str, result["tradeoffs"])))
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _error(f"Could not compare saved ranks: {error}", "research-agent rank-experiment --help")
    return 0


def _screening_sample(args: argparse.Namespace) -> int:
    try:
        runs = [_resolve_folder(folder) for folder in args.runs]
        count = sample_screening(args.out, runs=runs, n=args.n, seed=args.seed)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _error(f"Could not sample screening results: {error}", "research-agent screening-sample --help")
    print(f"Wrote {count} papers to {args.out}")
    return 0


def _eval_screening(args: argparse.Namespace) -> int:
    if not args.labels.is_file():
        return _error("Label CSV not found.", "research-agent eval-screening --help")
    if args.setup is not None or args.recorded is not None or args.reasoning is not None:
        return _eval_screening_setup(args)
    try:
        with local_client(model=args.model) as client:
            result, false_excludes = evaluate_screening(args.labels, client, label=args.label)
    except LMStudioError as error:
        flags = f" --model {_quote(args.model)}" if args.model else ""
        if args.label:
            flags += f" --label {_quote(args.label)}"
        return _error(error, _folder_command("eval-screening", args.labels, flags=flags))
    except LabelError as error:
        return _error(error, f"Fill every label in {args.labels} with include or exclude, then rerun.")
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _error(f"Could not evaluate screening: {error}", "research-agent eval-screening --help")
    _print_paper_line(f"Evaluation: {result['label']} | Model: {result['model']}")
    print(f"Recall: {result['recall']:.2%} | Precision: {result['precision']:.2%} | F2: {result['f2']:.2%}")
    print(f"Papers: {result['n']} | TP: {result['tp']} | FP: {result['fp']} | "
          f"TN: {result['tn']} | FN: {result['fn']} | Cached: {result['cached']} | Errors: {result['errors']}")
    print(f"Minutes: {result['minutes']:.2f} | Tokens in: {result['tokens_in']} | "
          f"Tokens out: {result['tokens_out']} | Total tokens: {result['tokens']}")
    print("False excludes (paper ID | reason)")
    if not false_excludes:
        print("None.")
    for paper_id, reason in false_excludes:
        _print_paper_line(f"{paper_id} | {reason}")
    return 0


def _eval_screening_setup(args: argparse.Namespace) -> int:
    if not args.setup or args.label:
        return _error("Use --setup for setup scoring, without --label.", "research-agent eval-screening --help")
    recorded = args.recorded is not None
    if recorded and (args.model is not None or args.reasoning is not None):
        return _error("--recorded cannot be combined with --model or --reasoning.", "research-agent eval-screening --help")
    if (args.setup == "recorded") != recorded:
        return _error("--setup recorded and --recorded must be used together.", "research-agent eval-screening --help")
    try:
        papers, inputs = setup_labels(args.labels, live=not recorded)
        if recorded:
            result = evaluate_setup(papers, args.setup, recorded=args.recorded)
        else:
            reasoning = args.reasoning or "off"
            with local_client(model=args.model, reasoning=reasoning == "on") as client:
                result = evaluate_setup(papers, args.setup, inputs=inputs, client=client, reasoning=reasoning)
    except LabelError as error:
        return _error(error, f"Fill every label in {args.labels} with include or exclude, then rerun.")
    except LMStudioError as error:
        flags = f" --setup {args.setup} --reasoning {reasoning}"
        if args.model:
            flags += f" --model {_quote(args.model)}"
        return _error(error, _folder_command("eval-screening", args.labels, flags=flags))
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _error(f"Could not evaluate screening: {error}", "research-agent eval-screening --help")
    for line in setup_summary(result):
        _print_paper_line(line)
    return 0


def _screening_report() -> int:
    try:
        lines = list(screening_report())
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _error(f"Could not read screening results: {error}", "research-agent screening-report --help")
    for line in lines:
        print(line)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _ArgumentParser(
        prog="research-agent",
        description="Create a science review with traceable citations.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Approve a scope, discover, screen, fetch, parse, and extract evidence.")
    source = run.add_mutually_exclusive_group(required=True)
    source.add_argument("topic", nargs="?", help="Topic for a new run.")
    source.add_argument("--resume", type=Path, metavar="FOLDER", help="Continue a saved run with its original options.")
    run.add_argument("--approve", action="store_true", help="Legacy resume option. Pending approval opens automatically.")
    run.add_argument(
        "--setup",
        choices=("premium", "optimized", "budget", "local"),
        help="Record the model setup for a new run (default: local).",
    )
    run.add_argument("--max-per-query", type=int, metavar="N", help="Search results per query (default: 50).")
    run.add_argument("--max-candidates", type=int, metavar="N", help=f"Ranked candidates to keep (default: {DEFAULT_MAX_CANDIDATES}).")
    run.add_argument("--criteria", help="Additional inclusion criteria for screening.")
    run.add_argument("--no-arxiv", action="store_true", help="Search only OpenAlex.")
    run.add_argument("--command-timeout", type=int, metavar="SECONDS",
                     help="Timeout allotted by the caller for this invocation (overrides the Hermes default).")
    scope = commands.add_parser(
        "scope", help="Show or edit a run awaiting approval.",
        description="Show or edit a run awaiting approval. Numbers refer to the scope before edits.",
    )
    scope.add_argument("folder", type=Path, metavar="FOLDER", help="Folder of the paused run.")
    scope.add_argument("--add-query", action="append", default=[], metavar="Q", help="Append a query.")
    scope.add_argument("--remove-query", action="append", default=[], type=int, metavar="N", help="Remove query N.")
    scope.add_argument("--replace-query", action="append", default=[], nargs=2, metavar=("N", "Q"),
                       help="Replace query N with Q.")
    scope.add_argument("--set-anchor", metavar="A", help="Set the search anchor.")
    scope.add_argument("--add-question", action="append", default=[], metavar="Q", help="Append a research question.")
    scope.add_argument("--remove-question", action="append", default=[], type=int, metavar="N",
                       help="Remove research question N.")
    status = commands.add_parser("status", help="Show a saved pipeline run's progress.")
    status.add_argument("folder", nargs="?", type=Path, metavar="FOLDER", help="Run folder (default: latest run).")
    discovery = commands.add_parser("discover", help="Find candidate works in OpenAlex.")
    discovery.add_argument("topic")
    discovery.add_argument("--query", action="append", help="Search query. Repeat for multiple queries.")
    discovery.add_argument("--max-per-query", type=int, default=50, metavar="N")
    discovery.add_argument("--no-expand", action="store_true", help="Skip citation expansion.")
    discovery.add_argument("--no-abstracts", action="store_true", help="Skip abstract fallback lookups.")
    discovery.add_argument("--no-arxiv", action="store_true", help="Search only OpenAlex.")
    discovery.add_argument("--top-k", type=int, default=5, help="Number of seeds for forward expansion.")
    discovery.add_argument("--max-candidates", type=int, default=DEFAULT_MAX_CANDIDATES,
                           help="Maximum ranked candidates to keep (default: %(default)s).")
    discovery.add_argument("--foundational-min", type=int, metavar="N",
                           help="Override the minimum citing search hits (default: 6%% of hits rounded up, at least 3).")
    discovery.add_argument("--exclude", action="append", default=[], metavar="ID_OR_DOI",
                           help="Exclude an OpenAlex work by ID or DOI before expansion. Repeat as needed.")
    query_generation = commands.add_parser("queries", help="Generate research questions and search queries locally.")
    query_generation.add_argument("topic")
    screening = commands.add_parser("screen", help="Screen a discovery run with local LM Studio.")
    screening.add_argument("folder", type=Path)
    screening.add_argument("--criteria", help="Additional inclusion criteria.")
    screening.add_argument("--limit", type=int, metavar="N", help="Screen only the first N candidates.")
    fetching = commands.add_parser("fetch", help="Fetch open-access PDFs for a screened run.")
    fetching.add_argument("folder", type=Path)
    fetching.add_argument("--limit", type=int, default=40, metavar="N",
                          help="Maximum kept papers to fetch (default: %(default)s).")
    parsing = commands.add_parser("parse", help="Parse fetched PDFs with the copied MinerU CUDA runner.")
    parsing.add_argument("folder", type=Path)
    parsing.add_argument("--limit", type=int, metavar="N", help="Maximum PDFs to parse.")
    parsing.add_argument("--max-minutes", type=float, metavar="M",
                         help="Stop starting papers after M minutes, then restore LM Studio.")
    parsing.add_argument("--force", action="store_true", help="Replace complete MinerU output.")
    parsing.add_argument("--dry-run", action="store_true", help="List selected PDFs without starting MinerU.")
    parsing.add_argument("--manage-lmstudio", action="store_true", help="Opt in to unloading and restoring LM Studio.")
    restore = commands.add_parser("lmstudio-restore", help="Restore LM Studio models saved by an interrupted parse.")
    restore.add_argument("folder", type=Path)
    provenance = commands.add_parser("provenance", help="Index existing MinerU outputs without running MinerU.")
    provenance.add_argument("folder", type=Path)
    provenance.add_argument("--force", action="store_true", help="Rebuild existing provenance indexes.")
    ledger = commands.add_parser("ledger-check", help="Recheck stored evidence records without an LLM.")
    ledger.add_argument("folder", type=Path)
    ledger.add_argument("--extractor-id", help="Restrict checks and the merged view to this extractor ID.")
    extraction = commands.add_parser("extract", help="Extract evidence from parsed papers using a loaded Qwen model.")
    extraction.add_argument("folder", type=Path)
    extraction.add_argument("--limit", type=int, metavar="N", help="Consider at most N parsed papers.")
    extraction.add_argument("--force", action="store_true", help="Re-extract cached papers.")
    extraction.add_argument("--dry-run", action="store_true", help="List chunks and estimated tokens without model calls.")
    extraction.add_argument("--max-minutes", type=float, help="Stop starting new extraction chunks after this many minutes.")
    grading_sample = commands.add_parser("ledger-sample", help="Sample evidence records for manual D-023 grading.")
    grading_sample.add_argument("folder", type=Path)
    grading_sample.add_argument("--n", type=int, default=50)
    grading_sample.add_argument("--seed", type=int, default=1)
    grading_sample.add_argument("--out", type=Path, help="New CSV path. The Markdown companion uses the same stem.")
    grading_eval = commands.add_parser("eval-ledger", help="Score a completed D-023 grading CSV.")
    grading_eval.add_argument("csv", type=Path)
    recall = commands.add_parser("recall", help="Measure discovery recall against a reference review.")
    recall.add_argument("folder", type=Path)
    recall.add_argument("--reference", required=True, help="DOI or OpenAlex work ID of the reference review.")
    recall.add_argument("--cap", type=int, metavar="N", help="Recalculate recall offline from a saved recall baseline.")
    preprints = commands.add_parser("preprints", help="Count papers by preprint server in a saved discovery run.")
    preprints.add_argument("folder", type=Path, help="Saved discovery folder.")
    rank_test = commands.add_parser("rank-experiment", help="Compare rankings offline using saved reference matches.")
    rank_test.add_argument("folder", type=Path, help="Saved discovery folder.")
    rank_test.add_argument("--reference", action="append", required=True, metavar="ID", help="Saved reference ID or DOI.")
    rank_test.add_argument("--compare", action="append", nargs=2, default=[], metavar=("FOLDER", "ID"),
                           help="Add another saved run and reference to the comparison. Repeat as needed.")
    rank_test.add_argument("--embedding", action="store_true", help="Try an embedding model on the running local LM Studio server.")
    sample = commands.add_parser("screening-sample", help="Sample previously screened papers for labelling.")
    sample.add_argument("--runs", nargs="+", action="extend", default=[], type=Path, metavar="FOLDER",
                        help="Run folders (default: screened runs under data/runs).")
    sample.add_argument("--n", type=int, default=100, help="Maximum sample size (default: 100).")
    sample.add_argument("--seed", type=int, default=1, help="Sampling seed (default: 1).")
    sample.add_argument("--out", required=True, type=Path, metavar="CSV", help="New CSV under benchmark/screening.")
    evaluation = commands.add_parser("eval-screening", help="Evaluate screening against labelled papers.")
    evaluation.add_argument("labels", nargs="?", default=DEFAULT_LABELS, type=Path, metavar="LABELS.csv",
                            help="CSV with include or exclude labels (default: data/screening/labels_v1.csv).")
    evaluation.add_argument("--model", metavar="ID", help="LM Studio model ID (default: configured model).")
    evaluation.add_argument("--label", metavar="NAME", help="Legacy evaluation name (default: CSV stem).")
    evaluation.add_argument("--setup", metavar="NAME", help="Save a fresh setup result under data/screening/results.")
    evaluation.add_argument("--reasoning", choices=("on", "off"), help="Setup reasoning setting (default: off).")
    evaluation.add_argument("--recorded", type=Path, metavar="DECISIONS.csv", help="Score saved decisions without a model.")
    commands.add_parser("screening-report", help="Print the Step 7 setup comparison as a Markdown table.")
    arguments = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(arguments)
    if args.command in {"discover", "queries"}:
        args.retry_command = "research-agent " + args.command + " " + " ".join(map(_quote, arguments[1:]))
    try:
        folder_arg = "resume" if args.command == "run" else "folder"
        if (folder := getattr(args, folder_arg, None)) is not None:
            setattr(args, folder_arg, _resolve_folder(folder))
    except (OSError, ValueError) as error:
        return _error(error, "research-agent status")

    if args.command == "discover":
        return _discover(args)
    if args.command == "queries":
        return _queries(args)
    if args.command == "scope":
        return _scope(args)
    if args.command == "status":
        return _status(args)
    if args.command == "screen":
        return _screen(args)
    if args.command == "fetch":
        return _fetch(args)
    if args.command == "parse":
        return _parse(args)
    if args.command == "lmstudio-restore":
        return _lmstudio_restore(args)
    if args.command == "provenance":
        return _provenance(args)
    if args.command == "ledger-check":
        return _ledger_check(args)
    if args.command == "extract":
        return _extract(args)
    if args.command == "ledger-sample":
        return _ledger_sample(args)
    if args.command == "eval-ledger":
        return _eval_ledger(args)
    if args.command == "recall":
        return _recall(args)
    if args.command == "preprints":
        return _preprints(args)
    if args.command == "rank-experiment":
        return _rank_experiment(args)
    if args.command == "screening-sample":
        return _screening_sample(args)
    if args.command == "eval-screening":
        return _eval_screening(args)
    if args.command == "screening-report":
        return _screening_report()
    if args.approve and args.resume is None:
        run.error("--approve requires --resume")
    if args.resume is not None:
        if args.no_arxiv or any(value is not None for value in (
            args.setup, args.max_per_query, args.max_candidates, args.criteria,
        )):
            run.error("--resume uses the saved setup, discovery options, and screening criteria")
    return _run(args)
