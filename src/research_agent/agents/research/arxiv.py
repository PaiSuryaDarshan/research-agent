import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from time import monotonic, sleep
from xml.etree import ElementTree as ET

import httpx

from .dedup import arxiv_id
from .models import normalize_doi
from .queries import normalize_query
from .ranking import STOPWORDS

API_URL = "https://export.arxiv.org/api/query"
ARXIV_CATEGORIES = ("physics.chem-ph", "physics.comp-ph", "cond-mat.mtrl-sci", "cond-mat.soft", "cs.LG")
_TECHNICAL_PHRASES = (
    "machine learned interatomic potentials", "gaussian approximation potentials",
    "gaussian approximation potential", "machine learned potentials", "neural network potentials",
    "interatomic potentials", "interatomic potential", "molecular dynamics",
    "active learning", "deep learning", "energy conservation", "density functional theory",
    "metal organic frameworks", "carbon capture", "solid state battery",
)
NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
logger = logging.getLogger(__name__)


def _search_terms(query: str) -> list[str]:
    words = normalize_query(query).split()
    # Saved MLIP queries may already contain this suffix after being normalized.
    if words and words[-1] in {"mlip", "mlips"}:
        words.pop()
    remaining = " " + " ".join(words) + " "
    phrases = []
    for phrase in _TECHNICAL_PHRASES:
        if f" {phrase} " in remaining:
            phrases.append(phrase)
            remaining = remaining.replace(f" {phrase} ", " ")
    content = dict.fromkeys(
        word for word in remaining.split()
        if len(word) > 2 and word not in STOPWORDS and word != "versus"
    )
    return [*phrases, *sorted(content, key=len, reverse=True)][:3]


@dataclass(frozen=True)
class ArxivHit:
    id: str
    title: str
    authors: list[str]
    published: date
    abstract: str | None
    primary_category: str | None
    journal_doi: str | None

    @property
    def doi(self) -> str:
        return f"10.48550/arxiv.{self.id}"

    @property
    def year(self) -> int:
        return self.published.year


def parse_feed(xml: bytes) -> list[ArxivHit]:
    root = ET.fromstring(xml)
    if root.tag != f"{{{NS['atom']}}}feed":
        raise ValueError("Expected an arXiv Atom feed.")
    hits = []
    for entry in root.findall("atom:entry", NS):
        def field(name: str) -> str:
            return " ".join(entry.findtext(name, default="", namespaces=NS).split())

        identifier = field("atom:id")
        id_ = arxiv_id(identifier)
        if "/api/errors" in identifier:
            raise ValueError("arXiv returned an error entry.")
        title = field("atom:title")
        try:
            published = date.fromisoformat(field("atom:published")[:10])
        except ValueError:
            continue
        if not id_ or not title:
            continue
        category = entry.find("arxiv:primary_category", NS)
        hits.append(ArxivHit(
            id_, title,
            [" ".join(name.text.split()) for name in entry.findall("atom:author/atom:name", NS) if name.text],
            published, field("atom:summary") or None, category.get("term") if category is not None else None,
            normalize_doi(field("arxiv:doi")),
        ))
    return hits


class ArxivClient:
    def __init__(
        self, http: httpx.Client, *,
        clock: Callable[[], float] = monotonic, wait: Callable[[float], None] = sleep,
    ) -> None:
        self._http = http
        self._clock = clock
        self._wait = wait
        self._last_call: float | None = None
        self.calls = 0
        self.failures = 0

    def search(self, query: str, max_results: int = 50) -> list[ArxivHit]:
        terms = _search_terms(query)
        if not terms or max_results <= 0:
            return []
        limit = min(max_results, 50)
        hits = self._request(terms, limit)
        if hits == [] and len(terms) > 1:
            terms.remove(min(terms, key=len))
            hits = self._request(terms, limit)
        return hits or []

    def _request(self, terms: list[str], max_results: int) -> list[ArxivHit] | None:
        search = " AND ".join(f'all:"{term}"' if " " in term else f"all:{term}" for term in terms)
        categories = " OR ".join(f"cat:{category}" for category in ARXIV_CATEGORIES)
        params = {
            "search_query": f"({search}) AND ({categories})",
            "max_results": max_results,
            "sortBy": "relevance",
        }
        for attempt in range(3):
            if self._last_call is not None:
                interval = 3 - (self._clock() - self._last_call)
                if interval > 0:
                    self._wait(interval)
            self._last_call = self._clock()
            self.calls += 1
            try:
                response = self._http.get(API_URL, params=params, follow_redirects=False)
                response.raise_for_status()
                return parse_feed(response.content)[:max_results]
            except httpx.HTTPError as error:
                if attempt == 2:
                    reason = type(error).__name__
                    break
                self._wait(2 ** (attempt + 1))
            except (ET.ParseError, ValueError):
                reason = "invalid Atom response"
                break
        self.failures += 1
        logger.warning("arXiv search failed (%s); continuing with available results.", reason)
        return None
