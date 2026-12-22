"""Search detections in plain words (Pro): "a delivery", "a red car", "someone with a dog".

Each detection keeps one CLIP vector (the mean of its frames' vectors from Camera Vision, as 512 float16 in
base64, about 1.4 KB); a search asks Camera Vision for the sentence's vector and ranks detections by cosine.
"""

from __future__ import annotations

import base64
import math
import struct
from typing import Any

DIMENSIONS = 512
MIN_SCORE = 0.2  # CLIP ViT-B/32 picture-sentence cosine: unrelated pairs sit around 0.1-0.2, matches 0.25+


def unpack(packed: str) -> list[float]:
    """Camera Vision's base64 little-endian float16 vector."""
    data = base64.b64decode(packed)
    return list(struct.unpack(f"<{len(data) // 2}e", data))


def pack(vector: list[float]) -> str:
    """The same encoding back."""
    return base64.b64encode(struct.pack(f"<{len(vector)}e", *vector)).decode()


def mean_vector(packed: list[str]) -> str | None:
    """One unit vector for a detection's frames (None without any).

    ponytail: the mean of the frames; something in only one of ten frames counts for less. Keep every frame's
    vector if searches miss brief things.
    """
    vectors = [unpack(p) for p in packed]
    vectors = [v for v in vectors if len(v) == DIMENSIONS]
    if not vectors:
        return None
    total = [sum(column) for column in zip(*vectors, strict=True)]
    norm = math.sqrt(sum(x * x for x in total)) or 1.0
    return pack([x / norm for x in total])


def rank(
    query: list[float], rows: list[dict[str, Any]], limit: int, min_score: float = MIN_SCORE
) -> list[tuple[float, dict[str, Any]]]:
    """The best `limit` rows at least `min_score` like the query, best first.

    ponytail: plain Python over every stored detection (at most 1000 x 512); numpy if it ever shows up.
    """
    scored = []
    for row in rows:
        if packed := row.get("clip"):
            vector = unpack(packed)
            if len(vector) == len(query):
                score = sum(a * b for a, b in zip(query, vector, strict=True))
                if score >= min_score:
                    scored.append((round(score, 3), row))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[:limit]
