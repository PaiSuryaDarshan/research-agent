import re
from collections.abc import Sequence
from unicodedata import category, normalize

from .models import Candidate, is_work_id, normalize_doi, work_id

_ARXIV_PREFIX = re.compile(r"^(?:10\.48550/arxiv\.|arxiv:\s*|https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/)")
_ARXIV_NUMBER = re.compile(r"([0-9]{4}\.[0-9]{4,5}|[a-z][a-z.\-]*/[0-9]{7})(?:v[0-9]+)?(?:\.pdf)?")


def arxiv_id(value: str, *, allow_bare: bool = False) -> str | None:
    value = (normalize_doi(value) or "").split("?", 1)[0].split("#", 1)[0].rstrip("/")
    prefix = _ARXIV_PREFIX.match(value)
    if prefix:
        value = value[prefix.end():]
    elif not allow_bare:
        return None
    number = _ARXIV_NUMBER.fullmatch(value)
    return number.group(1) if number else None


def _doi(value: str) -> str | None:
    doi = normalize_doi(value)
    return doi if doi and re.match(r"10\.\d+/\S", doi) else None


def _title_key(work: Candidate) -> tuple[str, str] | None:
    if work.year is None or not work.authors or work.title == "[Untitled]":
        return None
    title = "".join(
        char for char in normalize("NFKC", work.title).casefold()
        if not char.isspace() and not category(char).startswith("P")
    )
    author = normalize("NFKC", work.authors[0]).casefold().strip()
    if not author:
        return None
    surname = author.split(",", 1)[0] if "," in author else author.rsplit(maxsplit=1)[-1]
    surname = "".join(char for char in surname if char.isalnum())
    return (title, surname) if title and surname else None


def _preprints(work: Candidate) -> list[str]:
    return list(dict.fromkeys(
        identifier for value, bare in [
            (work.doi or "", False), (work.openalex_id, False),
            *((alias, False) for alias in work.merged_ids),
            *((preprint, True) for preprint in work.preprint_ids),
        ]
        if (identifier := arxiv_id(value, allow_bare=bare))
    ))


def search_references(work: Candidate) -> list[str]:
    if work.search_referenced_works is not None:
        return work.search_referenced_works
    return work.referenced_works if any(tag.startswith("search:") for tag in work.via) else []


def _preference(work: Candidate) -> tuple[bool, bool, int, bool]:
    doi = normalize_doi(work.doi)
    return (
        work.source == "openalex", bool(doi and not doi.startswith("10.48550/arxiv.")),
        work.cited_by_count, bool(work.abstract),
    )


def _merge(works: list[Candidate]) -> Candidate:
    best = max(works, key=_preference)
    abstract = best if best.abstract else next((work for work in works if work.abstract), best)
    best_id, best_doi = work_id(best.openalex_id), normalize_doi(best.doi)
    aliases = {}
    for work in works:
        for value in [work.openalex_id, work.doi or "", *work.merged_ids]:
            if is_work_id(value) and work_id(value) != best_id:
                aliases.setdefault(("openalex", work_id(value)), value)
            elif (doi := _doi(value)) and doi != best_doi:
                aliases.setdefault(("doi", doi), doi)
    updates = {
        "merged_ids": list(aliases.values()),
        "preprint_ids": list(dict.fromkeys(id_ for work in works for id_ in _preprints(work))),
    }
    if len(works) > 1:
        updates.update(
            found_by=list(dict.fromkeys(query for work in works for query in work.found_by)),
            via=list(dict.fromkeys(tag for work in works for tag in work.via)),
            referenced_works=list(dict.fromkeys(ref for work in works for ref in work.referenced_works)),
            search_referenced_works=list(dict.fromkeys(ref for work in works for ref in search_references(work))),
            abstract=abstract.abstract,
            abstract_source=abstract.abstract_source,
            primary_category=next((work.primary_category for work in works if work.primary_category), None),
            arxiv_published=next((work.arxiv_published for work in works if work.arxiv_published), None),
            repository_sources=list(dict.fromkeys(name for work in works for name in work.repository_sources)),
        )
    return best.model_copy(update=updates)


def deduplicate(candidates: Sequence[Candidate]) -> tuple[list[Candidate], dict[str, int]]:
    """Join duplicate records in rule order and count each removed record once."""
    counts = dict.fromkeys(("doi", "openalex", "arxiv", "title"), 0)
    parents = list(range(len(candidates)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def join(left: int, right: int, rule: str) -> None:
        left, right = root(left), root(right)
        if left != right:
            parents[right] = left
            counts[rule] += 1

    for rule in ("doi", "openalex", "arxiv"):
        seen = {}
        for index, work in enumerate(candidates):
            if rule == "doi":
                keys = [doi for value in [work.doi or "", *work.merged_ids] if (doi := _doi(value))]
            elif rule == "openalex":
                keys = [work_id(value) for value in [work.openalex_id, *work.merged_ids] if is_work_id(value)]
            else:
                keys = _preprints(work)
            for key in keys:
                join(seen.setdefault(key, index), index, rule)

    titles: dict[tuple[str, str, int], int] = {}
    for index, work in enumerate(candidates):
        key = _title_key(work)
        if key is None or work.year is None:
            continue
        for year in range(work.year - 2, work.year + 3):
            if (match := titles.get((*key, year))) is not None:
                join(match, index, "title")
        titles.setdefault((*key, work.year), index)

    groups: dict[int, list[Candidate]] = {}
    for index, work in enumerate(candidates):
        groups.setdefault(root(index), []).append(work)
    return [_merge(works) for works in groups.values()], counts
