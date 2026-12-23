"""Tests for the health, metrics, and web UI HTTP servers."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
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


def _start(manager: Any, handler: Any, host: str = "127.0.0.1") -> tuple[Any, Any, int]:
    started = start_http_server("test", handler, host, 0, manager)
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
            assert data["devices"]["junctek_km140f"]["connection_quality"] == 100.0
            assert "last_valid_data_age" in data["devices"]["junctek_km140f"]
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

    def test_api_history_csv_export(
        self, make_config: MakeConfig, tmp_path: Path
    ) -> None:
        fixture = ManagerFixture(make_config())
        persistence = DataPersistence(str(tmp_path / "history.db"))
        persistence.insert({"voltage": 12.4, "soc": 66.0}, device_id="junctek_km140f")
        fixture.manager.persistence = persistence
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, headers = _get(
                f"http://127.0.0.1:{port}/api/history.csv?device_id=junctek_km140f"
            )
            assert status == 200
            assert "text/csv" in headers["Content-Type"]
            assert "attachment" in headers["Content-Disposition"]
            lines = body.strip().splitlines()
            assert lines[0].startswith("id,timestamp,device_id,voltage")
            assert "junctek_km140f" in lines[1]
            assert "12.4" in lines[1]
        finally:
            server.shutdown()
            server.server_close()

    def test_api_history_csv_without_persistence(self, make_config: MakeConfig) -> None:
        fixture = ManagerFixture(make_config())
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, headers = _get(f"http://127.0.0.1:{port}/api/history.csv")
            assert status == 200
            assert "text/csv" in headers["Content-Type"]
            assert body.strip().startswith("id,timestamp,device_id")
            assert len(body.strip().splitlines()) == 1
        finally:
            server.shutdown()
            server.server_close()

    def test_invalid_device_id_rejected_without_header_injection(
        self, make_config: MakeConfig
    ) -> None:
        fixture = ManagerFixture(make_config())
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            injected = "x%0d%0aX-Injected:%20yes"
            for path in (
                f"/api/history?device_id={injected}",
                f"/api/history.csv?device_id={injected}",
                f"/api/energy?days=7&device_id={injected}",
                "/api/history.csv?device_id=bad%2Fid",
                "/api/history.csv?device_id=good%0A",
            ):
                status, body, headers = _get(f"http://127.0.0.1:{port}{path}")
                assert status == 400
                assert json.loads(body) == {"error": "invalid device_id"}
                assert "X-Injected" not in headers
                assert "Content-Disposition" not in headers
        finally:
            server.shutdown()
            server.server_close()

    def test_api_energy_daily_statistics(
        self, make_config: MakeConfig, tmp_path: Path
    ) -> None:
        fixture = ManagerFixture(make_config())
        persistence = DataPersistence(str(tmp_path / "energy.db"))
        persistence.insert(
            {"charge_kwh": 10.0, "discharge_kwh": 5.0},
            device_id="junctek_km140f",
        )
        persistence.insert(
            {"charge_kwh": 12.5, "discharge_kwh": 6.0},
            device_id="junctek_km140f",
        )
        fixture.manager.persistence = persistence
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, _headers = _get(
                f"http://127.0.0.1:{port}/api/energy?days=7&device_id=junctek_km140f"
            )
            assert status == 200
            rows = json.loads(body)
            assert len(rows) == 1
            assert rows[0]["charged_kwh"] == 2.5
            assert rows[0]["discharged_kwh"] == 1.0
            assert rows[0]["samples"] == 2
            # Invalid days falls back to the default instead of failing.
            status, body, _headers = _get(
                f"http://127.0.0.1:{port}/api/energy?days=bad"
            )
            assert status == 200
            assert len(json.loads(body)) == 1
        finally:
            server.shutdown()
            server.server_close()

    def test_index_includes_graph_and_energy_sections(
        self, make_config: MakeConfig
    ) -> None:
        fixture = ManagerFixture(make_config())
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, _headers = _get(f"http://127.0.0.1:{port}/")
            assert status == 200
            assert "<canvas" in body
            assert "Daily Energy" in body
            assert "/api/history.csv" in body
            assert "Connection quality" in body
        finally:
            server.shutdown()
            server.server_close()

    def test_index_renders_energy_card_and_csv_link_per_device(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(
            monitor_hosts=("10.0.0.1", "10.0.0.2"),
            device_name="Bank",
        )
        fixture = ManagerFixture(config)
        bridges = []
        for index, spec in enumerate(build_device_specs(config)):
            bridge = DeviceBridge(
                spec,
                config,
                fixture.publisher,  # type: ignore[arg-type]
            )
            bridge.state.tcp_connected = True
            bridge.state.last_published_values = {
                "voltage": 12.3 + index,
                "soc": 55.0,
            }
            bridges.append(bridge)
        fixture.manager.bridges = bridges
        server, _thread, port = _start(fixture.manager, WebUIHandler)
        try:
            status, body, _headers = _get(f"http://127.0.0.1:{port}/")
            assert status == 200
            assert body.count('class="card energy-card"') == 2
            assert 'id="energy-body-0"' in body
            assert 'id="energy-body-1"' in body
            assert 'href="/api/history.csv?device_id=junctek_km140f"' in body
            assert 'href="/api/history.csv?device_id=junctek_km140f_2"' in body
            assert 'const devices = ["junctek_km140f", "junctek_km140f_2"];' in body
            assert "<h1>KM140F Battery Monitor</h1>" in body
            assert "Bank 2" in body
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
            assert "km140f_connection_quality" in body
            assert "km140f_frames_received_total" in body
            assert "km140f_frames_invalid_total" in body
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


def test_start_http_server_supports_ipv6_loopback(make_config: MakeConfig) -> None:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        pytest.skip("IPv6 loopback is unavailable")
    fixture = ManagerFixture(make_config())
    server, _thread, port = _start(fixture.manager, HealthCheckHandler, host="::1")
    try:
        status, body, _headers = _get(f"http://[::1]:{port}/health")
        assert status == 200
        assert json.loads(body)["healthy"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_start_http_server_ipv6_wildcard_accepts_ipv4_healthcheck(
    make_config: MakeConfig,
) -> None:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::", 0))
    except OSError:
        pytest.skip("IPv6 wildcard binding is unavailable")
    fixture = ManagerFixture(make_config())
    server, _thread, port = _start(fixture.manager, HealthCheckHandler, host="::")
    try:
        status, body, _headers = _get(f"http://127.0.0.1:{port}/health")
        assert status == 200
        assert json.loads(body)["healthy"] is True
    finally:
        server.shutdown()
        server.server_close()
