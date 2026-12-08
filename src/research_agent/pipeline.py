import ctypes
import json
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from unicodedata import normalize

import httpx

from .agents.research.discovery import discover, save_run
from .agents.research.models import DEFAULT_MAX_CANDIDATES, DEFAULT_SOURCES
from .agents.research.openalex import OpenAlexError
from .agents.research.queries import FALLBACK_WARNING, QueryPlan, arxiv_phrases, generate, normalize_query
from .agents.research.screening import screen_run
from .hermes_timeout import PARSE_RESERVE_SECONDS, parse_budget
from .llm.lmstudio import LMStudioClient, LMStudioError, local_client

RETRYABLE = (LMStudioError, OpenAlexError, httpx.HTTPError)
MAX_ATTEMPTS = 2
FULL_TEXT_LIMIT = 40  # Provisional D-054 cutoff.


class PipelineError(Exception):
    """A run cannot continue with its saved state."""


class ScopeError(PipelineError):
    """The saved scope is missing or invalid."""


class ScopeChangedError(PipelineError):
    """The current scope needs a fresh approval."""


class StepFailed(PipelineError):
    def __init__(self, step: str, cause: Exception) -> None:
        self.cause = cause
        detail = "An HTTP request failed." if isinstance(cause, httpx.HTTPError) else str(cause)
        super().__init__(f"Step {step} failed: {detail or type(cause).__name__}")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def confirm_scope(scope: dict) -> bool:
    if sys.platform != "win32":
        return False
    try:
        return _show_scope_dialog(scope)
    except Exception:
        return False


def _show_scope_dialog(scope: dict) -> bool:
    # A noninteractive window station cannot show a dialog the user can click.
    user32 = ctypes.windll.user32
    get_station = user32.GetProcessWindowStation
    get_station.restype = ctypes.c_void_p
    station = ctypes.c_void_p(get_station())
    flags = (ctypes.c_uint32 * 3)()  # USEROBJECTFLAGS: two BOOLs and a DWORD.
    needed = ctypes.c_uint32()
    uoi_flags, wsf_visible = 1, 1
    if not user32.GetUserObjectInformationW(
        station, uoi_flags, ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(needed),
    ) or not flags[2] & wsf_visible:
        return False

    def shortened(text: str, limit: int) -> str:
        text = " ".join(text.split())
        return text if len(text) <= limit else text[:limit - 1] + "…"

    lines = [
        f"Topic: {shortened(scope['topic'], 200)}",
        f"Anchor: {shortened(scope['anchor'] or 'unavailable', 120)}",
    ]
    if scope.get("query_source") == "fallback":
        lines.extend(("", FALLBACK_WARNING))
    for heading, key in (("Research questions", "questions"), ("Search queries", "queries")):
        lines.extend(("", heading))
        lines.extend(f"{i}. {shortened(item, 110)}" for i, item in enumerate(scope[key][:10], 1))
        if len(scope[key]) > 10:
            lines.append(f"… and {len(scope[key]) - 10} more")
    mb_okcancel, mb_iconquestion, mb_topmost, mb_setforeground = 0x1, 0x20, 0x40000, 0x10000
    return user32.MessageBoxW(
        None, "\n".join(lines), "research-agent: approve scope?",
        mb_okcancel | mb_iconquestion | mb_topmost | mb_setforeground,
    ) == 1  # IDOK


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


@contextmanager
def _measure_step(step: dict) -> Iterator[None]:
    start = monotonic()
    step["started_at"] = step.get("started_at") or _now()
    step["finished_at"] = None
    try:
        yield
    finally:
        step["finished_at"] = _now()
        step["seconds"] = step.get("seconds", 0.0) + (monotonic() - start)


@contextmanager
def _trace_model(step: dict) -> Iterator[LMStudioClient]:
    step.setdefault("model", None)
    for count in ("tokens_in", "tokens_out", "calls"):
        step.setdefault(count, 0)
    with local_client() as client:
        step["model"] = client.model
        try:
            yield client
        finally:
            step["tokens_in"] += client.total_tokens_in
            step["tokens_out"] += client.total_tokens_out
            step["calls"] += client.calls


def _queries(folder: Path, state: dict) -> dict:
    with _trace_model(state["steps"]["queries"]) as client:
        scope = generate(state["topic"], client=client, diagnostics_path=folder / "query_generation.json")
    _write_json(folder / "scope.json", scope)
    result = {"paths": {"scope": "scope.json", "diagnostics": "query_generation.json"}}
    if scope.get("query_source") == "fallback":
        result["query_source"] = "fallback"
    return result


def _approve_scope(folder: Path, state: dict) -> dict:
    return {}


def _scope_digest(topic: str, scope: QueryPlan) -> str:
    reviewed = [topic, scope["anchor"], scope["questions"], scope["queries"]]
    if scope.get("query_source") == "fallback":
        reviewed.append("fallback")
    if phrases := arxiv_phrases(topic, scope):
        reviewed.append(phrases)
    return sha256(json.dumps(reviewed).encode("utf-8")).hexdigest()


def _edit_numbered(
    values: list[str], *, label: str, remove: Sequence[int] = (),
    replace: Sequence[tuple[int, str]] = (), add: Sequence[str] = (),
) -> list[tuple[int | None, str]]:
    for number in [*remove, *(number for number, _ in replace)]:
        if not 1 <= number <= len(values):
            raise PipelineError(f"{label} number {number} is out of range (1 to {len(values)}).")
    rows = list(enumerate(values, 1))
    for number in sorted(set(remove), reverse=True):
        del rows[number - 1]
    replacements = {}
    for number, value in replace:
        if number in remove:
            raise PipelineError(f"Cannot replace {label.lower()} {number} because it is also being removed.")
        replacements[number] = _edit_text(value, label)
    edited = [(None, replacements[number]) if number in replacements else (number, value) for number, value in rows]
    edited.extend((None, _edit_text(value, label)) for value in add)
    unique = {}
    for row in edited:
        unique.setdefault(normalize_query(row[1]), row)
    return list(unique.values())


def _edit_text(value: str, label: str) -> str:
    value = value.strip()
    if not value:
        raise PipelineError(f"{label} cannot be empty.")
    return value


def _discover(folder: Path, state: dict) -> dict:
    scope: QueryPlan = _read_json(folder / "scope.json")
    topic = state["topic"]
    if _scope_digest(topic, scope) != state.get("approved_scope_digest"):
        raise ScopeChangedError("scope.json changed after approval and requires review again.")
    options = state["options"]
    queries = scope["queries"]
    candidates, stats = discover(
        topic, queries, options["max_per_query"],
        max_candidates=options["max_candidates"],
        feedback_anchor=None if scope.get("query_source") == "fallback" else scope["anchor"],
        arxiv_query_phrases=arxiv_phrases(topic, scope),
        sources=("openalex",) if options.get("no_arxiv", False) else DEFAULT_SOURCES,
    )
    discovery_folder = save_run(
        topic, queries, options["max_per_query"], candidates, stats,
        runs_dir=folder, questions=scope["questions"], query_source="auto",
        anchor=scope["anchor"], query_details=scope["query_details"],
    )
    return {
        "paths": {"discovery": str(discovery_folder.relative_to(folder))}, "kept": stats.kept,
        "arxiv": {"hits": sum(stats.arxiv_hits.values()), "matched": stats.arxiv_matched,
                  "only_kept": stats.arxiv_only_kept},
    }


def _screen(folder: Path, state: dict) -> dict:
    discovery_folder = folder / state["steps"]["discover"]["paths"]["discovery"]

    def progress(done: int, total: int, cached: int) -> None:
        if done % 50 == 0 or done == total:
            print(f"Screened {done}/{total} ({cached} cached)", flush=True)

    with _trace_model(state["steps"]["screen"]) as client:
        stats = screen_run(discovery_folder, client, criteria=state["options"]["criteria"], progress=progress)
    return {
        "paths": {
            "screened": str((discovery_folder / "screened.jsonl").relative_to(folder)),
            "excluded": str((discovery_folder / "screening_excluded.csv").relative_to(folder)),
        },
        "kept": stats["kept"], "total_tokens": stats["total_tokens"],
        "minutes_taken": stats["minutes_taken"],
    }


def _fetch(folder: Path, state: dict) -> dict:
    from .agents.research.fetching import fetch_run

    report = fetch_run(folder, FULL_TEXT_LIMIT, record_state=False)
    return {**{field: report[field] for field in ("selected", "downloaded", "already_in_library", "missing")},
            "selection_limit": FULL_TEXT_LIMIT, "paths": {"fetch": "fetch.json", "missing": "fetch_missing.csv"}}


def _parse(folder: Path, state: dict) -> dict:
    from .agents.research.parsing import parse_run

    report = parse_run(folder, max_minutes=state["parse_budget"]["available_minutes"], record_state=False,
                       manage_lmstudio=False)
    return {"selected": report["selected"], "parsed": report["done"] + report["skipped_already_parsed"],
            "left": report["left"], "paths": {"parse": "parse.json"}}


def _extract(folder: Path, state: dict) -> dict:
    from .ledger.extraction import extract

    report = extract(folder, max_minutes=state["parse_budget"]["available_minutes"], record_state=False)
    if report["status"] == "partial":
        raise PipelineError(f"{report['failures']} extraction chunk(s) failed. See extract.json.")
    return {"paused": report["status"] == "paused", "paths": {"extract": "extract.json"}}


STEPS = [
    ("queries", _queries),
    ("approve_scope", _approve_scope),
    ("discover", _discover),
    ("screen", _screen),
    ("fetch", _fetch),
    ("parse", _parse),
    ("extract", _extract),
]


def _new_step() -> dict:
    return {
        "status": "pending", "attempts": 0, "total_attempts": 0, "error": None,
        "started_at": None, "finished_at": None, "seconds": 0.0, "paths": {},
    }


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
        max_candidates: int = DEFAULT_MAX_CANDIDATES, criteria: str | None = None,
        no_arxiv: bool = False,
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
                "no_arxiv": no_arxiv,
            },
            "steps": {name: _new_step() for name, _ in STEPS},
        })
        return cls(folder)

    def read_scope(self, *, repair: bool = True) -> QueryPlan:
        path = self.folder / "scope.json"
        try:
            scope = _read_json(path)
        except (OSError, ValueError) as error:
            detail = error.msg if isinstance(error, json.JSONDecodeError) else "File missing or unreadable."
            raise ScopeError(f"Cannot read scope.json: {detail}") from error
        if not isinstance(scope, dict):
            raise ScopeError("Invalid scope.json: expected a JSON object.")
        if "anchor" not in scope or not isinstance(scope["anchor"], (str, type(None))):
            raise ScopeError("Invalid scope.json: anchor must be a string or null.")
        questions = scope.get("questions")
        if not isinstance(questions, list) or any(not isinstance(item, str) for item in questions):
            raise ScopeError("Invalid scope.json: questions must be a list of strings.")
        queries = scope.get("queries")
        if not isinstance(queries, list) or not 1 <= len(queries) <= 10 or any(
            not isinstance(item, str) or not item.strip() for item in queries
        ):
            raise ScopeError("Invalid scope.json: queries must contain 1 to 10 non-empty strings.")
        details = scope.get("query_details")
        if not isinstance(details, list) or len(details) != len(queries) or any(
            not isinstance(detail, dict) or detail.get("query") != query
            or not isinstance(detail.get("branch"), str)
            or not isinstance(detail.get("anchor_appended"), bool)
            for query, detail in zip(queries, details)
        ):
            scope["query_details"] = [
                {"query": query, "branch": "manual", "anchor_appended": False} for query in queries
            ]
            if repair:
                _write_json(path, scope)
        return scope

    def edit_scope(
        self, *, add_queries: Sequence[str] = (), remove_queries: Sequence[int] = (),
        replace_queries: Sequence[tuple[int, str]] = (), anchor: str | None = None,
        add_questions: Sequence[str] = (), remove_questions: Sequence[int] = (),
    ) -> QueryPlan:
        if self.state["status"] != "awaiting_approval":
            raise PipelineError("The scope is available only while the run is awaiting_approval.")
        before = self.read_scope(repair=False)
        if not any((add_queries, remove_queries, replace_queries, anchor is not None, add_questions, remove_questions)):
            return before
        queries = _edit_numbered(
            before["queries"], label="Query", remove=remove_queries, replace=replace_queries, add=add_queries,
        )
        if not 1 <= len(queries) <= 10:
            raise PipelineError("Scope must contain 1 to 10 queries after removing duplicates.")
        questions = _edit_numbered(
            before["questions"], label="Question", remove=remove_questions, add=add_questions,
        )
        after: QueryPlan = {
            **before,
            "anchor": before["anchor"] if anchor is None else _edit_text(anchor, "Anchor"),
            "questions": [text for _, text in questions],
            "queries": [text for _, text in queries],
            "query_details": [
                {"query": text, "branch": "manual", "anchor_appended": False}
                if number is None else before["query_details"][number - 1]
                for number, text in queries
            ],
        }
        if after["queries"] != before["queries"]:
            after.pop("query_source", None)
        changes = {
            key: {"before": before.get(key), "after": after.get(key)}
            for key in ("anchor", "questions", "queries", "query_details", "query_source")
            if before.get(key) != after.get(key)
        }
        if changes:
            _write_json(self.folder / "scope.json", after)
            self.state.setdefault("scope_edits", []).append({"at": _now(), "changes": changes})
            self._save()
        return after

    def _save(self) -> None:
        self.state["updated_at"] = _now()
        _write_json(self.folder / "state.json", self.state)

    def _record_parse_budget(self, budget: dict, began: float) -> float:
        timeout = budget["command_timeout_seconds"]
        minutes = budget["max_minutes"]
        if timeout is not None:
            minutes = max(0.0, (timeout - PARSE_RESERVE_SECONDS - (monotonic() - began)) / 60)
        saved = budget | {"available_minutes": minutes}
        self.state["parse_budget"] = saved
        path = self.folder / "run.json"
        metadata = _read_json(path) if path.is_file() else {}
        _write_json(path, metadata | {"parse_budget": saved})
        return minutes

    def run(self, *, command_timeout: int | None = None) -> str:
        began = monotonic()
        steps = self.state["steps"]
        for name, _ in STEPS:
            steps.setdefault(name, _new_step())
        order = self.state.setdefault("step_order", [])
        for name, _ in STEPS:
            if name not in order:
                order.append(name)
        # A smaller standalone fetch does not satisfy the pipeline's selection.
        if steps["fetch"]["status"] == "done":
            fetch_limit = steps["fetch"].get("selection_limit")
            if fetch_limit is None and (path := self.folder / "fetch.json").is_file():
                report = _read_json(path)
                fetch_limit = report.get("selection_limit")
                if fetch_limit is None and report["selected"] < min(FULL_TEXT_LIMIT, steps["screen"].get("kept", 0)):
                    fetch_limit = report["selected"]
            if fetch_limit is not None and fetch_limit < FULL_TEXT_LIMIT:
                steps["fetch"].update(status="pending", attempts=0)
                steps["parse"].update(status="pending", attempts=0)
                steps["extract"].update(status="pending", attempts=0)
        if self.state["status"] == "done" and all(steps[name]["status"] == "done" for name, _ in STEPS):
            return "done"
        # A failed query generation may have no scope yet. It must be able to retry.
        scope = None
        if steps["queries"]["status"] == "done" or (self.folder / "scope.json").exists():
            scope = self.read_scope()
        # Completed runs are historical. Incomplete runs must have pop-up approval.
        if self.state["status"] != "done" and steps["approve_scope"]["status"] == "done":
            has_popup = self.state.get("approval", {}).get("method") == "popup"
            scope_changed = steps["discover"]["status"] != "done" and (
                scope is None or self.state.get("approved_scope_digest") != _scope_digest(self.state["topic"], scope)
            )
            if not has_popup or scope_changed:
                steps["approve_scope"].update(status="pending", attempts=0)
                self.state.pop("approval", None)
                self.state.pop("approved_scope_digest", None)
        budget = None
        for name, action in STEPS:
            step = steps[name]
            if step["status"] == "done":
                continue
            if step["status"] in {"failed", "paused"}:
                step.update(status="pending", attempts=0, error=None)
                step.pop("exit_code", None)
            if name in {"fetch", "parse", "extract"}:
                if budget is None:
                    budget = parse_budget(command_timeout)
                remaining = self._record_parse_budget(budget, began)
                if remaining <= 0:
                    self.state["status"] = "paused"
                    self._save()
                    return "paused"
            if name == "approve_scope":
                self.state["status"] = "awaiting_approval"
                self._save()
                scope = self.read_scope()
                with _measure_step(step):
                    self._save()
                    try:
                        approved = confirm_scope({**scope, "topic": self.state["topic"]})
                    except Exception:
                        approved = False
                if not approved:
                    self._save()
                    return "approval_declined"
                self.state["approval"] = {"method": "popup", "at": _now()}
                self.state["approved_scope_digest"] = _scope_digest(self.state["topic"], scope)
            if step["attempts"] >= MAX_ATTEMPTS:
                self.state["status"] = step["status"] = "failed"
                step["error"] = step["error"] or "Attempt limit reached before completion."
                step["finished_at"] = step["finished_at"] or _now()
                self._save()
                raise StepFailed(name, PipelineError(step["error"]))

            while step["attempts"] < MAX_ATTEMPTS:
                self.state["status"] = "running"
                step.update(status="pending", attempts=step["attempts"] + 1,
                            total_attempts=step["total_attempts"] + 1)
                try:
                    with _measure_step(step):
                        self._save()
                        result = action(self.folder, self.state)
                except KeyboardInterrupt:
                    self._save()
                    raise
                except Exception as error:
                    detail = "An HTTP request failed." if isinstance(error, httpx.HTTPError) else str(error)
                    step["error"] = detail or type(error).__name__
                    if hasattr(error, "exit_code"):
                        step["exit_code"] = error.exit_code
                    if isinstance(error, RETRYABLE) and step["attempts"] < MAX_ATTEMPTS:
                        self._save()
                        continue
                    self.state["status"] = step["status"] = "failed"
                    self._save()
                    raise StepFailed(name, error) from error
                paused = (name == "parse" and result["left"] > 0) or result.pop("paused", False)
                step.update(result, status="paused" if paused else "done", error=None)
                if paused:
                    self.state["status"] = "paused"
                self._save()
                if paused:
                    return "paused"
                if name == "parse":
                    self.state["status"] = "paused"
                    self._save()
                    return "parsing_done"
                break

        self.state["status"] = "done"
        self._save()
        return self.state["status"]
