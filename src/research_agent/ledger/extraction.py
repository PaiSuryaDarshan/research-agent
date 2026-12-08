"""Section-by-section extraction and resumable chunk checkpoints."""

import hashlib
import json
import math
import os
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Literal

from pydantic import Field, ValidationError

from ..agents.research.fetching import LIBRARY, _library_lock
from ..agents.research.parse_runner import owned_output
from ..agents.research.parsing import _entries
from ..agents.research.provenance import INDEX
from ..llm.lmstudio import LMStudioError, local_client
from ..pipeline import _now, _read_json, _write_json
from .checks import check_record, quote_values
from .schema import Conditions, Extractor, LedgerRecord, Number, Schema, Text
from .storage import _store_records_locked, ledger_check
from .units import valid_unit

PROMPT = Path(__file__).resolve().parents[3] / "profiles/science/extraction.md"
MAX_CHARS = 6000 * 4
_SKIP = re.compile(
    r"^(?:references|bibliography|acknowledg(?:e)?ments?|funding|financial support|"
    r"author (?:information|details|affiliations?|contributions?|notes?)|about the authors)\b",
    re.I,
)
_BODY_TYPES = {"text", "table", "equation", "list", "caption"}


class NoLoadedModel(RuntimeError):
    pass


class Draft(Schema):
    claim: Text
    claim_type: Literal["finding", "method", "value", "comparison", "limitation"]
    quote: Text
    numbers: list[Number]
    conditions: Conditions
    method: str


class Reply(Schema):
    claims: list[Draft]


class RetryReply(Schema):
    claims: list[Draft] = Field(min_length=1, max_length=1)


@dataclass(frozen=True)
class Chunk:
    start: int
    end: int
    headings: list[dict]

    @property
    def tokens(self) -> int:
        return (self.end - self.start + 3) // 4


def section_chunks(markdown: str, blocks: list[dict]) -> Iterator[Chunk]:
    spans = sorted(
        (block for block in blocks if type(block.get("md_start")) is int
         and type(block.get("md_end")) is int and 0 <= block["md_start"] < block["md_end"] <= len(markdown)),
        key=lambda block: (block["md_start"], block["md_end"]),
    )
    pending = None
    for block in spans:
        start, end = block["md_start"], block["md_end"]
        headings = block.get("heading_path") or []
        if block["type"] not in _BODY_TYPES or block.get("mineru_type") == "ref_text" or any(
            _SKIP.match(re.sub(r"^[\d.]+[.)]?\s+", "", heading["title"]).strip()) for heading in headings
        ):
            if pending is not None:
                yield pending
                pending = None
            continue
        if (pending is not None and pending.headings == headings and start >= pending.start
                and not markdown[pending.end:start].strip() and end - pending.start <= MAX_CHARS):
            pending = Chunk(pending.start, max(end, pending.end), headings)
            continue
        if pending is not None:
            yield pending
        while end - start > MAX_CHARS:
            stop = start + MAX_CHARS
            lower = start + MAX_CHARS // 2
            cut = markdown.rfind("\n", lower, stop)
            if cut < 0:
                cut = markdown.rfind(" ", lower, stop)
            cut = cut + 1 if cut >= 0 else stop
            yield Chunk(start, cut, headings)
            start = cut
        pending = Chunk(start, end, headings)
    if pending is not None:
        yield pending


def _mineru_guard() -> None:
    if os.name == "nt":
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                   "Get-Process -Name llama-server -ErrorAction SilentlyContinue | "
                   "ForEach-Object { if ($_.Path) { $_.Path } else { 'unknown' } }; exit 0"]
    else:
        command = ["ps", "-eo", "args="]
    try:
        output = owned_output(command, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Could not check whether a MinerU llama-server is running.") from error
    for line in output.lower().replace("\\", "/").splitlines():
        if line.strip() == "unknown" or (
            "llama-server" in line and ("/mineru_setup/" in line or "/llama-cuda/" in line)
        ):
            raise RuntimeError("MinerU may still be running. Wait for parse to finish before extracting.")


def _failure(record: LedgerRecord) -> list[str]:
    reasons = []
    if "quote_found" in record.flags:
        reasons.append("quote not found verbatim in the section; copy it exactly")
    if "numbers_in_quote" in record.flags:
        values = quote_values(record.quote)
        reasons.extend(f"number {number.value} not in quote" for number in record.numbers if number.value not in values)
    if "units_valid" in record.flags:
        reasons.extend(f"unit {number.unit!r} unknown" for number in record.numbers if not valid_unit(number.unit))
    if "location_resolved" in record.flags and "quote_found" not in record.flags:
        reasons.append("quote location could not be resolved; copy from a text block in the section")
    return reasons


def _extract_chunk(client, prompt, chunk, markdown, blocks, paper, extractor) -> dict:
    started = perf_counter()
    before = client.total_tokens_in, client.total_tokens_out
    source = json.dumps({
        "section": chunk.headings, "markdown": markdown[chunk.start:chunk.end],
    }, ensure_ascii=False)
    error = None
    records = []

    def checked(draft: Draft) -> LedgerRecord:
        record = LedgerRecord(paper_key=paper.name, doi=doi, extractor=extractor, **draft.model_dump())
        return check_record(record, markdown, blocks, md_range=(chunk.start, chunk.end), require_exact=True)

    doi = _read_json(paper / "meta.json").get("doi")
    for correction in ("", "\nThe previous response was invalid JSON or did not match the schema. Return only valid JSON."):
        try:
            reply = Reply.model_validate(client.chat_json(prompt, source + correction, Reply.model_json_schema()))
            records = [checked(draft) for draft in reply.claims]
            break
        except ValidationError:
            error = "Invalid JSON or schema after one retry."
    else:
        reply = None
    if reply is not None:
        error = None
        for index, record in enumerate(records):
            if record.flags:
                retry = source + "\nCorrect only this claim and return exactly one claim.\n" + json.dumps({
                    "claim": reply.claims[index].model_dump(mode="json"), "failures": _failure(record),
                }, ensure_ascii=False)
                try:
                    answer = RetryReply.model_validate(client.chat_json(prompt, retry, RetryReply.model_json_schema()))
                    records[index] = checked(answer.claims[0])
                except ValidationError:
                    pass
    return {
        "records": [record.model_dump(mode="json") for record in records], "error": error,
        "tokens_in": client.total_tokens_in - before[0], "tokens_out": client.total_tokens_out - before[1],
        "seconds": round(perf_counter() - started, 3),
    }


def _papers(folder: Path, library: Path, limit: int | None):
    selected = 0
    for entry in _entries(folder, library):
        mineru = entry / "mineru"
        if not all((mineru / name).is_file() for name in ("markdown.md", INDEX, "parse.json")):
            continue
        if limit is not None and selected >= limit:
            break
        selected += 1
        md = (mineru / "markdown.md").read_bytes()
        index = (mineru / INDEX).read_bytes()
        markdown = md.decode("utf-8")
        blocks = [json.loads(line) for line in index.splitlines() if line.strip()]
        fingerprint = hashlib.sha256(md + b"\0" + index).hexdigest()
        yield entry, markdown, blocks, list(section_chunks(markdown, blocks)), fingerprint


def _save_report(folder: Path, report: dict) -> None:
    items = [item for paper in report["papers"] for item in paper["results"]]
    report.update(
        chunks_done=sum(not item["error"] for item in items),
        failures=sum(bool(item["error"]) for item in items),
        **{field: sum(item[field] for item in items)
           for field in ("tokens_in", "tokens_out", "claims_ok", "claims_flagged")},
    )
    _write_json(folder / "extract.json", report)


def _process_paper(folder, client, prompt, extractor, paper_data, progress, report, force, deadline):
    entry, markdown, blocks, chunks, fingerprint = paper_data
    identifier = extractor.extractor_id
    ledger = entry / "ledger" / f"{identifier}.jsonl"
    complete = ledger.with_suffix(".complete.json")
    if not force and ledger.is_file() and complete.is_file():
        saved = _read_json(complete)
        if saved["fingerprint"] == fingerprint:
            progress.update(status="cached", results=saved["results"])
            _save_report(folder, report)
            return
    draft_dir = folder / "extract_chunks" / identifier / entry.name / fingerprint
    draft_dir.mkdir(parents=True, exist_ok=True)
    if force:
        complete.unlink(missing_ok=True)
        for chunk in chunks:
            (draft_dir / f"{chunk.start}-{chunk.end}.json").unlink(missing_ok=True)
    records = {}
    for chunk in chunks:
        path = draft_dir / f"{chunk.start}-{chunk.end}.json"
        result = _read_json(path) if path.is_file() else None
        if result is None or result["error"]:
            if deadline is not None and perf_counter() >= deadline:
                progress["status"] = "paused"
                return
            result = _extract_chunk(client, prompt, chunk, markdown, blocks, entry, extractor)
            _write_json(path, result)
        saved_records = [LedgerRecord.model_validate(data) for data in result["records"]]
        for record in saved_records:
            records.setdefault(record.record_id, record)
        progress["results"].append({
            "md_start": chunk.start, "md_end": chunk.end, "heading_path": chunk.headings,
            **{key: result[key] for key in ("error", "tokens_in", "tokens_out", "seconds")},
            "claims_ok": sum(record.status == "ok" for record in saved_records),
            "claims_flagged": sum(record.status == "flagged" for record in saved_records),
        })
        _save_report(folder, report)
    failed = any(result["error"] for result in progress["results"])
    progress["status"] = "partial" if failed else "complete"
    _store_records_locked(entry, extractor, list(records.values()))
    if not failed:
        _write_json(complete, {"fingerprint": fingerprint, "results": progress["results"]})
    _save_report(folder, report)


def _finish_report(folder: Path, report: dict, started: float, record_state: bool) -> None:
    report.update(finished_at=_now(), seconds=round(perf_counter() - started, 3))
    _save_report(folder, report)
    if not record_state:
        return
    fields = {key: report[key] for key in ("status", "started_at", "finished_at", "seconds", "error") if key in report}
    path = folder / "state.json"
    if path.is_file():
        state = _read_json(path)
        step = state["steps"].setdefault("extract", {})
        fields["seconds"] += step.get("seconds", 0)
        fields["error"] = report.get("error")
        step.update(fields, paths={"extract": "extract.json"})
        if "step_order" in state and "extract" not in state["step_order"]:
            state["step_order"].append("extract")
        state["updated_at"] = report["finished_at"]
        _write_json(path, state)
    elif (path := folder / "run.json").is_file():
        state = _read_json(path)
        state["extract"] = fields
        _write_json(path, state)


def extract(folder: Path, *, library: Path = LIBRARY, limit: int | None = None,
            force: bool = False, dry_run: bool = False, max_minutes: float | None = None,
            record_state: bool = True) -> dict:
    if limit is not None and limit < 1:
        raise ValueError("--limit must be at least 1.")
    started = perf_counter()
    if max_minutes is not None and (not math.isfinite(max_minutes) or max_minutes < 0):
        raise ValueError("--max-minutes must be a finite non-negative number.")
    deadline = None if max_minutes is None else started + max_minutes * 60
    report = {"status": "running", "started_at": _now(), "papers": []}

    def plan():
        data = list(_papers(folder, library, limit))
        report["papers"] = [
            {"paper_key": entry.name, "chunks": len(chunks), "estimated_tokens": sum(chunk.tokens for chunk in chunks),
             "status": "pending", "results": []}
            for entry, _, _, chunks, _ in data
        ]
        report["chunks_total"] = sum(paper["chunks"] for paper in report["papers"])
        report["estimated_tokens"] = sum(paper["estimated_tokens"] for paper in report["papers"])
        return data

    if dry_run:
        plan()
        return report

    prompt_bytes = PROMPT.read_bytes()
    library.mkdir(parents=True, exist_ok=True)
    with _library_lock(library):
        try:
            data = plan()
            _save_report(folder, report)
            if data:
                _mineru_guard()
                with local_client(reasoning=False) as client:
                    try:
                        info = client.loaded_model_info()
                    except LMStudioError as error:
                        raise NoLoadedModel from error
                    extractor = Extractor(
                        model=client.model, quantisation=info.get("quantization"),
                        prompt_sha=hashlib.sha256(prompt_bytes).hexdigest(), run_at=_now(),
                    )
                    report["extractor_id"] = extractor.extractor_id
                    for paper_data, progress in zip(data, report["papers"], strict=True):
                        _process_paper(folder, client, prompt_bytes.decode("utf-8"),
                                       extractor, paper_data, progress, report, force, deadline)
                        if progress["status"] == "paused":
                            break
            if any(paper["status"] == "paused" for paper in report["papers"]):
                report["status"] = "paused"
            else:
                report["status"] = "partial" if report["failures"] else "complete"
        except (Exception, KeyboardInterrupt) as error:
            report.update(status="failed", error=str(error) or type(error).__name__)
            raise
        finally:
            _finish_report(folder, report, started, record_state)
    if data:
        ledger_check(folder, library=library, extractor_id=report["extractor_id"], recheck=False)
    return report
