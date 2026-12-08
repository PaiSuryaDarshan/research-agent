import csv
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest

from research_agent import cli
from research_agent.agents.research import fetching

PDF = b"%PDF-1.7\nfake"


def paper(number=1, *, url=None, **fields):
    return {
        "openalex_id": f"https://openalex.org/W{number}", "title": f"Paper {number}",
        "year": 2026, "type": "article", "authors": [], "venue": None,
        "cited_by_count": 0, "abstract": None, "referenced_works": [], "found_by": [],
        "best_oa_location": {"pdf_url": url}, "open_access": {"oa_status": "gold"}, "oa_locations": [],
        "decision": "include", **fields,
    }


def key(row):
    return fetching.library_key(fetching.Candidate.model_validate(row))


def setup(tmp_path, *rows):
    folder = tmp_path / "run"
    folder.mkdir()
    (folder / "screened.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    return folder, tmp_path / "library"


def no_requests(request):
    pytest.fail(f"Unexpected HTTP request to {request.url}")


def test_keys():
    assert key(paper(doi=" DOI: https://doi.org/10.1234/A:B. ")) == "10.1234%2Fa%3Ab%2E"
    assert key(paper(doi="10.1234/A/B")) != key(paper(doi="10.1234/A%2FB"))
    assert key(paper(preprint_ids=["2401.12345v2"])) == "arxiv-2401.12345"
    assert key(paper(openalex_id="arxiv:hep-th/9901001")) == "arxiv-hep-th%2F9901001"
    assert key(paper(openalex_id="https://openalex.org/w99/")) == "openalex-W99"


def test_selection_and_state(tmp_path):
    folder, library = setup(tmp_path, paper(1, score=100), paper(2, score=0, foundational=True),
                            paper(3, score=200, decision="exclude"), paper(4, score=101, decision="unsure"))
    nested = folder / "discovery"
    nested.mkdir()
    (folder / "screened.jsonl").rename(nested / "screened.jsonl")
    state = {"steps": {"screen": {"paths": {"screened": "discovery/screened.jsonl"}}}, "step_order": ["screen"]}
    (folder / "state.json").write_text(json.dumps(state))
    report = fetching.fetch_run(folder, 2, library=library, transport=httpx.MockTransport(no_requests))
    assert [row["key"] for row in report["papers"]] == ["openalex-W2", "openalex-W4"]
    state = json.loads((folder / "state.json").read_text())
    assert state["step_order"] == ["screen", "fetch"]
    assert state["steps"]["fetch"]["seconds"] == report["seconds"]


def test_download_and_reuse_across_runs(tmp_path):
    work = paper(doi="https://doi.org/10.10/AB", url="https://example.org/p.pdf")
    folder, library = setup(tmp_path, work)

    def get(request):
        assert "research-agent" in request.headers["User-Agent"]
        return httpx.Response(200, content=PDF)

    report = fetching.fetch_run(folder, 1, library=library, transport=httpx.MockTransport(get))
    assert report["downloaded"] == 1
    entry = library / key(work)
    meta = json.loads((entry / "meta.json").read_text())
    assert meta["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert meta["source"] == "openalex_oa"
    assert meta["oa_status"] == "gold"
    assert meta["bytes"] == len(PDF)
    assert (entry / "paper.pdf").read_bytes() == PDF
    other = folder.with_name("another-run")
    other.mkdir()
    (other / "screened.jsonl").write_text(json.dumps(work))
    report = fetching.fetch_run(other, 1, library=library, transport=httpx.MockTransport(no_requests))
    assert report["already_in_library"] == 1


def test_html_and_missing_csv(tmp_path):
    work = paper(doi="10.10/ab", url="https://example.org/p.pdf")
    folder, library = setup(tmp_path, work)
    report = fetching.fetch_run(folder, 1, library=library, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"<html>")))
    assert report["missing"] == {"not a pdf": 1}
    assert not (library / key(work)).exists()
    with (folder / "fetch_missing.csv").open(newline="") as handle:
        assert list(csv.DictReader(handle)) == [{
            "key": key(work), "doi": "10.10/ab", "title": "Paper 1", "year": "2026",
            "reason": "not a pdf", "suggested_filename": key(work) + ".pdf",
        }]


def test_host_serialisation_and_spacing(tmp_path, monkeypatch):
    entered, release, submitting = Event(), Event(), Event()
    now = 123.0
    starts = []

    def sleep(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(fetching, "sleep", sleep)
    monkeypatch.setattr(fetching, "monotonic", lambda: now)

    class HeldStream(httpx.SyncByteStream):
        def __iter__(self):
            entered.set()
            assert release.wait(2)
            yield PDF

    def get(request):
        starts.append(now)
        if request.url.path == "/one":
            return httpx.Response(200, stream=HeldStream())
        return httpx.Response(200, content=PDF)

    with httpx.Client(transport=httpx.MockTransport(get)) as http, ThreadPoolExecutor(2) as pool:
        downloads = fetching._Downloads(http)
        first = pool.submit(downloads.download, "https://arxiv.org/one", tmp_path / "one", [])
        assert entered.wait(2)

        def second_request():
            submitting.set()
            return downloads.download("https://arxiv.org/two", tmp_path / "two", [])

        second = pool.submit(second_request)
        assert submitting.wait(2)
        assert starts == [123]
        release.set()
        assert first.result(timeout=2)[1] == second.result(timeout=2)[1] == len(PDF)
    assert starts == [123, 126]


def test_retry_and_url_priority(tmp_path, monkeypatch):
    folder, library = setup(tmp_path, paper(url="https://example.org/direct", preprint_ids=["2401.12345"],
                                           open_access={"oa_url": "https://example.org/landing"}))
    urls, delays = [], []
    monkeypatch.setattr(fetching, "sleep", delays.append)

    def get(request):
        urls.append(str(request.url))
        if request.url.host == "arxiv.org":
            return httpx.Response(200, content=PDF)
        return httpx.Response(429, headers={"Retry-After": "120"})

    report = fetching.fetch_run(folder, 1, library=library, transport=httpx.MockTransport(get))
    assert urls == ["https://example.org/direct"] * 2 + ["https://arxiv.org/pdf/2401.12345"]
    assert report["papers"][0]["source"] == "arxiv"
    assert delays.count(60) == 1
    assert [item["status"] for item in report["papers"][0]["attempts"]] == [429, 429, 200]


def test_repository_order_and_pdf_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", "fake")
    folder, library = setup(tmp_path, paper(oa_locations=None))
    publisher = "https://publisher.example/pdf"
    proxy = "https://europepmc.org/redirect"
    repo = "https://university.example/open.pdf"

    def get(request):
        if request.url.host == "api.openalex.org":
            assert "locations" in request.url.params["select"].split(",")
            return httpx.Response(200, json={"results": [{
                "id": "https://openalex.org/W1",
                "locations": [
                    {"is_oa": True, "pdf_url": publisher},
                    {"is_oa": False, "pdf_url": "https://closed.example/p.pdf"},
                    {"is_oa": True, "pdf_url": proxy},
                    {"is_oa": True, "pdf_url": repo, "source": {"type": "repository"}},
                ],
            }]})
        if str(request.url) == proxy:
            return httpx.Response(302, headers={"Location": publisher})
        if str(request.url) == publisher:
            return httpx.Response(403)
        assert str(request.url) == repo
        return httpx.Response(200, content=PDF)

    report = fetching.fetch_run(folder, 1, library=library, transport=httpx.MockTransport(get))
    assert report["downloaded"] == 1
    assert report["papers"][0]["attempts"] == [
        {"url": proxy, "host": "europepmc.org", "status": 302},
        {"url": publisher, "host": "publisher.example", "status": 403, "reason": "HTTP 403"},
        {"url": repo, "host": "university.example", "status": 200},
    ]
    assert json.loads((folder / "fetch.json").read_text()) == report


def test_html_landing_fallback_deduplicates_urls(tmp_path):
    html = "https://first.example/article"
    pdf = "https://second.example/open"
    work = paper(
        best_oa_location={"landing_page_url": html},
        oa_locations=[
            {"is_oa": True, "landing_page_url": html + "#abstract"},
            {"is_oa": False, "pdf_url": "https://closed.example/closed.pdf"},
            {"is_oa": True, "landing_page_url": pdf},
        ],
        open_access={"is_oa": True, "oa_url": html},
    )
    folder, library = setup(tmp_path, work)

    def get(request):
        assert str(request.url) in (html, pdf)
        return httpx.Response(200, content=PDF if str(request.url) == pdf else b"<html>")

    report = fetching.fetch_run(folder, 1, library=library, transport=httpx.MockTransport(get))
    assert report["downloaded"] == 1
    assert report["papers"][0]["attempts"] == [
        {"url": html, "host": "first.example", "status": 200, "reason": "not a pdf"},
        {"url": pdf, "host": "second.example", "status": 200},
    ]


def test_missing_uses_last_candidate_failure(tmp_path):
    denied = "https://first.example/direct"
    html = "https://second.example/landing"
    folder, library = setup(tmp_path, paper(url=denied, open_access={"oa_url": html}))

    def get(request):
        if str(request.url) == denied:
            return httpx.Response(403)
        assert str(request.url) == html
        return httpx.Response(200, content=b"<html>")

    report = fetching.fetch_run(folder, 1, library=library, transport=httpx.MockTransport(get))
    assert report["missing"] == {"not a pdf": 1}
    assert [item["reason"] for item in report["papers"][0]["attempts"]] == ["HTTP 403", "not a pdf"]


def test_drop_intake(tmp_path):
    folder, library = setup(tmp_path, paper(1), paper(2), paper(3))
    drop = library / "_drop"
    drop.mkdir(parents=True)
    (drop / "openalex-W1.pdf").write_bytes(PDF)
    (drop / "openalex-W2.pdf").write_bytes(b"invalid")
    (drop / "unknown.pdf").write_bytes(PDF)
    report = fetching.fetch_run(folder, 3, library=library, transport=httpx.MockTransport(no_requests))
    assert report["from_drop"] == 1
    assert {row["filename"]: row["status"] for row in report["drop"]} == {
        "openalex-W1.pdf": "from drop", "openalex-W2.pdf": "invalid", "unknown.pdf": "unmatched",
    }
    assert {path.name for path in drop.iterdir()} == {"openalex-W2.pdf", "unknown.pdf"}
    assert json.loads((library / "openalex-W1" / "meta.json").read_text())["source"] == "drop"


def test_legacy_oa_batched_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", "fake")
    folder, library = setup(tmp_path, *(paper(i, best_oa_location=None, open_access=None, oa_locations=None)
                                       for i in range(1, 52)))
    batches = []

    def get(request):
        assert request.url.host == "api.openalex.org"
        assert request.url.params["api_key"] == "fake"
        ids = request.url.params["filter"].removeprefix("openalex_id:").split("|")
        batches.append(len(ids))
        return httpx.Response(200, json={"results": [
            {"id": f"https://openalex.org/{ident}", "open_access": {"is_oa": False},
             "locations": [{"is_oa": False, "pdf_url": "https://closed.example/p.pdf"}]} for ident in ids
        ]})

    report = fetching.fetch_run(folder, 51, library=library, transport=httpx.MockTransport(get))
    assert batches == [50, 1]
    assert report["missing"] == {"no OA URL": 51}
    assert all(not row["attempts"] for row in report["papers"])


def test_cli_next_command(tmp_path, capsys):
    folder, _ = setup(tmp_path)
    assert cli.main(["fetch", str(folder), "--limit", "0"]) == 2
    assert "research-agent fetch" in capsys.readouterr().err
    (folder / "screened.jsonl").unlink()
    assert cli.main(["fetch", str(folder)]) == 2
    assert "Next: research-agent screen" in capsys.readouterr().err
