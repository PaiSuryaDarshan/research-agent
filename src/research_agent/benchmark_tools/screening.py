import csv
import json
import logging
import os
from collections import deque
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile
from time import monotonic

from research_agent.agents.research.models import Candidate, normalize_doi, work_id
from research_agent.agents.research.screening import _read_cache, screen_candidate, screening_request
from research_agent.llm.lmstudio import LMStudioClient

BENCHMARK_DIR = Path("benchmark/screening")
CACHE_PATH = Path("data/cache/screening_eval.jsonl")
LABEL_FIELDS = (
    "paper_id", "doi", "title", "year", "venue", "abstract", "topic", "research_questions",
    "queries", "criteria", "paper_type", "abstract_source", "source_run",
    "label", "note", "_model_decision",
)
DECISIONS = ("include", "unsure", "exclude")
CONTEXT_FIELDS = {"queries", "criteria", "paper_type", "abstract_source", "source_run"}
logger = logging.getLogger(__name__)


def _has_results(folder: Path) -> bool:
    return (folder / "candidates.jsonl").is_file() and (
        (folder / "screened.jsonl").is_file() or (folder / "screening_excluded.csv").is_file()
    )


def _screened_folders(roots: Sequence[Path]) -> Iterator[Path]:
    for root in roots:
        if _has_results(root):
            yield root
        else:
            for child in sorted(root.iterdir()):
                if child.is_dir() and _has_results(child):
                    yield child


def _jsonl(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                yield json.loads(line)


def _sample_rows(folder: Path) -> Iterator[dict]:
    metadata = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    screened = folder / "screened.jsonl"
    decisions = {row["openalex_id"]: row["decision"] for row in _jsonl(screened)} if screened.exists() else {}
    exclusions = folder / "screening_excluded.csv"
    excluded_ranks = set()
    if exclusions.exists():
        with exclusions.open(encoding="utf-8", newline="") as file:
            excluded_ranks = {int(row["rank"]) for row in csv.DictReader(file)}
    for row in _jsonl(folder / "candidates.jsonl"):
        if row.get("foundational"):
            continue
        decision = decisions.get(row["openalex_id"])
        if row["rank"] in excluded_ranks:
            decision = "exclude"
        if decision not in DECISIONS:
            continue
        yield {
            "paper_id": row["openalex_id"], "doi": row.get("doi"), "title": row["title"],
            "year": row.get("year"), "venue": row.get("venue"), "abstract": row.get("abstract") or "",
            "topic": metadata["topic"], "research_questions": json.dumps(metadata.get("questions", []),
                                                                          ensure_ascii=False),
            "queries": json.dumps(metadata.get("queries", []), ensure_ascii=False),
            "criteria": _criteria(folder, metadata), "paper_type": row.get("type"),
            "abstract_source": row.get("abstract_source") or ("openalex" if row.get("abstract") else "none"),
            "source_run": os.path.relpath(folder).replace("\\", "/") if folder.is_relative_to(Path.cwd()) else folder.as_posix(),
            "label": "", "note": "", "_model_decision": decision,
        }


def sample_screening(out: Path, *, runs: Sequence[Path] = (), n: int = 100, seed: int = 1) -> int:
    if n < 1:
        raise ValueError("--n must be at least 1.")
    if out.suffix != ".csv" or out.resolve().parent != BENCHMARK_DIR.resolve():
        raise ValueError("--out must be a CSV directly under benchmark/screening.")
    root = Path("data/runs")
    roots = runs or (sorted(path for path in root.iterdir() if path.is_dir()) if root.is_dir() else [])
    folders = sorted({path.resolve() for path in _screened_folders(roots)})
    rng = Random(seed)
    rng.shuffle(folders)
    buckets = {decision: deque() for decision in DECISIONS}
    for folder in folders:
        by_decision: dict[str, list[dict]] = {decision: [] for decision in DECISIONS}
        for row in _sample_rows(folder):
            by_decision[row["_model_decision"]].append(row)
        for decision, rows in by_decision.items():
            rng.shuffle(rows)
            if rows:
                buckets[decision].append(deque(rows))

    sample = []
    seen_ids, seen_dois = set(), set()
    while len(sample) < n and any(buckets.values()):
        for runs_for_decision in buckets.values():
            while runs_for_decision:
                rows = runs_for_decision.popleft()
                row = rows.popleft()
                if rows:
                    runs_for_decision.append(rows)
                id_, doi = work_id(row["paper_id"]), normalize_doi(row["doi"])
                if id_ in seen_ids or (doi and doi in seen_dois):
                    continue
                seen_ids.add(id_)
                if doi:
                    seen_dois.add(doi)
                sample.append(row)
                break
            if len(sample) == n:
                break
    if not sample:
        raise ValueError("No non-foundational papers with saved screening decisions were found.")
    rng.shuffle(sample)  # Hide the decision strata in the presentation order.
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=LABEL_FIELDS)
        writer.writeheader()
        writer.writerows(sample)
    return len(sample)


def _criteria(folder: Path, metadata: dict) -> str | None:
    screening = metadata.get("screening", {})
    if "criteria" in screening:
        return screening["criteria"]
    state_path = folder.parent / "state.json"
    if state_path.is_file():
        return json.loads(state_path.read_text(encoding="utf-8")).get("options", {}).get("criteria")
    return None


def _labelled(path: Path) -> list[tuple[Candidate, dict, str | None, str]]:
    papers = []
    runs = {}
    missing_context = 0
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        required = set(LABEL_FIELDS) - {"_model_decision", "note"} - CONTEXT_FIELDS
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Label CSV is missing required screening columns.")
        for row in reader:
            label = (row["label"] or "").strip().casefold()
            if not label:
                continue
            if label not in {"include", "exclude"}:
                raise ValueError(f"Row {reader.line_num}: label must be include or exclude.")
            if not row["paper_id"] or not row["title"] or not row["topic"]:
                raise ValueError(f"Row {reader.line_num}: paper_id, title and topic are required.")
            questions = json.loads(row["research_questions"] or "[]")
            if not isinstance(questions, list) or any(not isinstance(item, str) for item in questions):
                raise ValueError(f"Row {reader.line_num}: research_questions must be a JSON list of strings.")
            metadata, original, criteria = {}, {}, None
            legacy = bool(CONTEXT_FIELDS - {"source_run"} - row.keys())
            source = row.get("source_run")
            if legacy and source:
                folder = Path(source.replace("\\", "/"))
                if (folder / "run.json").is_file() and (folder / "candidates.jsonl").is_file():
                    if folder not in runs:
                        saved = json.loads((folder / "run.json").read_text(encoding="utf-8"))
                        runs[folder] = saved, {item["openalex_id"]: item for item in _jsonl(folder / "candidates.jsonl")}, _criteria(folder, saved)
                    metadata, candidates, criteria = runs[folder]
                    original = candidates.get(row["paper_id"], {})
            if legacy and not original:
                missing_context += 1
            queries = json.loads(row["queries"] or "[]") if "queries" in row else metadata.get("queries", [])
            if not isinstance(queries, list) or any(not isinstance(item, str) for item in queries):
                raise ValueError(f"Row {reader.line_num}: queries must be a JSON list of strings.")
            abstract = original.get("abstract", row["abstract"]) if legacy else row["abstract"]
            abstract_source = row.get("abstract_source") or original.get("abstract_source")
            work = Candidate(
                openalex_id=row["paper_id"], doi=row["doi"] or None, title=row["title"],
                year=int(row["year"]) if row["year"] else None, venue=row["venue"] or None,
                abstract=abstract or None, type=row.get("paper_type", original.get("type")) or None,
                abstract_source=abstract_source or ("openalex" if abstract else "none"), authors=[], cited_by_count=0,
                found_by=[], referenced_works=[],
            )
            papers.append((work, {"topic": row["topic"], "questions": questions, "queries": queries},
                           row.get("criteria", criteria), label))
    if missing_context:
        logger.warning("%d labelled papers lack saved screening context; evaluating with available fields.", missing_context)
    if not papers:
        raise ValueError("No labelled papers. Fill the label column with include or exclude.")
    return papers


def _append(path: Path, record: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        file.seek(0, 2)
        if file.tell():
            file.seek(-1, 2)
            if file.read() != b"\n":
                file.write(b"\n")
        file.write((record + "\n").encode("utf-8"))


def _write_table(directory: Path, history: Path) -> None:
    lines = [
        "# Screening evaluation results", "",
        "| Date (UTC) | Label | Model | Papers | Recall | Precision | F2 | Minutes | Tokens |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in _jsonl(history):
        label = row["label"].replace("|", "\\|").replace("\n", " ").replace("\r", " ")
        model = row["model"].replace("|", "\\|").replace("\n", " ").replace("\r", " ")
        lines.append(
            f"| {row['date']} | {label} | {model} | {row['n']} | {row['recall']:.2%} | "
            f"{row['precision']:.2%} | {row['f2']:.2%} | {row['minutes']:.2f} | {row['tokens']} |"
        )
    with NamedTemporaryFile(dir=directory, delete=False) as staged:
        path = Path(staged.name)
    try:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        path.replace(directory / "RESULTS.md")
    finally:
        path.unlink(missing_ok=True)


def evaluate_screening(
    labels: Path, client: LMStudioClient, *, label: str | None = None,
    directory: Path = BENCHMARK_DIR, cache_path: Path = CACHE_PATH,
) -> tuple[dict, list[tuple[str, str]]]:
    papers = _labelled(labels)
    started = monotonic()
    cache = _read_cache(cache_path)
    tp = fp = tn = fn = tokens_in = tokens_out = cached = errors = 0
    false_excludes = []
    for work, metadata, criteria, truth in papers:
        prompt, digest = screening_request(work, metadata, criteria, client.model)
        key = (work.openalex_id, digest)
        result = cache.get(key)
        if result is None:
            result = screen_candidate(client, work, prompt, digest)
            _append(cache_path, result.model_dump_json())
            cache[key] = result
            tokens_in += result.tokens_in
            tokens_out += result.tokens_out
        else:
            cached += 1
        errors += result.error
        keep = result.result.decision != "exclude"
        if truth == "include":
            tp += keep
            fn += not keep
            if not keep:
                false_excludes.append((work.openalex_id, result.result.reason))
        else:
            fp += keep
            tn += not keep
    row = {
        "label": label or labels.stem, "model": client.model, "date": datetime.now(UTC).isoformat(),
        "n": len(papers), "tp": tp, "fp": fp, "tn": tn, "fn": fn, "errors": errors, "cached": cached,
        "recall": tp / (tp + fn) if tp + fn else 0.0,
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "f2": 5 * tp / (5 * tp + 4 * fn + fp) if tp + fn + fp else 0.0,
        "minutes": (monotonic() - started) / 60, "tokens_in": tokens_in, "tokens_out": tokens_out,
        "tokens": tokens_in + tokens_out, "false_exclude_ids": [id_ for id_, _ in false_excludes],
    }
    history = directory / "results.jsonl"
    _append(history, json.dumps(row, ensure_ascii=False))
    _write_table(directory, history)
    return row, false_excludes
