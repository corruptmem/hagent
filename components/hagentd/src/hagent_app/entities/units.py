"""The units of HA Core for the options of TASK-272.

Copied from ``homeassistant.components.sensor.const`` of HA Core 2026.10.4 and
2026.11.1, where they are equal. ``number.const`` has the same units. ``None``
means that the class can have no unit. HA raises an error or stops to work with
another unit, so the app refuses it early.
"""

from __future__ import annotations

# HA reads these spellings as the unit on the right.
AMBIGUOUS_UNITS = {
    "VAr": "var",
    "VArh": "varh",
    "kVAr": "kvar",
    "kVArh": "kvarh",
    "mVAr": "mvar",
    "\u00b5S/cm": "\u03bcS/cm",
    "\u00b5Sv/h": "\u03bcSv/h",
    "\u00b5V": "\u03bcV",
    "\u00b5g": "\u03bcg",
    "\u00b5g/ft\u00b3": "\u03bcg/ft\u00b3",
    "\u00b5g/m\u00b3": "\u03bcg/m\u00b3",
    "\u00b5mol/s\u22c5m\u00b2": "\u03bcmol/s\u22c5m\u00b2",
    "\u00b5s": "\u03bcs",
}

# The units of each device class. A class that is not here takes each unit.
DEVICE_CLASS_UNITS: dict[str, frozenset[str | None]] = {
    "absolute_humidity": frozenset({"g/m³", "mg/m³"}),
    "apparent_power": frozenset({"VA", "kVA", "mVA"}),
    "aqi": frozenset({None}),
    "area": frozenset(
        {"ac", "cm²", "ft²", "ha", "in²", "km²", "mi²", "mm²", "m²", "yd²"}
    ),
    "atmospheric_pressure": frozenset(
        {
            "Pa",
            "atm",
            "bar",
            "cbar",
            "hPa",
            "inHg",
            "inH₂O",
            "kPa",
            "mPa",
            "mbar",
            "mmHg",
            "psi",
        }
    ),
    "battery": frozenset({"%"}),
    "blood_glucose_concentration": frozenset({"mg/dL", "mmol/L"}),
    "carbon_dioxide": frozenset({"ppm"}),
    "carbon_monoxide": frozenset({"mg/m³", "ppb", "ppm", "μg/m³"}),
    "conductivity": frozenset({"S/cm", "mS/cm", "μS/cm"}),
    "current": frozenset({"A", "mA", "μA"}),
    "data_rate": frozenset(
        {
            "B/s",
            "GB/s",
            "Gbit/s",
            "GiB/s",
            "KiB/s",
            "MB/s",
            "Mbit/s",
            "MiB/s",
            "bit/s",
            "kB/s",
            "kbit/s",
        }
    ),
    "data_size": frozenset(
        {
            "B",
            "EB",
            "EiB",
            "GB",
            "Gbit",
            "GiB",
            "KiB",
            "MB",
            "Mbit",
            "MiB",
            "PB",
            "PiB",
            "TB",
            "TiB",
            "YB",
            "YiB",
            "ZB",
            "ZiB",
            "bit",
            "kB",
            "kbit",
        }
    ),
    "distance": frozenset({"cm", "ft", "in", "km", "m", "mi", "mm", "nmi", "yd"}),
    "duration": frozenset({"d", "h", "min", "ms", "s", "μs"}),
    "energy": frozenset(
        {
            "GJ",
            "GWh",
            "Gcal",
            "J",
            "MJ",
            "MWh",
            "Mcal",
            "TWh",
            "Wh",
            "cal",
            "kJ",
            "kWh",
            "kcal",
            "mWh",
            "thm",
        }
    ),
    "energy_distance": frozenset({"Wh/km", "kWh/100km", "km/kWh", "mi/kWh"}),
    "energy_storage": frozenset(
        {
            "GJ",
            "GWh",
            "Gcal",
            "J",
            "MJ",
            "MWh",
            "Mcal",
            "TWh",
            "Wh",
            "cal",
            "kJ",
            "kWh",
            "kcal",
            "mWh",
            "thm",
        }
    ),
    "frequency": frozenset({"GHz", "Hz", "MHz", "kHz", "mHz"}),
    "gas": frozenset({"CCF", "L", "MCF", "ft³", "m³"}),
    "humidity": frozenset({"%"}),
    "illuminance": frozenset({"lx"}),
    "irradiance": frozenset({"BTU/(h⋅ft²)", "W/m²"}),
    "moisture": frozenset({"%"}),
    "nitrogen_dioxide": frozenset({"ppb", "ppm", "μg/m³"}),
    "nitrogen_monoxide": frozenset({"ppb", "μg/m³"}),
    "nitrous_oxide": frozenset({"μg/m³"}),
    "ozone": frozenset({"ppb", "ppm", "μg/m³"}),
    "ph": frozenset({None}),
    "pm1": frozenset({"μg/m³"}),
    "pm10": frozenset({"μg/m³"}),
    "pm25": frozenset({"μg/m³"}),
    "pm4": frozenset({"μg/m³"}),
    "power": frozenset({"GW", "MW", "TW", "W", "kW", "mW"}),
    "power_factor": frozenset({None, "%"}),
    "precipitation": frozenset({"cm", "in", "mm"}),
    "precipitation_intensity": frozenset({"in/d", "in/h", "mm/d", "mm/h"}),
    "pressure": frozenset(
        {
            "Pa",
            "atm",
            "bar",
            "cbar",
            "hPa",
            "inHg",
            "inH₂O",
            "kPa",
            "mPa",
            "mbar",
            "mmHg",
            "psi",
        }
    ),
    "radon": frozenset({"Bq/m³", "pCi/L"}),
    "reactive_energy": frozenset({"kvarh", "varh"}),
    "reactive_power": frozenset({"kvar", "mvar", "var"}),
    "signal_strength": frozenset({"dB", "dBm"}),
    "sound_pressure": frozenset({"dB", "dBA"}),
    "speed": frozenset(
        {
            "Beaufort",
            "ft/s",
            "in/d",
            "in/h",
            "in/s",
            "km/h",
            "kn",
            "m/min",
            "m/s",
            "mm/d",
            "mm/h",
            "mm/s",
            "mph",
        }
    ),
    "sulphur_dioxide": frozenset({"ppb", "μg/m³"}),
    "temperature": frozenset({"K", "°C", "°F"}),
    "temperature_delta": frozenset({"K", "°C", "°F"}),
    "volatile_organic_compounds": frozenset({"mg/m³", "μg/m³"}),
    "volatile_organic_compounds_parts": frozenset({"ppb", "ppm"}),
    "voltage": frozenset({"MV", "V", "kV", "mV", "μV"}),
    "volume": frozenset({"CCF", "L", "MCF", "fl. oz.", "ft³", "gal", "mL", "m³"}),
    "volume_flow_rate": frozenset(
        {
            "L/h",
            "L/min",
            "L/s",
            "ft³/min",
            "gal/d",
            "gal/h",
            "gal/min",
            "mL/s",
            "m³/h",
            "m³/min",
            "m³/s",
        }
    ),
    "volume_storage": frozenset(
        {"CCF", "L", "MCF", "fl. oz.", "ft³", "gal", "mL", "m³"}
    ),
    "water": frozenset({"CCF", "L", "MCF", "ft³", "gal", "m³"}),
    "weight": frozenset({"g", "kg", "lb", "mg", "oz", "st", "μg"}),
    "wind_direction": frozenset({"°"}),
    "wind_speed": frozenset(
        {"Beaufort", "ft/s", "in/s", "km/h", "kn", "m/min", "m/s", "mm/s", "mph"}
    ),
}

# The units that HA converts into each other, by device class.
CONVERTER_UNITS: dict[str, frozenset[str | None]] = {
    "absolute_humidity": frozenset({"g/m³", "mg/m³", "μg/m³"}),
    "apparent_power": frozenset({"VA", "kVA", "mVA"}),
    "area": frozenset(
        {"ac", "cm²", "ft²", "ha", "in²", "km²", "mi²", "mm²", "m²", "yd²"}
    ),
    "atmospheric_pressure": frozenset(
        {
            "Pa",
            "atm",
            "bar",
            "cbar",
            "hPa",
            "inHg",
            "inH₂O",
            "kPa",
            "mPa",
            "mbar",
            "mmHg",
            "psi",
        }
    ),
    "blood_glucose_concentration": frozenset({"mg/dL", "mmol/L"}),
    "carbon_monoxide": frozenset({"mg/m³", "ppb", "ppm", "μg/m³"}),
    "conductivity": frozenset({"S/cm", "mS/cm", "μS/cm"}),
    "current": frozenset({"A", "mA", "μA"}),
    "data_rate": frozenset(
        {
            "B/s",
            "GB/s",
            "Gbit/s",
            "GiB/s",
            "KiB/s",
            "MB/s",
            "Mbit/s",
            "MiB/s",
            "bit/s",
            "kB/s",
            "kbit/s",
        }
    ),
    "data_size": frozenset(
        {
            "B",
            "EB",
            "EiB",
            "GB",
            "Gbit",
            "GiB",
            "KiB",
            "MB",
            "Mbit",
            "MiB",
            "PB",
            "PiB",
            "TB",
            "TiB",
            "YB",
            "YiB",
            "ZB",
            "ZiB",
            "bit",
            "kB",
            "kbit",
        }
    ),
    "distance": frozenset({"cm", "ft", "in", "km", "m", "mi", "mm", "nmi", "yd"}),
    "duration": frozenset({"d", "h", "min", "ms", "s", "w", "μs"}),
    "energy": frozenset(
        {
            "GJ",
            "GWh",
            "Gcal",
            "J",
            "MJ",
            "MWh",
            "Mcal",
            "TWh",
            "Wh",
            "cal",
            "kJ",
            "kWh",
            "kcal",
            "mWh",
            "thm",
        }
    ),
    "energy_distance": frozenset({"Wh/km", "kWh/100km", "km/kWh", "mi/kWh"}),
    "energy_storage": frozenset(
        {
            "GJ",
            "GWh",
            "Gcal",
            "J",
            "MJ",
            "MWh",
            "Mcal",
            "TWh",
            "Wh",
            "cal",
            "kJ",
            "kWh",
            "kcal",
            "mWh",
            "thm",
        }
    ),
    "frequency": frozenset({"GHz", "Hz", "MHz", "kHz", "mHz"}),
    "gas": frozenset({"CCF", "L", "MCF", "fl. oz.", "ft³", "gal", "mL", "m³"}),
    "nitrogen_dioxide": frozenset({"ppb", "ppm", "μg/m³"}),
    "nitrogen_monoxide": frozenset({"ppb", "μg/m³"}),
    "ozone": frozenset({"ppb", "ppm", "μg/m³"}),
    "power": frozenset({"BTU/h", "GW", "MW", "TW", "W", "kW", "mW"}),
    "power_factor": frozenset({None, "%", "ppb", "ppm"}),
    "precipitation": frozenset({"cm", "ft", "in", "km", "m", "mi", "mm", "nmi", "yd"}),
    "precipitation_intensity": frozenset(
        {
            "Beaufort",
            "ft/s",
            "in/d",
            "in/h",
            "in/s",
            "km/h",
            "kn",
            "m/min",
            "m/s",
            "mm/d",
            "mm/h",
            "mm/s",
            "mph",
        }
    ),
    "pressure": frozenset(
        {
            "Pa",
            "atm",
            "bar",
            "cbar",
            "hPa",
            "inHg",
            "inH₂O",
            "kPa",
            "mPa",
            "mbar",
            "mmHg",
            "psi",
        }
    ),
    "radon": frozenset({"Bq/m³", "pCi/L"}),
    "reactive_energy": frozenset({"kvarh", "varh"}),
    "reactive_power": frozenset({"kvar", "mvar", "var"}),
    "speed": frozenset(
        {
            "Beaufort",
            "ft/s",
            "in/d",
            "in/h",
            "in/s",
            "km/h",
            "kn",
            "m/min",
            "m/s",
            "mm/d",
            "mm/h",
            "mm/s",
            "mph",
        }
    ),
    "sulphur_dioxide": frozenset({"ppb", "μg/m³"}),
    "temperature": frozenset({"K", "°C", "°F"}),
    "temperature_delta": frozenset({"K", "°C", "°F"}),
    "volatile_organic_compounds": frozenset({"g/m³", "mg/m³", "μg/m³"}),
    "volatile_organic_compounds_parts": frozenset({None, "%", "ppb", "ppm"}),
    "voltage": frozenset({"MV", "V", "kV", "mV", "μV"}),
    "volume": frozenset({"CCF", "L", "MCF", "fl. oz.", "ft³", "gal", "mL", "m³"}),
    "volume_flow_rate": frozenset(
        {
            "L/h",
            "L/min",
            "L/s",
            "ft³/min",
            "gal/d",
            "gal/h",
            "gal/min",
            "mL/s",
            "m³/h",
            "m³/min",
            "m³/s",
        }
    ),
    "volume_storage": frozenset(
        {"CCF", "L", "MCF", "fl. oz.", "ft³", "gal", "mL", "m³"}
    ),
    "water": frozenset({"CCF", "L", "MCF", "fl. oz.", "ft³", "gal", "mL", "m³"}),
    "weight": frozenset({"g", "kg", "lb", "mg", "oz", "st", "μg"}),
    "wind_speed": frozenset(
        {
            "Beaufort",
            "ft/s",
            "in/d",
            "in/h",
            "in/s",
            "km/h",
            "kn",
            "m/min",
            "m/s",
            "mm/d",
            "mm/h",
            "mm/s",
            "mph",
        }
    ),
}

# The state class ``measurement_angle`` takes only these units and classes.
ANGLE_UNITS = frozenset({"°"})
ANGLE_DEVICE_CLASSES = frozenset(
    {"area", "data_size", "distance", "duration", "precipitation", "wind_direction"}
)


def canonical(unit: str | None) -> str | None:
    """The spelling of ``unit`` that HA uses."""
    return unit if unit is None else AMBIGUOUS_UNITS.get(unit, unit)


# More spellings that HA Core reads as one unit at the same scale: EQUIVALENT_UNITS
# of components/sensor/recorder.py in HA Core 2026.11.1, equal in 2026.10.4. Only
# ``scale_name`` reads them: no spec accepts a unit because it is here.
_SAME_SCALE_UNITS = {
    "BTU/(h\u00d7ft\u00b2)": "BTU/(h\u22c5ft\u00b2)",
    "dBa": "dBA",
    "RPM": "rpm",
    "ft3": "ft\u00b3",
    "m3": "m\u00b3",
    "ft\u00b3/m": "ft\u00b3/min",
}


def scale_name(unit: str | None) -> str | None:
    """One spelling for all the units in which a number means the same."""
    return None if unit is None else _SAME_SCALE_UNITS.get(unit, canonical(unit))


def same_unit(first: str | None, second: str | None) -> bool:
    """True when a number means the same in both units."""
    return scale_name(first) == scale_name(second)


def fits(device_class: str, unit: str | None) -> bool:
    """True when HA permits ``unit`` for ``device_class``."""
    units = DEVICE_CLASS_UNITS.get(device_class)
    return units is None or canonical(unit) in units


def converts(device_class: str | None, unit: str | None, to: str) -> bool:
    """True when HA can show a sensor with ``unit`` in the unit ``to``."""
    if canonical(unit) == to:
        return True
    units = CONVERTER_UNITS.get(device_class or "", frozenset())
    return canonical(unit) in units and to in units
