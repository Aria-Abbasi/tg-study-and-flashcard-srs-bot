"""Async client for OpenAI-compatible chat completion endpoints.

The client talks JSON over httpx, retries transient failures with exponential
backoff and jitter (three attempts by default), strips Markdown code fences,
and validates the decoded object with pydantic before returning it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

ModelT = TypeVar("ModelT", bound=BaseModel)

FENCE = chr(96) * 3
CODE_FENCE = re.compile(rf"^\s*{FENCE}(?:json)?\s*|\s*{FENCE}\s*$", re.IGNORECASE)


class LLMError(RuntimeError):
    """Raised when a completion cannot be produced."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        attempts: int = 0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.attempts = attempts


class LLMResponseError(LLMError):
    """Raised when the provider answers with malformed or invalid JSON."""


def strip_code_fences(content: str) -> str:
    stripped = content.strip()
    if not stripped.startswith(FENCE):
        return stripped
    fenced = CODE_FENCE.sub("", stripped)
    return fenced.strip()


def parse_json_object(content: str) -> dict[str, Any]:
    text = strip_code_fences(content)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise LLMResponseError("model response did not contain a JSON object")
    try:
        decoded = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMResponseError(f"model response was not valid JSON: {exc}") from exc
    if not isinstance(decoded, dict):
        raise LLMResponseError("model response must be a JSON object")
    return decoded


class AsyncLLMClient:
    """Thin, retrying JSON client with an injectable HTTP transport."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        timeout: float = 60.0,
        max_retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._max_attempts = max(1, max_retries)
        self._sleep = sleep or asyncio.sleep
        self._rng = rng or random.Random()
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            transport=transport,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    async def chat_json(
        self,
        system: str,
        user: str,
        schema_hint: str = "",
        *,
        validator: type[ModelT] | None = None,
    ) -> dict[str, Any]:
        instruction = (
            system
            if not schema_hint
            else f"{system}\n\nReply with JSON matching: {schema_hint}"
        )
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        content = await self._complete(payload)
        decoded = parse_json_object(content)
        if validator is not None:
            try:
                return validator.model_validate(decoded).model_dump()
            except ValidationError as exc:
                raise LLMResponseError(f"model response failed schema validation: {exc}") from exc
        return decoded

    async def chat_text(self, system: str, user: str) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
        }
        return await self._complete(payload)

    async def _complete(self, payload: dict[str, Any]) -> str:
        last_error: LLMError | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = await self._client.post(self.endpoint, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = LLMError(f"provider request failed: {exc}", attempts=attempt)
            else:
                if response.status_code in {429, 500, 502, 503, 504}:
                    last_error = LLMError(
                        f"provider returned HTTP {response.status_code}",
                        status_code=response.status_code,
                        attempts=attempt,
                    )
                elif response.status_code >= 400:
                    raise LLMError(
                        f"provider rejected the request with HTTP {response.status_code}: "
                        f"{response.text[:200]}",
                        status_code=response.status_code,
                        attempts=attempt,
                    )
                else:
                    return self._extract_content(response)
            if attempt < self._max_attempts:
                delay = min(8.0, 0.5 * (2 ** (attempt - 1))) + self._rng.uniform(0.0, 0.25)
                logger.warning(
                    "llm_retry", extra={"attempt": attempt, "delay_seconds": round(delay, 3)}
                )
                await self._sleep(delay)
        if last_error is None:
            raise LLMError("provider request failed without a response")
        raise LLMError(
            f"provider request failed after {self._max_attempts} attempts: {last_error}",
            status_code=last_error.status_code,
            attempts=self._max_attempts,
        )

    @staticmethod
    def _extract_content(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError as exc:
            raise LLMResponseError("provider response was not JSON") from exc
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError("provider response had no message content") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMResponseError("provider returned empty message content")
        return content

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> AsyncLLMClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()
