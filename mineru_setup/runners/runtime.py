"""Portable runner supervisor: CPU environment, process-tree timing and durable logs."""

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def environment(device="cpu", settings=None):
    temp = ROOT / ".tmp"
    temp.mkdir(exist_ok=True)
    env = dict(os.environ, TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp),
               CUDA_VISIBLE_DEVICES="", TORCH_DEVICE="cpu", PYTHONUTF8="1",
               MINERU_MODEL_ONNX_DEVICE="cpu", MINERU_MODEL_SMALL_BACKEND="onnx",
               MINERU_DEVICE_MODE="cpu", MINERU_TABLE_DEVICE="cpu",
               MINERU_LLAMA_CPP_BACKEND="cpu", MINERU_MODEL_VLM_ENGINE="llama-cpp")
    for key, folder in {"MINERU_HOME": "mineru", "HF_HOME": "huggingface",
                        "XDG_CACHE_HOME": "cache"}.items():
        env[key] = str(ROOT / "outputs/_models" / folder)
    if device == "cuda":
        env.pop("CUDA_VISIBLE_DEVICES", None)
        env.update(TORCH_DEVICE="cuda", MINERU_DEVICE_MODE="cuda", MINERU_MODEL_SMALL_BACKEND="torch",
                   MINERU_MODEL_ONNX_DEVICE="gpu", MINERU_TABLE_DEVICE="cuda",
                   MINERU_LLAMA_CPP_BACKEND="auto", SURYA_INFERENCE_BACKEND="llamacpp",
                   SURYA_INFERENCE_PARALLEL="1", LLAMA_CPP_NGL="99")
        env.pop("SURYA_INFERENCE_URL", None)
        if settings and settings.get("llama_binary"):
            env["LLAMA_CPP_BINARY"] = str(ROOT / settings["llama_binary"])
    return env


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def configs():
    return yaml.safe_load((ROOT / "configs/runners.yaml").read_text())["runners"]


def python_in(venv):
    return ROOT / venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def versions(packages):
    result = {}
    for package in packages:
        try:
            result[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result[package] = None
    return result


def validate_log(log):
    required = {"runner_id", "input_path", "input_sha256", "page_count", "settings",
                "package_versions", "device_actually_used", "providers", "machine",
                "start_time", "wall_seconds", "load_seconds", "convert_seconds", "truncated_pages", "page_results", "max_output_tokens", "seconds_per_page", "peak_rss_bytes", "status", "error"}
    if not required <= log.keys() or log["status"] not in ("ok", "truncated", "error", "timeout", "empty"):
        raise ValueError("Invalid run log")
    if log["settings"].get("device", "cpu") == "cpu" and log["status"] in ("ok", "truncated") and any(p != "CPUExecutionProvider" for p in log["providers"]):
        raise ValueError("Non-CPU ONNX execution provider")
    if log["settings"].get("device") == "cuda" and log["status"] in ("ok", "truncated"):
        from runners.gpu import assert_cuda_execution
        assert_cuda_execution(log)
        if not log["device_actually_used"].startswith("cuda"):
            raise ValueError("CUDA runner reported CPU fallback")
    for page in log["page_results"]:
        if not {"page", "status", "output_tokens", "finish_reason", "seconds"} <= page.keys() or page["status"] not in ("ok", "truncated", "error"):
            raise ValueError("Invalid per-page result")
        if page["seconds"] < 0 or (page["output_tokens"] is not None and
                                  (type(page["output_tokens"]) is not int or page["output_tokens"] < 0)):
            raise ValueError("Invalid per-page measurement")
    if log["truncated_pages"] != sum(p["status"] == "truncated" for p in log["page_results"]):
        raise ValueError("Inconsistent truncated-page count")
    if log["runner_id"] == "p4_qwen_vlm" and log["status"] in ("ok", "truncated"):
        expected = "truncated" if log["truncated_pages"] else "ok"
        if (log["status"] != expected or len(log["page_results"]) != log["page_count"]
                or any(p["status"] == "error" for p in log["page_results"])):
            raise ValueError("Inconsistent VLM document outcome")
    if log["load_seconds"] < 0 or log["convert_seconds"] < 0:
        raise ValueError("Negative timing")
    if (log["page_count"] < 1 and log["status"] in ("ok", "truncated")) or log["wall_seconds"] < 0 or log["peak_rss_bytes"] < 0:
        raise ValueError("Invalid run measurements")


def kill_tree(child):
    import psutil
    try:
        processes = psutil.Process(child.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        processes = []
    for process in reversed(processes):
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    if child.poll() is None:
        child.kill()
    child.wait()


def process_tree_rss(pid, tracked):
    """Retain discovered descendants, including owned inference servers."""
    import psutil
    try:
        parent = psutil.Process(pid)
        tracked[parent.pid] = parent
    except psutil.NoSuchProcess:
        pass
    for process in list(tracked.values()):
        try:
            for child in process.children(recursive=True):
                tracked[child.pid] = child
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    rss = 0
    for process in list(tracked.values()):
        try:
            rss += process.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return rss


def cleanup_gpu_descendants(tracked):
    """Reap retained job processes even if their parent exited unexpectedly."""
    import psutil
    remaining, warnings = [], []
    for process in reversed(list(tracked.values())):
        try:
            if process.is_running():
                process.kill()
                remaining.append(process)
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            warnings.append(f"Cannot stop owned GPU job process {process.pid}")
    _, alive = psutil.wait_procs(remaining, timeout=5)
    warnings.extend(f"Owned GPU job process {process.pid} remains alive" for process in alive)
    return warnings


def supervise(runner_id, source, out, settings, worker_python=None):
    from runners.gpu import lease
    with lease(settings.get("device") == "cuda"):
        return _supervise(runner_id, source, out, settings, worker_python)


def _supervise(runner_id, source, out, settings, worker_python=None):
    import psutil
    import pymupdf
    gpu = settings.get("device") == "cuda"
    source, out = Path(source).resolve(), Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "images").mkdir(exist_ok=True)
    with pymupdf.open(source) as doc:
        pages = len(doc)
    log = {"runner_id": runner_id, "input_path": str(source), "input_sha256": digest(source),
           "page_count": pages, "settings": settings, "package_versions": settings.get("_package_versions", versions(settings["packages"])),
           "device_actually_used": "unverified", "providers": [],
           "machine": {"os": platform.platform(), "cpu_model": platform.processor(),
                       "physical_cores": psutil.cpu_count(logical=False), "cores": psutil.cpu_count(),
                       "ram_bytes": psutil.virtual_memory().total, "accelerator": None},
           "start_time": datetime.now(UTC).isoformat(), "wall_seconds": 0,
           "load_seconds": 0, "convert_seconds": 0, "truncated_pages": 0, "page_results": [],
           "max_output_tokens": settings.get("max_tokens"), "track": settings.get("track", "core"),
           "peak_vram": None, "baseline_vram": None,
           "seconds_per_page": 0, "peak_rss_bytes": 0, "status": "error", "error": None}
    for name in ("evidence.json", "output.md", "progress.json", "phase.json"):
        (out / name).unlink(missing_ok=True)
    command = [worker_python or sys.executable, str(ROOT / "runners/worker.py"), "--runner", runner_id,
               "--input", str(source), "--out", str(out), "--settings", json.dumps(settings)]
    last_gpu_sample = 0
    if gpu:
        from runners.gpu import (
            ConversionUtilization,
            DeviceMemory,
            active_processes,
            settled_baseline,
            snapshot,
        )
        log["gpu"], readings, settle_seconds, stable = settled_baseline()
        log.update(baseline_vram_samples=readings, baseline_settle_seconds=settle_seconds,
                   baseline_memory_stable=stable)
        baseline_warning = None
        try:
            baseline_processes = active_processes()
        except Exception as exc:
            baseline_processes = []
            baseline_warning = f"Could not enumerate baseline GPU processes: {type(exc).__name__}; VRAM reliability is unknown."
        memory = DeviceMemory(log["gpu"], baseline_processes, baseline_warning)
        if not stable:
            memory.warnings.append("GPU memory did not settle before baseline; device-wide deltas may be unreliable.")
        log.update(memory.fields())
        utilization = ConversionUtilization(out)
        utilization.start()
    start = last_progress = time.monotonic()
    progress_mtime = None
    tracked = {}
    try:
        with (out / "worker.log").open("wb") as stream:
            child = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, env=environment(settings.get("device", "cpu"), settings), cwd=ROOT)
            try:
                while child.poll() is None:
                    try:
                        rss = process_tree_rss(child.pid, tracked)
                        log["peak_rss_bytes"] = max(log["peak_rss_bytes"], rss)
                    except psutil.NoSuchProcess:
                        pass
                    progress = out / "progress.json"
                    if progress.exists() and progress.stat().st_mtime_ns != progress_mtime:
                        progress_mtime = progress.stat().st_mtime_ns
                        last_progress = time.monotonic()
                    now = time.monotonic()
                    if gpu and now - last_gpu_sample >= .5:
                        state = snapshot()
                        memory.sample(state)
                        log.update(memory.fields())
                        last_gpu_sample = now
                        if state["used_mib"] > min(state["total_mib"] - 128, settings.get("vram_limit_mib", 15800)):
                            log.update(status="error", error="GPU VRAM safety budget exceeded")
                            kill_tree(child)
                            break
                    # Whole-document APIs expose no page callbacks: apply an aggregate page budget.
                    limit = min(settings["document_timeout"], settings["page_timeout"] * pages)
                    if now - start > limit or (runner_id == "p4_qwen_vlm" and now - last_progress > settings["page_timeout"]):
                        log.update(status="timeout", error="Runner exceeded its page/document time budget")
                        kill_tree(child)
                        break
                    time.sleep(.1)
            except BaseException:
                kill_tree(child)
                raise
        evidence = out / "evidence.json"
        if evidence.exists():
            log.update(json.loads(evidence.read_text(encoding="utf-8")))
        if log["status"] != "timeout":
            if child.returncode:
                log["error"] = log["error"] or (out / "worker.log").read_text(encoding="utf-8", errors="replace")[-4000:]
            elif log.get("document_status") == "error":
                log.update(status="error", error="; ".join(p.get("error", "") for p in log["page_results"] if p["status"] == "error"))
            elif not (out / "output.md").exists() or not (out / "output.md").read_text(encoding="utf-8").strip():
                log.update(status="empty", error="No Markdown text produced")
            else:
                log.update(status=log.get("document_status", "ok"), error=None)
                if log["status"] == "error":
                    log["error"] = "; ".join(p.get("error", "") for p in log["page_results"] if p["status"] == "error")
    except Exception as exc:
        log.update(status="error", error=f"{type(exc).__name__}: {exc}")
    finally:
        if gpu:
            utilization.close()
            cleanup_warnings = cleanup_gpu_descendants(tracked)
            if cleanup_warnings:
                log.update(status="error", error="; ".join(cleanup_warnings),
                           server_cleanup_warnings=cleanup_warnings)
    if gpu:
        log.update(memory.fields())
        log.update(utilization.fields())
        if log["status"] in ("ok", "truncated"):
            from runners.gpu import assert_cuda_execution
            try:
                proof = assert_cuda_execution(log)
                log.update(device_actually_used="cuda", cuda_verified=True, cuda_verification_evidence=proof)
            except RuntimeError as exc:
                log.update(status="error", error=str(exc), cuda_verified=False)
    log["wall_seconds"] = time.monotonic() - start
    log["seconds_per_page"] = log["convert_seconds"] / pages
    validate_log(log)
    (out / "run.json").write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    return log


def main(runner_id):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", choices=["cpu", "cuda"], default=configs()[runner_id]["device"])
    parser.add_argument("--settings", default="{}", help="JSON object")
    args = parser.parse_args()
    settings = {**configs()[runner_id], **json.loads(args.settings)}
    if args.device != settings["device"] or settings["device"] != configs()[runner_id]["device"] or settings["mode"] != configs()[runner_id]["mode"]:
        parser.error("Runner requires its configured device and pinned mode")
    settings["_package_versions"] = versions(settings["packages"])
    command = [str(python_in(".venvs/dev")), str(ROOT / "runners/supervisor.py"),
               "--runner", runner_id, "--input", str(args.input.resolve()), "--out", str(args.out.resolve()),
               "--settings", json.dumps(settings), "--worker-python", sys.executable]
    raise SystemExit(subprocess.run(command, cwd=ROOT, env=environment(settings["device"], settings)).returncode)
