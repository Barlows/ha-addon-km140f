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
