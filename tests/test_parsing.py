import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

import pytest

from research_agent import cli
from research_agent.agents.research import parse_runner, parsing
from research_agent.llm import lmstudio_lifecycle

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
    contents = {
        "markdown.md": "artifact",
        "middle_json.json": json.dumps({"pages": [{"page_idx": 0, "blocks": [
            {"type": "text", "bbox": [0, 0, 1, 1], "content": "artifact"}
        ]}]}),
        "structured_content.json": '{"pages":[]}',
    }
    with ZipFile(output / "raw/document.zip", "w") as archive:
        for name, content in contents.items():
            archive.writestr(f"inside/{name}", content)
        if extra is not None:
            archive.writestr(extra, "unsafe")
    return 0


def fake_commands(monkeypatch, *, vram="2500", processes="No running processes found"):
    def check_output(command, **kwargs):
        if command[0] == "git":
            return COMMIT + "\n"
        assert command[0] == "nvidia-smi"
        return vram if "--query-gpu=memory.used" in command else processes

    monkeypatch.setattr(parsing, "owned_output", check_output)
    monkeypatch.setattr(lmstudio_lifecycle.shutil, "which", lambda _: None)


def test_selection_dry_run_force_and_limit(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path, 4)
    (entries[0] / "paper.pdf").unlink()
    complete = entries[1] / "mineru"
    complete.mkdir()
    write_json(complete / "parse.json", {"status": "ok", "runner_id": parsing.RUNNER,
                                         "input_sha256": SHA, "provenance_summary": {"blocks": 1}})
    (complete / "provenance.jsonl").write_text('{"block_id":"p0-b0"}\n')
    for name in parsing.ARTIFACTS:
        (complete / name).write_text("artifact")

    def forbidden(*args, **kwargs):
        pytest.fail("dry-run must not run subprocesses")

    monkeypatch.setattr(parsing, "owned_output", forbidden)
    monkeypatch.setattr(parsing, "invoke", forbidden)
    monkeypatch.setattr(lmstudio_lifecycle.shutil, "which", forbidden)
    result = parsing.parse_run(folder, library=library, dry_run=True, limit=1)
    assert result["selected"] == result["missing_pdf"] == result["skipped_already_parsed"] == 1
    assert [row["key"] for row in result["papers"] if row["status"] == "pending"] == [entries[2].name]
    forced = parsing.parse_run(folder, library=library, dry_run=True, force=True, limit=1)
    assert [row["key"] for row in forced["papers"] if row["status"] == "pending"] == [entries[1].name]
    assert not (folder / "parse.json").exists()


@pytest.mark.parametrize(("vram", "processes"), [("6200", ""), ("2500", r"C:\apps\LM Studio.exe"),
    ("2500", "| 0 N/A N/A 123 C C:\\apps\\worker.exe 450MiB |")])
def test_gpu_guard_and_next_command(tmp_path, monkeypatch, capsys, vram, processes):
    folder, library, _ = fixtures(tmp_path)
    fake_commands(monkeypatch, vram=vram, processes=processes)
    monkeypatch.setattr(cli, "parse_run", lambda path, **kwargs: parsing.parse_run(path, library=library, **kwargs))
    monkeypatch.setattr(lmstudio_lifecycle.shutil, "which", lambda _: pytest.fail("unexpected lms lookup"))
    assert cli.main(["parse", str(folder)]) == 4
    message = capsys.readouterr().err
    assert "GPU busy (" in message and "MinerU needs ~5.5 GB." in message
    assert "Unload your model in LM Studio, then run: research-agent parse " in message
    assert parsing._read_json(folder / "parse.json")["exit_code"] == 4
    assert parsing._read_json(folder / "state.json")["steps"]["parse"]["exit_code"] == 4


def test_missing_nvidia_smi(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("nvidia-smi")

    monkeypatch.setattr(parsing, "owned_output", missing)
    with pytest.raises(parsing.ParseError, match="nvidia-smi"):
        parsing._gpu_guard()


def test_gpu_refusal_leaves_existing_library_artifacts_unmodified(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path)
    output = entries[0] / "mineru"
    output.mkdir()
    for name in parsing.ARTIFACTS:
        (output / name).write_text("legacy content")
    write_json(output / "parse.json", {"status": "ok", "runner_id": parsing.RUNNER, "input_sha256": SHA})
    fake_commands(monkeypatch, processes="LM Studio.exe")
    with pytest.raises(parsing.GpuBusy):
        parsing.parse_run(folder, library=library)
    assert not (output / "provenance.jsonl").exists()


def test_mineru_timeout_records_failed_paper_and_retry(tmp_path, monkeypatch, capsys):
    folder, library, _ = fixtures(tmp_path, 1)
    fake_commands(monkeypatch)

    def timeout(*args):
        raise ValueError("MinerU timed out after 900 seconds. Its process tree was stopped.")

    monkeypatch.setattr(parsing, "invoke", timeout)
    monkeypatch.setattr(cli, "parse_run", lambda path, **kw: parsing.parse_run(path, library=library, **kw))
    assert cli.main(["parse", str(folder)]) == 2
    report = parsing._read_json(folder / "parse.json")
    assert report["failed"] == 1 and report["status"] == "failed"
    assert "timed out after 900 seconds" in report["papers"][0]["reason"]
    assert "Next: research-agent parse" in capsys.readouterr().err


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
    assert record["provenance_summary"]["exact_match_percent"] == 100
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


@pytest.mark.parametrize(("pages", "budget", "hang"), [(2, 900, False), (25, 1500, True)])
def test_owned_server_cleanup_on_subprocess_failure(tmp_path, monkeypatch, pages, budget, hang):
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
        returncode = None if hang else 1

        def communicate(self, *, timeout):
            assert timeout == budget
            if hang:
                raise parse_runner.subprocess.TimeoutExpired("mineru", timeout)
            return None, None

        def poll(self):
            return self.returncode

        def kill(self):
            events.append("kill redirector")
            self.returncode = 1

        def wait(self, *, timeout):
            assert timeout == 5
            return 1

    def popen(command, **options):
        assert Path(command[2]).name == "parse_runner.py"
        assert command[3:6] == ["--owned-job", "test-job", str(setup / ".venvs/mineru-cuda/Scripts/python.exe")]
        assert options["cwd"] == setup
        assert options["stdin"] == parse_runner.subprocess.DEVNULL
        events.append("start runner")
        return FakeProcess()

    monkeypatch.setattr(parse_runner, "os", type("Windows", (), {"name": "nt"}))
    monkeypatch.setattr(parse_runner, "_windows_job", fake_job)
    monkeypatch.setattr(parse_runner.subprocess, "Popen", popen)
    monkeypatch.setattr(parse_runner, "owned_output", lambda *args, **kwargs: str(pages))
    if hang:
        with pytest.raises(ValueError, match="MinerU timed out after 1500 seconds"):
            parse_runner.invoke(setup, tmp_path / "paper.pdf", output)
    else:
        assert parse_runner.invoke(setup, tmp_path / "paper.pdf", output) == 1
    expected = ["open job", "start runner", "close job (kills server)"]
    assert events == expected + (["kill redirector"] if hang else [])


def test_hanging_gpu_probe_stops_tree_and_records_failure(tmp_path, monkeypatch, capsys):
    folder, library, _ = fixtures(tmp_path)
    events = []

    @contextmanager
    def job():
        try:
            yield "test-job"
        finally:
            events.append("closed whole job")

    class HangingProbe:
        def communicate(self, *, timeout):
            assert timeout == 60
            raise parse_runner.subprocess.TimeoutExpired("nvidia-smi", timeout)

        def poll(self):
            return None

        def kill(self):
            events.append("killed redirector")

        def wait(self, *, timeout):
            assert timeout == 5

    def popen(command, **options):
        assert command[5] == "nvidia-smi"
        assert options["stdin"] == parse_runner.subprocess.DEVNULL
        return HangingProbe()

    monkeypatch.setattr(parse_runner, "os", type("Windows", (), {"name": "nt"}))
    monkeypatch.setattr(parse_runner, "_windows_job", job)
    monkeypatch.setattr(parse_runner.subprocess, "Popen", popen)
    monkeypatch.setattr(cli, "parse_run", lambda path, **kw: parsing.parse_run(path, library=library, **kw))
    assert cli.main(["parse", str(folder)]) == 2
    assert events == ["closed whole job", "killed redirector"]
    assert "nvidia-smi timed out after 60 seconds" in parsing._read_json(folder / "parse.json")["error"]
    assert "Next: research-agent parse" in capsys.readouterr().err


LOADED_MODEL = {
    "modelKey": "local/qwen", "path": "local/qwen/Qwen.gguf",
    "identifier": "hermes-qwen", "contextLength": 32768, "parallel": 2,
    "ttlMs": 90000, "loadConfig": {"gpu": {"ratio": 0.75}},
}


def fake_lms(monkeypatch, folder, *, reload_fails=False, processes="", vrams=None,
             model=LOADED_MODEL, reloaded=None):
    events = []
    loaded = [model]
    vrams = iter(vrams or ())
    path = folder / lmstudio_lifecycle.RESTORE_FILE

    def command(args, **kwargs):
        if args[0] == "nvidia-smi":
            assert 0 < kwargs["timeout"] <= 60
            if "--query-gpu=memory.used" in args:
                events.append("vram")
                return next(vrams, "1000" if not loaded else "2000")
            return processes
        if args[0] == "git":
            assert kwargs["timeout"] == 30
            return COMMIT
        assert args[0] == "lms"
        assert 0 < kwargs["timeout"] <= (180 if args[1] == "load" else 60)
        if args[1:] == ["ps", "--json"]:
            return json.dumps(loaded)
        if args[1:] == ["unload", "--all"]:
            assert path.is_file()
            assert parsing._read_json(path)["models"][0]["gpu"] == "0.75"
            events.append("unload")
            loaded.clear()
            return ""
        assert args[1] == "load"
        events.append(args)
        if reload_fails:
            raise lmstudio_lifecycle.subprocess.CalledProcessError(1, args)
        loaded.append(model if reloaded is None else reloaded)
        return ""

    monkeypatch.setattr(lmstudio_lifecycle.shutil, "which", lambda _: "lms")
    monkeypatch.setattr(parsing, "owned_output", command)
    monkeypatch.setattr(lmstudio_lifecycle, "owned_output", command)
    return events, path


@pytest.mark.parametrize("failure", [None, "exit", "interrupt"])
def test_lmstudio_restores_even_after_parse_failure(tmp_path, monkeypatch, failure):
    folder, library, entries = fixtures(tmp_path, 1)
    events, path = fake_lms(monkeypatch, folder, vrams=["8500", "8000", "2000"])
    monkeypatch.setattr(parsing, "sleep", lambda _: None)

    def mineru(setup, pdf, output):
        events.append("mineru")
        assert path.is_file()
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "exit":
            return 1
        return fake_runner(output)

    monkeypatch.setattr(parsing, "invoke", mineru)
    if failure:
        with pytest.raises(KeyboardInterrupt if failure == "interrupt" else parsing.ParseError):
            parsing.parse_run(folder, library=library, manage_lmstudio=True)
    else:
        assert parsing.parse_run(folder, library=library, manage_lmstudio=True)["done"] == 1
    assert (entries[0] / "mineru").exists() == (failure is None)
    assert not path.exists()
    assert events == ["vram", "unload", "vram", "vram", "mineru", [
        "lms", "load", "--yes", "--identifier", "hermes-qwen", "--context-length", "32768",
        "--gpu", "0.75", "--parallel", "2", "--ttl", "90", "--", "local/qwen",
    ]]


def test_failed_restore_prints_manual_commands_and_keeps_file(tmp_path, monkeypatch, capsys):
    folder, library, _ = fixtures(tmp_path, 1)
    _, path = fake_lms(monkeypatch, folder, reload_fails=True)
    monkeypatch.setattr(parsing, "invoke", lambda setup, pdf, output: fake_runner(output))
    monkeypatch.setattr(cli, "parse_run", lambda folder, **kw: parsing.parse_run(folder, library=library, **kw))
    assert cli.main(["parse", str(folder), "--manage-lmstudio"]) == 2
    message = capsys.readouterr().err
    assert "Next: research-agent lmstudio-restore" in message
    assert "lms load '--yes' '--identifier' 'hermes-qwen' '--context-length' '32768' '--gpu' '0.75'" in message
    assert path.is_file()


def test_manual_restore_command(tmp_path, monkeypatch):
    folder, library, _ = fixtures(tmp_path, 1)
    events, path = fake_lms(monkeypatch, folder)
    models = lmstudio_lifecycle._snapshot("lms")
    write_json(path, {"models": models})
    monkeypatch.setattr(cli, "restore_run_models", lambda folder: parsing.restore_run_models(folder, library=library))
    assert cli.main(["lmstudio-restore", str(folder)]) == 0
    assert not path.exists()
    assert events == []


def test_custom_engine_config_and_context_are_verified(tmp_path, monkeypatch):
    folder, library, _ = fixtures(tmp_path, 1)
    saved = LOADED_MODEL | {"engineConfigFileEnabled": True, "loadConfig": {
        "gpu": {"ratio": 0.75}, "engineConfigFileContents": '{"example": true}\n',
        "engineCwd": str(folder),
    }}
    events, path = fake_lms(monkeypatch, folder, model=saved, reloaded=saved | {"contextLength": 4096})
    monkeypatch.setattr(parsing, "invoke", lambda setup, pdf, output: fake_runner(output))
    with pytest.raises(lmstudio_lifecycle.RestoreError, match="hermes-qwen"):
        parsing.parse_run(folder, library=library, manage_lmstudio=True)
    command = events[-1]
    engine = Path(command[command.index("--engine-config-file") + 1])
    assert engine.read_bytes() == b'{"example": true}\n'
    assert command[command.index("--engine-cwd") + 1] == str(folder)
    assert path.is_file()


@pytest.mark.parametrize("process,fail", [("", False), ("LM Studio.exe", True), ("python.exe", True)])
def test_missing_lms_and_other_gpu_users(tmp_path, monkeypatch, process, fail):
    folder, library, _ = fixtures(tmp_path, 1)
    fake_commands(monkeypatch, processes=process)
    monkeypatch.setattr(parsing, "invoke", lambda setup, pdf, output: fake_runner(output))
    if fail:
        with pytest.raises(parsing.ParseError, match="Install or enable the lms CLI"):
            parsing.parse_run(folder, library=library, manage_lmstudio=True)
    else:
        assert parsing.parse_run(folder, library=library, manage_lmstudio=True)["done"] == 1


def test_other_gpu_user_is_refused_after_unload(tmp_path, monkeypatch):
    folder, library, _ = fixtures(tmp_path, 1)
    events, path = fake_lms(monkeypatch, folder, processes="python.exe")
    with pytest.raises(parsing.ParseError, match="python.exe"):
        parsing.parse_run(folder, library=library, manage_lmstudio=True)
    assert events[-1][1] == "load"
    assert not path.exists()


def test_lms_snapshot_supplements_gpu_and_refuses_missing_ratio(monkeypatch):
    listing = {k: v for k, v in LOADED_MODEL.items() if k != "loadConfig"}
    monkeypatch.setattr(lmstudio_lifecycle, "_ps", lambda _: [listing])
    extra = {"identifier": "hermes-qwen", "loadConfig": {"gpu": {"ratio": "max"}}}
    monkeypatch.setattr(lmstudio_lifecycle, "_sdk_config", lambda _: [extra])
    assert lmstudio_lifecycle._snapshot("lms")[0]["gpu"] == "1"
    extra["loadConfig"] = {}
    with pytest.raises(lmstudio_lifecycle.ModelLifecycleError, match="exact GPU offload ratio"):
        lmstudio_lifecycle._snapshot("lms")


def test_timebox_finishes_current_paper_restores_models_and_resumes(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path, 2)
    events, path = fake_lms(monkeypatch, folder)
    clock = [0.0]
    calls = []
    monkeypatch.setattr(parsing, "monotonic", lambda: clock[0])

    def runner(setup, pdf, out):
        assert path.is_file()
        calls.append(pdf.parent.name)
        clock[0] += 61
        return fake_runner(out)

    monkeypatch.setattr(parsing, "invoke", runner)
    report = parsing.parse_run(folder, library=library, max_minutes=1, manage_lmstudio=True)
    assert (report["status"], report["done"], report["left"]) == ("paused", 1, 1)
    assert calls == [entries[0].name]
    assert events[-1][1] == "load" and not path.exists()
    report = parsing.parse_run(folder, library=library, max_minutes=1, manage_lmstudio=True)
    assert (report["status"], report["done"], report["left"]) == ("done", 1, 0)
    assert calls == [entry.name for entry in entries]
    assert events[-1][1] == "load" and not path.exists()


def test_provenance_backfills_once_and_force_rebuilds(tmp_path, monkeypatch):
    folder, library, entries = fixtures(tmp_path, 1)
    output = entries[0] / "mineru"
    output.mkdir()
    working = tmp_path / "working"
    working.mkdir()
    fake_runner(working)
    parsing._unpack(working / "raw/document.zip", output)
    write_json(output / "parse.json", {
        "runner_id": parsing.RUNNER, "status": "ok", "input_sha256": SHA,
    })
    monkeypatch.setattr(parsing, "invoke", lambda *args: pytest.fail("unexpected MinerU run"))
    assert not parsing._complete(output, SHA)
    report = parsing.backfill_provenance(folder, library=library)
    assert len(report["built"]) == 1 and report["built"][0]["exact_match_percent"] == 100
    assert parsing._complete(output, SHA)
    index = output / "provenance.jsonl"
    original = index.read_bytes()
    assert parsing.backfill_provenance(folder, library=library)["already_indexed"] == 1
    assert index.read_bytes() == original
    assert len(parsing.backfill_provenance(folder, library=library, force=True)["built"]) == 1
    assert index.read_bytes() == original
    index.unlink()
    assert not parsing._complete(output, SHA)
    report = parsing.parse_run(folder, library=library)
    assert report["done"] == 0 and report["skipped_already_parsed"] == 1
    assert parsing._complete(output, SHA)
