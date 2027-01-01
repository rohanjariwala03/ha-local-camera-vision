"""The blueprints in blueprints/: valid for Home Assistant, and they act on the right detections."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
import shutil

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

BLUEPRINTS = Path(__file__).parent.parent / "blueprints" / "automation" / "local_camera_vision"


@pytest.fixture
async def phone(hass: HomeAssistant) -> str:
    """A phone with the Home Assistant app, as a device the blueprints can notify."""
    entry = MockConfigEntry(domain="mobile_app", data={"device_name": "Phone", "webhook_id": "w"})
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("mobile_app", "phone")}, name="Phone"
    )
    return device.id


async def automation(hass: HomeAssistant, name: str, inputs: dict) -> None:
    folder = Path(hass.config.path("blueprints/automation/local_camera_vision"))
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(BLUEPRINTS / name, folder / name)
    config = {"automation": {"use_blueprint": {"path": f"local_camera_vision/{name}", "input": inputs}}}
    assert await async_setup_component(hass, "automation", config)
    await hass.async_block_till_done()
    [automation_id] = hass.states.async_entity_ids("automation")
    assert hass.states.get(automation_id).state == "on", f"{name} did not load"


async def answered(hass: HomeAssistant, notify: list) -> None:
    """Until the notification is sent and the run waits for the answer.

    Not async_block_till_done: the run waits (for hours) for an answer that may never come.
    """
    for _ in range(100):
        if notify:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)


def fire(hass: HomeAssistant, entity_id: str, **attributes: object) -> None:
    hass.states.async_set(entity_id, f"2026-11-11T12:00:0{len(attributes) % 10}", attributes)


async def test_who_is_at_the_door(hass: HomeAssistant, phone: str) -> None:
    """A doorbell detection notifies and speaks the sentence; motion detections don't."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    speak = async_mock_service(hass, "tts", "speak")
    hass.states.async_set("event.door", "2026-11-11T11:00:00")
    await automation(
        hass,
        "who_is_at_the_door.yaml",
        {"doorbell": "event.door", "phone": phone, "speakers": ["media_player.kitchen"], "voice": "tts.piper"},
    )
    seen = {"event_type": "detection", "camera": "Front Door", "image": "/api/x.jpg"}
    fire(hass, "event.door", **seen, doorbell=False, at_the_door=None)
    await hass.async_block_till_done()
    assert not notify
    not_them = async_mock_service(hass, "blink_instant_events", "not_this_person", response={"not_them": 1})
    detection = "c" * 24
    fire(
        hass,
        "event.door",
        **seen,
        doorbell=True,
        at_the_door="Rohan is at the door",
        people=["Rohan"],
        detection_id=detection,
        x=1,
    )
    await answered(hass, notify)
    assert notify[0].data["message"] == "Rohan is at the door"
    assert notify[0].data["data"]["image"] == "/api/x.jpg"
    assert speak[0].data["message"] == "Rohan is at the door"
    assert speak[0].data["media_player_entity_id"] == ["media_player.kitchen"]

    # It wasn't Rohan.
    [button] = notify[0].data["data"]["actions"]
    assert button == {"action": f"LCV_NOT_{detection}", "title": "Not Rohan"}
    hass.bus.async_fire("mobile_app_notification_action", {"action": button["action"]})
    await hass.async_block_till_done()
    assert [call.data for call in not_them] == [{"name": "Rohan", "detection": detection}]
    assert notify[1].data["message"] == "Noted: that face is not Rohan."


async def test_who_is_at_the_door_without_pro(hass: HomeAssistant, phone: str) -> None:
    """Without Pro there's no sentence and nothing to teach: it still says someone rang, with the picture."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    hass.states.async_set("event.door", "2026-11-11T11:00:00")
    await automation(hass, "who_is_at_the_door.yaml", {"doorbell": "event.door", "phone": phone})
    fire(
        hass,
        "event.door",
        event_type="detection",
        camera="Front Door",
        image="/api/x.jpg",
        doorbell=True,
        at_the_door=None,
        faces_to_teach=0,
        detection_id="c" * 24,
    )
    await hass.async_block_till_done()
    assert notify[0].data["message"] == "Someone rang the doorbell"
    assert notify[0].data["data"]["actions"] == []


async def test_person_alert_teaches_on_reply(hass: HomeAssistant, phone: str) -> None:
    """Quiet for family; a stranger's alert has a "This is…" reply that teaches the face."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    enroll = async_mock_service(hass, "blink_instant_events", "enroll_face", response={"name": "Alex"})
    hass.states.async_set("event.porch", "2026-11-11T11:00:00")
    await automation(hass, "person_alert.yaml", {"camera": "event.porch", "phone": phone})
    base = {"event_type": "detection", "camera": "Porch", "image": "/api/x.jpg", "labels": ["person"]}
    fire(hass, "event.porch", **base, known_only=True, summary="Rohan")
    await hass.async_block_till_done()
    assert not notify
    fire(hass, "event.porch", **base, known_only=False, summary="An unknown person", in_zone=False)  # the street
    await hass.async_block_till_done()
    assert not notify

    detection = "a" * 24
    fire(
        hass,
        "event.porch",
        **base,
        known_only=False,
        summary="An unknown person",
        faces_to_teach=1,
        detection_id=detection,
        x=1,
    )
    await answered(hass, notify)
    assert notify[0].data["message"] == "An unknown person"
    [button] = notify[0].data["data"]["actions"]
    assert (button["action"], button["behavior"]) == (f"LCV_TEACH_{detection}", "textInput")

    hass.bus.async_fire("mobile_app_notification_action", {"action": "LCV_TEACH_other", "reply_text": "Bob"})
    hass.bus.async_fire("mobile_app_notification_action", {"action": button["action"], "reply_text": " Alex "})
    await hass.async_block_till_done()
    assert [call.data for call in enroll] == [{"name": "Alex", "detection": detection}]
    assert notify[1].data["message"] == "Got it: that was Alex."


async def test_package_alert(hass: HomeAssistant, phone: str) -> None:
    """A detection with a package notifies, once per quiet period; one without doesn't."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    hass.states.async_set("event.porch", "2026-11-11T11:00:00")
    await automation(hass, "package_alert.yaml", {"camera": "event.porch", "phone": phone})
    base = {"event_type": "detection", "camera": "Porch", "image": "/api/x.jpg"}
    fire(hass, "event.porch", **base, labels=["person"], summary="A person")
    await hass.async_block_till_done()
    assert not notify

    fire(hass, "event.porch", **base, labels=["package", "person"], summary="A person and a package", x=1)
    await hass.async_block_till_done()
    assert [(call.data["title"], call.data["message"]) for call in notify] == [
        ("Porch: package", "A person and a package")
    ]
    fire(hass, "event.porch", **base, labels=["package"], summary="A package", x=1, y=2)  # still on the porch
    await hass.async_block_till_done()
    assert len(notify) == 1


@pytest.mark.parametrize(("camera", "reminded"), [("", 1), ("camera.porch", 0)])
async def test_package_reminder(hass: HomeAssistant, phone: str, camera: str, reminded: int) -> None:
    """After the wait, a reminder; with a camera, a fresh look first, and none if that shows the package gone."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    looked = []

    async def process_snapshot(call: ServiceCall) -> None:
        looked.append(call.data["camera"])
        hass.states.async_set("binary_sensor.porch_package_waiting", "off", {"since": None})  # it was taken

    hass.services.async_register("blink_instant_events", "process_snapshot", process_snapshot)
    hass.states.async_set("binary_sensor.porch_package_waiting", "off", {"since": None})
    inputs = {"waiting": "binary_sensor.porch_package_waiting", "phone": phone, "camera": camera}
    await automation(hass, "package_reminder.yaml", inputs)
    hass.states.async_set("binary_sensor.porch_package_waiting", "on", {"since": "2026-12-22T14:14:00-08:00"})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=2, seconds=1))
    await hass.async_block_till_done()
    assert looked == ([camera] if camera else [])
    assert [(call.data["title"], call.data["message"]) for call in notify] == [
        ("Camera: package still there", "Waiting since 2:14 PM.")
    ] * reminded


@pytest.mark.parametrize("expected_lingering_timers", [True])  # the time trigger waits for tomorrow
async def test_daily_digest(hass: HomeAssistant, phone: str) -> None:
    """At the set time, the digest's message on the phone; a quiet day sends nothing."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    answers = [{"detections": 0, "message": "Nothing seen."}, {"detections": 3, "message": "1 package (2:14 pm)."}]
    asked = []

    async def digest(call: ServiceCall) -> ServiceResponse:
        asked.append(call)
        return answers.pop(0)

    hass.services.async_register("blink_instant_events", "digest", digest, supports_response=SupportsResponse.ONLY)
    await automation(hass, "daily_digest.yaml", {"phone": phone, "at": "21:00:00"})
    nine = dt_util.now().replace(hour=21, minute=0, second=0, microsecond=0)
    for day in (1, 2):
        async_fire_time_changed(hass, nine + timedelta(days=day))
        await hass.async_block_till_done()
    assert [call.data["hours"] for call in asked] == [24, 24]
    assert [(call.data["title"], call.data["message"]) for call in notify] == [
        ("Today at your cameras", "1 package (2:14 pm).")
    ]


async def test_doorbell_on_tv(hass: HomeAssistant) -> None:
    """A press casts the camera; a detection doesn't."""
    show = async_mock_service(hass, "blink_instant_events", "show_on_tv")
    hass.states.async_set("event.door", "2026-11-11T11:00:00")
    await automation(
        hass, "doorbell_on_tv.yaml", {"doorbell": "event.door", "camera": "camera.front_door", "tv": "media_player.tv"}
    )
    fire(hass, "event.door", event_type="detection")
    fire(hass, "event.door", event_type="doorbell_press", x=1)
    await hass.async_block_till_done()
    assert [call.data for call in show] == [
        {"camera": "camera.front_door", "media_player": "media_player.tv", "duration": 60}
    ]


async def test_custom_alert(hass: HomeAssistant, phone: str) -> None:
    """A detection matching the alert notifies with the picture; "Not this" corrects the alert."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    not_this = async_mock_service(hass, "blink_instant_events", "not_this_alert", response={"min_score": 0.71})
    for camera in ("event.drive", "event.porch"):
        hass.states.async_set(camera, "2026-11-11T11:00:00")
    await automation(
        hass, "custom_alert.yaml", {"cameras": ["event.drive", "event.porch"], "alert": "Bins out", "phone": phone}
    )
    base = {"event_type": "detection", "camera": "Drive", "image": "/api/x.jpg", "summary": "Nothing found"}
    fire(hass, "event.drive", **base, alerts=["Ladder"])
    await hass.async_block_till_done()
    assert not notify

    detection = "d" * 24
    fire(hass, "event.drive", **base, alerts=["Bins out"], detection_id=detection, x=1)
    await answered(hass, notify)
    assert (notify[0].data["title"], notify[0].data["data"]["image"]) == ("Drive: Bins out", "/api/x.jpg")
    [button] = notify[0].data["data"]["actions"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": button["action"]})
    await hass.async_block_till_done()
    assert [call.data for call in not_this] == [{"name": "Bins out", "detection": detection}]
    assert notify[1].data["message"] == "Noted: Bins out now needs a score of 0.71."


async def test_lingering(hass: HomeAssistant, phone: str) -> None:
    """Someone in view long enough notifies once per stay."""
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    hass.states.async_set("event.porch", "2026-11-11T11:00:00")
    await automation(hass, "lingering.yaml", {"cameras": ["event.porch"], "minutes": 2, "phone": phone})
    since = (dt_util.utcnow() - timedelta(minutes=3)).isoformat()
    base = {"event_type": "detection", "camera": "Porch", "image": "/api/x.jpg", "summary": "An unknown person"}
    fire(hass, "event.porch", **base, lingering=60, lingering_since=since)
    await hass.async_block_till_done()
    assert not notify

    fire(hass, "event.porch", **base, lingering=180, lingering_since=since, x=1)
    await hass.async_block_till_done()
    assert notify[0].data["title"] == "Porch: someone lingering"
    assert notify[0].data["message"] == "An unknown person, there for 3 minutes."
    fire(hass, "event.porch", **base, lingering=240, lingering_since=since, x=1, y=2)
    await hass.async_block_till_done()
    assert len(notify) == 1  # the same stay
    later = dt_util.utcnow().isoformat()
    fire(hass, "event.porch", **base, lingering=200, lingering_since=later, x=1, y=2, z=3)
    await hass.async_block_till_done()
    assert len(notify) == 2  # a new one
