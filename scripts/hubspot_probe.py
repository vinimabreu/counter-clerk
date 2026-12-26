"""Ask a real HubSpot account what its documentation does not say, then file a sale in it. Free.

    HUBSPOT_KEY=... PYTHONPATH=src python scripts/hubspot_probe.py

It makes a few contacts and deals that carry "probe" in their names, prints what HubSpot answered at
each step, and archives them. The unique property it makes is the one the shop uses, and stays. The
last part goes through the class the shop itself uses, twice: both times it has to be the same deal.
"""

import asyncio
import os
import secrets
import sys
from typing import Any

import httpx2

from counterclerk.hubspot import DEALS, KEY, VERSION, HubSpot

OBJECTS = f"/crm/objects/{VERSION}"
PROPERTIES = f"/crm/properties/{VERSION}/deals"


class Probe:
    def __init__(self, http: httpx2.Client) -> None:
        self._http = http
        self._made: list[tuple[str, str]] = []

    def ask(self, question: str, method: str, path: str, body: object = None) -> Any:
        answer = self._http.request(method, path, json=body)
        print(f"\n{question}\n  {method} {path}\n  {answer.status_code} {answer.text[:700]}")
        try:
            return answer.json()
        except ValueError:
            return {}

    def upsert(self, question: str, kind: str, by: str, name: str, **properties: str) -> str:
        """The number of the record, or nothing if it was not taken."""
        record = {"idProperty": by, "id": name, "properties": properties}
        body = {"inputs": [record]}
        said = self.ask(question, "POST", f"{OBJECTS}/{kind}/batch/upsert", body)
        found = said.get("results") or [{}]
        number = str(found[0].get("id", ""))
        self.made(kind, number)
        return number

    def made(self, kind: str, number: str) -> None:
        if number and (kind, number) not in self._made:
            self._made.append((kind, number))

    def clean(self) -> None:
        for kind, number in self._made:
            self.ask("Archive what this script made.", "DELETE", f"{OBJECTS}/{kind}/{number}")


def questions(probe: Probe) -> None:
    mark = secrets.token_hex(4)
    email, deal = f"probe-{mark}@whitlock.example.com", f"probe-{mark}"
    found = probe.ask(
        "What pipelines and stages are there?", "GET", f"/crm/pipelines/{VERSION}/deals"
    )
    unique = {
        "groupName": "dealinformation",
        "name": KEY,
        "label": "Counter reference",
        "type": "string",
        "fieldType": "text",
        "hasUniqueValue": True,
    }
    probe.ask("Is the property there?", "GET", f"{PROPERTIES}/{KEY}")
    probe.ask("Can this account have a unique property?", "POST", PROPERTIES, unique)
    probe.ask("What does making it twice say?", "POST", PROPERTIES, unique)

    first = probe.upsert(
        "Is an address that belongs to nobody taken?",
        "contacts",
        "email",
        email,
        email=email,
        firstname="Probe",
    )
    shouted = email.upper()
    again = probe.upsert(
        "Is the same address in capitals the same contact?",
        "contacts",
        "email",
        shouted,
        email=shouted,
        firstname="Probe",
    )
    print(f"  -> {'the same' if first == again else 'NOT the same'}: {first} and {again}")
    probe.upsert(
        "What does a contact that is wrong look like?", "contacts", "email", "no", email="no"
    )

    number = probe.upsert(
        "Does a deal need a stage?", DEALS, KEY, deal, dealname=f"Probe {mark}", amount="700.00"
    )
    if not number:
        pipeline = found["results"][0]
        number = probe.upsert(
            "And with one?",
            DEALS,
            KEY,
            deal,
            dealname=f"Probe {mark}",
            amount="700.00",
            pipeline=pipeline["id"],
            dealstage=pipeline["stages"][0]["id"],
        )
    if not (number and first):
        return  # Without a record of its own there is nothing to ask about, and nothing to delete.
    probe.upsert("Does sending one field keep the others?", DEALS, KEY, deal, description="Probe")
    fields = f"properties=dealname,amount,description,pipeline,dealstage,{KEY}"
    probe.ask("What does the deal look like now?", "GET", f"{OBJECTS}/{DEALS}/{number}?{fields}")
    link = f"{OBJECTS}/deal/{number}/associations/default/contact/{first}"
    probe.ask("Hang it on the contact.", "PUT", link)
    probe.ask("And once more: is that still fine?", "PUT", link)
    probe.ask("The sales team deletes it.", "DELETE", f"{OBJECTS}/{DEALS}/{number}")
    later = probe.upsert(
        "What becomes of a deleted deal that is sent again?", DEALS, KEY, deal, description="Back"
    )
    print(f"  -> {number} before, {later or 'nothing'} now")


async def a_sale(probe: Probe, hubspot: HubSpot) -> bool:
    mark = secrets.token_hex(4)
    contact = {
        "email": f"probe-{mark}@whitlock.example.com",
        "firstname": "Probe",
        "city": "Duluth",
    }
    deal = {"dealname": f"Probe {mark}", "description": "Wants it for: probing", "amount": "7.00"}
    print("\nThe way the shop does it, twice.")
    ids = []
    try:
        for new in (True, False):
            person = await hubspot.save_contact(contact)
            probe.made("contacts", person)
            number = await hubspot.save_deal(f"probe-{mark}-SL-1", deal, person, new)
            probe.made(DEALS, number)
            ids.append((person, number))
            print(f"  contact {person}, deal {number}")
    finally:
        await hubspot.close()
    same = ids[0] == ids[1]
    print("  -> filed once" if same else "  -> FILED TWICE")
    return same


def main() -> None:
    key = os.environ.get("HUBSPOT_KEY") or sys.exit("HUBSPOT_KEY is not set")
    headers = {"authorization": f"Bearer {key}"}
    with httpx2.Client(base_url="https://api.hubapi.com", headers=headers, timeout=20) as http:
        probe = Probe(http)
        try:
            questions(probe)
            fine = asyncio.run(a_sale(probe, HubSpot(key)))
        finally:
            probe.clean()
    sys.exit(0 if fine else 1)


if __name__ == "__main__":
    main()
