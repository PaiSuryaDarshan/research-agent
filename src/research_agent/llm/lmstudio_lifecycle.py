import json
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

from ..agents.research.parse_runner import owned_output
from ..pipeline import _now, _read_json, _write_json

RESTORE_FILE = "lmstudio_restore.json"

# Use the SDK shipped with LM Studio to read fields omitted by lms ps --json.
# This only attaches to existing instances. It never loads a model.
_READ_CONFIG = """
const {LMStudioClient} = require(process.argv[1]);
(async () => {
  const client = new LMStudioClient();
  const loaded = (await Promise.all([
    client.llm.listLoaded(),
    client.embedding.listLoaded(),
    client.decision?.listLoaded() ?? [],
  ])).flat();
  const rows = await Promise.all(loaded.map(async model => ({
    identifier: model.identifier,
    contextLength: await model.getContextLength(),
    loadConfig: await model.getLoadConfig(),
  })));
  console.log(JSON.stringify(rows));
})().then(() => process.exit(0), () => process.exit(1));
"""


class ModelLifecycleError(Exception):
    pass


class ModelCommandTimeout(ModelLifecycleError):
    pass


class RestoreError(ModelLifecycleError):
    def __init__(self, message: str, commands: list[list[str]]) -> None:
        super().__init__(message)
        self.commands = commands


def _command(args: list[str], *, timeout: float = 60) -> str:
    try:
        return owned_output(args, encoding="utf-8", errors="replace", stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        operation = " ".join(args[:2]) if args[0].lower().endswith(("lms", "lms.exe")) else "LM Studio SDK"
        raise ModelCommandTimeout(f"{operation} timed out after {timeout:g} seconds. Its process tree was stopped.") from error
    except (OSError, subprocess.SubprocessError) as error:
        operation = " ".join(args[:2]) if args[0].lower().endswith(("lms", "lms.exe")) else "LM Studio SDK"
        detail = getattr(error, "output", None)
        if isinstance(detail, str) and detail.strip():
            operation += f": {detail.strip()[-500:]}"
        raise ModelLifecycleError(f"Could not run {operation}. Check that LM Studio is reachable.") from error


def _json_list(output: str) -> list[dict]:
    # The CLI can print a startup notice before the JSON payload.
    try:
        rows = json.loads(output)
    except ValueError:
        try:
            rows = json.loads(output.strip().splitlines()[-1])
        except (ValueError, IndexError):
            rows = None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ModelLifecycleError("LM Studio did not return a valid loaded-model list.")
    return rows


def _ps(lms: str, *, timeout: float = 60) -> list[dict]:
    return _json_list(_command([lms, "ps", "--json"], timeout=timeout))


def _sdk_config(lms: str) -> list[dict]:
    root = Path(lms).resolve().parent.parent
    node = root / ".internal/utils/node.exe"
    sdk = (root / "extensions/plugins/lmstudio/rag-v1/node_modules/@lmstudio/sdk/dist/index.cjs")
    if not node.is_file() or not sdk.is_file():
        raise ModelLifecycleError("LM Studio did not expose its load settings. "
                                  "Unload models by hand or repair the bundled LM Studio SDK.")
    return _json_list(_command([str(node), "-e", _READ_CONFIG, str(sdk)]))


def _gpu_ratio(config: dict) -> str:
    gpu = config.get("gpu")
    ratio = gpu.get("ratio") if isinstance(gpu, dict) else gpu
    if ratio == "max":
        return "1"
    if ratio == "off":
        return "0"
    if type(ratio) in {float, int} and 0 <= ratio <= 1:
        return str(int(ratio)) if ratio in {0, 1} else str(ratio)
    raise ModelLifecycleError("LM Studio did not expose an exact GPU offload ratio. Unload models by hand.")


_VALUE_FLAGS = {
    "speculativeDraftModel": "--speculative-draft-model",
    "speculativeDraftMaxTokens": "--speculative-draft-max-tokens",
    "speculativeDraftMinTokens": "--speculative-draft-min-tokens",
    "speculativeDraftMinContinueProbability": "--speculative-draft-min-continue-probability",
}


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _snapshot(lms: str, identifiers: set[str] | None = None) -> list[dict]:
    rows = _ps(lms)
    if identifiers is not None:
        rows = [row for row in rows if row.get("identifier") in identifiers]
    if not rows:
        return []
    supplemental = {}
    if any(not isinstance(row.get("loadConfig"), dict) for row in rows):
        supplemental = {row.get("identifier"): row for row in _sdk_config(lms)}
    models = []
    identifiers = set()
    for row in rows:
        identifier = row.get("identifier")
        key = row.get("modelKey")
        if not isinstance(identifier, str) or not identifier or not isinstance(key, str) or not key:
            raise ModelLifecycleError("LM Studio did not report a model key and identifier. Unload models by hand.")
        extra = supplemental.get(identifier, {})
        config = row.get("loadConfig") if isinstance(row.get("loadConfig"), dict) else extra.get("loadConfig")
        if not isinstance(config, dict):
            raise ModelLifecycleError(f"LM Studio did not report load settings for {identifier}. Unload it by hand.")
        context = row.get("contextLength") or extra.get("contextLength")
        if not _positive_int(context) or identifier in identifiers:
            raise ModelLifecycleError("LM Studio did not report unique identifiers and exact context lengths.")
        if row.get("deviceIdentifier"):
            raise ModelLifecycleError(f"Cannot restore remote model {identifier} exactly. Unload it by hand.")
        identifiers.add(identifier)
        model = {
            "key": key, "path": row.get("path"), "variant": row.get("selectedVariant"),
            "identifier": identifier, "context_length": context, "gpu": _gpu_ratio(config),
        }
        if (engine_config := config.get("engineConfigFileContents")) or row.get("engineConfigFileEnabled"):
            if not isinstance(engine_config, str) or not engine_config:
                raise ModelLifecycleError(f"Cannot capture the engine config for {identifier}. Unload it by hand.")
            model["engine_config"] = engine_config
            model["engine_cwd"] = config.get("engineCwd")
        parallel = row.get("parallel") or config.get("maxParallelPredictions")
        if _positive_int(parallel):
            model["parallel"] = parallel
        if (ttl := row.get("ttlMs")) is not None:
            if not _positive_int(ttl) or ttl % 1000:
                raise ModelLifecycleError(f"Cannot restore the TTL of {identifier} exactly. Unload it by hand.")
            model["ttl_seconds"] = ttl // 1000
        for setting in ("speculativeDraftMtp", "speculativeDraftSimple", *_VALUE_FLAGS):
            if setting in config:
                model[setting] = config[setting]
        models.append(model)
    return models


def load_command(model: dict, lms: str = "lms", engine_file: Path | None = None) -> list[str]:
    args = [lms, "load", "--yes", "--identifier", model["identifier"],
            "--context-length", str(model["context_length"]), "--gpu", model["gpu"]]
    for setting, flag in (("parallel", "--parallel"), ("ttl_seconds", "--ttl")):
        if setting in model:
            args.extend([flag, str(model[setting])])
    if model.get("speculativeDraftMtp") is True:
        args.append("--speculative-draft-mtp")
    elif model.get("speculativeDraftSimple") is True:
        args.append("--speculative-draft-simple")
    elif model.get("speculativeDraftMtp") is False:
        args.append("--no-speculative-draft-mtp")
    if model.get("speculativeDraftMtp") or model.get("speculativeDraftSimple"):
        for setting, flag in _VALUE_FLAGS.items():
            if model.get(setting) is not None:
                args.extend([flag, str(model[setting])])
    if engine_file is not None:
        args.extend(["--engine-config-file", str(engine_file)])
        if model.get("engine_cwd"):
            args.extend(["--engine-cwd", model["engine_cwd"]])
        else:
            args.append("--no-engine-cwd")
    return [*args, "--", model.get("variant") or model["key"]]


def _engine_files(path: Path, models: list[dict]) -> list[Path | None]:
    files = []
    for number, model in enumerate(models, start=1):
        engine = path.with_name(f"lmstudio-restore-engine-{number}.json") if "engine_config" in model else None
        files.append(engine.resolve() if engine is not None else None)
    return files


def _restore(path: Path, models: list[dict], lms: str | None) -> None:
    files = _engine_files(path, models)
    commands = [load_command(model, engine_file=engine) for model, engine in zip(models, files)]
    timeouts = []
    try:
        errors = []
        for model, engine in zip(models, files):
            if engine is not None:
                engine.write_text(model["engine_config"], encoding="utf-8", newline="")
        if not lms:
            raise ModelLifecycleError("Install or enable the lms CLI to restore the saved models.")
        current = {row.get("identifier") for row in _ps(lms)}
        for model, engine in zip(models, files):
            if model["identifier"] not in current:
                try:
                    _command(load_command(model, lms, engine), timeout=180)
                except ModelLifecycleError as error:
                    # Give every saved instance a chance, then verify the results.
                    errors.append(str(error))
                    if isinstance(error, ModelCommandTimeout):
                        timeouts.append(str(error))
        saved_ids = {model["identifier"] for model in models}
        current = {model["identifier"]: model for model in _snapshot(lms, saved_ids)}
        mismatches = [model["identifier"] for model in models if model != current.get(model["identifier"])]
        if mismatches:
            raise ModelLifecycleError(" ".join([
                "Could not verify restored settings for " + ", ".join(mismatches) + ".", *errors
            ]))
        for engine in files:
            if engine is not None:
                engine.unlink()
        path.unlink()
    except (ModelLifecycleError, OSError, ValueError, TypeError, KeyError, KeyboardInterrupt) as error:
        detail = str(error) or "Restore interrupted."
        raise RestoreError(f"{detail} The restore file is still at {path}.", commands) from error
    print("LM Studio models restored and verified.", flush=True)
    if timeouts:
        raise ModelCommandTimeout(" ".join(timeouts) + " The restored models were verified.")


def restore_models(folder: Path) -> None:
    path = folder / RESTORE_FILE
    if not path.is_file():
        raise ModelLifecycleError(f"No {RESTORE_FILE} found in this run.")
    models = _read_json(path)["models"]
    _restore(path, models, shutil.which("lms"))


@contextmanager
def mineru_gpu(
    folder: Path, *, manage: bool, check: Callable[..., None], measure: Callable[[], tuple[int, str]],
) -> Iterator[None]:
    if not manage:
        check()
        yield
        return
    path = folder / RESTORE_FILE
    if path.exists():
        raise RestoreError("A previous LM Studio restore is still pending.", [])
    lms = shutil.which("lms")
    if not lms:
        check(lms_missing=True)
        yield
        return
    models = _snapshot(lms)
    if not models:
        check(lmstudio_empty=True)
        yield
        return
    baseline, _ = measure()
    _write_json(path, {"saved_at": _now(), "models": models})
    try:
        print(f"Unloading {len(models)} LM Studio model(s).", flush=True)
        _command([lms, "unload", "--all"])
        deadline = monotonic() + 60
        while True:
            left = deadline - monotonic()
            if left <= 0:
                raise ModelLifecycleError("LM Studio still reports loaded models after unloading.")
            if not _ps(lms, timeout=min(60, left)):
                break
            sleep(min(1, left))
        check(lmstudio_empty=True, deadline=deadline,
              baseline=baseline if any(float(model["gpu"]) > 0 for model in models) else None)
        yield
    finally:
        _restore(path, models, lms)
