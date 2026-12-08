import csv
import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from os import name as os_name
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from time import monotonic, sleep
from urllib.parse import quote

import httpx
from dotenv import dotenv_values

from ...pipeline import _now, _read_json, _write_json
from .dedup import arxiv_id
from .models import Candidate, is_work_id, work_id
from .openalex import OpenAlexClient, OpenAlexError, openalex_key

LIBRARY = Path("data/library")
MAX_BYTES = 100_000_000
PDF_MAGIC = b"%PDF"
MISSING_FIELDS = ("key", "doi", "title", "year", "reason", "suggested_filename")


def _arxiv(work: Candidate) -> str | None:
    for value in (*work.preprint_ids, work.doi or "", work.openalex_id):
        if identifier := arxiv_id(value, allow_bare=True):
            return identifier
    return None


def library_key(work: Candidate) -> str:
    """Encode identifier punctuation reversibly for a Windows-safe directory name."""
    if work.doi and re.match(r"10\.\d+/\S", work.doi):
        identifier = work.doi
    elif preprint := _arxiv(work):
        identifier = f"arxiv-{preprint}"
    else:
        if not is_work_id(work.openalex_id):
            raise ValueError("A screened paper has no usable DOI, arXiv ID or OpenAlex ID.")
        identifier = f"openalex-{work_id(work.openalex_id)}"
    key = quote(identifier, safe="")
    key = key.rstrip(".") + "%2E" * (len(key) - len(key.rstrip(".")))
    if len(key) > 120:
        key = key[:80] + "~" + hashlib.sha256(identifier.encode()).hexdigest()[:32]
    return key


@contextmanager
def _library_lock(library: Path) -> Iterator[None]:
    # The OS releases this lock even if a fetch process is interrupted.
    with (library / "_fetch.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os_name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("The PDF library is busy. Retry when the other library command finishes.") from error
        yield


def _kept_papers(screened: Path) -> dict[str, Candidate]:
    works = []
    for line in screened.read_bytes().splitlines():
        if line.strip():
            row = json.loads(line)
            if row["decision"] in {"include", "unsure"}:
                works.append(Candidate.model_validate(row))
    # Provisional D-054 cutoff until a second screening stage is designed.
    papers = {}
    for work in sorted(works, key=lambda work: (not work.foundational, -work.score, work.rank)):
        papers.setdefault(library_key(work), work)
    return papers


def _repository(location: dict) -> bool:
    if (location.get("source") or {}).get("type") == "repository":
        return True
    for field in ("pdf_url", "landing_page_url"):
        url = location.get(field)
        if isinstance(url, str):
            try:
                host = httpx.URL(url).host.lower().rstrip(".")
            except httpx.InvalidURL:
                continue
            if host in {"pmc.ncbi.nlm.nih.gov", "europepmc.org", "www.europepmc.org"}:
                return True
    return False


def _url_options(oa: Candidate, preprint: str | None) -> list[tuple[str, str]]:
    best = oa.best_oa_location
    access = oa.open_access or {}
    locations = [location for location in oa.oa_locations or [] if location.get("is_oa") is True]
    if best and best.get("is_oa") is not False:
        locations.insert(0, best)
    locations.sort(key=lambda location: not _repository(location))
    urls = [(location.get("pdf_url"), "openalex_oa") for location in locations]
    if preprint:
        urls.append((f"https://arxiv.org/pdf/{preprint}", "arxiv"))
    urls.extend((location.get("landing_page_url"), "openalex_oa") for location in locations)
    if access.get("is_oa") is not False:
        urls.append((access.get("oa_url"), "openalex_oa"))
    unique = {}
    for value, source in urls:
        if isinstance(value, str) and (url := value.strip().partition("#")[0]):
            unique.setdefault(url, source)
    return list(unique.items())


def _lookup(works: Iterable[Candidate], http: httpx.Client) -> tuple[dict[str, Candidate], str | None]:
    ids = list(dict.fromkeys(
        work_id(work.openalex_id) for work in works
        if is_work_id(work.openalex_id) and work.oa_locations is None
    ))
    found = {}
    if ids:
        try:
            client = OpenAlexClient(http, openalex_key(dotenv_values(".env", interpolate=False)))
            for start in range(0, len(ids), 50):
                rows = client.lookup(ids[start:start + 50], select="id,doi,best_oa_location,open_access,ids,locations")
                found.update((work_id(work.openalex_id), work) for work in rows)
        except OpenAlexError as error:
            return found, str(error)
    return found, None


class _PDFError(Exception):
    pass


def _retry_after(value: str, fallback: int) -> float:
    if value.isdecimal():
        return min(60, int(value))
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        return min(60, max(0, (date - datetime.now(UTC)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return fallback


def _write_pdf(chunks: Iterable[bytes], destination: Path, deadline: float | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    header = b""
    with destination.open("wb") as output:
        for chunk in chunks:
            if deadline is not None and monotonic() > deadline:
                raise _PDFError("timeout")
            header = (header + chunk[:len(PDF_MAGIC)])[:len(PDF_MAGIC)]
            if not PDF_MAGIC.startswith(header):
                raise _PDFError("not a pdf")
            size += len(chunk)
            if size > MAX_BYTES:
                raise _PDFError("over 100 MB")
            digest.update(chunk)
            output.write(chunk)
    if header != PDF_MAGIC:
        raise _PDFError("not a pdf")
    return digest.hexdigest(), size


class _Downloads:
    def __init__(self, http: httpx.Client):
        self.http = http
        self.hosts: dict[str, Lock] = {}
        self.last_start: dict[str, float] = {}
        self.guard = Lock()

    def _once(self, url: str, destination: Path, attempts: list[dict]) -> tuple[str, int]:
        for _ in range(11):
            record = {"url": url, "host": None}
            attempts.append(record)
            target = httpx.URL(url)
            record["host"] = target.host or None
            if target.scheme not in {"http", "https"} or not target.host or target.userinfo:
                raise _PDFError("invalid download URL")
            host = target.host.rstrip(".").lower()
            arxiv = host == "arxiv.org" or host.endswith(".arxiv.org")
            # Treat arXiv subdomains as one host for throttling.
            if arxiv:
                host = "arxiv.org"
            with self.guard:
                lock = self.hosts.setdefault(host, Lock())
            with lock:
                if host in self.last_start:
                    delay = self.last_start[host] + (3 if arxiv else 1) - monotonic()
                    if delay > 0:
                        sleep(delay)
                self.last_start[host] = monotonic()
                with self.http.stream("GET", target, follow_redirects=False) as response:
                    record["status"] = response.status_code
                    if response.is_redirect and (location := response.headers.get("location")):
                        url = str(target.join(location))
                        continue
                    response.raise_for_status()
                    length = response.headers.get("content-length", "")
                    if length.isdecimal() and int(length) > MAX_BYTES:
                        raise _PDFError("over 100 MB")
                    return _write_pdf(response.iter_bytes(), destination, self.last_start[host] + 60)
        raise _PDFError("too many redirects")

    def download(self, url: str, destination: Path, attempts: list[dict]) -> tuple[str, int]:
        rate_limited = False
        for attempt in range(3):
            try:
                return self._once(url, destination, attempts)
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                attempts[-1]["reason"] = f"HTTP {status}"
                if attempt == 2 or (status == 429 and rate_limited) or (status != 429 and not 500 <= status <= 599):
                    raise _PDFError(f"HTTP {status}") from error
                delay = 2 ** attempt
                if status == 429:
                    rate_limited = True
                    delay = _retry_after(error.response.headers.get("retry-after", ""), delay)
                sleep(delay)
            except httpx.TimeoutException as error:
                attempts[-1]["reason"] = "timeout"
                raise _PDFError("timeout") from error
            except (httpx.RequestError, httpx.InvalidURL) as error:
                attempts[-1]["reason"] = "download failed"
                raise _PDFError("download failed") from error
            except _PDFError as error:
                attempts[-1]["reason"] = str(error)
                raise
        raise AssertionError("Retry loop did not return or raise")


def _store(library: Path, key: str, work: Candidate, source: str, url: str | None,
           oa: Candidate, write_pdf: Callable[[Path], tuple[str, int]]) -> None:
    with TemporaryDirectory(prefix="_stage-", dir=library) as directory:
        staged = Path(directory)
        digest, size = write_pdf(staged / "paper.pdf")
        _write_json(staged / "meta.json", {
            "key": key, "doi": work.doi, "arxiv_id": _arxiv(work) or _arxiv(oa),
            "openalex_id": work.openalex_id if is_work_id(work.openalex_id) else None,
            "title": work.title, "source": source, "url": url,
            "oa_status": (oa.open_access or {}).get("oa_status"),
            "sha256": digest, "bytes": size, "fetched_at": _now(),
        })
        staged.rename(library / key)


def _drop_intake(library: Path, papers: dict[str, Candidate]) -> list[dict]:
    drop = library / "_drop"
    drop.mkdir(exist_ok=True)
    keys = {f"{key}.pdf".casefold(): key for key in papers}
    records = []
    for path in sorted(drop.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        key = keys.get(path.name.casefold())
        record = {"filename": path.name, "key": key}
        if key is None:
            record["status"] = "unmatched"
        elif (library / key / "paper.pdf").is_file():
            record["status"] = "already in library"
        else:
            work = papers[key]

            def copy_pdf(destination):
                with path.open("rb") as file:
                    return _write_pdf(iter(lambda: file.read(64 * 1024), b""), destination)

            try:
                _store(library, key, work, "drop", None, work, copy_pdf)
            except _PDFError as error:
                record.update(status="invalid", reason=str(error))
            else:
                path.unlink()
                record["status"] = "from drop"
        records.append(record)
    return records


def _fetch_papers(selected: dict[str, Candidate], library: Path, http: httpx.Client,
                  drop_records: list[dict]) -> tuple[list[dict], str | None]:
    drop_keys = {row["key"] for row in drop_records if row["status"] == "from drop"}
    lookup, lookup_error = _lookup(
        (work for key, work in selected.items() if not (library / key / "paper.pdf").is_file()), http
    )
    downloads = _Downloads(http)

    def fetch(item):
        key, work = item
        attempts = []
        row = {"key": key, "attempts": attempts}
        if (library / key / "paper.pdf").is_file():
            status = "from drop" if key in drop_keys else "already in library"
            return row | {"status": status}
        found = lookup.get(work_id(work.openalex_id))
        oa = work if found is None else work.model_copy(update={
            "best_oa_location": work.best_oa_location or found.best_oa_location,
            "open_access": work.open_access or found.open_access,
            "oa_locations": found.oa_locations,
        })
        reason = "OA lookup failed" if lookup_error and is_work_id(work.openalex_id) and found is None else "no OA URL"
        preprint = _arxiv(work) or (_arxiv(found) if found is not None else None)
        for url, source in _url_options(oa, preprint):
            try:
                _store(library, key, work, source, url, oa, lambda path: downloads.download(url, path, attempts))
            except _PDFError as error:
                reason = str(error)
            else:
                return row | {"status": "downloaded", "source": source}
        return row | {"status": "missing", "reason": reason}

    with ThreadPoolExecutor(max_workers=4) as executor:
        return list(executor.map(fetch, selected.items())), lookup_error


def _missing_csv(folder: Path, selected: dict[str, Candidate], rows: list[dict]) -> None:
    file = NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=folder, delete=False)
    temporary = Path(file.name)
    try:
        with file:
            writer = csv.writer(file)
            writer.writerow(MISSING_FIELDS)
            for row in rows:
                if row["status"] == "missing":
                    key = row["key"]
                    work = selected[key]
                    writer.writerow((key, work.doi, work.title, work.year, row["reason"], f"{key}.pdf"))
        temporary.replace(folder / "fetch_missing.csv")
    finally:
        temporary.unlink(missing_ok=True)


def fetch_run(folder: Path, limit: int, *, library: Path = LIBRARY,
              transport: httpx.BaseTransport | None = None, record_state: bool = True) -> dict:
    if limit < 1:
        raise ValueError("--limit must be at least 1.")
    start, started_at = monotonic(), _now()
    state_path = folder / "state.json"
    state = _read_json(state_path) if state_path.is_file() else None
    screened = folder / "screened.jsonl"
    if state is not None:
        path = state["steps"].get("screen", {}).get("paths", {}).get("screened")
        if path:
            screened = folder / path
    if not screened.is_file():
        raise FileNotFoundError("No screened.jsonl was found for this run.")
    papers = _kept_papers(screened)
    selected = dict(list(papers.items())[:limit])
    library.mkdir(parents=True, exist_ok=True)
    with _library_lock(library):
        drop_records = _drop_intake(library, papers)
        with httpx.Client(timeout=60, headers={"User-Agent": "research-agent/0.1"}, transport=transport) as http:
            rows, lookup_error = _fetch_papers(selected, library, http, drop_records)
        counts = Counter(row["status"] for row in rows)
        missing = Counter(row["reason"] for row in rows if row["status"] == "missing")
        report = {
            "selected": len(selected), "selection_limit": limit, "already_in_library": counts["already in library"],
            "downloaded": counts["downloaded"], "from_drop": counts["from drop"],
            "missing": dict(missing), "papers": rows, "drop": drop_records, "lookup_error": lookup_error,
            "started_at": started_at, "finished_at": _now(), "seconds": monotonic() - start,
        }
        _missing_csv(folder, selected, rows)
        _write_json(folder / "fetch.json", report)
        if record_state and state is not None:
            step = state["steps"].setdefault("fetch", {})
            step.update(
                status="done", error=None, attempts=step.get("attempts", 0) + 1,
                total_attempts=step.get("total_attempts", step.get("attempts", 0)) + 1,
                started_at=report["started_at"], finished_at=report["finished_at"],
                seconds=step.get("seconds", 0.0) + report["seconds"],
                selection_limit=limit,
                paths={"fetch": "fetch.json", "missing": "fetch_missing.csv"},
            )
            if "step_order" in state and "fetch" not in state["step_order"]:
                state["step_order"].append("fetch")
            state["updated_at"] = report["finished_at"]
            _write_json(state_path, state)
        elif record_state and (metadata_path := folder / "run.json").is_file():
            metadata = _read_json(metadata_path)
            metadata["fetch"] = {name: report[name] for name in ("started_at", "finished_at", "seconds")}
            _write_json(metadata_path, metadata)
    return report
