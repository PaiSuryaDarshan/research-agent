import csv
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, Field, field_validator

from research_agent.agents.research.models import Candidate, is_work_id, normalize_doi, work_id
from research_agent.agents.research.openalex import OpenAlexClient
from research_agent.agents.research.ranking import cut_candidates

TITLE_FIELDS = "id,doi,display_name,publication_year,cited_by_count"


class RunWork(BaseModel):
    openalex_id: str
    doi: str | None = None
    merged_ids: list[str] = Field(default_factory=list)
    rank: int | None = None
    found_by: list[str] = []
    via: list[str] = []
    graph: float = 0.0
    cites_per_year: float = 0.0
    recency: float = 0.0
    keyword: float = 0.0
    foundational: bool = False
    source: str = "openalex"
    arxiv_published: date | None = None

    _normalize_doi = field_validator("doi")(normalize_doi)


@dataclass
class ReferenceRow:
    id: str
    year: int | None
    title: str
    cited_by_count: int
    found_in_candidates: bool
    found_in_kept: bool | None
    rank: int | None
    found_in_pool: bool | None
    pool_work: RunWork | None
    screening_reason: str | None
    stage: str


class RecallResult(BaseModel):
    reference_id: str
    n_references: int
    recall_pool: float | None
    recall_candidates: float | None
    recall_kept: float | None
    leakage: bool
    reference_in_pool: bool
    reference_in_candidates: bool
    reference_in_search: bool | None
    api_calls: int
    loss_attribution: dict[str, dict[str, int | float | None]]
    cut_references: list[ReferenceRow] = Field(exclude=True)
    pool_missed: list[ReferenceRow] = Field(exclude=True)
    screening_dropped: list[ReferenceRow] = Field(exclude=True)


class RunIndex:
    def __init__(self, entries: Sequence[RunWork]) -> None:
        self._ids = {work_id(item.openalex_id): item for item in entries}
        self._dois = {item.doi: item for item in entries if item.doi}
        for item in entries:
            for identifier in item.merged_ids:
                if is_work_id(identifier):
                    self._ids.setdefault(work_id(identifier), item)
                elif doi := normalize_doi(identifier):
                    self._dois.setdefault(doi, item)

    def find(self, id_: str, doi: str | None) -> RunWork | None:
        return self._ids.get(id_) or self._dois.get(doi)


def _read_works(path: Path) -> list[RunWork]:
    with path.open(encoding="utf-8") as file:
        return [RunWork.model_validate_json(line) for line in file if line.strip()]


def _titles(client: OpenAlexClient, ids: Sequence[str]) -> dict[str, Candidate]:
    titles = {}
    for offset in range(0, len(ids), 50):
        batch = client.lookup(ids[offset:offset + 50], select=TITLE_FIELDS)
        titles.update((work_id(item.openalex_id), item) for item in batch)
    return titles


def _share(count: int, total: int) -> float | None:
    return count / total if total else None


def _write_report(path: Path, rows: Sequence[ReferenceRow]) -> None:
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow([
            "id", "year", "title", "found_in_candidates", "found_in_kept", "rank", "found_in_pool", "pool_rank", "stage",
        ])
        for row in rows:
            writer.writerow([
                row.id, row.year, row.title, row.found_in_candidates, row.found_in_kept, row.rank,
                row.found_in_pool, row.pool_work.rank if row.pool_work else None, row.stage,
            ])


def _excluded_reasons(path: Path) -> dict[int, str]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as file:
        return {int(row["rank"]): row["reason"] for row in csv.DictReader(file)}


def _write_json(path: Path, data: dict) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as staged:
        staged_path = Path(staged.name)
    try:
        staged_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        staged_path.replace(path)
    finally:
        staged_path.unlink(missing_ok=True)


def _reference_key(reference: str) -> str:
    reference = reference.strip()
    return work_id(reference) if is_work_id(reference) else normalize_doi(reference) or reference


def cap_recall(folder: Path, reference: str, cap: int) -> dict:
    if cap < 1:
        raise ValueError("--cap must be at least 1.")
    summary_path = folder / "recall_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    entry = next((row for row in summary["references"].values() if _reference_key(reference) in row["identifiers"]), None)
    if entry is None:
        raise ValueError("No saved recall baseline for this reference.")
    pool = [work for work in _read_works(folder / "all_candidates.jsonl") if work.rank is not None]
    metadata = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    day = datetime.fromisoformat(metadata["timestamp"]).date() if metadata.get("timestamp") else None
    # RunWork carries the same selection fields used by the production cutoff.
    kept = cut_candidates(pool, cap, today=day,
                          new_preprint_slots=metadata.get("stats", {}).get("new_preprint_slots", 15))
    ranks = {work.rank for work in kept}
    found = sum(row["pool_rank"] in ranks for row in entry["rows"])
    result = {"cap": cap, "found": found, "n_references": entry["n_references"],
              "recall_candidates": _share(found, entry["n_references"]), "api_calls": 0}
    entry.setdefault("caps", {})[str(cap)] = result
    _write_json(summary_path, summary)
    return result


def measure_recall(
    folder: Path, reference: str, client: OpenAlexClient
) -> tuple[RecallResult, list[ReferenceRow]]:
    metadata_path = folder / "run.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    candidates = _read_works(folder / "candidates.jsonl")
    screened = folder / "screened.jsonl"
    kept = RunIndex(_read_works(screened)) if screened.exists() else None
    pool_path = folder / "all_candidates.jsonl"
    pool_entries = _read_works(pool_path) if pool_path.exists() else None
    pool = RunIndex(pool_entries) if pool_entries is not None else None
    exclusions = folder / "screening_excluded.csv"
    reasons = _excluded_reasons(exclusions)
    indexed = RunIndex(candidates)

    initial_calls = client.api_calls
    review = client.reference(reference)
    reference_id = work_id(review.openalex_id)
    ids = list(dict.fromkeys(work_id(id_) for id_ in review.referenced_works))
    titles = _titles(client, ids)
    rows = []
    for id_ in ids:
        details = titles.get(id_)
        doi = details.doi if details else None
        candidate = indexed.find(id_, doi)
        kept_work = kept.find(id_, doi) if kept is not None else None
        pool_work = pool.find(id_, doi) if pool is not None else None
        ranked = candidate or kept_work
        if candidate is not None:
            dropped = kept is not None and kept_work is None and (candidate.rank in reasons or not exclusions.exists())
            stage = "dropped_by_screening" if dropped else "found_in_candidates"
        elif pool_work is not None:
            stage = "cut_by_ranking"
        else:
            stage = "not_found" if pool is not None else "pool_unknown"
        rows.append(ReferenceRow(
            id=id_,
            year=details.year if details else None,
            title=details.title if details else "[Metadata unavailable]",
            cited_by_count=details.cited_by_count if details else 0,
            found_in_candidates=candidate is not None,
            found_in_kept=(kept_work is not None) if kept is not None else None,
            rank=ranked.rank if ranked else None,
            found_in_pool=(pool_work is not None) if pool is not None else None,
            pool_work=pool_work,
            screening_reason=reasons.get(candidate.rank) if candidate and kept_work is None else None,
            stage=stage,
        ))

    reference_candidate = indexed.find(reference_id, review.doi)
    reference_pool = pool.find(reference_id, review.doi) if pool is not None else None
    # Older runs have only provenance from candidates that survived the ranking cutoff.
    in_search = None
    if "search_work_ids" in metadata:
        in_search = reference_id in metadata["search_work_ids"]
    reference_entry = reference_candidate or reference_pool
    if (reference_entry and reference_entry.found_by) or any(
        tag in candidate.via
        for candidate in (pool_entries if pool_entries is not None else candidates)
        for tag in (f"ref_of:{reference_id}", f"cites:{reference_id}")
    ):
        in_search = True

    cut_references = sorted(
        (row for row in rows if row.found_in_pool and not row.found_in_candidates),
        key=lambda row: -row.cited_by_count,
    )
    stage_counts = Counter(row.stage for row in rows)
    loss = {
        stage: {"count": stage_counts[stage], "share": _share(stage_counts[stage], len(rows))}
        for stage in ("found_in_candidates", "cut_by_ranking", "dropped_by_screening", "not_found", "pool_unknown")
    }
    result = RecallResult(
        reference_id=reference_id,
        n_references=len(rows),
        recall_pool=_share(sum(row.found_in_pool is True for row in rows), len(rows)) if pool is not None else None,
        recall_candidates=_share(sum(row.found_in_candidates for row in rows), len(rows)),
        recall_kept=_share(sum(row.found_in_kept is True for row in rows), len(rows)) if kept is not None else None,
        leakage=reference_candidate is not None or reference_pool is not None or in_search is True,
        reference_in_pool=reference_pool is not None,
        reference_in_candidates=reference_candidate is not None,
        reference_in_search=in_search,
        api_calls=client.api_calls - initial_calls,
        loss_attribution=loss,
        cut_references=cut_references[:10],
        pool_missed=sorted(
            (row for row in rows if row.found_in_pool is False), key=lambda row: -row.cited_by_count,
        )[:10],
        screening_dropped=[row for row in rows if row.screening_reason is not None],
    )
    _write_report(folder / f"recall_{reference_id}.csv", rows)
    metadata["recall"] = result.model_dump()
    metadata.setdefault("recalls", {})[reference_id] = metadata["recall"]
    summary_path = folder / "recall_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {"references": {}}
    summary["references"][reference_id] = result.model_dump() | {
        "identifiers": list(dict.fromkeys(key for key in (reference_id, _reference_key(reference), review.doi) if key)),
        "rows": [{"id": row.id, "stage": row.stage, "pool_rank": row.pool_work.rank if row.pool_work else None}
                 for row in rows],
    }
    _write_json(summary_path, summary)
    _write_json(metadata_path, metadata)
    missed = sorted((row for row in rows if not row.found_in_candidates), key=lambda row: -row.cited_by_count)
    return result, missed[:10]
