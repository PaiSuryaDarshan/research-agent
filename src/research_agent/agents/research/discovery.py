import json
import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, get_args
from unicodedata import normalize

import httpx
from dotenv import dotenv_values

from .abstracts import AbstractLookup
from .arxiv import ArxivClient, ArxivHit
from .dedup import deduplicate
from .expansion import backward, forward
from .feedback import feedback_queries
from .models import (
    DEFAULT_MAX_CANDIDATES, DEFAULT_SOURCES, AbstractSource, Candidate, DiscoveryStats, FoundationalPaper,
    SearchSource, normalize_doi, work_id,
)
from .openalex import OpenAlexClient, OpenAlexError, is_work_id, openalex_key
from .queries import QueryDetail, validated_phrases
from .ranking import RANKING_WEIGHTS, cut_candidates, rank_candidates

logger = logging.getLogger(__name__)


def discover(
    topic: str,
    queries: Sequence[str],
    max_per_query: int,
    *,
    client: OpenAlexClient | None = None,
    expand: bool = True,
    top_k: int = 5,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    fill_abstracts: bool = True,
    abstract_lookup: AbstractLookup | None = None,
    exclude: Sequence[str] = (),
    foundational_min: int | None = None,
    feedback_anchor: str | None = None,
    sources: Sequence[SearchSource] = DEFAULT_SOURCES,
    arxiv_client: ArxivClient | None = None,
    arxiv_query_phrases: Mapping[str, Sequence[str]] | None = None,
    new_preprint_slots: int = 15,
) -> tuple[list[Candidate], DiscoveryStats]:
    queries = list(queries) or [topic]
    if max_per_query < 1:
        raise ValueError("max_per_query must be at least 1.")
    if top_k < 0:
        raise ValueError("top_k must be non-negative.")
    if max_candidates < 1:
        raise ValueError("max_candidates must be at least 1.")
    if new_preprint_slots < 0:
        raise ValueError("new_preprint_slots must be non-negative.")
    if not sources or set(sources) - set(DEFAULT_SOURCES):
        raise ValueError("sources must contain openalex, arxiv, or both.")
    if foundational_min is not None and foundational_min < 1:
        raise ValueError("--foundational-min must be at least 1.")
    excluded_ids: set[str] = set()
    dois: set[str] = set()
    for identifier in exclude:
        identifier = identifier.strip()
        if is_work_id(identifier):
            excluded_ids.add(work_id(identifier))
        elif (doi := normalize_doi(identifier)) and re.fullmatch(r"10\.[0-9]+/\S+", doi):
            dois.add(doi)
        else:
            raise ValueError("--exclude requires a DOI or an OpenAlex work ID such as W123.")
    settings = dotenv_values(Path(".env"), interpolate=False)
    s2_key = (settings.get("SEMANTIC_SCHOLAR_API_KEY") or "").strip()
    with ExitStack() as stack:
        if client is None and ("openalex" in sources or getenv("OPENALEX_API_KEY") or settings.get("OPENALEX_API_KEY")):
            key = openalex_key(settings)
            http = stack.enter_context(httpx.Client(timeout=30.0))
            client = OpenAlexClient(http, key)
        if "arxiv" not in sources:
            arxiv_client = None
        elif arxiv_client is None:
            http = stack.enter_context(httpx.Client(timeout=15.0, headers={"User-Agent": "research-agent/0.1"}))
            arxiv_client = ArxivClient(http)
        ranked, stats = _collect(
            client, topic, queries, max_per_query, expand, top_k, max_candidates, excluded_ids, dois,
            foundational_min, feedback_anchor, "openalex" in sources, arxiv_client, new_preprint_slots,
            arxiv_query_phrases or {},
        )

    stats.s2_key_found = bool(s2_key)
    stats.abstracts_before = sum(bool(candidate.abstract) for candidate in ranked)
    stats.calls_per_api = {"openalex": stats.api_calls, "semantic_scholar": 0, "crossref": 0}
    if arxiv_client is not None:
        stats.calls_per_api["arxiv"] = stats.arxiv_calls
    if fill_abstracts and any(candidate.doi and not candidate.abstract for candidate in ranked):
        if abstract_lookup is None:
            with httpx.Client(timeout=15.0, headers={"User-Agent": "research-agent/0.1"}) as http:
                abstract_lookup = AbstractLookup(
                    http, http, s2_key=s2_key,
                    email=getenv("OPENALEX_EMAIL") or settings.get("OPENALEX_EMAIL"),
                )
                _fill_abstracts(ranked, stats, abstract_lookup)
        else:
            _fill_abstracts(ranked, stats, abstract_lookup)
    stats.abstracts_after = sum(bool(candidate.abstract) for candidate in ranked)
    counts = Counter(candidate.abstract_source for candidate in ranked)
    stats.abstract_sources = {source: counts[source] for source in get_args(AbstractSource)}
    return ranked, stats


def _fill_abstracts(
    candidates: Sequence[Candidate], stats: DiscoveryStats, lookup: AbstractLookup
) -> None:
    initial_calls = lookup.calls.copy()
    initial_failures = lookup.failures.copy()
    lookup.fill_from_s2(candidates)
    lookup.fill_from_crossref(candidates)
    stats.calls_per_api.update({api: calls - initial_calls[api] for api, calls in lookup.calls.items()})
    stats.abstract_lookup_failures = {
        api: failures - initial_failures[api] for api, failures in lookup.failures.items()
        if failures > initial_failures[api]
    }


def _search_queries(
    client: OpenAlexClient,
    queries: Sequence[str],
    max_per_query: int,
    excluded_ids: set[str],
    excluded_dois: set[str],
    hits: dict[str, int],
) -> list[Candidate]:
    search_results = []
    for query in queries:
        results = [
            work for work in client.search(query, max_per_query)
            if work_id(work.openalex_id) not in excluded_ids and work.doi not in excluded_dois
        ]
        hits[query] = hits.get(query, 0) + len(results)
        search_results.extend(results)
    return search_results


def _map_preprints(
    hits: Sequence[tuple[str, ArxivHit]], client: OpenAlexClient | None,
    excluded_ids: set[str], excluded_dois: set[str],
) -> tuple[list[Candidate], int, int]:
    dois = list(dict.fromkeys(doi for _, hit in hits for doi in (hit.doi, hit.journal_doi) if doi))
    by_doi: dict[str, Candidate] = {}
    failures = 0
    if client is not None:
        for start in range(0, len(dois), 50):
            try:
                works = client.lookup_dois(dois[start:start + 50])
            except OpenAlexError as error:
                logger.warning("OpenAlex arXiv mapping failed (%s); retaining unmapped preprints.", error)
                failures += 1
                continue
            for work in sorted(works, key=lambda work: -work.cited_by_count):
                if work.doi:
                    by_doi.setdefault(work.doi, work)

    candidates = []
    matched = 0
    for query, hit in hits:
        matches = [by_doi[doi] for doi in dict.fromkeys((hit.journal_doi, hit.doi)) if doi in by_doi]
        if {hit.doi, hit.journal_doi} & excluded_dois or any(
            work_id(work.openalex_id) in excluded_ids for work in matches
        ):
            continue
        preprint = Candidate(
            openalex_id=f"arxiv:{hit.id}", doi=hit.doi, title=hit.title, authors=hit.authors,
            year=hit.year, type="preprint", venue="arXiv", cited_by_count=0, abstract=hit.abstract,
            abstract_source="arxiv" if hit.abstract else "none", referenced_works=[], source="arxiv",
            found_by=[query], via=[f"search:{query}", f"arxiv:{hit.id}"],
            preprint_ids=[hit.id], merged_ids=[hit.journal_doi] if hit.journal_doi else [],
            primary_category=hit.primary_category, arxiv_published=hit.published,
        )
        if matches:
            # Include both DOI matches so the published record keeps the preprint's citation links.
            merged, _ = deduplicate([preprint, *(
                work.model_copy(update={"via": [f"search:{query}"]}) for work in matches
            )])
            preprint, = merged
            matched += 1
        candidates.append(preprint)
    return candidates, matched, failures


def _collect(
    client: OpenAlexClient | None,
    topic: str,
    queries: Sequence[str],
    max_per_query: int,
    expand: bool,
    top_k: int,
    max_candidates: int,
    excluded_ids: set[str],
    dois: set[str],
    foundational_min: int | None,
    feedback_anchor: str | None,
    search_openalex: bool,
    arxiv: ArxivClient | None,
    new_preprint_slots: int,
    arxiv_query_phrases: Mapping[str, Sequence[str]],
) -> tuple[list[Candidate], DiscoveryStats]:
    hits: dict[str, int] = {}
    initial_calls = client.api_calls if client else 0
    initial_arxiv_calls = arxiv.calls if arxiv else 0
    initial_arxiv_failures = arxiv.failures if arxiv else 0
    excluded_dois = {doi: client.resolve_doi(doi) for doi in sorted(dois)} if client else {}
    excluded_ids = excluded_ids.union(excluded_dois.values())
    search_results = (
        _search_queries(client, queries, max_per_query, excluded_ids, dois, hits)
        if client and search_openalex else []
    )
    feedback = feedback_queries(search_results, queries, feedback_anchor) if feedback_anchor else []
    extra_queries = [item.query for item in feedback]
    if client and search_openalex:
        search_results.extend(_search_queries(client, extra_queries, max_per_query, excluded_ids, dois, hits))
    arxiv_hits: dict[str, int] = {}
    preprints = []
    if arxiv is not None:
        phrases_by_query = dict(arxiv_query_phrases)
        phrases_by_query.update((item.query, validated_phrases([item.term], item.query)) for item in feedback)
        for query in [*queries, *extra_queries]:
            results = arxiv.search(query, max_per_query, phrases=phrases_by_query.get(query, ()))
            arxiv_hits[query] = arxiv_hits.get(query, 0) + len(results)
            preprints.extend((query, hit) for hit in results if not {hit.doi, hit.journal_doi} & dois)
    arxiv_results, arxiv_matched, mapping_failures = _map_preprints(preprints, client, excluded_ids, dois)
    search_results.extend(arxiv_results)
    graph_seeds = [work for work in search_results if work.source == "openalex"]

    if foundational_min is None:
        # Integer ceiling of six percent of eligible, pre-deduplication search hits.
        foundational_min = max(3, (6 * len(graph_seeds) + 99) // 100)
    today = datetime.now(UTC).date()
    references = backward(graph_seeds, client, excluded_ids=excluded_ids) if expand and client else []
    if expand and client:
        seeds, _ = deduplicate(graph_seeds)
        citers = forward(seeds, client, top_k, today=today)
    else:
        citers = []
    references = [work for work in references if work_id(work.openalex_id) not in excluded_ids and work.doi not in dois]
    citers = [work for work in citers if work_id(work.openalex_id) not in excluded_ids and work.doi not in dois]
    candidates, duplicates_merged = deduplicate([*search_results, *references, *citers])
    # Attribute each surviving paper to the earliest discovery route that found it.
    routes = Counter(work.via[0].split(":", 1)[0] for work in candidates if work.via)
    pool = rank_candidates(
        candidates, topic, [*queries, *extra_queries], today.year,
        max_candidates=None, foundational_min=foundational_min,
    )
    kept = cut_candidates(pool, max_candidates, new_preprint_slots=new_preprint_slots, today=today)
    reserved = {work.rank: work for work in kept if work.selection_reason == "new_preprint"}
    pool = [reserved.get(work.rank, work) for work in pool]
    ranked = [work.model_copy() for work in kept]
    foundational = sorted(
        (work for work in pool if work.foundational), key=lambda work: -work.foundational_count
    )
    return ranked, DiscoveryStats(
        per_query_hits=hits,
        total_before_dedup=len(search_results) + len(references) + len(citers),
        total_after_dedup=len(candidates),
        duplicates_merged=duplicates_merged,
        api_calls=client.api_calls - initial_calls if client else 0,
        arxiv_hits=arxiv_hits,
        arxiv_matched=arxiv_matched,
        arxiv_only_kept=sum(work.source == "arxiv" for work in kept),
        new_preprint_slots_used=len(reserved),
        new_preprint_slots=new_preprint_slots,
        arxiv_calls=arxiv.calls - initial_arxiv_calls if arxiv else 0,
        arxiv_failures=arxiv.failures - initial_arxiv_failures if arxiv else 0,
        arxiv_mapping_failures=mapping_failures,
        backward_added=routes["ref_of"],
        forward_added=routes["cites"],
        kept=len(ranked),
        foundational_min=foundational_min,
        foundational_count=len(foundational),
        foundational_added=sum(work.rank > max_candidates for work in foundational),
        top_foundational=[
            FoundationalPaper(count=work.foundational_count, year=work.year, title=work.title)
            for work in foundational[:15]
        ],
        excluded_ids=sorted(excluded_ids),
        excluded_dois=excluded_dois,
        search_work_ids=list(dict.fromkeys(
            work_id(id_) for work in graph_seeds for id_ in [work.openalex_id, *work.merged_ids] if is_work_id(id_)
        )),
        all_candidates=pool,
        feedback_queries=feedback,
    )


def save_run(
    topic: str,
    queries: Sequence[str],
    max_per_query: int,
    candidates: Sequence[Candidate],
    stats: DiscoveryStats,
    *,
    runs_dir: Path = Path("data/runs"),
    questions: Sequence[str] = (),
    query_source: Literal["auto", "manual"] = "manual",
    anchor: str | None = None,
    query_details: Sequence[QueryDetail] = (),
) -> Path:
    now = datetime.now(UTC)
    ascii_topic = normalize("NFKD", topic).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_topic.lower()).strip("-")[:80].rstrip("-")
    slug = slug or "topic"
    metadata = {
        "topic": topic,
        "queries": [*(list(queries) or [topic]), *(item.query for item in stats.feedback_queries)],
        "questions": list(questions),
        "query_source": query_source,
        "anchor": anchor,
        "query_details": [*query_details, *(
            {"query": item.query, "branch": "feedback", "anchor_appended": item.anchor_appended}
            for item in stats.feedback_queries
        )],
        "feedback_queries": [item.model_dump() for item in stats.feedback_queries],
        "max_per_query": max_per_query,
        "excluded_ids": stats.excluded_ids,
        "excluded_dois": stats.excluded_dois,
        "search_work_ids": stats.search_work_ids,
        "stats": stats.model_dump(),
        "ranking_weights": RANKING_WEIGHTS,
        "timestamp": now.isoformat(),
    }
    runs_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=runs_dir) as temporary:
        staging = Path(temporary) / "run"
        staging.mkdir()
        (staging / "run.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        _write_candidates(staging / "candidates.jsonl", candidates)
        if stats.all_candidates is not None:
            _write_candidates(staging / "all_candidates.jsonl", stats.all_candidates)
        folder_time = now
        while True:
            destination = runs_dir / f"{folder_time:%Y%m%d-%H%M%S}_{slug}"
            try:
                return staging.rename(destination)
            except OSError:
                if not destination.exists():
                    raise
                folder_time += timedelta(seconds=1)


def _write_candidates(path: Path, candidates: Sequence[Candidate]) -> None:
    with path.open("w", encoding="utf-8") as output:
        for candidate in candidates:
            output.write(candidate.model_dump_json() + "\n")
