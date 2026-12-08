from research_agent.agents.research.provenance import index_blocks


def test_blocks_follow_reading_order_and_heading_levels():
    def block(kind, text, **details):
        return {"type": kind, "bbox": [20, 30, 100, 120], "content": text, **details}

    middle = {"pages": [
        {"page_idx": 0, "page_size": [200, 300], "blocks": [
            block("doc_title", "Study", level=1, index=1),
            block("paragraph_title", "Scope", level=2, index=0),
            block("paragraph_title", "Methods", level=2, index=2),
            block("text", None, lines=[{"spans": [{"content": "First "}, {"content": "paragraph."}]}]),
        ]},
        {"page_idx": 1, "page_size": [200, 300], "blocks": [
            block("paragraph_title", "Details", level=3),
            block("text", "Different   spacing."),
            block("paragraph_title", "Results", level=2),
            block("table", "| Cell |"),
            block("equation", "x=y"),
            block("text", "This never reached Markdown"),
        ]},
    ]}
    markdown = ("## Scope\r\n\r\n# Study\r\n\r\n## Methods\r\n\r\nFirst paragraph."
                "\r\n\r\n### Details\r\n\r\nDifferent spacing.\r\n\r\n## Results\r\n\r\n| Cell |\r\n\r\n$$\r\nx=y\r\n$$")
    rows = index_blocks(middle, {}, markdown)
    assert rows[0]["block_id"] == "p0-b0" and rows[0]["text"] == "Scope"
    assert rows[4]["page"] == 2 and rows[4]["page_idx"] == 1
    assert rows[0]["bbox_norm"] == [0.1, 0.1, 0.5, 0.4]
    assert rows[3]["heading_path"] == [{"title": "Study", "level": 1}, {"title": "Methods", "level": 2}]
    assert rows[5]["heading_path"][-1] == {"title": "Details", "level": 3}
    assert rows[7]["heading_path"] == [{"title": "Study", "level": 1}, {"title": "Results", "level": 2}]
    assert [row["type"] for row in rows[7:9]] == ["table", "equation"]
    assert rows[5]["match"] == "normalised" and rows[5]["md_start"] is None
    assert rows[-1]["match"] == "none" and rows[-1]["md_end"] is None
    for row in rows:
        if row["match"] == "exact":
            assert markdown[row["md_start"]:row["md_end"]] == row["text"]


def test_docvortex_layout_uses_structured_table_and_caption():
    box = [0.1, 0.2, 0.3, 0.4]
    caption_box = [0.1, 0.15, 0.3, 0.18]
    caption = "Measured resistance by temperature."
    table = "| Temperature | Resistance |"
    middle = {"schema": "docvortex.middle", "extensions": {"docvortex_layout": {"pages": [
        {"page_idx": 0, "width_pt": 612, "height_pt": 792}
    ]}}, "pages": [{"page_idx": 0, "blocks": [
        {"type": "page_number", "index": 0, "bbox": box, "content": "1"},
        {"type": "table", "index": 2, "bbox": box, "content": [
            {"type": "table_caption", "index": 1, "bbox": caption_box,
             "content": [{"type": "text", "content": caption}]},
            {"type": "table_body", "index": 2, "bbox": box, "content": "<table>HTML</table>"},
        ]},
        {"type": "text", "index": 3, "bbox": box, "content": "The main paragraph appears before the table."},
    ]}]}
    structured = {"pages": [{"page_idx": 0, "blocks": [
        {"type": "table", "bbox": box, "content": table,
         "captions": [{"bbox": caption_box, "content": caption}]},
    ]}]}
    markdown = f"The main paragraph appears before the table.\n\n{caption}\n\n{table}\n\nSome other number 1."
    page_number, note, tab, body = index_blocks(middle, structured, markdown)
    assert tab["bbox_norm"] == box and tab["page_size"] == [612, 792]
    assert page_number["match"] == "none"
    assert note["type"] == "caption" and note["bbox"] == caption_box
    assert note["match"] == tab["match"] == body["match"] == "exact"
    assert note["md_start"] > body["md_start"]
    assert markdown[tab["md_start"]:tab["md_end"]] == table
