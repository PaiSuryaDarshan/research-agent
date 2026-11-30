import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from research_agent import pipeline
from research_agent.cli import main
from research_agent.llm.lmstudio import LMStudioError


@pytest.fixture
def stages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    plan = {
        "anchor": "carbon capture",
        "questions": ["Which materials work?"],
        "queries": ["carbon capture sorbents"],
        "query_details": [
            {"query": "carbon capture sorbents", "branch": "materials", "anchor_appended": False},
        ],
    }

    def save_run(*args, runs_dir, **kwargs):
        folder = runs_dir / "discovery"
        folder.mkdir()
        return folder

    actions = SimpleNamespace(
        generate=Mock(return_value=plan),
        discover=Mock(return_value=([], SimpleNamespace(kept=8))),
        save_run=Mock(side_effect=save_run),
        screen_run=Mock(return_value={"kept": 5, "total_tokens": 1200, "minutes_taken": 1.25}),
    )
    for name, mock in vars(actions).items():
        monkeypatch.setattr(pipeline, name, mock)
    monkeypatch.setattr(pipeline, "local_client", lambda: nullcontext("fake client"))
    return actions


def run_folder():
    folder, = Path("data/runs").iterdir()
    return folder


def read_state(folder):
    return json.loads((folder / "state.json").read_text(encoding="utf-8"))


def test_new_run_pauses_at_approval(stages, capsys):
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    state = read_state(folder)
    assert state["status"] == "awaiting_approval"
    assert state["step_order"] == ["queries", "approve_scope", "discover", "screen"]
    assert state["steps"]["queries"]["status"] == "done"
    assert state["steps"]["approve_scope"]["attempts"] == 0
    assert (folder / "scope.json").is_file()
    stages.discover.assert_not_called()
    output = capsys.readouterr().out
    assert "Anchor: carbon capture" in output
    assert "Which materials work?" in output
    assert "carbon capture sorbents" in output
    assert "You can edit scope.json" in output
    assert f"Approve with: research-agent run --resume {folder} --approve" in output


def test_resume_with_approval_finishes_and_reuses_options(stages, capsys):
    assert main([
        "run", "Capture", "--max-per-query", "12", "--max-candidates", "9", "--criteria", "Lab studies",
    ]) == 0
    folder = run_folder()
    capsys.readouterr()
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    state = read_state(folder)
    assert state["status"] == "done"
    assert all(step["status"] == "done" and step["attempts"] == 1 for step in state["steps"].values())
    stages.generate.assert_called_once_with("Capture")
    stages.discover.assert_called_once_with(
        "Capture", ["carbon capture sorbents"], 12, max_candidates=9, feedback_anchor="carbon capture",
    )
    assert stages.save_run.call_args.kwargs["runs_dir"] == folder
    assert state["steps"]["discover"]["paths"]["discovery"] == "discovery"
    stages.screen_run.assert_called_once_with(folder / "discovery", "fake client", criteria="Lab studies")
    output = capsys.readouterr().out
    assert "Kept after discovery: 8" in output
    assert "Kept after screening: 5" in output
    assert "Screening tokens: 1200 | Minutes: 1.25" in output
    assert f"Run folder: {folder}" in output


def test_resume_skips_done_steps(stages):
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    assert main(["run", "--resume", str(folder)]) == 0
    stages.generate.assert_called_once()
    stages.discover.assert_not_called()
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    assert main(["run", "--resume", str(folder)]) == 0
    for stage in vars(stages).values():
        stage.assert_called_once()


def test_resume_after_interrupted_screen_reuses_discovery(stages):
    stages.screen_run.side_effect = [KeyboardInterrupt, stages.screen_run.return_value]
    with pytest.raises(KeyboardInterrupt):
        main(["run", "Capture", "--yes"])
    folder = run_folder()
    assert main(["run", "--resume", str(folder)]) == 0
    state = read_state(folder)
    assert state["steps"]["screen"]["attempts"] == 2
    stages.generate.assert_called_once()
    stages.discover.assert_called_once()
    stages.save_run.assert_called_once()
    assert stages.screen_run.call_args.args[0] == folder / "discovery"


def test_resume_uses_edited_scope(stages):
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    scope_path = folder / "scope.json"
    scope = json.loads(scope_path.read_text(encoding="utf-8"))
    scope.update(anchor="direct air capture", queries=["solid sorbents"], questions=["What degrades?"])
    scope_path.write_text(json.dumps(scope), encoding="utf-8")
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    assert stages.discover.call_args.args[1] == ["solid sorbents"]
    assert stages.discover.call_args.kwargs["feedback_anchor"] == "direct air capture"
    assert stages.save_run.call_args.kwargs["questions"] == ["What degrades?"]
    assert stages.save_run.call_args.kwargs["query_details"][0]["query"] == "solid sorbents"


def test_retry_succeeds_on_second_attempt(stages):
    stages.generate.side_effect = [LMStudioError("unavailable"), stages.generate.return_value]
    assert main(["run", "Capture"]) == 0
    step = read_state(run_folder())["steps"]["queries"]
    assert (step["status"], step["attempts"], step["error"]) == ("done", 2, None)


@pytest.mark.parametrize("legacy_checkpoint", [False, True])
def test_failed_step_gets_fresh_attempts_on_resume(stages, capsys, legacy_checkpoint):
    stages.discover.side_effect = pipeline.OpenAlexError("OpenAlex unavailable")
    assert main(["run", "Capture", "--yes"]) == 2
    folder = run_folder()
    state = read_state(folder)
    step = state["steps"]["discover"]
    assert state["status"] == "failed"
    assert (step["status"], step["attempts"], step["error"]) == ("failed", 2, "OpenAlex unavailable")
    assert step["total_attempts"] == 2
    assert step["started_at"] and step["finished_at"]
    assert "OpenAlex unavailable" in capsys.readouterr().err
    assert stages.discover.call_count == 2
    stages.screen_run.assert_not_called()
    if legacy_checkpoint:
        for saved_step in state["steps"].values():
            del saved_step["total_attempts"]
        (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")

    stages.discover.side_effect = None
    assert main(["run", "--resume", str(folder)]) == 0
    state = read_state(folder)
    assert state["status"] == "done"
    step = state["steps"]["discover"]
    assert (step["status"], step["attempts"], step["total_attempts"]) == ("done", 1, 3)
    for name in ("queries", "approve_scope"):
        assert state["steps"][name]["total_attempts"] == 1
    stages.generate.assert_called_once()
    assert stages.discover.call_count == 3
    stages.save_run.assert_called_once()
    stages.screen_run.assert_called_once()


def test_yes_finishes_without_pause(stages, capsys):
    assert main(["run", "Capture", "--yes", "--setup", "budget"]) == 0
    state = read_state(run_folder())
    assert state["setup"] == "budget"
    assert state["status"] == "done"
    assert state["steps"]["approve_scope"]["status"] == "done"
    assert "Approve with:" not in capsys.readouterr().out
    stages.screen_run.assert_called_once()
