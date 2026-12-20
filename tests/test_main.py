"""Tests for the add-on entry point wiring."""

from __future__ import annotations

import signal
from typing import Any

import pytest

import km140f as entry


class TestMain:
    def test_invalid_config_exits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MONITOR_PORT", "not-a-port")
        with pytest.raises(SystemExit) as exc_info:
            entry.main()
        assert exc_info.value.code == 1

    def test_main_wires_manager_signals_and_reload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for key in (
            "ENABLE_METRICS",
            "ENABLE_HEALTH_CHECK",
            "ENABLE_WEB_UI",
            "ENABLE_PERSISTENCE",
        ):
            monkeypatch.setenv(key, "false")
        monkeypatch.setenv("MONITOR_PORT", "8899")
        monkeypatch.delenv("MONITOR_HOSTS", raising=False)

        events: list[str] = []

        class FakeManager:
            def __init__(self, config: Any) -> None:
                self.config = config
                events.append("init")

            def start(self) -> None:
                events.append("start")

            def reload(self) -> bool:
                events.append("reload")
                return True

            def shutdown(self) -> None:
                events.append("shutdown")

        class FakeEvent:
            on_first_wait: Any = None

            def __init__(self) -> None:
                self._set = False
                self._waited = False

            def set(self) -> None:
                self._set = True

            def clear(self) -> None:
                self._set = False

            def is_set(self) -> bool:
                return self._set

            def wait(self, timeout: float) -> bool:
                del timeout
                if not self._waited:
                    self._waited = True
                    if FakeEvent.on_first_wait is not None:
                        FakeEvent.on_first_wait()
                return self._set

        handlers: dict[int, Any] = {}

        def fake_signal(signum: int, handler: Any) -> None:
            handlers[signum] = handler
            if signum == signal.SIGHUP and hasattr(signal, "SIGHUP"):
                handler(signum, None)

        def on_first_wait() -> None:
            handlers[signal.SIGTERM](signal.SIGTERM, None)

        FakeEvent.on_first_wait = staticmethod(on_first_wait)
        monkeypatch.setattr(entry, "BridgeManager", FakeManager)
        monkeypatch.setattr(entry.threading, "Event", FakeEvent)
        monkeypatch.setattr(entry.signal, "signal", fake_signal)

        entry.main()
        assert events == ["init", "start", "reload", "shutdown"]
        assert signal.SIGTERM in handlers
        assert signal.SIGINT in handlers


class _FakeHTTPServer:
    def __init__(self, name: str, port: int) -> None:
        self.name = name
        self.port = port
        self.shutdown_calls = 0
        self.close_calls = 0

    def shutdown(self) -> None:
        self.shutdown_calls += 1

    def server_close(self) -> None:
        self.close_calls += 1


class _Recorder:
    def __init__(self) -> None:
        self.logging_calls: list[tuple[str, str]] = []
        self.start_calls: list[tuple[str, str, int]] = []
        self.servers: list[_FakeHTTPServer] = []


class _FakeManager:
    def __init__(
        self,
        config: Any,
        *,
        reload_result: bool,
        next_config: Any = None,
    ) -> None:
        self.config = config
        self._reload_result = reload_result
        self._next_config = next_config

    def start(self) -> None:
        pass

    def reload(self) -> bool:
        if self._reload_result and self._next_config is not None:
            self.config = self._next_config
        return self._reload_result

    def shutdown(self) -> None:
        pass


class _FakeEvent:
    on_first_wait: Any = None

    def __init__(self) -> None:
        self._set = False
        self._waited = False

    def set(self) -> None:
        self._set = True

    def clear(self) -> None:
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def wait(self, timeout: float) -> bool:
        del timeout
        if not self._waited:
            self._waited = True
            if _FakeEvent.on_first_wait is not None:
                _FakeEvent.on_first_wait()
        return self._set


def _run_main_with_reload(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reload_result: bool,
    next_config: Any = None,
) -> _Recorder:
    monkeypatch.setenv("MONITOR_PORT", "8899")
    monkeypatch.setenv("ENABLE_METRICS", "false")
    monkeypatch.setenv("ENABLE_HEALTH_CHECK", "true")
    monkeypatch.setenv("ENABLE_WEB_UI", "true")
    monkeypatch.setenv("ENABLE_PERSISTENCE", "false")
    monkeypatch.setenv("HEALTH_CHECK_PORT", "8081")
    monkeypatch.setenv("WEB_UI_PORT", "8082")
    monkeypatch.delenv("MONITOR_HOSTS", raising=False)

    recorder = _Recorder()

    def fake_start_http_server(
        name: str, handler: Any, host: str, port: int, manager: Any
    ) -> tuple[Any, object]:
        recorder.start_calls.append((name, host, port))
        server = _FakeHTTPServer(name, port)
        recorder.servers.append(server)
        return server, object()

    def fake_setup_logging(level: str, log_format: str) -> None:
        recorder.logging_calls.append((level, log_format))

    def make_manager(config: Any) -> _FakeManager:
        return _FakeManager(
            config, reload_result=reload_result, next_config=next_config
        )

    handlers: dict[int, Any] = {}

    def fake_signal(signum: int, handler: Any) -> None:
        handlers[signum] = handler
        if signum == signal.SIGHUP and hasattr(signal, "SIGHUP"):
            handler(signum, None)

    def on_first_wait() -> None:
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    _FakeEvent.on_first_wait = staticmethod(on_first_wait)
    monkeypatch.setattr(entry, "BridgeManager", make_manager)
    monkeypatch.setattr(entry.threading, "Event", _FakeEvent)
    monkeypatch.setattr(entry.signal, "signal", fake_signal)
    monkeypatch.setattr(entry, "start_http_server", fake_start_http_server)
    monkeypatch.setattr(entry, "setup_logging", fake_setup_logging)

    entry.main()
    return recorder


class TestMainReload:
    def test_reload_port_change_restarts_servers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        recorder = _run_main_with_reload(
            monkeypatch,
            reload_result=True,
            next_config=entry.Config(health_check_port=9091),
        )

        assert recorder.start_calls == [
            ("Health check", "127.0.0.1", 8081),
            ("Web UI", "127.0.0.1", 8082),
            ("Health check", "127.0.0.1", 9091),
            ("Web UI", "127.0.0.1", 8082),
        ]
        assert [server.shutdown_calls for server in recorder.servers] == [1, 1, 1, 1]
        assert [server.close_calls for server in recorder.servers] == [1, 1, 1, 1]
        assert recorder.logging_calls == [("INFO", "text"), ("INFO", "text")]

    def test_reload_unchanged_listener_settings_does_not_restart(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        recorder = _run_main_with_reload(
            monkeypatch,
            reload_result=True,
            next_config=entry.Config(log_level="DEBUG"),
        )

        assert recorder.start_calls == [
            ("Health check", "127.0.0.1", 8081),
            ("Web UI", "127.0.0.1", 8082),
        ]
        assert [server.shutdown_calls for server in recorder.servers] == [1, 1]
        assert recorder.logging_calls == [("INFO", "text"), ("DEBUG", "text")]

    def test_failed_reload_preserves_servers_and_logging(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        recorder = _run_main_with_reload(monkeypatch, reload_result=False)

        assert recorder.start_calls == [
            ("Health check", "127.0.0.1", 8081),
            ("Web UI", "127.0.0.1", 8082),
        ]
        assert [server.shutdown_calls for server in recorder.servers] == [1, 1]
        assert recorder.logging_calls == [("INFO", "text")]
