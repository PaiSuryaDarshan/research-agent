"""Parser calls in their locked interpreter; imported only by the supervisor."""

import argparse
import base64
import json
import re
import shutil
import sys
import zipfile
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runners.timing import LoadTimer


def export_assets(text, source_dir, out):
    """Materialise data images and copy linked local images into the output folder."""
    def inline(match):
        suffix = match[1].replace("jpeg", "jpg")
        name = f"embedded_{len(list((out / 'images').iterdir()))}.{suffix}"
        (out / "images" / name).write_bytes(base64.b64decode(match[2]))
        return f"images/{name}"
    text = re.sub(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", inline, text)
    for asset in source_dir.rglob("*"):
        if asset.is_file() and asset.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".svg"):
            target = out / "images" / (str(len(list((out / 'images').iterdir()))) + "_" + asset.name)
            shutil.copyfile(asset, target)
            for old in (str(asset), asset.as_posix(), asset.relative_to(source_dir).as_posix()):
                text = text.replace(old, f"images/{target.name}")
    if "data:image" in text:
        raise RuntimeError("Unmaterialised inline image in parser output")
    return text


def run(runner, source, out, settings):
    actual_runner = runner
    gpu = settings.get("device") == "cuda"
    if gpu:
        runner = settings["base_runner"]
    resources = ExitStack()
    timer = LoadTimer()
    if gpu:
        from runners.gpu import CudaTimer
        timer = CudaTimer(out)
    evidence = {"providers": [], "device_actually_used": "unverified", "torch_devices": []}

    def save():
        (out / "evidence.json").write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")

    if gpu:
        import onnxruntime as ort
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA requested but unavailable")
        torch.cuda.reset_peak_memory_stats()
        ort.preload_dlls()
        evidence.update(cuda_runtime=torch.version.cuda, gpu_name=torch.cuda.get_device_name(0), warmup_seconds=0)
    if runner not in ("p0_pymupdf", "p0b_pymupdf4llm", "p4_qwen_vlm"):
        try:
            import onnxruntime as ort
        except ImportError:
            ort = None
        if ort:
            original = ort.InferenceSession.__init__
            def observed(self, *args, **kwargs):
                if gpu:
                    kwargs["providers"] = ["CUDAExecutionProvider", "CPUExecutionProvider"]
                    if len(args) >= 3:
                        args = (*args[:2], kwargs.pop("providers"), *args[3:])
                with timer.load():
                    original(self, *args, **kwargs)
                providers = self.get_providers()
                if gpu:
                    evidence.setdefault("onnx_sessions", []).append({"model": Path(str(args[0])).name if args else "unknown",
                        "providers": providers, "active_provider": providers[0] if providers else None})
                evidence["providers"] = sorted(set(evidence["providers"] + providers))
                save()
                if not gpu and providers != ["CPUExecutionProvider"]:
                    raise RuntimeError(f"Non-CPU ONNX session: {providers}")
            ort.InferenceSession.__init__ = observed
        try:
            import torch
        except ImportError:
            torch = None
        if torch:
            torch.set_default_device("cuda" if gpu else "cpu")
            original_call = torch.nn.Module._call_impl
            def observed_call(self, *args, **kwargs):
                devices = {str(p.device) for p in self.parameters()}
                devices.update(str(b.device) for b in self.buffers())
                evidence["torch_devices"] = sorted(set(evidence["torch_devices"]) | devices)
                if not gpu and any(d != "cpu" for d in devices):
                    save()
                    raise RuntimeError(f"Non-CPU torch model: {devices}")
                return original_call(self, *args, **kwargs)
            torch.nn.Module._call_impl = observed_call
    raw = out / "raw"
    raw.mkdir(exist_ok=True)
    try:
        if gpu:
            from runners.gpu import prepare_native
            prepare_native(actual_runner, out, settings, evidence, timer, resources)
        if runner == "p0_pymupdf":
            import pymupdf
            timer.ready()
            with pymupdf.open(source) as doc:
                text = "\n\n".join(page.get_text("text", sort=False) for page in doc)
            evidence["device_actually_used"] = "cpu"
        elif runner == "p0b_pymupdf4llm":
            import pymupdf4llm
            pymupdf4llm.use_layout(False)
            timer.ready()
            text = pymupdf4llm.to_markdown(str(source), show_progress=False,
                                         write_images=True, image_path=str(raw))
            evidence["device_actually_used"] = "cpu"
        elif runner == "p1_docling_cpu":
            from docling.datamodel.accelerator_options import AcceleratorOptions
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
            from docling.document_converter import DocumentConverter, PdfFormatOption
            from docling_core.types.doc import ImageRefMode
            options = PdfPipelineOptions()
            options.do_formula_enrichment = settings.get("do_formula_enrichment", True)
            options.accelerator_options = AcceleratorOptions(device="cuda" if gpu else "cpu")
            options.ocr_options = RapidOcrOptions()
            options.generate_picture_images = True
            evidence["do_formula_enrichment"] = options.do_formula_enrichment
            evidence["code_formula_model"] = options.code_formula_options.model_dump(mode="json")
            save()
            converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
            converter.initialize_pipeline(InputFormat.PDF)
            timer.ready()
            result = converter.convert(source)
            if result.status.value != "success":
                raise RuntimeError(f"Docling returned {result.status}")
            result.document.save_as_markdown(raw / "document.md", image_mode=ImageRefMode.REFERENCED)
            evidence["pipeline_device"] = str(options.accelerator_options.device)
            text = export_assets((raw / "document.md").read_text(encoding="utf-8"), raw, out)
        elif runner.startswith("p2_mineru"):
            from mineru.kit.commands.hardware import _detect_data
            from mineru.kit.main import main
            from mineru.model.runtime.hybrid import (
                AtomModelSingleton,
                HybridLocalModelContextSingleton,
            )
            from mineru.model.vlm.runtime import ModelSingleton
            for cls, method in [(AtomModelSingleton, "get_atom_model"),
                                (HybridLocalModelContextSingleton, "get_model"),
                                (ModelSingleton, "get_model")]:
                setattr(cls, method, timer.wrap(getattr(cls, method)))
            evidence["hardware_detection"] = _detect_data()
            if not gpu and evidence["hardware_detection"].get("device") != "cpu":
                raise RuntimeError("MinerU hardware selection is not CPU")
            save()
            sys.argv = ["mineru-kit", "parse", str(source), "-o", str(raw / "document.zip"),
                        "--tier", settings["mode"], "--format", "zip"]
            timer.ready()
            try:
                main()
            except SystemExit as exc:
                if exc.code not in (None, 0):
                    raise RuntimeError(f"MinerU CLI exit {exc.code}") from exc
            with zipfile.ZipFile(raw / "document.zip") as archive:
                for name in archive.namelist():
                    if not (raw / name).resolve().is_relative_to(raw.resolve()):
                        raise RuntimeError("Unsafe ZIP path")
                archive.extractall(raw)
            markdown = next(raw.rglob("markdown.md"))
            text = export_assets(markdown.read_text(encoding="utf-8"), raw, out)
        elif runner == "p3_marker_fast":
            import marker.scripts.convert_single as marker_cli
            marker_cli.create_model_dict = timer.wrap(marker_cli.create_model_dict)
            original_converter = marker_cli.ConfigParser.get_converter_cls
            def converter_class(self):
                return timer.wrap(original_converter(self))
            marker_cli.ConfigParser.get_converter_cls = converter_class
            convert_single_cli = marker_cli.convert_single_cli
            timer.ready()
            convert_single_cli([str(source), "--output_dir", str(raw), "--mode", settings["mode"],
                                "--extract_images", "True", "--output_format", "markdown"], standalone_mode=False)
            markdown = next(raw.rglob("*.md"))
            text = export_assets(markdown.read_text(encoding="utf-8"), markdown.parent, out)
        else:
            from runners.vlm import vlm
            text = vlm(source, out, settings, evidence)
        if runner in ("p1_docling_cpu", "p2_mineru_basic", "p2_mineru_standard", "p3_marker_fast"):
            if not gpu and not evidence["providers"] and not evidence["torch_devices"]:
                raise RuntimeError("No observed inference device evidence")
            evidence["device_actually_used"] = "cpu"
        if gpu:
            evidence["device_actually_used"] = "cuda-requested; supervisor verifies telemetry"
            evidence["torch_peak_alloc"] = torch.cuda.max_memory_allocated() / (1024 * 1024)
            evidence["torch_peak_alloc_scope"] = "PyTorch allocator only; MiB; excludes native servers and ONNX"
        if runner == "p0b_pymupdf4llm":
            text = export_assets(text, raw, out)
        if "data:image" in text:
            raise RuntimeError("Inline image data is forbidden in output.md")
        (out / "output.md").write_text(text, encoding="utf-8")
    finally:
        if gpu:
            timer.finish()
        resources.close()
        if runner != "p4_qwen_vlm":
            evidence.update(timer.result())
        save()




if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runner", required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--settings", required=True)
    args = parser.parse_args()
    try:
        run(args.runner, args.input, args.out, json.loads(args.settings))
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
