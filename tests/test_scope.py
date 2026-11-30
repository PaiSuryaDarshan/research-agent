import json

import pytest

from research_agent.cli import main
from research_agent.pipeline import Pipeline


@pytest.fixture
def paused_scope(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run = Pipeline.create("Carbon capture")
    state_path = run.folder / "state.json"
    scope_path = run.folder / "scope.json"
    run.state["status"] = "awaiting_approval"
    run.state["steps"]["queries"]["status"] = "done"
    state_path.write_text(json.dumps(run.state), encoding="utf-8")
    queries = ["carbon capture", "carbon membranes", "carbon sorbents", "carbon regeneration"]
    scope_path.write_text(json.dumps({
        "anchor": "carbon",
        "questions": ["How stable?", "How efficient?"],
        "queries": queries,
        "query_details": [
            {"query": query, "branch": "original", "anchor_appended": True} for query in queries
        ],
    }), encoding="utf-8")
    return state_path, scope_path


def test_scope_prints_without_writing(paused_scope, capsys):
    state_path, scope_path = paused_scope
    originals = [path.read_bytes() for path in paused_scope]
    assert main(["scope", str(state_path.parent)]) == 0
    output = capsys.readouterr().out
    assert "Anchor: carbon" in output
    assert "1. How stable?" in output
    assert "4. carbon regeneration" in output
    assert "Approve with:" in output
    assert [path.read_bytes() for path in paused_scope] == originals


def test_scope_edits_use_original_numbers_and_keep_details_in_sync(paused_scope, capsys):
    state_path, scope_path = paused_scope
    assert main([
        "scope", str(state_path.parent),
        "--add-query", "Direct-Air Capture", "--replace-query", "3", "amine stability",
        "--remove-query", "1", "--remove-query", "4", "--set-anchor", "amine capture",
        "--add-query", "direct air capture", "--add-question", "What degrades?",
        "--remove-question", "1",
    ]) == 0
    scope = json.loads(scope_path.read_text(encoding="utf-8"))
    assert scope["anchor"] == "amine capture"
    assert scope["questions"] == ["How efficient?", "What degrades?"]
    assert scope["queries"] == ["carbon membranes", "amine stability", "Direct-Air Capture"]
    assert scope["query_details"] == [
        {"query": "carbon membranes", "branch": "original", "anchor_appended": True},
        {"query": "amine stability", "branch": "manual", "anchor_appended": False},
        {"query": "Direct-Air Capture", "branch": "manual", "anchor_appended": False},
    ]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    edit, = state["scope_edits"]
    assert edit["at"].endswith("+00:00")
    assert edit["changes"]["anchor"] == {"before": "carbon", "after": "amine capture"}
    assert edit["changes"]["queries"]["after"] == scope["queries"]
    assert set(scope_path.parent.iterdir()) == set(paused_scope)
    output = capsys.readouterr()
    assert "Warning: query 1 contains no words from anchor" in output.err
    assert "3. Direct-Air Capture [manual; anchor appended: no]" in output.out
    assert "Approve with:" in output.out


def test_fallback_warning_is_cleared_only_when_queries_change(paused_scope, capsys):
    state_path, scope_path = paused_scope
    plan = json.loads(scope_path.read_text(encoding="utf-8"))
    plan["query_source"] = "fallback"
    scope_path.write_text(json.dumps(plan), encoding="utf-8")
    assert main(["scope", str(state_path.parent), "--add-question", "What degrades?"]) == 0
    assert "WARNING: query generation failed" in capsys.readouterr().out
    assert main(["scope", str(state_path.parent), "--add-query", "carbon sorbent degradation"]) == 0
    assert "WARNING: query generation failed" not in capsys.readouterr().out
    assert "query_source" not in json.loads(scope_path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("flags", "message"), [
    (["--add-query", " "], "Query cannot be empty"),
    (["--add-question", ""], "Question cannot be empty"),
    (["--set-anchor", ""], "Anchor cannot be empty"),
    (["--replace-query", "1", ""], "Query cannot be empty"),
    (["--replace-query", "zero", "new"], "expects a query number"),
    (["--remove-query", "0"], "out of range"),
    (["--remove-question", "3"], "out of range"),
    (["--remove-query", "1", "--replace-query", "1", "new"], "also being removed"),
    ([value for i in range(1, 5) for value in ("--remove-query", str(i))], "1 to 10 queries"),
    ([value for i in range(7) for value in ("--add-query", f"new {i}")], "1 to 10 queries"),
])
def test_invalid_scope_edits_leave_both_files_unchanged(paused_scope, capsys, flags, message):
    originals = [path.read_bytes() for path in paused_scope]
    assert main(["scope", str(paused_scope[0].parent), *flags]) == 2
    assert message in capsys.readouterr().err
    assert [path.read_bytes() for path in paused_scope] == originals


@pytest.mark.parametrize("flags", [[], ["--add-query", "new"]])
def test_scope_refuses_runs_outside_approval_pause(paused_scope, capsys, flags):
    state_path, scope_path = paused_scope
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["status"] = "done"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    original = scope_path.read_bytes()
    assert main(["scope", str(state_path.parent), *flags]) == 2
    error = capsys.readouterr().err
    assert "only while the run is awaiting_approval" in error
    assert f'Next: research-agent status "{state_path.parent.as_posix()}"' in error
    assert scope_path.read_bytes() == original
