"""Deterministic quote, value, unit and provenance checks."""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .schema import Checks, LedgerRecord, QuoteLocation
from .units import valid_unit

_FOLD = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"', "‐": "-", "‑": "-", "‒": "-",
    "–": "-", "—": "-", "−": "-", "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl",
    "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st", "\u00ad": "",
})
_LINE_HYPHEN = re.compile(r"(?<=[^\W\d_])[-‐‑\u00ad][ \t]*\r?\n[ \t]*(?=[^\W\d_])")
_FOLD_CHUNKS = re.compile(f"{_LINE_HYPHEN.pattern}|\\s+|.")
_SUPER = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
_NUMBER = re.compile(
    r"(?<![\w.])(?P<mantissa>[+-]?(?:(?:[0-9]{1,3}(?:[, \u00a0\u202f\u2009][0-9]{3})+|[0-9]+)"
    r"(?:\.[0-9]+)?|\.[0-9]+))"
    r"(?:(?:[eE]\s*|\s*[×x*]\s*10\s*\^\s*)(?:\{(?P<braced>[+-]?[0-9]+)\}|(?P<exponent>[+-]?[0-9]+)))?"
    r"(?![0-9]|\.[0-9])"
)


@dataclass(frozen=True)
class QuoteMatch:
    start: int
    end: int
    mode: str


def _normalise(text: str) -> tuple[str, list[tuple[int, int]]]:
    chars, offsets = [], []
    for item in _FOLD_CHUNKS.finditer(text):
        value = item[0]
        if value.isspace():
            value = " "
        elif "\n" in value:
            # The multi-character alternative is a line-break hyphenation.
            continue
        else:
            value = value.translate(_FOLD)
        chars.append(value)
        offsets.extend([item.span()] * len(value))
    return "".join(chars), offsets


def find_quote(markdown: str, quote: str) -> QuoteMatch | None:
    if not quote.strip():
        return None
    if (start := markdown.find(quote)) >= 0:
        return QuoteMatch(start, start + len(quote), "exact")
    target = _normalise(quote)[0].strip()
    if not target:
        return None
    normal, offsets = _normalise(markdown)
    cursor = 0
    while (start := normal.find(target, cursor)) >= 0:
        end = start + len(target)
        if ((start == 0 or offsets[start - 1] != offsets[start])
                and (end == len(offsets) or offsets[end] != offsets[end - 1])):
            return QuoteMatch(offsets[start][0], offsets[end - 1][1], "normalised")
        cursor = start + 1
    return None


def resolve_location(match: QuoteMatch | None, markdown: str, blocks: list[dict]) -> tuple[QuoteLocation, bool]:
    if match is None:
        return QuoteLocation(), False
    overlaps = sorted(
        (block for block in blocks
         if type(block.get("md_start")) is int and type(block.get("md_end")) is int
         and 0 <= block["md_start"] < block["md_end"] <= len(markdown)
         and block["md_start"] < match.end and block["md_end"] > match.start),
        key=lambda block: (block["md_start"], block["md_end"]),
    )
    cursor = match.start
    covered = True
    headings = list(overlaps[0].get("heading_path") or []) if overlaps else []
    for block in overlaps:
        if markdown[cursor:min(block["md_start"], match.end)].strip():
            covered = False
        cursor = max(cursor, min(block["md_end"], match.end))
        other = block.get("heading_path") or []
        while headings != other[:len(headings)]:
            headings.pop()
    resolved = bool(overlaps) and covered and not markdown[cursor:match.end].strip()
    return QuoteLocation(
        md_start=match.start, md_end=match.end, match=match.mode,
        block_ids=list(dict.fromkeys(block["block_id"] for block in overlaps)),
        pages=sorted({block["page"] for block in overlaps}), heading_path=headings,
        bbox_norm={block["block_id"]: block.get("bbox_norm") for block in overlaps},
    ), resolved


def quote_values(quote: str) -> set[Decimal]:
    source = quote.translate(_FOLD)
    source = re.sub(r"(?<=[×x*])\s*(10)([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)",
                    lambda match: "10^" + match[2].translate(_SUPER), source)
    values = set()
    for match in _NUMBER.finditer(source):
        mantissa = re.sub(r"[,\s]", "", match["mantissa"])
        exponent = match["exponent"] or match["braced"] or "0"
        try:
            values.add(Decimal(f"{mantissa}e{exponent}"))
        except InvalidOperation:
            continue
    return values


def check_record(record: LedgerRecord, markdown: str, blocks: list[dict],
                 *, md_range: tuple[int, int] | None = None, require_exact: bool = False) -> LedgerRecord:
    start, end = md_range or (0, len(markdown))
    match = find_quote(markdown[start:end], record.quote)
    if match is not None:
        match = QuoteMatch(start + match.start, start + match.end, match.mode)
    location, resolved = resolve_location(match, markdown, blocks)
    values = quote_values(record.quote) if record.numbers else set()
    checks = Checks(
        quote_found=match is not None and (not require_exact or match.mode == "exact"),
        numbers_in_quote=all(number.value in values for number in record.numbers),
        units_valid=all(valid_unit(number.unit) for number in record.numbers),
        location_resolved=resolved,
    )
    flags = [name for name, passed in checks.model_dump().items() if not passed]
    return record.model_copy(update={
        "quote_location": location, "checks": checks, "flags": flags, "status": "flagged" if flags else "ok",
    })
