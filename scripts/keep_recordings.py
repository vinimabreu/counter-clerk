"""Turn calls kept by a live round into the recordings the demo falls back on.

    python scripts/keep_recordings.py runs/raw/A-02.json runs/raw/B-05.json ...

Each file is the last call of a conversation: its history, and the answer that ended it.
"""

import json
import sys
from pathlib import Path

TARGET = Path(__file__).parents[1] / "src" / "counterclerk" / "recordings.json"


def conversation(path: Path) -> list[dict[str, object]]:
    call = json.loads(path.read_text())
    if call["response"]["stop_reason"] != "end_turn":
        raise ValueError(f"{path} does not end in an answer")
    last = {"role": "assistant", "content": call["response"]["content"]}
    return [*call["request"]["messages"], last]


if __name__ == "__main__":
    kept = [conversation(Path(name)) for name in sys.argv[1:]]
    TARGET.write_text(json.dumps(kept, ensure_ascii=False, indent=1) + "\n")
    print(f"kept {len(kept)} conversations")
