import csv
import json

import pytest

from research_agent.cli import main
from research_agent.ledger.grading import COLUMNS, eval_ledger, ledger_sample
from research_agent.ledger.schema import Extractor, LedgerRecord, QuoteLocation


def test_sample_reproducible_and_refuses_to_overwrite_either_file(tmp_path, capsys):
    folder = tmp_path / "run"
    folder.mkdir()
    extractor = Extractor(model="Qwen", prompt_sha="abc", run_at="2026-12-08T00:00:00Z")
    records = [
        LedgerRecord(paper_key="openalex-W123", doi="10.1234/example", claim=f"The claim {i}.",
                     quote=f"Line one\nline {i}", claim_type="finding", extractor=extractor,
                     quote_location=QuoteLocation(pages=[3, 4], heading_path=[{"title": "Results", "level": 1}]),
                     status="ok" if i % 2 else "flagged", flags=[] if i % 2 else ["units_valid"])
        for i in range(10)
    ]
    (folder / "ledger.jsonl").write_text("\n".join(record.model_dump_json() for record in records), encoding="utf-8")
    assert main(["ledger-sample", str(folder), "--n", "6", "--seed", "42"]) == 0
    csv_path = folder / "grading" / "ledger_sample_v1.csv"
    md_path = csv_path.with_suffix(".md")
    with csv_path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        assert tuple(reader.fieldnames) == COLUMNS
        rows = list(reader)
    assert {row["status"] for row in rows} == {"ok", "flagged"}
    assert all(row["pages"] == "3, 4" and row["section_path"] == "Results" for row in rows)
    assert all(row["pdf_path"].endswith("/data/library/openalex-W123/paper.pdf") for row in rows)
    assert all(row["grade"] == row["error_types"] == row["notes"] == "" for row in rows)
    assert "Ledger accuracy test (D-023)" in md_path.read_text(encoding="utf-8")
    assert all(row["record_id"] in md_path.read_text(encoding="utf-8") for row in rows)
    assert main(["ledger-sample", str(folder)]) == 2
    assert "--out" in capsys.readouterr().err
    alternate = folder / "grading" / "second.csv"
    ledger_sample(folder, n=6, seed=42, out=alternate)
    assert alternate.read_bytes() == csv_path.read_bytes()
    alternate.unlink()
    with pytest.raises(FileExistsError):
        ledger_sample(folder, n=6, seed=42, out=alternate)
    assert not alternate.exists()
    third = ledger_sample(folder, n=50, seed=1, out=tmp_path / "all.csv")
    assert third["available"] == third["sampled"] == 10


def _write_scores(path, rows):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("sample_id", "record_id", "status", "grade", "error_types"))
        for i, row in enumerate(rows, 1):
            writer.writerow((i, f"record-{i}", *row))


def test_eval_math_at_thresholds_and_per_status(tmp_path, capsys):
    path = tmp_path / "sample.csv"
    rows = [("ok", "correct", "")] * 45 + [("flagged", "minor", "quote; conditions")] * 4
    _write_scores(path, rows + [("flagged", "wrong", "number,units")])
    assert main(["eval-ledger", str(path)]) == 0
    assert "PASS" in capsys.readouterr().out
    summary = json.loads(path.with_suffix(".summary.json").read_text(encoding="utf-8"))
    assert summary["grade_percent"] == {"correct": 90, "minor": 8, "wrong": 2}
    assert summary["number_error_percent"] == 2
    assert summary["by_status"]["flagged"]["number_error_percent"] == 20
    assert summary["by_status"]["ok"]["grade_percent"]["correct"] == 100
    assert summary["error_type_counts"] == {"claim": 0, "number": 1, "units": 1, "conditions": 4, "quote": 4, "location": 0}
    _write_scores(path, rows + [("flagged", "wrong", "number"), ("ok", "minor", "number")])
    assert eval_ledger(path)[0]["verdict"] == "FAIL"
    _write_scores(path, rows[:44] + [("flagged", "minor", "quote")] * 6)
    assert eval_ledger(path)[0]["verdict"] == "FAIL"


@pytest.mark.parametrize("row", [
    ("ok", "", ""), ("ok", "minor issue", "number"), ("other", "correct", ""),
    ("ok", "minor", ""), ("flagged", "wrong", "calculation"), ("ok", "correct", "claim"),
])
def test_eval_rejects_invalid_grades(tmp_path, row):
    path = tmp_path / "sample.csv"
    _write_scores(path, [row])
    with pytest.raises(ValueError, match="Line 2"):
        eval_ledger(path)
    assert not path.with_suffix(".summary.json").exists()
