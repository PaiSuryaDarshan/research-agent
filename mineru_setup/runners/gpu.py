"""CUDA-only policy, cross-process lease and owned native llama-server lifecycle."""

import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

from runners.runtime import ROOT
from runners.timing import LoadTimer


class CudaTimer(LoadTimer):
    """Publish conversion boundaries, excluding eager and lazy model loading."""

    def __init__(self, out):
        super().__init__()
        self.out = out
        self.lock = threading.RLock()
        self.depth = 0
        self.started_conversion = False
        self.finished = False

    def publish(self):
        phase = "finished" if self.finished else "convert" if self.started_conversion and not self.depth else "load"
        temp = self.out / "phase.tmp"
        temp.write_text(json.dumps({"phase": phase}))
        # Windows readers briefly deny replacement while the sampler reads.
        for attempt in range(20):
            try:
                temp.replace(self.out / "phase.json")
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(.01)

    @contextmanager
    def load(self):
        with self.lock:
            self.depth += 1
            self.publish()
        try:
            with super().load():
                yield
        finally:
            with self.lock:
                self.depth -= 1
                self.publish()

    def ready(self):
        super().ready()
        with self.lock:
            self.started_conversion = True
            self.publish()

    def finish(self):
        with self.lock:
            self.finished = True
            self.publish()


def assert_cuda_execution(evidence):
    proof = []
    if any(str(device).startswith("cuda") for device in evidence.get("torch_devices", [])):
        proof.append("Torch model/tensor on CUDA")
    sessions = evidence.get("onnx_sessions", [])
    if any(s.get("active_provider") == "CUDAExecutionProvider" for s in sessions):
        proof.append("ONNX active provider CUDAExecutionProvider")
    elif not sessions and "CUDAExecutionProvider" in evidence.get("providers", []):
        proof.append("ONNX CUDAExecutionProvider (legacy session record)")
    if evidence.get("llama_cuda_offload"):
        proof.append("llama.cpp GPU layer-offload log")
    peak = evidence.get("peak_vram") or 0
    if peak < 500 or not proof:
        raise RuntimeError(f"CUDA inference unverified: VRAM delta={peak} MiB (requires >=500); "
                           f"framework/offload evidence={proof or 'missing'}")
    return proof


class ConversionUtilization:
    """Poll NVML independently of slower nvidia-smi memory queries."""

    def __init__(self, out):
        self.out = out
        self.samples = []
        self.errors = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def sample_once(self):
        try:
            if json.loads((self.out / "phase.json").read_text())["phase"] == "convert":
                self.samples.append(nvml_utilization())
        except (OSError, ValueError, KeyError):
            pass
        except Exception as exc:
            self.errors.append(f"{type(exc).__name__}: {exc}")

    def run(self):
        while not self.stop.wait(.1):
            self.sample_once()

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)

    def fields(self):
        return {"gpu_utilization_peak": max(self.samples, default=0),
                "gpu_utilization_samples": self.samples,
                "gpu_utilization_sample_interval_seconds": .1,
                "gpu_utilization_source": "NVML; conversion phase only; diagnostic, not a gate",
                "gpu_utilization_errors": self.errors}


def nvml_utilization():
    return _read_nvml()


def _read_nvml():
    import ctypes
    library, handle = _nvml_handle()
    class Utilization(ctypes.Structure):
        _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]
    result = Utilization()
    status = library.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(result))
    if status:
        raise RuntimeError(f"NVML utilization query failed: {status}")
    return float(result.gpu)


def _nvml_handle():
    import atexit
    import ctypes
    import ctypes.util
    if hasattr(_nvml_handle, "cached"):
        return _nvml_handle.cached
    library = ctypes.CDLL("nvml.dll" if os.name == "nt" else ctypes.util.find_library("nvidia-ml"))
    status = library.nvmlInit_v2()
    if status:
        raise RuntimeError(f"NVML init failed: {status}")
    handle = ctypes.c_void_p()
    status = library.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle))
    if status:
        raise RuntimeError(f"NVML GPU handle failed: {status}")
    atexit.register(library.nvmlShutdown)
    _nvml_handle.cached = library, handle
    return library, handle


def snapshot():
    result = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.used,memory.total",
                             "--format=csv,noheader,nounits", "--id=0"],
                            capture_output=True, text=True, check=True, timeout=10)
    name, driver, used, total = [v.strip() for v in result.stdout.strip().split(",")]
    return {"name": name, "driver": driver, "used_mib": float(used), "total_mib": float(total),
            "utilization": nvml_utilization()}


def settled_baseline(timeout=5):
    """Avoid charging delayed teardown from the previous job to the baseline."""
    start = time.monotonic()
    readings, stable = [], 0
    previous = None
    while True:
        state = snapshot()
        stable = stable + 1 if previous is not None and abs(state["used_mib"] - previous) <= 8 else 1
        previous = state["used_mib"]
        readings.append(previous)
        elapsed = time.monotonic() - start
        if stable >= 3 or elapsed >= timeout:
            return state, readings, elapsed, stable >= 3
        time.sleep(.5)


def active_processes():
    """Include graphics processes when nvidia-smi reports them (also on WDDM)."""
    result = subprocess.run(["nvidia-smi", "--id=0", "-q", "-x"],
                            capture_output=True, text=True, check=True, timeout=10)
    processes = []
    for item in ET.fromstring(result.stdout).findall(".//process_info"):
        pid = item.findtext("pid")
        if pid and int(pid) != os.getpid():
            processes.append({"pid": int(pid), "name": item.findtext("process_name"),
                              "type": item.findtext("type"),
                              "used_memory": item.findtext("used_memory")})
    return processes


class DeviceMemory:
    """Device-wide VRAM delta; never substitute PyTorch allocator statistics."""

    def __init__(self, baseline, processes, warning=None):
        self.baseline = baseline["used_mib"]
        self.maximum = self.baseline
        self.utilization_peak = 0
        self.utilization_samples = []
        self.processes = processes
        self.warnings = [warning] if warning else []
        if processes:
            self.warnings.append("Other GPU processes were active at baseline; device-wide VRAM deltas may be unreliable.")

    def sample(self, state, converting=False):
        self.maximum = max(self.maximum, state["used_mib"])
        if converting and state.get("utilization") is not None:
            self.utilization_samples.append(state["utilization"])
            self.utilization_peak = max(self.utilization_peak, state["utilization"])

    def fields(self):
        return {"baseline_vram": self.baseline,
                "peak_vram": max(0, self.maximum - self.baseline),
                "peak_vram_absolute": self.maximum,
                "vram_unit": "MiB", "vram_scope": "device-wide maximum minus baseline",
                "vram_sample_interval_seconds": .5,
                "gpu_utilization_peak": self.utilization_peak,
                "gpu_utilization_samples": self.utilization_samples,
                "gpu_utilization_source": "NVML; conversion phase only",
                "baseline_gpu_processes": self.processes, "vram_warnings": self.warnings}


@contextmanager
def lease(enabled):
    if not enabled:
        yield
        return
    import psutil
    path = ROOT / ".tmp/gpu-runner.lock"
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        pid = int(path.read_text())
        if psutil.pid_exists(pid):
            raise RuntimeError(f"Another GPU runner owns the GPU lease (PID {pid})")
        path.unlink()
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(str(os.getpid()))
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


@contextmanager
def native_server(model, projector, out, settings, evidence, timer):
    """Use one slot and an owned server; never attach to another user's GPU job."""
    binary = ROOT / settings["llama_binary"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [str(binary), "-m", str(model), "--mmproj", str(projector), "-ngl", "99",
               "--host", "127.0.0.1", "--port", str(port), "--parallel", "1",
               "--ctx-size", str(settings.get("llama_context", 16384)), "--jinja", "--special", "-lv", "5"]
    if settings.get("llama_alias"):
        command.extend(["--alias", settings["llama_alias"]])
    log = out / "llama-server.log"
    version = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=True)
    evidence.update(llama_cuda_runtime=settings.get("llama_cuda_runtime"), llama_backend="llamacpp-cuda", llama_build=(version.stdout + version.stderr).strip(),
                    llama_model=str(model), llama_projector=str(projector), llama_flags=command[1:])
    url = f"http://127.0.0.1:{port}"
    with log.open("wb") as stream:
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT)
        server = {"pid": process.pid, "parent_pid": os.getpid(), "stopped": False}
        evidence.setdefault("inference_servers", []).append(server)
        try:
            with timer.load():
                deadline = time.monotonic() + 300
                while True:
                    if process.poll() is not None:
                        raise RuntimeError("CUDA llama-server exited: " + log.read_text(errors="replace")[-2500:])
                    try:
                        with urllib.request.urlopen(url + "/health", timeout=2) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        pass
                    if time.monotonic() > deadline:
                        raise RuntimeError("CUDA llama-server startup timed out")
                    time.sleep(.5)
            text = log.read_text(errors="replace")
            evidence["llama_cuda_offload"] = bool(re.search(r"offloaded\s+[1-9]\d*/\d+\s+layers", text) and "CUDA0" in text)
            yield url
        finally:
            shutdown_server(process)
            server["stopped"] = process.poll() is not None


def shutdown_server(process):
    """Clean up owned descendants as well as the server, including error paths."""
    import psutil
    try:
        descendants = psutil.Process(process.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        descendants = []
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    for child in reversed(descendants):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass


def prepare_native(runner, out, settings, evidence, timer, stack):
    if runner.startswith("p2_"):
        from mineru.model.registry import vlm_model_repo
        repo = vlm_model_repo("llama-cpp")
        folder = Path(repo.ensure())
        model, projector = folder / repo.paths["main"], folder / repo.paths["mmproj"]
        url = stack.enter_context(native_server(model, projector, out, settings, evidence, timer))
        os.environ["MINERU_MODEL_VLM_SERVER_URL"] = url
        os.environ["MINERU_MODEL_VLM_MAX_CONCURRENCY"] = "1"
    elif runner == "p3_marker_balanced_cuda":
        from huggingface_hub import hf_hub_download
        from surya.settings import settings as surya
        model = hf_hub_download(surya.SURYA_GGUF_REPO, surya.SURYA_GGUF_MODEL_FILE)
        projector = hf_hub_download(surya.SURYA_GGUF_REPO, surya.SURYA_GGUF_MMPROJ_FILE)
        server_settings = {**settings, "llama_alias": surya.SURYA_MODEL_CHECKPOINT}
        url = stack.enter_context(native_server(model, projector, out, server_settings, evidence, timer))
        surya.SURYA_INFERENCE_BACKEND = "llamacpp"
        surya.SURYA_INFERENCE_URL = url + "/v1"
        surya.SURYA_INFERENCE_PARALLEL = 1
        surya.SURYA_INFERENCE_AUTOSTART = False
        evidence["surya_model"] = surya.SURYA_MODEL_CHECKPOINT
