"""Unit tests for KM140F protocol parsing and framing functions."""

from __future__ import annotations

import pytest
from km140f_app.protocol import (
    MAX_LINE_BYTES,
    detect_voltage_class,
    extract_lines,
    parse_a,
    parse_c,
    parse_frame,
    parse_line,
)


class TestParseA:
    def test_basic_charging(self) -> None:
        result = parse_a(["1200", "5000", "1", "120", "80000", "1000"])
        assert result is not None
        assert result["voltage"] == 12.0
        assert result["current"] == 5.0
        assert result["power"] == 60.0
        assert result["remaining_capacity"] == 80.0
        assert result["time_remaining"] == 120
        assert result["set_capacity"] == 100.0
        assert result["soc"] == 80.0
        assert result["status"] == "Charging"

    def test_basic_discharging(self) -> None:
        result = parse_a(["1200", "5000", "0", "120", "80000", "1000"])
        assert result is not None
        assert result["current"] == -5.0
        assert result["power"] == -60.0
        assert result["status"] == "Discharging"

    def test_zero_capacity_yields_unknown_soc(self) -> None:
        result = parse_a(["1200", "0", "1", "0", "0", "0"])
        assert result is not None
        assert result["soc"] is None

    def test_soc_clamped_high(self) -> None:
        result = parse_a(["1200", "0", "1", "0", "150000", "1000"])
        assert result is not None
        assert result["soc"] == 100.0

    def test_soc_clamped_low(self) -> None:
        result = parse_a(["1200", "0", "0", "0", "0", "1000"])
        assert result is not None
        assert result["soc"] == 0.0

    def test_short_frame(self) -> None:
        assert parse_a(["1200", "5000"]) is None

    def test_invalid_values(self) -> None:
        assert parse_a(["abc", "def", "1", "120", "80000", "1000"]) is None

    def test_invalid_direction(self) -> None:
        assert parse_a(["1200", "5000", "2", "120", "80000", "1000"]) is None

    def test_extra_fields_ignored(self) -> None:
        result = parse_a(
            ["1200", "5000", "1", "120", "80000", "1000", "extra", "fields"]
        )
        assert result is not None
        assert result["voltage"] == 12.0


class TestParseC:
    def test_basic(self) -> None:
        result = parse_c(["12345", "67890"])
        assert result is not None
        assert result["charge_kwh"] == 12.345
        assert result["discharge_kwh"] == 67.89

    def test_zero_values(self) -> None:
        result = parse_c(["0", "0"])
        assert result is not None
        assert result["charge_kwh"] == 0.0
        assert result["discharge_kwh"] == 0.0

    def test_short_frame(self) -> None:
        assert parse_c(["12345"]) is None

    def test_invalid_values(self) -> None:
        assert parse_c(["abc", "def"]) is None


class TestParseLine:
    def test_a_line(self) -> None:
        result = parse_line(":A=1200,5000,1,120,80000,1000")
        assert result is not None
        assert result["voltage"] == 12.0

    def test_c_line(self) -> None:
        result = parse_line(":C=12345,67890")
        assert result is not None
        assert result["charge_kwh"] == 12.345

    def test_empty_line(self) -> None:
        assert parse_line("") is None

    def test_whitespace_only(self) -> None:
        assert parse_line("   ") is None

    def test_unknown_line(self) -> None:
        assert parse_line(":X=123,456") is None

    def test_a_in_middle_not_matched(self) -> None:
        assert parse_line("prefix:A=1200,5000,1,120,80000,1000") is None

    def test_c_in_middle_not_matched(self) -> None:
        assert parse_line("prefix:C=12345,67890") is None

    def test_a_with_trailing_comma(self) -> None:
        result = parse_line(":A=1200,5000,1,120,80000,1000,")
        assert result is not None
        assert result["voltage"] == 12.0

    def test_c_with_trailing_comma(self) -> None:
        result = parse_line(":C=12345,67890,")
        assert result is not None
        assert result["charge_kwh"] == 12.345

    def test_crlf_line_endings(self) -> None:
        lines, rest, dropped = extract_lines(b":A=1200,5000,1,120,80000,1000\r\n")
        assert lines == [b":A=1200,5000,1,120,80000,1000\r"]
        assert rest == b""
        assert dropped is False
        result = parse_line(lines[0].decode().strip())
        assert result is not None


class TestParseFrame:
    def test_battery_frame_type(self) -> None:
        parsed = parse_frame(":A=1200,5000,1,120,80000,1000")
        assert parsed is not None
        frame_type, data = parsed
        assert frame_type == "battery"
        assert data["voltage"] == 12.0

    def test_energy_frame_type(self) -> None:
        parsed = parse_frame(":C=12345,67890")
        assert parsed is not None
        frame_type, data = parsed
        assert frame_type == "energy"
        assert data["charge_kwh"] == 12.345

    def test_malformed_a_frame_returns_none(self) -> None:
        assert parse_frame(":A=bad,values") is None

    def test_unknown_line_returns_none(self) -> None:
        assert parse_frame(":X=1,2") is None


class TestExtractLines:
    def test_multiple_lines_and_partial_tail(self) -> None:
        lines, rest, dropped = extract_lines(b"one\ntwo\nthr")
        assert lines == [b"one", b"two"]
        assert rest == b"thr"
        assert dropped is False

    def test_oversized_complete_line_dropped(self) -> None:
        lines, rest, dropped = extract_lines(b"ok\n" + b"x" * 20 + b"\nnext\n", 10)
        assert lines == [b"ok", b"next"]
        assert rest == b""
        assert dropped is True

    def test_oversized_unterminated_tail_discarded(self) -> None:
        lines, rest, dropped = extract_lines(b"ok\n" + b"x" * 20, 10)
        assert lines == [b"ok"]
        assert rest == b""
        assert dropped is True

    def test_default_limit(self) -> None:
        payload = b"a" * (MAX_LINE_BYTES + 1) + b"\n"
        lines, rest, dropped = extract_lines(payload)
        assert lines == []
        assert rest == b""
        assert dropped is True


class TestVoltageClassDetection:
    def test_12v_pack(self) -> None:
        assert detect_voltage_class(13.2) == (12.0, 11.0, 14.4)

    def test_24v_pack(self) -> None:
        assert detect_voltage_class(26.4) == (24.0, 22.0, 28.8)

    def test_48v_pack(self) -> None:
        assert detect_voltage_class(52.7) == (48.0, 44.0, 57.6)

    def test_48v_pack_charging(self) -> None:
        assert detect_voltage_class(56.4)[0] == 48.0

    def test_12v_pack_is_not_judged_by_48v_limits(self) -> None:
        _nominal, _low, high = detect_voltage_class(13.8)
        assert 13.8 < high

    def test_48v_pack_does_not_trigger_low_alert(self) -> None:
        _nominal, low, _high = detect_voltage_class(52.7)
        assert 52.7 > low


@pytest.mark.parametrize(
    ("reading", "nominal"),
    [
        (14.6, 12.0),
        (20.0, 24.0),
        (29.2, 24.0),
        (29.4, 24.0),
        (31.0, 24.0),
        (33.0, 36.0),
        (38.4, 36.0),
        (44.0, 48.0),
        (58.4, 48.0),
    ],
)
def test_voltage_class_allows_for_charging(reading: float, nominal: float) -> None:
    assert detect_voltage_class(reading)[0] == nominal


@pytest.mark.parametrize("prefix", [":A=", ":C="])
def test_oversized_number_is_an_invalid_frame(prefix: str) -> None:
    assert parse_frame(prefix + "9" * 400 + ",1,1,1,1,1") is None
