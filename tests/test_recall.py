import csv
import json
from pathlib import Path

import httpx
import pytest

from research_agent.agents.research.openalex import OpenAlexClient
from research_agent.benchmark_tools.recall import measure_recall
from research_agent.cli import main

KEY = "fixture-recall-credential"


def write_rows(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


@pytest.mark.parametrize("alias", ["https://openalex.org/W2", "https://doi.org/10.1/old-version"])
def test_recall_finds_reference_only_in_merged_ids(tmp_path: Path, alias: str):
    (tmp_path / "run.json").write_text("{}", encoding="utf-8")
    for name in ("candidates", "all_candidates", "screened"):
        write_rows(tmp_path / f"{name}.jsonl", [{"openalex_id": "W9", "rank": 1, "merged_ids": [alias]}])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/works/W42":
            return httpx.Response(200, json=api_work("W42", referenced_works=["W2"]))
        return httpx.Response(200, json={"results": [api_work("W2", doi="10.1/old-version")]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result, missed = measure_recall(tmp_path, "W42", OpenAlexClient(http, KEY))
    assert result.recall_pool == result.recall_candidates == result.recall_kept == 1
    assert missed == []


def api_work(id_: str, **fields: object) -> dict:
    return {"id": f"https://openalex.org/{id_}", "display_name": f"Paper {id_}", **fields}


@pytest.mark.parametrize("with_screening", [False, True])
def test_recall_matches_id_first_and_falls_back_to_doi(tmp_path: Path, with_screening: bool):
    (tmp_path / "run.json").write_text('{"search_work_ids":["W1"]}', encoding="utf-8")
    first = {"openalex_id": "https://openalex.org/W1", "rank": 3}
    second = {"openalex_id": "W9", "doi": " HTTPS://DOI.ORG/10.1/MATCH ", "rank": 5}
    write_rows(tmp_path / "candidates.jsonl", [first, second])
    if with_screening:
        write_rows(tmp_path / "screened.jsonl", [second])
        write_rows(tmp_path / "all_candidates.jsonl", [
            first, second, {"openalex_id": "W3", "rank": 321, "graph": 0.5},
        ])
        (tmp_path / "screening_excluded.csv").write_text(
            "rank,year,title,reason\n3,2025,Paper W1,Off-topic for this review.\n", encoding="utf-8"
        )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["api_key"] == KEY
        if request.url.path == "/works/doi:10.1/review":
            assert request.url.params["select"] == "id,doi,display_name,referenced_works"
            return httpx.Response(200, json=api_work("W42", referenced_works=["W1", "W2", "W3", "W4"]))
        assert request.url.params["filter"] == "openalex_id:W1|W2|W3|W4"
        return httpx.Response(200, json={"results": [
            api_work("W1"), api_work("W2", doi="10.1/match"),
            api_work("W3", cited_by_count=5), api_work("W4", cited_by_count=10),
        ]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result, missed = measure_recall(tmp_path, "HTTPS://doi.org/10.1/REVIEW", OpenAlexClient(http, KEY))
    assert result.n_references == 4
    assert result.recall_candidates == 0.5
    assert result.recall_kept == (0.25 if with_screening else None)
    assert result.recall_pool == (0.75 if with_screening else None)
    attribution = result.loss_attribution
    assert attribution["found_in_candidates"]["count"] == (1 if with_screening else 2)
    assert attribution["dropped_by_screening"]["count"] == int(with_screening)
    assert attribution["cut_by_ranking"]["share"] == (0.25 if with_screening else 0)
    assert attribution["not_found"]["count"] == int(with_screening)
    assert attribution["pool_unknown"]["count"] == (0 if with_screening else 2)
    assert [row.id for row in result.cut_references] == (["W3"] if with_screening else [])
    assert [row.id for row in result.pool_missed] == (["W4"] if with_screening else [])
    assert [(row.id, row.screening_reason) for row in result.screening_dropped] == (
        [("W1", "Off-topic for this review.")] if with_screening else []
    )
    if with_screening:
        assert result.cut_references[0].pool_work.graph == 0.5
    assert not result.leakage
    assert [row.id for row in missed] == ["W4", "W3"]
    csv_text = (tmp_path / "recall_W42.csv").read_text(encoding="utf-8")
    rows = list(csv.DictReader(csv_text.splitlines()))
    assert [row["rank"] for row in rows] == ["3", "5", "", ""]
    assert rows[1]["found_in_kept"] == ("True" if with_screening else "")
    assert rows[2]["found_in_pool"] == ("True" if with_screening else "")
    assert rows[2]["pool_rank"] == ("321" if with_screening else "")
    metadata = (tmp_path / "run.json").read_text(encoding="utf-8")
    assert json.loads(metadata)["recall"] == json.loads(metadata)["recalls"]["W42"] == result.model_dump()
    assert KEY not in csv_text + metadata


def test_cap_recall_uses_saved_reference_matches_and_protected_papers(tmp_path, monkeypatch, capsys):
    (tmp_path / "run.json").write_text('{"timestamp":"2026-11-30T21:00:00+00:00"}', encoding="utf-8")
    pool = [
        {"openalex_id": "W1", "rank": 1},
        {"openalex_id": "W2", "rank": 400},
        {"openalex_id": "W3", "rank": 1200, "foundational": True},
        {"openalex_id": "W4", "rank": 1300, "source": "arxiv", "arxiv_published": "2026-01-01"},
    ]
    write_rows(tmp_path / "all_candidates.jsonl", pool)
    write_rows(tmp_path / "candidates.jsonl", [pool[0], *pool[2:]])

    def handler(request):
        if request.url.path == "/works/W42":
            return httpx.Response(200, json=api_work(
                "W42", doi="10.1/review", referenced_works=["W1", "W2", "W3", "W4", "W5"],
            ))
        return httpx.Response(200, json={"results": []})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result, _ = measure_recall(tmp_path, "W42", OpenAlexClient(http, KEY))
    assert result.loss_attribution["cut_by_ranking"] == {"count": 1, "share": 0.2}
    assert result.loss_attribution["not_found"] == {"count": 1, "share": 0.2}

    def forbid_http(**kwargs):
        pytest.fail("Offline cap recall must not create an HTTP client.")

    monkeypatch.setattr(httpx, "Client", forbid_http)
    assert main(["recall", str(tmp_path), "--reference", "https://doi.org/10.1/review", "--cap", "500"]) == 0
    assert "Recall at cap 500: 80.00% (4/5)" in capsys.readouterr().out
    summary = json.loads((tmp_path / "recall_summary.json").read_text(encoding="utf-8"))["references"]["W42"]
    assert summary["caps"]["500"]["api_calls"] == 0
    assert [row["stage"] for row in summary["rows"]] == [
        "found_in_candidates", "cut_by_ranking", "found_in_candidates", "found_in_candidates", "not_found",
    ]


@pytest.mark.parametrize("source", ["candidates", "search"])
def test_recall_cli_warns_about_leakage(tmp_path: Path, monkeypatch, capsys, source: str):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    (tmp_path / "run.json").write_text(json.dumps(
        {"search_work_ids": ["W42"] if source == "search" else []}
    ), encoding="utf-8")
    write_rows(tmp_path / "candidates.jsonl", [{"openalex_id": "W42"}] if source == "candidates" else [])
    http = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=api_work("W42", referenced_works=[]))
    ))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: http)
    assert main(["recall", str(tmp_path), "--reference", "W42"]) == 0
    output = capsys.readouterr()
    assert "Leakage: yes" in output.out
    assert "WARNING: Reference review" in output.err
    assert ("ranked candidates" if source == "candidates" else "search hits before ranking") in output.err


@pytest.mark.parametrize("by_doi", [False, True])
def test_discover_excludes_search_seed_and_expansion_results(tmp_path: Path, monkeypatch, by_doi: bool):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    filters = []
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        requests.append(request.url.path)
        if request.url.path == "/works/doi:10.1/review":
            assert params["select"] == "id"
            return httpx.Response(200, json={"id": "https://openalex.org/W42"})
        if "search" in params:
            results = [
                api_work("W42", cited_by_count=100, referenced_works=["W7"]),
                api_work("W1", referenced_works=["W7", "W42", "W8"]),
                api_work("W2", referenced_works=["W42", "W8"]),
            ]
            if by_doi:
                results.append(api_work("W51", doi="https://doi.org/10.1/review"))
        else:
            assert "keywords" not in params["select"].split(",")
            filter_ = params["filter"].split(",")[0]
            filters.append(filter_)
            results = [api_work("W8")] if filter_.startswith("openalex_id:") else [
                api_work("W42"), api_work("W50"), api_work("W10"),
            ]
        return httpx.Response(200, json={"results": results})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: http)
    exclusions = ["--exclude", "https://doi.org/10.1/REVIEW", "--exclude", "10.1/review"] if by_doi else ["--exclude", "w42"]
    assert main(["discover", "topic", "--query", "topic", *exclusions, "--exclude", "W50",
                 "--max-candidates", "2", "--no-abstracts", "--no-arxiv"]) == 0
    assert requests == (["/works/doi:10.1/review"] if by_doi else []) + ["/works"] * 4
    assert filters == ["openalex_id:W8", "cites:W1", "cites:W2"]
    folder, = Path("data/runs").iterdir()
    rows = [json.loads(line) for line in (folder / "candidates.jsonl").read_text(encoding="utf-8").splitlines()]
    pool = [json.loads(line) for line in (folder / "all_candidates.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2 and len(pool) == 4
    assert pool[:2] == rows
    assert [row["rank"] for row in pool] == [1, 2, 3, 4]
    assert {row["openalex_id"].rsplit("/", 1)[-1] for row in pool} == {"W1", "W2", "W8", "W10"}
    metadata = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    assert metadata["excluded_ids"] == ["W42", "W50"]
    assert metadata["excluded_dois"] == ({"10.1/review": "W42"} if by_doi else {})
    assert metadata["search_work_ids"] == ["W1", "W2"]
