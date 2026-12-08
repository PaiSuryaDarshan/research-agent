# Isolated CUDA environments

CPU environments and locks are unchanged. Parser versions match their CPU locks:
Docling 2.150.1, MinerU 4.2.2, Marker 2.2.0 (Surya 0.23.0).

All three GPU environments use torch 2.11.0+cu128 and torchvision 0.26.0+cu128
from the official CUDA 12.8 index. CPU Docling/Marker use torch 2.15.0+cpu and
torchvision 0.29.2; cu128 is no longer published for those newer Torch versions.
Each GPU environment passed CUDA runtime/version, sm_120 and matrix-operation
checks on the RTX 5060 Ti. GPU ONNX runtime 1.23.2 (CUDA 12/cuDNN 9) replaces CPU ONNX runtime
1.32.0. The first 1.32.0 GPU trial required CUDA 13 DLLs and failed;
1.23.2 is the single compatibility fix to match the cu128 PyTorch runtime. MinerU additionally installs its Torch-backend dependencies (including
transformers, accelerate, safetensors and torch). The freeze files record every
dependency difference, not just parser versions. No DirectML package is installed.

Recreate from the locks, one environment/check at a time:

```powershell
& .venvs/dev/Scripts/python.exe scripts/setup_cuda_envs.py
```

The setup command addresses only `*-cuda` directories. It never installs into
the CPU environments. Fully pinned locks use PyPI plus the official cu128 index.

Native server: official llama.cpp **b10000** (47a39665e), Windows x64 CUDA 13.3.
The local driver reports CUDA UMD 13.4. The binary detected the RTX 5060 Ti via
`--list-devices`. Asset URLs and SHA-256 hashes are in `llama-cuda-build.json`.
Extract both recorded ZIP assets into `.tmp/llama-cuda/b10000/`; binaries,
runtime DLLs and GGUF weights must never be committed. Surya uses
`SURYA_INFERENCE_BACKEND=llamacpp` with this binary, one slot, GPU offload, and
its locked default `datalab-to/surya-ocr-2.5-gguf` model/projector. MinerU uses
its own GGUF/projector through an owned CUDA server; its bundled native wheel
contains CPU/Vulkan libraries, so it is not used to claim CUDA inference.

Official references:

- [PyTorch versions](https://pytorch.org/get-started/previous-versions/)
- [CUDA 12.8 deprecation](https://pytorch.org/blog/pytorch-2-12-release-blog/)
- [ONNX CUDA requirements](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html)
- [llama.cpp b10000](https://github.com/ggml-org/llama.cpp/releases/tag/b10000)
- [Surya llama.cpp backend](https://github.com/datalab-to/surya/blob/master/surya/inference/backends/llamacpp.py)
