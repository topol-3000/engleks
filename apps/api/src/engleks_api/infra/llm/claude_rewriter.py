import json
import time
from decimal import Decimal

import structlog
from anthropic import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncAnthropic,
    DefaultAsyncHttpxClient,
)
from anthropic.types import Message
from jinja2 import Environment, PackageLoader, StrictUndefined
from pydantic import ValidationError

from engleks_api.domain.text_processing import (
    Language,
    RewriteFailed,
    RewriteOutcome,
    Usage,
)
from engleks_api.infra.llm.schema import LLMRewrite

log = structlog.stdlib.get_logger()

PROMPT_VERSION = "process_text.v6"

# The prices belong to the model: change them together.
_MODEL = "claude-haiku-5-5"
_USD_PER_TOKEN_IN = Decimal("0.10") / 1_000_000
_USD_PER_TOKEN_OUT = Decimal("0.50") / 1_000_000
_EFFORT = "high"
_MAX_TOKENS = 16_000  # Thinking counts towards it too.
# Two attempts at the default timeout still fit in the bot's BOT_PROCESS_TIMEOUT_S.
_MAX_RETRIES = 1

_prompts = Environment(
    loader=PackageLoader("engleks_api.infra.llm", "prompts"),
    undefined=StrictUndefined,
    autoescape=False,
)


class ClaudeRewriter:
    """TextRewriter that calls Claude through the official SDK."""

    def __init__(
        self,
        api_key: str,
        timeout_s: float,
        *,
        http_client: DefaultAsyncHttpxClient | None = None,
    ) -> None:
        self._client = AsyncAnthropic(
            api_key=api_key,
            timeout=timeout_s,
            max_retries=_MAX_RETRIES,
            http_client=http_client,
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def rewrite(self, text: str) -> RewriteOutcome:
        message, usage = await self._call(text)
        if message.stop_reason != "end_turn":
            raise RewriteFailed(str(message.stop_reason), usage=usage)
        # A thinking block can come before the text.
        texts = [block.text for block in message.content if block.type == "text"]
        try:
            parsed = LLMRewrite.model_validate_json(texts[-1] if texts else "")
        except ValidationError:
            raise RewriteFailed("invalid_output", usage=usage) from None
        return RewriteOutcome(
            source_language=Language(parsed.source_language),
            output_text=parsed.output_text,
            explanations=parsed.explanations,
            usage=usage,
            llm_response=parsed.model_dump(mode="json"),
        )

    async def _call(self, text: str) -> tuple[Message, Usage]:
        system = _prompts.get_template(f"{PROMPT_VERSION}.j2").render()
        started = time.monotonic()
        try:
            # Not messages.parse(): it raises on invalid output before we can read `usage`,
            # and a billed call must count towards the user's budget.
            message = await self._client.messages.create(
                model=_MODEL,
                max_tokens=_MAX_TOKENS,
                system=system,
                # The user's text is only ever the user message, in the <text> tags the prompt
                # expects, so it stays data. It is sent verbatim, never escaped.
                messages=[{"role": "user", "content": f"<text>{text}</text>"}],
                output_config={
                    "effort": _EFFORT,
                    "format": {"type": "json_schema", "schema": LLMRewrite.model_json_schema()},
                },
            )
        except APITimeoutError:  # a subclass of APIConnectionError
            raise RewriteFailed("timeout") from None
        except APIConnectionError:
            raise RewriteFailed("connection_error") from None
        except APIStatusError as exc:
            raise RewriteFailed(f"http_{exc.status_code}") from None
        except json.JSONDecodeError:
            raise RewriteFailed("malformed_response") from None
        duration_ms = round((time.monotonic() - started) * 1000)
        if not _is_complete(message):
            raise RewriteFailed("malformed_response")

        tokens_in, tokens_out = message.usage.input_tokens, message.usage.output_tokens
        cost = tokens_in * _USD_PER_TOKEN_IN + tokens_out * _USD_PER_TOKEN_OUT
        usage = Usage(
            model=message.model,
            prompt_version=PROMPT_VERSION,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost=cost,
        )
        log.info(
            "llm_call",
            model=usage.model,
            prompt_version=PROMPT_VERSION,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost=float(cost),
            duration_ms=duration_ms,
        )
        return message, usage


def _is_complete(message: Message) -> bool:
    # The SDK does not validate a 200: a non-JSON body comes back as a str, and missing
    # fields as None.
    return (
        isinstance(message, Message)
        and message.content is not None
        and message.usage is not None
        and message.usage.input_tokens is not None
        and message.usage.output_tokens is not None
    )
