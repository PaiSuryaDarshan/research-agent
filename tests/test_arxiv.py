import json
import sys
from datetime import UTC, datetime, timedelta
from io import BytesIO, TextIOWrapper
from pathlib import Path
from xml.sax.saxutils import escape

import httpx
import pytest

from research_agent.agents.research.arxiv import API_URL, ArxivClient, parse_feed
from research_agent.agents.research.discovery import discover, save_run
from research_agent.agents.research.openalex import OpenAlexClient
from research_agent.cli import main


def entry(identifier, title, *, doi=None, published=None):
    published = published or datetime.now(UTC).date()
    journal = f"<arxiv:doi>{escape(doi)}</arxiv:doi>" if doi else ""
    return f"""<entry>
      <id>https://arxiv.org/abs/{identifier}</id>
      <title>{escape(title)}</title>
      <published>{published}T12:00:00Z</published>
      <author><name>Alex Researcher</name></author>
      <author><name>Blair Author</name></author>
      <summary>A test   abstract.</summary>
      <arxiv:primary_category term="physics.chem-ph"/>
      {journal}
    </entry>"""


def atom(*entries):
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">'
        + "".join(entries) + "</feed>"
    ).encode()


def work(number, **fields):
    return {"id": f"https://openalex.org/W{number}", "display_name": "Metal framework", **fields}


class Clock:
    now = 0.0

    def read(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds


def test_atom_parses_versionless_id_and_metadata():
    hit, = parse_feed(atom(entry("2401.12345v7", "Metal &\n framework", doi="https://doi.org/10.1234/TEST")))
    assert hit.id == "2401.12345"
    assert hit.doi == "10.48550/arxiv.2401.12345"
    assert hit.title == "Metal & framework"
    assert hit.authors == ["Alex Researcher", "Blair Author"]
    assert hit.year == datetime.now(UTC).year
    assert hit.abstract == "A test abstract."
    assert hit.primary_category == "physics.chem-ph"
    assert hit.journal_doi == "10.1234/test"


def test_arxiv_requests_are_rate_limited_even_on_retry():
    clock = Clock()
    times = []

    def handler(request):
        assert str(request.url).startswith(API_URL)
        assert request.url.params["max_results"] == "50"
        times.append(clock.now)
        return httpx.Response(503) if len(times) < 3 else httpx.Response(200, content=atom())

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        arxiv = ArxivClient(http, clock=clock.read, wait=clock.wait)
        assert arxiv.search("framework") == []
        assert arxiv.search("adsorption") == []
    assert times == [0, 3, 7, 10]
    assert (arxiv.calls, arxiv.failures) == (4, 0)


def test_arxiv_phrases_categories_and_top_50():
    def handler(request):
        assert request.url.params["search_query"] == (
            '(all:"interatomic potentials" AND all:"active learning" AND all:workflow) AND '
            "(cat:physics.chem-ph OR cat:physics.comp-ph OR cat:cond-mat.mtrl-sci OR cat:cond-mat.soft OR cat:cs.LG)"
        )
        assert request.url.params["sortBy"] == "relevance"
        assert request.url.params["max_results"] == "50"
        return httpx.Response(200, content=atom(*(entry(f"2401.{i:05d}", f"Paper {i}") for i in range(55))))

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        arxiv = ArxivClient(http)
        hits = arxiv.search(
            "active learning workflow for training interatomic potentials MLIPs", 100,
            phrases=["interatomic potentials", "active learning"],
        )
    assert [hit.title for hit in hits] == [f"Paper {i}" for i in range(50)]
    assert arxiv.calls == 1


def test_arxiv_empty_feed_relaxes_shortest_term_once():
    clock = Clock()
    requests = []

    def handler(request):
        requests.append((clock.now, request.url.params["search_query"].split(") AND (cat:", 1)[0]))
        return httpx.Response(200, content=atom())

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        arxiv = ArxivClient(http, clock=clock.read, wait=clock.wait)
        assert arxiv.search(
            "interatomic potentials for molecular dynamics drift",
            phrases=["interatomic potentials", "molecular dynamics"],
        ) == []
    assert requests == [
        (0, '(all:"interatomic potentials" AND all:"molecular dynamics" AND all:drift'),
        (3, '(all:"interatomic potentials" AND all:"molecular dynamics"'),
    ]
    assert arxiv.failures == 0


def test_arxiv_does_not_infer_phrases_from_a_fixed_vocabulary():
    queries = []

    def handler(request):
        queries.append(request.url.params["search_query"])
        return httpx.Response(200, content=atom(entry("2401.12345", "Test paper")))

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        ArxivClient(http).search("Interatomic potentials for molecular dynamics MLIPs")
    assert queries[0].startswith("(all:interatomic AND all:potentials AND all:molecular) AND (cat:")


def test_discovery_maps_dois_and_reserves_recent_unmatched_paper(tmp_path):
    old = datetime.now(UTC).date() - timedelta(days=800)
    feed = atom(
        entry("2401.11111v2", "Source arXiv title", doi="10.1234/journal"),
        entry("2601.22222", "Metal framework adsorption"),
        entry("2601.33333", "Unrelated method"),
        entry("2301.44444", "Metal framework adsorption old", published=old),
    )
    filters = []

    def handler(request):
        if request.url.host == "export.arxiv.org":
            assert request.url.params["max_results"] == "4"
            assert request.url.params["search_query"].startswith("(all:adsorption AND all:framework AND all:metal) AND (cat:")
            return httpx.Response(200, content=feed)
        if filter_value := request.url.params.get("filter"):
            filters.append(filter_value)
            return httpx.Response(200, json={"results": [
                work(1, doi="https://doi.org/10.1234/journal", cited_by_count=75,
                     referenced_works=["W3"], publication_year=2025),
                work(2, doi="https://doi.org/10.48550/arxiv.2401.11111", referenced_works=["W4"]),
            ]})
        return httpx.Response(200, json={"results": [
            work(1, doi="https://doi.org/10.1234/journal", cited_by_count=75, publication_year=2025),
        ]})

    query = "metal framework adsorption"
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        papers, stats = discover(
            query, [query], 4, client=OpenAlexClient(http, "fixture-key"), arxiv_client=ArxivClient(http),
            expand=False, fill_abstracts=False, max_candidates=1, new_preprint_slots=1,
        )
    assert len(filters) == 1
    assert "https://doi.org/10.48550/arxiv.2401.11111|https://doi.org/10.1234/journal" in filters[0]
    mapped, reserved = papers
    assert mapped.openalex_id.endswith("/W1") and mapped.cited_by_count == 75
    assert mapped.referenced_works == ["W3", "W4"]
    assert mapped.abstract == "A test abstract." and mapped.abstract_source == "arxiv"
    assert mapped.source == "openalex" and mapped.preprint_ids == ["2401.11111"]
    assert reserved.openalex_id == "arxiv:2601.22222" and reserved.cited_by_count == 0
    assert reserved.selection_reason == "new_preprint"
    assert stats.arxiv_hits == {query: 4}
    assert (stats.arxiv_matched, stats.arxiv_only_kept, stats.new_preprint_slots_used) == (1, 1, 1)
    assert (stats.arxiv_calls, stats.arxiv_failures, stats.arxiv_mapping_failures) == (1, 0, 0)
    folder = save_run(query, [query], 4, papers, stats, runs_dir=tmp_path)
    assert json.loads((folder / "run.json").read_text(encoding="utf-8"))["stats"]["arxiv_matched"] == 1


@pytest.mark.parametrize(("response", "calls"), [
    (httpx.Response(502), 3),
    (httpx.Response(200, content=b"<not-a-feed/>"), 1),
])
def test_arxiv_failure_keeps_openalex_results(response, calls, caplog):
    clock = Clock()

    def handler(request):
        if request.url.host == "export.arxiv.org":
            return response
        return httpx.Response(200, json={"results": [work(1)]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        papers, stats = discover(
            "Topic", ["query"], 4, client=OpenAlexClient(http, "fixture-key"),
            arxiv_client=ArxivClient(http, clock=clock.read, wait=clock.wait), expand=False, fill_abstracts=False,
        )
    assert len(papers) == 1 and papers[0].source == "openalex"
    assert (stats.arxiv_calls, stats.arxiv_failures) == (calls, 1)
    assert stats.arxiv_hits == {"query": 0}
    assert "arXiv search failed" in caplog.text


def test_mapping_failure_retains_preprint():
    def handler(request):
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, content=atom(entry("2601.12345", "A preprint")))
        if "filter" in request.url.params:
            return httpx.Response(400)
        return httpx.Response(200, json={"results": []})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        papers, stats = discover(
            "Topic", ["query"], 4, client=OpenAlexClient(http, "fixture-key"), arxiv_client=ArxivClient(http),
            expand=False, fill_abstracts=False,
        )
    assert len(papers) == 1 and papers[0].source == "arxiv"
    assert (stats.arxiv_mapping_failures, stats.arxiv_matched, stats.arxiv_only_kept) == (1, 0, 1)


def test_discover_no_arxiv_skips_the_api(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENALEX_API_KEY", "fixture-key")
    real_client = httpx.Client

    def handler(request):
        assert request.url.host == "api.openalex.org"
        return httpx.Response(200, json={"results": [work(1)]})

    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    assert main(["discover", "Topic", "--query", "query", "--no-arxiv", "--no-expand", "--no-abstracts"]) == 0
    assert "arXiv: 0 hits, 0 matched, 0 arXiv-only kept" in capsys.readouterr().out
    folder, = Path("data/runs").iterdir()
    assert json.loads((folder / "run.json").read_text(encoding="utf-8"))["stats"]["arxiv_calls"] == 0


def test_discover_prints_unicode_titles_to_legacy_windows_stream(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENALEX_API_KEY", "fixture-key")
    real_client = httpx.Client

    def handler(request):
        assert request.url.host == "api.openalex.org"
        return httpx.Response(200, json={"results": [work(1, display_name="Adsorption of CO₂")]})

    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    output = BytesIO()
    with TextIOWrapper(output, encoding="cp1252", write_through=True) as stream:
        with monkeypatch.context() as context:
            context.setattr(sys, "stdout", stream)
            assert main(["discover", "Topic", "--query", "query", "--no-arxiv", "--no-expand", "--no-abstracts"]) == 0
        assert b"Adsorption of CO\\u2082" in output.getvalue()
