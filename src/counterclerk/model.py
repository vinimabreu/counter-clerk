"""The one place that talks to the Claude API."""

import asyncio
from typing import Any, Protocol, cast

from anthropic import APIConnectionError, APIStatusError, AsyncAnthropic
from anthropic.types import Message

# Shorter than the lease a worker holds on a conversation while it waits.
SECONDS = 60
API = "https://api.anthropic.com"


class Refused(Exception):
    """The API answered with an error, so the call was not charged."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status
        self.worth_retrying = status == 429 or status >= 500


class NoAnswer(Exception):
    """The call was sent and nothing came back. It may have been charged."""


class Model(Protocol):
    async def answer(self, request: dict[str, Any]) -> Message: ...


class Claude:
    """One request, one inference: no retries and no fallback model behind the ledger's back."""

    def __init__(self, api_key: str, base_url: str = API) -> None:
        if not api_key:
            raise ValueError("an API key has to be given; nothing is picked up from the machine")
        self._client = AsyncAnthropic(
            api_key=api_key, base_url=base_url, max_retries=0, timeout=SECONDS
        )

    async def answer(self, request: dict[str, Any]) -> Message:
        try:
            async with asyncio.timeout(SECONDS):
                return cast(Message, await self._client.messages.create(**request))
        except APIStatusError as error:
            raise Refused(error.status_code) from error
        except (APIConnectionError, TimeoutError) as error:
            raise NoAnswer from error
