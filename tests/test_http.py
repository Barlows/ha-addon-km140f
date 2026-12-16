"""Tests for the health, metrics, and web UI HTTP servers."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from conftest import MakeConfig, StubPublisher
from km140f_app.bridge import BridgeManager, DeviceBridge
from km140f_app.config import Config, build_device_specs
from km140f_app.http_servers import (
    HealthCheckHandler,
    MetricsHandler,
    WebUIHandler,
    start_http_server,
)
from km140f_app.persistence import DataPersistence


class ManagerFixture:
    def __init__(self, config: Config) -> None:
        self.manager = BridgeManager(config)
        self.publisher = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            self.publisher,  # type: ignore[arg-type]
        )
        bridge.state.tcp_connected = True
        bridge.state.last_published_values = {"voltage": 12.3, "soc": 55.0}
        bridge.state.metrics["tcp_reconnects"] = 2
        self.bridge = bridge
        self.manager.bridges = [bridge]
        self.manager.publisher = self.publisher  # type: ignore[assignment]


def _get(url: str) -> tuple[int, str, dict[str, str]]:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return (
                response.status,
                response.read().decode(),
                dict(response.headers.items()),
            )
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), dict(exc.headers.items())


def _start(manager: Any, handler: Any) -> tuple[Any, Any, int]:
    started = start_http_server("test", handler, "127.0.0.1", 0, manager)
    assert started is not None
    server, thread = started
    return server, thread, server.server_port


class TestHealthHandler:
    def test_healthy_then_unhealthy(self, make_config: MakeConfig) -> None:
        fixture = ManagerFixture(make_config())
        server, _thread, port = _start(fixture.manager, HealthCheckHandler)
        try:
            status, body, headers = _get(f"http://127.0.0.1:{port}/health")
            assert status == 200
            data = json.loads(body)
            assert data["status"] == "healthy"
            assert data["healthy"] is True
            assert data["mqtt_connected"] is True
            assert data["devices"]["junctek_km140f"]["tcp_connected"] is True
            assert headers["Cache-Control"] == "no-store"

            fixture.bridge.state.tcp_connected = False
            status, body, _headers = _get(f"http://127.0.0.1:{port}/health")
            assert status == 503
            assert json.loads(body)["status"] == "unhealthy"

            fixture.bridge.state.tcp_connected = True
            fixture.publisher.connected = False
            status, _body, _headers = _get(f"http://127.0.0.1:{port}/health?x=1")
            assert status == 503
        finally:
            server.shutdown()
            server.server_close()

    def test_not_found_and_no_manager(self, make_config: MakeConfig) -> None:
        server, _thread, port = _start(None, HealthCheckHandler)
        try:
            status, body, _headers = _get(f"http://127.0.0.1:{port}/health")
            assert status == 503
            assert json.loads(body)["reason"] == "starting"
            status, _body, _headers = _get(f"http://127.0.0.1:{port}/other")
            assert status == 404
        finally:
            server.shutdown()
            server.server_close()


class TestWebUIHandler:
    def test_index_escapes_device_name_and_shows_values(
        self, make_config: MakeConfig
    ) -> None:
        fixture = ManagerFixture(make_config(device_name="<script>alert(1)</script>"))
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, _headers = _get(f"http://127.0.0.1:{port}/")
            assert status == 200
            assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
            assert "<script>alert(1)</script>" not in body
            assert "12.3" in body
            assert "Online" in body
        finally:
            server.shutdown()
            server.server_close()

    def test_api_data(self, make_config: MakeConfig) -> None:
        fixture = ManagerFixture(make_config())
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, _headers = _get(f"http://127.0.0.1:{port}/api/data")
            assert status == 200
            data = json.loads(body)
            assert data["junctek_km140f"]["voltage"] == 12.3
        finally:
            server.shutdown()
            server.server_close()

    def test_api_history(self, make_config: MakeConfig, tmp_path: Path) -> None:
        fixture = ManagerFixture(make_config())
        persistence = DataPersistence(str(tmp_path / "history.db"))
        persistence.insert({"voltage": 12.1}, device_id="junctek_km140f")
        fixture.manager.persistence = persistence
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, _headers = _get(
                f"http://127.0.0.1:{port}/api/history?limit=5&device_id=junctek_km140f"
            )
            assert status == 200
            rows = json.loads(body)
            assert len(rows) == 1
            assert rows[0]["voltage"] == 12.1
            status, empty_body, _headers = _get(
                f"http://127.0.0.1:{port}/api/history?limit=bad"
            )
            assert status == 200
            assert json.loads(empty_body)[0]["voltage"] == 12.1
        finally:
            server.shutdown()
            server.server_close()

    def test_api_history_without_persistence(self, make_config: MakeConfig) -> None:
        fixture = ManagerFixture(make_config())
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, _headers = _get(f"http://127.0.0.1:{port}/api/history")
            assert status == 200
            assert json.loads(body) == []
            status, _body, _headers = _get(f"http://127.0.0.1:{port}/missing")
            assert status == 404
        finally:
            server.shutdown()
            server.server_close()

    def test_no_manager_returns_503(self) -> None:
        server, _thread, port = _start(None, WebUIHandler)
        try:
            status, _body, _headers = _get(f"http://127.0.0.1:{port}/")
            assert status == 503
        finally:
            server.shutdown()
            server.server_close()


class TestMetricsHandler:
    def test_metrics_format(self, make_config: MakeConfig) -> None:
        fixture = ManagerFixture(make_config())
        fixture.publisher.metrics["messages_published"] = 7
        fixture.publisher.metrics["messages_buffered"] = 3
        fixture.publisher.metrics["messages_dropped"] = 1
        fixture.publisher.metrics["mqtt_reconnects"] = 1
        server, _thread, port = _start(fixture.manager, MetricsHandler)
        try:
            status, body, headers = _get(f"http://127.0.0.1:{port}/metrics")
            assert status == 200
            assert "text/plain" in headers["Content-Type"]
            assert 'km140f_tcp_connected{device="junctek_km140f"} 1' in body
            assert 'km140f_tcp_reconnects_total{device="junctek_km140f"} 2' in body
            assert "km140f_mqtt_connected 1" in body
            assert "km140f_mqtt_reconnects_total 1" in body
            assert "km140f_messages_published_total 7" in body
            assert "km140f_messages_buffered_total 3" in body
            assert "km140f_messages_dropped_total 1" in body
            assert "km140f_buffer_size 0" in body
            assert "km140f_uptime_seconds" in body
            status, _body, _headers = _get(f"http://127.0.0.1:{port}/nope")
            assert status == 404
        finally:
            server.shutdown()
            server.server_close()

    def test_metrics_without_manager(self) -> None:
        server, _thread, port = _start(None, MetricsHandler)
        try:
            status, body, _headers = _get(f"http://127.0.0.1:{port}/metrics")
            assert status == 200
            assert "km140f_mqtt_connected 0" in body
        finally:
            server.shutdown()
            server.server_close()


def test_start_http_server_port_in_use_returns_none(make_config: MakeConfig) -> None:
    fixture = ManagerFixture(make_config())
    server, _thread, port = _start(fixture.manager, HealthCheckHandler)
    try:
        assert (
            start_http_server(
                "dup", HealthCheckHandler, "127.0.0.1", port, fixture.manager
            )
            is None
        )
    finally:
        server.shutdown()
        server.server_close()
