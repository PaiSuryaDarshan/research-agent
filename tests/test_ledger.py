import json
from decimal import Decimal

import pytest

from research_agent import cli
from research_agent.ledger.checks import check_record, find_quote, quote_values
from research_agent.ledger.schema import Extractor, LedgerRecord, Number
from research_agent.ledger.storage import ledger_check, store_records
from research_agent.ledger.units import valid_unit


def record(key="openalex-W1", *, quote="Conductivity was 1.50 mS/cm.", prompt="prompt-1"):
    return LedgerRecord(
        paper_key=key, doi="10.1234/example", claim="The conductivity was 1.5 mS/cm.",
        claim_type="value", quote=quote,
        numbers=[Number(value=Decimal("1.5"), unit="mS/cm", quantity="conductivity")],
        conditions={"phase": "solid", "temperature_K": 298.15, "electrode": "copper"},
        method="Impedance spectroscopy",
        extractor=Extractor(model="example", quantisation="Q4", prompt_sha=prompt, run_at="2026-12-08T10:00:00Z"),
    )


def block(identifier, page, start, end, title):
    return {
        "block_id": identifier, "page": page, "md_start": start, "md_end": end,
        "heading_path": [{"title": "Results", "level": 1}, {"title": title, "level": 2}],
        "bbox_norm": [0.1, 0.2, 0.3, 0.4],
    }


def test_exact_quote_crosses_pages_and_resolves_common_heading():
    first = "Conductivity was 1.50 mS/cm."
    second = "The sample was crystalline."
    quote = first + "\n\n" + second
    markdown = "## Results\n\n" + quote
    start = markdown.index(quote)
    provenance = [
        block("p0-b0", 1, start, start + len(first), "Electrical"),
        block("p1-b0", 2, start + len(first) + 2, len(markdown), "Structure"),
    ]
    item = check_record(record(quote=quote), markdown, provenance)
    assert item.status == "ok" and not item.flags
    location = item.quote_location
    assert (location.match, location.md_start, location.md_end) == ("exact", start, len(markdown))
    assert location.block_ids == ["p0-b0", "p1-b0"]
    assert location.pages == [1, 2]
    assert location.heading_path[0].title == "Results" and len(location.heading_path) == 1
    assert location.bbox_norm["p1-b0"] == (0.1, 0.2, 0.3, 0.4)
    assert item.conditions.model_extra == {"electrode": "copper"}


def test_normalised_quote_maps_back_to_literal_markdown():
    literal = "The electro-\r\nlyte  had “eﬃciency” −1.50 — confirmed."
    markdown = "## Results\r\n\r\n" + literal + "\r\n\r\nAnother line."
    quote = 'The electrolyte had "efficiency" -1.50 - confirmed.'
    match = find_quote(markdown, quote)
    assert match.mode == "normalised"
    assert markdown[match.start:match.end] == literal
    assert find_quote("ﬀ", "f") is None
    item = check_record(record(quote=quote), markdown, [
        block("b1", 1, match.start, match.end, "Results"),
    ])
    assert item.checks.quote_found and item.checks.location_resolved
    assert item.quote_location.match == "normalised"
    assert item.quote == quote


@pytest.mark.parametrize(("quote", "expected"), [
    ("1.50 and −1.5", {"1.5", "-1.5"}),
    ("−1.5 ×10^−3 and 1.50e-3", {"-0.0015", "0.0015"}),
    ("3 × 10⁻² and 4 × 10^{−5}", {"0.03", "0.00004"}),
    ("1,234.50 and 9\u202f876", {"1234.5", "9876"}),
    ("25°C; Li2O; 11.50; 1,2", {"25", "11.50", "1", "2"}),
])
def test_number_format_variants(quote, expected):
    assert quote_values(quote) == {Decimal(value) for value in expected}


@pytest.mark.parametrize("unit", ["eV", "kJ/mol", "mAh/g", "cm^-1", "kg/m^3", "S·cm⁻¹", "mol L^-1", "wt%"])
def test_valid_units(unit):
    assert valid_unit(unit)


@pytest.mark.parametrize("unit", ["furlong", "eV/unknown", "kg//s", "m^", "/K", "j", ""])
def test_invalid_units(unit):
    assert not valid_unit(unit)


def test_flags_are_independent_and_location_requires_coverage():
    item = record(quote="Reported 11.50 flurbs in water.")
    item.numbers[0].unit = "flurbs"
    checked = check_record(item, item.quote, [block("b1", 1, 0, 8, "Measurements")])
    assert checked.status == "flagged"
    assert checked.flags == ["numbers_in_quote", "units_valid", "location_resolved"]
    assert checked.quote_location.block_ids == ["b1"]
    unmatched = check_record(item, "Different text.", [])
    assert "quote_found" in unmatched.flags and unmatched.quote_location.md_start is None


def _read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_per_extractor_storage_merged_view_and_cli(tmp_path, monkeypatch, capsys):
    library, folder = tmp_path / "library", tmp_path / "run"
    folder.mkdir()
    keys = ["openalex-W1", "openalex-W2"]
    (folder / "fetch.json").write_text(json.dumps({"papers": [{"key": key} for key in keys]}))
    records = [record(keys[0]), record(keys[0], prompt="prompt-2"), record(keys[1], quote="Missing quote.")]
    files = []
    for item in records:
        entry = library / item.paper_key
        mineru = entry / "mineru"
        mineru.mkdir(parents=True, exist_ok=True)
        markdown = "Conductivity was 1.50 mS/cm."
        (mineru / "markdown.md").write_text(markdown, encoding="utf-8")
        (mineru / "provenance.jsonl").write_text(json.dumps(block("p0-b0", 1, 0, len(markdown), "Results")))
        files.append(store_records(entry, item.extractor, [item]))
    assert files[0] != files[1]
    assert records[0].record_id == records[1].record_id
    assert records[0].extractor.extractor_id != records[0].extractor.model_copy(
        update={"quantisation": "Q8"}
    ).extractor_id
    with pytest.raises(ValueError, match="does not match"):
        store_records(files[0].parent.parent, records[0].extractor, [records[1]])
    monkeypatch.setattr(cli, "ledger_check", lambda path, **kw: ledger_check(path, library=library, **kw))
    assert cli.main(["ledger-check", str(folder)]) == 0
    assert "Checked 3 record(s) from 3 file(s); 1 flagged." in capsys.readouterr().out
    manifest = json.loads((folder / "ledger_manifest.json").read_text())
    merged = _read_lines(folder / "ledger.jsonl")
    assert len(merged) == len(manifest["sources"]) == 3
    for source in manifest["sources"]:
        assert _read_lines(library / source["path"]) == [merged[source["first_row"] - 1]]
    summary = ledger_check(folder, library=library, extractor_id=records[0].extractor.extractor_id)
    assert summary == {"records": 2, "sources": 2, "flagged": 1,
                       "flags": {"quote_found": 1, "numbers_in_quote": 1, "location_resolved": 1}}
