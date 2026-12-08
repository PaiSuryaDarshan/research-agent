"""Create local single-page Tier C inputs and a committed hash inventory."""

import argparse
import csv
import hashlib
from pathlib import Path

import pymupdf
import yaml

ROOT = Path(__file__).resolve().parents[1]


def cut_pages(pdf, selections, output, key):
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    with pymupdf.open(pdf) as source:
        for number in selections:
            if not 1 <= number <= len(source):
                raise ValueError(f"Invalid page {number} for {pdf}")
            target = output / f"{key}_p{number}.pdf"
            with pymupdf.open() as doc:
                doc.insert_pdf(source, from_page=number - 1, to_page=number - 1)
                doc.set_metadata({})
                doc.save(target, garbage=4, deflate=True, no_new_id=True)
            rows.append({"key": key, "page": number, "path": str(target),
                         "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root.resolve()
    registry = yaml.safe_load((root / "corpus/publisher/papers.yaml").read_text(encoding="utf-8"))
    rows = []
    for paper in registry["papers"]:
        pdf = root / "corpus/publisher" / paper["filename"]
        if not pdf.exists():
            print(f"Missing publisher PDF: {pdf}")
            continue
        pages = yaml.safe_load((root / "ground_truth/publisher" / paper["key"] / "pages.yaml").read_text(encoding="utf-8"))
        for row in cut_pages(pdf, [p["page"] for p in pages["suggested_pages"]], root / ".tmp/tier_c_pages", paper["key"]):
            row["path"] = Path(row["path"]).relative_to(root).as_posix()
            rows.append(row)
    with (root / "corpus/tier_c_pages.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["key", "page", "path", "sha256"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Cut {len(rows)} Tier C pages")


if __name__ == "__main__":
    main()
