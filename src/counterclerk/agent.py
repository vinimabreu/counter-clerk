"""Answers a conversation: ask the model, run what it asks for, send what it wrote.

Everything the loop knows is in the database, so a worker that dies halfway is picked up where it
stopped. Running a tool twice is safe: the second request finds the first.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import chain
from operator import itemgetter
from typing import Any
from uuid import UUID, uuid4

import httpx2
from anthropic.types import Message
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from psycopg import errors
from psycopg.rows import DictRow

from counterclerk import cited, prompt, transcript
from counterclerk.db import Conn, Pool, ShopClosed, in_shop
from counterclerk.identity import Identity, mint
from counterclerk.model import Model, NoAnswer, Refused
from counterclerk.recorded import Recordings
from counterclerk.spend import Meter, NoBudget, TooLong

log = logging.getLogger(__name__)

MAX_ROUNDS = 8
MAX_TOKENS = 4096
LEASE = "90 seconds"
RETRY_SECONDS = 2.0

HANDED_OVER = (
    "I've passed this to a person at the shop, with a note of what we covered. They'll reply here."
)
CANNOT_ANSWER = "I can't finish this one myself, so a person at the shop will reply here."


class NotOurs(Exception):
    """A person has the conversation now, or another worker does. Say nothing."""


class GiveUp(Exception):
    """The agent cannot finish, and a person should. The argument goes in their queue."""


def _is_final(turn: dict[str, Any]) -> bool:
    return turn["role"] == "assistant" and all(b["type"] != "tool_use" for b in turn["content"])


class Agent:
    def __init__(  # noqa: PLR0913
        self,
        pool: Pool,
        *,
        model: Model,
        model_id: str,
        meter: Meter,
        recordings: Recordings,
        tools_url: str,
        tools_secret: str,
    ) -> None:
        self._pool = pool
        self._model = model
        self._model_id = model_id
        self._meter = meter
        self._recordings = recordings
        self._tools_url = tools_url
        self._tools_secret = tools_secret

    async def work(self, who: Identity) -> None:
        """Answer until the customer has nothing left unread, or the conversation is another's."""
        while True:
            turn = uuid4()
            if not await self._claim(who, turn):
                return
            try:
                async with self._tools(who) as tools:
                    stopped = await self._attempt(who, turn, tools)
            except Exception:
                log.exception("a turn failed")
                stopped = GiveUp("The assistant hit an error.")
            if isinstance(stopped, GiveUp):
                await self._give_up(who, turn, str(stopped))
            elif stopped:
                return

    async def _attempt(self, who: Identity, turn: UUID, tools: Client) -> Exception | None:
        """The agent's own reasons to stop, returned: raised, the MCP client would group them."""
        try:
            await self._turn(who, turn, tools)
        except (NotOurs, ShopClosed, GiveUp) as reason:
            return reason
        return None

    async def _turn(self, who: Identity, turn: UUID, tools: Client) -> None:
        offered = [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in sorted((await tools.list_tools()).tools, key=lambda t: t.name)
        ]
        opening = await self._check_prefix(who, turn, offered)
        history = await self._history(who)
        # A worker that died may have left a question half answered. Finish it first: the API does
        # not take a new message between a tool call and its result.
        if not history or _is_final(history[-1]):
            await self._read_new_messages(who, turn, opening)
            history = await self._history(who)
        for _ in range(MAX_ROUNDS):
            if history[-1]["role"] != "assistant":
                content, recorded = await self._next(who, turn, offered, history)
                if _is_final({"role": "assistant", "content": content}):
                    news = await self._send(who, turn, content, history, recorded)
                    if news is None:
                        return
                    history += news
                    continue
                history.append(await self._remember(who, turn, "assistant", content))
            results = await self._run(who, turn, tools, history[-1]["content"])
            history.append(await self._remember(who, turn, "user", results))
        raise GiveUp("The assistant took too many steps.")

    async def _next(
        self,
        who: Identity,
        turn: UUID,
        tools: list[dict[str, Any]],
        history: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], bool]:
        """What the model says now or, if it cannot be asked, what it said here once before."""
        try:
            message = await self._ask(who, turn, tools, history)
        except GiveUp:
            content = self._recordings.answer(history)
            if content is None:
                raise
            return content, True
        if message.stop_reason not in ("end_turn", "tool_use"):
            raise GiveUp(f"The model stopped early ({message.stop_reason}).")
        return [block.to_dict() for block in message.content], False

    async def _ask(
        self,
        who: Identity,
        turn: UUID,
        tools: list[dict[str, Any]],
        history: list[dict[str, Any]],
    ) -> Message:
        request = {
            "model": self._model_id,
            "max_tokens": MAX_TOKENS,
            "output_config": {"effort": "medium"},
            "cache_control": {"type": "ephemeral"},
            "tools": tools,
            "system": [
                {
                    "type": "text",
                    "text": prompt.INSTRUCTIONS,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": history,
        }
        for retry in (False, True):
            await self._renew(who, turn)
            try:
                call = await self._meter.reserve(who, request)
            except NoBudget:
                raise GiveUp("The assistant's budget is used up.") from None
            except TooLong:
                raise GiveUp("The conversation is too long for the assistant.") from None
            try:
                message = await self._model.answer(request)
            except Refused as refused:
                await self._meter.void(call)
                if refused.worth_retrying and not retry:
                    await asyncio.sleep(RETRY_SECONDS)
                    continue
                raise GiveUp(f"The model API answered {refused.status}.") from refused
            except NoAnswer:
                # It may have been charged, so the reservation stays and nothing is sent again.
                raise GiveUp("The model did not answer in time.") from None
            await self._meter.settle(call, request, message.usage)
            return message
        raise AssertionError("unreachable")

    async def _run(
        self, who: Identity, turn: UUID, tools: Client, content: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        results = []
        for block in content:
            if block["type"] != "tool_use":
                continue
            await self._renew(who, turn)
            answer = await tools.call_tool(block["name"], block["input"])
            body = answer.structured_content
            code = body.get("code") if isinstance(body, dict) else None
            text = "\n".join(c.text for c in answer.content if c.type == "text")
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block["id"],
                    "content": text if body is None else cited.as_content(body),
                    "is_error": answer.is_error,
                }
            )
            if code == "handed_over":
                await self._sign_off(who, turn, results)
                raise NotOurs
        return results

    @asynccontextmanager
    async def _tools(self, who: Identity) -> AsyncIterator[Client]:
        headers = {"authorization": f"Bearer {mint(who, self._tools_secret)}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=20) as http,
            Client(streamable_http_client(self._tools_url, http_client=http)) as client,
        ):
            yield client

    # Everything below is one transaction each, and every write checks that the turn is still held.

    async def _claim(self, who: Identity, turn: UUID) -> bool:
        async with in_shop(self._pool, who.workspace) as (conn, _):
            cursor = await conn.execute(
                f"""
                update shop.conversations c
                set turn_id = %(turn)s, turn_until = now() + interval '{LEASE}'
                where id = %(id)s and state = 'agent'
                  and (turn_until < now() or (turn_id is null and exists (
                    select from shop.messages m
                    where m.conversation_id = c.id and m.author = 'customer' and not m.seen)))
                """,  # noqa: S608 (a constant)
                {"turn": turn, "id": who.conversation},
            )
            return cursor.rowcount == 1

    async def _hold(self, conn: Conn, who: Identity, turn: UUID) -> None:
        cursor = await conn.execute(
            f"""
            update shop.conversations set turn_until = now() + interval '{LEASE}'
            where id = %s and turn_id = %s and state = 'agent'
            """,  # noqa: S608 (a constant)
            (who.conversation, turn),
        )
        if cursor.rowcount != 1:
            raise NotOurs

    async def _renew(self, who: Identity, turn: UUID) -> None:
        async with in_shop(self._pool, who.workspace) as (conn, _):
            await self._hold(conn, who, turn)

    async def _check_prefix(self, who: Identity, turn: UUID, tools: list[dict[str, Any]]) -> str:
        """Pin the conversation to one model, prompt and tool list. Returns its opening line."""
        prefix = prompt.fingerprint(self._model_id, tools)
        async with in_shop(self._pool, who.workspace) as (conn, today):
            await self._hold(conn, who, turn)
            cursor = await conn.execute(
                """
                update shop.conversations c set prefix_sha256 = coalesce(prefix_sha256, %s)
                from shop.customers k
                where c.id = %s and k.workspace_id = c.workspace_id and k.id = c.customer_id
                returning case when not k.self_named then k.name end as name, c.channel,
                  c.prefix_sha256
                """,
                (prefix, who.conversation),
            )
            about = await cursor.fetchone()
        if about is None:
            raise NotOurs
        if about["prefix_sha256"] != prefix:
            raise GiveUp("The assistant was updated while this conversation was open.")
        return prompt.opening(about["name"], about["channel"], today)

    async def _read_new_messages(self, who: Identity, turn: UUID, opening: str) -> None:
        """Move what is unread into the model's history: the customer's words, then the shop's."""
        async with in_shop(self._pool, who.workspace) as (conn, _):
            await self._hold(conn, who, turn)
            cursor = await conn.execute(
                "select m.seq, m.author, m.body, m.look, m.seq = 1 as first, c.subject,"
                " case when k.self_named then k.name end as name"
                " from shop.messages m join shop.conversations c"
                " on c.workspace_id = m.workspace_id and c.id = m.conversation_id"
                " join shop.customers k on k.workspace_id = c.workspace_id and k.id = c.customer_id"
                " where c.id = %s and not m.seen order by m.seq",
                (who.conversation,),
            )
            unread = await cursor.fetchall()
            said = [m["body"] for m in unread if m["author"] == "customer"]
            if not said:
                raise GiveUp("There was nothing to answer.")
            if unread[0]["first"]:
                # The customer wrote these, so they stay with the customer's words.
                wrote = {"Name": unread[0]["name"], "Subject": unread[0]["subject"]}
                if head := "\n".join(f"{what}: {it}" for what, it in wrote.items() if it):
                    said[0] = f"{head}\n\n{said[0]}"
            await self._append(conn, who, "user", [{"type": "text", "text": s} for s in said])
            first = [opening] if unread[0]["first"] else []
            if shop := [m for m in unread if m["author"] == "shop"]:
                await self._tell(conn, who, shop, first)
            elif first:
                await self._append(conn, who, "system", opening)
            await conn.execute(
                "update shop.messages set seen = true where conversation_id = %s and seq <= %s",
                (who.conversation, unread[-1]["seq"]),
            )

    async def _tell(
        self, conn: Conn, who: Identity, news: list[DictRow], first: list[str]
    ) -> list[dict[str, Any]]:
        """Give the model what the shop said, and look it up again in its name.

        The news alone is not enough. The last tool result still says "pending", and the model is
        right to trust tools more than a line in the middle of a conversation: it once told a
        customer that the shop's own news was wrong. Whoever wrote the news said where it can be
        seen. The lookup is real, it runs like any other.
        """
        wanted: list[transcript.Look] = []
        for call in chain.from_iterable(m["look"] for m in news):
            if call not in wanted:
                wanted.append(call)
        look = [
            {
                "type": "tool_use",
                "id": f"toolu_{uuid4().hex}",
                "name": call["name"],
                "input": call["input"],
            }
            for call in wanted
        ]
        told = prompt.news([m["body"] for m in news])
        turns: list[dict[str, Any]] = [{"role": "system", "content": "\n".join([*first, told])}]
        if look:
            turns.append({"role": "assistant", "content": look})
        for t in turns:
            await self._append(conn, who, t["role"], t["content"])
        return turns

    async def _history(self, who: Identity) -> list[dict[str, Any]]:
        async with in_shop(self._pool, who.workspace) as (conn, _):
            cursor = await conn.execute(
                "select role, content from shop.turns where conversation_id = %s order by seq",
                (who.conversation,),
            )
            rows = await cursor.fetchall()
        return [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]

    async def _append(self, conn: Conn, who: Identity, role: str, content: object) -> None:
        await conn.execute(
            """
            insert into shop.turns (workspace_id, conversation_id, seq, role, content)
            select shop.current_workspace(), %(id)s,
              coalesce((select max(seq) from shop.turns where conversation_id = %(id)s), 0) + 1,
              %(role)s, %(content)s
            """,
            {
                "id": who.conversation,
                "role": role,
                "content": json.dumps(content, ensure_ascii=False),
            },
        )

    async def _remember(
        self, who: Identity, turn: UUID, role: str, content: list[dict[str, Any]]
    ) -> dict[str, Any]:
        async with in_shop(self._pool, who.workspace) as (conn, _):
            await self._hold(conn, who, turn)
            await self._append(conn, who, role, content)
        return {"role": role, "content": content}

    async def _send(
        self,
        who: Identity,
        turn: UUID,
        content: list[dict[str, Any]],
        history: list[dict[str, Any]],
        recorded: bool,
    ) -> list[dict[str, Any]] | None:
        """The last look at who has the conversation happens here, with the row locked.

        If the shop told the customer something while this was being written, it is out of date.
        It is dropped, and what the shop said comes back to be answered with.
        """
        # The API cuts an answer into blocks where it cites something. Together they are the text.
        text = "".join(b["text"] for b in content if b["type"] == "text").strip()
        if not text:
            raise GiveUp("The model answered with nothing to send.")
        async with in_shop(self._pool, who.workspace) as (conn, _):
            await self._hold(conn, who, turn)
            cursor = await conn.execute(
                "update shop.messages set seen = true"
                " where conversation_id = %s and author = 'shop' and not seen"
                " returning seq, body, look",
                (who.conversation,),
            )
            if told := sorted(await cursor.fetchall(), key=itemgetter("seq")):
                return await self._tell(conn, who, told, [])
            await self._append(conn, who, "assistant", content)
            await transcript.add(
                conn,
                who.conversation,
                "agent",
                "Counter assistant",
                text,
                cited.sources(content, history),
                recorded,
            )
            await self._release(conn, who)
            return None

    async def _release(self, conn: Conn, who: Identity) -> None:
        await conn.execute(
            "update shop.conversations set turn_id = null, turn_until = null where id = %s",
            (who.conversation,),
        )

    async def _sign_off(
        self, who: Identity, turn: UUID, results: list[dict[str, Any]] | None = None
    ) -> bool:
        """If the agent handed over, close the turn with a written line and no further call."""
        async with in_shop(self._pool, who.workspace) as (conn, _):
            cursor = await conn.execute(
                "select 1 from shop.conversations"
                " where id = %s and turn_id = %s and state = 'needs_person' for update",
                (who.conversation, turn),
            )
            if await cursor.fetchone() is None:
                return False
            if results:
                await self._append(conn, who, "user", results)
            await transcript.add(conn, who.conversation, "agent", "Counter assistant", HANDED_OVER)
            await self._release(conn, who)
            return True

    async def _give_up(self, who: Identity, turn: UUID, reason: str) -> None:
        try:
            # The handover may have gone through and only its answer got lost.
            if await self._sign_off(who, turn):
                return
            async with in_shop(self._pool, who.workspace) as (conn, _):
                await self._hold(conn, who, turn)
                await conn.execute(
                    "update shop.conversations set state = 'needs_person', handoff_summary = %s"
                    " where id = %s",
                    (reason, who.conversation),
                )
                await transcript.say_for_the_shop(conn, who.conversation, CANNOT_ANSWER, look=[])
                await self._release(conn, who)
        except NotOurs, ShopClosed, errors.OperationalError:
            log.warning("gave up on a conversation that is no longer the agent's: %s", reason)
