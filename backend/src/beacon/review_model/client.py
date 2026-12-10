"""Beacon's connection to the review model's endpoint.

The same shape as the chat's client (``ai/client.py``), on its own settings
(``BEACON_REVIEW_AI_*``): anything that speaks the OpenAI Chat Completions
API, for example a model running on the operator's own machine.

**Fail closed.** ``BEACON_REVIEW_AI_BASE_URL`` unset means
``ReviewModelUnavailable`` from every call, and nothing is sent anywhere. The
chat's endpoint is never used instead: a diff goes only where the operator
said diffs may go.

**No retries, no fallback.** ``max_retries=0``: a review that failed says so,
and the operator starts another when the model is back.

Two failure kinds, both ``ReviewModelError``:

* ``ReviewModelUnavailable``: not configured. Nothing the caller did is wrong.
* ``ReviewModelFailed``: the call was made and did not produce a usable
  answer (the endpoint is down, refused the request, or answered nonsense).

Their messages are safe to show the operator: a sentence of ours or the
endpoint's own error text, never the key.
"""

import httpx2
from openai import AsyncOpenAI

from beacon.ai import client as ai_client
from beacon.config import Settings

# One answer, not streamed: the endpoint is silent until the whole review is
# written, and a model on a home machine may need minutes for a large diff.
REQUEST_TIMEOUT_SECONDS = 900.0
NOT_CONFIGURED = "the review model is not configured (BEACON_REVIEW_AI_BASE_URL is not set)"
# What the endpoint reports when the answer stopped at ``max_tokens``.
FINISHED_AT_TOKEN_LIMIT = "length"

# Tests point this at the in-process fake server; None means real HTTP.
transport: httpx2.AsyncBaseTransport | None = None


class ReviewModelError(Exception):
    """A model review could not be made."""


class ReviewModelUnavailable(ReviewModelError):
    """The review model is not configured (BEACON_REVIEW_AI_BASE_URL unset)."""


class ReviewModelFailed(ReviewModelError):
    """The review model was called and did not produce a usable answer."""


class ReviewModelClient:
    """One per process (``shared()``).

    The SDK client is built on first use, so building a ``ReviewModelClient``
    with the review model off costs nothing and opens nothing.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: AsyncOpenAI | None = None

    @property
    def configured(self) -> bool:
        return self.settings.review_ai_enabled

    def sdk(self) -> AsyncOpenAI:
        if self.settings.review_ai_base_url is None:
            raise ReviewModelUnavailable(NOT_CONFIGURED)
        if self._client is None:
            key = self.settings.review_ai_api_key
            http_client = None
            if transport is not None:
                http_client = httpx2.AsyncClient(
                    transport=transport, timeout=REQUEST_TIMEOUT_SECONDS
                )
            self._client = AsyncOpenAI(
                base_url=self.settings.review_ai_base_url,
                # The SDK insists on a key; a local server without one ignores it.
                api_key=key.get_secret_value() if key is not None else "unused",
                timeout=REQUEST_TIMEOUT_SECONDS,
                max_retries=0,
                http_client=http_client,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def complete(self, *, messages: list[dict[str, str]], max_tokens: int) -> str:
        """One non-streamed completion by the review model; its text.

        Raises:
            ReviewModelUnavailable: the review model is not configured.
            ReviewModelFailed: the endpoint could not be reached, refused the
                request, answered nothing, or ran out of ``max_tokens``.
        """
        sdk = self.sdk()
        model = self.settings.review_ai_model
        # The settings refuse a base URL without a model name.
        assert model is not None
        try:
            response = await sdk.chat.completions.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]  # the SDK wants its own TypedDicts
                max_tokens=max_tokens,
            )
        except Exception as exc:
            # The chat client's mapping of SDK and transport errors to one
            # readable sentence; here every kind is a failed review.
            raise ReviewModelFailed(ai_client.failure(exc).message) from exc
        if not response.choices or not response.choices[0].message.content:
            raise ReviewModelFailed("the review model returned no text")
        if response.choices[0].finish_reason == FINISHED_AT_TOKEN_LIMIT:
            raise ReviewModelFailed(
                f"the review model's answer was cut off at {max_tokens} tokens before it ended"
            )
        return str(response.choices[0].message.content)


_shared: dict[int, ReviewModelClient] = {}


def shared(settings: Settings) -> ReviewModelClient:
    """A process-wide client for code without an app (the worker's jobs).
    Keyed by the settings object, so tests with their own settings get their
    own client."""
    client = _shared.get(id(settings))
    if client is None or client.settings is not settings:
        client = _shared[id(settings)] = ReviewModelClient(settings)
    return client
