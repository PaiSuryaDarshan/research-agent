import hashlib
import json
import math
import re
import shutil
import stat
import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from zipfile import BadZipFile, ZipFile

from ...llm.lmstudio_lifecycle import ModelLifecycleError, mineru_gpu, restore_models
from ...pipeline import _now, _read_json, _write_json
from .fetching import LIBRARY, _library_lock, library_key
from .models import Candidate
from .parse_runner import RUNNER, invoke, owned_output
from .provenance import INDEX, build_provenance

ARTIFACTS = ("markdown.md", "middle_json.json", "structured_content.json")
MAX_UNPACKED_BYTES = 500_000_000


class ParseError(Exception):
    """A parse error with context safe to print on the CLI."""


class GpuBusy(ParseError):
    exit_code = 4

    def __init__(self, usage: int, processes: list[str]) -> None:
        holder = ", ".join(processes) or "unattributed GPU allocations"
        super().__init__(f"GPU busy ({usage / 1024:.1f} GB in use by {holder}). MinerU needs ~5.5 GB.")


def restore_run_models(folder: Path, *, library: Path = LIBRARY) -> None:
    with _library_lock(library):
        restore_models(folder)


def _gpu_state(deadline: float | None = None) -> tuple[int, str]:
    def timeout() -> float:
        return 60 if deadline is None else min(60, max(0.001, deadline - monotonic()))

    try:
        memory = owned_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL, timeout=timeout(),
        )
        processes = owned_output(
            ["nvidia-smi"], stderr=subprocess.DEVNULL, timeout=timeout(),
        )
        usage = [int(line) for line in memory.splitlines()]
        if not usage:
            raise ValueError("empty GPU response")
    except subprocess.TimeoutExpired as error:
        raise ParseError(f"nvidia-smi timed out after {error.timeout:g} seconds. Its process tree was stopped.") from error
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ParseError("Could not check GPU usage. Make sure nvidia-smi is available on PATH.") from error
    return max(usage), processes


_GPU_LINE = re.compile(r"^\|\s*\d+\s+\S+\s+\S+\s+\d+\s+(C\+G|C|G)\s+(.+?)\s+(N/A|\d+\s*MiB)\s*\|")
_LMSTUDIO = re.compile(r"(?i)\b(?:lm[\s_-]*studio|lms)(?:\.exe)?\b")
_GPU_TOOL = re.compile(r"(?i)\b(?:ollama|llama-server|pythonw?)(?:\.exe)?\b")


def _busy_processes(report: str, lmstudio_empty: bool) -> list[str]:
    busy = []
    for line in report.splitlines():
        row = _GPU_LINE.match(line)
        kind, process, memory = row.groups() if row else ("", line, "N/A")
        lmstudio = _LMSTUDIO.search(process)
        tool = _GPU_TOOL.search(process)
        if lmstudio and lmstudio_empty:
            continue
        if memory == "0MiB" or memory == "0 MiB":
            continue
        # WDDM hides per-process memory. Refuse known inference tools and
        # compute-only processes even then, without counting ordinary desktop rows.
        if lmstudio or tool or kind == "C" or memory != "N/A":
            name = re.split(r"[/\\]", process.strip())[-1]
            busy.append(name)
    return list(dict.fromkeys(busy))


def _gpu_guard(*, lmstudio_empty: bool = False, lms_missing: bool = False,
               deadline: float | None = None, baseline: int | None = None) -> None:
    while True:
        usage, processes = _gpu_state(deadline)
        busy = _busy_processes(processes, lmstudio_empty)
        if usage <= 6 * 1024 and not busy and (baseline is None or usage < baseline):
            return
        if not busy and deadline is not None and monotonic() < deadline:
            sleep(min(1, max(0, deadline - monotonic())))
            continue
        if lms_missing:
            raise ParseError(f"{GpuBusy(usage, busy)} Install or enable the lms CLI, or unload LM Studio models by hand "
                             "and stop other GPU tools.")
        raise GpuBusy(usage, busy)


def _unpack(archive: Path, output: Path) -> None:
    try:
        with ZipFile(archive) as zipped:
            members = {}
            total = 0
            for item in zipped.infolist():
                name = item.orig_filename.replace("\\", "/")
                path = PurePosixPath(name)
                if (path.is_absolute() or PureWindowsPath(name).drive or ".." in path.parts
                        or "\x00" in name or stat.S_ISLNK(item.external_attr >> 16)):
                    raise ParseError("Unsafe path in MinerU ZIP.")
                total += item.file_size
                if total > MAX_UNPACKED_BYTES:
                    raise ParseError("MinerU ZIP exceeds the 500 MB unpacked limit.")
                if path.name in ARTIFACTS and not item.is_dir():
                    if path.name in members:
                        raise ParseError(f"Duplicate {path.name} in MinerU ZIP.")
                    members[path.name] = item
            if members.keys() != set(ARTIFACTS):
                raise ParseError("MinerU ZIP is missing required artifacts.")
            for name, item in members.items():
                with zipped.open(item) as source, (output / name).open("wb") as target:
                    size = 0
                    while chunk := source.read(64 * 1024):
                        size += len(chunk)
                        if size > item.file_size:
                            raise ParseError("MinerU ZIP entry exceeded its declared size.")
                        target.write(chunk)
                    if not size:
                        raise ParseError(f"Empty {name} in MinerU ZIP.")
    except (BadZipFile, RuntimeError, NotImplementedError) as error:
        raise ParseError("Could not unpack the MinerU ZIP.") from error


def _parsed_manifest(output: Path, input_sha256: str | None) -> dict | None:
    if not input_sha256 or not (output / "parse.json").is_file():
        return None
    try:
        record = _read_json(output / "parse.json")
        if (record["status"] == "ok" and record["runner_id"] == RUNNER
                and record["input_sha256"] == input_sha256
                and all((output / name).is_file() and (output / name).stat().st_size for name in ARTIFACTS)):
            return record
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _has_provenance(output: Path, manifest: dict) -> bool:
    index = output / INDEX
    return bool(manifest.get("provenance_summary") and index.is_file() and index.stat().st_size)


def _complete(output: Path, input_sha256: str | None) -> bool:
    manifest = _parsed_manifest(output, input_sha256)
    return manifest is not None and _has_provenance(output, manifest)


def _validated_meta(entry: Path) -> dict:
    meta = _read_json(entry / "meta.json")
    identity = Candidate.model_construct(
        doi=meta.get("doi"), abstract=None,
        openalex_id=meta.get("openalex_id") or "",
        preprint_ids=[meta["arxiv_id"]] if meta.get("arxiv_id") else [],
    )
    if meta.get("key") != entry.name or library_key(identity) != entry.name:
        raise ParseError(f"The library metadata does not match key {entry.name}. Check the PDF and meta.json.")
    return meta


def _digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _has_pdf(entry: Path) -> bool:
    try:
        return stat.S_ISREG((entry / "paper.pdf").stat().st_mode)
    except FileNotFoundError:
        return False


def _parse_paper(entry: Path, setup: Path, commit: str) -> dict:
    pdf = entry / "paper.pdf"
    sha = _validated_meta(entry).get("sha256")
    if not sha or _digest(pdf) != sha:
        raise ParseError("paper.pdf SHA-256 does not match meta.json. Restore the original library PDF.")
    started = _now()
    start = monotonic()
    with TemporaryDirectory(prefix="_mineru-stage-", dir=entry) as directory:
        staging = Path(directory)
        working = staging / "runner"
        working.mkdir()
        code = invoke(setup, pdf, working)
        log = _read_json(working / "run.json") if (working / "run.json").is_file() else {}
        if code or log.get("status") != "ok" or not log.get("cuda_verified"):
            detail = log.get("error") or f"exit {code}, status {log.get('status', 'unavailable')}"
            raise ParseError(f"MinerU did not complete on CUDA ({detail}). Check the copied setup.")
        if log.get("input_sha256") != sha or _digest(pdf) != sha:
            raise ParseError("MinerU input SHA-256 does not match meta.json. Restore the original library PDF.")
        if log.get("runner_id") != RUNNER or type(log.get("page_count")) is not int or log["page_count"] < 1:
            raise ParseError("MinerU returned invalid runner or page provenance.")
        output = staging / "mineru"
        output.mkdir()
        _unpack(working / "raw/document.zip", output)
        versions = log.get("package_versions") or {}
        record = {
            "runner_id": RUNNER, "mineru_setup_commit": commit,
            "versions": {"mineru": versions.get("mineru"), "torch": versions.get("torch"),
                         "llama.cpp": log.get("llama_build")},
            "input_sha256": sha, "pages": log["page_count"],
            "seconds": log.get("wall_seconds", monotonic() - start),
            "seconds_per_page": log.get("seconds_per_page"),
            "started_at": started, "finished_at": _now(), "status": "ok",
        }
        record["provenance_summary"] = build_provenance(output, record)
        final = entry / "mineru"
        previous = entry / "_mineru-previous"
        if final.exists():
            final.rename(previous)
        try:
            output.rename(final)
        except BaseException:
            if previous.exists() and not final.exists():
                previous.rename(final)
            raise
        if previous.exists():
            shutil.rmtree(previous)
    return record


def _entries(folder: Path, library: Path):
    if not (folder / "fetch.json").is_file():
        raise FileNotFoundError("No fetch.json was found for this run.")
    keys = dict.fromkeys(row["key"] for row in _read_json(folder / "fetch.json")["papers"])
    for key in keys:
        if not re.fullmatch(r"(?:10\.[0-9]+%2F|arxiv-|openalex-)[a-zA-Z0-9._%~-]+", key) or key.endswith("."):
            raise ParseError("fetch.json contains an invalid library key. Regenerate the fetch report.")
        yield library / key


def backfill_provenance(folder: Path, *, library: Path = LIBRARY, force: bool = False) -> dict:
    results = {"built": [], "already_indexed": 0, "not_parsed": 0}
    with _library_lock(library):
        for entry in _entries(folder, library):
            output = entry / "mineru"
            if not _has_pdf(entry) or not (output / "parse.json").is_file():
                results["not_parsed"] += 1
                continue
            manifest = _parsed_manifest(output, _validated_meta(entry).get("sha256"))
            if manifest is None:
                results["not_parsed"] += 1
            elif not force and _has_provenance(output, manifest):
                results["already_indexed"] += 1
            else:
                try:
                    summary = build_provenance(output, manifest)
                except (OSError, ValueError, TypeError, KeyError) as error:
                    raise ParseError(f"{entry.name}: {error}") from error
                results["built"].append({"key": entry.name, **summary})
    return results


def _selection(folder: Path, library: Path, limit: int | None, force: bool,
               *, repairs: list[Callable[[], object]] | None = None) -> dict:
    forced = set()
    if force and (previous_report := folder / "parse.json").is_file():
        last = _read_json(previous_report)
        if last.get("force") and last.get("status") in {"paused", "failed", "running"}:
            forced.update(last.get("force_completed", []))
    report = {"selected": 0, "done": 0, "skipped_already_parsed": 0, "missing_pdf": 0, "unselected": 0,
              "force": force, "force_completed": [],
              "failed": 0, "current_paper": None, "papers": []}
    for entry in _entries(folder, library):
        key = entry.name
        current, previous = entry / "mineru", entry / "_mineru-previous"
        if repairs is not None and previous.exists():
            if current.exists():
                repairs.append(partial(shutil.rmtree, previous))
            else:
                repairs.append(partial(previous.rename, current))
        status = "pending"
        if not _has_pdf(entry):
            status = "missing PDF"
            report["missing_pdf"] += 1
        elif not force or key in forced:
            meta = _validated_meta(entry)
            existing = previous if not current.exists() and previous.exists() else current
            complete = _complete(existing, meta.get("sha256"))
            if not complete and repairs is not None:
                manifest = _parsed_manifest(existing, meta.get("sha256"))
                if manifest is not None:
                    repairs.append(partial(build_provenance, current, manifest))
                    complete = True
            if complete:
                status = "already parsed"
                report["skipped_already_parsed"] += 1
                if force:
                    report["force_completed"].append(key)
        if status == "pending":
            if limit is not None and report["selected"] >= limit:
                report["unselected"] += 1
                continue
            report["selected"] += 1
        row = {"key": key, "status": status}
        if status == "pending" and (current / "parse.json").is_file():
            try:
                saved = _read_json(current / "parse.json")
                if isinstance(saved, dict) and type(saved.get("pages")) is int and saved["pages"] > 0:
                    row["pages"] = saved["pages"]
            except (OSError, ValueError):
                pass
        report["papers"].append(row)
    report["left"] = report["selected"] + report["unselected"]
    return report


def _checkpoint(folder: Path, report: dict, started: float, *, status: str) -> None:
    report.update(status=status, finished_at=None if status == "running" else _now(),
                  seconds=monotonic() - started,
                  left=report["selected"] + report["unselected"] - report["done"])
    _write_json(folder / "parse.json", report)


def _update_state(folder: Path, report: dict) -> None:
    path = folder / "state.json"
    if path.is_file():
        state = _read_json(path)
        step = state["steps"].setdefault("parse", {})
        step.update(
            status=report["status"], error=report.get("error"), attempts=step.get("attempts", 0) + 1,
            total_attempts=step.get("total_attempts", step.get("attempts", 0)) + 1,
            started_at=report["started_at"], finished_at=report["finished_at"],
            seconds=step.get("seconds", 0) + report["seconds"], paths={"parse": "parse.json"},
        )
        if "exit_code" in report:
            step["exit_code"] = report["exit_code"]
        else:
            step.pop("exit_code", None)
        if "step_order" in state and "parse" not in state["step_order"]:
            state["step_order"].append("parse")
        state["updated_at"] = report["finished_at"]
        _write_json(path, state)
    elif (path := folder / "run.json").is_file():
        state = _read_json(path)
        state["parse"] = {key: report[key] for key in
                          ("status", "started_at", "finished_at", "seconds", "error", "exit_code")
                          if key in report}
        _write_json(path, state)


def parse_run(folder: Path, *, library: Path = LIBRARY, setup: Path = Path("mineru_setup"),
              limit: int | None = None, force: bool = False, dry_run: bool = False,
              manage_lmstudio: bool = False, max_minutes: float | None = None,
              record_state: bool = True) -> dict:
    if limit is not None and limit < 1:
        raise ParseError("--limit must be at least 1.")
    if max_minutes is not None and (not math.isfinite(max_minutes) or max_minutes < 0):
        raise ParseError("--max-minutes must be a finite non-negative number.")
    if dry_run:
        return _selection(folder, library, limit, force)
    began, started_at = monotonic(), _now()
    deadline = None if max_minutes is None else began + max_minutes * 60
    library, setup = library.resolve(), setup.resolve()
    library.mkdir(parents=True, exist_ok=True)
    with _library_lock(library):
        repairs = []
        report = _selection(folder, library, limit, force, repairs=repairs)
        report.update(started_at=started_at, max_minutes=max_minutes)
        _checkpoint(folder, report, began, status="running")
        try:
            if not report["selected"]:
                for repair in repairs:
                    repair()
            elif deadline is None or monotonic() < deadline:
                with mineru_gpu(folder, manage=manage_lmstudio, check=_gpu_guard, measure=_gpu_state):
                    for repair in repairs:
                        repair()
                    _parse_selected(folder, library, setup, report, began, deadline)
        except (ParseError, ModelLifecycleError, OSError, ValueError, KeyError, TypeError,
                subprocess.SubprocessError, KeyboardInterrupt) as error:
            report["error"] = str(error) or "Interrupted"
            if isinstance(error, GpuBusy):
                report["exit_code"] = error.exit_code
            report["current_paper"] = None
            _checkpoint(folder, report, began, status="failed")
            if record_state:
                _update_state(folder, report)
            raise
        _checkpoint(folder, report, began, status="paused" if report["left"] else "done")
        if record_state:
            _update_state(folder, report)
        return report


def _parse_selected(folder: Path, library: Path, setup: Path, report: dict,
                    began: float, deadline: float | None) -> None:
    try:
        commit = owned_output(["git", "rev-parse", "HEAD"], cwd=setup, stderr=subprocess.DEVNULL,
                              timeout=30).strip()
    except subprocess.TimeoutExpired as error:
        raise ParseError("git rev-parse timed out after 30 seconds. Its process tree was stopped.") from error
    for row in report["papers"]:
        if row["status"] != "pending":
            continue
        if deadline is not None and monotonic() >= deadline:
            break
        report["current_paper"] = row["key"]
        _checkpoint(folder, report, began, status="running")
        try:
            result = _parse_paper(library / row["key"], setup, commit)
        except (ParseError, OSError, ValueError, TypeError, KeyError, KeyboardInterrupt) as error:
            reason = "Interrupted" if isinstance(error, KeyboardInterrupt) else str(error)
            row.update(status="failed", reason=reason)
            report["failed"] += 1
            if isinstance(error, KeyboardInterrupt):
                raise
            raise ParseError(f"{row['key']}: {reason}") from error
        row.update(status="done", seconds_per_page=result["seconds_per_page"])
        report["done"] += 1
        if report["force"]:
            report["force_completed"].append(row["key"])
        report["current_paper"] = None
        _checkpoint(folder, report, began, status="running")
