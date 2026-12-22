"""Known vehicles by number plate (Pro): "Alex's car" instead of "a vehicle".

Plates are only read once at least one vehicle is named, and only matches are kept: a stranger's plate is
never stored. The names live in Home Assistant's storage.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..const import DOMAIN

MIN_FUZZY = 5  # plates at least this long may be one character off (a reader's 0/O, 8/B)


def normalize(plate: str) -> str:
    """Letters and digits only, upper case: "hb-ab 123" and "HBAB123" are one plate."""
    return "".join(char for char in plate.upper() if char.isalnum())


def distance(a: str, b: str) -> int:
    """Edits (insert, delete, replace) between two short strings."""
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def matches(readings: list[str], vehicles: dict[str, str]) -> list[str]:
    """The names of the known vehicles any reading is, in the order they were named.

    ponytail: one character off counts for plates of MIN_FUZZY or more, so two known plates one character
    apart can be told apart only when read exactly. Per-character odds from the reader if that bites.
    """
    found = []
    for plate, name in vehicles.items():
        allowed = 1 if len(plate) >= MIN_FUZZY else 0
        if any(distance(normalize(reading), plate) <= allowed for reading in readings) and name not in found:
            found.append(name)
    return found


class Vehicles:
    """Named vehicles: {normalized plate: name}."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize; async_load before use."""
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.vehicles")
        self.plates: dict[str, str] = {}

    async def async_load(self) -> None:
        """What was kept."""
        self.plates = (await self._store.async_load() or {}).get("plates", {})

    def set(self, plate: str, name: str | None) -> None:
        """Name a plate, or forget it (None)."""
        if name:
            self.plates[normalize(plate)] = name
        else:
            self.plates.pop(normalize(plate), None)
        self._store.async_delay_save(lambda: {"plates": self.plates}, 1)

    def listing(self) -> list[dict[str, str]]:
        """Every named vehicle."""
        return [{"plate": plate, "name": name} for plate, name in self.plates.items()]
