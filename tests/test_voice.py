"""Asking Assist about the cameras: the sentences reach the right answer, from the stored detections."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.blink_instant_events.ai.pipeline import get_pipeline
from custom_components.blink_instant_events.const import DOMAIN
from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

VOICE = "custom_components.blink_instant_events.ai.voice"


async def ask(hass: HomeAssistant, text: str) -> str:
    result = await conversation.async_converse(hass, text, None, Context(), language="en")
    return result.response.speech["plain"]["speech"]


@pytest.fixture
async def voice(hass: HomeAssistant) -> None:
    """Conversation and the integration, with a morning's detections (at noon)."""
    await hass.config.async_update(time_zone="UTC", unit_system="us_customary")  # 12-hour times
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})
    assert await async_setup_component(hass, DOMAIN, {})
    noon = dt_util.start_of_local_day() + timedelta(hours=12)

    def row(hours_ago: float, key: str, camera: str = "Front Door", **extra: object) -> dict:
        return {
            "id": key,
            "entry_id": "e",
            "slug": camera.lower().replace(" ", "_"),
            "camera": camera,
            "created_at": (noon - timedelta(hours=hours_ago)).isoformat(),
            "labels": [],
            "people": [],
            "vehicles": [],
            "unknown_faces": 0,
            "visitors": [],
            "summary": "Nothing found",
        } | extra

    pipeline = get_pipeline(hass)
    pipeline._loaded = True  # noqa: SLF001 - no store to read in a test
    pipeline.rows = {
        r["id"]: r
        for r in (
            row(30, "a", labels=["person"], people=["Alex"]),  # yesterday
            row(2, "b", labels=["package", "person"], unknown_faces=1, summary="An unknown person and a package"),
            row(1, "c", "Drive", labels=["vehicle", "known_vehicle"], vehicles=["Sam's car"]),
        )
    }
    with patch(f"{VOICE}.dt_util.now", return_value=noon), patch(f"{VOICE}.is_pro", return_value=True):
        yield


@pytest.mark.usefixtures("voice")
async def test_questions(hass: HomeAssistant) -> None:
    """Today's digest, packages, who was seen when, and a search."""
    assert await ask(hass, "Who came to the door today?") == (
        "Today: 1 package (10:00 am). Sam's car (last 11:00 am). 1 unknown visitor. 1 vehicle."
    )
    assert await ask(hass, "did a package arrive") == "Yes, 1 package: Front Door at 10:00 am."
    assert await ask(hass, "When did Alex get home") == "Alex was last seen on Front Door yesterday at 6:00 am."
    assert await ask(hass, "when was sam's car last seen") == "Sam's car was last seen on Drive at 11:00 am."
    assert await ask(hass, "when was Jo last seen") == "I haven't seen Jo in the last 7 days."

    rows = get_pipeline(hass).rows
    with patch(f"{VOICE}.async_search", AsyncMock(return_value=[(0.3, rows["b"]), (0.25, rows["a"])])) as search:
        answer = await ask(hass, "did the cameras see a delivery person with a box")
    assert search.await_args.args[1] == "a delivery person with a box"
    assert answer == "Best match: Front Door at 10:00 am, an unknown person and a package. 1 more like it."
    with patch(f"{VOICE}.async_search", AsyncMock(return_value=[])):
        assert await ask(hass, "search cameras for a ladder") == "Nothing like that in the last 7 days."


@pytest.mark.usefixtures("voice")
async def test_needs_pro(hass: HomeAssistant) -> None:
    """Without Pro the answer says so."""
    with patch(f"{VOICE}.is_pro", return_value=False):
        assert await ask(hass, "any packages today") == "Asking about your cameras is part of Local Camera Vision Pro."
