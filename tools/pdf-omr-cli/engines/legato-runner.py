"""Pinned local runner for the LEGATO 2 PDF OMR adapter."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path


UNIT_LENGTH_PATTERN = re.compile(r"^[1-9]\d*/[1-9]\d*$")
METER_PATTERN = re.compile(r"^(?:C\|?|[1-9]\d*/[1-9]\d*)$")
KEY_PATTERN = re.compile(r"^[A-G](?:#|b)?(?:maj|min|m|mix|dor|phr|lyd|loc)?$")
DEFAULT_PDF_DPI = 200


def build_page_context_prefix(abc: str) -> str | None:
    fields = {}
    for name in ("L", "M", "K"):
        values = [
            line[2:].strip()
            for line in abc.splitlines()
            if line.startswith(f"{name}:")
        ]
        if len(values) != 1 or not values[0]:
            return None
        fields[name] = values[0]
    if not UNIT_LENGTH_PATTERN.fullmatch(fields["L"]):
        return None
    if not METER_PATTERN.fullmatch(fields["M"]):
        return None
    if not KEY_PATTERN.fullmatch(fields["K"]):
        return None
    return f'X:1\nL:{fields["L"]}\nM:{fields["M"]}\nK:{fields["K"]}\n'


def normalize_score_directive(abc: str) -> str:
    """Move a trailing %%score directive into the ABC header so abc2xml keeps grand-staff parts grouped."""
    lines = abc.splitlines()
    score_index = next(
        (index for index, line in enumerate(lines) if line.startswith("%%score ")),
        None,
    )
    key_index = next(
        (index for index, line in enumerate(lines) if line.startswith("K:")),
        None,
    )
    if score_index is None or key_index is None or score_index < key_index:
        return abc
    score_line = lines.pop(score_index)
    insert_at = next(
        (index + 1 for index, line in enumerate(lines) if line.startswith("X:")),
        0,
    )
    lines.insert(insert_at, score_line)
    return "\n".join(lines) + ("\n" if abc.endswith("\n") else "")


def inspect_pdf(input_path: Path) -> None:
    import fitz

    with fitz.open(input_path) as document:
        print(json.dumps({"pageCount": len(document)}))


def render_pdf_pages(input_path: Path, dpi: int = DEFAULT_PDF_DPI):
    import fitz
    from PIL import Image

    with fitz.open(input_path) as document:
        if not document:
            raise ValueError("PDF has no pages")
        for page in document:
            pixmap = page.get_pixmap(dpi=dpi, alpha=False)
            image = Image.frombytes(
                "RGB", [pixmap.width, pixmap.height], pixmap.samples
            )
            del pixmap
            yield image


def load_runtime(args: argparse.Namespace):
    import torch
    from transformers import GenerationConfig

    sys.path.insert(0, str(args.repository))
    from legato.pipeline import Legato2
    from utils.merge_abc import merge_abc

    # Official Legato 2 runs on CPU on Apple Silicon: PyTorch 2.6 MPS crashes in GQA and eager MPS is ~8x slower.
    device = "cuda" if torch.cuda.is_available() else "cpu"
    omr = Legato2.from_pretrained(
        str(args.model),
        device=device,
        fp16=(device == "cuda"),
        beam_size=args.num_beams,
        repetition_penalty=args.repetition_penalty,
        max_length=args.max_length,
    )
    generation = GenerationConfig(
        max_length=args.max_length,
        num_beams=args.num_beams,
        repetition_penalty=args.repetition_penalty,
    )
    return {
        "torch": torch,
        "omr": omr,
        "merge_abc": merge_abc,
        "device": device,
        "generation": generation,
        "dtype": str(next(omr.model.parameters()).dtype).removeprefix("torch."),
    }


def recognize(args: argparse.Namespace, runtime=None) -> None:
    from PIL import Image

    runtime = runtime or load_runtime(args)
    torch = runtime["torch"]
    omr = runtime["omr"]
    merge_abc = runtime["merge_abc"]
    device = runtime["device"]
    generation = runtime["generation"]
    dtype = runtime["dtype"]

    eos_token_ids = generation.eos_token_id
    if eos_token_ids is None:
        eos_token_ids = omr.model.generation_config.eos_token_id
    if isinstance(eos_token_ids, int):
        eos_token_ids = [eos_token_ids]
    eos_token_ids = set(eos_token_ids or [])

    args.page_output_directory.mkdir(parents=True, exist_ok=True)
    page_context = None
    import fitz

    with fitz.open(args.input) as document:
        total_pages = len(document)

    telemetry_pages = []
    for page_number, page in enumerate(render_pdf_pages(args.input), start=1):
        with tempfile.TemporaryDirectory() as temp_dir:
            page_png = Path(temp_dir) / f"page-{page_number:03d}.png"
            seg_dir = Path(temp_dir) / "segments"
            page.save(page_png, format="PNG", compress_level=1)
            page.close()
            segment_paths = omr.segment(str(page_png), str(seg_dir))
            if not segment_paths:
                raise RuntimeError("LEGATO 2 segmenter detected no systems on page")

            predicted_systems: list[str] = []
            page_token_count = 0
            hit_max_length = False
            last_ended_eos = False

            for system_index, segment_path in enumerate(segment_paths):
                if system_index == 0 and page_context is not None:
                    prefix = page_context
                else:
                    prefix = "".join(predicted_systems)

                with Image.open(segment_path) as segment_image:
                    inputs = omr.processor(
                        images=[segment_image],
                        prefixes=[prefix],
                        return_tensors="pt",
                        padding=True,
                        truncation=True,
                    )
                inputs.pop("token_type_ids", None)
                inputs = {key: value.to(device) for key, value in inputs.items()}

                with torch.no_grad():
                    output = omr.model.generate(
                        **inputs,
                        generation_config=generation,
                        use_model_defaults=False,
                    )

                prompt_length = int(inputs["input_ids"].shape[-1])
                output_length = int(output.shape[-1])
                generated_tokens = output[0][prompt_length:]
                generated_count = max(1, int(generated_tokens.shape[-1]))
                page_token_count += generated_count
                if output_length >= args.max_length:
                    hit_max_length = True
                last_ended_eos = (
                    output_length > 0 and int(output[0, -1].item()) in eos_token_ids
                )

                decoded_system = omr.processor.tokenizer.decode(
                    generated_tokens, skip_special_tokens=True
                )
                if system_index == 0 and page_context is not None:
                    decoded_system = page_context + decoded_system.lstrip("\r\n")
                predicted_systems.append(decoded_system)
                del inputs, output

        try:
            merged_abc = merge_abc(predicted_systems)
        except Exception:
            merged_abc = "".join(predicted_systems)
        abc = normalize_score_directive(merged_abc)

        if hit_max_length:
            termination = "max-length"
        elif last_ended_eos:
            termination = "eos"
        else:
            termination = "other"

        telemetry_pages.append(
            {
                "pageNumber": page_number,
                "outputTokenCount": max(1, page_token_count),
                "maxLength": args.max_length,
                "termination": termination,
                "device": device,
                "dtype": dtype,
                **(
                    {
                        "contextPrefixSha256": hashlib.sha256(
                            page_context.encode("utf-8")
                        ).hexdigest()
                    }
                    if page_context is not None
                    else {}
                ),
            }
        )
        prefix_name = f"page-{page_number:03d}"
        (args.page_output_directory / f"{prefix_name}.abc").write_text(
            abc, encoding="utf-8"
        )
        converter = args.repository / "utils" / "abc2xml.py"
        conversion = subprocess.run(
            [sys.executable, str(converter), "-"],
            input=abc.encode("utf-8"),
            capture_output=True,
            cwd=args.repository,
            timeout=30,
            check=False,
        )
        if conversion.returncode != 0 or not conversion.stdout:
            raise RuntimeError("ABC to MusicXML conversion failed")
        (args.page_output_directory / f"{prefix_name}.musicxml").write_bytes(
            conversion.stdout
        )
        page_context = (
            build_page_context_prefix(abc)
            if args.page_context_mode == "previous-page-abc"
            else None
        )
        print(
            json.dumps(
                {"type": "progress", "completed": page_number, "total": total_pages},
                separators=(",", ":"),
            ),
            file=sys.stderr,
            flush=True,
        )
    args.telemetry_output.write_text(
        json.dumps(
            {"schemaVersion": "1.0.0", "pages": telemetry_pages},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )


def run_worker(args: argparse.Namespace) -> None:
    started = time.monotonic()
    runtime = load_runtime(args)
    print(
        json.dumps(
            {"type": "ready", "modelLoadMs": (time.monotonic() - started) * 1000},
            separators=(",", ":"),
        ),
        flush=True,
    )
    for line in sys.stdin:
        request = {}
        failed = False
        try:
            request = json.loads(line)
            if request.get("type") == "shutdown":
                return
            if request.get("type") != "recognize" or not isinstance(
                request.get("id"), int
            ):
                raise ValueError("invalid-request")
            request_args = argparse.Namespace(
                **vars(args),
                input=Path(request["inputPath"]),
                page_output_directory=Path(request["pageOutputDirectory"]),
                telemetry_output=Path(request["telemetryOutputPath"]),
            )
            recognize(request_args, runtime)
            response = {"type": "result", "id": request["id"], "ok": True}
        except Exception:
            failed = True
            response = {
                "type": "result",
                "id": request.get("id", -1) if isinstance(request, dict) else -1,
                "ok": False,
                "reason": "inference-failed",
            }
        print(json.dumps(response, separators=(",", ":")), flush=True)
        if failed:
            return


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser()
    commands = root.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--input", type=Path, required=True)
    run = commands.add_parser("recognize")
    run.add_argument("--input", type=Path, required=True)
    run.add_argument("--repository", type=Path, required=True)
    run.add_argument("--model", type=Path, required=True)
    run.add_argument("--page-output-directory", type=Path, required=True)
    run.add_argument("--telemetry-output", type=Path, required=True)
    run.add_argument("--max-length", type=int, required=True)
    run.add_argument("--num-beams", type=int, required=True)
    run.add_argument("--repetition-penalty", type=float, required=True)
    run.add_argument(
        "--page-context-mode",
        choices=("none", "previous-page-abc"),
        default="none",
    )
    worker = commands.add_parser("worker")
    worker.add_argument("--repository", type=Path, required=True)
    worker.add_argument("--model", type=Path, required=True)
    worker.add_argument("--max-length", type=int, required=True)
    worker.add_argument("--num-beams", type=int, required=True)
    worker.add_argument("--repetition-penalty", type=float, required=True)
    worker.add_argument(
        "--page-context-mode",
        choices=("none", "previous-page-abc"),
        default="none",
    )
    return root


def main() -> None:
    args = parser().parse_args()
    if args.command == "inspect":
        inspect_pdf(args.input)
    elif args.command == "recognize":
        recognize(args)
    else:
        run_worker(args)


if __name__ == "__main__":
    main()
