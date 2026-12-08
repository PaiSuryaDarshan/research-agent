"""Recreate only the three isolated CUDA environments from their committed locks."""

import argparse
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = """
import json, torch
assert torch.version.cuda
assert '+cu12' in torch.__version__ or '+cu13' in torch.__version__
assert 'sm_120' in torch.cuda.get_arch_list(), torch.cuda.get_arch_list()
x = torch.ones((16,16), device='cuda')
assert (x @ x).sum().item() == 4096
torch.cuda.synchronize()
print(json.dumps({'torch': torch.__version__, 'cuda': torch.version.cuda,
                  'gpu': torch.cuda.get_device_name(0), 'sm_120': True}))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", nargs="+", choices=["docling", "mineru", "marker"],
                        default=["docling", "mineru", "marker"])
    args = parser.parse_args()
    temp = ROOT / ".tmp"
    temp.mkdir(exist_ok=True)
    env = dict(os.environ, TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp))
    env.pop("CUDA_VISIBLE_DEVICES", None)
    for tool in args.tools:
        folder = ROOT / ".venvs" / (tool + "-cuda")
        python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.exists():
            subprocess.run(["uv", "venv", str(folder), "--python", "3.12"], env=env, check=True)
        subprocess.run(["uv", "pip", "sync", "--python", str(python),
                        str(ROOT / "envs" / f"lock-{tool}-cuda.txt"),
                        "--index", "https://download.pytorch.org/whl/cu128",
                        "--index-strategy", "unsafe-best-match"], env=env, check=True)
        subprocess.run([str(python), "-c", VERIFY], env=env, check=True)


if __name__ == "__main__":
    main()
