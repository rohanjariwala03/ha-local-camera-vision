"""The Camera Vision card: recent detections with their pictures, a search box (Pro) and "This is…".

The integration serves the card itself and adds it to every dashboard, so there is nothing to install:
add a card of type custom:camera-vision-card. Its data comes from one websocket command.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.loader import async_get_integration

from ..const import DOMAIN
from ..pro import is_pro
from .pipeline import KEEP, get_pipeline
from .services import _camera_source, async_search, signed_image

URL = f"/{DOMAIN}/camera-vision-card.js"
FIELDS = ("id", "camera", "created_at", "summary", "labels", "people", "faces_to_teach")


async def async_setup_card(hass: HomeAssistant) -> None:
    """Serve the card and load it on every dashboard (once per run)."""
    websocket_api.async_register_command(hass, ws_detections)
    if "frontend" not in hass.config.components:
        return
    from homeassistant.components.frontend import add_extra_js_url  # noqa: PLC0415 - optional

    path = Path(__file__).parent.parent / "frontend" / "camera-vision-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(URL, str(path), cache_headers=False)])
    version = (await async_get_integration(hass, DOMAIN)).version
    add_extra_js_url(hass, f"{URL}?v={version}")


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/detections",
        vol.Optional("camera"): cv.entity_id,
        vol.Optional("limit", default=12): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
        vol.Optional("query"): vol.All(cv.string, vol.Length(min=1, max=200)),
    }
)
@websocket_api.async_response
async def ws_detections(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """The newest detections (or, with a query, the best matches: Pro), each with a signed picture link."""
    pipeline = get_pipeline(hass)
    await pipeline.async_load()
    pro = is_pro(hass)
    try:
        camera = None
        if entity := msg.get("camera"):
            source = _camera_source(hass, entity)
            camera = (source.entry_id, source.slug)
        rows = [row for row in pipeline.rows.values() if row["labels"]]  # "Nothing found" isn't worth a tile
        if msg.get("query"):
            if not pro:
                connection.send_error(msg["id"], "pro", "Search is part of Local Camera Vision Pro")
                return
            found = [row for _score, row in await async_search(hass, msg["query"], KEEP.days * 24, 50)]
            rows = [row for row in found if row["labels"]]
        else:
            rows.sort(key=lambda row: row["created_at"], reverse=True)
        if camera:
            rows = [row for row in rows if (row.get("entry_id"), row["slug"]) == camera]
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(
        msg["id"],
        {
            "pro": pro,
            "detections": [
                {k: row.get(k) for k in FIELDS} | {"image": signed_image(hass, row["id"])}
                for row in rows[: msg["limit"]]
            ],
        },
    )
