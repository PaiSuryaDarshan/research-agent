import hashlib
import json
from contextlib import contextmanager

import pytest

from research_agent import cli
from research_agent.ledger import extraction
from research_agent.llm.lmstudio import LMStudioError


QUOTE = "The cell delivered 4 V."
CLAIM = {"claim": "The cell delivered 4 V.", "claim_type": "value", "quote": QUOTE,
         "numbers": [{"value": 4, "unit": "V", "quantity": "voltage"}],
         "conditions": {}, "method": ""}


def block(start, text, title, kind="text"):
    return {"block_id": f"p0-{start}", "page": 1, "type": kind, "md_start": start,
            "md_end": start + len(text), "heading_path": [{"title": title, "level": 1}],
            "bbox_norm": [0.1, 0.1, 0.7, 0.2]}


def test_chunks_keep_sections_and_tables_and_split_long_blocks():
    table = "| Cell | 4 V |"
    long = "long text " * 5000
    parts = [(QUOTE, "Results", "text"), (table, "Results", "table"),
             ("Hidden reference", "3. References", "text"), (long, "Discussion", "text"),
             ("Hidden funder", "Funding", "text")]
    markdown = "\n\n".join(part[0] for part in parts)
    blocks = [block(markdown.index(body), body, heading, kind) for body, heading, kind in parts]
    chunks = list(extraction.section_chunks(markdown, blocks))
    assert chunks[0].headings == [{"title": "Results", "level": 1}]
    assert markdown[chunks[0].start:chunks[0].end] == f"{QUOTE}\n\n{table}"
    assert all(chunk.tokens <= 6000 for chunk in chunks)
    assert chunks[1].headings[0]["title"] == "Discussion"
    assert "".join(markdown[c.start:c.end] for c in chunks[1:]) == long


class FakeClient:
    model = "qwen"

    def __init__(self):
        self.responses = []
        self.prompts = []
        self.total_tokens_in = self.total_tokens_out = 0
        self.loaded = True
        self.connections = 0

    def loaded_model_info(self):
        if not self.loaded:
            raise LMStudioError("No loaded instance")
        return {"quantization": "Q4"}

    def chat_json(self, system, user, schema):
        self.prompts.append((system, user, schema))
        self.total_tokens_in += 20
        self.total_tokens_out += 5
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


@pytest.fixture
def setup(tmp_path, monkeypatch):
    library = tmp_path / "library"
    folder = tmp_path / "run"
    folder.mkdir()
    entry = library / "openalex-W1"
    parsed = entry / "mineru"
    parsed.mkdir(parents=True)
    (entry / "meta.json").write_text('{"doi":"10.1234/test"}')
    (parsed / "parse.json").write_text("{}")
    (folder / "fetch.json").write_text('{"papers":[{"key":"openalex-W1"}]}')
    (folder / "state.json").write_text('{"steps":{},"step_order":[]}')
    client = FakeClient()

    @contextmanager
    def connect(*, reasoning):
        assert reasoning is False
        client.connections += 1
        yield client

    monkeypatch.setattr(extraction, "local_client", connect)
    monkeypatch.setattr(extraction, "_mineru_guard", lambda: None)

    def write_paper(two_sections=False):
        other = "The cell was cycled."
        records = [block(0, QUOTE, "Results")]
        if two_sections:
            records.append(block(len(QUOTE) + 2, other, "Methods"))
        (parsed / "markdown.md").write_bytes((QUOTE + ("\n\n" + other if two_sections else "")).encode())
        (parsed / "provenance.jsonl").write_text("\n".join(map(json.dumps, records)))

    write_paper()
    return folder, library, client, write_paper


def run(setup, **options):
    folder, library, _, _ = setup
    return extraction.extract(folder, library=library, **options)


def records(folder):
    return [json.loads(line) for line in (folder / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]


def test_happy_cache_force_and_prompt_sha(setup):
    folder, library, client, _ = setup
    client.responses = [{"claims": [CLAIM]}]
    report = run(setup)
    assert report["chunks_done"] == report["claims_ok"] == 1
    saved = records(folder)[0]
    assert saved["quote_location"]["md_end"] == len(QUOTE)
    assert saved["quote_location"]["block_ids"] == ["p0-0"]
    assert saved["extractor"]["quantisation"] == "Q4"
    assert saved["extractor"]["prompt_sha"] == hashlib.sha256(extraction.PROMPT.read_bytes()).hexdigest()
    assert json.loads((folder / "state.json").read_text())["steps"]["extract"]["status"] == "complete"
    assert run(setup)["papers"][0]["status"] == "cached"
    assert len(client.prompts) == 1
    client.responses = [{"claims": []}]
    run(setup, force=True)
    assert records(folder) == []
    assert len(client.prompts) == 2


def test_targeted_retry_then_flag(setup):
    folder, _, client, _ = setup
    wrong = {**CLAIM, "quote": "The cell delivered 5 V."}
    client.responses = [{"claims": [wrong]}, {"claims": [wrong]}]
    assert run(setup)["claims_flagged"] == 1
    assert len(client.prompts) == 2
    assert "quote not found verbatim in the section; copy it exactly" in client.prompts[1][1]
    assert "number 4 not in quote" in client.prompts[1][1]
    assert records(folder)[0]["status"] == "flagged"


def test_invalid_json_twice_becomes_retryable_chunk_failure(setup):
    folder, _, client, _ = setup
    client.responses = [{"error": "invalid JSON"}, {"claims": [{"claim": "incomplete"}]}]
    report = run(setup)
    assert report["status"] == "partial"
    assert report["failures"] == 1
    assert "Invalid JSON" in report["papers"][0]["results"][0]["error"]
    assert len(client.prompts) == 2
    client.responses = [{"claims": [CLAIM]}]
    assert run(setup)["status"] == "complete"
    assert len(records(folder)) == 1


def test_resume_mid_paper(setup):
    folder, _, client, write_paper = setup
    write_paper(two_sections=True)
    client.responses = [{"claims": [CLAIM]}, KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        run(setup)
    assert json.loads((folder / "extract.json").read_text())["chunks_done"] == 1
    client.responses = [{"claims": []}]
    report = run(setup)
    assert report["chunks_done"] == 2
    assert report["tokens_in"] == 40
    assert len(client.prompts) == 3
    assert "The cell was cycled." in client.prompts[-1][1]


def test_dry_run_and_no_loaded_model(setup, monkeypatch, capsys):
    folder, library, client, _ = setup
    assert run(setup, dry_run=True)["chunks_total"] == 1
    assert client.connections == 0
    assert not (folder / "extract.json").exists()
    client.loaded = False
    monkeypatch.setattr(cli, "extract", lambda path, **options: extraction.extract(path, library=library, **options))
    assert cli.main(["extract", str(folder)]) == 2
    assert "No model loaded in LM Studio. Load Qwen, then run: research-agent extract" in capsys.readouterr().err
    assert not client.prompts


def test_budget_pauses_between_chunks_and_reuses_checkpoint(setup, monkeypatch):
    folder, _, client, write_paper = setup
    write_paper(two_sections=True)
    clock = [0.]
    monkeypatch.setattr(extraction, "perf_counter", lambda: clock[0])
    chat = client.chat_json

    def advance(*args):
        clock[0] += 61
        return chat(*args)

    monkeypatch.setattr(client, "chat_json", advance)
    client.responses = [{"claims": [CLAIM]}, {"claims": []}]
    report = run(setup, max_minutes=1)
    assert report["status"] == "paused"
    assert report["chunks_done"] == 1
    assert len(client.prompts) == 1
    report = run(setup, max_minutes=1)
    assert report["status"] == "complete"
    assert report["chunks_done"] == 2
    assert len(client.prompts) == 2
    assert "The cell was cycled." in client.prompts[-1][1]
    assert len(records(folder)) == 1


def test_mineru_guard_checks_executable_path(monkeypatch):
    monkeypatch.setattr(extraction, "owned_output", lambda *args, **kwargs: "C:/LM Studio/llama-server.exe")
    extraction._mineru_guard()
    monkeypatch.setattr(extraction, "owned_output", lambda *args, **kwargs: "C:/repo/mineru_setup/llama-server.exe")
    with pytest.raises(RuntimeError, match="Wait for parse"):
        extraction._mineru_guard()
