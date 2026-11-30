import csv
import json
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import product
from math import gcd, hypot
from os import getenv
from pathlib import Path
from statistics import mean
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from research_agent.agents.research.models import Candidate
from research_agent.agents.research.ranking import RANKING_WEIGHTS, cut_candidates

from .recall import _reference_key

CAPS = (300, 500, 1000)
COMPONENTS = tuple(RANKING_WEIGHTS)
BASE = tuple(RANKING_WEIGHTS.values())
EMBEDDING_HINT = "Load text-embedding-nomic-embed-text-v1.5 in LM Studio and start its local server."


@dataclass
class Pool:
    folder: Path
    topic: str
    queries: list[str]
    papers: list[Candidate]
    references: dict[str, list[int | None]]
    metadata: dict


def load_pool(folder: Path, references: Sequence[str]) -> Pool:
    metadata = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    with (folder / "all_candidates.jsonl").open(encoding="utf-8") as file:
        papers = sorted((Candidate.model_validate_json(line) for line in file if line.strip()), key=lambda p: p.rank)
    summary = folder / "recall_summary.json"
    saved = json.loads(summary.read_text(encoding="utf-8"))["references"] if summary.is_file() else {}
    matches = {}
    valid_ranks = {paper.rank for paper in papers}
    for reference in references:
        key = _reference_key(reference)
        entry = next((record for record in saved.values() if key in record["identifiers"]), None)
        if entry is not None:
            ranks = [row["pool_rank"] for row in entry["rows"]]
        else:
            if not key.startswith("W") or not key[1:].isdigit():
                raise ValueError(f"No saved reference matches for {reference}. Supply a saved OpenAlex reference ID.")
            with (folder / f"recall_{key}.csv").open(encoding="utf-8-sig", newline="") as file:
                reader = csv.DictReader(file)
                if "pool_rank" not in (reader.fieldnames or []):
                    raise ValueError(f"Saved recall for {reference} has no pool ranks.")
                ranks = [int(row["pool_rank"]) if row["pool_rank"] else None for row in reader]
        if not ranks or any(rank is not None and rank not in valid_ranks for rank in ranks):
            raise ValueError(f"Saved reference matches for {reference} are empty or do not match the pool.")
        matches[reference] = ranks
    return Pool(folder, metadata["topic"], metadata.get("queries", []), papers, matches, metadata)


def selections(pool: Pool, weights: tuple[float, ...], extra: list[float] | None = None,
               caps: Sequence[int] = CAPS) -> dict[int, set[int]]:
    ordered = pool.papers
    if weights != BASE or extra is not None:
        def score(index: int) -> float:
            paper = pool.papers[index]
            value = sum(weight * getattr(paper, component)
                        for component, weight in zip(COMPONENTS, weights, strict=True))
            return value + (0.25 * extra[index] if extra is not None else 0.0)

        ordered = [pool.papers[index] for index in sorted(range(len(pool.papers)), key=score, reverse=True)]
    ranked = [paper.model_copy(update={"rank": rank}) for rank, paper in enumerate(ordered, 1)]
    timestamp = pool.metadata.get("timestamp")
    day = datetime.fromisoformat(timestamp).date() if timestamp else None
    slots = pool.metadata.get("stats", {}).get("new_preprint_slots", 15)
    return {cap: {ordered[paper.rank - 1].rank for paper in cut_candidates(
        ranked, cap, new_preprint_slots=slots, today=day,
    )} for cap in caps}


def _measure(pools: Sequence[Pool], weights: tuple[float, ...], baseline: list[dict[int, set[int]]],
             *, caps: Sequence[int] = CAPS, extras: list[list[float]] | None = None) -> dict:
    rows = []
    topics = defaultdict(list)
    for index, (pool, current) in enumerate(zip(pools, baseline, strict=True)):
        selected = selections(pool, weights, extras[index] if extras is not None else None, caps)
        for reference, ranks in pool.references.items():
            recalls, moves = [], []
            for cap in caps:
                before, after = current[cap], selected[cap]
                recalls.append(sum(rank in after for rank in ranks) / len(ranks))
                moves.append((sum(rank in after - before for rank in ranks),
                              sum(rank in before - after for rank in ranks)))
            rows.append({"folder": pool.folder.name, "reference": reference, "recall": recalls, "moves": moves})
            topics[pool.topic].append(recalls)
    return {"rows": rows, "topics": {topic: [mean(values) for values in zip(*rows)] for topic, rows in topics.items()}}


def experiment(pools: Sequence[Pool], embeddings: list[list[float]] | None = None) -> list[dict]:
    baseline = [selections(pool, BASE) for pool in pools]
    weights = {
        "current": BASE, "graph_heavy": (2 * BASE[0], *BASE[1:]),
        "no_recency": (*BASE[:2], 0.0, BASE[3]),
        "keyword_light": (*BASE[:3], BASE[3] / 2),
        "citations_heavy": (BASE[0], BASE[1] * 2, *BASE[2:]),
    }
    grid = []
    for factors in product((0, 1, 2, 4), repeat=4):
        if gcd(*factors) != 1:  # Ignore zero and duplicate proportional vectors.
            continue
        point = tuple(weight * factor / 2 for weight, factor in zip(BASE, factors, strict=True))
        result = _measure(pools, point, baseline, caps=(1000,))
        objective = mean(values[0] for values in result["topics"].values())
        grid.append((objective, factors, point))
    for _, factors, point in sorted(grid, key=lambda entry: (-entry[0], entry[1]))[:5]:
        weights["grid " + "/".join(f"{factor / 2:g}" for factor in factors)] = point
    results = [{"variant": name, **_measure(pools, point, baseline)} for name, point in weights.items()]
    if embeddings is not None:
        results.append({"variant": "embedding", **_measure(pools, BASE, baseline, extras=embeddings)})
    for result in results:
        deltas = [[new - old for new, old in zip(values, results[0]["topics"][topic], strict=True)]
                  for topic, values in result["topics"].items()]
        result["tradeoffs"] = [cap for cap, values in zip(CAPS, zip(*deltas), strict=True)
                               if min(values) < -1e-12 and max(values) > 1e-12]
    return results


def _vectors(
    http: httpx.Client, endpoint: str, model: str, db: sqlite3.Connection, texts: list[str],
) -> list[list[float]]:
    keys = [sha256(text.encode()).hexdigest() for text in texts]
    cache = dict(db.execute("SELECT key, vector FROM embeddings WHERE model = ?", (model,)))
    missing = list({key: text for key, text in zip(keys, texts, strict=True) if key not in cache}.items())
    for offset in range(0, len(missing), 32):
        batch = missing[offset:offset + 32]
        response = http.post(endpoint, json={"model": model, "input": [text for _, text in batch]})
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda row: row["index"])
        for (key, _), row in zip(batch, data, strict=True):
            vector = row["embedding"]
            norm = hypot(*vector) or 1.0
            cache[key] = json.dumps([component / norm for component in vector])
            db.execute("INSERT OR IGNORE INTO embeddings VALUES (?, ?, ?)", (model, key, cache[key]))
        db.commit()
    return [json.loads(cache[key]) for key in keys]


def optional_embeddings(pools: Sequence[Pool]) -> tuple[list[list[float]] | None, str]:
    settings = dotenv_values(Path(".env"), interpolate=False)
    base = (settings.get("LMSTUDIO_BASE_URL") or getenv("LMSTUDIO_BASE_URL") or "http://localhost:1234").rstrip("/")
    url = urlsplit(base)
    if url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        return None, f"Embedding skipped: LM Studio endpoint is not loopback. {EMBEDDING_HINT}"
    api = base if url.path else base + "/v1"
    try:
        with httpx.Client(timeout=httpx.Timeout(120, connect=3), trust_env=False) as http:
            listing = http.get(api + "/models", timeout=3)
            listing.raise_for_status()
            listed = {row["id"] for row in listing.json()["data"]}
            state = http.get(base.removesuffix("/v1") + "/api/v0/models", timeout=3)
            state.raise_for_status()
            models = [row for row in state.json()["data"]
                      if row["id"] in listed and row.get("type") in {"embedding", "embeddings"}]
            if not models:
                return None, f"Embedding skipped: no embedding model was listed. {EMBEDDING_HINT}"
            model = max(models, key=lambda row: row.get("state") == "loaded")["id"]
            path = Path("data/cache/rank_embeddings.sqlite")
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS embeddings (model TEXT, key TEXT, vector TEXT, PRIMARY KEY(model, key))")
                scores = []
                for pool in pools:
                    query = "search_query: " + "\n".join([pool.topic, *pool.queries])
                    documents = [f"search_document: {paper.title}\n{paper.abstract or ''}" for paper in pool.papers]
                    target, *vectors = _vectors(http, api + "/embeddings", model, db, [query, *documents])
                    scores.append([sum(a * b for a, b in zip(target, vector, strict=True)) for vector in vectors])
            return scores, f"Embedding model: {model} (cosine weight 0.25)."
    except (httpx.HTTPError, OSError, sqlite3.Error, KeyError, TypeError, ValueError):
        return None, f"Embedding skipped: local embedding service was unavailable. {EMBEDDING_HINT}"
