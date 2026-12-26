"""Manual pages on their way to the model, and the ones its answer cites on their way back.

The API marks which paragraphs an answer rests on. Its word is taken only for which ones: the text
people see is the paragraph this project sent.
"""

import json
import logging
from typing import Any

from counterclerk.transcript import Source

log = logging.getLogger(__name__)


def as_content(body: dict[str, Any]) -> str | list[dict[str, Any]]:
    """A tool's answer the way the model gets it. Pages go as search results it can cite.

    The API takes no other kind of block next to a search result, so the rest of the answer is
    left out when there are pages.
    """
    if not body.get("pages"):
        return json.dumps(body, ensure_ascii=False)
    return [
        {
            "type": "search_result",
            "source": page["source"],
            "title": page["heading"],
            "content": [{"type": "text", "text": text} for text in page["paragraphs"]],
            "citations": {"enabled": True},
        }
        for page in body["pages"]
    ]


def outcome(content: str | list[dict[str, Any]]) -> dict[str, Any]:
    """The code and the message of a tool's answer, from what the model got."""
    if isinstance(content, list):
        return {"code": "found", "message": ", ".join(page["source"] for page in content)}
    try:
        return dict(json.loads(content))
    except ValueError:
        return {"code": "refused", "message": content}


def sources(answer: list[dict[str, Any]], history: list[dict[str, Any]]) -> list[Source]:
    """The pages an answer cites, each once, in the order it first cites them."""
    sent = {
        page["source"]: page
        for turn in history
        if turn["role"] == "user"
        for result in turn["content"]
        if result["type"] == "tool_result" and isinstance(result["content"], list)
        for page in result["content"]
    }
    found: dict[str, Source] = {}
    for citation in (c for block in answer for c in block.get("citations") or []):
        page = sent.get(citation.get("source"))
        if page is None:
            log.warning("the answer cites something it was not given: %s", citation.get("source"))
            continue
        kept = found.setdefault(
            page["source"], Source(page=page["source"], heading=page["title"], quotes=[])
        )
        cut = slice(citation["start_block_index"], citation["end_block_index"])
        for paragraph in page["content"][cut]:
            if paragraph["text"] not in kept.quotes:
                kept.quotes.append(paragraph["text"])
    return list(found.values())
