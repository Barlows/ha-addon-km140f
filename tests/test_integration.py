"""Integration tests for the bridge against a mock TCP monitor."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from conftest import MakeConfig, StubPublisher
from km140f_app.bridge import BridgeState, DeviceBridge
from km140f_app.config import Config, build_device_specs
from km140f_app.protocol import parse_line


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class MockTCPServer:
    """Mock TCP server that periodically pushes :A= frames and answers :C."""

    def __init__(self) -> None:
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = int(self.server.getsockname()[1])
        self.running = False
        self.thread: threading.Thread | None = None
        self.received_data: list[bytes] = []
        self.connections = 0

    def start(self) -> None:
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve_connection(self, conn: socket.socket) -> None:
        conn.settimeout(0.05)
        last_send = 0.0
        while self.running:
            now = time.monotonic()
            if now - last_send >= 0.1:
                try:
                    conn.sendall(b":A=5200,10000,1,90,45000,1000\n")
                except OSError:
                    break
                last_send = now
            try:
                data = conn.recv(1024)
            except TimeoutError:
                continue
            except OSError:
                break
            if not data:
                break
            self.received_data.append(data)
            if b":C" in data:
                try:
                    conn.sendall(b":C=12345,67890\n")
                except OSError:
                    break
            elif b":A" in data:
                try:
                    conn.sendall(b":A=5200,10000,1,90,45000,1000\n")
                except OSError:
                    break

    def _serve(self) -> None:
        self.server.settimeout(0.1)
        while self.running:
            try:
                conn, _addr = self.server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            self.connections += 1
            with conn:
                self._serve_connection(conn)

    def stop(self) -> None:
        self.running = False
        if self.thread:
            self.thread.join(timeout=2)
        self.server.close()


class TestBridgeIntegration:
    def test_parse_line_with_mock_data(self) -> None:
        server = MockTCPServer()
        server.start()
        try:
            sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
            response = sock.recv(1024).decode().strip()
            sock.close()
            data = parse_line(response)
            assert data is not None
            assert data["voltage"] == 52.0
            assert data["current"] == 10.0
            assert data["soc"] == 45.0
        finally:
            server.stop()

    def test_bridge_receives_and_publishes_state(self, make_config: MakeConfig) -> None:
        server = MockTCPServer()
        server.start()
        config: Config = make_config(
            monitor_hosts=("127.0.0.1",),
            monitor_port=server.port,
            poll_c_interval=1,
            reconnect_delay=1,
            socket_timeout=1,
            stale_timeout=5,
        )
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.start()
        try:
            state_topic = bridge.state_topic
            assert wait_until(lambda: bool(stub.payloads_for(state_topic)), timeout=3)
            payload = stub.last_json(state_topic)
            assert payload["voltage"] == 52.0
            assert payload["current"] == 10.0
            assert payload["status"] == "Charging"
            assert ("junctek_km140f/availability", "online", True) in stub.messages
            assert wait_until(
                lambda: (
                    "charge_kwh"
                    in (
                        stub.payloads_for(state_topic)[-1]
                        if stub.payloads_for(state_topic)
                        else ""
                    )
                ),
                timeout=3,
            )
            assert stub.last_json(state_topic)["charge_kwh"] == 12.345
            # The poll command was sent to the monitor.
            assert any(b":C" in chunk for chunk in server.received_data)
        finally:
            bridge.stop()
            server.stop()

    def test_bridge_publishes_availability_offline_on_disconnect(
        self, make_config: MakeConfig
    ) -> None:
        server = MockTCPServer()
        server.start()
        config = make_config(
            monitor_hosts=("127.0.0.1",),
            monitor_port=server.port,
            poll_c_interval=60,
            reconnect_delay=1,
            socket_timeout=1,
            stale_timeout=5,
        )
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.start()
        try:
            assert wait_until(
                lambda: bool(stub.payloads_for(bridge.state_topic)), timeout=3
            )
            server.running = False
            server.stop()
            # Trigger reconnect/error by closing existing connection.
            assert wait_until(
                lambda: (
                    (
                        bridge.availability_topic,
                        "offline",
                        True,
                    )
                    in stub.messages
                ),
                timeout=3,
            )
        finally:
            bridge.stop()

    def test_bridge_state_defaults(self) -> None:
        state = BridgeState()
        assert state.tcp_connected is False
        assert state.last_published_values == {}
        assert state.metrics["tcp_reconnects"] == 0
        assert state.alert_state == "ok"

    def test_non_ascii_and_extra_unknown_frames_ignored(
        self, make_config: MakeConfig
    ) -> None:
        # Ensure parse_line tolerates bytes decoded with replacement characters.
        assert parse_line("\ufffd") is None
        bridge = DeviceBridge(
            build_device_specs(make_config())[0],
            make_config(),
            StubPublisher(),  # type: ignore[arg-type]
        )
        assert bridge.is_tcp_connected() is False
        snap: dict[str, Any] = bridge.snapshot()
        assert snap["last_data_age"] is None

    def test_energy_only_traffic_cannot_defeat_stale_watchdog(
        self, make_config: MakeConfig
    ) -> None:
        server = EnergyOnlyTCPServer()
        server.start()
        config = make_config(
            monitor_hosts=("127.0.0.1",),
            monitor_port=server.port,
            poll_c_interval=60,
            reconnect_delay=60,
            socket_timeout=1,
            stale_timeout=1,
        )
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.start()
        try:
            assert wait_until(lambda: bridge.is_tcp_connected(), timeout=2)
            assert (
                bridge.availability_topic,
                "online",
                True,
            ) in stub.messages
            assert wait_until(
                lambda: (bridge.availability_topic, "offline", True) in stub.messages,
                timeout=4,
            )
            snap = bridge.snapshot()
            assert snap["metrics"]["frames_received"] >= 3
            assert snap["tcp_connected"] is False
            assert (
                bridge.state.last_valid_energy_time
                > bridge.state.last_valid_battery_time
            )
        finally:
            bridge.stop()
            server.stop()

    def test_continuous_malformed_traffic_cannot_keep_bridge_healthy(
        self, make_config: MakeConfig
    ) -> None:
        server = GarbageTCPServer()
        server.start()
        config = make_config(
            monitor_hosts=("127.0.0.1",),
            monitor_port=server.port,
            poll_c_interval=60,
            reconnect_delay=60,
            socket_timeout=1,
            stale_timeout=1,
        )
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.start()
        try:
            assert wait_until(
                lambda: (
                    ("junctek_km140f/availability", "offline", True) in stub.messages
                ),
                timeout=4,
            )
            snap = bridge.snapshot()
            assert snap["metrics"]["frames_received"] == 0
            assert snap["metrics"]["frames_invalid"] >= 1
            assert snap["tcp_connected"] is False
        finally:
            bridge.stop()
            server.stop()


class EnergyOnlyTCPServer:
    """Sends one valid battery frame, then only valid energy frames."""

    def __init__(self) -> None:
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = int(self.server.getsockname()[1])
        self.running = False
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        self.server.settimeout(0.1)
        while self.running:
            try:
                conn, _addr = self.server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(0.05)
                try:
                    conn.sendall(b":A=5200,10000,1,90,45000,1000\n")
                except OSError:
                    break
                charge = 1000
                while self.running:
                    charge += 1
                    try:
                        conn.sendall(f":C={charge},2000\n".encode())
                    except OSError:
                        break
                    try:
                        conn.recv(1024)
                    except (TimeoutError, OSError):
                        pass
                    time.sleep(0.05)

    def stop(self) -> None:
        self.running = False
        if self.thread:
            self.thread.join(timeout=2)
        self.server.close()


class GarbageTCPServer:
    """Mock TCP server that continuously sends lines that do not parse."""

    def __init__(self) -> None:
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = int(self.server.getsockname()[1])
        self.running = False
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        self.server.settimeout(0.1)
        while self.running:
            try:
                conn, _addr = self.server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(0.1)
                while self.running:
                    try:
                        conn.sendall(b"garbage line without protocol prefix\n")
                    except OSError:
                        break
                    time.sleep(0.05)
                    try:
                        conn.recv(1024)
                    except (TimeoutError, OSError):
                        pass

    def stop(self) -> None:
        self.running = False
        if self.thread:
            self.thread.join(timeout=2)
        self.server.close()
