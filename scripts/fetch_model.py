"""Download the search model, at one revision and only if every byte is the expected one.

    python scripts/fetch_model.py

BAAI/bge-small-en-v1.5, 133 MB, MIT licence. It needs nothing but the standard library.
"""

import hashlib
import sys
import urllib.request
from pathlib import Path

REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
SOURCE = f"https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/{REVISION}"
FILES = {
    "onnx/model.onnx": "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
    "vocab.txt": "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
}


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def main(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        path = folder / Path(name).name
        if path.exists() and digest(path) == expected:
            print(f"already here: {path}")
            continue
        partial = path.with_suffix(".partial")
        with urllib.request.urlopen(f"{SOURCE}/{name}", timeout=60) as answer:  # noqa: S310
            with partial.open("wb") as file:
                while chunk := answer.read(1 << 20):
                    file.write(chunk)
        if digest(partial) != expected:
            partial.unlink()
            sys.exit(f"{name} is not the file this project was written for")
        partial.rename(path)
        print(f"downloaded: {path}")


if __name__ == "__main__":
    default = Path(__file__).parents[1] / "models" / "bge-small-en-v1.5"
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else default)
