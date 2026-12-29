"""BOEM-0140 units and desktop BHP screening rules for reported survey readings."""

import math
import re
from decimal import Decimal


KPA_PER_PSI = 6.894757293168
METERS_PER_FOOT = 0.3048
BHP_UNITS = {
    "SI_TIME": "h", "BHTST_TEMP": "°F", "BHTST_SI_PRSS": "psia",
    "BHTST_PRESSURE": "psia", "BHTST_MD": "ft", "BHTST_TVD": "ft",
}
WELLBORE_FIELDS = {
    "SI_TIME": "shut_in_time_source", "BHTST_TEMP": "temperature_source",
    "BHTST_SI_PRSS": "shut_in_pressure_source", "BHTST_PRESSURE": "pressure_source",
}

# Only a remark about test time or shut-in time can override the reported hours.
_TIME = r"\b(?:test[ -]time|shut[ -]?in[ -](?:times?|for)|s[./]?i\.? time)\b"
_NUMBER = r"(\d+(?:,\d{3})*(?:\.\d+)?)"
_DURATION = re.compile(r"[^.;\d]{0,50}" + _NUMBER + r"\s*\(?(hours?|hrs?|h|days?|d)\b")
_PRESSURE = r"(?:psi\s*\(?g\b|\d\s*(?:[mk]?pa|bar[ag]?)\b)"
_PSI_READING = r"(?<![\d.,])" + _NUMBER + r"\s*psi\s*\(?([ag])\b"
_MISSING = r"(?:is |was )?(?:not (?:available|recorded|reported|noted)|unavailable|missing)\b"
_MISSING_TUBING = r"\b(?:shut[ -]?in (?:tubing(?: press(?:ure)?)?|press(?:ure)?)|sitp) " + _MISSING
_MISSING_TEMP = r"(?:broken thermometer|no temp(?:erature)? recorded|\btemp(?:erature)? " + _MISSING + ")"
_TEMPERATURE = r"(?:°\s*c\b|\bcelsius\b|\bdeg\.?\s*c\b)"
_NONSTANDARD = {
    "SI_TIME": _TIME, "BHTST_TEMP": _TEMPERATURE + "|" + _MISSING_TEMP,
    "BHTST_PRESSURE": _PRESSURE, "BHTST_SI_PRSS": _PRESSURE + "|" + _MISSING_TUBING,
}
# These values require review. BSEE has not identified them as missing-value codes.
_SUSPECT = {
    "SI_TIME": (999,), "BHTST_TEMP": (999,),
    "BHTST_SI_PRSS": (88888, 99999), "BHTST_PRESSURE": (99999,),
}


def _exception_unit(field: str, value: float, remark: str) -> str:
    if field == "SI_TIME":
        # Compare the first stated duration at each marker. Later parentheses can be rounded.
        for marker in re.finditer(_TIME, remark):
            duration = _DURATION.match(remark, marker.end())
            if not duration:
                return "unverified"
            hours = Decimal(duration[1].replace(",", ""))
            if duration[2].startswith("d"):
                hours *= 24
            if hours != Decimal(str(value)):
                return "unverified"
        return "h"
    if field == "BHTST_TEMP" and re.search(_MISSING_TEMP, remark):
        return "suspect"
    if field == "BHTST_SI_PRSS" and re.search(_MISSING_TUBING, remark):
        return "suspect"
    if field in {"BHTST_PRESSURE", "BHTST_SI_PRSS"}:
        bases = {
            basis for reading, basis in re.findall(_PSI_READING, remark)
            if float(reading.replace(",", "")) == value
        }
        if bases == {"a"}:
            return "psia"
        if bases == {"g"} and "pressure gradient" not in remark:
            if (field == "BHTST_SI_PRSS") == ("tubing" in remark):
                return "psig"
    return "unverified"


def bhp_source_units(row: dict) -> dict[str, str]:
    units = BHP_UNITS.copy()
    remark = str(row.get("REMARK") or row.get("remark") or "").lower()
    for field, pattern in _NONSTANDARD.items():
        value = row.get(field, row.get(WELLBORE_FIELDS[field]))
        if value is None:
            continue
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            units[field] = "unverified"
            continue
        if not math.isfinite(value) or value <= 0 or value in _SUSPECT[field]:
            units[field] = "suspect"
        elif re.search(pattern, remark):
            units[field] = _exception_unit(field, value, remark)
    return units


def comparable_bhp(connection, source):
    """Screen reported values before computing hour-based or absolute-pressure metrics."""
    columns = {column.upper() for column in source.columns}
    has_remarks = "REMARK" in columns
    if has_remarks:
        connection.create_function("bhp_exception_unit", _exception_unit)
    replacements = []
    for field, pattern in _NONSTANDARD.items():
        if field not in columns:
            continue
        value = f"try_cast({field} AS DOUBLE)"
        suspect = ", ".join(map(str, _SUSPECT[field]))
        invalid = f"NOT isfinite({value}) OR {value} <= 0 OR {value} IN ({suspect})"
        expression = f"CASE WHEN {invalid} THEN NULL"
        if has_remarks:
            # Call Python only where the remark contains an exception marker.
            remark = "lower(coalesce(REMARK::VARCHAR, ''))"
            expression += (
                f" WHEN regexp_matches({remark}, '{pattern}') THEN "
                f"CASE WHEN bhp_exception_unit('{field}', {value}, {remark}) = '{BHP_UNITS[field]}' THEN {value} END"
            )
        replacements.append(f"{expression} ELSE {value} END AS {field}")
    return source.project(f"* REPLACE ({', '.join(replacements)})") if replacements else source


def bhp_metric_values(row: dict, units: dict[str, str]) -> dict:
    """Add unit-preserving equivalents to a raw BHP report."""
    factors = {"psia": ("kPa(a)", KPA_PER_PSI), "psig": ("kPa(g)", KPA_PER_PSI),
               "°F": ("°C", 5 / 9), "ft": ("m", METERS_PER_FOOT)}
    values = {}
    for field, unit in units.items():
        value = row.get(field)
        if value is None or unit not in factors:
            continue
        metric_unit, factor = factors[unit]
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(value):
            continue
        offset = 32 if unit == "°F" else 0
        values[field] = {"value": (value - offset) * factor, "unit": metric_unit}
    return values
