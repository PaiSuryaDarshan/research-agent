import csv
import json
import logging
import os
import re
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
DEFAULT_LABELS = Path("data/screening/labels_v1.csv")
SETUP_RESULTS = Path("data/screening/results")
LABEL_FIELDS = (
    "paper_id", "doi", "title", "year", "venue", "abstract", "topic", "research_questions",
    "queries", "criteria", "paper_type", "abstract_source", "source_run",
    "label", "note", "_model_decision",
)
DECISIONS = ("include", "unsure", "exclude")
CONTEXT_FIELDS = {"queries", "criteria", "paper_type", "abstract_source", "source_run"}
logger = logging.getLogger(__name__)


class LabelError(ValueError):
    """The labels must be corrected before evaluating."""


def _label_value(value: str | None, line: int) -> str:
    label = (value or "").strip().casefold()
    if label not in {"include", "exclude"}:
        raise LabelError(f"Row {line}: label must be include or exclude.")
    return label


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


def _read_csv(path: Path) -> tuple[list[str], list[tuple[int, dict]]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        return reader.fieldnames or [], [(reader.line_num, row) for row in reader]


def _labelled(source: tuple[list[str], list[tuple[int, dict]]]) -> list[tuple[Candidate, dict, str | None, str]]:
    papers = []
    runs = {}
    missing_context = 0
    fields, rows = source
    required = set(LABEL_FIELDS) - {"_model_decision", "note"} - CONTEXT_FIELDS
    if not required.issubset(fields):
        raise LabelError("Label CSV is missing required screening columns.")
    for line, row in rows:
        label = _label_value(row["label"], line)
        if not row["paper_id"] or not row["title"] or not row["topic"]:
            raise ValueError(f"Row {line}: paper_id, title and topic are required.")
        questions = json.loads(row["research_questions"] or "[]")
        if not isinstance(questions, list) or any(not isinstance(item, str) for item in questions):
            raise ValueError(f"Row {line}: research_questions must be a JSON list of strings.")
        metadata, original, criteria = {}, {}, None
        legacy = bool(CONTEXT_FIELDS - {"source_run"} - row.keys())
        source_run = row.get("source_run")
        if legacy and source_run:
            folder = Path(source_run.replace("\\", "/"))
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
            raise ValueError(f"Row {line}: queries must be a JSON list of strings.")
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
    papers = _labelled(_read_csv(labels))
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


def setup_labels(path: Path, *, live: bool) -> tuple[dict[str, dict], list[tuple[Candidate, dict, str | None, str]]]:
    source = _read_csv(path)
    fields, rows = source
    if not {"paper_id", "topic", "abstract_source", "label"}.issubset(fields):
        raise LabelError("Label CSV must have paper_id, topic, abstract_source and label columns.")
    papers = {}
    for line, row in rows:
        label = _label_value(row["label"], line)
        paper_id = (row["paper_id"] or "").strip()
        if not paper_id or paper_id in papers or not row["topic"]:
            raise LabelError(f"Row {line}: a unique paper_id and a topic are required.")
        papers[paper_id] = {
            "paper_id": paper_id,
            "label": label,
            "topic": row["topic"],
            "abstract_source": row["abstract_source"],
            "title_only": "title only" in (row.get("note") or "").casefold(),
        }
    if not papers:
        raise LabelError("Label CSV is empty.")
    return papers, _labelled(source) if live else []


def _recorded_decisions(path: Path, papers: dict[str, dict]) -> dict[str, str]:
    decisions = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not {"paper_id", "_model_decision"}.issubset(reader.fieldnames or []):
            raise ValueError("Recorded CSV must have paper_id and _model_decision columns.")
        for row in reader:
            paper_id = (row["paper_id"] or "").strip()
            decision = (row["_model_decision"] or "").strip().casefold()
            if not paper_id or paper_id in decisions or decision not in DECISIONS:
                raise ValueError(f"Recorded CSV row {reader.line_num}: missing or duplicate paper_id, or invalid decision.")
            decisions[paper_id] = decision
    missing, extra = papers.keys() - decisions.keys(), decisions.keys() - papers.keys()
    if missing or extra:
        raise ValueError(f"Recorded CSV does not match labels ({len(missing)} missing, {len(extra)} extra).")
    return decisions


def _scores(papers: Sequence[dict]) -> dict:
    tp = fn = fp = tn = 0
    for paper in papers:
        kept = paper["decision"] in {"include", "unsure"}
        if paper["label"] == "include":
            tp += kept
            fn += not kept
        else:
            fp += kept
            tn += not kept
    return {
        "tp": tp, "fn": fn, "fp": fp, "tn": tn,
        "recall": tp / (tp + fn) if tp + fn else None,
        "precision": tp / (tp + fp) if tp + fp else None,
    }


def _measure_papers(
    inputs: Sequence[tuple[Candidate, dict, str | None, str]], papers: dict[str, dict], client: LMStudioClient,
) -> None:
    for work, metadata, criteria, _ in inputs:
        paper = papers[work.openalex_id.strip()]
        prompt, digest = screening_request(work, metadata, criteria, client.model)
        started = monotonic()
        result = screen_candidate(client, work, prompt, digest)
        paper.update(
            decision=result.result.decision, unparseable=result.error,
            tokens_in=result.tokens_in, tokens_out=result.tokens_out, seconds=monotonic() - started,
        )


def evaluate_setup(
    papers: dict[str, dict], setup: str, *, inputs: Sequence[tuple[Candidate, dict, str | None, str]] = (),
    recorded: Path | None = None, client: LMStudioClient | None = None, reasoning: str | None = None,
) -> dict:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", setup):
        raise ValueError("--setup must start with a letter or digit and use only letters, digits, hyphens or underscores.")
    if (setup.casefold() == "recorded") != (recorded is not None):
        raise ValueError("--setup recorded and --recorded must be used together.")
    mapping = json.loads((BENCHMARK_DIR / "topic_groups_v1.json").read_text(encoding="utf-8"))
    model_info = None
    if recorded is not None:
        decisions = _recorded_decisions(recorded, papers)
        for paper_id, paper in papers.items():
            paper.update(decision=decisions[paper_id], unparseable=None, tokens_in=None, tokens_out=None, seconds=None)
    else:
        if client is None:
            raise ValueError("A model client is required for a live setup.")
        model_info = client.loaded_model_info()
        _measure_papers(inputs, papers, client)

    rows = list(papers.values())
    groups = {}
    warned = set()
    for paper in rows:
        topic = paper["topic"]
        group = mapping.get(topic, topic)
        if topic not in mapping and topic not in warned:
            logger.warning("No screening topic group for %r; reporting it separately.", topic)
            warned.add(topic)
        paper["topic_group"] = group
        groups.setdefault(group, []).append(paper)
    overall = _scores(rows)
    includes = overall["tp"] + overall["fn"]
    allowed_misses = includes // 20
    metrics = {}
    for key in ("tokens_in", "tokens_out", "seconds"):
        values = [paper[key] for paper in rows if paper[key] is not None]
        metrics[key] = {"mean": sum(values) / len(values), "total": sum(values)} if values else {
            "mean": None, "total": None,
        }
    result = {
        "setup": setup, "date": datetime.now(UTC).isoformat(), "model": model_info, "reasoning": reasoning,
        "overall": overall, "topic_groups": {group: _scores(items) for group, items in sorted(groups.items())},
        "no_abstract": _scores([paper for paper in rows if paper["abstract_source"] == "none"]),
        "title_only": sum(paper["title_only"] for paper in rows),
        "unparseable": sum(paper["unparseable"] for paper in rows) if client is not None else None,
        "allowed_misses": allowed_misses, "recall_bar_met": bool(includes and overall["fn"] <= allowed_misses),
        "metrics": metrics, "papers": rows,
    }
    SETUP_RESULTS.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=SETUP_RESULTS, delete=False) as staged:
        path = Path(staged.name)
    try:
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        path.replace(SETUP_RESULTS / f"{setup}.json")
    finally:
        path.unlink(missing_ok=True)
    return result


def _percent(value: float | None) -> str:
    return f"{value:.2%}" if value is not None else "n/a"


def _counts(scores: dict) -> str:
    return "/".join(str(scores[key]) for key in ("tp", "fn", "fp", "tn"))


def setup_summary(result: dict) -> Iterator[str]:
    yield f"Setup: {result['setup']} | Title only: {result['title_only']}"
    if model := result["model"]:
        yield (f"Model: {model['id']} | Context: {model['context_length']} | "
               f"Reasoning: {result['reasoning']}")
    for name, scores in (
        ("Overall", result["overall"]), *result["topic_groups"].items(), ("No abstract", result["no_abstract"]),
    ):
        yield (f"{name}: Recall {_percent(scores['recall'])} | Precision {_percent(scores['precision'])} | "
               f"TP/FN/FP/TN {_counts(scores)}")
    for metric, values in result["metrics"].items():
        mean, total = values["mean"], values["total"]
        yield f"{metric}: mean {mean:.2f} | total {total:.2f}" if mean is not None else f"{metric}: n/a"
    yield f"Unparseable: {result['unparseable'] if result['unparseable'] is not None else 'n/a'}"
    passed = "Yes" if result["recall_bar_met"] else "No"
    yield f"Recall bar met: {passed} | Allowed misses: {result['allowed_misses']}"


def screening_report() -> Iterator[str]:
    yield "| Setup | Recall | Precision | TP/FN/FP/TN | No-abstract recall | Mean tokens out | Mean s/paper | Unparseable | Recall bar met |"
    yield "|---|---:|---:|---:|---:|---:|---:|---:|---|"
    for path in sorted(SETUP_RESULTS.glob("*.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        scores = result["overall"]
        metrics = result["metrics"]
        unparseable = result["unparseable"]
        cells = [
            result["setup"], _percent(scores["recall"]), _percent(scores["precision"]),
            _counts(scores), _percent(result["no_abstract"]["recall"]),
            *(f"{metrics[key]['mean']:.2f}" if metrics[key]["mean"] is not None else "n/a"
              for key in ("tokens_out", "seconds")),
            str(unparseable) if unparseable is not None else "n/a",
            "Yes" if result["recall_bar_met"] else "No",
        ]
        yield "| " + " | ".join(cells) + " |"
