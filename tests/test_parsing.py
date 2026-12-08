import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

import pytest

from research_agent import cli
from research_agent.agents.research import parse_runner, parsing

PDF = b"%PDF-fake"
SHA = hashlib.sha256(PDF).hexdigest()
COMMIT = "1" * 40


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def fixtures(tmp_path, n=2):
    folder, library = tmp_path / "run", tmp_path / "library"
    folder.mkdir()
    keys = [f"openalex-W{i}" for i in range(1, n + 1)]
    write_json(folder / "fetch.json", {"papers": [{"key": k, "status": "downloaded"} for k in keys]})
    write_json(folder / "state.json", {"steps": {}, "step_order": []})
    entries = []
    for i, key in enumerate(keys, 1):
        entry = library / key
        entry.mkdir(parents=True)
        (entry / "paper.pdf").write_bytes(PDF)
        write_json(entry / "meta.json", {
            "key": key, "doi": None, "arxiv_id": None,
            "openalex_id": f"https://openalex.org/W{i}", "sha256": SHA,
        })
        entries.append(entry)
    return folder, library, entries


def fake_runner(output, *, sha=SHA, extra=None):
    write_json(output / "run.json", {
        "runner_id": parsing.RUNNER, "status": "ok", "cuda_verified": True, "input_sha256": sha,
        "wall_seconds": 3.5, "seconds_per_page": 1.25, "page_count": 2,
        "package_versions": {"mineru": "4.2.2", "torch": "2.11.0+cu128"}, "llama_build": "b10000",
    })
    (output / "raw").mkdir()
    with ZipFile(output / "raw/document.zip", "w") as archive:
        for name in parsing.ARTIFACTS:
            archive.writestr(f"inside/{name}", "artifact")
        if extra is not None:
            archive.writestr(extra, "unsafe")
    return 0


def fake_commands(monkeypatch, *, vram="2500", processes="No running processes found"):
    def check_output(command, **kwargs):
        if command[0] == "git":
            return COMMIT + "\n"
        assert command[0] == "nvidia-smi"
        return vram if "--query-gpu=memory.used" in command else processes

    monkeypatch.setattr(parsing.subprocess, "check_output", check_output)


def test_selection_dry_run_force_and_limit(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path, 4)
    (entries[0] / "paper.pdf").unlink()
    complete = entries[1] / "mineru"
    complete.mkdir()
    write_json(complete / "parse.json", {"status": "ok", "runner_id": parsing.RUNNER, "input_sha256": SHA})
    for name in parsing.ARTIFACTS:
        (complete / name).write_text("artifact")

    def forbidden(*args, **kwargs):
        pytest.fail("dry-run must not run subprocesses")

    monkeypatch.setattr(parsing.subprocess, "check_output", forbidden)
    monkeypatch.setattr(parsing, "invoke", forbidden)
    result = parsing.parse_run(folder, library=library, dry_run=True, limit=1)
    assert result["selected"] == result["missing_pdf"] == result["skipped_already_parsed"] == 1
    assert [row["key"] for row in result["papers"] if row["status"] == "pending"] == [entries[2].name]
    forced = parsing.parse_run(folder, library=library, dry_run=True, force=True, limit=1)
    assert [row["key"] for row in forced["papers"] if row["status"] == "pending"] == [entries[1].name]
    assert not (folder / "parse.json").exists()


@pytest.mark.parametrize(("vram", "processes"), [("6100", ""), ("2500", r"C:\apps\llama-server.exe")])
def test_gpu_guard_and_next_command(tmp_path, monkeypatch, capsys, vram, processes):
    folder, library, _ = fixtures(tmp_path)
    fake_commands(monkeypatch, vram=vram, processes=processes)
    monkeypatch.setattr(cli, "parse_run", lambda path, **kwargs: parsing.parse_run(path, library=library, **kwargs))
    assert cli.main(["parse", str(folder)]) == 2
    message = capsys.readouterr().err
    assert "lms unload --all" in message
    assert "Next: research-agent parse" in message


def test_missing_nvidia_smi(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("nvidia-smi")

    monkeypatch.setattr(parsing.subprocess, "check_output", missing)
    with pytest.raises(parsing.ParseError, match="nvidia-smi"):
        parsing._gpu_guard()


@pytest.mark.parametrize("path", ["../escape.md", "C:/escape.md", "/escape.md", "..\\escape.md"])
def test_reject_zip_traversal(tmp_path, monkeypatch, path):
    folder, library, entries = fixtures(tmp_path)
    fake_commands(monkeypatch)
    monkeypatch.setattr(parsing, "invoke", lambda setup, pdf, out: fake_runner(out, extra=path))
    with pytest.raises(parsing.ParseError, match="Unsafe path"):
        parsing.parse_run(folder, library=library)
    assert not (entries[0] / "mineru").exists()


def test_zip_size_cap(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path)
    fake_commands(monkeypatch)
    monkeypatch.setattr(parsing, "MAX_UNPACKED_BYTES", 3)
    monkeypatch.setattr(parsing, "invoke", lambda setup, pdf, out: fake_runner(out))
    with pytest.raises(parsing.ParseError, match="unpacked limit"):
        parsing.parse_run(folder, library=library)
    assert not (entries[0] / "mineru").exists()


def test_hash_provenance_resume_and_force_failure(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path)
    fake_commands(monkeypatch)
    calls = []

    def run(setup, pdf, out):
        calls.append(pdf.parent.name)
        assert not (pdf.parent / "mineru").exists()
        return fake_runner(out, sha="incorrect" if pdf.parent == entries[1] else SHA)

    monkeypatch.setattr(parsing, "invoke", run)
    with pytest.raises(parsing.ParseError, match="SHA-256"):
        parsing.parse_run(folder, library=library)
    assert (entries[0] / "mineru").is_dir() and not (entries[1] / "mineru").exists()
    report = parsing._read_json(folder / "parse.json")
    assert report["done"] == report["failed"] == 1
    assert report["current_paper"] is None
    calls.clear()

    def succeed(setup, pdf, out):
        calls.append(pdf.parent.name)
        assert out.is_relative_to(pdf.parent)
        return fake_runner(out)

    monkeypatch.setattr(parsing, "invoke", succeed)
    result = parsing.parse_run(folder, library=library)
    assert result["done"] == result["skipped_already_parsed"] == 1
    assert calls == [entries[1].name]
    record = parsing._read_json(entries[0] / "mineru/parse.json")
    assert record["runner_id"] == parsing.RUNNER
    assert record["mineru_setup_commit"] == COMMIT
    assert record["input_sha256"] == SHA
    assert record["versions"] == {"mineru": "4.2.2", "torch": "2.11.0+cu128", "llama.cpp": "b10000"}
    assert record["pages"] == 2
    assert record["seconds"] == 3.5 and record["seconds_per_page"] == 1.25
    assert record["started_at"] <= record["finished_at"]
    assert parsing._read_json(folder / "state.json")["steps"]["parse"]["attempts"] == 2
    (entries[0] / "paper.pdf").write_bytes(b"tampered")
    with pytest.raises(parsing.ParseError, match="SHA-256"):
        parsing.parse_run(folder, library=library, force=True)
    assert parsing._read_json(entries[0] / "mineru/parse.json") == record
    assert calls == [entries[1].name]


def test_interrupted_runner_does_not_publish(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path)
    fake_commands(monkeypatch)

    def interrupt(setup, pdf, out):
        fake_runner(out)
        raise KeyboardInterrupt

    monkeypatch.setattr(parsing, "invoke", interrupt)
    with pytest.raises(KeyboardInterrupt):
        parsing.parse_run(folder, library=library)
    assert not (entries[0] / "mineru").exists()
    assert not list(entries[0].glob("_mineru-stage-*"))


def test_owned_server_cleanup_on_subprocess_failure(tmp_path, monkeypatch):
    setup = tmp_path / "mineru_setup"
    for name in (".venvs/mineru-cuda/Scripts/python.exe", ".venvs/dev/Scripts/python.exe", parse_runner.ENTRY):
        path = setup / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    output = tmp_path / "output"
    output.mkdir()
    events = []

    @contextmanager
    def fake_job():
        events.append("open job")
        try:
            yield "test-job"
        finally:
            events.append("close job (kills server)")

    class FakeProcess:
        def wait(self):
            return 1

    def popen(command, **options):
        assert command[0] == str(setup / ".venvs/mineru-cuda/Scripts/python.exe")
        assert Path(command[2]).name == "parse_runner.py"
        assert command[-1] == "test-job"
        assert options["cwd"] == setup
        events.append("start runner")
        return FakeProcess()

    monkeypatch.setattr(parse_runner, "os", type("Windows", (), {"name": "nt"}))
    monkeypatch.setattr(parse_runner, "_windows_job", fake_job)
    monkeypatch.setattr(parse_runner.subprocess, "Popen", popen)
    assert parse_runner.invoke(setup, tmp_path / "paper.pdf", output) == 1
    assert events == ["open job", "start runner", "close job (kills server)"]
