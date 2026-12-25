"""FCM push listener: keeps the MCS connection up and turns Blink pushes into events."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
import json
import logging
import math
import time
from typing import Any

from aiohttp import ClientError, ClientResponseError
from blinkpy.auth import UnauthorizedError
from firebase_messaging import FcmPushClient, FcmPushClientRunState

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util, slugify

from ...const import (
    CONF_FCM,
    DOMAIN,
    DOORBELL_TYPES,
    EVENT_DOORBELL,
    EVENT_MOTION,
    MOTION_TYPES,
    SIGNAL_CONNECTION,
    SIGNAL_EVENT,
)
from .api import BlinkAccount
from .const import FCM_CONFIG

_LOGGER = logging.getLogger(__name__)

CHECK_INTERVAL = timedelta(minutes=1)
REASSOCIATE_SECONDS = 12 * 3600  # also keeps the Blink refresh token in use
MAX_BACKOFF_SECONDS = 600  # like MAX_POLL_SECONDS: back soon after a sleeping host wakes
STALE_SECONDS = 300  # pushes queued while HA was offline are not "now" anymore
NESTED_KEYS = ("data", "payload", "message", "notification")
ID_KEYS = ("camera_id", "doorbell_id", "owl_id", "device_id", "camera")
NAME_KEYS = ("camera_name", "device_name", "camera")
ATTR_KEYS = ("network_id", "created_at", "category", "media_id", "clip_id", "video_id", "thumbnail")
# What Blink's own detection says ("person", ...) and the notification text the Blink app shows.
DETECTION_KEYS = ("detection_type", "detections", "title", "message")
DEAD_STATES = {FcmPushClientRunState.STOPPING, FcmPushClientRunState.STOPPED}


def _b64(value: str) -> str:
    """A crypto-key or encryption header value as firebase-messaging can decode it: its first parameter only, padded."""
    value = value.split(";")[0].strip()
    return value + "=" * (-len(value) % 4)


class _FcmPushClient(FcmPushClient):
    """FcmPushClient that reads unpadded keys and skips a message it can't read.

    firebase-messaging 0.4.5 base64-decodes a message's crypto-key and salt as they come. Some pushes carry them
    without padding (or with more parameters after a ";"); decoding raises, the client shuts down, reconnects and gets
    the same undelivered message again, so push went off and on every minute or two.
    """

    @staticmethod
    def _decrypt_raw_data(
        credentials: dict[str, dict[str, str]], crypto_key_str: str, salt_str: str, raw_data: bytes
    ) -> bytes:
        return FcmPushClient._decrypt_raw_data(credentials, _b64(crypto_key_str), _b64(salt_str), raw_data)

    def _handle_data_message(self, msg: Any) -> None:
        # Skipped, the message still counts as received, so Google doesn't send it again.
        try:
            super()._handle_data_message(msg)
        except Exception as err:  # noqa: BLE001 - one unreadable push must not take the connection down
            _LOGGER.warning("Skipped a Blink push that couldn't be read: %s", err)


def flatten(data: dict[str, Any]) -> dict[str, Any]:
    """Merge JSON nested in data/payload/message/notification into one dict."""
    flat = dict(data)
    for key in NESTED_KEYS:
        value = flat.get(key)
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue
        if isinstance(value, dict):
            flat |= flatten(value)
    return flat


def classify(payload: dict[str, Any]) -> str | None:
    """Map Blink's event_type to motion, doorbell_press or the raw type."""
    raw = str(payload.get("event_type") or "").strip().lower()
    if raw in DOORBELL_TYPES:
        return EVENT_DOORBELL
    if raw in MOTION_TYPES:
        return EVENT_MOTION
    return slugify(raw) or None


@callback
def ask_push_sign_in(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """A repair: pushes need the Android sign-in in the integration's options."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"push_sign_in_{entry.entry_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="push_sign_in",
        translation_placeholders={"account": entry.title},
    )


class BlinkPushListener:
    """Owns the FCM client and the Blink association for one config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        account: BlinkAccount,
        devices: list[dict[str, Any]],
        on_event: Callable[[str, str], None],
    ) -> None:
        """Initialize; `on_event(camera_id, event_type)` runs after every matched push."""
        self.hass = hass
        self.entry = entry
        self.account = account
        self.devices = {dev["id"]: dev for dev in devices}
        self._on_event = on_event
        self.last_event: dict[str, Any] | None = None
        self._client: FcmPushClient | None = None
        self._seen: deque[str] = deque(maxlen=200)
        self._lock = asyncio.Lock()
        self._associated_at = 0.0
        self._failures = 0
        self._next_try = 0.0

    @property
    def connected(self) -> bool:
        """Whether the push channel is up and associated with Blink."""
        return bool(self._associated_at and self._client and self._client.is_started())

    async def async_start(self) -> None:
        """Supervise, and connect now. A failure never fails setup: the cameras work from polling meanwhile."""
        self.entry.async_on_unload(async_track_time_interval(self.hass, self._async_check, CHECK_INTERVAL))
        await self._async_check()

    async def async_stop(self) -> None:
        """Stop the FCM client."""
        await self._stop_client()

    async def _stop_client(self) -> None:
        # A client whose start never ran (Blink or DNS unreachable) has no stopping lock, and its stop() raises.
        if self._client and self._client.run_state is not FcmPushClientRunState.CREATED:
            await self._client.stop()

    async def _async_connect(self) -> None:
        await self._stop_client()
        self._associated_at = 0.0
        self._client = _FcmPushClient(
            callback=self._on_push,
            fcm_config=FCM_CONFIG,
            credentials=self.entry.data.get(CONF_FCM),
            credentials_updated_callback=self._save_credentials,
            http_client_session=async_get_clientsession(self.hass),
        )
        token = await self._client.checkin_or_register()
        await self._client.start()
        # Associate on every connect: a re-registration yields a new token.
        try:
            await self.account.async_associate(token)
        except BaseException:
            await self._stop_client()  # the next check reconnects, instead of waiting 12 h to associate again
            raise
        self._associated_at = time.monotonic()
        # The connection sensor otherwise only refreshes on the next check, a minute after startup.
        async_dispatcher_send(self.hass, SIGNAL_CONNECTION.format(self.entry.entry_id))

    async def _async_check(self, _now: datetime | None = None) -> None:
        """Reconnect with backoff when the client died; re-associate periodically."""
        if self._lock.locked():
            return
        async with self._lock:
            if time.monotonic() < self._next_try:
                return
            try:
                # A client counts once associated: one whose check-in failed never started (CREATED), and
                # would otherwise be taken for alive and never replaced.
                if self._client and self._associated_at and self._client.run_state not in DEAD_STATES:
                    if time.monotonic() - self._associated_at > REASSOCIATE_SECONDS:
                        await self.account.async_associate(self._client.credentials["fcm"]["registration"]["token"])
                        self._associated_at = time.monotonic()
                else:
                    await self._async_connect()
                self._failures = 0
                ir.async_delete_issue(self.hass, DOMAIN, f"push_refused_{self.entry.entry_id}")
            except UnauthorizedError:
                _LOGGER.warning("Blink push session expired; sign in for instant events again")
                ask_push_sign_in(self.hass, self.entry)
                self._next_try = math.inf  # until the sign-in reloads the entry
            except (ClientError, TimeoutError, RuntimeError) as err:
                self._failures += 1
                delay = min(60 * 2**self._failures, MAX_BACKOFF_SECONDS)
                self._next_try = time.monotonic() + delay
                _LOGGER.warning("Blink push connect failed (%s); retry in %ss", err, delay)
                if isinstance(err, ClientResponseError) and 400 <= err.status < 500:
                    # Blink turned the push client away (EU/UK accounts answer 404, issue #51); not a network blip.
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        f"push_refused_{self.entry.entry_id}",
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="push_refused",
                        translation_placeholders={"account": self.entry.title, "status": str(err.status)},
                    )
            async_dispatcher_send(self.hass, SIGNAL_CONNECTION.format(self.entry.entry_id))

    @callback
    def _save_credentials(self, credentials: dict[str, Any]) -> None:
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, CONF_FCM: credentials})

    def _match(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        for key in ID_KEYS:
            if (dev := self.devices.get(str(payload.get(key)))) is not None:
                return dev
        names = {str(payload[key]).casefold() for key in NAME_KEYS if payload.get(key)}
        return next(
            (dev for dev in self.devices.values() if dev["name"].casefold() in names),
            None,
        )

    @callback
    def _on_push(self, data: dict[str, Any], persistent_id: str, _ctx: Any = None) -> None:
        payload = flatten(data)
        unique_id = str(payload.get("unique_id") or persistent_id)
        if unique_id in self._seen:
            return
        self._seen.append(unique_id)

        if payload.get("unique_id") and str(payload.get("return_receipt")).lower() in ("1", "true", "yes"):
            self.entry.async_create_background_task(
                self.hass, self._async_receipt(unique_id), "blink_instant_events receipt"
            )

        event_type = classify(payload)
        device = self._match(payload)
        self.last_event = {
            "received_at": dt_util.utcnow().isoformat(),
            "event_type": event_type,
            "matched": device is not None,
            "payload_keys": sorted(payload),
        }
        if event_type is None or device is None:
            _LOGGER.debug("Ignoring Blink push with keys %s", sorted(payload))
            return
        created = dt_util.parse_datetime(str(payload.get("created_at") or ""))
        if created and (dt_util.utcnow() - created).total_seconds() > STALE_SECONDS:
            _LOGGER.debug("Ignoring stale Blink %s push from %s", event_type, created)
            return

        attributes: dict[str, Any] = {
            "camera": device["name"],
            "camera_id": device["id"],
            "network_id": device["network_id"],
            "blink_event_type": payload.get("event_type"),
        }
        attributes |= {key: payload[key] for key in ATTR_KEYS if isinstance(payload.get(key), (str, int, float))}
        attributes |= {key: payload[key] for key in DETECTION_KEYS if payload.get(key) not in (None, "")}
        async_dispatcher_send(
            self.hass,
            SIGNAL_EVENT.format(self.entry.entry_id, device["id"]),
            event_type,
            attributes,
        )
        self._on_event(device["id"], event_type)

    async def _async_receipt(self, unique_id: str) -> None:
        try:
            await self.account.async_send_receipt(unique_id)
        except (UnauthorizedError, ClientError, TimeoutError) as err:
            _LOGGER.debug("Blink receipt failed: %s", type(err).__name__)
