"""One schema-constrained model call that turns packed source text into a ProfileExtraction."""

from __future__ import annotations

import json
import logging
import os
from typing import Callable, Optional, TypeVar

from pydantic import BaseModel, ValidationError

from edrak.company_profile.models import ProfileExtraction
from edrak.company_profile.prompts import CONTEXT_INTRO, REPAIR_PROMPT_NAME, SYSTEM_PROMPT_NAME
from edrak.core.prompts import get_prompt
from edrak.core.llm import (
    DEFAULT_MAX_TOKENS,
    get_chat_model,
    message_text,
    schema_instruction,
)

logger = logging.getLogger(__name__)

# Takes chat messages, returns the model's reply text. Tests pass their own.
LLMCall = Callable[[list[dict[str, str]]], str]

SchemaT = TypeVar("SchemaT", bound=BaseModel)

_ERROR_CHARS = 1500
_REPLY_CHARS = 500


class ProfileImportError(Exception):
    """Base for failures while turning source text into a draft."""


class ProfileLLMError(ProfileImportError):
    """The model could not be reached or refused the call (no key, network, quota)."""


class ProfileExtractionError(ProfileImportError):
    """The model answered twice and neither reply validated against the profile schema."""

    def __init__(self, message: str, *, attempts: int, last_error: str, last_reply: str) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.last_error = last_error
        self.last_reply = last_reply


def schema_caller(schema: type[BaseModel]) -> LLMCall:
    """A model call that asks the shared model for JSON matching `schema`."""

    def call(messages: list[dict[str, str]]) -> str:
        reply = get_chat_model(temperature=0).bind(
            response_format={
                "type": "json_object",
                "schema": schema.model_json_schema(),
            },
            max_tokens=DEFAULT_MAX_TOKENS,
        ).invoke(messages)
        return message_text(reply)

    return call


def call_model(messages: list[dict[str, str]]) -> str:
    """Send profile-import messages to the shared NVIDIA model."""
    reply = get_chat_model(agent="orchestrator", temperature=0).invoke(
        messages, max_tokens=DEFAULT_MAX_TOKENS
    )
    return message_text(reply)


def _parse(reply: str, schema: type[SchemaT] = ProfileExtraction) -> SchemaT:  # type: ignore[assignment]
    text = reply.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    return schema.model_validate_json(text)


def _ask(llm: LLMCall, messages: list[dict[str, str]]) -> str:
    try:
        return llm(messages)
    except ProfileImportError:
        raise
    except Exception as exc:  # the transport has many failure types; callers need one
        logger.exception("Profile model call failed")
        raise ProfileLLMError(f"The model call failed: {exc}") from exc


def ask_structured(schema: type[SchemaT], messages: list[dict[str, str]], call: LLMCall, *, what: str) -> SchemaT:
    """Send `messages`, validate the reply as `schema`, and repair once if it does not validate.

    The repair turn shows the model its own reply and the validation error. If the second reply
    fails too, raises ProfileExtractionError; `what` names the schema in its message.
    """
    messages = list(messages)
    reply = _ask(call, messages)
    try:
        return _parse(reply, schema)
    except ValidationError as first:
        error = str(first)[:_ERROR_CHARS]
        logger.warning("The %s reply did not validate; retrying once: %s", what, error[:200])

    messages += [
        {"role": "assistant", "content": reply},
        {"role": "user", "content": get_prompt(REPAIR_PROMPT_NAME, error=error).text},
    ]
    reply = _ask(call, messages)
    try:
        return _parse(reply, schema)
    except ValidationError as second:
        raise ProfileExtractionError(
            f"The model's reply did not match the {what} schema after one repair attempt.",
            attempts=2,
            last_error=str(second)[:_ERROR_CHARS],
            last_reply=reply[:_REPLY_CHARS],
        ) from second


def extract_profile(context: str, llm: Optional[LLMCall] = None) -> ProfileExtraction:
    """Ask the model for the profile in `context`, validate it, and repair once if it does not validate.

    The repair turn shows the model its own reply and the validation error. If the second reply
    fails too, raises ProfileExtractionError.
    """
    messages: list[dict[str, str]] = [
        {"role": "system", "content": get_prompt(SYSTEM_PROMPT_NAME).text},
        {"role": "user", "content": CONTEXT_INTRO + context},
        schema_instruction(ProfileExtraction),
    ]
    return ask_structured(ProfileExtraction, messages, llm or call_model, what="profile")
