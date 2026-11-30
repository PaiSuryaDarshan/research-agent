import json
import sqlite3

import httpx

from research_agent.agents.research.models import Candidate
from research_agent.benchmark_tools.rank_experiment import _vectors, experiment, load_pool
from research_agent.cli import main


def fixture_pool(folder, topic, reference_rank, legacy=False):
    folder.mkdir()
    papers = [
        Candidate(openalex_id=f"W{rank}", title=f"Paper {rank}", year=None, type=None,
                  authors=[], venue=None, cited_by_count=0, abstract=None, referenced_works=[], found_by=[],
                  rank=rank, keyword=0.5 if rank <= 300 else 0, graph=0.3 if rank == 301 else 0)
        for rank in range(1, 302)
    ]
    (folder / "all_candidates.jsonl").write_text("".join(p.model_dump_json() + "\n" for p in papers), encoding="utf-8")
    (folder / "run.json").write_text(json.dumps({"topic": topic, "queries": []}), encoding="utf-8")
    if legacy:
        (folder / "recall_W999.csv").write_text(f"id,pool_rank\nW1,{reference_rank}\nW9999,\n", encoding="utf-8")
    else:
        (folder / "recall_summary.json").write_text(json.dumps({"references": {
            "W999": {"identifiers": ["W999", "10.1234/review"],
                     "rows": [{"pool_rank": reference_rank}, {"pool_rank": None}]},
        }}), encoding="utf-8")


def test_offline_comparison_reports_movement_and_topic_tradeoffs(tmp_path, monkeypatch, capsys):
    a, b = tmp_path / "a", tmp_path / "b"
    fixture_pool(a, "Topic A", 301)
    fixture_pool(b, "Topic B", 300, legacy=True)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: (_ for _ in ()).throw(AssertionError("Network used")))
    assert main(["rank-experiment", str(a), "--reference", "10.1234/review",
                 "--compare", str(b), "W999"]) == 0
    output = capsys.readouterr().out
    assert "Cross-topic trade-off at caps 300" in output
    assert "@300: 50.00% (+1/-0)" in output and "@300: 0.00% (+0/-1)" in output
    rows = experiment([load_pool(a, ["10.1234/review"]), load_pool(b, ["W999"])])
    assert len([row for row in rows if row["variant"].startswith("grid ")]) == 5


def test_embedding_vectors_are_normalized_and_cached():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3, 4]}]})

    with sqlite3.connect(":memory:") as db, httpx.Client(transport=httpx.MockTransport(handler)) as http:
        db.execute("CREATE TABLE embeddings (model TEXT, key TEXT, vector TEXT, PRIMARY KEY(model, key))")
        for _ in range(2):
            assert _vectors(http, "http://localhost/embeddings", "fake", db, ["text", "text"]) == [[0.6, 0.8]] * 2
    assert len(calls) == 1
