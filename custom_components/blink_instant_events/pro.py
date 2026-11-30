"""Pro: a Gumroad license key, or an install set up before Pro existed. Honor system; the code stays MIT.

One key covers the whole Home Assistant: Pro if any of this integration's entries was set up before
PRO_LAUNCH, or holds a key Gumroad accepted. Gumroad hears the key and the product id, nothing else.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import time

from aiohttp import ClientError, ClientTimeout

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

from .const import CONF_PRO, CONF_PRO_KEY, DOMAIN, GUMROAD_PRODUCT_ID, PRO_LAUNCH

VERIFY_URL = "https://api.gumroad.com/v2/licenses/verify"
RECHECK_SECONDS = 30 * 86400
UNREACHABLE = (ClientError, TimeoutError, ValueError)  # ValueError: an answer that isn't JSON
DATA_PRO = f"{DOMAIN}_pro"  # whether the install was Pro when last looked at


def is_pro(hass: HomeAssistant) -> bool:
    """Every Pro feature asks this."""
    return any(
        entry.created_at < PRO_LAUNCH or (entry.options.get(CONF_PRO) or {}).get("valid")
        for entry in hass.config_entries.async_entries(DOMAIN)
    )


async def async_verify(hass: HomeAssistant, key: str) -> bool:
    """Whether Gumroad sold this key and didn't refund it; UNREACHABLE errors when it can't tell."""
    async with async_get_clientsession(hass).post(
        VERIFY_URL,
        data={"product_id": GUMROAD_PRODUCT_ID, "license_key": key, "increment_uses_count": "false"},
        timeout=ClientTimeout(total=15),
    ) as resp:
        if resp.status >= 500:
            resp.raise_for_status()
        answer = await resp.json(content_type=None)  # an unknown key is a 404 with success: false
    purchase = answer.get("purchase") or {}
    return bool(answer.get("success")) and not purchase.get("refunded") and not purchase.get("chargebacked")


async def async_pro_options(hass: HomeAssistant, entry: ConfigEntry, options: dict) -> str | None:
    """Check a newly entered key, adding the result to `options`; the form's error key if it isn't accepted."""
    options.pop(CONF_PRO, None)
    if not (key := (options.pop(CONF_PRO_KEY, None) or "").strip()):
        return None
    if key == entry.options.get(CONF_PRO_KEY) and CONF_PRO in entry.options:
        options |= {CONF_PRO_KEY: key, CONF_PRO: entry.options[CONF_PRO]}  # unchanged: no need to ask again
        return None
    try:
        if not await async_verify(hass, key):
            return "pro_invalid"
    except UNREACHABLE:
        return "pro_unreachable"
    options |= {CONF_PRO_KEY: key, CONF_PRO: {"valid": True, "checked": time.time()}}
    return None


@callback
def async_watch(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload every entry when Pro comes or goes (the visitors calendars follow it); recheck a key monthly."""
    hass.data.setdefault(DATA_PRO, is_pro(hass))

    async def updated(hass: HomeAssistant, _entry: ConfigEntry) -> None:
        if (pro := is_pro(hass)) != hass.data[DATA_PRO]:
            hass.data[DATA_PRO] = pro
            for other in hass.config_entries.async_loaded_entries(DOMAIN):
                hass.config_entries.async_schedule_reload(other.entry_id)

    async def recheck(_now: datetime | None = None) -> None:
        key, last = entry.options.get(CONF_PRO_KEY), entry.options.get(CONF_PRO)
        if not key or not last or time.time() - last["checked"] < RECHECK_SECONDS:
            return
        try:
            valid = await async_verify(hass, key)
        except UNREACHABLE:
            return  # keep the last result: a network failure never locks out someone who paid
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_PRO: {"valid": valid, "checked": time.time()}}
        )

    entry.async_on_unload(entry.add_update_listener(updated))
    if CONF_PRO_KEY in entry.options:  # a key entered later reloads the entries, which lands here again
        entry.async_on_unload(async_track_time_interval(hass, recheck, timedelta(days=1)))
        entry.async_create_background_task(hass, recheck(), f"{DOMAIN} pro recheck")
