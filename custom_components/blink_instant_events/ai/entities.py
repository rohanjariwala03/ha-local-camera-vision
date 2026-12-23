"""Per-camera detection entities every provider adds: who or what was seen, as sensors automations can use.

Binary sensors turn on when a detection shows their kind and off HOLD_SECONDS later; the sensor and image
show the newest detection. They read the shared pipeline, so they look the same for Blink and local cameras.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.components.image import ImageEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from ..const import SIGNAL_ALERTS, SIGNAL_DETECTION
from ..pro import is_pro
from .alerts import matched_since
from .digest import waiting_since
from .pipeline import PUBLIC, get_pipeline

HOLD_SECONDS = 60


def _person_unrecognized(row: dict[str, Any]) -> bool:
    """An unknown face, or a person whose face nobody could match (seen from behind counts)."""
    if row.get("identity") == "unknown":
        return True
    return "person" in row["labels"] and not row["people"] and not row.get("uncertain")


KINDS: dict[str, Callable[[dict[str, Any]], bool]] = {
    "person": lambda row: "person" in row["labels"],
    "known_person": lambda row: bool(row["people"]),
    "unknown_person": _person_unrecognized,
    "uncertain_person": lambda row: bool(row.get("uncertain")),
    "vehicle": lambda row: "vehicle" in row["labels"],
    "pet": lambda row: "pet" in row["labels"],
    "package": lambda row: "package" in row["labels"],
    "known_vehicle": lambda row: bool(row.get("vehicles")),
}
PRO_KINDS = {"package", "known_vehicle"}
PERSON_KINDS = {"person", "known_person", "unknown_person", "uncertain_person"}


@dataclass(frozen=True, slots=True)
class Target:
    """Whose detections, and which device the entities belong to."""

    entry_id: str
    slug: str
    unique_prefix: str
    device_info: DeviceInfo


def detection_binary_sensors(hass: HomeAssistant, target: Target) -> list[BinarySensorEntity]:
    """person, known_person, unknown_person, uncertain_person, vehicle, pet and (Pro) package and package
    waiting for one camera.

    Gaining or losing Pro reloads every entry (pro.async_watch), which adds or drops the Pro ones.
    """
    pro = is_pro(hass)
    sensors: list[BinarySensorEntity] = [
        DetectionBinarySensor(target, kind) for kind in KINDS if pro or kind not in PRO_KINDS
    ]
    return [*sensors, PackageWaiting(target)] if pro else sensors


class DetectionEntity(Entity):
    """Follows the camera's newest detection."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, target: Target, key: str) -> None:
        """Initialize."""
        self._target = target
        self._attr_translation_key = key
        self._attr_unique_id = f"{target.unique_prefix}_{key}"
        self._attr_device_info = target.device_info

    @property
    def _row(self) -> dict[str, Any] | None:
        return get_pipeline(self.hass).latest(self._target.entry_id, self._target.slug)

    async def async_added_to_hass(self) -> None:
        """Follow new detections."""
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_DETECTION.format(self._target.entry_id), self._on_signal)
        )

    @callback
    def _on_signal(self, slug: str) -> None:
        if slug == self._target.slug:
            self._on_detection()

    @callback
    def _on_detection(self) -> None:
        self.async_write_ha_state()


class DetectionBinarySensor(DetectionEntity, BinarySensorEntity):
    """On for HOLD_SECONDS after a detection of this kind."""

    def __init__(self, target: Target, kind: str) -> None:
        """Initialize."""
        super().__init__(target, kind)
        self._kind = kind
        self._off: CALLBACK_TYPE | None = None
        if kind in PERSON_KINDS:
            self._attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    async def async_added_to_hass(self) -> None:
        """Follow detections; drop the pending off-switch on removal."""
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel)

    @property
    def is_on(self) -> bool:
        """The newest detection is recent and shows this kind."""
        row = self._row
        if row is None or not KINDS[self._kind](row):
            return False
        analyzed = dt_util.parse_datetime(row["analyzed_at"])
        return analyzed is not None and (dt_util.utcnow() - analyzed).total_seconds() < HOLD_SECONDS

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """What the detection said."""
        row = self._row
        if row is None:
            return None
        return {
            "summary": row["summary"],
            "people": row["people"],
            "confidence": row.get("confidence"),
            "detection_id": row["id"],
        }

    @callback
    def _on_detection(self) -> None:
        self._cancel()
        self._off = async_call_later(self.hass, HOLD_SECONDS, self._expire)
        self.async_write_ha_state()

    @callback
    def _expire(self, _now: datetime) -> None:
        self._off = None
        self.async_write_ha_state()

    @callback
    def _cancel(self) -> None:
        if self._off:
            self._off()
            self._off = None


class PackageWaiting(DetectionEntity, BinarySensorEntity):
    """On from a package showing up until a later detection on this camera shows none (Pro).

    ponytail: it only knows what detections saw, and cameras only look after motion; a parcel taken without
    a detection afterwards keeps it on until the next one.
    """

    def __init__(self, target: Target) -> None:
        """Initialize."""
        super().__init__(target, "package_waiting")

    @property
    def _since(self) -> str | None:
        return waiting_since(_camera_rows(self.hass, self._target))

    @property
    def is_on(self) -> bool:
        """A package is still there, as far as the last detection could tell."""
        return self._since is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Since when."""
        return {"since": self._since}


def _camera_rows(hass: HomeAssistant, target: Target) -> list[dict[str, Any]]:
    entry_id, slug = target.entry_id, target.slug
    rows = get_pipeline(hass).rows.values()
    return [row for row in rows if row["slug"] == slug and row.get("entry_id", entry_id) == entry_id]


class AlertSensor(DetectionEntity, BinarySensorEntity):
    """On while this camera's newest detections match a custom alert (Pro), like Package waiting."""

    def __init__(self, target: Target, key: str, name: str) -> None:
        """Initialize."""
        super().__init__(target, f"alert_{key}")
        self._attr_translation_key = None
        self._attr_name = name
        self.alert_name = name

    @property
    def _since(self) -> str | None:
        return matched_since(_camera_rows(self.hass, self._target), self.alert_name)

    @property
    def is_on(self) -> bool:
        """The newest detection matched."""
        return self._since is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Since when, and the alert's sentence."""
        alert = next((a for a in get_pipeline(self.hass).alerts.alerts.values() if a["name"] == self.alert_name), {})
        return {"since": self._since, "sentence": alert.get("sentence")}


async def async_add_alert_sensors(
    hass: HomeAssistant, entry: ConfigEntry, targets: list[Target], add: AddConfigEntryEntitiesCallback
) -> None:
    """An AlertSensor per custom alert and camera it watches (Pro); alerts set later add or drop theirs at once."""
    if not is_pro(hass):
        return
    pipeline = get_pipeline(hass)
    await pipeline.async_load()
    sensors: dict[tuple[str, str], AlertSensor] = {}  # (alert key, camera) -> its sensor

    @callback
    def update() -> None:
        alerts = pipeline.alerts
        for (key, camera), sensor in list(sensors.items()):
            gone = not alerts.covers(key, camera) or alerts.alerts[key]["name"] != sensor.alert_name
            if gone:
                del sensors[(key, camera)]
                if sensor.entity_id and er.async_get(hass).async_get(sensor.entity_id):
                    er.async_get(hass).async_remove(sensor.entity_id)
        new = []
        for key, alert in alerts.alerts.items():
            for target in targets:
                camera = f"{target.entry_id}/{target.slug}"
                if alerts.covers(key, camera) and (key, camera) not in sensors:
                    sensors[(key, camera)] = AlertSensor(target, key, alert["name"])
                    new.append(sensors[(key, camera)])
        if new:
            add(new)

    update()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_ALERTS, update))


class LastDetectionSensor(DetectionEntity, SensorEntity):
    """The newest detection's sentence ("Rohan and a vehicle"), with everything it is made of."""

    def __init__(self, target: Target) -> None:
        """Initialize."""
        super().__init__(target, "last_detection")

    @property
    def native_value(self) -> str | None:
        """The summary."""
        row = self._row
        return row["summary"][:255] if row else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The parts of the summary, and when."""
        row = self._row
        if row is None:
            return None
        return {k: row.get(k) for k in PUBLIC} | {
            "detection_id": row["id"],
            "created_at": row["created_at"],
            "provider": row.get("provider"),
            "location": row.get("location"),
        }


class DetectionImage(DetectionEntity, ImageEntity):
    """The best frame of the newest detection, boxes drawn."""

    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, target: Target) -> None:
        """Initialize."""
        DetectionEntity.__init__(self, target, "last_detection")
        ImageEntity.__init__(self, hass)

    @property
    def available(self) -> bool:
        """Once there is something to show."""
        return self._row is not None

    @property
    def image_last_updated(self) -> datetime | None:
        """When the event happened."""
        row = self._row
        return dt_util.parse_datetime(row["created_at"]) if row else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The summary and what it is made of."""
        row = self._row
        return None if row is None else {k: row.get(k) for k in PUBLIC} | {"detection_id": row["id"]}

    @callback
    def _on_detection(self) -> None:
        self._attr_image_last_updated = self.image_last_updated
        self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        """The annotated frame."""
        row = self._row
        if row is None:
            return None
        path = get_pipeline(self.hass).image_path(row["id"])
        return await self.hass.async_add_executor_job(lambda: path.read_bytes() if path.is_file() else None)


VISIT = timedelta(minutes=1)  # how long a visit lasts on the calendar; a detection is one moment


def visit(row: dict[str, Any]) -> CalendarEvent:
    """One person detection as a calendar event: who, where, and whether they rang."""
    start = dt_util.parse_datetime(row["created_at"]) or dt_util.utcnow()
    return CalendarEvent(
        start=start,
        end=start + VISIT,
        summary=row["summary"],
        description=row.get("at_the_door") or None,
        location=row.get("camera"),
        uid=row["id"],
    )


class VisitorCalendar(DetectionEntity, CalendarEntity):
    """Who came when, on Home Assistant's calendar: every detection with a person in it (the last 7 days)."""

    def __init__(self, target: Target) -> None:
        """Initialize."""
        super().__init__(target, "visitors")

    def _visits(self) -> list[dict[str, Any]]:
        target = self._target
        return sorted(
            (
                row
                for row in get_pipeline(self.hass).rows.values()
                if row["slug"] == target.slug
                and row.get("entry_id", target.entry_id) == target.entry_id
                and "person" in row["labels"]
            ),
            key=lambda row: row["created_at"],
        )

    @property
    def event(self) -> CalendarEvent | None:
        """The newest visit (the calendar is on for a minute after it)."""
        visits = self._visits()
        return visit(visits[-1]) if visits else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Visits in the range."""
        return [event for row in self._visits() if start_date < (event := visit(row)).end and event.start < end_date]
