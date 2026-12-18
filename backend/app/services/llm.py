"""Provider adapter for the advice LLM (default: OpenAI structured outputs)."""

import logging
from typing import Any, Protocol

import httpx2

from app.services.advice_prompt import model_draft_json_schema

logger = logging.getLogger(__name__)

DEFAULT_OPENAI_ENDPOINT = "https://api.openai.com/v1/chat/completions"


class LLMError(Exception):
    """Raised for any model failure. Details are never surfaced to clients."""


class AdviceModel(Protocol):
    model_name: str

    async def generate(self, system_prompt: str, user_prompt: str) -> str: ...


class UnavailableAdviceModel:
    """Fail-closed adapter used when no LLM credentials are configured."""

    model_name = "unavailable"

    async def generate(self, system_prompt: str, user_prompt: str) -> str:
        raise LLMError("advice_model_unavailable")


class OpenAIAdviceModel:
    """Structured-output chat completions adapter with a hard timeout."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_seconds: float = 20.0,
        endpoint: str = DEFAULT_OPENAI_ENDPOINT,
    ) -> None:
        self._api_key = api_key
        self.model_name = model or "openai"
        self._timeout_seconds = timeout_seconds
        self._endpoint = endpoint

    async def generate(self, system_prompt: str, user_prompt: str) -> str:
        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "advice_draft",
                    "strict": True,
                    "schema": model_draft_json_schema(),
                },
            },
        }
        try:
            async with httpx2.AsyncClient(timeout=self._timeout_seconds) as client:
                response = await client.post(
                    self._endpoint,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                )
                response.raise_for_status()
                payload = response.json()
            content = payload["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise LLMError("empty_model_response")
            return content
        except LLMError:
            raise
        except Exception as exc:
            # Never log prompts, payloads, or provider response bodies.
            logger.warning(
                "Advice model request failed",
                extra={"error_type": type(exc).__name__},
            )
            raise LLMError("advice_model_failed") from None
