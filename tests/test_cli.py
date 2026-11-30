from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from research_agent import pipeline
from research_agent.cli import main


@pytest.fixture(autouse=True)
def local_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pipeline, "local_client", lambda: nullcontext(SimpleNamespace(
        model="fake", calls=0, total_tokens_in=0, total_tokens_out=0,
    )))
    monkeypatch.setattr(pipeline, "generate", lambda topic, *, client, diagnostics_path: {
        "anchor": topic, "questions": [], "queries": [topic], "query_details": [],
    })


def test_run_exits_zero(capsys):
    assert main(["run", "Battery interfaces", "--setup", "local"]) == 0
    assert "Approve with: research-agent run --resume " in capsys.readouterr().out


def test_run_echoes_topic(capsys):
    topic = "Evidence for superconductivity at ambient pressure"
    main(["run", topic])
    assert f"Anchor: {topic}" in capsys.readouterr().out.splitlines()


def test_run_defaults_to_local():
    main(["run", "Battery interfaces"])
    folder, = Path("data/runs").iterdir()
    assert pipeline.Pipeline(folder).state["setup"] == "local"


def test_run_rejects_unknown_setup(capsys):
    with pytest.raises(SystemExit) as error:
        main(["run", "Battery interfaces", "--setup", "unknown"])

    assert error.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
