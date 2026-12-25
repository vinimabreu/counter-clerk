"""Write db/manuals/vectors.json again. Run it after changing a manual.

PYTHONPATH=src python scripts/embed_manuals.py
"""

from pathlib import Path

from counterclerk.embed import Embedder
from counterclerk.manuals import write_vectors

if __name__ == "__main__":
    write_vectors(Path(__file__).parents[1] / "db" / "manuals", Embedder().passage)
