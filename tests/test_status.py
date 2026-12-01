import json
from pathlib import Path

import pytest

from research_agent.cli import main


def write_run(folder, status, topic="Biochar carbon capture"):
    folder.mkdir(parents=True)
    completed = status == "done"
    approved = status != "awaiting_approval"
    state = {
        "topic": topic,
        "status": status,
        "step_order": ["queries", "approve_scope", "discover", "screen"],
        "steps": {
            "queries": {"status": "done", "attempts": 1},
            "approve_scope": {"status": "done" if approved else "pending", "attempts": int(approved)},
            "discover": {"status": "done", "attempts": 1, "kept": 18} if approved else {
                "status": "pending", "attempts": 0,
            },
            "screen": {
                "status": "done" if completed else "failed" if status == "failed" else "pending",
                "attempts": 2 if status == "failed" else int(approved),
                "total_attempts": 3 if status == "failed" else int(approved),
            },
        },
        "scope_edits": [{"at": "2026-11-30T20:59:00+00:00"}],
    }
    if approved:
        state["approval"] = {"method": "popup", "at": "2026-11-30T21:00:00+00:00"}
    if completed:
        state["steps"]["screen"]["kept"] = 0
    if status == "failed":
        state["steps"]["screen"]["error"] = "Model unavailable"
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return folder


@pytest.mark.parametrize("status", ["running", "failed", "done", "awaiting_approval"])
def test_status_prints_saved_progress_without_writing(tmp_path, capsys, status):
    folder = write_run(tmp_path / "run", status)
    path = folder / "state.json"
    before = path.read_bytes()
    assert main(["status", str(folder)]) == 0
    output = capsys.readouterr().out
    assert "Topic: Biochar carbon capture" in output
    assert f"Run status: {status}" in output
    assert "queries: done | attempts: 1 | total_attempts: 1 | error: -" in output
    assert "Scope edits: 1" in output
    printed_folder = next(line.removeprefix("Run folder: ") for line in output.splitlines()
                          if line.startswith("Run folder: "))
    assert Path(printed_folder).resolve() == folder.resolve()
    if status == "awaiting_approval":
        assert "Approval: none" in output
        assert "Kept after discovery:" not in output
    else:
        assert "Approval: popup at 2026-11-30T21:00:00+00:00" in output
        assert "Kept after discovery: 18" in output
    if status == "done":
        assert "Kept after screening: 0" in output
    else:
        assert "Kept after screening:" not in output
    if status == "failed":
        assert "screen: failed | attempts: 2 | total_attempts: 3 | error: Model unavailable" in output
    assert path.read_bytes() == before


def test_status_defaults_to_latest_pipeline_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    runs = tmp_path / "data/runs"
    write_run(runs / "20261130-210000-000001_older", "done", "Older topic")
    write_run(runs / "20261130-210000-000002_latest", "running", "Latest topic")
    (runs / "20261130-220000_legacy-discovery").mkdir()
    assert main(["status"]) == 0
    assert "Topic: Latest topic" in capsys.readouterr().out


def test_status_with_no_runs_reports_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["status"]) == 2
    assert "No saved pipeline runs found" in capsys.readouterr().err


@pytest.mark.parametrize("path_style", ["forward", "backward", "basename"])
def test_status_resolves_folder_paths(tmp_path, monkeypatch, capsys, path_style):
    monkeypatch.chdir(tmp_path)
    folder = write_run(tmp_path / "data/runs/run with spaces", "done")
    relative = folder.relative_to(tmp_path).as_posix()
    supplied = {
        "forward": relative,
        "backward": relative.replace("/", "\\"),
        "basename": folder.name,
    }[path_style]
    assert main(["status", supplied]) == 0
    assert "Topic: Biochar carbon capture" in capsys.readouterr().out


@pytest.mark.parametrize("command", [
    ["run", "--resume"], ["scope"], ["status"], ["screen"], ["recall", "--reference", "W123"],
])
def test_missing_folder_points_to_latest_status(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)
    assert main([*command, "data\\runs\\missing"]) == 2
    message, next_line = capsys.readouterr().err.splitlines()
    assert "Run folder not found" in message
    assert "Use forward slashes" in message
    assert next_line == "Next: research-agent status"
