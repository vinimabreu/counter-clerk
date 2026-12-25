"""Turn calls kept by a live round into the recordings the demo falls back on.

    python scripts/keep_recordings.py runs/raw/A-02.json runs/raw/B-05.json ...

Each file is the last call of a conversation, its history and the answer that ended it, or the
turns of a finished one as shop.turns keeps them. The model's thinking is left out: it is signed for
the conversation it was written in, and the replayed one may go on live.
"""

import json
import sys
from pathlib import Path
from typing import Any

TARGET = Path(__file__).parents[1] / "src" / "counterclerk" / "recordings.json"


def turns(path: Path) -> list[dict[str, Any]]:
    call = json.loads(path.read_text())
    if isinstance(call, list):
        return call
    if call["response"]["stop_reason"] != "end_turn":
        raise ValueError(f"{path} does not end in an answer")
    last = {"role": "assistant", "content": call["response"]["content"]}
    return [*call["request"]["messages"], last]


def conversation(path: Path) -> list[dict[str, Any]]:
    return [
        t | {"content": [b for b in t["content"] if b["type"] != "thinking"]}
        if t["role"] == "assistant"
        else t
        for t in turns(path)
    ]


if __name__ == "__main__":
    kept = [conversation(Path(name)) for name in sys.argv[1:]]
    TARGET.write_text(json.dumps(kept, ensure_ascii=False, indent=1) + "\n")
    print(f"kept {len(kept)} conversations")
