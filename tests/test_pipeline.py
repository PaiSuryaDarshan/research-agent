import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest

from research_agent import pipeline
from research_agent.agents.research.models import DiscoveryStats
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
        confirm_scope=Mock(return_value=True),
        discover=Mock(return_value=([], DiscoveryStats(
            per_query_hits={}, total_before_dedup=0, total_after_dedup=0, api_calls=0, kept=8,
        ))),
        save_run=Mock(side_effect=save_run),
        screen_run=Mock(return_value={"kept": 5, "total_tokens": 1200, "minutes_taken": 1.25}),
    )
    for name, mock in vars(actions).items():
        monkeypatch.setattr(pipeline, name, mock)
    monkeypatch.setattr(pipeline, "local_client", lambda: nullcontext(SimpleNamespace(
        model="fake-qwen", calls=2, total_tokens_in=30, total_tokens_out=12,
    )))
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
    stages.confirm_scope.assert_not_called()
    assert (folder / "scope.json").is_file()
    stages.discover.assert_not_called()
    output = capsys.readouterr().out
    assert "Anchor: carbon capture" in output
    assert "Which materials work?" in output
    assert "carbon capture sorbents" in output
    assert "Use research-agent scope" in output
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
    assert state["approval"]["method"] == "popup"
    assert state["approval"]["at"].endswith("+00:00")
    assert stages.confirm_scope.call_args.args[0] == {**stages.generate.return_value, "topic": "Capture"}
    assert all(step["status"] == "done" and step["attempts"] == 1 for step in state["steps"].values())
    assert stages.generate.call_args.args == ("Capture",)
    assert stages.generate.call_args.kwargs["client"].model == "fake-qwen"
    stages.discover.assert_called_once_with(
        "Capture", ["carbon capture sorbents"], 12, max_candidates=9, feedback_anchor="carbon capture",
        sources=("openalex", "arxiv"),
    )
    assert stages.save_run.call_args.kwargs["runs_dir"] == folder
    assert state["steps"]["discover"]["paths"]["discovery"] == "discovery"
    stages.screen_run.assert_called_once_with(
        folder / "discovery", stages.generate.call_args.kwargs["client"], criteria="Lab studies", progress=ANY,
    )
    output = capsys.readouterr().out
    assert "Kept after discovery: 8" in output
    assert "arXiv: 0 hits, 0 matched, 0 arXiv-only kept" in output
    assert "Kept after screening: 5" in output
    assert "Screening tokens: 1200 | Minutes: 1.25" in output
    assert f"Run folder: {folder}" in output


def test_run_records_step_traces_and_status_totals(stages, monkeypatch, capsys):
    tick = iter(range(100))
    monkeypatch.setattr(pipeline, "monotonic", lambda: next(tick))
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    steps = read_state(folder)["steps"]
    for name, step in steps.items():
        assert step["started_at"].endswith("+00:00") and step["finished_at"].endswith("+00:00")
        assert step["seconds"] == (2 if name == "approve_scope" else 1)
    for name in ("queries", "screen"):
        step = steps[name]
        assert (step["model"], step["tokens_in"], step["tokens_out"], step["calls"]) == ("fake-qwen", 30, 12, 2)
    capsys.readouterr()
    assert main(["status", str(folder)]) == 0
    output = capsys.readouterr().out
    assert "seconds: 1.00 | model: fake-qwen | tokens_in: 30 | tokens_out: 12 | calls: 2" in output
    assert "Totals: 5.00 seconds | tokens_in: 60 | tokens_out: 24 | calls: 4" in output


def test_run_default_cap_and_screening_progress(stages, capsys):
    stats = stages.screen_run.return_value

    def screen(*args, progress, **kwargs):
        for done in range(1, 122):
            progress(done, 121, 0)
        return stats

    stages.screen_run.side_effect = screen
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    assert read_state(folder)["options"]["max_candidates"] == 1000
    capsys.readouterr()
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    assert stages.discover.call_args.kwargs["max_candidates"] == 1000
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("Screened ")] == [
        "Screened 50/121 (0 cached)", "Screened 100/121 (0 cached)", "Screened 121/121 (0 cached)",
    ]


def test_run_persists_no_arxiv_through_resume(stages):
    assert main(["run", "Capture", "--no-arxiv"]) == 0
    folder = run_folder()
    assert read_state(folder)["options"]["no_arxiv"] is True
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    assert stages.discover.call_args.kwargs["sources"] == ("openalex",)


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
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    with pytest.raises(KeyboardInterrupt):
        main(["run", "--resume", str(folder), "--approve"])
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
    del scope["query_details"]
    scope_path.write_text(json.dumps(scope), encoding="utf-8")
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    assert stages.discover.call_args.args[1] == ["solid sorbents"]
    assert stages.discover.call_args.kwargs["feedback_anchor"] == "direct air capture"
    assert stages.save_run.call_args.kwargs["questions"] == ["What degrades?"]
    expected_details = [{"query": "solid sorbents", "branch": "manual", "anchor_appended": False}]
    assert stages.save_run.call_args.kwargs["query_details"] == expected_details
    assert json.loads(scope_path.read_text(encoding="utf-8"))["query_details"] == expected_details


def test_retry_succeeds_on_second_attempt(stages):
    stages.generate.side_effect = [LMStudioError("unavailable"), stages.generate.return_value]
    assert main(["run", "Capture"]) == 0
    step = read_state(run_folder())["steps"]["queries"]
    assert (step["status"], step["attempts"], step["error"]) == ("done", 2, None)


@pytest.mark.parametrize("legacy_checkpoint", [False, True])
def test_failed_step_gets_fresh_attempts_on_resume(stages, capsys, legacy_checkpoint):
    stages.discover.side_effect = pipeline.OpenAlexError("OpenAlex unavailable")
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    assert main(["run", "--resume", str(folder), "--approve"]) == 2
    state = read_state(folder)
    step = state["steps"]["discover"]
    assert state["status"] == "failed"
    assert (step["status"], step["attempts"], step["error"]) == ("failed", 2, "OpenAlex unavailable")
    assert step["total_attempts"] == 2
    assert step["started_at"] and step["finished_at"]
    assert capsys.readouterr().err.splitlines() == [
        "Step discover failed: OpenAlex unavailable",
        f'Next: research-agent run --resume "{folder.as_posix()}"',
    ]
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


@pytest.mark.parametrize("failure", [None, RuntimeError("No desktop")])
def test_popup_decline_leaves_run_awaiting_approval(stages, capsys, failure):
    stages.confirm_scope.return_value = False
    stages.confirm_scope.side_effect = failure
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    assert main(["run", "--resume", str(folder), "--approve"]) == 3
    assert capsys.readouterr().err.splitlines() == [
        "Scope not approved (pop-up cancelled or unavailable).",
        f'Next: research-agent scope "{folder.as_posix()}"',
    ]
    state = read_state(folder)
    assert state["status"] == "awaiting_approval"
    assert "approval" not in state
    stages.discover.assert_not_called()


def test_scope_changed_during_popup_requires_new_approval(stages):
    assert main(["run", "Capture"]) == 0
    folder = run_folder()

    def change_scope(_scope):
        path = folder / "scope.json"
        edited = json.loads(path.read_text(encoding="utf-8"))
        edited["queries"] = ["different query"]
        path.write_text(json.dumps(edited), encoding="utf-8")
        return True

    stages.confirm_scope.side_effect = change_scope
    assert main(["run", "--resume", str(folder), "--approve"]) == 2
    stages.discover.assert_not_called()
    assert main(["run", "--resume", str(folder)]) == 0
    assert read_state(folder)["status"] == "awaiting_approval"
    stages.confirm_scope.side_effect = None
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    assert stages.discover.call_args.args[1] == ["different query"]


def test_popup_unavailable_without_visible_window_station(monkeypatch):
    user32 = SimpleNamespace(
        GetProcessWindowStation=Mock(return_value=42),
        GetUserObjectInformationW=Mock(return_value=1),
        MessageBoxW=Mock(),
    )
    monkeypatch.setattr(pipeline.sys, "platform", "win32")
    monkeypatch.setattr(pipeline.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    assert pipeline.confirm_scope({}) is False
    user32.MessageBoxW.assert_not_called()


def test_fallback_is_saved_and_warned_in_cli_and_popup(stages, monkeypatch, capsys):
    stages.generate.return_value["query_source"] = "fallback"
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    saved = json.loads((folder / "scope.json").read_text(encoding="utf-8"))
    assert saved["query_source"] == "fallback"
    assert stages.generate.call_args.kwargs["diagnostics_path"] == folder / "query_generation.json"
    output = capsys.readouterr().out
    assert output.index(pipeline.FALLBACK_WARNING) < output.index("Anchor:")
    assert main(["status", str(folder)]) == 0
    assert "queries: fallback (see query_generation.json)" in capsys.readouterr().out

    def visible_station(_station, _index, flags, _size, _needed):
        flags._obj[2] = 1
        return 1

    user32 = SimpleNamespace(
        GetProcessWindowStation=Mock(return_value=42),
        GetUserObjectInformationW=visible_station,
        MessageBoxW=Mock(return_value=1),
    )
    monkeypatch.setattr(pipeline.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    stages.confirm_scope.side_effect = pipeline._show_scope_dialog
    assert main(["run", "--resume", str(folder), "--approve"]) == 0
    assert pipeline.FALLBACK_WARNING in user32.MessageBoxW.call_args.args[1]
    assert stages.discover.call_args.kwargs["feedback_anchor"] is None


@pytest.mark.parametrize(("content", "problem"), [
    ("{", "Cannot read scope.json"),
    ('{"anchor": 3, "questions": [], "queries": ["query"]}', "anchor"),
    ('{"anchor": null, "questions": [3], "queries": ["query"]}', "questions"),
    ('{"anchor": null, "questions": [], "queries": [" "]}', "queries"),
    (json.dumps({"anchor": None, "questions": [], "queries": ["query"] * 11}), "queries"),
])
def test_invalid_scope_stops_resume_before_popup(stages, capsys, content, problem):
    assert main(["run", "Capture"]) == 0
    folder = run_folder()
    (folder / "scope.json").write_text(content, encoding="utf-8")
    assert main(["run", "--resume", str(folder), "--approve"]) == 2
    error = capsys.readouterr().err
    assert "scope.json" in error and problem in error
    assert f'Next: research-agent scope "{folder.as_posix()}" --help' in error
    stages.confirm_scope.assert_not_called()
    stages.discover.assert_not_called()


def test_yes_is_rejected(stages, capsys):
    with pytest.raises(SystemExit) as error:
        main(["run", "Capture", "--yes"])
    assert error.value.code == 2
    output = capsys.readouterr().err
    assert "unrecognized arguments: --yes" in output
    assert "Next: research-agent --help" in output
    stages.generate.assert_not_called()


def test_query_model_failure_prints_resume_command(stages, capsys):
    stages.generate.side_effect = LMStudioError("Could not reach LM Studio.")
    assert main(["run", "Capture"]) == 2
    folder = run_folder()
    assert capsys.readouterr().err.splitlines() == [
        "Step queries failed: Could not reach LM Studio. Start the LM Studio server and load the configured model before retrying.",
        f'Next: research-agent run --resume "{folder.as_posix()}"',
    ]
