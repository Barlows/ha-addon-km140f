"""Alert evaluation, hysteresis, and battery chemistry profiles."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .config import Config
from .protocol import AMBIGUOUS_36_48_RANGE, detect_voltage_class
from .state import BridgeState

log = logging.getLogger("km140f.alerts")

# Recovery ratios (low, high) relative to the nominal pack voltage for common
# battery chemistries. ``auto`` keeps the generic thresholds derived from the
# detected 12/24/36/48 V band.
CHEMISTRY_RATIOS: dict[str, tuple[float, float]] = {
    "lead_acid": (11.0 / 12.0, 14.4 / 12.0),
    "agm": (11.0 / 12.0, 14.6 / 12.0),
    "gel": (11.0 / 12.0, 14.2 / 12.0),
    "lifepo4": (10.0 / 12.0, 14.6 / 12.0),
    "lithium_ion": (9.6 / 12.0, 14.6 / 12.0),
}
CHEMISTRIES = ("auto", *CHEMISTRY_RATIOS)


def thresholds_for(nominal: float, chemistry: str) -> tuple[float, float]:
    """Return (low, high) voltage alert thresholds for a pack."""
    ratio = CHEMISTRY_RATIOS.get(chemistry)
    if ratio is not None and nominal > 0:
        return round(nominal * ratio[0], 2), round(nominal * ratio[1], 2)
    _nominal, low, high = detect_voltage_class(nominal)
    return low, high


def update_voltage_class(
    state: BridgeState,
    config: Config,
    voltage: float,
    nominal_override: float | None = None,
    chemistry: str = "auto",
) -> None:
    """Latch nominal voltage after two consistent observations.

    An explicit nominal voltage override skips detection entirely. Thresholds
    are kept in sync with the latched nominal value, never with a transient
    reading from a different band.
    """
    if nominal_override is not None and nominal_override > 0:
        state.nominal_voltage = nominal_override
        state.volts_min, state.volts_max = thresholds_for(nominal_override, chemistry)
        state.volts_auto = False
        state.pending_nominal = 0.0
        state.pending_count = 0
        return

    nominal, _low, _high = detect_voltage_class(voltage)
    low, high = thresholds_for(nominal, chemistry)

    if state.nominal_voltage == 0.0:
        if state.pending_nominal == nominal:
            state.pending_count += 1
        else:
            state.pending_nominal = nominal
            state.pending_count = 1
        if state.pending_count >= 2:
            state.nominal_voltage = nominal
            state.volts_min = low
            state.volts_max = high
            state.pending_nominal = 0.0
            state.pending_count = 0
            ambiguous_low, ambiguous_high = AMBIGUOUS_36_48_RANGE
            if ambiguous_low <= voltage <= ambiguous_high:
                log.warning(
                    "%.2fV fits both a 36V and a 48V pack; assumed %.0fV. "
                    "Set nominal_voltage to fix the pack size",
                    voltage,
                    nominal,
                )
        return

    outside_latched = abs(voltage - state.nominal_voltage) / state.nominal_voltage > 0.5
    if outside_latched:
        if state.pending_nominal == nominal:
            state.pending_count += 1
        else:
            state.pending_nominal = nominal
            state.pending_count = 1
        if state.pending_count >= 2:
            state.nominal_voltage = nominal
            state.volts_min = low
            state.volts_max = high
            state.pending_nominal = 0.0
            state.pending_count = 0
    else:
        state.pending_nominal = 0.0
        state.pending_count = 0


@dataclass(frozen=True)
class AlertEvaluation:
    """Result of evaluating the latest frame."""

    active_keys: list[str]
    details: list[str]
    state: str


def evaluate_alerts(
    state: BridgeState,
    config: Config,
    data: dict[str, Any],
    nominal_override: float | None = None,
    chemistry: str = "auto",
    refresh_voltage_class: bool = True,
) -> AlertEvaluation:
    """Evaluate alerts from the measurements present in ``data``.

    Only measurements present in the frame are re-evaluated. Alerts for absent
    measurements are preserved, so an energy-only ``:C`` frame can never clear
    a genuine low-SOC or voltage alert. Hysteresis requires the value to recover
    past the threshold plus a margin before an alert is cleared.

    ``refresh_voltage_class=False`` skips nominal-voltage latching when the
    caller has already updated it for this frame, avoiding double-counting the
    two-sample confirmation.
    """
    active: dict[str, str] = {}
    voltage = data.get("voltage")
    if voltage is not None:
        if refresh_voltage_class:
            update_voltage_class(
                state, config, float(voltage), nominal_override, chemistry
            )
        vmin = config.alert_voltage_min
        if vmin is None and state.nominal_voltage:
            vmin = state.volts_min
        vmax = config.alert_voltage_max
        if vmax is None and state.nominal_voltage:
            vmax = state.volts_max

        recovery = max(0.0, config.alert_voltage_hysteresis)
        was_low = "voltage_low" in state.active_alerts
        was_high = "voltage_high" in state.active_alerts
        low_active = vmin is not None and (
            voltage < vmin or (was_low and voltage < vmin + recovery)
        )
        high_active = vmax is not None and (
            voltage > vmax or (was_high and voltage > vmax - recovery)
        )
        if low_active:
            active["voltage_low"] = f"voltage_low: {voltage}V < {vmin}V"
        elif high_active:
            active["voltage_high"] = f"voltage_high: {voltage}V > {vmax}V"
    else:
        for key in ("voltage_low", "voltage_high"):
            if key in state.active_alerts:
                active[key] = f"{key}: active"

    soc = data.get("soc")
    if soc is not None:
        recovery_soc = max(config.alert_soc_min, config.alert_soc_recovery)
        was_low = "soc_low" in state.active_alerts
        soc_active = soc < config.alert_soc_min or (was_low and soc < recovery_soc)
        if soc_active:
            active["soc_low"] = f"soc_low: {soc}% < {config.alert_soc_min}%"
    elif "soc_low" in state.active_alerts:
        active["soc_low"] = "soc_low: active"

    for key in state.active_alerts:
        if key not in active and key not in (
            "voltage_low",
            "voltage_high",
            "soc_low",
        ):
            active[key] = f"{key}: active"

    ordered = [
        key for key in ("voltage_low", "voltage_high", "soc_low") if key in active
    ]
    ordered.extend(key for key in active if key not in ordered)
    details = [active[key] for key in ordered]
    return AlertEvaluation(
        active_keys=ordered,
        details=details,
        state="alert" if ordered else "ok",
    )
