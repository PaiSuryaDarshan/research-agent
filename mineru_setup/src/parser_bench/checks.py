"""Tier C check schema and dependency-free validation; drafts are never scores."""

import re
import unicodedata


def normalise_text(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"\[([^\]]+)\]\((?:[^()\n]|\([^()]*\))*\)", r"\1", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"(?m)\s+#+\s*$", "", text)
    emphasis = r"(?<!\w)(\*{1,2}|_{1,2})(?=\S)(.+?)(?<=\S)\1(?!\w)"
    while re.search(emphasis, text):
        text = re.sub(emphasis, r"\2", text)
    text = " ".join(text.split())
    return re.sub(r"\(\s+", "(", re.sub(r"\s+([,.;:)])", r"\1", text))


def matches_text(expected, output, match="substring"):
    expected = normalise_text(expected)
    if match == "line":
        return any(expected == normalise_text(line) for line in output.splitlines())
    if match != "substring":
        raise ValueError("Unknown match mode")
    return expected in normalise_text(output)


def normalise_header(text):
    text = normalise_text(text)
    def edge(char):
        return char.isspace() or unicodedata.category(char).startswith("P") or char == "\u2212"
    while text and edge(text[0]):
        text = text[1:]
    while text and edge(text[-1]):
        text = text[:-1]
    return text


def normalise_cell_value(text):
    text = normalise_text(text).translate(str.maketrans({"\u2212": "-", "\u2013": "-"}))
    return re.sub(r"([+-])\s+(?=\d)", r"\1", text)


def table_candidates(table):
    """Accept legacy resolved cells and full rows with resolved column headers."""
    yield from table.get("cells", [])
    headers = table.get("column_headers", [])
    for row in table.get("rows", []):
        for index, value in enumerate(row):
            if index < len(headers):
                yield {"column_header": headers[index], "value": value or "",
                       "non_value_cells": [v or "" for i, v in enumerate(row) if i != index]}


def matches_table_cell(check, tables):
    """Match structured tables from one page, scoped by caption when requested.

    Tables accept caption plus cells (row_header, column_header, value), or
    column_headers plus rows of strings. Resolved cells may supply
    non_value_cells to search the entire row. Adapters resolve merged paths.
    Values match exactly; headers use normalised prefixes on both sides.
    """
    label = normalise_text(check.get("table", ""))
    for table in tables:
        caption = normalise_text(table.get("caption", ""))
        if label and not (caption.startswith(label) and
                          (len(caption) == len(label) or not caption[len(label)].isalnum())):
            continue
        for cell in table_candidates(table):
            row_cells = cell.get("non_value_cells", [cell.get("row_header", "")])
            row_header = normalise_header(check["row_header"])
            column_header = normalise_header(check["column_header"])
            if (row_header and column_header
                    and any(normalise_header(value).startswith(row_header) for value in row_cells)
                    and normalise_header(cell["column_header"]).startswith(column_header)
                    and normalise_cell_value(cell["value"]) == normalise_cell_value(check["value"])):
                return True
    return False


QUOTE_LIMIT = 15
FIELDS = {
    "present": ("text",), "absent": ("text",), "order": ("before", "after"),
    "table_cell": ("row_header", "column_header", "value"),
    "equation": ("latex",), "caption": ("text", "kind"),
}
CHECK_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "oneOf": [
        {"type": "object", "additionalProperties": False,
         "required": ["id", "page", "type", "status", *fields],
         "properties": {
             "id": {"type": "string", "minLength": 1},
             "page": {"type": "integer", "minimum": 1},
             "type": {"const": kind}, "status": {"enum": ["draft", "verified"]},
             "note": {"type": "string"},
             "source": {"enum": ["manual", "automatic"]},
             **({"table": {"type": "string", "minLength": 1,
                            "pattern": r"^\s*\S+(?:\s+\S+){0,14}\s*$"}}
                if kind == "table_cell" else {}),
             **({"match": {"enum": ["line", "substring"], "default": "substring"}}
                if kind == "absent" else {}),
             **{field: ({"enum": ["figure", "table"]} if field == "kind" else
                        {"type": "string", "minLength": 1,
                         "pattern": r"^\s*\S+(?:\s+\S+){0,14}\s*$"}) for field in fields},
         }} for kind, fields in FIELDS.items()
    ],
}


def validate_checks(document):
    """Return all schema/quote errors, including duplicate IDs and invalid metadata."""
    errors, seen = [], set()
    if not isinstance(document, dict) or not isinstance(document.get("checks"), list):
        return ["document must contain a checks list"]
    if not isinstance(document.get("paper_key"), str) or not document["paper_key"]:
        errors.append("paper_key must be a nonempty string")
    for index, check in enumerate(document["checks"]):
        prefix = f"check {index + 1}"
        if not isinstance(check, dict) or check.get("type") not in FIELDS:
            errors.append(f"{prefix}: unknown check type")
            continue
        fields = FIELDS[check["type"]]
        required = {"id", "page", "type", "status", *fields}
        optional = {"note", "source"}
        optional |= {"match"} if check["type"] == "absent" else set()
        optional |= {"table"} if check["type"] == "table_cell" else set()
        if not required <= check.keys() or check.keys() - required - optional:
            errors.append(f"{prefix}: missing or unexpected fields")
        if check["type"] == "absent" and check.get("match", "substring") not in ("line", "substring"):
            errors.append(f"{prefix}: invalid absent match")
        if "source" in check and check["source"] not in ("manual", "automatic"):
            errors.append(f"{prefix}: invalid source")
        identifier = check.get("id")
        if not isinstance(identifier, str) or not identifier:
            errors.append(f"{prefix}: invalid id")
        elif identifier in seen:
            errors.append(f"{prefix}: duplicate id")
        else:
            seen.add(identifier)
        if type(check.get("page")) is not int or check["page"] < 1:
            errors.append(f"{prefix}: page must be a positive integer")
        if check.get("status") not in ("draft", "verified"):
            errors.append(f"{prefix}: invalid status")
        if "note" in check and not isinstance(check["note"], str):
            errors.append(f"{prefix}: note must be text")
        for field in (*fields, *(("table",) if "table" in check else ())):
            value = check.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{prefix}: {field} must be nonempty text")
            elif len(value.split()) > QUOTE_LIMIT:
                errors.append(f"{prefix}: {field} exceeds {QUOTE_LIMIT} words")
        if check["type"] == "caption" and check.get("kind") not in ("figure", "table"):
            errors.append(f"{prefix}: invalid caption kind")
    return errors
