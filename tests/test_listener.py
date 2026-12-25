"""Setup errors, reconnect with backoff, re-association, reauth."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from aiohttp import ClientError, ClientResponseError
from blinkpy.auth import UnauthorizedError
from firebase_messaging import FcmPushClientRunState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.blink_instant_events.const import CONF_FCM, CONF_PUSH_AUTH, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir


async def test_setup_retries_when_blink_down(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
) -> None:
    """Network errors → retry later; rejected session → reauth."""
    mock_blink.setup_post_verify.side_effect = ClientError
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    mock_blink.setup_post_verify.side_effect = UnauthorizedError
    mock_blink.urls = None
    await hass.config_entries.async_reload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert any(config_entry.async_get_active_flows(hass, {"reauth"}))


async def test_reconnect_with_backoff(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_fcm: MagicMock, mock_account: MagicMock
) -> None:
    """A dead client is replaced; a failed attempt delays the next one."""
    listener = setup_entry.runtime_data.listener
    client = mock_fcm.return_value
    client.run_state = FcmPushClientRunState.STOPPED
    client.checkin_or_register = AsyncMock(side_effect=RuntimeError("no gcm"))

    await listener._async_check()
    assert listener._failures == 1
    await listener._async_check()  # inside backoff window: no new attempt
    assert client.checkin_or_register.await_count == 1

    client.run_state = FcmPushClientRunState.CREATED  # the replacement never started: still to be replaced
    listener._next_try = 0
    client.checkin_or_register = AsyncMock(return_value="new-token")
    await listener._async_check()
    assert listener._failures == 0
    mock_account.associate.assert_awaited_with("new-token")


async def test_push_refused_keeps_the_cameras(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
) -> None:
    """Blink answering 404 to the push client (EU/UK, issue #51) leaves the cameras up, with a repair; a later
    success clears it. A refused push session asks for the sign-in once, without retrying every minute."""
    mock_account.associate.side_effect = ClientResponseError(MagicMock(), (), status=404, message="Not Found")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
    issue = f"push_refused_{config_entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue)
    mock_fcm.return_value.stop.assert_awaited()  # so the next check reconnects and associates again
    assert hass.states.get("binary_sensor.blink_instant_events_push_connection").state == "off"

    listener = config_entry.runtime_data.listener
    mock_fcm.return_value.run_state = FcmPushClientRunState.STOPPED
    mock_account.associate.side_effect = None
    listener._next_try = 0
    await listener._async_check()
    assert listener.connected
    assert not ir.async_get(hass).async_get_issue(DOMAIN, issue)

    listener._associated_at -= 13 * 3600
    mock_account.associate.side_effect = UnauthorizedError
    await listener._async_check()
    await listener._async_check()
    assert mock_account.associate.await_count == 3  # setup, the success, one refused re-association
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"push_sign_in_{config_entry.entry_id}")


async def test_unload_after_push_never_started(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_fcm: MagicMock
) -> None:
    """A client that never got to start (Blink unreachable) is not stopped: firebase_messaging would raise."""
    client = mock_fcm.return_value
    client.run_state = FcmPushClientRunState.CREATED
    client.stop.reset_mock()
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert setup_entry.state is ConfigEntryState.NOT_LOADED
    client.stop.assert_not_awaited()


async def test_periodic_reassociate_and_reauth(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_account: MagicMock
) -> None:
    """Re-associates after 12 h; an auth error then asks for the push sign-in again."""
    listener = setup_entry.runtime_data.listener
    listener._associated_at -= 13 * 3600
    await listener._async_check()
    mock_account.associate.assert_awaited_with("fcm-token")

    listener._associated_at -= 13 * 3600
    mock_account.associate.side_effect = UnauthorizedError
    await listener._async_check()
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"push_sign_in_{setup_entry.entry_id}")
    assert not any(setup_entry.async_get_active_flows(hass, {"reauth"}))


async def test_new_fcm_credentials_saved(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    """Re-registered FCM credentials persist in the entry."""
    setup_entry.runtime_data.listener._save_credentials({"fcm": "new"})
    assert setup_entry.data[CONF_FCM] == {"fcm": "new"}


async def test_no_push_sign_in_yet(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_fcm: MagicMock,
    mock_account: MagicMock,
    mock_blink: MagicMock,
) -> None:
    """Without the Android sign-in: set up anyway, no push client, a repair asks for it."""
    data = dict(config_entry.data)
    data.pop(CONF_PUSH_AUTH)
    config_entry = MockConfigEntry(domain=DOMAIN, title=config_entry.title, unique_id="99", data=data)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
    mock_fcm.assert_not_called()
    mock_account.associate.assert_not_awaited()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"push_sign_in_{config_entry.entry_id}")
    assert hass.states.get("binary_sensor.blink_instant_events_push_connection").state == "off"


async def test_push_client_gets_blink_config_and_stored_credentials(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_fcm: MagicMock
) -> None:
    """The real client, built from exactly what setup passes, holds Blink's FCM project and our credentials.

    The client is mocked everywhere else, which is how a call with its arguments shifted by one (the
    save callback where the credentials go) once passed every test and failed on a real install.
    """
    from firebase_messaging import FcmPushClient  # noqa: PLC0415 - the real one; ours is patched here

    from custom_components.blink_instant_events.providers.blink.const import FCM_CONFIG  # noqa: PLC0415

    call = mock_fcm.call_args
    client = FcmPushClient(*call.args, **call.kwargs)
    assert client.fcm_config is FCM_CONFIG
    assert client.credentials == setup_entry.data[CONF_FCM]
    assert client.credentials_updated_callback == setup_entry.runtime_data.listener._save_credentials
