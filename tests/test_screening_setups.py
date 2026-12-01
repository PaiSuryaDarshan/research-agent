import json
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfile

import httpx
import pytest

from research_agent.agents.research.screening import DECISION_SCHEMA, SYSTEM_PROMPT
from research_agent.cli import main
from research_agent.llm.lmstudio import LMStudioClient

FIXTURES = Path(__file__).parent / "fixtures"
MAPPING = Path(__file__).parents[1] / "benchmark/screening/topic_groups_v1.json"
RESULTS = Path("data/screening/results")


@pytest.fixture
def labels(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    mapping = Path("benchmark/screening/topic_groups_v1.json")
    mapping.parent.mkdir(parents=True)
    copyfile(MAPPING, mapping)
    labels = Path("data/screening/labels_v1.csv")
    labels.parent.mkdir(parents=True)
    copyfile(FIXTURES / "screening_setup_labels.csv", labels)
    return labels


def test_recorded_report_uses_only_aggregates(labels, monkeypatch, capsys, caplog):
    monkeypatch.setattr("research_agent.cli.local_client", lambda **_: pytest.fail("Model client called"))
    recorded = FIXTURES / "screening_setup_recorded.csv"
    assert main(["eval-screening", "--recorded", str(recorded), "--setup", "recorded"]) == 0
    output = capsys.readouterr().out
    assert "Title only: 2" in output
    assert "Overall: Recall 50.00% | Precision 50.00% | TP/FN/FP/TN 1/1/1/1" in output
    assert "biochar and heavy metals: Recall 50.00% | Precision 50.00% | TP/FN/FP/TN 1/1/1/0" in output
    assert "No abstract: Recall 100.00% | Precision 100.00% | TP/FN/FP/TN 1/0/0/1" in output
    assert "Unmapped fixture" in caplog.text
    assert all(paper_id not in output for paper_id in ("P1", "P2", "P3", "P4"))
    result = json.loads((RESULTS / "recorded.json").read_text(encoding="utf-8"))
    assert result["allowed_misses"] == 0 and not result["recall_bar_met"]
    assert result["papers"][0]["decision"] == "unsure"
    assert result["metrics"]["tokens_out"] == {"mean": None, "total": None}

    assert main(["screening-report"]) == 0
    table = capsys.readouterr().out
    assert "| No-abstract recall |" in table
    assert "| recorded | 50.00% | 50.00% | 1/1/1/1 | 100.00% | n/a | n/a | n/a | No |" in table


@pytest.mark.parametrize("reasoning", ["off", "on"])
def test_live_setup_records_server_identity_and_invalid_output(labels, reasoning, monkeypatch, capsys):
    requests = []
    completions = iter(("unsure", "exclude", None, "exclude"))

    def respond(request):
        if request.method == "GET":
            assert request.url.path == "/api/v1/models"
            return httpx.Response(200, json={"models": [{
                "key": "fixture-model", "quantization": {"name": "Q6_K"},
                "loaded_instances": [{"id": "loaded-id", "config": {"context_length": 65536}}],
                "max_context_length": 262144,
            }]})
        payload = json.loads(request.content)
        requests.append(payload)
        decision = next(completions)
        content = json.dumps({"decision": decision, "reason": "Fixture."}) if decision else "invalid JSON"
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        })

    @contextmanager
    def local_client(*, model, reasoning):
        with httpx.Client(transport=httpx.MockTransport(respond)) as http:
            yield LMStudioClient(http, "http://offline.invalid", model, reasoning=reasoning)

    monkeypatch.setattr("research_agent.cli.local_client", local_client)
    assert main(["eval-screening", "--setup", "fixture", "--reasoning", reasoning, "--model", "loaded-id"]) == 0
    assert len(requests) == 4
    for request in requests:
        assert request["messages"][0]["content"] == SYSTEM_PROMPT
        assert request["response_format"]["json_schema"]["schema"] == DECISION_SCHEMA
        assert request["chat_template_kwargs"]["enable_thinking"] is (reasoning == "on")
        assert request.get("reasoning_effort") == ("none" if reasoning == "off" else None)
    result = json.loads((RESULTS / "fixture.json").read_text(encoding="utf-8"))
    assert result["model"]["id"] == "loaded-id"
    assert result["model"]["context_length"] == 65536
    assert result["reasoning"] == reasoning
    assert result["unparseable"] == 1
    assert result["overall"]["fp"] == 1
    assert result["papers"][2]["unparseable"]
    assert result["papers"][2]["decision"] == "unsure"
    assert result["papers"][2]["tokens_out"] == 3
    assert result["metrics"]["tokens_in"] == {"mean": 10, "total": 40}
    assert result["metrics"]["tokens_out"] == {"mean": 3, "total": 12}
    assert result["metrics"]["seconds"]["total"] > 0
    assert "Unparseable: 1" in capsys.readouterr().out
    assert main(["eval-screening", "--recorded", str(FIXTURES / "screening_setup_recorded.csv"),
                 "--setup", "recorded"]) == 0
    capsys.readouterr()
    assert main(["screening-report"]) == 0
    table = capsys.readouterr().out
    assert "| fixture | 50.00% | 50.00% | 1/1/1/1 | 100.00% | 3.00 |" in table
    assert "| recorded | 50.00% | 50.00% | 1/1/1/1 | 100.00% | n/a | n/a | n/a | No |" in table


@pytest.mark.parametrize("invalid", ["", "maybe"])
def test_setup_rejects_bad_labels_before_model_client(labels, invalid, monkeypatch, capsys):
    content = labels.read_text(encoding="utf-8").replace(",none,include,", f",none,{invalid},")
    labels.write_text(content, encoding="utf-8")
    monkeypatch.setattr("research_agent.cli.local_client", lambda **_: pytest.fail("Model client called"))
    assert main(["eval-screening", "--setup", "fixture"]) == 2
    error = capsys.readouterr().err
    assert "Row 2: label must be include or exclude." in error
    assert "Next: Fill every label" in error
    assert not RESULTS.exists()
