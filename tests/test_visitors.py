"""Recurring visitors (Pro): strangers grouped by face, counted once per event, forgotten after 30 days."""

from __future__ import annotations

from datetime import timedelta
import io
from unittest.mock import MagicMock, patch

from PIL import Image
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.blink_instant_events.ai.pipeline import summarize
from custom_components.blink_instant_events.ai.visitors import Visitors
from custom_components.blink_instant_events.const import CONF_VISION_URL, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .test_vision import JSON, VISION


def unit(*values: float) -> list[float]:
    vector = [*values, *([0.0] * (128 - len(values)))]
    norm = sum(v * v for v in vector) ** 0.5
    return [v / norm for v in vector]


ALEX = unit(1, 0)
ALEX_AGAIN = unit(1, 0.5)  # cosine ~0.89 with ALEX
OTHER = unit(0, 0, 0, 1)
SIDEWAYS = unit(0, 0, 1)  # like nobody: on its own, a new stranger


async def test_grouping(hass: HomeAssistant) -> None:
    """Alike faces are one visitor; an event counts once; a face followed by position joins its stranger."""
    visitors = Visitors(hass)
    await visitors.async_load()
    now = dt_util.utcnow()
    first = visitors.sighting([(ALEX, None), (ALEX_AGAIN, None), (OTHER, None)], now)
    assert first[0] == first[1] != first[2]
    assert visitors.describe(first[0])["seen"] == 1  # two frames of one event: one visit
    assert visitors.sighting([(ALEX_AGAIN, None)], now + timedelta(hours=1)) == [first[0]]
    assert visitors.describe(first[0]) == {"number": 1, "seen": 2, "first_seen": now.isoformat()}
    followed = visitors.sighting([(OTHER, None), (SIDEWAYS, 0)], now + timedelta(hours=2))
    assert followed == [first[2], first[2]]
    assert visitors.sighting([(SIDEWAYS, None)], now + timedelta(hours=3)) == [first[2]]  # now it's known


async def test_forgotten_after_30_days(hass: HomeAssistant) -> None:
    """Visits older than 30 days drop out; a visitor with none left is forgotten, and forget() clears all."""
    visitors = Visitors(hass)
    await visitors.async_load()
    start = dt_util.utcnow()
    (alex,) = visitors.sighting([(ALEX, None)], start)
    visitors.sighting([(OTHER, None)], start + timedelta(days=20))
    visitors.sighting([(ALEX, None)], start + timedelta(days=20))
    visitors.sighting([(ALEX, None)], start + timedelta(days=31))
    assert visitors.describe(alex)["seen"] == 2
    visitors.sighting([], start + timedelta(days=51))
    assert list(visitors.visitors) == [alex]
    assert visitors.forget() == 1 and not visitors.visitors


def test_summary_says_how_often() -> None:
    """One stranger seen before: the summary says how often; a first visit or several strangers don't."""
    stranger = {"faces": [{"name": None, "match": "unknown", "box": [1, 1, 40, 40]}], "objects": []}
    assert summarize([stranger], seen=4)["summary"] == "An unknown person (seen 4 times in 30 days)"
    assert summarize([stranger], seen=1)["summary"] == "An unknown person"
    two = {"faces": stranger["faces"] * 2, "objects": []}
    assert summarize([two], seen=4)["summary"] == "2 unknown people"


async def setup(
    hass: HomeAssistant, config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, feature: list[float]
) -> None:
    face = {"name": None, "match": "unknown", "similarity": 0.1, "box": [300, 100, 60, 60], "feature": feature}
    aioclient_mock.get(f"{VISION}/health", json={"ok": True})
    aioclient_mock.post(f"{VISION}/analyze", json={"width": 640, "height": 360, "faces": [face], "objects": []})
    aioclient_mock.post(f"{VISION}/people/Alex", json={"name": "Alex", "photos": 1}, headers=JSON)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_VISION_URL: VISION})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


def picture() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (640, 360), "gray").save(out, "JPEG")
    return out.getvalue()


async def test_recurring_visitor_end_to_end(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The second visit says so; naming the stranger with "This is…" forgets them; forget_visitors clears all."""
    await setup(hass, config_entry, aioclient_mock, ALEX)
    vision = config_entry.runtime_data.vision
    source = vision.source(mock_blink.cameras["Backyard"])
    now = dt_util.utcnow()
    first = await vision.pipeline.async_analyze(source, "a" * 24, [picture()], now)
    assert (first["summary"], first["visitors"][0]["seen"]) == ("An unknown person", 1)
    second = await vision.pipeline.async_analyze(source, "b" * 24, [picture()], now + timedelta(days=2))
    assert second["summary"] == "An unknown person (seen 2 times in 30 days)"
    assert second["visitors"] == [{"number": 1, "seen": 2, "first_seen": now.isoformat()}]
    assert hass.states.get("sensor.backyard_last_detection").attributes["visitors"] == second["visitors"]

    await hass.services.async_call(DOMAIN, "enroll_face", {"name": "Alex", "detection": "b" * 24}, blocking=True)
    assert not vision.pipeline.visitors.visitors
    await vision.pipeline.async_analyze(source, "c" * 24, [picture()], now + timedelta(days=3))
    answer = await hass.services.async_call(DOMAIN, "forget_visitors", {}, blocking=True, return_response=True)
    assert answer == {"forgotten": 1}


async def test_no_visitors_without_pro(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Without Pro no stranger's fingerprint is kept and the summary stays plain."""
    with patch("custom_components.blink_instant_events.pro.PRO_LAUNCH", dt_util.utcnow() - timedelta(days=1)):
        await setup(hass, config_entry, aioclient_mock, ALEX)
        vision = config_entry.runtime_data.vision
        source = vision.source(mock_blink.cameras["Backyard"])
        for key in ("a" * 24, "b" * 24):
            row = await vision.pipeline.async_analyze(source, key, [picture()], dt_util.utcnow())
    assert (row["summary"], row["visitors"]) == ("An unknown person", [])
    assert not vision.pipeline.visitors.visitors
