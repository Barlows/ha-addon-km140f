#!/usr/bin/env python3
"""Junctek KM140F — TCP to MQTT bridge entry point.

Connects to one or more monitor WiFi modules (port 8899), parses :A= and :C=
lines, and publishes sensor data to Home Assistant via MQTT Discovery.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
from typing import Any

from km140f_app.bridge import BridgeManager
from km140f_app.config import Config, load_config, load_runtime_environ
from km140f_app.http_servers import (
    HealthCheckHandler,
    ManagedHTTPServer,
    MetricsHandler,
    WebUIHandler,
    start_http_server,
)
from km140f_app.logging_setup import setup_logging

log = logging.getLogger("km140f")


def main() -> None:
    try:
        environment = load_runtime_environ()
    except ValueError as exc:
        config = Config()
        errors = [str(exc)]
    else:
        config, errors = load_config(environment)
    setup_logging(config.log_level, config.log_format)

    log.info("Starting Junctek KM140F TCP to MQTT bridge")
    if errors:
        for error in errors:
            log.error("Configuration error: %s", error)
        sys.exit(1)

    manager = BridgeManager(config)
    servers: list[tuple[ManagedHTTPServer, threading.Thread]] = []

    if config.enable_health_check:
        server = start_http_server(
            "Health check",
            HealthCheckHandler,
            config.http_bind_host,
            config.health_check_port,
            manager,
        )
        if server is not None:
            servers.append(server)
    if config.enable_metrics:
        server = start_http_server(
            "Metrics",
            MetricsHandler,
            config.http_bind_host,
            config.metrics_port,
            manager,
        )
        if server is not None:
            servers.append(server)
    if config.enable_web_ui:
        server = start_http_server(
            "Web UI",
            WebUIHandler,
            config.http_bind_host,
            config.web_ui_port,
            manager,
        )
        if server is not None:
            servers.append(server)

    manager.start()

    stop_event = threading.Event()
    reload_event = threading.Event()

    def handle_exit(signum: int, frame: Any) -> None:
        del signum, frame
        log.info("Received shutdown signal — stopping bridge...")
        stop_event.set()

    def handle_reload(signum: int, frame: Any) -> None:
        del signum, frame
        log.info("Received SIGHUP — scheduling configuration reload")
        reload_event.set()

    signal.signal(signal.SIGTERM, handle_exit)
    signal.signal(signal.SIGINT, handle_exit)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, handle_reload)

    while not stop_event.is_set():
        if reload_event.is_set():
            reload_event.clear()
            manager.reload()
        stop_event.wait(0.5)

    manager.shutdown()
    for http_server, _thread in servers:
        http_server.shutdown()
        http_server.server_close()
    log.info("Bridge exited cleanly.")


if __name__ == "__main__":
    main()
