"""Search: Camera Vision's packed vectors, one per detection, ranked by likeness to the words."""

from __future__ import annotations

import math

from custom_components.blink_instant_events.ai.search import mean_vector, pack, rank, unpack


def unit(*values: float) -> list[float]:
    vector = [*values, *[0.0] * (512 - len(values))]
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector]


def test_vectors() -> None:
    """float16 round trip; the mean of frames is unit length; nothing without frames."""
    vector = unit(1, 2, 3)
    assert all(abs(a - b) < 1e-3 for a, b in zip(unpack(pack(vector)), vector, strict=True))
    mean = unpack(mean_vector([pack(unit(1, 0)), pack(unit(0, 1))]))
    assert abs(mean[0] - math.sqrt(0.5)) < 1e-3 and abs(sum(x * x for x in mean) - 1) < 1e-2
    assert mean_vector([]) is None
    assert mean_vector([pack([1.0, 2.0])]) is None  # not CLIP's 512


def test_rank() -> None:
    """Best first, at most `limit`, none under `min_score`; detections without a vector are skipped."""
    rows = [
        {"id": "far", "clip": pack(unit(0, 1))},
        {"id": "close", "clip": pack(unit(1, 0.2))},
        {"id": "closer", "clip": pack(unit(1, 0.1))},
        {"id": "old"},
    ]
    query = unit(1)
    assert [row["id"] for _score, row in rank(query, rows, 5)] == ["closer", "close"]
    assert [row["id"] for _score, row in rank(query, rows, 1)] == ["closer"]
    assert rank(query, rows, 5, min_score=0.999) == []
