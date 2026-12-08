"""Offline D-023 sampling and grading."""

import csv
import json
import random
import re
from collections import Counter
from html import escape
from pathlib import Path

from ..agents.research.fetching import LIBRARY
from ..pipeline import _write_json
from .storage import _read_records

COLUMNS = (
    "sample_id", "record_id", "status", "flags", "doi", "pages", "section_path",
    "claim", "numbers", "conditions", "quote", "pdf_path", "grade", "error_types", "notes",
)
GRADES = ("correct", "minor", "wrong")
ERROR_TYPES = ("claim", "number", "units", "conditions", "quote", "location")

GRADING_GUIDE = """# Ledger accuracy test (D-023)

Run before the Analyst exists, and again whenever the extraction model, quantisation or prompt changes.
1. Pick 50 ledger records at random from one topic's ledger (more topics later).
2. For each record I check against the paper:
   - claim matches what the source says (not overstated, not out of context)
   - numbers and units are right
   - conditions are right and complete (functional/basis set, gas phase vs solvent, ΔG vs ΔE, computed vs experimental, temperature)
   - the verbatim quote actually supports the claim (not just present in the paper)
   - DOI, section and page are right
3. Grade each record **correct / minor issue / wrong**, and tag the error type (claim, number, units, conditions, quote, location).
4. Provisional pass bar: ≥ 90% correct and ≤ 2% wrong numbers. Reset the bar after the first run if it's clearly too strict or too loose.

Enter `correct`, `minor`, or `wrong` in the CSV's grade column. Separate multiple error types
with commas or semicolons. Leave error types empty for correct records.
"""


def ledger_sample(folder: Path, *, n: int = 50, seed: int = 1, out: Path | None = None) -> dict:
    if n < 1:
        raise ValueError("--n must be at least 1.")
    path = out if out is not None else folder / "grading" / "ledger_sample_v1.csv"
    if path.suffix.lower() != ".csv":
        raise ValueError("--out must end in .csv.")
    markdown = path.with_suffix(".md")
    if path.exists() or markdown.exists():
        raise FileExistsError("A sample file already exists. Use --out with a new CSV path.")
    records = _read_records(folder / "ledger.jsonl")
    if not records:
        raise ValueError("The ledger contains no records to sample.")
    chosen = random.Random(seed).sample(records, min(n, len(records)))
    rows = []
    for index, record in enumerate(chosen, 1):
        location = record.quote_location
        rows.append(dict(zip(COLUMNS, (
            str(index), record.record_id, record.status, ", ".join(record.flags), record.doi or "",
            ", ".join(map(str, location.pages)), " > ".join(heading.title for heading in location.heading_path),
            record.claim, json.dumps([number.model_dump(mode="json", exclude_none=True) for number in record.numbers],
                                     ensure_ascii=False),
            json.dumps(record.conditions.model_dump(mode="json", exclude_none=True), ensure_ascii=False),
            record.quote, (LIBRARY / record.paper_key / "paper.pdf").absolute().as_posix(), "", "", "",
        ), strict=True)))

    path.parent.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        with path.open("x", encoding="utf-8-sig", newline="") as file:
            created.append(path)
            writer = csv.DictWriter(file, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        with markdown.open("x", encoding="utf-8") as file:
            created.append(markdown)
            file.write(GRADING_GUIDE)
            file.write(f"\nSampled {len(rows)} of {len(records)} records with seed {seed}.\n")
            for row in rows:
                file.write(f"\n## Record {row['sample_id']}\n\n")
                for key in COLUMNS[1:]:
                    value = escape(row[key]).replace("\n", "<br>")
                    file.write(f"- **{key}** {value}\n")
    except BaseException:
        for output in created:
            output.unlink(missing_ok=True)
        raise
    return {"csv": path, "markdown": markdown, "sampled": len(rows), "available": len(records),
            "status_counts": dict(Counter(row["status"] for row in rows))}


def _scores(rows: list[tuple[str, set[str]]]) -> dict:
    total = len(rows)
    grades = Counter(grade for grade, _ in rows)
    errors = Counter(error for _, types in rows for error in types)
    return {
        "records": total,
        "grade_counts": {grade: grades[grade] for grade in GRADES},
        "grade_percent": {grade: 100 * grades[grade] / total if total else None for grade in GRADES},
        "number_error_percent": 100 * errors["number"] / total if total else None,
        "error_type_counts": {error: errors[error] for error in ERROR_TYPES},
    }


def eval_ledger(path: Path) -> tuple[dict, Path]:
    groups: dict[str, list[tuple[str, set[str]]]] = {"ok": [], "flagged": []}
    ids = set()
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        required = {"sample_id", "record_id", "status", "grade", "error_types"}
        fields = reader.fieldnames or []
        if not required.issubset(fields) or len(fields) != len(set(fields)):
            raise ValueError("CSV needs unique sample_id, record_id, status, grade and error_types columns.")
        for row in reader:
            line = reader.line_num
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Line {line} has the wrong number of columns.")
            sample_id = row["sample_id"].strip()
            if not sample_id or sample_id in ids or not row["record_id"].strip():
                raise ValueError(f"Line {line} needs a unique sample_id and a record_id.")
            ids.add(sample_id)
            status, grade = (row[key].strip().lower() for key in ("status", "grade"))
            if status not in groups or grade not in GRADES:
                raise ValueError(f"Line {line} needs status ok/flagged and grade correct/minor/wrong.")
            types = set(re.findall(r"[^,;\s]+", row["error_types"].lower()))
            if types.difference(ERROR_TYPES):
                raise ValueError(f"Line {line} has unknown error types: {', '.join(sorted(types.difference(ERROR_TYPES)))}.")
            if bool(types) != (grade != "correct"):
                raise ValueError(f"Line {line} needs error types for minor/wrong grades only.")
            groups[status].append((grade, types))
    report = _scores(groups["ok"] + groups["flagged"])
    total = report["records"]
    if not total:
        raise ValueError("CSV contains no graded records.")
    passed = (100 * report["grade_counts"]["correct"] >= 90 * total
              and 100 * report["error_type_counts"]["number"] <= 2 * total)
    report.update(by_status={status: _scores(rows) for status, rows in groups.items()},
                  thresholds={"min_correct_percent": 90, "max_number_error_percent": 2},
                  verdict="PASS" if passed else "FAIL")
    output = path.with_suffix(".summary.json")
    _write_json(output, report)
    return report, output
