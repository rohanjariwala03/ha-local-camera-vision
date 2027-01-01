"""Ask Assist about the cameras (Pro): "who came to the door today", "did a package come", "when did Alex
get home", "did the cameras see a red car".

Sentence triggers on Home Assistant's own conversation agent, which tries them before its other sentences
(and before an AI agent, with "Prefer handling commands locally"). English only.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from datetime import datetime
import logging
from typing import Any

from aiohttp import ClientError

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from ..pro import is_pro
from .digest import clock, digest
from .pipeline import KEEP, get_pipeline
from .services import async_search

_LOGGER = logging.getLogger(__name__)

NOT_PRO = "Asking about your cameras is part of Local Camera Vision Pro."
DAYS = f"the last {KEEP.days} days"

type Answer = Callable[[HomeAssistant, dict[str, str]], Coroutine[Any, Any, str]]


def when(hass: HomeAssistant, iso: str) -> str:
    """ "at 5:42 pm", "yesterday at 9:10 am", "on Monday at 7:02 am"."""
    local = dt_util.as_local(datetime.fromisoformat(iso))
    days = (dt_util.now().date() - local.date()).days
    day = "" if days == 0 else "yesterday " if days == 1 else f"on {local.strftime('%A')} "
    return f"{day}at {clock(iso, hass.config.units is US_CUSTOMARY_SYSTEM)}"


def _rows(hass: HomeAssistant) -> list[dict[str, Any]]:
    return list(get_pipeline(hass).rows.values())


def _today() -> datetime:
    return dt_util.start_of_local_day()


async def today(hass: HomeAssistant, _slots: dict[str, str]) -> str:
    """The digest since midnight."""
    message = digest(_rows(hass), _today(), hass.config.units is US_CUSTOMARY_SYSTEM)["message"]
    return "The cameras saw nothing today." if message == "Nothing seen." else f"Today: {message}"


async def packages(hass: HomeAssistant, _slots: dict[str, str]) -> str:
    """Packages that arrived since midnight."""
    arrived = digest(_rows(hass), _today())["packages"]
    if not arrived:
        return "No packages today."
    where = ", ".join(f"{p['camera']} {when(hass, p['at'])}" for p in arrived)
    return f"Yes, {len(arrived)} package{'s' if len(arrived) > 1 else ''}: {where}."


async def last_seen(hass: HomeAssistant, slots: dict[str, str]) -> str:
    """The newest detection that recognized the person (or their car)."""
    name = slots["name"].strip()
    wanted = name.casefold()
    row = max(
        (
            row
            for row in _rows(hass)
            if wanted in {n.casefold() for n in [*row.get("people", []), *row.get("vehicles", [])]}
        ),
        key=lambda row: row["created_at"],
        default=None,
    )
    if row is None:
        return f"I haven't seen {name} in {DAYS}."
    # As it was named, however it was said.
    stored = next(n for n in [*row.get("people", []), *row.get("vehicles", [])] if n.casefold() == wanted)
    return f"{stored} was last seen on {row['camera']} {when(hass, row['created_at'])}."


async def search(hass: HomeAssistant, slots: dict[str, str]) -> str:
    """The best match of a search over the stored detections."""
    found = await async_search(hass, slots["query"].strip(), KEEP.days * 24, 5)
    if not found:
        return f"Nothing like that in {DAYS}."
    _score, best = found[0]
    more = f" {len(found) - 1} more like it." if len(found) > 1 else ""
    return f"Best match: {best['camera']} {when(hass, best['created_at'])}, {best['summary'].lower()}.{more}"


SENTENCES: dict[Answer, list[str]] = {
    today: [
        "who (came|was) [(to|at)] the door today",
        "who came by today",
        "[did] anyone come [by] today",
        "what did [the] cameras see today",
    ],
    packages: [
        "did [a|any] (package|packages|delivery|deliveries) (come|arrive) [today]",
        "(is|are) there [a|any] (package|packages) [today]",
        "any (package|packages) today",
    ],
    last_seen: [
        "when did {name} (get|come) home",
        "when was {name} last (seen|here)",
        "when did [the] cameras last see {name}",
    ],
    search: [
        "(search|check) [the] cameras for {query}",
        "did [the] cameras see {query}",
    ],
}


def _answering(hass: HomeAssistant, answer: Answer) -> Callable[..., Coroutine[Any, Any, str]]:
    async def respond(_user_input: Any, result: Any) -> str:
        if not is_pro(hass):
            return NOT_PRO
        await get_pipeline(hass).async_load()
        slots = {name: str(entity.value) for name, entity in result.entities.items()}
        try:
            return await answer(hass, slots)
        except (ClientError, TimeoutError, HomeAssistantError) as err:
            _LOGGER.warning("Could not answer %r: %s", answer.__name__, err)
            return "Camera Vision did not answer; is the add-on running?"

    return respond


@callback
def async_setup_voice(hass: HomeAssistant) -> None:
    """Register the sentences, once per run, if conversation is set up (it is in default_config)."""
    if "conversation" not in hass.config.components:
        return
    from homeassistant.components.conversation import get_agent_manager  # noqa: PLC0415 - optional

    manager = get_agent_manager(hass)
    for answer, sentences in SENTENCES.items():
        manager.register_trigger(sentences, _answering(hass, answer))
