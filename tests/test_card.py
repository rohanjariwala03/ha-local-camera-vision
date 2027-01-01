"""The Camera Vision card's data: newest detections with signed pictures; search only with Pro."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from custom_components.blink_instant_events.ai.pipeline import get_pipeline
from custom_components.blink_instant_events.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

CARD = "custom_components.blink_instant_events.ai.card"


def row(minutes_ago: int, key: str, labels: tuple = ("person",)) -> dict:
    return {
        "id": key * 24,
        "entry_id": "e",
        "slug": "porch",
        "camera": "Porch",
        "created_at": (dt_util.utcnow() - timedelta(minutes=minutes_ago)).isoformat(),
        "labels": list(labels),
        "people": [],
        "summary": "A person",
        "faces_to_teach": 1,
    }


async def test_detections(hass: HomeAssistant, hass_ws_client) -> None:
    """Newest first, nothing-found ones left out, limited; a query searches (Pro) or is refused."""
    assert await async_setup_component(hass, DOMAIN, {})
    pipeline = get_pipeline(hass)
    pipeline._loaded = True  # noqa: SLF001 - no store to read in a test
    pipeline.rows = {r["id"]: r for r in (row(30, "a"), row(10, "b"), row(5, "c", labels=()), row(1, "d"))}
    client = await hass_ws_client(hass)

    with patch(f"{CARD}.is_pro", return_value=True):
        await client.send_json_auto_id({"type": f"{DOMAIN}/detections", "limit": 2})
        answer = await client.receive_json()
    assert answer["success"], answer
    assert [d["id"][0] for d in answer["result"]["detections"]] == ["d", "b"]
    assert answer["result"]["detections"][0]["image"].startswith(f"/api/{DOMAIN}/detections/{'d' * 24}.jpg?authSig=")
    assert answer["result"]["pro"] is True

    search = AsyncMock(return_value=[(0.3, pipeline.rows["a" * 24])])
    with patch(f"{CARD}.is_pro", return_value=True), patch(f"{CARD}.async_search", search):
        await client.send_json_auto_id({"type": f"{DOMAIN}/detections", "query": "a person"})
        answer = await client.receive_json()
    assert [d["id"][0] for d in answer["result"]["detections"]] == ["a"]

    with patch(f"{CARD}.is_pro", return_value=False):
        await client.send_json_auto_id({"type": f"{DOMAIN}/detections", "query": "a person"})
        answer = await client.receive_json()
    assert answer["error"]["code"] == "pro"
