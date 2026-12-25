"""Text to vector with BAAI/bge-small-en-v1.5, on the CPU: no account, no network, no cost.

`scripts/fetch_model.py` puts the two files it needs in place.
"""

import os
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np

# The library reports its use to Microsoft unless this is set before it loads.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import onnxruntime as ort  # noqa: E402

FOLDER = Path(
    os.environ.get("COUNTER_MODEL_DIR", Path(__file__).parents[2] / "models" / "bge-small-en-v1.5")
)
# How the model's authors say to phrase the question. Pages are embedded as they are.
ASKING = "Represent this sentence for searching relevant passages: "
MAX_TOKENS = 512
MAX_WORD = 100


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2CEAF
        or 0x2F800 <= code <= 0x2FA1F
    )


def _stands_alone(char: str) -> bool:
    """ASCII symbols count as punctuation here even where Unicode calls them something else."""
    return (
        (char.isascii() and char.isprintable() and not char.isalnum() and char != " ")
        or unicodedata.category(char).startswith("P")
        or _is_cjk(char)
    )


def split_words(text: str) -> list[str]:
    """What BERT's own tokenizer does before it looks anything up: no case, no accents."""
    out: list[str] = []
    for char in unicodedata.normalize("NFD", unicodedata.normalize("NFC", text).lower()):
        kind = unicodedata.category(char)
        if char in "\t\n\r" or kind == "Zs":
            out.append(" ")
        elif kind == "Mn" or kind.startswith("C") or char == "\ufffd":
            continue
        elif _stands_alone(char):
            out.append(f" {char} ")
        else:
            out.append(char)
    return "".join(out).split()


class WordPiece:
    def __init__(self, vocab: Path) -> None:
        lines = vocab.read_text(encoding="utf-8").split("\n")
        self._ids = {word: number for number, word in enumerate(lines) if word}

    def __call__(self, text: str) -> list[int]:
        """The longest pieces the vocabulary has, left to right, between the two markers."""
        ids = [i for word in split_words(text) for i in self._pieces(word)]
        return [self._ids["[CLS]"], *ids[: MAX_TOKENS - 2], self._ids["[SEP]"]]

    def _pieces(self, word: str) -> list[int]:
        unknown = [self._ids["[UNK]"]]
        if len(word) > MAX_WORD:
            return unknown
        found, start = [], 0
        while start < len(word):
            for end in range(len(word), start, -1):
                piece = ("##" if start else "") + word[start:end]
                if piece in self._ids:
                    found.append(self._ids[piece])
                    start = end
                    break
            else:
                return unknown
        return found


class Embedder:
    def __init__(self, folder: Path = FOLDER) -> None:
        if not (folder / "model.onnx").exists():
            raise FileNotFoundError(f"no search model in {folder}: run scripts/fetch_model.py")
        self.tokens = WordPiece(folder / "vocab.txt")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        # Named, because a Mac would offer its own accelerator and round differently.
        self._session = ort.InferenceSession(
            str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )

    def question(self, text: str) -> list[float]:
        return self.passage(ASKING + text)

    def passage(self, text: str) -> list[float]:
        ids = np.array([self.tokens(text)], dtype=np.int64)
        result: Any = self._session.run(
            ["last_hidden_state"],
            {
                "input_ids": ids,
                "attention_mask": np.ones_like(ids),
                "token_type_ids": np.zeros_like(ids),
            },
        )
        first = result[0][0, 0]
        return [float(x) for x in first / np.linalg.norm(first)]
