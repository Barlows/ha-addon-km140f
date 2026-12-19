"""Shared pytest configuration and helpers."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "km140f"))

from km140f_app.config import Config

MakeConfig = Callable[..., Config]


class StubResult:
    def __init__(self, rc: int = 0) -> None:
        self.rc = rc


class StubPublisher:
    """Thread-safe test double for MqttPublisher."""

    def __init__(self, connected: bool = True, rc: int = 0) -> None:
        self.connected = connected
        self.rc = rc
        self.messages: list[tuple[str, str, bool]] = []
        self._buffer_size = 0
        self.metrics = {
            "mqtt_reconnects": 0,
            "messages_published": 0,
            "messages_buffered": 0,
            "messages_dropped": 0,
            "buffer_size": 0,
        }

    def publish(self, topic: str, payload: str, retain: bool = False) -> bool:
        if not self.connected or self.rc != 0:
            self._buffer_size += 1
            self.metrics["messages_buffered"] += 1
            self.metrics["buffer_size"] = self._buffer_size
            return False
        self.messages.append((topic, payload, retain))
        self.metrics["messages_published"] += 1
        return True

    def stop(self) -> None:
        self.connected = False

    def snapshot(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "buffer_size": self._buffer_size,
            "metrics": dict(self.metrics),
        }

    def payloads_for(self, topic: str) -> list[str]:
        return [payload for t, payload, _r in self.messages if t == topic]

    def last_json(self, topic: str) -> dict[str, Any]:
        return cast(dict[str, Any], json.loads(self.payloads_for(topic)[-1]))


@pytest.fixture
def make_config(tmp_path: Path) -> MakeConfig:
    def _make(**overrides: Any) -> Config:
        base = Config(
            monitor_hosts=("192.168.0.204",),
            sw_version="test",
            enable_persistence=False,
            db_path=str(tmp_path / "km140f.db"),
            fallback_file_path=str(tmp_path / "fallback.jsonl"),
            enable_alerts=True,
        )
        return replace(base, **overrides)

    return _make
