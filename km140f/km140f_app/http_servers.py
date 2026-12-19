"""HTTP health check, Prometheus metrics, and web UI servers."""

from __future__ import annotations

import html
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .bridge import BridgeManager

log = logging.getLogger("km140f.http")


def _manager(handler: BaseHTTPRequestHandler) -> BridgeManager | None:
    return getattr(handler.server, "manager", None)


def _safe(value: Any) -> str:
    return html.escape(str(value), quote=True)


_CSV_HEADER = (
    "id,timestamp,device_id,voltage,current,power,remaining_capacity,"
    "time_remaining,set_capacity,soc,status,charge_kwh,discharge_kwh\n"
)

_WEB_UI_SCRIPT = """<script>
(function () {
  const devices = __DEVICES__;
  function drawChart(index, rows) {
    const canvas = document.getElementById('chart-' + index);
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#0f1629';
    ctx.fillRect(0, 0, w, h);
    ctx.font = '12px sans-serif';
    const data = rows.slice().reverse();
    const volts = data
      .map(function (row) { return row.voltage; })
      .filter(function (v) { return v !== null && v !== undefined; });
    if (volts.length < 2) {
      ctx.fillStyle = '#aaa';
      ctx.fillText('No history yet', 10, 20);
      return;
    }
    const min = Math.min.apply(null, volts);
    const max = Math.max.apply(null, volts);
    const span = (max - min) || 1;
    ctx.strokeStyle = '#00ff88';
    ctx.lineWidth = 2;
    ctx.beginPath();
    volts.forEach(function (v, i) {
      const x = 10 + (i / (volts.length - 1)) * (w - 20);
      const y = h - 10 - ((v - min) / span) * (h - 30);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.fillStyle = '#aaa';
    ctx.fillText('Voltage (V)  min ' + min.toFixed(2) + '  max ' + max.toFixed(2), 10, 16);
  }
  devices.forEach(function (id, index) {
    fetch('/api/history?limit=180&device_id=' + encodeURIComponent(id))
      .then(function (response) { return response.json(); })
      .then(function (rows) { drawChart(index, rows); })
      .catch(function () {});
  });
  function loadEnergy() {
    const url = '/api/energy?days=7' +
      (devices.length ? '&device_id=' + encodeURIComponent(devices[0]) : '');
    fetch(url)
      .then(function (response) { return response.json(); })
      .then(function (rows) {
        const body = document.getElementById('energy-body');
        if (!body) return;
        body.innerHTML = '';
        if (!rows.length) {
          const tr = document.createElement('tr');
          const td = document.createElement('td');
          td.colSpan = 4;
          td.textContent = 'No data yet';
          tr.appendChild(td);
          body.appendChild(tr);
          return;
        }
        rows.forEach(function (row) {
          const tr = document.createElement('tr');
          [
            row.day,
            Number(row.charged_kwh).toFixed(3),
            Number(row.discharged_kwh).toFixed(3),
            row.samples,
          ].forEach(function (value) {
            const td = document.createElement('td');
            td.textContent = String(value);
            tr.appendChild(td);
          });
          body.appendChild(tr);
        });
      })
      .catch(function () {});
  }
  loadEnergy();
})();
</script>"""


class _BaseHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass  # Suppress default request logging

    def _send(
        self,
        status: int,
        content_type: str,
        body: str | bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)


class WebUIHandler(_BaseHandler):
    """Simple web interface for live data and history."""

    def do_GET(self) -> None:
        manager = _manager(self)
        if manager is None:
            self._send(503, "application/json", '{"error": "not ready"}')
            return
        parsed = urlsplit(self.path)
        try:
            if parsed.path in ("/", "/index.html"):
                snapshot = manager.snapshot()
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    self._render_html(snapshot),
                    {"Cache-Control": "no-store"},
                )
            elif parsed.path == "/api/data":
                snapshot = manager.snapshot()
                payload = {
                    device["device_id"]: device["last_published_values"]
                    for device in snapshot["devices"]
                }
                self._send(
                    200,
                    "application/json; charset=utf-8",
                    json.dumps(payload),
                    {"Cache-Control": "no-store"},
                )
            elif parsed.path in ("/api/history", "/api/history.csv"):
                query = parse_qs(parsed.query)
                limit = 100
                if "limit" in query:
                    try:
                        limit = max(1, min(1000, int(query["limit"][0])))
                    except (ValueError, IndexError):
                        pass
                device_id = self._optional_device(query)
                if parsed.path == "/api/history.csv":
                    persistence = manager.persistence
                    if persistence is not None:
                        csv_text = persistence.export_csv(
                            limit=limit, device_id=device_id
                        )
                    else:
                        csv_text = _CSV_HEADER
                    filename = f"km140f-{device_id or 'history'}.csv"
                    self._send(
                        200,
                        "text/csv; charset=utf-8",
                        csv_text,
                        {
                            "Cache-Control": "no-store",
                            "Content-Disposition": (
                                f'attachment; filename="{filename}"'
                            ),
                        },
                    )
                    return
                rows: list[dict[str, Any]] = []
                persistence = manager.persistence
                if persistence is not None:
                    if device_id is None:
                        snapshot = manager.snapshot()
                        if snapshot["devices"]:
                            device_id = snapshot["devices"][0]["device_id"]
                    if device_id is not None:
                        rows = persistence.get_recent(limit=limit, device_id=device_id)
                self._send(
                    200,
                    "application/json; charset=utf-8",
                    json.dumps(rows),
                    {"Cache-Control": "no-store"},
                )
            elif parsed.path == "/api/energy":
                query = parse_qs(parsed.query)
                days = 7
                if "days" in query:
                    try:
                        days = max(1, min(365, int(query["days"][0])))
                    except (ValueError, IndexError):
                        pass
                device_id = self._optional_device(query)
                persistence = manager.persistence
                rows = (
                    persistence.get_daily_energy(device_id=device_id, days=days)
                    if persistence is not None
                    else []
                )
                self._send(
                    200,
                    "application/json; charset=utf-8",
                    json.dumps(rows),
                    {"Cache-Control": "no-store"},
                )
            else:
                self._send(404, "text/plain", "Not Found")
        except (BrokenPipeError, ConnectionResetError):
            pass  # Client disconnected before response was sent

    @staticmethod
    def _optional_device(query: dict[str, list[str]]) -> str | None:
        values = query.get("device_id")
        return values[0] if values else None

    def _render_html(self, snapshot: dict[str, Any]) -> str:
        device_cards = []
        device_ids: list[str] = []
        for index, device in enumerate(snapshot["devices"]):
            device_ids.append(str(device["device_id"]))
            values = device["last_published_values"]
            status_class = "online" if device["tcp_connected"] else "offline"
            status_label = "Online" if device["tcp_connected"] else "Offline"
            tiles = [
                ("Voltage (V)", "voltage"),
                ("Current (A)", "current"),
                ("Power (W)", "power"),
                ("State of Charge (%)", "soc"),
                ("Remaining Capacity (Ah)", "remaining_capacity"),
                ("Time Remaining (min)", "time_remaining"),
                ("Status", "status"),
            ]
            metric_html = "".join(
                '<div class="metric">'
                f'<div class="value">{_safe(values.get(key, "—"))}</div>'
                f'<div class="label">{_safe(label)}</div>'
                "</div>"
                for label, key in tiles
            )
            quality = device.get("connection_quality", 0.0)
            valid_age = device.get("last_valid_data_age")
            valid_age_text = (
                f"{float(valid_age):.1f}s" if valid_age is not None else "n/a"
            )
            last_error = device.get("last_error") or "none"
            device_cards.append(
                '<div class="card">'
                f"<h2>{_safe(device['device_name'])} "
                f'<span class="status {status_class}">{status_label}</span></h2>'
                f"{metric_html}"
                '<p class="diag">'
                f"Connection quality: {_safe(quality)}% | "
                f"Last valid reading: {_safe(valid_age_text)} | "
                f"Last error: {_safe(last_error)}"
                "</p>"
                f'<canvas id="chart-{index}" width="720" height="180"></canvas>'
                "</div>"
            )
        if not device_cards:
            device_cards.append('<div class="card">No devices configured.</div>')

        mqtt_connected = snapshot["mqtt_connected"]
        mqtt_class = "online" if mqtt_connected else "offline"
        mqtt_label = "Online" if mqtt_connected else "Offline"
        uptime = int(snapshot["uptime"])
        device_name = (
            snapshot["devices"][0]["device_name"]
            if snapshot["devices"]
            else "Junctek KM140F"
        )
        persistence_text = snapshot.get("persistence_available")
        persistence_label = (
            "n/a"
            if persistence_text is None
            else ("available" if persistence_text else "unavailable")
        )
        metrics = snapshot.get("metrics", {})
        first_device = device_ids[0] if device_ids else ""
        csv_link = f"/api/history.csv?device_id={html.escape(first_device, quote=True)}"
        script = _WEB_UI_SCRIPT.replace("__DEVICES__", json.dumps(device_ids))
        return f"""<!DOCTYPE html>
<html>
<head>
    <title>{_safe(device_name)}</title>
    <meta http-equiv="refresh" content="30">
    <style>
        body {{ font-family: sans-serif; margin: 20px; background: #1a1a2e; color: #eee; }}
        .card {{ background: #16213e; padding: 20px; border-radius: 10px; margin: 10px 0; }}
        .metric {{ display: inline-block; margin: 10px 20px 10px 0; }}
        .value {{ font-size: 2em; font-weight: bold; color: #00ff88; }}
        .label {{ font-size: 0.9em; color: #aaa; }}
        .diag {{ font-size: 0.85em; color: #aaa; }}
        .status {{ padding: 4px 10px; border-radius: 5px; display: inline-block; font-size: 0.6em; }}
        .online {{ background: #00ff88; color: #000; }}
        .offline {{ background: #ff4444; color: #fff; }}
        canvas {{ margin-top: 12px; max-width: 100%; background: #0f1629; border-radius: 6px; }}
        table {{ border-collapse: collapse; width: 100%; }}
        th, td {{ text-align: left; padding: 6px 8px; border-bottom: 1px solid #2a3550; }}
    </style>
</head>
<body>
    <h1>{_safe(device_name)}</h1>
    {"".join(device_cards)}
    <div class="card">
        <h2>Daily Energy</h2>
        <table>
            <thead><tr><th>Day</th><th>Charged (kWh)</th><th>Discharged (kWh)</th><th>Samples</th></tr></thead>
            <tbody id="energy-body"><tr><td colspan="4">Loading…</td></tr></tbody>
        </table>
        <p><a style="color:#00ff88" href="{csv_link}">Download CSV history</a></p>
    </div>
    <div class="card">
        <p>MQTT: <span class="status {mqtt_class}">{mqtt_label}</span></p>
        <p>Buffer: {int(snapshot["buffer_size"])} messages</p>
        <p>Dropped messages: {int(metrics.get("messages_dropped", 0))}</p>
        <p>Database: {_safe(persistence_label)}</p>
        <p>Uptime: {uptime}s</p>
    </div>
    {script}
</body>
</html>
"""


class HealthCheckHandler(_BaseHandler):
    """HTTP health check endpoint at /health."""

    def do_GET(self) -> None:
        manager = _manager(self)
        if urlsplit(self.path).path != "/health":
            self._send(404, "text/plain", "Not Found")
            return
        if manager is None:
            self._send(
                503,
                "application/json; charset=utf-8",
                json.dumps({"status": "unhealthy", "reason": "starting"}),
            )
            return
        snapshot = manager.snapshot()
        healthy = bool(snapshot["healthy"])
        devices = {
            device["device_id"]: {
                "tcp_connected": device["tcp_connected"],
                "last_data_age": device["last_data_age"],
                "last_valid_data_age": device.get("last_valid_data_age"),
                "connection_quality": device.get("connection_quality", 0.0),
                "active_alerts": device["active_alerts"],
                "last_error": device.get("last_error", ""),
            }
            for device in snapshot["devices"]
        }
        response = {
            "status": "healthy" if healthy else "unhealthy",
            "healthy": healthy,
            "tcp_connected": bool(devices)
            and all(d["tcp_connected"] for d in devices.values()),
            "mqtt_connected": snapshot["mqtt_connected"],
            "buffer_size": snapshot["buffer_size"],
            "connection_quality": snapshot.get("connection_quality", 0.0),
            "uptime": round(snapshot["uptime"], 1),
            "devices": devices,
        }
        self._send(
            200 if healthy else 503,
            "application/json; charset=utf-8",
            json.dumps(response),
            {"Cache-Control": "no-store"},
        )


def _metric_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class MetricsHandler(_BaseHandler):
    """Prometheus metrics endpoint at /metrics."""

    def do_GET(self) -> None:
        if urlsplit(self.path).path != "/metrics":
            self._send(404, "text/plain", "Not Found")
            return
        manager = _manager(self)
        snapshot = (
            manager.snapshot()
            if manager is not None
            else {
                "uptime": 0,
                "mqtt_connected": False,
                "buffer_size": 0,
                "metrics": {
                    "mqtt_reconnects": 0,
                    "messages_published": 0,
                    "messages_buffered": 0,
                    "messages_dropped": 0,
                },
                "devices": [],
            }
        )
        metrics = snapshot["metrics"]
        lines: list[str] = []
        lines.append("# HELP km140f_mqtt_connected MQTT connection status")
        lines.append("# TYPE km140f_mqtt_connected gauge")
        lines.append(f"km140f_mqtt_connected {1 if snapshot['mqtt_connected'] else 0}")
        lines.append("# HELP km140f_tcp_connected TCP connection status per device")
        lines.append("# TYPE km140f_tcp_connected gauge")
        for device in snapshot["devices"]:
            label = _metric_label(device["device_id"])
            lines.append(
                f'km140f_tcp_connected{{device="{label}"}} '
                f"{1 if device['tcp_connected'] else 0}"
            )
        lines.append(
            "# HELP km140f_tcp_reconnects_total Total TCP reconnections per device"
        )
        lines.append("# TYPE km140f_tcp_reconnects_total counter")
        for device in snapshot["devices"]:
            label = _metric_label(device["device_id"])
            reconnects = device["metrics"].get("tcp_reconnects", 0)
            lines.append(
                f'km140f_tcp_reconnects_total{{device="{label}"}} {reconnects}'
            )
        lines.append(
            "# HELP km140f_connection_quality Frame validity percentage per device"
        )
        lines.append("# TYPE km140f_connection_quality gauge")
        for device in snapshot["devices"]:
            label = _metric_label(device["device_id"])
            quality = device.get("connection_quality", 0.0)
            lines.append(f'km140f_connection_quality{{device="{label}"}} {quality}')
        lines.append(
            "# HELP km140f_frames_received_total Total valid frames per device"
        )
        lines.append("# TYPE km140f_frames_received_total counter")
        for device in snapshot["devices"]:
            label = _metric_label(device["device_id"])
            received = device["metrics"].get("frames_received", 0)
            lines.append(f'km140f_frames_received_total{{device="{label}"}} {received}')
        lines.append(
            "# HELP km140f_frames_invalid_total Total invalid frames per device"
        )
        lines.append("# TYPE km140f_frames_invalid_total counter")
        for device in snapshot["devices"]:
            label = _metric_label(device["device_id"])
            invalid = device["metrics"].get("frames_invalid", 0)
            lines.append(f'km140f_frames_invalid_total{{device="{label}"}} {invalid}')
        lines.append("# HELP km140f_mqtt_reconnects_total Total MQTT reconnections")
        lines.append("# TYPE km140f_mqtt_reconnects_total counter")
        lines.append(f"km140f_mqtt_reconnects_total {metrics['mqtt_reconnects']}")
        lines.append("# HELP km140f_messages_published_total Total messages published")
        lines.append("# TYPE km140f_messages_published_total counter")
        lines.append(f"km140f_messages_published_total {metrics['messages_published']}")
        lines.append("# HELP km140f_messages_buffered_total Total messages buffered")
        lines.append("# TYPE km140f_messages_buffered_total counter")
        lines.append(f"km140f_messages_buffered_total {metrics['messages_buffered']}")
        lines.append(
            "# HELP km140f_messages_dropped_total Total messages dropped from buffer"
        )
        lines.append("# TYPE km140f_messages_dropped_total counter")
        lines.append(f"km140f_messages_dropped_total {metrics['messages_dropped']}")
        lines.append("# HELP km140f_buffer_size Current buffered message count")
        lines.append("# TYPE km140f_buffer_size gauge")
        lines.append(f"km140f_buffer_size {snapshot['buffer_size']}")
        lines.append("# HELP km140f_uptime_seconds Uptime in seconds")
        lines.append("# TYPE km140f_uptime_seconds gauge")
        lines.append(f"km140f_uptime_seconds {snapshot['uptime']}")
        self._send(
            200,
            "text/plain; version=0.0.4; charset=utf-8",
            "\n".join(lines) + "\n",
            {"Cache-Control": "no-store"},
        )


class ManagedHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying a reference to the bridge manager."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        manager: BridgeManager | None,
    ) -> None:
        self.manager = manager
        super().__init__(server_address, handler)


def start_http_server(
    name: str,
    handler: type[BaseHTTPRequestHandler],
    host: str,
    port: int,
    manager: BridgeManager | None,
) -> tuple[ManagedHTTPServer, threading.Thread] | None:
    """Bind and start an HTTP server thread. Returns None if binding fails."""
    try:
        server = ManagedHTTPServer((host, port), handler, manager)
    except OSError as exc:
        log.warning("Failed to start %s server on %s:%d: %s", name, host, port, exc)
        return None
    thread = threading.Thread(
        target=server.serve_forever,
        name=f"http-{name}",
        daemon=True,
    )
    thread.start()
    log.info("%s server started on %s:%d", name, host, server.server_port)
    return server, thread
