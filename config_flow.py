"""Config flow for SolaX WebSocket integration."""
from __future__ import annotations
import logging
import re
from typing import Any
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult
from homeassistant.const import CONF_USERNAME, CONF_PASSWORD
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .const import DOMAIN, CONF_PREFIX, DEFAULT_PREFIX
from .solax_ws_client import SolaxWebSocketClient

_LOGGER = logging.getLogger(__name__)

# Regular expression for valid prefix: alphanumeric, underscores, and hyphens
VALID_PREFIX_PATTERN = re.compile(r'^[a-zA-Z0-9_-]+$')

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required("Inverter_Serial_Number"): str,
        vol.Required("Wifi_Serial_Number"): str,
        vol.Optional(CONF_PREFIX, default=DEFAULT_PREFIX): str,
    }
)

class SolaxWSConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for SolaX WebSocket."""

    VERSION = 1
    CONNECTION_CLASS = config_entries.CONN_CLASS_CLOUD_POLL

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Handle the initial step of the config flow."""
        errors = {}
        if user_input is not None:
            # Validate inputs
            try:
                # Ensure non-empty strings for required fields
                for key in (CONF_USERNAME, CONF_PASSWORD, "Inverter_Serial_Number", "Wifi_Serial_Number"):
                    if not user_input[key].strip():
                        errors[key] = "cannot_be_empty"
                # Validate prefix
                prefix = user_input.get(CONF_PREFIX, DEFAULT_PREFIX).strip()
                if not prefix:
                    user_input[CONF_PREFIX] = DEFAULT_PREFIX
                elif not VALID_PREFIX_PATTERN.match(prefix):
                    errors[CONF_PREFIX] = "invalid_prefix"
                if not errors:
                    # Test connection to SolaX Cloud
                    session = async_get_clientsession(self.hass)
                    client = SolaxWebSocketClient(
                        username=user_input[CONF_USERNAME],
                        password=user_input[CONF_PASSWORD],
                        inverter_sn=user_input["Inverter_Serial_Number"],
                        wifi_sn=user_input["Wifi_Serial_Number"],
                        data_callback=lambda x: None,
                        session=session,
                    )
                    try:
                        await client._login()
                        return self.async_create_entry(
                            title=f"{user_input[CONF_PREFIX]} {user_input[CONF_USERNAME]}",
                            data=user_input,
                        )
                    except Exception as e:
                        _LOGGER.error("Failed to connect to SolaX Cloud: %s", e)
                        errors["base"] = "cannot_connect"
            except vol.Invalid as e:
                errors["base"] = "invalid_input"
                _LOGGER.error("Invalid input: %s", e)

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
            description_placeholders={
                "error": errors.get("base", ""),
                "prefix_hint": "Prefix for entity IDs (e.g., 'solax_1'). Use letters, numbers, underscores, or hyphens. Leave blank for default 'solax_ws'."
            },
        )