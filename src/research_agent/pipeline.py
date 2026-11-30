import json
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from unicodedata import normalize

import httpx

from .agents.research.discovery import discover, save_run
from .agents.research.openalex import OpenAlexError
from .agents.research.queries import QueryDetail, QueryPlan, generate
from .agents.research.screening import screen_run
from .llm.lmstudio import LMStudioError, local_client

RETRYABLE = (LMStudioError, OpenAlexError, httpx.HTTPError)
MAX_ATTEMPTS = 2


class PipelineError(Exception):
    """A run cannot continue with its saved state."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: dict) -> None:
    # Close the temporary file before replacing the checkpoint on Windows.
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _queries(folder: Path, state: dict) -> dict:
    _write_json(folder / "scope.json", generate(state["topic"]))
    return {"paths": {"scope": "scope.json"}}


def _approve_scope(folder: Path, state: dict) -> dict:
    return {}


def _discover(folder: Path, state: dict) -> dict:
    scope: QueryPlan = _read_json(folder / "scope.json")
    topic = state["topic"]
    options = state["options"]
    queries = scope["queries"]
    original_details = {detail["query"]: detail for detail in scope["query_details"]}
    query_details: list[QueryDetail] = [
        original_details.get(query, {"query": query, "branch": "edited", "anchor_appended": False})
        for query in queries
    ]
    candidates, stats = discover(
        topic, queries, options["max_per_query"],
        max_candidates=options["max_candidates"], feedback_anchor=scope["anchor"],
    )
    discovery_folder = save_run(
        topic, queries, options["max_per_query"], candidates, stats,
        runs_dir=folder, questions=scope["questions"], query_source="auto",
        anchor=scope["anchor"], query_details=query_details,
    )
    return {"paths": {"discovery": str(discovery_folder.relative_to(folder))}, "kept": stats.kept}


def _screen(folder: Path, state: dict) -> dict:
    discovery_folder = folder / state["steps"]["discover"]["paths"]["discovery"]
    with local_client() as client:
        stats = screen_run(discovery_folder, client, criteria=state["options"]["criteria"])
    return {
        "paths": {
            "screened": str((discovery_folder / "screened.jsonl").relative_to(folder)),
            "excluded": str((discovery_folder / "screening_excluded.csv").relative_to(folder)),
        },
        "kept": stats["kept"], "total_tokens": stats["total_tokens"],
        "minutes_taken": stats["minutes_taken"],
    }


STEPS = [
    ("queries", _queries),
    ("approve_scope", _approve_scope),
    ("discover", _discover),
    ("screen", _screen),
]


class Pipeline:
    """Run the ordered steps and checkpoint their progress in the run folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.state = _read_json(folder / "state.json")
        # Older checkpoints have only the original cumulative attempt count.
        for step in self.state["steps"].values():
            step.setdefault("total_attempts", step["attempts"])

    @classmethod
    def create(
        cls, topic: str, setup: str = "local", *, max_per_query: int = 50,
        max_candidates: int = 300, criteria: str | None = None,
    ) -> "Pipeline":
        ascii_topic = normalize("NFKD", topic).encode("ascii", "ignore").decode()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_topic.lower()).strip("-")[:80].rstrip("-") or "topic"
        timestamp = datetime.now(UTC)
        folder = Path("data/runs") / f"{timestamp:%Y%m%d-%H%M%S-%f}_{slug}"
        folder.mkdir(parents=True)
        _write_json(folder / "state.json", {
            "topic": topic, "setup": setup, "status": "pending",
            "created_at": timestamp.isoformat(), "updated_at": timestamp.isoformat(),
            "step_order": [name for name, _ in STEPS],
            "options": {
                "max_per_query": max_per_query, "max_candidates": max_candidates, "criteria": criteria,
            },
            "steps": {
                name: {
                    "status": "pending", "attempts": 0, "total_attempts": 0, "error": None,
                    "started_at": None, "finished_at": None, "paths": {},
                }
                for name, _ in STEPS
            },
        })
        return cls(folder)

    def read_scope(self) -> QueryPlan:
        return _read_json(self.folder / "scope.json")

    def _save(self) -> None:
        self.state["updated_at"] = _now()
        _write_json(self.folder / "state.json", self.state)

    def run(self, *, approve: bool = False) -> str:
        for name, action in STEPS:
            step = self.state["steps"][name]
            if step["status"] == "done":
                continue
            if step["status"] == "failed":
                step.update(status="pending", attempts=0, error=None, started_at=None, finished_at=None)
            if name == "approve_scope" and not approve:
                self.state["status"] = "awaiting_approval"
                self._save()
                return self.state["status"]
            if step["attempts"] >= MAX_ATTEMPTS:
                self.state["status"] = step["status"] = "failed"
                step["error"] = step["error"] or "Attempt limit reached before completion."
                step["finished_at"] = step["finished_at"] or _now()
                self._save()
                raise PipelineError(f"{name}: {step['error']}")

            while step["attempts"] < MAX_ATTEMPTS:
                self.state["status"] = "running"
                step.update(status="pending", attempts=step["attempts"] + 1,
                            total_attempts=step["total_attempts"] + 1,
                            started_at=_now(), finished_at=None)
                self._save()
                try:
                    result = action(self.folder, self.state)
                except Exception as error:
                    step.update(error=str(error) or type(error).__name__, finished_at=_now())
                    if isinstance(error, RETRYABLE) and step["attempts"] < MAX_ATTEMPTS:
                        self._save()
                        continue
                    self.state["status"] = step["status"] = "failed"
                    self._save()
                    raise
                step.update(result, status="done", error=None, finished_at=_now())
                self._save()
                break

        self.state["status"] = "done"
        self._save()
        return self.state["status"]
