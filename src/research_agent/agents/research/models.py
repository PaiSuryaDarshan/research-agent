import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

AbstractSource = Literal["openalex", "arxiv", "semantic_scholar", "s2_tldr", "crossref", "none"]
SearchSource = Literal["openalex", "arxiv"]
DEFAULT_SOURCES: tuple[SearchSource, ...] = ("openalex", "arxiv")
DEFAULT_MAX_CANDIDATES = 1000


class SearchKeyword(BaseModel):
    display_name: str
    score: float


class FeedbackQuery(BaseModel):
    query: str
    term: str
    score: float
    source: Literal["keywords", "titles"]
    anchor_appended: bool


class Candidate(BaseModel):
    openalex_id: str
    doi: str | None = None
    title: str
    year: int | None
    type: str | None
    authors: list[str]
    venue: str | None
    cited_by_count: int
    abstract: str | None
    abstract_source: AbstractSource = Field(
        default_factory=lambda data: "openalex" if data["abstract"] else "none"
    )
    referenced_works: list[str]
    found_by: list[str]
    via: list[str] = Field(default_factory=list)
    merged_ids: list[str] = Field(default_factory=list)
    preprint_ids: list[str] = Field(default_factory=list)
    repository_sources: list[str] = Field(default_factory=list)
    source: SearchSource = "openalex"
    primary_category: str | None = None
    arxiv_published: date | None = None
    best_oa_location: dict | None = None
    open_access: dict | None = None
    oa_locations: list[dict] | None = None
    selection_reason: Literal["new_preprint"] | None = None
    search_referenced_works: list[str] | None = None
    graph: float = 0.0
    cites_per_year: float = 0.0
    recency: float = 0.0
    keyword: float = 0.0
    score: float = 0.0
    rank: int = 0
    foundational: bool = False
    foundational_count: int = 0
    keywords: list[SearchKeyword] = Field(default_factory=list, exclude=True)

    @property
    def dedup_key(self) -> tuple[str, str]:
        if self.doi:
            return "doi", self.doi
        return "id", work_id(self.openalex_id)

    @field_validator("doi")
    @classmethod
    def normalize_doi(cls, value: str | None) -> str | None:
        return normalize_doi(value)


class FoundationalPaper(BaseModel):
    count: int
    year: int | None
    title: str


class DiscoveryStats(BaseModel):
    per_query_hits: dict[str, int]
    total_before_dedup: int
    total_after_dedup: int
    duplicates_merged: dict[str, int] = Field(default_factory=lambda: dict.fromkeys(
        ("doi", "openalex", "arxiv", "title"), 0
    ))
    arxiv_hits: dict[str, int] = Field(default_factory=dict)
    arxiv_matched: int = 0
    arxiv_only_kept: int = 0
    new_preprint_slots_used: int = 0
    new_preprint_slots: int = 15
    arxiv_calls: int = 0
    arxiv_failures: int = 0
    arxiv_mapping_failures: int = 0
    api_calls: int
    backward_added: int = 0
    forward_added: int = 0
    kept: int = 0
    foundational_min: int = 3
    foundational_count: int = 0
    foundational_added: int = 0
    top_foundational: list[FoundationalPaper] = Field(default_factory=list)
    abstracts_before: int = 0
    abstracts_after: int = 0
    abstract_sources: dict[AbstractSource, int] = Field(default_factory=dict)
    calls_per_api: dict[str, int] = Field(default_factory=dict)
    abstract_lookup_failures: dict[str, int] = Field(default_factory=dict)
    s2_key_found: bool = Field(default=False, exclude=True)
    excluded_ids: list[str] = Field(default_factory=list, exclude=True)
    excluded_dois: dict[str, str] = Field(default_factory=dict, exclude=True)
    search_work_ids: list[str] = Field(default_factory=list, exclude=True)
    all_candidates: list[Candidate] | None = Field(default=None, exclude=True)
    feedback_queries: list[FeedbackQuery] = Field(default_factory=list, exclude=True)


def normalize_doi(value: str | None) -> str | None:
    if value is None:
        return None
    return re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)+", "", value.strip().lower()) or None


def is_work_id(identifier: str) -> bool:
    return re.fullmatch(r"(?:https?://openalex\.org/)?W[0-9]+/?", identifier, re.I) is not None


def work_id(value: str) -> str:
    if value.startswith("arxiv:"):
        return value.upper()
    return value.rstrip("/").rsplit("/", 1)[-1].upper()
