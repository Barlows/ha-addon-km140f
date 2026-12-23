"""Tests for the configuration-aware container healthcheck helper."""

from __future__ import annotations

import runpy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self, cast


class FakeResponse:
    status = 200

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _healthcheck_namespace() -> dict[str, Any]:
    script = (
        Path(__file__).resolve().parent.parent
        / "km140f"
        / "rootfs"
        / "usr"
        / "local"
        / "bin"
        / "km140f-healthcheck"
    )
    return runpy.run_path(str(script))


def _healthcheck_globals() -> dict[str, Any]:
    namespace = _healthcheck_namespace()
    return cast(dict[str, Any], namespace["main"].__globals__)


def test_health_url_brackets_ipv6_literals_and_normalizes_wildcards() -> None:
    health_url: Any = _healthcheck_namespace()["health_url"]
    assert health_url("::1", "8081") == "http://[::1]:8081/health"
    assert health_url("2001:db8::5", "8081") == "http://[2001:db8::5]:8081/health"
    assert health_url("[::1]", "8081") == "http://[::1]:8081/health"
    assert health_url("0.0.0.0", "8081") == "http://127.0.0.1:8081/health"
    assert health_url("::", "8081") == "http://127.0.0.1:8081/health"
    assert health_url("[::]", "8081") == "http://127.0.0.1:8081/health"
    assert health_url("", "8081") == "http://127.0.0.1:8081/health"
    assert health_url("127.0.0.1", "9000") == "http://127.0.0.1:9000/health"


def test_main_honors_disabled_option() -> None:
    namespace = _healthcheck_globals()

    def load_options() -> dict[str, object]:
        return {"enable_health_check": False}

    namespace["_load_options"] = load_options
    assert namespace["main"]() == 0


def test_main_uses_configured_ipv6_url_and_reports_failure() -> None:
    namespace = _healthcheck_globals()
    seen: list[tuple[str, int]] = []

    def fake_urlopen(url: str, timeout: int = 5) -> FakeResponse:
        seen.append((url, timeout))
        return FakeResponse()

    namespace["_load_options"] = lambda: {
        "enable_health_check": True,
        "health_check_port": 9001,
        "http_bind_host": "::1",
    }
    namespace["urllib"] = SimpleNamespace(request=SimpleNamespace(urlopen=fake_urlopen))
    assert namespace["main"]() == 0
    assert seen == [("http://[::1]:9001/health", 5)]

    def failing_urlopen(url: str, timeout: int = 5) -> FakeResponse:
        raise OSError(url)

    namespace["urllib"] = SimpleNamespace(
        request=SimpleNamespace(urlopen=failing_urlopen)
    )
    assert namespace["main"]() == 1
