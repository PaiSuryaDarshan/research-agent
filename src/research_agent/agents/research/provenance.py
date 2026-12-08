"""Index the saved MinerU exports without running the parser."""

import json
import math
import re
from bisect import bisect_left
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

from ...pipeline import _read_json, _write_json

INDEX = "provenance.jsonl"
_TITLES = {"title", "doc_title", "paragraph_title"}
# These layout detections are not emitted as article blocks. An incidental
# occurrence of the same string elsewhere must not become a quote anchor.
_FURNITURE = {"header", "footer", "page_number", "aside_text"}
_FLOAT_TYPES = {"image", "table", "caption"}


def _type(label: str) -> str:
    if label in _TITLES:
        return "title"
    if label.endswith("_caption") or label == "caption":
        return "caption"
    if label in {"image", "chart"}:
        return "image"
    if label in {"table", "equation", "list"}:
        return label
    if label in {"text", "ref_text", "page_footnote"} or label.endswith("_footnote"):
        return "text"
    return "other"


def _text(node: dict) -> str:
    content = node.get("content", node.get("text"))
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_text(part) for part in content)
    if "lines" in node:
        return "\n".join(_text(line) for line in node["lines"])
    return "".join(_text(span) for span in node.get("spans", []))


def _position(block: dict) -> tuple:
    return block["type"], tuple(block.get("bbox") or ())


def _rendered_blocks(middle: dict, structured: dict):
    rendered = {}
    for page in structured.get("pages", []):
        for block in page["blocks"]:
            rendered.setdefault((page["page_idx"], _position(block)), []).append(block)
    for page in sorted(middle["pages"], key=lambda page: page["page_idx"]):
        idx = page["page_idx"]
        blocks = []
        for sequence, block in enumerate(page["blocks"]):
            label = block["type"]
            versions = rendered.get((idx, _position(block)), [])
            saved = versions.pop(0) if versions else {}
            content = block.get("content")
            children = content if isinstance(content, list) else []
            captions = {
                tuple(item.get("bbox") or ()): item
                for item in (*saved.get("captions", []), *saved.get("footnotes", []))
            }
            body = next((part for part in children if part["type"].endswith("_body")), {})
            text = _text(saved) if "content" in saved else _text(body or block)
            if _type(label) == "image" and (image := saved.get("image_source") or body.get("image_path")):
                text = f"![]({image})"
            blocks.append((block.get("index", sequence), block, text))
            for part in children:
                if part["type"].endswith(("_caption", "_footnote")):
                    match = captions.get(tuple(part.get("bbox") or ()), part)
                    blocks.append((part.get("index", block.get("index", sequence)), part, _text(match)))
        yield idx, page.get("page_size"), sorted(blocks, key=lambda item: item[0])


def _normalised(markdown: str) -> tuple[str, list[int]]:
    characters, offsets = [], []
    for token in re.finditer(r"\s+|\S+", markdown):
        text = token[0]
        if text.isspace():
            characters.append(" ")
            offsets.append(token.start())
        else:
            characters.append(text)
            offsets.extend(range(token.start(), token.end()))
    return "".join(characters), offsets


def _find(text: str, target: str, start: int, stop: int | None = None, *, whole_line: bool = False) -> int:
    """Avoid short fragments embedded in a word or number."""
    while (position := text.find(target, start, len(text) if stop is None else stop)) != -1:
        end = position + len(target)
        if not (position and text[position - 1].isalnum() and target[0].isalnum()
                or end < len(text) and text[end].isalnum() and target[-1].isalnum()):
            if not whole_line:
                return position
            prefix = text[text.rfind("\n", 0, position) + 1:position].strip()
            newline = text.find("\n", end)
            suffix = text[end:] if newline == -1 else text[end:newline]
            if (not prefix or re.fullmatch(r"#{1,6}|[-+*]|[0-9]+[.)]", prefix)) and not suffix.strip():
                return position
        start = position + 1
    return -1


def _bbox_norm(bbox: list | None, size: list | None, normalised: bool) -> list[float] | None:
    if not bbox or len(bbox) != 4 or not all(isinstance(point, (int, float)) and math.isfinite(point) for point in bbox):
        return None
    if normalised:
        return [min(1.0, max(0.0, point)) for point in bbox]
    if size and len(size) == 2 and all(isinstance(edge, (int, float)) and math.isfinite(edge) and edge > 0 for edge in size):
        return [min(1.0, max(0.0, point / size[i % 2])) for i, point in enumerate(bbox)]
    return None


def index_blocks(middle: dict, structured: dict, markdown: str) -> list[dict]:
    layout = (middle.get("extensions") or {}).get("docvortex_layout", {})
    dimensions = {
        page["page_idx"]: [page["width_pt"], page["height_pt"]]
        for page in layout.get("pages", []) if "width_pt" in page and "height_pt" in page
    }
    already_normalised = middle.get("schema") == "docvortex.middle"
    records = []
    headings = []
    for page_idx, page_size, blocks in _rendered_blocks(middle, structured):
        size = page_size or dimensions.get(page_idx)
        for order, (_, block, value) in enumerate(blocks):
            label = block["type"]
            text = value.strip()
            if label in _TITLES:
                level = block.get("level") or block.get("text_level") or 1
                while headings and headings[-1]["level"] >= level:
                    headings.pop()
            bbox = block.get("bbox")
            records.append({
                "block_id": f"p{page_idx}-b{order}", "page": page_idx + 1, "page_idx": page_idx,
                "type": _type(label), "mineru_type": label, "heading_path": headings.copy(),
                "text": text, "bbox": bbox, "page_size": size,
                "bbox_norm": _bbox_norm(bbox, size, already_normalised),
                "md_start": None, "md_end": None, "match": "none",
            })
            if label in _TITLES and text:
                headings.append({"title": text, "level": level})

    # A unique literal match in a later block bounds the search for a short
    # earlier block. This prevents an omitted caption from jumping to a later page.
    bounds = [len(markdown)] * len(records)
    next_anchor = len(markdown)
    for i in range(len(records) - 1, -1, -1):
        record = records[i]
        bounds[i] = next_anchor
        text = record["text"]
        if (record["mineru_type"] not in _FURNITURE | {"page_footnote"}
                and record["type"] not in _FLOAT_TYPES and len(text) >= 24):
            first = markdown.find(text)
            if 0 <= first < next_anchor and first + len(text) <= next_anchor and markdown.find(text, first + 1) < 0:
                next_anchor = first

    cursor = 0
    occupied = []
    normal, offsets = _normalised(markdown)
    for record, bound in zip(records, bounds):
        text = record["text"]
        if not text or record["mineru_type"] in _FURNITURE:
            continue
        if (start := _find(markdown, text, cursor, bound, whole_line=len(text) < 9)) >= 0:
            cursor = start + len(text)
            occupied.append((start, cursor))
            record.update(md_start=start, md_end=cursor, match="exact")
            continue
        target = " ".join(text.split())
        if len(target) >= 9 and (start := _find(normal, target, bisect_left(offsets, cursor), bisect_left(offsets, bound))) >= 0:
            end = start + len(target)
            # The last target character is not whitespace after split/join.
            cursor = offsets[end - 1] + 1
            occupied.append((offsets[start], cursor))
            record.update(text=markdown[offsets[start]:cursor], match="normalised")

    # The renderer can move figures, captions and footnotes out of PDF order.
    # Give these an offset only for a unique, unclaimed literal occurrence.
    for record in records:
        text = record["text"]
        if (record["match"] == "none" and len(text) >= 24
                and (record["type"] in _FLOAT_TYPES or record["mineru_type"] == "page_footnote")):
            start = _find(markdown, text, 0)
            if start >= 0 and _find(markdown, text, start + 1) < 0:
                end = start + len(text)
                i = bisect_left(occupied, (start, end))
                if ((i == 0 or occupied[i - 1][1] <= start)
                        and (i == len(occupied) or end <= occupied[i][0])):
                    occupied.insert(i, (start, end))
                    record.update(md_start=start, md_end=end, match="exact")
    return records


def _replace_index(path: Path, records: list[dict]) -> None:
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False)
    staged = Path(temporary.name)
    try:
        with temporary:
            for record in records:
                temporary.write(json.dumps(record, ensure_ascii=False) + "\n")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def build_provenance(folder: Path, manifest: dict) -> dict:
    began = monotonic()
    # Preserve newline characters so offsets address the saved UTF-8 text.
    markdown = (folder / "markdown.md").read_bytes().decode("utf-8")
    records = index_blocks(_read_json(folder / "middle_json.json"),
                           _read_json(folder / "structured_content.json"), markdown)
    if not records:
        raise ValueError("MinerU returned no blocks for the provenance index.")
    _replace_index(folder / INDEX, records)
    exact = sum(record["match"] == "exact" for record in records)
    summary = {
        "blocks": len(records), "blocks_by_type": dict(Counter(record["type"] for record in records)),
        "exact_match_percent": 100 * exact / len(records),
        "pages_covered": sorted({record["page"] for record in records}),
        "build_seconds": monotonic() - began,
    }
    _write_json(folder / "parse.json", manifest | {"provenance_summary": summary})
    return summary
