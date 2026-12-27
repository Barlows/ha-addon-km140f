"""Parsing and stream framing for the KM140F serial-over-TCP protocol."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("km140f.protocol")

# Hard limit for a single protocol line. Prevents unbounded memory growth if
# the device or network sends garbage without a newline.
MAX_LINE_BYTES = 4096

# (nominal, low, high) for common lead-acid/lithium pack sizes. Thresholds are
# derived from these so a 12 V install does not get 48 V limits, and vice versa.
VOLTAGE_BANDS: list[tuple[float, float, float]] = [
    (12.0, 11.0, 14.4),
    (24.0, 22.0, 28.8),
    (36.0, 33.0, 43.2),
    (48.0, 44.0, 57.6),
]


# Upper reading limit of the 12, 24 and 36 V classes. The 24 V limit leaves room
# for a charging 24 V pack (up to about 31 V), which is numerically closer to 36.
VOLTAGE_CLASS_LIMITS: tuple[float, float, float] = (16.0, 31.5, 41.15)

# A charging 36 V pack and a discharged 48 V pack both read in this range.
AMBIGUOUS_36_48_RANGE: tuple[float, float] = (40.0, 44.5)


def detect_voltage_class(voltage: float) -> tuple[float, float, float]:
    """Return (nominal, min, max) for the pack matching an observed voltage.

    Uses fixed reading ranges that allow for charging voltages, so a 24 V pack
    at 29 V is not mistaken for a 36 V pack.
    """
    for limit, band in zip(VOLTAGE_CLASS_LIMITS, VOLTAGE_BANDS, strict=False):
        if voltage < limit:
            return band
    return VOLTAGE_BANDS[-1]


def extract_lines(
    buffer: bytes, max_line_bytes: int = MAX_LINE_BYTES
) -> tuple[list[bytes], bytes, bool]:
    """Split a byte buffer into complete lines, guarding against huge lines.

    Returns ``(lines, remaining_buffer, dropped)``. Lines longer than
    ``max_line_bytes`` are discarded. If the remaining unterminated tail is
    longer than the limit it is discarded too and ``dropped`` is True.
    """
    lines: list[bytes] = []
    dropped = False
    while b"\n" in buffer:
        line, buffer = buffer.split(b"\n", 1)
        if len(line) > max_line_bytes:
            dropped = True
            continue
        lines.append(line)
    if len(buffer) > max_line_bytes:
        buffer = b""
        dropped = True
    return lines, buffer, dropped


def parse_a(fields: list[str]) -> dict[str, Any] | None:
    if len(fields) < 6:
        log.warning("Short A frame: %s", fields)
        return None

    if len(fields) > 6:
        log.debug("A frame has %d extra fields: %s", len(fields) - 6, fields[6:])

    try:
        raw_voltage = int(fields[0])
        raw_current = int(fields[1])
        direction = int(fields[2])
        if direction not in (0, 1):
            raise ValueError(f"invalid direction {direction!r}")
        charging = direction == 1
        mins = int(fields[3])
        ah_rem = int(fields[4]) / 1000.0
        capacity = int(fields[5]) / 10.0

        voltage = raw_voltage / 100.0
        current = raw_current / 1000.0
        signed_current = current if charging else -current

        # Calculated explicitly using integer scale first to limit float drift
        power = (raw_voltage * raw_current) / 100000.0
        signed_power = power if charging else -power

        soc: float | None
        if capacity > 0:
            soc = round((ah_rem / capacity) * 100.0, 1)
            soc = max(0.0, min(100.0, soc))
        else:
            # Capacity is not configured on the monitor yet; SOC is unknown.
            soc = None

        return {
            "voltage": round(voltage, 2),
            "current": round(signed_current, 2),
            "power": round(signed_power, 2),
            "remaining_capacity": round(ah_rem, 3),
            "time_remaining": mins,
            "set_capacity": round(capacity, 1),
            "soc": soc,
            "status": "Charging" if charging else "Discharging",
        }
    except (ValueError, OverflowError) as exc:
        log.warning("parse_a error: %s | fields=%s", exc, fields)
        return None


def parse_c(fields: list[str]) -> dict[str, Any] | None:
    if len(fields) < 2:
        log.warning("Short C frame: %s", fields)
        return None

    try:
        return {
            "charge_kwh": round(int(fields[0]) / 1000.0, 3),
            "discharge_kwh": round(int(fields[1]) / 1000.0, 3),
        }
    except (ValueError, OverflowError) as exc:
        log.warning("parse_c error: %s | fields=%s", exc, fields)
        return None


def parse_frame(line: str) -> tuple[str, dict[str, Any]] | None:
    """Parse a line and return ``(frame_type, data)``, or None if unknown.

    ``frame_type`` is ``"battery"`` for ``:A=`` frames and ``"energy"`` for
    ``:C=`` frames. Callers use it to evaluate alerts only against the
    measurements a frame actually contains.
    """
    line = line.strip()
    if not line:
        return None

    if line.startswith(":A="):
        fields = line[3:].rstrip(",").split(",")
        data = parse_a(fields)
        return ("battery", data) if data is not None else None

    if line.startswith(":C="):
        fields = line[3:].rstrip(",").split(",")
        data = parse_c(fields)
        return ("energy", data) if data is not None else None

    log.debug("Ignoring line: %r", line)
    return None


def parse_line(line: str) -> dict[str, Any] | None:
    parsed = parse_frame(line)
    return parsed[1] if parsed is not None else None
