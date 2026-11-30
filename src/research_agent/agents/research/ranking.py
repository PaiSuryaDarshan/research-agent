import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from math import log1p

from .dedup import search_references
from .models import DEFAULT_MAX_CANDIDATES, Candidate, is_work_id, work_id

RANKING_WEIGHTS = {"graph": 0.35, "cites_per_year": 0.25, "recency": 0.15, "keyword": 0.25}
STOPWORDS = frozenset(
    "a an and are as at be but by for from had has have how in into is it its "
    "no not of on or our so than that the their them then there these they this "
    "those to under up use was were what when where which who why will with you your".split()
)


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.lower())) - STOPWORDS


def _citation_counts(candidates: Sequence[Candidate]) -> tuple[dict[str, int], dict[str, int]]:
    degrees = dict.fromkeys((work_id(candidate.openalex_id) for candidate in candidates), 0)
    search_counts = degrees.copy()
    aliases = {id_: id_ for id_ in degrees}
    for candidate in candidates:
        for alias in candidate.merged_ids:
            if is_work_id(alias):
                aliases.setdefault(work_id(alias), work_id(candidate.openalex_id))
    for candidate in candidates:
        candidate_id = work_id(candidate.openalex_id)
        targets = {aliases.get(work_id(reference)) for reference in candidate.referenced_works}
        search_targets = {aliases.get(work_id(reference)) for reference in search_references(candidate)}
        for target in targets - {None, candidate_id}:
            degrees[target] += 1
            search_counts[target] += target in search_targets
    return degrees, search_counts


def rank_candidates(
    candidates: Sequence[Candidate],
    topic: str,
    queries: Sequence[str],
    current_year: int,
    max_candidates: int | None = DEFAULT_MAX_CANDIDATES,
    *,
    foundational_min: int = 3,
) -> list[Candidate]:
    degrees, search_counts = _citation_counts(candidates)
    max_degree = log1p(max(degrees.values(), default=0)) or 1.0
    citation_rates = [
        log1p(max(0, work.cited_by_count) / max(1, current_year - work.year + 1))
        if work.year is not None else 0.0
        for work in candidates
    ]
    max_rate = max(citation_rates, default=0.0) or 1.0
    oldest = min([current_year, *(work.year for work in candidates if work.year is not None)])
    year_span = current_year - oldest
    terms = _terms(" ".join([topic, *queries]))
    scored = []
    for work, rate in zip(candidates, citation_rates, strict=True):
        id_ = work_id(work.openalex_id)
        text_terms = _terms(f"{work.title} {work.abstract or ''}")
        components = {
            "graph": log1p(degrees[id_]) / max_degree,
            "cites_per_year": rate / max_rate,
            "recency": (
                min(1.0, (work.year - oldest) / year_span) if year_span else 1.0
            ) if work.year is not None else 0.0,
            "keyword": len(terms & text_terms) / len(terms) if terms else 0.0,
        }
        score = sum(weight * components[name] for name, weight in RANKING_WEIGHTS.items())
        count = search_counts[id_]
        scored.append(work.model_copy(update={
            **components, "score": score, "foundational": count >= foundational_min,
            "foundational_count": count,
        }))

    scored.sort(key=lambda work: work.score, reverse=True)
    ranked = [
        work.model_copy(update={"rank": rank})
        for rank, work in enumerate(scored, start=1)
    ]
    return ranked if max_candidates is None else cut_candidates(ranked, max_candidates)


def cut_candidates(
    ranked: Sequence[Candidate], max_candidates: int, *,
    new_preprint_slots: int = 15, today: date | None = None,
) -> list[Candidate]:
    today = today or datetime.now(UTC).date()
    cutoff = today.replace(year=today.year - 2, day=28 if (today.month, today.day) == (2, 29) else today.day)
    eligible = [
        work for work in ranked
        if work.rank > max_candidates and not work.foundational and work.source == "arxiv"
        and work.arxiv_published is not None and cutoff <= work.arxiv_published <= today
    ]
    reserved = {
        work.rank for work in sorted(eligible, key=lambda work: (-work.keyword, work.rank))[:new_preprint_slots]
    }
    return [
        work.model_copy(update={"selection_reason": "new_preprint"}) if work.rank in reserved else work
        for work in ranked if work.rank <= max_candidates or work.foundational or work.rank in reserved
    ]
