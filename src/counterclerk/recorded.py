"""Answers the model really gave, for when it cannot be asked.

A recording is the history of one past conversation. It answers only while the conversation at hand
is that same one: the same words from the customer and the same results from the tools, which still
run. The one thing that may differ is the number in a reference such as RF-5001, because it depends
on what the visitor did before.
"""

import json
import re
from pathlib import Path
from typing import Any

FILE = Path(__file__).with_name("recordings.json")
REFERENCE = re.compile(r"\b(RF|WS|SL)-\d+\b")
PLACE = re.compile(r"\b(?:RF|WS|SL)-#\d+\b")

type Turn = dict[str, Any]


def _numbered(turns: list[Turn]) -> tuple[list[str], dict[str, str]]:
    """The turns with each reference replaced by its place in them, and which one took which."""
    places: dict[str, str] = {}

    def place(found: re.Match[str]) -> str:
        return places.setdefault(found[0], f"{found[1]}-#{len(places) + 1}")

    return [REFERENCE.sub(place, json.dumps(t, sort_keys=True)) for t in turns], places


class Recordings:
    def __init__(self, conversations: list[list[Turn]]) -> None:
        self._conversations = conversations

    @classmethod
    def load(cls, path: Path = FILE) -> Recordings:
        return cls(json.loads(path.read_text()))

    @property
    def questions(self) -> list[str]:
        return [turns[0]["content"][0]["text"] for turns in self._conversations]

    def answer(self, history: list[Turn]) -> list[dict[str, Any]] | None:
        """What the model wrote at this very point, with this conversation's own references."""
        here, places = _numbered(history)
        names = {place: reference for reference, place in places.items()}
        for turns in self._conversations:
            there, _ = _numbered(turns[: len(here) + 1])
            if there[:-1] == here and turns[len(here)]["role"] == "assistant":
                text = PLACE.sub(lambda found: names[found[0]], there[-1])
                return list(json.loads(text)["content"])
        return None
