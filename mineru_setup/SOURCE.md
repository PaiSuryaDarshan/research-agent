# MinerU CUDA setup source

- Repository `parser-benchmark-reboot`
- Absolute path `D:\CodeDevelopment\Personal\parser-benchmark-reboot`
- Commit `5d0807a4c041e4af425a793e765632dd62ed73e8`
- Working tree clean (`git status --short` was empty)
- Copy date 2026-12-08

Each SHA-256 was verified against the source working-tree file. The local
`.gitattributes` preserves the copied bytes through Git checkout.

| Copied path | SHA-256 | Why copied |
| --- | --- | --- |
| `scripts/setup_cuda_envs.py` | `8d6e776b49d609f1bfd8470393d5e36d88e9d29bb30962abb42789645841b4d6` | Listed |
| `envs/lock-mineru-cuda.txt` | `1591e1f521bb9211fdfdc2ee472d8e0eed5a7f0cda6f0cb2e372c48612a20d01` | Listed |
| `envs/llama-cuda-build.json` | `ba49cbd743ee4631f371619a20c096f21d597ce5e9c69f4617d564c75d7d0492` | Listed |
| `envs/CUDA.md` | `1e5153e111fac196056ee9ab22169803c13125a1a3f37af6e0ae78821dacfbba` | Listed |
| `runners/runtime.py` | `83b4ed2cc50de99699ee88f3a0c34c369962ede612fecec876ae8058b763dc23` | Listed |
| `runners/gpu.py` | `8b72b2ce35c8d99b5f57ae2145037daa2d91db65cd60c8f1210db5c1b244bbe2` | Listed |
| `runners/worker.py` | `68d4363cdbc21c82d725009b0ae21b926c22fd5c1df034fe51a027397a1dc163` | Listed |
| `scripts/cut_tier_c_pages.py` | `b25142b4bf63d5a1e02fd8f6bcbf78b0fdfb890c30b2252210361b5a915c3aa5` | Listed |
| `src/parser_bench/checks.py` | `fb420f31d7cacfa62ff98745b7b063c61f4feff5ce53ff43274562274c12ed04` | Listed |
| `configs/runners.yaml` | `5e58268691e428e1e6b0b10d8ae9a413913c4623860d0936e06ba404d0c808a6` | Listed |
| `envs/lock-docling-cuda.txt` | `66bbf3af586613b69d9ed107dbfe8d3558c633a85d9bdccd41775e0b37cca6fb` | Read by pip when invoked by scripts/setup_cuda_envs.py |
| `envs/lock-marker-cuda.txt` | `68191dded492f33302ba4b86c8d59e3176a4dabbb2563ce17770a4729d8cf8c4` | Read by pip when invoked by scripts/setup_cuda_envs.py |
| `runners/timing.py` | `27c474c21894bdfd02ab2f8397381605dc95a7dc4441b4267546d8ab2e457cae` | Imported by runners/gpu.py and runners/worker.py |
| `runners/supervisor.py` | `2565688ac3bd0ce36fc911a01a2998e9dfdee9e1ca690097f4114be8ddf85d0c` | Executed by runners/runtime.py |
| `runners/vlm.py` | `e28a99641952eaf2d04de683921a0ac8ffb5376b87751754a11d458d2b78ccb1` | Imported by runners/worker.py |
| `prompts/qwen_page.md` | `78a2ffe7d06fb607a66fe5c681b7075ac2720e01aab63b0caaac34b8dd708f4f` | Read by runners/vlm.py |
| `scripts/__init__.py` | `161dfa99f955cf3afee5b8dbb79856289404138b20831c035158cab7e524a61a` | Package initializer for scripts |
| `src/parser_bench/__init__.py` | `0607e838f33e62e3996cf15593e9903fc905d82a2a1a6da363fd401d19f155dd` | Package initializer for parser_bench.checks |
| `runners/p2_mineru_standard_cuda.py` | `6ff4a868659cb2004fc7af3f595504a83ee746ab633b4001f2fe567910bfd7ca` | Entry point selected by configs/runners.yaml for p2_mineru_standard_cuda |

## Will break here

The copied files contain no hard-coded absolute filesystem paths or literal
references to the source repo name. The following locations derive absolute
paths or depend on the benchmark's layout.

| File and line | Layout assumption and adaptation for a later run |
| --- | --- |
| `scripts/setup_cuda_envs.py:8,24–40` | The script's grandparent is the setup root. It uses that root for `.tmp`, `.venvs/<tool>-cuda`, the Windows/Linux interpreter layout and `envs/lock-<tool>-cuda.txt`. Supply `uv` on PATH and Python 3.12 later. Keep this layout or update the root and environment paths together. |
| `envs/CUDA.md:19,27–28` | The PowerShell example resolves `.venvs/dev/Scripts/python.exe` and `scripts/setup_cuda_envs.py` from the working directory. The JSON manifest is beside the guide. Extract both pinned ZIPs beneath the setup root at `.tmp/llama-cuda/b10000/` in the rebuild. |
| `scripts/cut_tier_c_pages.py:11,14–27,33–50` | Defaults to the script's grandparent. A relative `--root` resolves from the caller's working directory. That root needs `corpus/publisher/papers.yaml`, the publisher PDFs and `ground_truth/publisher/<key>/pages.yaml`. It writes PDFs to `.tmp/tier_c_pages/` and a root-relative inventory to `corpus/tier_c_pages.csv`. Supply an authorized benchmark data root or adapt these paths. |
| `runners/runtime.py:17,20–39,43–53` | The script's grandparent anchors temp files, the model cache (`outputs/_models`), the llama binary, `configs/runners.yaml` and the selected environment's Python. Keep or relocate those paths together. Relative paths passed to `digest` resolve from the caller's working directory. |
| `runners/runtime.py:75,156,187,273` and `runners/gpu.py:15–16` | Absolute `runners.*` imports require the setup root on Python's import path. Preserve the root bootstrap or update the imports when integrating. |
| `runners/runtime.py:165,183–184,213–214,248–254,286–300` | The wrapper resolves relative input/output CLI paths against the caller's working directory before launching the supervisor, then sets each subprocess cwd to the setup root. It expects `.venvs/dev`, `runners/supervisor.py`, `runners/worker.py` and the configured tool interpreter. Worker logs and evidence are under the supplied output path. Rebuild the environments and use absolute input/output arguments when launching from another directory. |
| `runners/p2_mineru_standard_cuda.py:6–7`, `runners/supervisor.py:8–9`, `runners/worker.py:13–14,44,102,185` | Entrypoints insert their grandparent into `sys.path` to resolve `runners.*`. Preserve that layout or replace the bootstrap during integration. |
| `runners/worker.py:98–107,139,156–170,183,212–219` | The worker uses caller-supplied input/output paths and reads artifacts from the output's `raw` directory or from parser-produced paths. The supervisor normally supplies absolute paths. Supply absolute paths for direct invocation if the caller's cwd differs. |
| `runners/gpu.py:161,187,236–244,255–270,317–332` | NVIDIA tools must resolve on PATH. The lease is under `.tmp`, the native binary is rooted at the setup directory, logs go under the supplied output path, and model/projector files resolve from the model registry or cache. Recreate the CUDA binary and model cache and provide writable temp/output directories. |
| `runners/vlm.py:8,18–21,30,34–42,67–69` | Uses `runners.runtime.ROOT` for `prompts/qwen_page.md`, an external OpenAI-compatible endpoint (localhost by default), and caller-provided input/output paths. Keep the prompt under that root or update its lookup if the separate Qwen branch is used. |
| `configs/runners.yaml:3–4,13–14,25–26,42–43,55–56,68–69,83–84,101–102,119,123–124,137,141–142,155,159–160,175,179–180,195` | All venv, command and llama-binary settings are relative to the benchmark root. Use the copied standard CUDA entry point for this run. The other configured entry points would need their own scripts and environments for a multi-runner benchmark. |
| `src/parser_bench/checks.py:3–4`, `src/parser_bench/__init__.py:1–3` | The copied code has no imports of `parser_bench.*`. A caller importing `parser_bench.checks` needs `mineru_setup/src` on its import path or a separately configured package install. The original scorer also expects the source repo's `parser_bench` and `scoring` packages. |

Using `mineru_setup/` as the cwd gives the copied scripts the expected
folder layout. The setup script can find its locks and would require `uv`,
Python 3.12, package access and CUDA to complete. The guide's command needs the
dev environment first. The runner also needs the locked CUDA environment,
native llama-server, model files and an input PDF. The Tier C cutter requires
the excluded benchmark data, so changing cwd alone will not make it run.
These conclusions come from source inspection.

## How p2_mineru_standard_cuda is invoked

`configs/runners.yaml:122–139`:

```yaml
  p2_mineru_standard_cuda:
    venv: .venvs/mineru-cuda
    command: runners/p2_mineru_standard_cuda.py
    mode: standard
    device: cuda
    page_timeout: 300
    document_timeout: 3600
    packages:
    - mineru
    - torch
    - llama-cpp-python
    - onnxruntime-gpu
    track: speed
    base_runner: p2_mineru_standard
    vram_limit_mib: 15800
    llama_binary: .tmp/llama-cuda/b10000/llama-server.exe
    llama_context: 16384
    llama_cuda_runtime: '13.3'
```

The benchmark driver launches the configured interpreter and entry point
(`scripts/run_benchmark.py:170–173`). The entry point calls
`main("p2_mineru_standard_cuda")` (`runners/p2_mineru_standard_cuda.py:6–10`).
It launches the dev supervisor, which starts the worker under the MinerU
interpreter (`runners/runtime.py:183–184,213–214,286–300` and
`runners/supervisor.py:11–18`).

The following are the effective CUDA environment overrides in
`runners/runtime.py:20–40`, where `<root>` is the absolute setup root.
The code inherits the other environment variables and removes
`CUDA_VISIBLE_DEVICES` and `SURYA_INFERENCE_URL`.

```text
TEMP=<root>/.tmp
TMP=<root>/.tmp
TMPDIR=<root>/.tmp
PYTHONUTF8=1
TORCH_DEVICE=cuda
MINERU_MODEL_ONNX_DEVICE=gpu
MINERU_MODEL_SMALL_BACKEND=torch
MINERU_DEVICE_MODE=cuda
MINERU_TABLE_DEVICE=cuda
MINERU_LLAMA_CPP_BACKEND=auto
MINERU_MODEL_VLM_ENGINE=llama-cpp
MINERU_HOME=<root>/outputs/_models/mineru
HF_HOME=<root>/outputs/_models/huggingface
XDG_CACHE_HOME=<root>/outputs/_models/cache
SURYA_INFERENCE_BACKEND=llamacpp
SURYA_INFERENCE_PARALLEL=1
LLAMA_CPP_NGL=99
LLAMA_CPP_BINARY=<root>/.tmp/llama-cuda/b10000/llama-server.exe
```

The worker adds `MINERU_MODEL_VLM_SERVER_URL=http://127.0.0.1:<port>` and
`MINERU_MODEL_VLM_MAX_CONCURRENCY=1` (`runners/gpu.py:317–325`).
The port is allocated on loopback, and the model and projector come from
`vlm_model_repo("llama-cpp")` using its `main` and `mmproj` keys.
The server first receives a separate `--version` call, then runs with the
following arguments (`runners/gpu.py:253–270,317–325`).

```text
"<root>/.tmp/llama-cuda/b10000/llama-server.exe" -m "<main GGUF>" --mmproj "<mmproj GGUF>" -ngl 99 --host 127.0.0.1 --port <port> --parallel 1 --ctx-size 16384 --jinja --special -lv 5
```

The MinerU CLI is called in-process through `mineru.kit.main.main()` with
this `sys.argv` (`runners/worker.py:98,140–163`). The copied code
instruments MinerU's hybrid runtime and passes the tier without a separate
backend argument.

```text
mineru-kit parse "<source PDF>" -o "<output>/raw/document.zip" --tier standard --format zip
```

### Source-only files for the 44-input run and scoring

- Run driver `scripts/run_benchmark.py`. Input enumeration uses
  `corpus/synthetic/build/matrix.csv` and its PDFs,
  `corpus/real/papers.txt` and each listed arXiv `paper.pdf`, plus
  `corpus/tier_c_pages.csv` and the page PDFs referenced by it. Regenerating
  those pages requires `corpus/publisher/papers.yaml`, publisher PDFs and
  `ground_truth/publisher/*/pages.yaml`. See `scripts/run_benchmark.py:18–35`
  and `docs/GPU_execution.md:119–126,157–172`.
- Scoring entry point `scripts/score_all.py`, document scorer
  `scripts/score_documents.py`, the source packages `src/scoring/` and
  `src/parser_bench/` (the remaining modules), plus
  `pyproject.toml` and `envs/requirements-scoring.txt` for the development and
  scoring runtime. The scoring rules are in `results/selection_rule.md`.
- Scoring inputs include synthetic `reference.md` and `junk.json`, local real
  paper `reference.md` files, and publisher `checks.yaml` under
  `ground_truth/`. Freeze the generated `outputs/index.csv` as
  `results/index_snapshot.csv` and retain the output artifacts it references.
  See `src/scoring/inputs.py:14–39` and `results/README.md`.
- Equation CDM uses `configs/cdm_image.json`, `scripts/export_formula_pairs.py`,
  `scripts/run_cdm.ps1`, `scripts/cdm_container.py` and `scripts/import_cdm.py`.
  It requires matching per-runner pairs, manifest and CDM artifacts under
  `results/cdm/`. See `results/README.md` and `scripts/import_cdm.py:14–22`.
- Reproducing the published CPU-to-CUDA comparison also requires
  `runners/p2_mineru_standard.py`, `envs/lock-mineru.txt` and the CPU baseline
  output and scoring artifacts. See `configs/runners.yaml:54–66,135` and
  `results/selection_rule.md`.
