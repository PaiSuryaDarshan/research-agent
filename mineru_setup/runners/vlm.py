"""OpenAI-compatible page transcription, kept separate from CPU parser calls."""

import base64
import json
import os
import time

from runners.runtime import ROOT


def vlm(source, out, settings, evidence):
    import pymupdf
    from openai import APIConnectionError, OpenAI
    setup_start = time.perf_counter()
    evidence.update(page_results=[], load_seconds=0, convert_seconds=0,
                    max_output_tokens=settings.get("max_tokens", 8192),
                    remote_model_load_seconds=None, load_timing_scope="client setup and model discovery")
    base_url = os.environ.get("VLM_BASE_URL", settings.get("base_url", "http://localhost:1234/v1"))
    client = OpenAI(base_url=base_url, api_key=os.environ.get("OPENAI_API_KEY", "lm-studio"),
                    timeout=settings["page_timeout"], max_retries=0)
    model = os.environ.get("VLM_MODEL", settings.get("model"))
    try:
        listing = client.models.list()
        if not model:
            if not listing.data:
                raise RuntimeError("Load a vision model on the OpenAI-compatible server")
            model = listing.data[0].id
        evidence.update(model=model, base_url=base_url, quantisation=settings.get("quantisation", "unknown"),
                        server_info=listing.model_dump(), device_actually_used="server-managed; not exposed")
        prompt = (ROOT / "prompts/qwen_page.md").read_text(encoding="utf-8")
        evidence["load_seconds"] = time.perf_counter() - setup_start
        pages = []
        conversion_start = time.perf_counter()
        with pymupdf.open(source) as doc:
            for index, page in enumerate(doc):
                page_start = time.perf_counter()
                entry = {"page": index + 1, "status": "error", "output_tokens": None,
                         "finish_reason": None, "seconds": 0}
                evidence["page_results"].append(entry)
                try:
                    png = page.get_pixmap(dpi=150).tobytes("png")
                    (out / "images" / f"page{index+1}.png").write_bytes(png)
                    response = client.chat.completions.create(
                        model=model, temperature=0, max_tokens=evidence["max_output_tokens"],
                        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                        messages=[{"role": "user", "content": [{"type": "text", "text": prompt},
                                  {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}]}])
                    choice = response.choices[0]
                    content = choice.message.content or ""
                    entry["finish_reason"] = choice.finish_reason
                    usage = getattr(response, "usage", None)
                    entry["output_tokens"] = getattr(usage, "completion_tokens", None)
                    if not content.strip():
                        raise RuntimeError("Server returned an empty page response")
                    pages.append(content)
                    entry["status"] = "truncated" if choice.finish_reason == "length" else "ok"
                    evidence["response_model"] = response.model
                except Exception as exc:
                    entry["error"] = (f"Cannot reach OpenAI-compatible server at {base_url}; start the server first"
                                      if isinstance(exc, APIConnectionError) else f"{type(exc).__name__}: {exc}")
                finally:
                    entry["seconds"] = time.perf_counter() - page_start
                    evidence["convert_seconds"] = time.perf_counter() - conversion_start
                    evidence["truncated_pages"] = sum(p["status"] == "truncated" for p in evidence["page_results"])
                    evidence["document_status"] = ("error" if any(p["status"] == "error" for p in evidence["page_results"])
                                                   else "truncated" if evidence["truncated_pages"] else "ok")
                    (out / "output.md").write_text("\n\n".join(pages), encoding="utf-8")
                    (out / "evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
                    (out / "progress.json").write_text(json.dumps({"pages": index + 1}))
        return "\n\n".join(pages)
    except APIConnectionError as exc:
        evidence["load_seconds"] = time.perf_counter() - setup_start
        evidence["document_status"] = "error"
        raise RuntimeError(f"Cannot reach OpenAI-compatible server at {base_url}; start the server first") from exc

    except Exception:
        if not evidence["load_seconds"]:
            evidence["load_seconds"] = time.perf_counter() - setup_start
        evidence["document_status"] = "error"
        raise
