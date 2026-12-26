"""HubSpot over HTTP. Every write names its record by a value of the shop's, so it can be
sent again.

Nothing here looks a record up first: HubSpot's search runs behind its writes, and a search that
finds nothing would make a second copy.
"""

from typing import Any, NamedTuple

import httpx2

from counterclerk.rounds import NotNow, Refused, Unreachable

VERSION = "2026-09"
DEALS = "0-3"
# The deal property that holds the shop's own reference. HubSpot keeps its values unique.
KEY = "counter_clerk_ref"
TIMEOUT = 20


class _Start(NamedTuple):
    """Where a new deal goes."""

    pipeline: str
    stage: str


class HubSpot:
    def __init__(self, key: str, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._http = httpx2.AsyncClient(
            base_url="https://api.hubapi.com",
            headers={"authorization": f"Bearer {key}"},
            timeout=TIMEOUT,
            transport=transport,
        )
        self._start: _Start | None = None

    async def close(self) -> None:
        await self._http.aclose()

    async def save_contact(self, properties: dict[str, str]) -> str:
        """By email, which wants the whole contact each time."""
        return await self._upsert("contacts", "email", properties["email"], properties)

    async def save_deal(
        self, reference: str, properties: dict[str, str], contact: str, new: bool
    ) -> str:
        """A deal only gets its stage when it is new. After that, it is the sales team's to move."""
        start = await self._ready()
        if new:
            properties = properties | {"pipeline": start.pipeline, "dealstage": start.stage}
        deal = await self._upsert(DEALS, KEY, reference, properties)
        await self._call(
            "PUT", f"/crm/objects/{VERSION}/deal/{deal}/associations/default/contact/{contact}"
        )
        return deal

    async def _ready(self) -> _Start:
        """What a deal needs in the account: the shop's property, made if missing, and a stage."""
        if self._start:
            return self._start
        properties = f"/crm/properties/{VERSION}/deals"
        if await self._call("GET", f"{properties}/{KEY}", may_be_missing=True) is None:
            await self._call(
                "POST",
                properties,
                {
                    "groupName": "dealinformation",
                    "name": KEY,
                    "label": "Counter reference",
                    "description": "Written by the shop's counter. It keeps a deal from being "
                    "made twice.",
                    "type": "string",
                    "fieldType": "text",
                    "hasUniqueValue": True,
                },
            )
        found = await self._call("GET", f"/crm/pipelines/{VERSION}/deals")
        try:
            pipeline = _first(found["results"])
            self._start = _Start(pipeline["id"], _first(pipeline["stages"])["id"])
        except (KeyError, TypeError, ValueError) as error:
            raise Unreachable("HubSpot shows no pipeline for a new deal") from error
        return self._start

    async def _upsert(self, kind: str, by: str, value: str, properties: dict[str, str]) -> str:
        answer = await self._call(
            "POST",
            f"/crm/objects/{VERSION}/{kind}/batch/upsert",
            {"inputs": [{"idProperty": by, "id": value, "properties": properties}]},
        )
        if answer.get("errors"):  # A 207: the request was fine, and the record was not.
            raise Refused(_said(answer))
        try:
            return str(answer["results"][0]["id"])
        except (KeyError, IndexError, TypeError) as error:
            raise Unreachable("HubSpot took a record and did not say which") from error

    async def _call(
        self, method: str, path: str, body: object = None, *, may_be_missing: bool = False
    ) -> Any:
        try:
            answer = await self._http.request(method, path, json=body)
        except httpx2.TransportError as error:
            raise Unreachable(f"HubSpot: {error or type(error).__name__}") from error
        if answer.status_code == 404 and may_be_missing:
            return None
        try:
            content = answer.json() if answer.content else {}
        except ValueError:
            content = None
        if answer.is_success:
            if not isinstance(content, dict):
                raise Unreachable("HubSpot answered with something else than JSON")
            return content
        said = f"{answer.status_code}, {_said(content)}"
        match answer.status_code:
            case 400 | 404 | 409 | 422:
                raise Refused(said)
            case 408 | 423 | 477 | 500:
                raise NotNow(f"HubSpot: {said}")
            case _:
                # The key, its scopes, the rate or HubSpot itself: the next record gets the same.
                raise Unreachable(f"HubSpot: {said}")


def _first(places: list[dict[str, Any]]) -> dict[str, Any]:
    return min((p for p in places if not p.get("archived")), key=lambda p: p["displayOrder"])


def _said(content: Any) -> str:
    """The first of the errors, if it lists them: the message on top only quotes them as JSON."""
    match content:
        case {"errors": [{"message": str(why)}, *_]} | {"message": str(why)} if why:
            return why[:300]
    return "no reason given"
