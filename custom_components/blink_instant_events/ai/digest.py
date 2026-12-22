"""The daily digest (Pro): what the cameras saw in the last hours, in one message.

Read from the stored detections (kept 7 days), so it costs nothing until it's asked for.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.util import dt as dt_util


def _camera(row: dict[str, Any]) -> str:
    return f"{row.get('entry_id')}/{row['slug']}"


def package_arrivals(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detections where a package first shows up: a parcel left on the porch is seen again on every motion."""
    arrivals, had = [], {}
    for row in sorted(rows, key=lambda row: row["created_at"]):
        package = "package" in row["labels"]
        if package and not had.get(_camera(row)):
            arrivals.append(row)
        had[_camera(row)] = package
    return arrivals


def waiting_since(rows: list[dict[str, Any]]) -> str | None:
    """When the package one camera's newest detections show arrived; None once a detection shows none."""
    since = None
    for row in sorted(rows, key=lambda row: row["created_at"]):
        since = (since or row["created_at"]) if "package" in row["labels"] else None
    return since


def _clock(when: str, twelve_hour: bool) -> str:
    local = dt_util.as_local(datetime.fromisoformat(when))
    if not twelve_hour:
        return f"{local.hour}:{local.minute:02d}"
    return f"{local.hour % 12 or 12}:{local.minute:02d} {'am' if local.hour < 12 else 'pm'}"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def digest(rows: list[dict[str, Any]], since: datetime, twelve_hour: bool = True) -> dict[str, Any]:
    """{"message", "detections", "packages", "people", "unknown_visitors", "seen_before", "vehicles"} since `since`."""
    start = since.isoformat()
    recent = sorted((row for row in rows if row["created_at"] >= start), key=lambda row: row["created_at"])
    packages = [row for row in package_arrivals(rows) if row["created_at"] >= start]
    people: dict[str, str] = {}  # name -> last seen
    for row in recent:
        people.update(dict.fromkeys([*row["people"], *row.get("vehicles", [])], row["created_at"]))
    visitors: dict[int, int] = {}  # recurring visitor number -> visits in the last 30 days
    strangers = 0  # unknown faces with no visitor number (without Pro, or no fingerprint)
    for row in recent:
        known = row.get("visitors") or []
        visitors.update((visitor["number"], visitor["seen"]) for visitor in known)
        strangers += max(0, row["unknown_faces"] - len(known))
    unknown = len(visitors) + strangers
    seen_before = sum(1 for seen in visitors.values() if seen > 1)
    vehicles = sum(1 for row in recent if "vehicle" in row["labels"])

    parts = []
    if packages:
        times = ", ".join(_clock(row["created_at"], twelve_hour) for row in packages)
        parts.append(f"{_plural(len(packages), 'package')} ({times})")
    if people:
        parts.append(", ".join(f"{name} (last {_clock(when, twelve_hour)})" for name, when in people.items()))
    if unknown:
        parts.append(f"{_plural(unknown, 'unknown visitor')}" + (f", {seen_before} seen before" if seen_before else ""))
    if vehicles:
        parts.append(_plural(vehicles, "vehicle"))
    return {
        "message": ". ".join(parts) + "." if parts else "Nothing seen.",
        "detections": sum(1 for row in recent if row["labels"]),  # "Nothing found" isn't one
        "packages": [{"camera": row["camera"], "at": row["created_at"], "id": row["id"]} for row in packages],
        "people": [{"name": name, "last_seen": when} for name, when in people.items()],
        "unknown_visitors": unknown,
        "seen_before": seen_before,
        "vehicles": vehicles,
    }
