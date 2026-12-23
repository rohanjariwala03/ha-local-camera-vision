"""Pro: who has it, what Gumroad is asked, and what stays out of reach without it."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
import io
import json
from unittest.mock import MagicMock, patch

from aiohttp import ClientError
from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.blink_instant_events.ai.search import pack
from custom_components.blink_instant_events.const import (
    CONF_PRO,
    CONF_PRO_KEY,
    CONF_PROVIDER,
    CONF_VISION_URL,
    DOMAIN,
    PROVIDER_CAMERA,
)
from custom_components.blink_instant_events.pro import VERIFY_URL, async_watch, is_pro
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .test_vision import JSON, STRANGER, VISION

SOLD = {"success": True, "purchase": {"refunded": False, "chargebacked": False}}


@pytest.fixture
def launched() -> Generator[None]:
    """Pro exists, and entries the tests make now were set up after it."""
    with patch("custom_components.blink_instant_events.pro.PRO_LAUNCH", dt_util.utcnow() - timedelta(days=1)):
        yield


def camera_entry(hass: HomeAssistant, **kwargs: object) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_PROVIDER: PROVIDER_CAMERA}, **kwargs)
    entry.add_to_hass(hass)
    return entry


@pytest.mark.usefixtures("launched")
async def test_who_is_pro(hass: HomeAssistant) -> None:
    """Any entry from before the launch, or any entry holding a key Gumroad accepted."""
    camera_entry(hass)
    assert not is_pro(hass)
    camera_entry(hass, options={CONF_PRO_KEY: "K", CONF_PRO: {"valid": False, "checked": 0}})
    assert not is_pro(hass)
    camera_entry(hass, options={CONF_PRO_KEY: "K", CONF_PRO: {"valid": True, "checked": 0}})
    assert is_pro(hass)


@pytest.mark.usefixtures("launched")
async def test_set_up_before_pro_keeps_everything(hass: HomeAssistant) -> None:
    """An entry stored before Home Assistant had created_at reads as 1970: grandfathered too."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_PROVIDER: PROVIDER_CAMERA})
    object.__setattr__(entry, "created_at", dt_util.utc_from_timestamp(0))
    entry.add_to_hass(hass)
    camera_entry(hass)
    assert is_pro(hass)


@pytest.mark.usefixtures("launched")
async def test_key_in_options(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Checked once when entered, with only the product and the key; refused, or Gumroad down, shows an error."""
    entry = camera_entry(hass)

    async def submit(key: str) -> dict:
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        return await hass.config_entries.options.async_configure(
            flow["flow_id"], {"motion": "binary_sensor.door_motion", "frames": 5, "cooldown": 30, CONF_PRO_KEY: key}
        )

    aioclient_mock.post(VERIFY_URL, exc=ClientError())
    assert (await submit("KEY"))["errors"] == {"base": "pro_unreachable"}
    aioclient_mock.clear_requests()
    aioclient_mock.post(VERIFY_URL, json={"success": True, "purchase": {"refunded": True}})
    assert (await submit("KEY"))["errors"] == {"base": "pro_invalid"}
    aioclient_mock.clear_requests()
    aioclient_mock.post(VERIFY_URL, status=404, json={"success": False, "message": "That license does not exist"})
    assert (await submit("NOPE"))["errors"] == {"base": "pro_invalid"}
    assert not is_pro(hass)

    aioclient_mock.clear_requests()
    aioclient_mock.post(VERIFY_URL, json=SOLD)
    assert (await submit(" KEY "))["type"] == "create_entry"
    assert aioclient_mock.mock_calls[0][2] == {
        "product_id": aioclient_mock.mock_calls[0][2]["product_id"],
        "license_key": "KEY",
        "increment_uses_count": "false",
    }
    assert entry.options[CONF_PRO_KEY] == "KEY" and entry.options[CONF_PRO]["valid"]
    assert is_pro(hass)
    assert (await submit("KEY"))["type"] == "create_entry"
    assert aioclient_mock.call_count == 1  # an unchanged key isn't checked again


@pytest.mark.usefixtures("launched")
async def test_monthly_recheck(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Gumroad down keeps the last answer; a refund found later ends Pro."""
    entry = camera_entry(hass, options={CONF_PRO_KEY: "KEY", CONF_PRO: {"valid": True, "checked": 0}})
    aioclient_mock.post(VERIFY_URL, status=503, text="down")
    async_watch(hass, entry)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1
    assert entry.options[CONF_PRO] == {"valid": True, "checked": 0}
    assert is_pro(hass)

    aioclient_mock.clear_requests()
    aioclient_mock.post(VERIFY_URL, json={"success": True, "purchase": {"chargebacked": True}})
    async_watch(hass, entry)
    await hass.async_block_till_done()
    assert not entry.options[CONF_PRO]["valid"]
    assert not is_pro(hass)

    async_watch(hass, entry)  # checked just now: not again for 30 days
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1
    await entry._async_process_on_unload(hass)  # noqa: SLF001 - the timers async_watch started


@pytest.mark.usefixtures("launched")
async def test_free_install(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    hass_client,
) -> None:
    """Free: 2 known people, no teaching from a detection, no doorbell sentence, no visitors calendar, no packages.

    Entering a key reloads everything, and the calendars and package sensors appear.
    """
    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(f"{VISION}/analyze", json=STRANGER)
    people = {"people": [{"name": "Rohan", "photos": 2}, {"name": "Priya", "photos": 1}]}
    aioclient_mock.get(f"{VISION}/people", json=people, headers=JSON)
    aioclient_mock.post(f"{VISION}/people/rohan", json={"name": "Rohan", "photos": 3}, headers=JSON)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("calendar.backyard_visitors") is None
    assert hass.states.get("binary_sensor.backyard_package") is None
    assert hass.states.get("binary_sensor.backyard_pet") is not None

    picture = io.BytesIO()
    Image.new("RGB", (640, 360), "gray").save(picture, "JPEG")
    vision = config_entry.runtime_data.vision
    source = vision.source(mock_blink.cameras["Backyard"])
    row = await vision.pipeline.async_analyze(source, "a" * 24, [picture.getvalue()], dt_util.utcnow(), doorbell=True)
    assert (row["at_the_door"], row["faces_to_teach"]) == (None, 0)
    assert all(not call[1].query for call in aioclient_mock.mock_calls if call[1].path == "/analyze")  # no CLIP

    async def enroll(**data: object) -> object:
        return await hass.services.async_call(DOMAIN, "enroll_face", data, blocking=True, return_response=True)

    with pytest.raises(ServiceValidationError) as err:
        await enroll(name="Alex", detection="a" * 24)
    assert err.value.translation_key == "pro_teach"
    with pytest.raises(ServiceValidationError) as err:
        await enroll(name="Alex", file="/media/alex.jpg")
    assert err.value.translation_key == "pro_people"
    client = await hass_client()  # the app's API too: a third person needs Pro, another photo of one doesn't
    assert (await client.post("/api/blink_instant_events/people/Alex", data=b"\xff\xd8jpeg")).status == 402
    assert (await client.post("/api/blink_instant_events/people/rohan", data=b"\xff\xd8jpeg")).status == 200
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "digest", {}, blocking=True, return_response=True)
    assert err.value.translation_key == "pro_digest"
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "search", {"query": "a car"}, blocking=True, return_response=True)
    assert err.value.translation_key == "pro_search"
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "name_vehicle", {"plate": "AB1", "name": "Car"}, blocking=True)
    assert err.value.translation_key == "pro_vehicles"
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "add_alert", {"name": "Bins", "sentence": "bins"}, blocking=True)
    assert err.value.translation_key == "pro_alerts"
    hass.states.async_set("camera.porch", "idle")
    with patch(
        "custom_components.blink_instant_events.ai.services.async_get_image",
        return_value=MagicMock(content=picture.getvalue()),
    ):
        assert await enroll(name="rohan", camera="camera.porch") == {"name": "Rohan", "photos": 3}

    aioclient_mock.post(VERIFY_URL, json=SOLD)
    flow = await hass.config_entries.options.async_init(config_entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "settings"})
    await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {"snapshot_after_motion": False, "live_look": False, "live_max_minutes": 10, "archive": False}
        | {"archive_days": 30, "live_look_limit": 30, CONF_VISION_URL: VISION, CONF_PRO_KEY: "KEY"},
    )
    await hass.async_block_till_done()
    assert hass.states.get("calendar.backyard_visitors") is not None
    assert hass.states.get("binary_sensor.backyard_package").state == "off"
    digest = await hass.services.async_call(DOMAIN, "digest", {}, blocking=True, return_response=True)
    assert (digest["detections"], digest["unknown_visitors"]) == (1, 1)

    # Package waiting: on from a package showing up until a detection without one.
    waiting = "binary_sensor.backyard_package_waiting"
    assert hass.states.get(waiting).state == "off"
    source = config_entry.runtime_data.vision.source(mock_blink.cameras["Backyard"])
    for key, answer in (("b", STRANGER | {"package": 0.9}), ("c", STRANGER | {"package": 0.8}), ("d", STRANGER)):
        aioclient_mock.clear_requests()
        aioclient_mock.post(f"{VISION}/analyze", json=answer)
        when = dt_util.utcnow()
        await config_entry.runtime_data.vision.pipeline.async_analyze(source, key * 24, [picture.getvalue()], when)
        await hass.async_block_till_done()
        if key == "b":
            arrived = when.isoformat()
        state = hass.states.get(waiting)
        assert (state.state, state.attributes["since"]) == (("off", None) if key == "d" else ("on", arrived))

    # Search: each detection keeps one CLIP vector (not in its event), and words find it.
    aioclient_mock.clear_requests()
    car = pack([1.0, *[0.0] * 511])
    aioclient_mock.post(f"{VISION}/analyze", json=STRANGER | {"clip": car})
    aioclient_mock.post(f"{VISION}/text", json={"clip": car})
    await config_entry.runtime_data.vision.pipeline.async_analyze(source, "e" * 24, [picture.getvalue()], when)
    await hass.async_block_till_done()
    assert "clip" not in hass.states.get("event.backyard_blink_event").attributes
    found = await hass.services.async_call(
        DOMAIN, "search", {"query": "a red car"}, blocking=True, return_response=True
    )
    assert [(result["id"], result["score"]) for result in found["results"]] == [("e" * 24, 1.0)]
    assert found["results"][0]["image"].startswith(f"/api/blink_instant_events/detections/{'e' * 24}.jpg?authSig=")
    assert aioclient_mock.mock_calls[-1][2] == b'{"text": "a red car"}'

    # Known vehicles: no plates are read until one is named; then only a match is kept.
    assert "plates" not in aioclient_mock.mock_calls[0][1].query
    named = await hass.services.async_call(
        DOMAIN, "name_vehicle", {"plate": "hb-ab 123", "name": "Alex's car"}, blocking=True, return_response=True
    )
    assert named == {"vehicles": [{"plate": "HBAB123", "name": "Alex's car"}]}
    car = {"label": "car", "group": "vehicle", "score": 0.9, "box": [10, 10, 300, 200]}
    stranger_car = car | {"box": [400, 10, 200, 150], "plate": {"text": "ZZ9999", "score": 0.9}}
    seen = {"faces": [], "objects": [car | {"plate": {"text": "HBAB128", "score": 0.8}}, stranger_car]}
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{VISION}/analyze", json=seen)
    pipeline = config_entry.runtime_data.vision.pipeline
    row = await pipeline.async_analyze(source, "f" * 24, [picture.getvalue()], dt_util.utcnow())
    await hass.async_block_till_done()
    assert aioclient_mock.mock_calls[0][1].query["plates"] == "1"
    assert (row["summary"], row["vehicles"]) == ("Alex's car", ["Alex's car"])
    assert "ZZ9999" not in json.dumps(row) and "HBAB128" not in json.dumps(row)
    assert hass.states.get("binary_sensor.backyard_known_vehicle").state == "on"
    await hass.services.async_call(DOMAIN, "forget_vehicle", {"plate": "HBAB123"}, blocking=True)
    assert pipeline.vehicles.plates == {}
