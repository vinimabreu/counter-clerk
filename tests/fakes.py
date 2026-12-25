"""A model that follows a script, and a visitor that drives the real API."""

import inspect
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from email.message import EmailMessage
from typing import Any
from uuid import UUID

import httpx2
from anthropic.types import Message
from fastapi import FastAPI

from counterclerk import letter
from counterclerk.mailbox import Arrived
from counterclerk.rounds import Unreachable

USAGE = {"input_tokens": 40, "cache_creation_input_tokens": 60, "cache_read_input_tokens": 3000}

type Step = Message | Exception | Callable[[], Message | Awaitable[Message]]


def message(content: list[dict[str, Any]], stop: str, output: int = 50) -> Message:
    """Built the way the SDK builds one, which lets a stop reason it does not know through."""
    body: dict[str, Any] = {
        "id": "msg_scripted",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": USAGE | {"output_tokens": output},
    }
    return Message.construct(**body)


def says(text: str) -> Message:
    return message([{"type": "text", "text": text, "citations": None}], "end_turn")


def cites(*parts: str | tuple[str, str, int, int]) -> Message:
    """An answer cut into blocks: plain text, or text with the page and paragraphs it rests on."""
    content = []
    for part in parts:
        text, *cited = (part,) if isinstance(part, str) else part
        mark = None
        if cited:
            source, start, end = cited
            mark = {
                "type": "search_result_location",
                "source": source,
                "title": "",
                "cited_text": "",
                "search_result_index": 0,
                "start_block_index": start,
                "end_block_index": end,
            }
        content.append({"type": "text", "text": text, "citations": [mark] if mark else None})
    return message(content, "end_turn")


_ids = iter(range(1, 1_000_000))


def calls(*tools: tuple[str, dict[str, Any]], stop: str = "tool_use") -> Message:
    """Starts with a thinking block the way the API returns one: no text, only a signature."""
    thinking = {"type": "thinking", "thinking": "", "signature": "c2lnbmVkIPCfp7U="}
    uses = [
        {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": arguments}
        for name, arguments in tools
    ]
    return message([thinking, *uses], stop)


REFUND = ("request_refund", {"order_number": 1042, "sku": "FT-WALK", "reason": "does not fit"})


class Scripted:
    def __init__(self, *steps: Step) -> None:
        self.steps = list(steps)
        self.sent: list[str] = []

    async def answer(self, request: dict[str, Any]) -> Message:
        self.sent.append(json.dumps(request, ensure_ascii=False))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, Message):
            return step
        found = step()
        return await found if inspect.isawaitable(found) else found

    def messages(self, call: int = -1) -> list[dict[str, Any]]:
        return list(json.loads(self.sent[call])["messages"])


class Postbox:
    """A mail server in memory: one mailbox to read, and what was sent to everybody else."""

    def __init__(self, address: str = "counter@pennywhistle.example") -> None:
        self.address = address
        self.validity = 1
        self.inbox: list[Arrived] = []
        self.starred: list[int] = []
        self.sent: list[tuple[EmailMessage, str, str]] = []
        self.trouble: Exception | None = None
        self.turns_down: dict[str, Exception] = {}
        self.loses_the_answer = False

    def arrives(self, raw: bytes, at: datetime | None = None) -> None:
        uid = self.inbox[-1].uid + 1 if self.inbox else 1
        self.inbox.append(Arrived(uid, at or datetime.now(UTC), raw))

    def state(self) -> tuple[int, int]:
        if self.trouble:
            raise self.trouble
        return self.validity, self.inbox[-1].uid + 1 if self.inbox else 1

    def after(self, uid: int, since: date) -> list[Arrived]:
        return [a for a in self.inbox if a.uid > uid and a.at.date() >= since][:3]

    def star(self, uid: int) -> None:
        self.starred.append(uid)

    def send(self, message: EmailMessage, sender: str, to: str) -> None:
        if self.trouble:
            raise self.trouble
        if to in self.turns_down:
            raise self.turns_down[to]
        if to == self.address:
            self.arrives(message.as_bytes())
        else:
            on_disk = message.as_bytes().replace(b"\r\n", b"\n")
            self.sent.append((letter.parse(on_disk), sender, to))
        if self.loses_the_answer:
            raise Unreachable("the line went dead")


class Visitor:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="https://shop.example"
        )

    async def enter(self) -> None:
        # The address is only read by an app that was told which header to trust.
        opened = await self.http.post("/api/visits", headers={"x-real-ip": "192.0.2.1"})
        assert opened.status_code == 201

    async def start(self, customer: int) -> UUID:
        answer = await self.http.post("/api/conversations", json={"customer_id": customer})
        assert answer.status_code == 201, answer.text
        return UUID(answer.json()["id"])

    async def post(self, path: str, **body: object) -> int:
        return (await self.http.post(f"/api/{path}", json=body)).status_code

    async def say(self, conversation: UUID, text: str) -> int:
        """Say it and wait until the shop has nothing left to do."""
        status = await self.post(f"conversations/{conversation}/messages", text=text)
        await self.settle()
        return status

    async def settle(self) -> None:
        await self.app.state.worker.idle()

    async def read(self, conversation: UUID) -> dict[str, Any]:
        return dict((await self.http.get(f"/api/conversations/{conversation}")).json())

    async def lines(self, conversation: UUID) -> list[tuple[str, str]]:
        return [(m["author"], m["body"]) for m in (await self.read(conversation))["messages"]]

    async def desk(self) -> dict[str, Any]:
        return dict((await self.http.get("/api/desk")).json())

    async def waiting(self) -> list[dict[str, Any]]:
        """The conversations that need a person, or have one."""
        talks = (await self.desk())["conversations"]
        return [t for t in talks if t["state"] in ("needs_person", "person")]
