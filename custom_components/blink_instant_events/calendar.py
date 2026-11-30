"""The calendar platform: each provider's own entities. The visitors calendars are Pro."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import PROVIDER_BLINK, PROVIDER_CAMERA, PROVIDER_RTSP
from .pro import is_pro
from .providers.blink import calendar as blink
from .providers.local import calendar as local
from .providers.registry import platform

_setup = platform(
    {
        PROVIDER_BLINK: blink.async_setup_entry,
        PROVIDER_RTSP: local.async_setup_entry,
        PROVIDER_CAMERA: local.async_setup_entry,
    }
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Gaining Pro reloads every entry (pro.async_watch), which adds them."""
    if is_pro(hass):
        await _setup(hass, entry, async_add_entities)
