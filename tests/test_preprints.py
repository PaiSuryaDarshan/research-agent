import json

import httpx

from research_agent.agents.research.dedup import deduplicate
from research_agent.agents.research.openalex import OpenAlexClient
from research_agent.cli import main


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_preprints_counts_doi_aliases_and_named_repositories(tmp_path, capsys):
    arxiv = {
        "doi": "https://doi.org/10.48550/arXiv.2401.00001",
        "preprint_ids": ["2401.00001"], "repository_sources": ["arXiv (Cornell University)"],
    }
    chemrxiv = {"doi": "10.1000/journal", "merged_ids": ["doi:10.26434/chemrxiv.12345"]}
    other = {"repository_sources": ["Example Repository", "example repository"]}
    write_rows(tmp_path / "candidates.jsonl", [arxiv, chemrxiv])
    write_rows(tmp_path / "all_candidates.jsonl", [arxiv, chemrxiv, other, {"venue": "Research Square"}])
    assert main(["preprints", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "arXiv | 1 | 1" in output
    assert "ChemRxiv | 1 | 1" in output
    assert "Example Repository | 0 | 1" in output
    assert "Research Square | 0 | 1" in output


def test_openalex_repository_provenance_survives_merge(tmp_path, capsys):
    payload = {"results": [
        {
            "id": "https://openalex.org/W1", "doi": "10.1000/shared", "display_name": "Version of record",
            "cited_by_count": 5, "locations": [
                {"version": "publishedVersion", "source": {"type": "repository", "display_name": "Published mirror"}},
            ],
        },
        {
            "id": "https://openalex.org/W2", "doi": "10.1000/shared", "display_name": "Submitted copy",
            "locations": [
                {"version": "submittedVersion", "source": {"type": "repository", "display_name": "Example Archive"}},
            ],
        },
    ]}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as http:
        rows, _ = deduplicate(OpenAlexClient(http, "test-key").search("query", 5))
    assert len(rows) == 1 and rows[0].repository_sources == ["Example Archive"]
    write_rows(tmp_path / "candidates.jsonl", [row.model_dump(mode="json") for row in rows])
    assert main(["preprints", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "Example Archive | 1 | n/a" in output
    assert "Published mirror" not in output
