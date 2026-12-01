import csv
import json
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import pytest

from research_agent.agents.research.screening import DECISION_SCHEMA, SYSTEM_PROMPT, screen_run
from research_agent.benchmark_tools.screening import LABEL_FIELDS, evaluate_screening
from research_agent.cli import main


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def fake_run(folder, start, topic):
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"topic": topic, "questions": ["What works?"]}), encoding="utf-8")
    candidates = [
        {"openalex_id": f"W{start + rank}", "rank": rank, "title": f"Paper {rank}",
         "abstract": "a" * 1600, "foundational": rank == 5}
        for rank in range(1, 7)
    ]
    write_jsonl(folder / "candidates.jsonl", candidates)
    write_jsonl(folder / "screened.jsonl", [
        candidates[0] | {"decision": "include"},
        candidates[1] | {"decision": "include"},
        candidates[2] | {"decision": "unsure"},
        candidates[4] | {"decision": "include"},
    ])
    (folder / "screening_excluded.csv").write_text("rank,year,title,reason\n4,,Paper 4,Off topic\n", encoding="utf-8")


def test_sample_stratifies_by_run_and_decision_and_blinds_labels(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake_run(Path("data/runs/one"), 100, "Topic one")
    fake_run(Path("data/runs/two/discovery"), 200, "Topic two")
    out = Path("benchmark/screening/labels_test.csv")
    assert main(["screening-sample", "--n", "6", "--seed", "5", "--out", str(out)]) == 0
    with out.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames[-3:] == ["label", "note", "_model_decision"]
        rows = list(reader)
    assert Counter((row["topic"], row["_model_decision"]) for row in rows) == {
        (topic, decision): 1 for topic in ("Topic one", "Topic two") for decision in ("include", "unsure", "exclude")
    }
    assert {row["paper_id"] for row in rows}.isdisjoint({"W105", "W106", "W205", "W206"})
    assert all(not row["label"] and not row["note"] and len(row["abstract"]) == 1600 for row in rows)
    repeat = out.with_stem("labels_repeat")
    assert main(["screening-sample", "--n", "6", "--seed", "5", "--out", str(repeat),
                 "--runs", "two", "one"]) == 0
    assert out.read_bytes() == repeat.read_bytes()
    assert main(["screening-sample", "--out", str(out)]) == 2


class FakeModel:
    def __init__(self, model):
        self.model = model
        self.calls = 0
        self.tokens_in, self.tokens_out = 10, 2

    def chat_json(self, system, user, schema):
        self.calls += 1
        assert system == SYSTEM_PROMPT and schema == DECISION_SCHEMA
        payload = json.loads(user)
        assert payload["topic"] == "Fixture topic"
        assert payload["research_questions"] == ["What works?"]
        decision = payload["paper"]["title"].split()[0]
        return {"decision": decision, "reason": "Offline fake decision reason."}


def labelled_csv(path):
    cases = [
        ("include", "include"), ("unsure", "include"), ("exclude", "include"),
        ("include", "exclude"), ("unsure", "exclude"), ("exclude", "exclude"),
    ]
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=LABEL_FIELDS)
        writer.writeheader()
        for number, (decision, label) in enumerate(cases, 1):
            writer.writerow({
                "paper_id": f"W{number}", "title": f"{decision} fixture", "topic": "Fixture topic",
                "abstract": "Sensitive fixture abstract", "research_questions": '["What works?"]',
                "label": label, "_model_decision": "exclude",
            })


def test_evaluation_metrics_model_cache_and_public_results(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    labels = Path("labels.csv")
    labelled_csv(labels)
    models = []

    @contextmanager
    def local_client(*, model):
        fake = FakeModel(model or "configured")
        models.append(fake)
        yield fake

    monkeypatch.setattr("research_agent.cli.local_client", local_client)
    args = ["eval-screening", str(labels), "--model", "candidate-model", "--label", "test-v1"]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "Recall: 66.67% | Precision: 50.00% | F2: 62.50%" in output
    assert "Papers: 6 | TP: 2 | FP: 2 | TN: 1 | FN: 1 | Cached: 0" in output
    assert "W3 | Offline fake decision reason." in output
    assert main(args) == 0
    assert main(["eval-screening", str(labels)]) == 0
    assert [(model.model, model.calls) for model in models] == [
        ("candidate-model", 6), ("candidate-model", 0), ("configured", 6),
    ]
    directory = Path("benchmark/screening")
    contents = (directory / "results.jsonl").read_text(encoding="utf-8")
    first, second, third = map(json.loads, contents.splitlines())
    assert first["label"] == "test-v1" and first["model"] == "candidate-model"
    assert first["date"].endswith("+00:00")
    assert (first["tp"], first["fp"], first["tn"], first["fn"]) == (2, 2, 1, 1)
    assert first["recall"] == pytest.approx(2 / 3) and first["f2"] == 0.625
    assert first["tokens"] == 72 and second["tokens"] == 0 and second["cached"] == 6
    assert first["false_exclude_ids"] == ["W3"]
    assert third["label"] == "labels" and third["tokens"] == 72
    assert all(text not in contents for text in ("fixture abstract", "fixture decision reason", "exclude fixture"))
    table = (directory / "RESULTS.md").read_text(encoding="utf-8")
    assert table.count("| test-v1 | candidate-model |") == 2
    assert "| labels | configured |" in table


@pytest.mark.parametrize("invalid", ["", "unsure"])
def test_invalid_label_fails_before_any_model_call(tmp_path, invalid):
    labels = tmp_path / "labels.csv"
    labelled_csv(labels)
    labels.write_text(labels.read_text(encoding="utf-8").replace(",include,,exclude", f",{invalid},,exclude", 1),
                      encoding="utf-8")
    fake = FakeModel("fake")
    with pytest.raises(ValueError, match="label must be include or exclude"):
        evaluate_screening(labels, fake, directory=tmp_path, cache_path=tmp_path / "cache.jsonl")
    assert fake.calls == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_evaluation_prompt_matches_screen_run(tmp_path, monkeypatch, legacy):
    monkeypatch.chdir(tmp_path)
    folder = Path("data/runs/source")
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({
        "topic": "Capture", "questions": ["Which materials?"], "queries": ["capture sorbents"],
    }), encoding="utf-8")
    write_jsonl(folder / "candidates.jsonl", [{
        "openalex_id": "W1", "doi": "10.1234/a", "title": "A study", "year": 2026,
        "venue": "arXiv", "type": "preprint", "abstract_source": "arxiv", "arxiv_published": "2026-01-01",
        "abstract": "A" * 1600, "authors": [], "cited_by_count": 0, "rank": 1,
        "referenced_works": [], "found_by": [],
    }])
    prompts = []

    class RecordingModel(FakeModel):
        def model_info(self):
            return "unavailable"

        def chat_json(self, system, user, schema):
            prompts.append((system, user, schema))
            return {"decision": "include", "reason": "Relevant."}

    client = RecordingModel("fake")
    screen_run(folder, client, criteria="Lab studies")
    path = Path("benchmark/screening/labels_parity.csv")
    assert main(["screening-sample", "--out", str(path)]) == 0
    with path.open(encoding="utf-8-sig", newline="") as file:
        row, = csv.DictReader(file)
    row["label"] = "include"
    if legacy:
        for key in ("queries", "criteria", "paper_type", "abstract_source"):
            del row[key]
        row["abstract"] = row["abstract"][:1500]
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
    evaluate_screening(path, client)
    assert len(prompts) == 2 and prompts[0] == prompts[1]
