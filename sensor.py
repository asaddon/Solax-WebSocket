"""Dynamic sensors for SolaX WebSocket integration with calculated sensors, friendly names, and grouped device."""
from __future__ import annotations
import logging
from typing import Dict, Any, Optional
from homeassistant.components.sensor import SensorEntity, SensorDeviceClass, SensorStateClass
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from .const import DOMAIN, CONF_PREFIX, DEFAULT_PREFIX

_LOGGER = logging.getLogger(__name__)

# Friendly names for known keys
FRIENDLY_NAMES = {
    "acUa": "AC Phase A Voltage",
    "acUb": "AC Phase B Voltage",
    "acUc": "AC Phase C Voltage",
    "acIa": "AC Phase A Current",
    "acIb": "AC Phase B Current",
    "acIc": "AC Phase C Current",
    "acP": "AC Active Power",
    "acQ": "AC Reactive Power",
    "acQa": "AC Phase A Reactive Power",
    "acQb": "AC Phase B Reactive Power",
    "acQc": "AC Phase C Reactive Power",
    "acFa": "AC Phase A Frequency",
    "acFb": "AC Phase B Frequency",
    "acFc": "AC Phase C Frequency",
    "siteIa": "Site Phase A Current",
    "siteIb": "Site Phase B Current",
    "siteIc": "Site Phase C Current",
    "siteUa": "Site Phase A Voltage",
    "siteUb": "Site Phase B Voltage",
    "siteUc": "Site Phase C Voltage",
    "siteP": "Total Site Power",
    "siteQ": "Site Reactive Power",
    "pvP": "PV Output Power",
    "batP": "Battery Power",
    "soc": "Battery State of Charge",
}

def guess_unit(code: str) -> Optional[str]:
    """Guess the unit of measurement based on sensor code."""
    c = code.lower()
    if c.endswith(("ua", "ub", "uc")) or c.startswith(("acu", "siteu")):
        return "V"
    if c.endswith(("ia", "ib", "ic")) or c.startswith(("aci", "sitei")):
        return "A"
    if c.endswith("p") and not c.endswith("qp") and not c.startswith("acq"):
        return "W"
    if c in ("soc", "soc_percent", "socvalue"):
        return PERCENTAGE
    if c.endswith(("fa", "fb", "fc")) or "hz" in c or c.startswith("acf"):
        return "Hz"
    if c.startswith("acq") or c.endswith("q") or "reactive" in c:
        return "var"
    return None

def guess_device_class(code: str) -> Optional[SensorDeviceClass]:
    """Guess the device class based on sensor code."""
    c = code.lower()
    if c.endswith("p"):
        return SensorDeviceClass.POWER
    if c.endswith(("ua", "ub", "uc")):
        return SensorDeviceClass.VOLTAGE
    if c.endswith(("ia", "ib", "ic")):
        return SensorDeviceClass.CURRENT
    if c == "soc":
        return SensorDeviceClass.BATTERY
    if c.endswith(("fa", "fb", "fc")):
        return SensorDeviceClass.FREQUENCY
    return None

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    """Set up sensor platform."""
    stored = hass.data[DOMAIN][entry.entry_id]
    data: Dict[str, Any] = stored["data"]
    inverter_sn = stored.get("inverter_sn") or entry.data.get("inverter_sn") or "unknown"
    prefix = stored.get("prefix") or entry.data.get(CONF_PREFIX, DEFAULT_PREFIX)
    stored["inverter_sn"] = inverter_sn
    stored["prefix"] = prefix

    entities: Dict[str, SensorEntity] = {}

    async def handle_update() -> None:
        """Handle data updates and create/update sensors."""
        try:
            # Normal sensors
            for code, value in list(data.items()):
                if code not in entities:
                    ent = SolaXWSensor(code, stored)
                    entities[code] = ent
                    async_add_entities([ent], update_before_add=True)
                entities[code].async_write_ha_state()

            # Calculated per-phase Site Power sensors
            calc_defs = {
                f"{prefix}_siteA_power": ("siteIa", "siteUa", "Site A Power"),
                f"{prefix}_siteB_power": ("siteIb", "siteUb", "Site B Power"),
                f"{prefix}_siteC_power": ("siteIc", "siteUc", "Site C Power"),
            }
            for calc_code, (i_code, u_code, friendly_name) in calc_defs.items():
                if i_code in data and u_code in data:
                    if calc_code not in entities:
                        ent = CalculatedPowerSensor(calc_code, stored, i_code, u_code, friendly_name)
                        entities[calc_code] = ent
                        async_add_entities([ent], update_before_add=True)
                    entities[calc_code].async_write_ha_state()
        except Exception as e:
            _LOGGER.error("Error updating sensors: %s", e)

    stored["set_update_callback"](handle_update)

    if data:
        await handle_update()

class BaseSolaXSensor(SensorEntity):
    """Base class to group sensors under one device."""

    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, code: str, stored: Dict[str, Any]) -> None:
        """Initialize the base sensor."""
        self._code = code
        self._stored = stored
        self._inverter = stored.get("inverter_sn") or "unknown"
        self._prefix = stored.get("prefix") or DEFAULT_PREFIX

    @property
    def device_info(self) -> Dict[str, Any]:
        """Return device information for grouping sensors."""
        return {
            "identifiers": {(DOMAIN, f"{self._prefix}_{self._inverter}")},
            "name": f"{self._prefix} SolaX Inverter {self._inverter}",
            "manufacturer": "SolaX Power",
            "model": "SolaX Hybrid Inverter",
        }

class SolaXWSensor(BaseSolaXSensor):
    """Sensor for individual SolaX data points."""

    def __init__(self, code: str, stored: Dict[str, Any]) -> None:
        """Initialize the sensor."""
        super().__init__(code, stored)
        self._attr_name = FRIENDLY_NAMES.get(code, code)
        self._attr_unique_id = f"{self._prefix}_{code}"
        self._attr_native_unit_of_measurement = guess_unit(code)
        self._attr_device_class = guess_device_class(code)

    @property
    def native_value(self) -> Any:
        """Return the sensor's current value."""
        return self._stored["data"].get(self._code)

class CalculatedPowerSensor(BaseSolaXSensor):
    """Custom sensor for calculated Site Phase Power (I * U)."""

    def __init__(self, code: str, stored: Dict[str, Any], i_code: str, u_code: str, friendly_name: str) -> None:
        """Initialize the calculated power sensor."""
        super().__init__(code, stored)
        self._i_code = i_code
        self._u_code = u_code
        self._attr_name = friendly_name
        self._attr_unique_id = f"{self._prefix}_{code}"
        self._attr_native_unit_of_measurement = "W"
        self._attr_device_class = SensorDeviceClass.POWER

    @property
    def native_value(self) -> Optional[float]:
        """Calculate and return the power value."""
        i_val = self._stored["data"].get(self._i_code)
        u_val = self._stored["data"].get(self._u_code)
        try:
            return round(float(i_val) * float(u_val), 2)
        except (TypeError, ValueError):
            _LOGGER.debug("Cannot calculate power for %s: invalid data", self._attr_name)
            return None