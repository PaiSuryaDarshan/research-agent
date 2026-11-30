import json
from collections import Counter
from pathlib import Path

from research_agent.agents.research.models import normalize_doi

DOI_SERVERS = {
    "10.48550/": "arXiv",
    "10.26434/": "ChemRxiv",
    "10.2139/ssrn.": "SSRN",
    "10.21203/rs.": "Research Square",
    "10.20944/preprints": "Preprints.org",
    "10.31223/": "EarthArXiv",
    "10.31219/": "OSF Preprints",
}
NAMED_SERVERS = (*DOI_SERVERS.values(), "bioRxiv", "medRxiv", "TechRxiv")


def _known_server(name: str) -> str | None:
    name = name.strip().casefold()
    for server in NAMED_SERVERS:
        canonical = server.casefold()
        if name == canonical or name.startswith(canonical + " "):
            return server
    return None


def _servers(row: dict) -> set[str]:
    dois = [
        normalized for identifier in [row.get("doi"), *row.get("merged_ids", [])]
        if (normalized := normalize_doi(identifier))
    ]
    servers = {name for doi in dois for prefix, name in DOI_SERVERS.items() if doi.startswith(prefix)}
    if row.get("preprint_ids") or row.get("source") == "arxiv":
        servers.add("arXiv")
    venue = (row.get("venue") or "").strip()
    if name := _known_server(venue):
        servers.add(name)
    for name in row.get("repository_sources", []):
        if name.strip():
            servers.add(_known_server(name) or name.strip())
    if not servers.intersection({"bioRxiv", "medRxiv"}) and any(doi.startswith("10.1101/") for doi in dois):
        servers.add("bioRxiv / medRxiv (unspecified)")
    return servers


def _count(path: Path) -> dict[str, int]:
    counts: Counter[str] = Counter()
    names: dict[str, str] = {}
    with path.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                servers = _servers(json.loads(line))
                counts.update({names.setdefault(name.casefold(), name) for name in sorted(servers)})
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold())))


def count_preprints(folder: Path) -> tuple[dict[str, int], dict[str, int] | None]:
    pool = folder / "all_candidates.jsonl"
    return _count(folder / "candidates.jsonl"), _count(pool) if pool.exists() else None
