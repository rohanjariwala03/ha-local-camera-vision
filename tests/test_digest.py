"""The daily digest: packages counted once while they sit there, people's last time, strangers once each."""

from __future__ import annotations

from datetime import datetime, timedelta

from custom_components.blink_instant_events.ai.digest import digest, lingering_since, package_arrivals, waiting_since
from homeassistant.util import dt as dt_util

NOW = datetime(2026, 12, 22, 21, 0, tzinfo=dt_util.UTC)


def row(minutes_ago: int, slug: str = "porch", labels: tuple = (), people: tuple = (), **extra: object) -> dict:
    created = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    return {
        "id": f"{slug}{minutes_ago}",
        "entry_id": "e",
        "slug": slug,
        "camera": slug.title(),
        "created_at": created,
        "labels": list(labels),
        "people": list(people),
        "unknown_faces": 0,
        "visitors": [],
    } | extra


def test_digest() -> None:
    dt_util.set_default_time_zone(dt_util.UTC)
    rows = [
        row(2000, labels=("package",)),  # yesterday's parcel, still there this morning: not new today
        row(600, labels=("package",)),
        row(500, labels=("person",)),  # picked up
        row(400, labels=("package", "person")),  # a new delivery
        row(300, labels=("package",)),  # still there
        row(200, slug="drive", labels=("package",)),  # another camera's first
        row(390, slug="door", labels=("person",), people=("Alex",)),
        row(60, slug="door", labels=("person",), people=("Alex",)),
        row(100, slug="door", labels=("person",), unknown_faces=1, visitors=[{"number": 7, "seen": 3}]),
        row(90, slug="door", labels=("person",), unknown_faces=1, visitors=[{"number": 7, "seen": 4}]),
        # two strangers, one with no fingerprint
        row(80, slug="door", labels=("person",), unknown_faces=2, visitors=[{"number": 8, "seen": 1}]),
        row(70, slug="drive", labels=("vehicle",)),
        row(50, slug="drive"),  # "Nothing found": no detection
    ]
    assert [r["id"] for r in package_arrivals(rows)] == ["porch2000", "porch400", "drive200"]
    answer = digest(rows, NOW - timedelta(hours=24))
    assert answer["message"] == (
        "2 packages (2:20 pm, 5:40 pm). Alex (last 8:00 pm). 3 unknown visitors, 1 seen before. 1 vehicle."
    )
    assert digest(rows, NOW - timedelta(hours=24), twelve_hour=False)["message"].startswith("2 packages (14:20,")
    assert (answer["detections"], answer["vehicles"], answer["seen_before"]) == (11, 1, 1)
    assert digest(rows, NOW)["message"] == "Nothing seen."


def test_waiting_since() -> None:
    """From the first sighting of a package until a detection without one."""
    rows = [row(300, labels=("package",)), row(200, labels=("package", "person")), row(100, labels=("package",))]
    assert waiting_since(rows) == rows[0]["created_at"]
    assert waiting_since([*rows, row(50, labels=("person",))]) is None
    assert waiting_since([*rows, row(50), row(40, labels=("package",))]) == row(40)["created_at"]
    assert waiting_since([]) is None


def test_lingering_since() -> None:
    """A stay runs back through this camera's detections of a person, until a gap or an empty one."""
    person = ("person",)
    rows = [
        row(20, labels=person),  # before the gap
        row(14, labels=person),
        row(13, labels=()),  # nobody: the stay before ends here
        row(12, labels=person),
        row(11, labels=person, in_zone=False),  # outside an alert-only zone: not there
        row(10, labels=person),
        row(9, slug="drive", labels=()),  # another camera: no matter
        row(8, labels=person),
        row(7, labels=person, in_zone=True),
    ]
    assert lingering_since(rows, rows[-1]) == rows[5]["created_at"]
    assert lingering_since(rows, rows[3]) == rows[3]["created_at"]
    assert lingering_since(rows, rows[1]) == rows[1]["created_at"]  # 6 minutes from the one before
    assert lingering_since(rows, rows[2]) is None
    assert lingering_since(rows, rows[4]) is None
