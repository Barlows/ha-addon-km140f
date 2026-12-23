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
from http.server import BaseHTTPRequestHandler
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

ServerList = list[tuple[ManagedHTTPServer, threading.Thread]]


def _http_listener_settings(config: Config) -> tuple[object, ...]:
    return (
        config.enable_health_check,
        config.health_check_port,
        config.enable_metrics,
        config.metrics_port,
        config.enable_web_ui,
        config.web_ui_port,
        config.http_bind_host,
    )


def _http_listener_definitions(
    config: Config,
) -> list[tuple[str, type[BaseHTTPRequestHandler], int]]:
    definitions: list[tuple[str, type[BaseHTTPRequestHandler], int]] = []
    if config.enable_health_check:
        definitions.append(
            ("Health check", HealthCheckHandler, config.health_check_port)
        )
    if config.enable_metrics:
        definitions.append(("Metrics", MetricsHandler, config.metrics_port))
    if config.enable_web_ui:
        definitions.append(("Web UI", WebUIHandler, config.web_ui_port))
    return definitions


def _start_http_servers(config: Config, manager: BridgeManager) -> ServerList | None:
    servers: ServerList = []
    for name, handler, port in _http_listener_definitions(config):
        server = start_http_server(
            name,
            handler,
            config.http_bind_host,
            port,
            manager,
        )
        if server is None:
            log.error(
                "Failed to start %s HTTP listener on %s:%d",
                name,
                config.http_bind_host,
                port,
            )
            _stop_http_servers(servers)
            return None
        servers.append(server)
    return servers


def _stop_http_servers(servers: ServerList) -> None:
    for http_server, _thread in servers:
        http_server.shutdown()
        http_server.server_close()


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
    active_http_config: Config | None = config
    servers = _start_http_servers(config, manager)
    if servers is None:
        log.error("Unable to start configured HTTP listeners; exiting")
        sys.exit(1)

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
            old_config = active_http_config
            try:
                reloaded = manager.reload()
            except Exception:
                log.exception(
                    "Unexpected error during configuration reload; "
                    "keeping existing configuration"
                )
                reloaded = False
            if reloaded:
                new_config = manager.config
                setup_logging(new_config.log_level, new_config.log_format)
                if old_config is None or _http_listener_settings(
                    new_config
                ) != _http_listener_settings(old_config):
                    _stop_http_servers(servers)
                    servers = []
                    new_servers = _start_http_servers(new_config, manager)
                    if new_servers is None:
                        if old_config is not None:
                            log.error(
                                "Failed to apply HTTP listener changes; "
                                "restoring previous listeners"
                            )
                            restored_servers = _start_http_servers(old_config, manager)
                            if restored_servers is None:
                                log.error("Failed to restore previous HTTP listeners")
                                active_http_config = None
                            else:
                                servers = restored_servers
                        else:
                            log.error("Failed to start HTTP listeners after reload")
                            active_http_config = None
                    else:
                        servers = new_servers
                        active_http_config = new_config
                else:
                    active_http_config = new_config
        stop_event.wait(0.5)

    manager.shutdown()
    _stop_http_servers(servers)
    log.info("Bridge exited cleanly.")


if __name__ == "__main__":
    main()
