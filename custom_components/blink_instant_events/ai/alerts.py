"""Custom alerts in plain words (Pro): "garbage bins at the curb", "the garage door is open", "a ladder".

Each detection already keeps a CLIP vector (search uses it). An alert is a sentence; a detection matches when
CLIP finds the sentence likelier than its rivals: the alert's own "instead" sentences and a few plain scene
descriptions ("a driveway", "a front door"...). A bare similarity score barely tells a match (0.25) from a
miss (0.21); the rivals spread them to about 0.7 against 0.05. Vectors are fetched once, when the alert is set.
"""

from __future__ import annotations

import math
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import DOMAIN
from .search import unpack

# What a camera usually sees. A rival this close to the alert's own sentence is dropped ("a person" can't
# compete with "a person at the door"), so no alert has to beat itself.
SCENES = (
    "a driveway",
    "a street",
    "a front yard",
    "a front door",
    "a porch",
    "a backyard",
    "a parked car",
    "a person",
    "a house",
    "a blurry picture",
    "a dark picture at night",
    "a garage",
)
CLOSE = 0.85  # sentence-sentence cosine above which a scene is too like the alert to be its rival
SCALE = 100.0  # CLIP's logit scale
MIN_SCORE = 0.5  # the alert's sentence at least as likely as all rivals together
NOT_THIS_MARGIN = 0.05  # "not this" raises the bar this far past the wrong detection's score


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def rivals(sentence: list[float], scenes: list[list[float]]) -> list[list[float]]:
    """The scenes that may compete with the sentence."""
    return [scene for scene in scenes if _dot(sentence, scene) < CLOSE]


def score(image: list[float], vectors: list[list[float]]) -> float:
    """How likely CLIP finds the first sentence among them all for this picture (0-1)."""
    logits = [SCALE * _dot(image, vector) for vector in vectors]
    top = max(logits)
    odds = [math.exp(logit - top) for logit in logits]
    return odds[0] / sum(odds)


class Alerts:
    """{key: {"name", "sentence", "instead", "cameras", "min_score", "vectors"}}; vectors[0] is the sentence."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize; async_load before use."""
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.alerts")
        self.alerts: dict[str, dict[str, Any]] = {}
        self._vectors: dict[str, list[list[float]]] = {}

    async def async_load(self) -> None:
        """What was kept."""
        self.alerts = (await self._store.async_load() or {}).get("alerts", {})
        self._vectors = {key: [unpack(v) for v in alert["vectors"]] for key, alert in self.alerts.items()}

    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"alerts": self.alerts}, 1)

    def set(self, key: str, alert: dict[str, Any] | None) -> None:
        """Add or replace an alert, or remove it (None)."""
        if alert:
            self.alerts[key] = alert
            self._vectors[key] = [unpack(v) for v in alert["vectors"]]
        else:
            self.alerts.pop(key, None)
            self._vectors.pop(key, None)
        self._save()

    def covers(self, key: str, camera: str) -> bool:
        """Whether the alert watches this camera ("<entry id>/<slug>"); no cameras means all of them."""
        alert = self.alerts.get(key)
        return alert is not None and (not alert["cameras"] or camera in alert["cameras"])

    def score(self, key: str, image: list[float]) -> float:
        """The alert's score for a picture's vector."""
        return score(image, self._vectors[key])

    def check(self, packed: str, camera: str) -> list[str]:
        """The names of the alerts a detection's vector matches."""
        image = unpack(packed)
        return [
            alert["name"]
            for key, alert in self.alerts.items()
            if self.covers(key, camera)
            and len(image) == len(self._vectors[key][0])
            and self.score(key, image) >= alert["min_score"]
        ]

    def not_this(self, key: str, image: list[float]) -> float:
        """Raise the alert's bar past this picture's score; the new bar."""
        alert = self.alerts[key]
        alert["min_score"] = round(min(0.99, max(alert["min_score"], self.score(key, image) + NOT_THIS_MARGIN)), 3)
        self._save()
        return alert["min_score"]

    def listing(self) -> list[dict[str, Any]]:
        """Every alert, without its vectors."""
        return [{k: v for k, v in alert.items() if k != "vectors"} for alert in self.alerts.values()]


def matched_since(rows: list[dict[str, Any]], name: str) -> str | None:
    """When the alert started matching one camera's newest detections without a break; None if the newest doesn't."""
    since = None
    for row in sorted(rows, key=lambda row: row["created_at"]):
        since = (since or row["created_at"]) if name in (row.get("alerts") or []) else None
    return since
