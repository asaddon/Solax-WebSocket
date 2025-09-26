"""SolaX WebSocket integration for Home Assistant."""
from __future__ import annotations
import asyncio
import logging
from typing import Callable, Dict, Any
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.const import Platform, CONF_USERNAME, CONF_PASSWORD
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import aiohttp_client
from .const import DOMAIN, CONF_PREFIX, DEFAULT_PREFIX
from .solax_ws_client import SolaxWebSocketClient

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up SolaX WebSocket integration from a config entry."""
    config = entry.data
    username = config.get(CONF_USERNAME)
    password = config.get(CONF_PASSWORD)
    inverter_sn = config.get("Inverter_Serial_Number")
    wifi_sn = config.get("Wifi_Serial_Number")
    prefix = config.get(CONF_PREFIX, DEFAULT_PREFIX)

    if not all([username, password, inverter_sn, wifi_sn]):
        _LOGGER.error("Missing configuration data for SolaX WebSocket integration")
        raise ConfigEntryNotReady("Invalid configuration")

    shared: Dict[str, Any] = {"data": {}, "update_callback": None}

    @callback
    def handle_ws_data(new_data: Dict[str, Any]) -> None:
        """Handle incoming WebSocket data."""
        shared["data"].update(new_data)
        _LOGGER.debug("Updated data keys: %s", list(new_data.keys()))
        if cb := shared.get("update_callback"):
            hass.async_create_task(cb())

    session = aiohttp_client.async_get_clientsession(hass)
    client = SolaxWebSocketClient(
        username=username,
        password=password,
        inverter_sn=inverter_sn,
        wifi_sn=wifi_sn,
        data_callback=handle_ws_data,
        session=session,
    )

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {
        "client": client,
        "data": shared["data"],
        "set_update_callback": lambda cb: shared.update({"update_callback": cb}),
        "inverter_sn": inverter_sn,
        "ws_task": None,
        "prefix": prefix,
    }

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception as e:
        _LOGGER.error("Failed to set up platforms: %s", e)
        raise ConfigEntryNotReady from e

    @callback
    def start_client_later(_):
        """Start WebSocket client after setup to avoid bootstrap timeout."""
        async def run_client():
            try:
                task = hass.loop.create_task(client.run_forever())
                hass.data[DOMAIN][entry.entry_id]["ws_task"] = task
                _LOGGER.debug("Started WebSocket client task")
            except Exception as e:
                _LOGGER.error("Failed to start WebSocket client: %s", e)
                raise ConfigEntryNotReady from e

        hass.async_create_task(run_client())

    hass.loop.call_later(1, start_client_later, None)

    async def handle_shutdown(_):
        """Clean up WebSocket client on Home Assistant shutdown."""
        stored = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
        task = stored.get("ws_task")
        client = stored.get("client")
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                _LOGGER.debug("WebSocket task cancelled during shutdown")
        if client:
            await client.close()
        _LOGGER.debug("Shutdown cleanup completed")

    entry.async_on_unload(hass.bus.async_listen_once("homeassistant_stop", handle_shutdown))

    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    try:
        unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        stored = hass.data[DOMAIN].pop(entry.entry_id, {})
        if stored:
            client = stored.get("client")
            ws_task = stored.get("ws_task")
            if ws_task:
                ws_task.cancel()
                try:
                    await ws_task
                except asyncio.CancelledError:
                    _LOGGER.debug("WebSocket task cancelled during unload")
            if client:
                await client.close()
        return unload_ok
    except Exception as e:
        _LOGGER.error("Error during unload: %s", e)
        return False