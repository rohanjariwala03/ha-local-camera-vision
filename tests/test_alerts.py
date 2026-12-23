"""Custom alerts: a sentence beats its rivals, a sensor per camera follows it, "not this" raises its bar."""

from __future__ import annotations

import io
import json
import math
from typing import Any
from unittest.mock import MagicMock

from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.blink_instant_events.ai.alerts import SCENES, matched_since, rivals, score
from custom_components.blink_instant_events.ai.search import pack
from custom_components.blink_instant_events.const import CONF_VISION_URL, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .test_vision import STRANGER, VISION


def axis(*weights: float) -> list[float]:
    """A unit vector with these weights on the first axes."""
    norm = math.sqrt(sum(w * w for w in weights))
    return [w / norm for w in weights] + [0.0] * (512 - len(weights))


def test_score_and_rivals() -> None:
    """The sentence's share against its rivals; a rival as close as the sentence itself is dropped."""
    sentence, other, scene = axis(1), axis(0, 1), axis(0, 0, 1)
    assert score(sentence, [sentence, other, scene]) > 0.99
    assert score(other, [sentence, other, scene]) < 0.01
    assert rivals(sentence, [scene, axis(1, 0.1), axis(1, 1)]) == [scene, axis(1, 1)]  # cosines 0, 0.995, 0.71


def test_matched_since() -> None:
    """From the first of an unbroken run of matches up to the newest detection."""
    rows = [
        {"created_at": "1", "alerts": ["Bins"]},
        {"created_at": "2", "alerts": []},
        {"created_at": "4", "alerts": ["Bins"]},
        {"created_at": "3", "alerts": ["Bins", "Ladder"]},
    ]
    assert (matched_since(rows, "Bins"), matched_since(rows, "Ladder")) == ("3", None)


async def test_custom_alert(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Add an alert, match it, correct it, limit one to a camera, remove it."""
    texts = {"bins at the curb": axis(1), "an empty curb": axis(0, 1)}

    async def text(method: str, url: Any, data: bytes) -> AiohttpClientMockResponse:
        sentence = json.loads(data)["text"]
        assert sentence in texts or sentence in SCENES
        return AiohttpClientMockResponse(method, url, json={"clip": pack(texts.get(sentence, axis(0, 0, 1)))})

    seen: list[list[float]] = []  # what the next picture's CLIP vector is

    async def analyze(method: str, url: Any, _data: bytes) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(method, url, json=STRANGER | {"clip": pack(seen[-1])})

    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(f"{VISION}/text", side_effect=text)
    aioclient_mock.post(f"{VISION}/analyze", side_effect=analyze)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    pipeline = config_entry.runtime_data.vision.pipeline
    source = config_entry.runtime_data.vision.source(mock_blink.cameras["Backyard"])
    picture = io.BytesIO()
    Image.new("RGB", (640, 360), "gray").save(picture, "JPEG")

    async def call(action: str, **data: object) -> Any:
        return await hass.services.async_call(DOMAIN, action, data, blocking=True, return_response=True)

    async def look(key: str, vector: list[float]) -> dict[str, Any]:
        seen.append(vector)
        row = await pipeline.async_analyze(source, key * 24, [picture.getvalue()], dt_util.utcnow())
        await hass.async_block_till_done()
        return row

    added = await call("add_alert", name="Bins out", sentence="bins at the curb", instead="an empty curb")
    assert added == {
        "alerts": [
            {"name": "Bins out", "sentence": "bins at the curb", "instead": ["an empty curb"], "cameras": []}
            | {"min_score": 0.5}
        ]
    }
    bins = "binary_sensor.backyard_bins_out"
    assert hass.states.get(bins).state == "off"
    assert hass.states.get("binary_sensor.front_door_bins_out").state == "off"  # no cameras given: every camera

    row = await look("a", axis(1))
    assert row["alerts"] == ["Bins out"]
    assert hass.states.get("event.backyard_blink_event").attributes["alerts"] == ["Bins out"]
    assert hass.states.get(bins).attributes["since"] == row["created_at"]
    await look("b", axis(0, 1))  # the curb is empty again
    assert hass.states.get(bins).state == "off"

    # Half like the sentence, half like "an empty curb": a match at 0.62, until "not this" raises the bar.
    row = await look("c", axis(1, 0.993))
    assert row["alerts"] == ["Bins out"] and hass.states.get(bins).state == "on"
    answer = await call("not_this_alert", detection="c" * 24, name="Bins out")
    assert answer["name"] == "Bins out" and 0.65 < answer["min_score"] < 0.7
    assert hass.states.get(bins).state == "off"
    assert (await look("d", axis(1, 0.993)))["alerts"] == []
    assert (await look("e", axis(1)))["alerts"] == ["Bins out"]  # a clear match still counts
    with pytest.raises(ServiceValidationError, match="didn't match an alert called Bins out"):
        await call("not_this_alert", detection="d" * 24, name="Bins out")

    # One camera only; removing an alert removes its sensors.
    texts["a ladder"] = axis(0, 0, 0, 1)
    await call("add_alert", name="Ladder", sentence="a ladder", cameras=["binary_sensor.backyard_person"])
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.backyard_ladder").state == "off"
    assert hass.states.get("binary_sensor.front_door_ladder") is None
    assert pipeline.alerts.alerts["ladder"]["cameras"] == [f"{config_entry.entry_id}/backyard"]
    await call("remove_alert", name="Bins out")
    await hass.async_block_till_done()
    assert hass.states.get(bins) is None and hass.states.get("binary_sensor.front_door_bins_out") is None
    with pytest.raises(ServiceValidationError, match="needs letters or digits"):
        await call("add_alert", name="!!", sentence="a ladder")
