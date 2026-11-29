"""Retime brief 0011's 189 English sentences on CUDA with opus-mt-en-ar.

Same model and greedy decoding as the CPU evaluation. Prints load time,
per-sentence latency, and throughput. Does not write the translation cache.
"""

from __future__ import annotations

import re
import statistics
import time
from pathlib import Path

import torch
from transformers import MarianMTModel, MarianTokenizer

SOURCE = Path(r"c:\Users\hanas\EDRAK\artifacts\reports\brief-0011-translations.md")
MODEL = "Helsinki-NLP/opus-mt-en-ar"


def sentences(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    blocks = re.split(r"\n## \d+\n", text)[1:]
    found: list[str] = []
    for block in blocks:
        match = re.search(r"English\n\n(.*?)\n\nArabic\n", block, re.S)
        if match:
            found.append(match.group(1).strip())
    return found


def main() -> None:
    if not torch.cuda.is_available():
        raise SystemExit(f"CUDA is not available in {torch.__version__}")
    rows = sentences(SOURCE)
    print(f"sentences {len(rows)}")
    print(f"torch {torch.__version__}")
    print(f"gpu {torch.cuda.get_device_name(0)}")

    started = time.perf_counter()
    tokenizer = MarianTokenizer.from_pretrained(MODEL)
    model = MarianMTModel.from_pretrained(MODEL).to("cuda")
    model.eval()
    torch.cuda.synchronize()
    load_s = time.perf_counter() - started
    print(f"load_s {load_s:.3f}")

    def one(text: str) -> str:
        batch = tokenizer([text], return_tensors="pt", truncation=True, padding=True, max_length=256)
        batch = {key: value.to(model.device) for key, value in batch.items()}
        with torch.inference_mode():
            output = model.generate(**batch, num_beams=1, max_length=256)
        return tokenizer.batch_decode(output, skip_special_tokens=True)[0].strip()

    one(rows[0])
    torch.cuda.synchronize()

    latencies: list[float] = []
    begun = time.perf_counter()
    for text in rows:
        tick = time.perf_counter()
        one(text)
        torch.cuda.synchronize()
        latencies.append(time.perf_counter() - tick)
    elapsed = time.perf_counter() - begun
    ordered = sorted(latencies)
    print(f"generate_s {elapsed:.3f}")
    print(f"per_sentence_mean_ms {statistics.mean(latencies) * 1000:.1f}")
    print(f"per_sentence_median_ms {statistics.median(latencies) * 1000:.1f}")
    print(f"per_sentence_p95_ms {ordered[int(len(ordered) * 0.95) - 1] * 1000:.1f}")
    print(f"sentences_per_s {len(rows) / elapsed:.2f}")
    print(f"full_pass_with_load_s {load_s + elapsed:.3f}")


if __name__ == "__main__":
    main()
