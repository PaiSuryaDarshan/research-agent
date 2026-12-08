"""Launch the copied runner without importing it into research-agent."""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from uuid import uuid4

RUNNER = "p2_mineru_standard_cuda"
ENTRY = f"runners/{RUNNER}.py"


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
        ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
        ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": (wintypes.HANDLE, [ctypes.c_void_p, wintypes.LPCWSTR]),
        "OpenJobObjectW": (wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]),
        "GetCurrentProcess": (wintypes.HANDLE, []),
        "SetInformationJobObject": (wintypes.BOOL, [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]),
        "AssignProcessToJobObject": (wintypes.BOOL, [wintypes.HANDLE, wintypes.HANDLE]),
        "CloseHandle": (wintypes.BOOL, [wintypes.HANDLE]),
    }
    for name, (result, args) in signatures.items():
        function = getattr(kernel, name)
        function.restype, function.argtypes = result, args
    return kernel


@contextmanager
def _windows_job():
    kernel = _kernel()
    name = f"research-agent-mineru-{uuid4()}"
    handle = kernel.CreateJobObjectW(None, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # Closing the parent's handle kills surviving workers and servers, even
        # when an intermediate launcher has exited or the parent is interrupted.
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        yield name
    finally:
        kernel.CloseHandle(handle)


def _join_job(name: str) -> None:
    kernel = _kernel()
    handle = kernel.OpenJobObjectW(1, False, name)  # JOB_OBJECT_ASSIGN_PROCESS
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def run_owned(command: list[str], *, timeout: float, **options) -> subprocess.CompletedProcess:
    """Give a bounded command and its descendants a private process tree."""
    windows = os.name == "nt"
    child = None
    try:
        with (_windows_job() if windows else nullcontext(None)) as job:
            launch = ([sys.executable, "-B", str(Path(__file__).resolve()), "--owned-job", job, *command]
                      if windows else command)
            child = subprocess.Popen(launch, stdin=subprocess.DEVNULL, start_new_session=not windows, **options)
            try:
                stdout, stderr = child.communicate(timeout=timeout)
                return subprocess.CompletedProcess(command, child.returncode, stdout, stderr)
            except subprocess.TimeoutExpired as error:
                raise subprocess.TimeoutExpired(command, timeout, error.output, error.stderr) from error
            finally:
                if not windows:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
    finally:
        if child is not None:
            # The Windows job closes first. Only the interpreter redirector may
            # be outside it, so explicitly reap that bounded process too.
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


def owned_output(command: list[str], *, timeout: float, **options) -> str:
    result = run_owned(command, timeout=timeout, stdout=subprocess.PIPE, text=True, **options)
    result.check_returncode()
    return result.stdout


def invoke(setup: Path, pdf: Path, output: Path) -> int:
    windows = os.name == "nt"
    python = setup / ".venvs/mineru-cuda" / ("Scripts/python.exe" if windows else "bin/python")
    dev = setup / ".venvs/dev" / ("Scripts/python.exe" if windows else "bin/python")
    if not all(path.is_file() for path in (python, dev, setup / ENTRY)):
        raise FileNotFoundError("Build the copied MinerU and dev environments as in mineru_setup/REPRODUCTION.md.")
    try:
        pages = int(owned_output(
            [str(dev), "-B", "-c",
             "import sys, pymupdf; print(pymupdf.open(sys.argv[1]).page_count)", str(pdf)],
            cwd=setup, stderr=subprocess.DEVNULL, timeout=30,
        ).strip())
    except subprocess.TimeoutExpired as error:
        raise ValueError("PDF page count timed out after 30 seconds.") from error
    except (subprocess.CalledProcessError, ValueError) as error:
        raise ValueError("Could not determine the PDF page count with the copied MinerU dev environment.") from error
    if pages < 1:
        raise ValueError("The input PDF has no pages.")
    timeout = max(15 * 60, pages * 60)
    command = [str(python), "-B", str(Path(__file__).resolve()), str(pdf), str(output)]
    with (output / "launcher.log").open("wb") as log:
        try:
            return run_owned(command, cwd=setup, stdout=log, stderr=subprocess.STDOUT,
                             timeout=timeout).returncode
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"MinerU timed out after {timeout} seconds. Its process tree was stopped.") from error


def _launch() -> None:
    pdf, output = sys.argv[1:]
    root = Path.cwd()
    sys.path.insert(0, str(root))
    from runners.runtime import configs, environment

    config = configs()[RUNNER]
    config["implementation_sha256"] = hashlib.sha256(b"".join(
        (root / path).read_bytes() for path in (ENTRY, "runners/runtime.py", "runners/worker.py")
    )).hexdigest()
    os.environ.update(environment("cuda", config))
    os.environ.pop("CUDA_VISIBLE_DEVICES", None)
    os.environ.pop("SURYA_INFERENCE_URL", None)
    os.environ.update(PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1",
                      MINERU_MODEL_SOURCE="local", TRANSFORMERS_OFFLINE="1")
    sys.argv = [ENTRY, "--input", pdf, "--out", output, "--device", "cuda",
                "--settings", json.dumps(config)]
    runpy.run_path(str(root / ENTRY), run_name="__main__")


if __name__ == "__main__":
    if sys.argv[1] == "--owned-job":
        _join_job(sys.argv[2])
        raise SystemExit(subprocess.call(sys.argv[3:], stdin=subprocess.DEVNULL))
    _launch()
