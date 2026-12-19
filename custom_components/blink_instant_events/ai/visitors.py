"""Recurring visitors (Pro): strangers' faces grouped by likeness, so an alert can say someone was here before.

Only fingerprints are kept (SFace's 128 numbers from Camera Vision, no pictures), in Home Assistant's storage,
and each visitor is forgotten VISITOR_DAYS after they were last seen. forget_visitors clears them all; naming a
visitor with "This is…" turns them into a known person and forgets the visitor.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import DOMAIN

SAME_VISITOR = 0.40  # SFace cosine; stricter than Camera Vision's 0.363: two strangers merged is worse than split
DUPLICATE = 0.95  # a fingerprint this close to one already kept adds nothing
KEEP_FEATURES = 10  # per visitor
VISITOR_DAYS = 30
MAX_VISITORS = 500  # the least recently seen go first


def _similarity(a: list[float], b: list[float]) -> float:
    """Cosine of two unit vectors."""
    return sum(x * y for x, y in zip(a, b, strict=True))


class Visitors:
    """The strangers seen in the last VISITOR_DAYS: {"next": n, "visitors": {id: {"features", "seen"}}}."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize; async_load before use."""
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.visitors")
        self.next = 1
        self.visitors: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        """What was kept."""
        data = await self._store.async_load() or {}
        self.next = data.get("next", 1)
        self.visitors = data.get("visitors", {})

    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"next": self.next, "visitors": self.visitors}, 5)

    def _match(self, feature: list[float]) -> str | None:
        # ponytail: plain Python over every kept fingerprint (up to 500 x 10 x 128); numpy if that ever shows up.
        best, score = None, SAME_VISITOR
        for visitor_id, visitor in self.visitors.items():
            if (similarity := max(_similarity(feature, kept) for kept in visitor["features"])) >= score:
                best, score = visitor_id, similarity
        return best

    def sighting(self, faces: list[tuple[list[float], int | None]], when: datetime) -> list[str]:
        """The visitor each stranger's face is, new ones made; the event counts once per visitor.

        Each face is (fingerprint, index of an earlier face in the list it was followed from, or None): a face
        that matches no visitor but was followed by position from one is the same stranger at another angle.
        """
        self._prune(when)
        ids: list[str] = []
        for feature, followed in faces:
            visitor_id = self._match(feature) or (ids[followed] if followed is not None else None)
            if visitor_id is None:
                visitor_id, self.next = str(self.next), self.next + 1
                self.visitors[visitor_id] = {"features": [], "seen": []}
            kept = self.visitors[visitor_id]["features"]
            if len(kept) < KEEP_FEATURES and all(_similarity(feature, k) < DUPLICATE for k in kept):
                kept.append(feature)
            ids.append(visitor_id)
        for visitor_id in dict.fromkeys(ids):
            self.visitors[visitor_id]["seen"].append(when.isoformat())
        if ids:
            self._save()
        return ids

    def describe(self, visitor_id: str) -> dict[str, Any]:
        """What a detection says about a visitor: their number, visits in VISITOR_DAYS, first visit."""
        seen = self.visitors[visitor_id]["seen"]
        return {"number": int(visitor_id), "seen": len(seen), "first_seen": seen[0]}

    def forget(self, visitor_id: str | None = None) -> int:
        """Forget one visitor, or all of them; how many were forgotten."""
        if visitor_id is None:
            count = len(self.visitors)
            self.visitors.clear()
        else:
            count = 1 if self.visitors.pop(visitor_id, None) else 0
        self._save()
        return count

    def _prune(self, now: datetime) -> None:
        cutoff = (now - timedelta(days=VISITOR_DAYS)).isoformat()
        for visitor_id, visitor in list(self.visitors.items()):
            visitor["seen"] = [when for when in visitor["seen"] if when >= cutoff]
            if not visitor["seen"]:
                del self.visitors[visitor_id]
        for visitor_id in sorted(self.visitors, key=lambda v: self.visitors[v]["seen"][-1])[:-MAX_VISITORS]:
            del self.visitors[visitor_id]
