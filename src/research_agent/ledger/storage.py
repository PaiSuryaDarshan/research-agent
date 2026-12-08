"""Per-extractor storage and a materialized, reproducible run view."""

import json
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..agents.research.fetching import LIBRARY, _library_lock
from ..agents.research.parsing import _entries
from ..agents.research.provenance import INDEX
from ..pipeline import _write_json
from .checks import check_record
from .schema import Extractor, LedgerRecord

_EXTRACTOR_ID = re.compile(r"[a-f0-9]{16}")


def _write_records(path: Path, records: Sequence[LedgerRecord]) -> None:
    file = NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False)
    temporary = Path(file.name)
    try:
        with file:
            for record in records:
                file.write(record.model_dump_json() + "\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_source(path: Path, key: str, records: Sequence[LedgerRecord]) -> None:
    ids = set()
    for record in records:
        if record.paper_key != key or record.extractor.extractor_id != path.stem:
            raise ValueError(f"Paper key or extractor does not match {path}.")
        if record.record_id in ids:
            raise ValueError(f"Duplicate record ID in {path}: {record.record_id}")
        ids.add(record.record_id)


def store_records(entry: Path, extractor: Extractor, records: Sequence[LedgerRecord]) -> Path:
    """Replace a paper's complete extraction for one model, quantisation and prompt."""
    with _library_lock(entry.parent):
        return _store_records_locked(entry, extractor, records)


def _store_records_locked(entry: Path, extractor: Extractor, records: Sequence[LedgerRecord]) -> Path:
    path = entry / "ledger" / f"{extractor.extractor_id}.jsonl"
    _validate_source(path, entry.name, records)
    path.parent.mkdir(exist_ok=True)
    _write_records(path, records)
    return path


def _read_records(path: Path) -> list[LedgerRecord]:
    records = []
    with path.open(encoding="utf-8") as file:
        for number, line in enumerate(file, 1):
            if line.strip():
                try:
                    records.append(LedgerRecord.model_validate_json(line))
                except ValueError as error:
                    raise ValueError(f"Invalid ledger record in {path} at line {number}: {error}") from error
    return records


def ledger_check(folder: Path, *, library: Path = LIBRARY, extractor_id: str | None = None,
                 recheck: bool = True) -> dict:
    if extractor_id is not None and not _EXTRACTOR_ID.fullmatch(extractor_id):
        raise ValueError("Provide a 16-character lowercase extractor ID.")
    library.mkdir(parents=True, exist_ok=True)
    with _library_lock(library):
        sources = []
        for entry in _entries(folder, library):
            paths = sorted((entry / "ledger").glob("*.jsonl"))
            if extractor_id is not None:
                paths = [path for path in paths if path.stem == extractor_id]
            if not paths:
                continue
            mineru = entry / "mineru"
            markdown_path, index_path = mineru / "markdown.md", mineru / INDEX
            markdown = markdown_path.read_bytes().decode("utf-8") if recheck and markdown_path.is_file() else ""
            blocks = []
            if recheck and index_path.is_file():
                with index_path.open(encoding="utf-8") as file:
                    blocks = [json.loads(line) for line in file if line.strip()]
            for path in paths:
                if not _EXTRACTOR_ID.fullmatch(path.stem):
                    raise ValueError(f"Invalid extractor filename: {path}")
                records = _read_records(path)
                _validate_source(path, entry.name, records)
                sources.append((path, [check_record(record, markdown, blocks) for record in records]
                                if recheck else records))

        merged = []
        manifest = []
        for path, records in sources:
            first_row = len(merged) + 1 if records else None
            if recheck:
                _write_records(path, records)
            merged.extend(records)
            manifest.append({
                "path": path.relative_to(library).as_posix(), "paper_key": path.parent.parent.name,
                "extractor_id": path.stem, "records": len(records), "first_row": first_row,
            })
        _write_records(folder / "ledger.jsonl", merged)
        _write_json(folder / "ledger_manifest.json", {"library_root": library.as_posix(), "sources": manifest})
    return {
        "records": len(merged), "sources": len(manifest),
        "flagged": sum(record.status == "flagged" for record in merged),
        "flags": dict(Counter(flag for record in merged for flag in record.flags)),
    }
