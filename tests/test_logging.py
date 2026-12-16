"""Tests for logging setup (text and JSON formats)."""

from __future__ import annotations

import json
import logging

import pytest
from km140f_app.logging_setup import JSONFormatter, setup_logging


class TestLoggingSetup:
    def test_json_logging_outputs_structured_lines(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        setup_logging("INFO", "json")
        logging.getLogger("km140f.test").info("hello %s", "world")
        output = capsys.readouterr().out.strip()
        data = json.loads(output)
        assert data["level"] == "INFO"
        assert data["message"] == "hello world"
        assert data["logger"] == "km140f.test"
        assert "timestamp" in data
        assert data["timestamp"].endswith("+00:00")

    def test_text_logging_outputs_readable_lines(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        setup_logging("DEBUG", "text")
        logging.getLogger("km140f.test").debug("debug message")
        output = capsys.readouterr().out
        assert "[DEBUG]" in output
        assert "debug message" in output

    def test_json_formatter_includes_exception(self) -> None:
        formatter = JSONFormatter()
        try:
            raise ValueError("boom")
        except ValueError:
            record = logging.LogRecord(
                "km140f.test",
                logging.ERROR,
                __file__,
                1,
                "failed",
                (),
                exc_info=__import__("sys").exc_info(),
            )
        data = json.loads(formatter.format(record))
        assert "ValueError: boom" in data["exception"]
