"""Webhook for Langfuse's "Run experiment" button on the golden dataset.

Langfuse (Datasets > edrak-golden-evaluation > Run experiment > Remote experiment) POSTs::

    {"projectId": "...", "datasetId": "...", "datasetName": "edrak-golden-evaluation",
     "payload": {"run_id": "latest", "reuse_report": false, "resume_from": null}}

The endpoint checks the ``x-langfuse-signature`` HMAC with ``EDRAK_LANGFUSE_WEBHOOK_SECRET``,
answers 202 straight away and runs the pipeline in the background (sync the golden dataset,
evaluate the run, publish the scores). The judge takes minutes, and Langfuse expects a fast reply.

This route has no user session: Langfuse cannot log in. The signature is what protects it, so
unsigned calls are refused unless ``EDRAK_LANGFUSE_WEBHOOK_ALLOW_UNSIGNED=true`` (local testing only).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from edrak.evaluation import golden_langfuse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/evaluation/langfuse", tags=["evaluation"])

MAX_SIGNATURE_AGE_S = 300
_ALLOWED_PAYLOAD_KEYS = {"run_id", "reuse_report", "resume_from"}
_last: dict[str, Any] = {"state": "idle"}


def verify_signature(raw_body: bytes, header: Optional[str], secret: str, now: Optional[float] = None) -> bool:
    """Check Langfuse's ``x-langfuse-signature: t=<unix>,v1=<hex HMAC-SHA256 of "t.body">``."""
    if not header:
        return False
    try:
        parts = dict(p.strip().split("=", 1) for p in header.split(","))
    except ValueError:
        return False
    ts, sig = parts.get("t"), parts.get("v1")
    if not ts or not sig:
        return False
    try:
        age = abs((now or time.time()) - int(ts))
    except ValueError:
        return False
    if age > MAX_SIGNATURE_AGE_S:
        return False
    message = ts.encode() + b"." + raw_body
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig.lower())


def parse_options(body: dict[str, Any]) -> dict[str, Any]:
    payload = body.get("payload")
    if isinstance(payload, str):
        payload = json.loads(payload) if payload.strip() else {}
    payload = payload or {}
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    unknown = set(payload) - _ALLOWED_PAYLOAD_KEYS
    if unknown:
        raise ValueError(f"Unknown payload keys: {sorted(unknown)}; allowed: {sorted(_ALLOWED_PAYLOAD_KEYS)}")
    return {
        "run_id": payload.get("run_id") or "latest",
        "reuse_report": bool(payload.get("reuse_report", False)),
        "resume_from": payload.get("resume_from") or None,
    }


def _run(options: dict[str, Any]) -> None:
    _last.update(state="running", started=time.time(), options=options, result=None, error=None)
    try:
        result = golden_langfuse.run_pipeline(trigger="langfuse_ui", **options)
        _last.update(state="completed", result=result)
    except Exception as exc:  # reported through /status and the log
        logger.exception("Golden evaluation triggered from Langfuse failed")
        _last.update(state="failed", error=str(exc))
    finally:
        _last["finished"] = time.time()


@router.post("/trigger", status_code=202)
async def trigger(request: Request) -> JSONResponse:
    raw = await request.body()
    secret = golden_langfuse.webhook_secret()
    if secret:
        if not verify_signature(raw, request.headers.get("x-langfuse-signature"), secret):
            raise HTTPException(status_code=401, detail="Invalid or missing x-langfuse-signature")
    elif os.getenv("EDRAK_LANGFUSE_WEBHOOK_ALLOW_UNSIGNED", "").lower() != "true":
        raise HTTPException(status_code=503, detail="EDRAK_LANGFUSE_WEBHOOK_SECRET is not set")

    from edrak.core.observability import is_observability_enabled

    if not is_observability_enabled():
        raise HTTPException(status_code=503, detail="Langfuse is inactive")

    try:
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError("body must be a JSON object")
        name = body.get("datasetName")
        if name and name != golden_langfuse.DATASET_NAME:
            raise ValueError(f"This endpoint only runs dataset {golden_langfuse.DATASET_NAME!r}, not {name!r}")
        options = parse_options(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if golden_langfuse.is_running():
        raise HTTPException(status_code=409, detail="A golden evaluation is already running")
    threading.Thread(target=_run, args=(options,), name="golden-eval", daemon=True).start()
    return JSONResponse(status_code=202, content={"accepted": True, "options": options})


@router.get("/status")
async def status() -> dict[str, Any]:
    """State of the last triggered evaluation (for checking from a browser or curl)."""
    return dict(_last, running=golden_langfuse.is_running())
