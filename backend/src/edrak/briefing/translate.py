"""Local Helsinki OPUS-MT for tagging an Arabic decision reason.

The stored reason stays Arabic. Helsinki-NLP/opus-mt-ar-en supplies the English
wording used to tag it. The model downloads on first use. It runs on CUDA when
this PyTorch build has it, and on the CPU otherwise.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any

os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_MODEL = "Helsinki-NLP/opus-mt-ar-en"
_LOADED: tuple[Any, Any] | None = None
_DEVICE_NOTED = False


def _device() -> str:
    import torch

    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def _note_device(device: str) -> None:
    global _DEVICE_NOTED
    if _DEVICE_NOTED:
        return
    _DEVICE_NOTED = True
    where = "GPU (CUDA)" if device == "cuda" else "CPU"
    logger.warning(
        "\n======== OPUS-MT TRANSLATE DEVICE ========\n"
        "Model: %s\n"
        "Running on: %s\n"
        "==========================================",
        _MODEL,
        where,
    )


def _pair() -> tuple[Any, Any]:
    global _LOADED
    if _LOADED is not None:
        return _LOADED
    from transformers import MarianMTModel, MarianTokenizer

    tokenizer = MarianTokenizer.from_pretrained(_MODEL)
    device = _device()
    model = MarianMTModel.from_pretrained(_MODEL).to(device)
    model.eval()
    _LOADED = (tokenizer, model)
    _note_device(device)
    return tokenizer, model


def translate_ar_to_en(text: str) -> str:
    """The English wording used to tag an Arabic reason. The stored reason stays Arabic."""
    with _LOCK:
        import torch

        tokenizer, model = _pair()
        batch = tokenizer([text], return_tensors="pt", padding=True, truncation=True).to(model.device)
        with torch.inference_mode():
            generated = model.generate(**batch, num_beams=1, max_length=256)
        return tokenizer.decode(generated[0], skip_special_tokens=True).strip()
