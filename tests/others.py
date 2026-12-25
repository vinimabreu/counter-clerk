"""The two systems the shop talks to, as the real ones and their documentation have it."""

import json
import re
from collections.abc import Callable, Coroutine
from typing import Any

import httpx2

from counterclerk.hubspot import KEY

CRM_KEY = "hubspot-key"
NEW_DEAL_LACKS = (
    "Cannot create object with type: DEAL. The following required properties were missing"
)

type Trouble = httpx2.Response | Exception

# HubSpot takes no address under these, reserved as they are. It does take example.com.
NOWHERE = (".example", ".test", ".invalid")


def trouble(status: int, message: str = "no", **more: Any) -> httpx2.Response:
    return httpx2.Response(status, json={"status": "error", "message": message} | more)


def invalid(why: str) -> httpx2.Response:
    quoted = json.dumps([{"isValid": False, "message": why, "details": []}])
    listed = [{"message": why, "code": "INVALID", "context": {}}]
    return trouble(400, f"Property values were not valid: {quoted}", errors=listed)


class HubSpot:
    """One account. It keeps emails and our key unique, and never forgives a repeated create."""

    def __init__(self) -> None:
        self.properties: dict[str, dict[str, Any]] = {}
        self.contacts: dict[str, dict[str, str]] = {}
        self.deals: dict[str, dict[str, str]] = {}
        self.links: set[tuple[str, str]] = set()
        self.asked: list[tuple[str, str]] = []
        self.wrote: list[dict[str, str]] = []
        self.trouble: list[Trouble] = []
        """Answers to give first, one for each call, without doing anything."""
        self.loses_the_answer_to: str | None = None
        self.turns_down: dict[str, str] = {}
        """Values of a record's own name that it will not take, and why."""
        self.meanwhile: Callable[[], None] | None = None
        self.pipelines: list[dict[str, Any]] = [
            self._pipeline("renewals", 1, ("renew", 0)),
            self._pipeline("default", 0, ("decided", 2), ("asked", 1), ("ancient", 0)),
            self._pipeline("old", -1, ("gone", 0)) | {"archived": True},
        ]
        self.pipelines[1]["stages"][2]["archived"] = True

    @staticmethod
    def _pipeline(name: str, order: int, *stages: tuple[str, int]) -> dict[str, Any]:
        return {
            "id": name,
            "displayOrder": order,
            "archived": False,
            "stages": [{"id": s, "displayOrder": o, "archived": False} for s, o in stages],
        }

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.hubapi.com", "somebody else's address"
        path = request.url.path
        self.asked.append((request.method, path))
        if self.trouble:
            first = self.trouble.pop(0)
            if isinstance(first, Exception):
                raise first
            return first
        if request.headers["authorization"] != f"Bearer {CRM_KEY}":
            return trouble(401, "Authentication credentials not found.")
        answer = self._answer(request.method, path, json.loads(request.content or "null"))
        if self.meanwhile:
            meanwhile, self.meanwhile = self.meanwhile, None
            meanwhile()
        if self.loses_the_answer_to and self.loses_the_answer_to in path:
            self.loses_the_answer_to = None
            raise httpx2.ReadTimeout("the line went dead")
        return answer

    def _answer(self, method: str, path: str, body: Any) -> httpx2.Response:
        deals = "/crm/properties/2026-09/deals"
        match method, path:
            case "GET", _ if path.startswith(f"{deals}/"):
                found = self.properties.get(path.rsplit("/", 1)[-1])
                return httpx2.Response(200, json=found) if found else trouble(404)
            case "POST", _ if path == deals:
                if body["name"] in self.properties:
                    return trouble(409, "already exists")
                self.properties[body["name"]] = body
                return httpx2.Response(201, json=body)
            case "GET", "/crm/pipelines/2026-09/deals":
                return httpx2.Response(200, json={"results": self.pipelines})
            case "POST", "/crm/objects/2026-09/contacts/batch/upsert":
                return self._upsert(self.contacts, "email", body)
            case "POST", "/crm/objects/2026-09/0-3/batch/upsert":
                if not self.properties.get(KEY, {}).get("hasUniqueValue"):
                    return trouble(400, "not a unique property")
                return self._upsert(self.deals, KEY, body)
        link = re.fullmatch(
            r"/crm/objects/2026-09/deal/(.+)/associations/default/contact/(.+)", path
        )
        assert method == "PUT", (method, path)
        assert link, (method, path)
        deal, contact = link.groups()
        if deal not in self.deals or contact not in self.contacts:
            return trouble(400, "One or more associations are invalid")
        self.links.add((deal, contact))
        return httpx2.Response(200, json={"status": "COMPLETE"})

    def _upsert(
        self, records: dict[str, dict[str, str]], by: str, body: dict[str, Any]
    ) -> httpx2.Response:
        [record] = body["inputs"]
        assert record["idProperty"] == by
        name, properties = record["id"].lower(), record["properties"]
        self.wrote.append(properties)
        if why := self.turns_down.get(name):
            return invalid(why)
        if by == "email" and name.endswith(NOWHERE):
            return invalid(f"Email address {name} is invalid")
        for number, known in records.items():
            if known[by] == name:
                known |= properties
                return self._done(number, new=False)
        if by == KEY:
            needed = ("dealname", "pipeline", "dealstage")
            if missing := [name for name in needed if not properties.get(name)]:
                return trouble(400, f"{NEW_DEAL_LACKS}: [{', '.join(missing)}]")
            stages = {(p["id"], s["id"]) for p in self.pipelines for s in p["stages"]}
            assert (properties["pipeline"], properties["dealstage"]) in stages
        number = str(500 + len(self.contacts) + len(self.deals))
        records[number] = properties | {by: name}
        return self._done(number, new=True)

    @staticmethod
    def _done(number: str, *, new: bool) -> httpx2.Response:
        return httpx2.Response(200, json={"results": [{"id": number, "new": new}]})


class Workflow:
    """Something like n8n, listening at one address."""

    URL = "https://flows.example/webhook/answers"
    FORM = "https://flows.example/webhook/enquiry"
    KEY = "what-we-show-them-" + "y" * 20

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.told: list[dict[str, Any]] = []
        self.trouble: dict[str, Trouble] = {}
        """What it answers to an enquiry of that name, until somebody takes it out."""
        self.loses_the_answer = False
        self.meanwhile: Callable[[], None] | None = None
        self.counter: Callable[..., Coroutine[None, None, httpx2.Response]] | None = None
        """Where it takes what somebody writes in the form."""

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.meanwhile:
            meanwhile, self.meanwhile = self.meanwhile, None
            meanwhile()
        assert str(request.url) in (self.URL, self.FORM), "somewhere we were never told to go"
        assert request.headers["authorization"] == f"Bearer {self.KEY}"
        answer = json.loads(request.content)
        self.asked.append(answer["enquiry"])
        if first := self.trouble.get(answer["enquiry"]):
            if isinstance(first, Exception):
                raise first
            return first
        if str(request.url) == self.FORM:
            assert self.counter
            return await self.counter(**answer)
        self.told.append(answer)
        if self.loses_the_answer:
            self.loses_the_answer = False
            raise httpx2.ReadTimeout("the line went dead")
        return httpx2.Response(200, json={"taken": True})
