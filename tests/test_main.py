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
        reload_exception: Exception | None = None,
    ) -> None:
        self.config = config
        self._reload_result = reload_result
        self._next_config = next_config
        self._reload_exception = reload_exception

    def start(self) -> None:
        pass

    def reload(self) -> bool:
        if self._reload_exception is not None:
            raise self._reload_exception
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
    reload_exception: Exception | None = None,
    fail_start_ports: set[int] | None = None,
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
    failing_ports = fail_start_ports or set()

    def fake_start_http_server(
        name: str, handler: Any, host: str, port: int, manager: Any
    ) -> tuple[Any, object] | None:
        recorder.start_calls.append((name, host, port))
        if port in failing_ports:
            return None
        server = _FakeHTTPServer(name, port)
        recorder.servers.append(server)
        return server, object()

    def fake_setup_logging(level: str, log_format: str) -> None:
        recorder.logging_calls.append((level, log_format))

    def make_manager(config: Any) -> _FakeManager:
        return _FakeManager(
            config,
            reload_result=reload_result,
            next_config=next_config,
            reload_exception=reload_exception,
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

    def test_reload_exception_preserves_servers_and_logging(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        recorder = _run_main_with_reload(
            monkeypatch,
            reload_result=True,
            reload_exception=RuntimeError("unexpected reload failure"),
        )

        assert recorder.start_calls == [
            ("Health check", "127.0.0.1", 8081),
            ("Web UI", "127.0.0.1", 8082),
        ]
        assert [server.shutdown_calls for server in recorder.servers] == [1, 1]
        assert recorder.logging_calls == [("INFO", "text")]

    def test_reload_http_bind_failure_restores_old_listeners(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        recorder = _run_main_with_reload(
            monkeypatch,
            reload_result=True,
            next_config=entry.Config(health_check_port=9091),
            fail_start_ports={9091},
        )

        assert recorder.start_calls == [
            ("Health check", "127.0.0.1", 8081),
            ("Web UI", "127.0.0.1", 8082),
            ("Health check", "127.0.0.1", 9091),
            ("Health check", "127.0.0.1", 8081),
            ("Web UI", "127.0.0.1", 8082),
        ]
        assert [server.shutdown_calls for server in recorder.servers] == [1, 1, 1, 1]
        assert [server.close_calls for server in recorder.servers] == [1, 1, 1, 1]
        assert recorder.logging_calls == [("INFO", "text"), ("INFO", "text")]

    def test_startup_exits_when_http_listener_cannot_bind(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(SystemExit) as exc_info:
            _run_main_with_reload(
                monkeypatch,
                reload_result=False,
                fail_start_ports={8081},
            )
        assert exc_info.value.code == 1

    def test_reload_retries_http_listeners_after_failed_restore(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MONITOR_PORT", "8899")
        monkeypatch.setenv("ENABLE_METRICS", "false")
        monkeypatch.setenv("ENABLE_HEALTH_CHECK", "true")
        monkeypatch.setenv("ENABLE_WEB_UI", "false")
        monkeypatch.setenv("ENABLE_PERSISTENCE", "false")
        monkeypatch.setenv("HEALTH_CHECK_PORT", "8081")
        monkeypatch.delenv("MONITOR_HOSTS", raising=False)

        start_calls: list[int] = []
        created: list[_FakeHTTPServer] = []
        reload_configs = [
            entry.Config(
                enable_metrics=False,
                enable_web_ui=False,
                health_check_port=9091,
            ),
            entry.Config(
                enable_metrics=False,
                enable_web_ui=False,
                health_check_port=8081,
            ),
        ]
        # Startup succeeds (1), reload to 9091 fails (2), restore to 8081 fails (3),
        # second reload back to 8081 succeeds (4).
        attempt = 0

        def fake_start_http_server(
            name: str, handler: Any, host: str, port: int, manager: Any
        ) -> tuple[Any, object] | None:
            nonlocal attempt
            del handler, host, manager
            attempt += 1
            start_calls.append(port)
            if attempt in (2, 3):
                return None
            server = _FakeHTTPServer(name, port)
            created.append(server)
            return server, object()

        class SequencingManager:
            def __init__(self, config: Any) -> None:
                self.config = config
                self._index = 0

            def start(self) -> None:
                pass

            def reload(self) -> bool:
                self.config = reload_configs[self._index]
                self._index += 1
                return True

            def shutdown(self) -> None:
                pass

        handlers: dict[int, Any] = {}
        wait_count = 0

        class MultiWaitEvent:
            def __init__(self) -> None:
                self._set = False

            def set(self) -> None:
                self._set = True

            def clear(self) -> None:
                self._set = False

            def is_set(self) -> bool:
                return self._set

            def wait(self, timeout: float) -> bool:
                nonlocal wait_count
                del timeout
                wait_count += 1
                if wait_count == 1:
                    handlers[signal.SIGHUP](signal.SIGHUP, None)
                else:
                    handlers[signal.SIGTERM](signal.SIGTERM, None)
                return self._set

        def fake_signal(signum: int, handler: Any) -> None:
            handlers[signum] = handler
            if signum == signal.SIGHUP and hasattr(signal, "SIGHUP"):
                handler(signum, None)

        monkeypatch.setattr(entry, "BridgeManager", SequencingManager)
        monkeypatch.setattr(entry.threading, "Event", MultiWaitEvent)
        monkeypatch.setattr(entry.signal, "signal", fake_signal)
        monkeypatch.setattr(entry, "start_http_server", fake_start_http_server)
        monkeypatch.setattr(entry, "setup_logging", lambda *_args: None)

        entry.main()
        assert start_calls == [8081, 9091, 8081, 8081]
        assert [server.shutdown_calls for server in created] == [1, 1]


def test_start_http_servers_cleans_up_partial_listeners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = entry.Config(
        enable_health_check=True,
        health_check_port=8081,
        enable_metrics=True,
        metrics_port=8080,
        enable_web_ui=False,
    )
    created: list[_FakeHTTPServer] = []

    def fake_start(
        name: str, handler: Any, host: str, port: int, manager: Any
    ) -> tuple[Any, object] | None:
        if port == 8080:
            return None
        server = _FakeHTTPServer(name, port)
        created.append(server)
        return server, object()

    monkeypatch.setattr(entry, "start_http_server", fake_start)
    assert entry._start_http_servers(config, entry.BridgeManager(config)) is None
    assert [server.shutdown_calls for server in created] == [1]
    assert [server.close_calls for server in created] == [1]
