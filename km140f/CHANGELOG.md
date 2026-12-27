# Changelog

## 2.6.4

### Bug Fixes
- **Charging 24 V packs are no longer detected as 36 V** — automatic detection now uses fixed reading ranges, so a 24 V pack read at up to 31.5 V stays 24 V instead of raising a false low-voltage alert.
- **Disconnected monitors stay unavailable in Home Assistant** — discovery now sets `availability_mode: all`. Previously the add-on's own `online` message could mark an unreachable monitor available with old readings. Diagnostic entities depend only on the add-on, so "Monitor Connected" can still report `0`.
- **A malformed frame no longer stops a monitor** — oversized numbers are rejected as invalid frames, and an unexpected error in a monitor thread is logged and followed by a reconnect.

### Known limitation
- 36 V and 48 V packs overlap between about 40 V and 44.5 V. Set `nominal_voltage` for these; the add-on logs a warning when it has to guess. A very flat 36 V pack (below 31.5 V) is read as 24 V until it charges above 36 V.

### Improvements
- Removed a placeholder video link from the tutorial.

## 2.6.3

### Bug Fixes
- **Standalone Docker / Compose boot fixed** — the s6 `run` script now only exports `bashio::config` options when `/data/options.json` exists, preserving environment variables in `docker compose up` and standalone `docker run` deployments.
- **Custom MQTT TLS CA certificates accessible in Home Assistant OS** — `config.yaml` now maps `ssl:ro` so custom CA bundles under `/ssl/` (e.g. `/ssl/ca.crt`) can be read inside the add-on container.
- **Undefined-safe MQTT discovery templates** — JSON sensor `value_template` definitions now use `value_json.get('<key>')`, preventing Home Assistant float-conversion errors on initial or partial `:A=`/`:C=` state payloads.
- **MQTT reconnect flush ordering fixed** — buffered payloads wait until `_on_mqtt_connected` finishes publishing discovery and reconciling per-device/bridge availability, preventing stale buffered availability from flashing out before reconciliation.
- **HTTP reload recovery and disconnect handling** — a SIGHUP reload that fails both new-port binding and fallback restoration now resets active listener tracking so subsequent reloads can recover; health and metrics handlers also silently ignore client `BrokenPipeError`/`ConnectionResetError`.
- **Non-finite float validation and IPv6 wildcard healthcheck** — `NaN` and `inf` float config values are rejected during load, and `km140f-healthcheck` now normalizes bracketed `[::]` to `127.0.0.1`.

### Improvements
- CI's Docker smoke test now runs the image's default s6 entrypoint instead of overriding it with `--entrypoint python3`.
- Multi-device web UI heading (`<h1>`) now matches the multi-device `<title>`, and README/WIKI documentation was updated for `/ssl` mapping, diagnostics entities, HTTP endpoints, and `docker compose`.
- Added regression tests covering MQTT connect flush order, discovery templates, non-finite float rejection, `[::]` healthcheck URLs, failed-restore reload recovery, and add-on packaging.

## 2.6.2

### Bug Fixes
- **Invalid MQTT TLS CA files are rejected before startup or reload** — `mqtt_tls_ca_cert` is now loaded as a CA bundle during validation, so malformed or unreadable certificates produce a configuration error instead of an `ssl.SSLError` while building the MQTT client. Reload prepares replacement components before stopping the running bridge and keeps the old configuration when preparation fails.
- **HTTP listener bind failures no longer leave the add-on without endpoints** — startup exits clearly if an enabled listener cannot bind, and a reload that cannot start the new listeners restores the previous listeners instead of silently losing health, metrics and web UI access. Enabled HTTP services must use distinct ports.
- **IPv6 HTTP bind addresses work** — `http_bind_host` accepts IPv6 literals such as `::1` and `::` (including bracketed forms). IPv6 wildcard listeners also accept IPv4 healthchecks, matching the healthcheck script.
- **SIGHUP reload is safer** — reload builds replacement MQTT and bridge components before tearing down the old ones, restores the previous components if starting the new ones fails, and keeps the running bridge and HTTP listeners alive when an unexpected reload error occurs.

### Improvements
- Added regression tests for TLS CA validation, duplicate HTTP ports, transactional HTTP listener startup/reload, IPv6 loopback and wildcard listeners, and reload rollback.
- Documentation updated for IPv6 binding, HTTP port uniqueness and TLS CA validation.

## 2.6.1

### Bug Fixes
- **Stale retained availability is reset after an ungraceful restart** — on every MQTT connect and Home Assistant birth, each monitor's availability is explicitly published as `online` or `offline` before the bridge availability goes `online`. A broker-retained `online` value can no longer expose stale battery readings for a monitor that has not reconnected.
- **Nominal voltage tracking works with alerts disabled** — valid battery frames now update the detected or configured nominal voltage before publishing state, even when `enable_alerts` is false, and alert evaluation no longer double-counts the two-sample confirmation.
- **CSV export and API device IDs are validated** — `device_id` query parameters must fully match the allowed identifier format, and HTTP header values reject CR/LF. This blocks response-header injection through `/api/history.csv` and returns `400` for invalid IDs on history, CSV, and energy endpoints.
- **SIGHUP reload reads saved Home Assistant options** — reload now merges `/data/options.json` over the process environment, so option changes are observed without restarting the add-on. Malformed or unreadable options abort the reload and keep the running configuration. Empty `mqtt_host` settings preserve the Supervisor MQTT service credentials resolved at startup, and explicit MQTT settings still take precedence.
- **Web UI supports multiple devices** — every configured monitor gets its own telemetry card, chart, Daily Energy table and CSV download link, with responsive layout, scrollable tables and visible keyboard focus.

### Improvements
- **CI validates the add-on image** — the pipeline now checks `docker compose config`, builds `km140f/Dockerfile`, verifies imports, scripts and healthcheck execution, then launches the image and smoke-tests the web UI.
- Documentation and release links updated for the 2.6.1 behaviour.

## 2.6.0

### Bug Fixes
- **Energy frames no longer clear active battery alerts** — alerts are evaluated only from the measurements present in a frame. A `:C=` frame no longer clears `soc_low` or voltage alerts; low-voltage alert hysteresis is applied on recovery.
- **Older buffered MQTT values can no longer overwrite newer publishes** — a successful publish removes any buffered entry for that topic, preserving newest-wins ordering.
- **Staleness detection ignores malformed and energy-only traffic** — the offline watchdog refreshes only on valid battery (`:A=`) frames, so a stream of unparseable data or `:C=` lines cannot mask a dead sensor.
- **Multi-device availability fixed** — the add-on publishes a bridge-level Last Will topic (`<base_device_id>/bridge/availability`) referenced by every monitor's discovery payload alongside its own availability topic, so HA entities become unavailable when the add-on stops, even for secondary devices. Configuration reloads also publish retained offline messages for replaced devices and the previous bridge availability topic.
- **Daily energy history corrected** — charged/discharged deltas are computed per device from consecutive cumulative readings, seeded by each device's last reading before the window, in local calendar days. This stops counters from different monitors being mixed, restores the first day's baseline and ignores counter resets instead of reporting negative or inflated totals.
- **Per-device override validation** — invalid effective device IDs, empty device names, non-positive `capacity_ah` values and duplicate effective device IDs across monitors are rejected.
- **Docker healthcheck now uses the configured ports and host** — the healthcheck script reads `/data/options.json` (with env fallbacks), brackets IPv6 literals and is skipped when `enable_health_check` is disabled.
- **Makefile lint parity** — `make lint` now runs `ruff format --check` before `ruff check`, matching the checks already enforced by CI.

### New Features & Improvements
- **Battery chemistry profiles** (`battery_chemistry`: `auto`, `lead_acid`, `agm`, `gel`, `lifepo4`, `lithium_ion`) with chemistry-specific voltage thresholds, plus explicit `nominal_voltage` and `battery_capacity_ah` overrides.
- **Alert hysteresis** via `alert_soc_recovery` and `alert_voltage_hysteresis`; SOC recovery uses `max(alert_soc_min, alert_soc_recovery)`.
- **Per-device configuration** via `device_config` JSON (host/index or list) for names, IDs, nominal voltage, chemistry, capacity and alert thresholds.
- **MQTT diagnostic entities** published to retained `<device_id>/diagnostics` at `diagnostics_interval` (monitor connected, valid reading age, connection quality, reconnects, frame counters, last error).
- **History graph and daily energy statistics** in the web UI, with new endpoints `GET /api/history.csv` and `GET /api/energy?days=N`; energy is aggregated per device from cumulative `charge_kwh`/`discharge_kwh` totals by local day (optionally filtered by `device_id`).
- **Connection quality metric** exposed in health/diagnostics and Prometheus metrics.
- **Health/metrics expanded** with per-device connection quality, frame counters and valid-data age.
- **Package split** — `bridge.py` split into `bridge`, `mqtt`, `alerts`, `state`, and `manager` modules; `protocol.parse_frame()` added while keeping backwards-compatible exports.
- **Tests expanded** from 113 to 151, coverage 92%, covering alert correctness, MQTT ordering, bridge availability and reload cleanup, config override validation, CSV/energy APIs including resets/window baselines, energy-only staleness, IPv6/config-aware healthcheck behaviour and diagnostics.
- README updated with new options, entities, features, endpoints and release notes.

## 2.5.0

### Bug Fixes
- **MQTT disconnect callback fixed for paho-mqtt v2** — `on_disconnect` now uses the 5-argument VERSION2 signature (`client, userdata, disconnect_flags, reason_code, properties`). Previously every disconnect raised `TypeError` in the network thread, leaving `/health` reporting MQTT online and suppressing disconnect logs.
- **Multi-device support now works** — each host gets its own TCP thread, state, topics, and discovery payload. Previously only the first configured host was ever contacted and all hosts shared one device ID/topic namespace.
- **Alert State discovery collision fixed** — `alert_state` is declared exactly once in the main device discovery payload and points at its dedicated `<device_id>/alert_state` topic. The old duplicate discovery topic is cleared with an empty retained message.
- **Alert cooldown and memory leak fixed** — alert keys are stable (`voltage_low`, `voltage_high`, `soc_low`), cooldown applies per alert, and MQTT alert state is published only when the active set changes instead of on every frame.
- **Voltage-class latching corrected** — nominal voltage is latched after two consistent readings; thresholds are stored with the latched band and no longer drift with the current reading. Explicit min/max thresholds work independently.
- **Unknown SOC handled** — capacity `0` now yields `soc: null` instead of `0.0`, avoiding false low-SOC alerts.
- **Reconnect backoff resets** after a healthy data session instead of staying at the maximum delay forever.
- **MQTT startup no longer blocks the TCP bridge** — the bridge uses `connect_async()` and paho auto-reconnect, and starts collecting data even when the broker is down initially.
- **Thread safety** — MQTT publisher state, buffer, and per-device state are lock-protected; buffered payloads collapse to the latest value per topic.
- **Hot reload works properly** — SIGHUP re-validates configuration and rebuilds connections; invalid configuration is rejected and the running config is kept.
- **Persistence and fallback fixes** — SQLite handles relative paths, unwritable directories, schema migration (adds `device_id`), WAL mode, and proper connection closing; fallback file writes are now actually wired up and size-capped.
- **HTTP hardening** — HTTP servers use `ThreadingHTTPServer`, bind to `127.0.0.1` by default (`http_bind_host`), escape HTML in the web UI, and return `Cache-Control: no-store` on JSON APIs. Prometheus counters use `_total` naming and per-device labels.
- **Parser hardening** — invalid direction values are rejected, oversized unterminated lines are discarded, and line buffers are bounded.

### New Features & Improvements
- Modular `km140f_app` package (`config`, `protocol`, `discovery`, `bridge`, `persistence`, `http_servers`, `logging_setup`).
- Supervisor MQTT service auto-discovery via `services: [mqtt:want]`; leave `mqtt_host` empty to use Mosquitto credentials automatically.
- New add-on options: `monitor_hosts`, `max_reconnect_delay`, `stale_timeout`, `buffer_max_size`, `log_level`, `log_format`, `http_bind_host`, HTTP/persistence/alert toggles and ports, `db_retention_days`, `db_write_interval`, `alert_voltage_min/max`, `alert_soc_min`, `alert_cooldown`, with range-validated schemas.
- Updated base images to `3.12-alpine3.22`, pinned `paho-mqtt==2.2.0`, added `km140f/.dockerignore`.
- Test suite expanded from 37 tests / 36% coverage to 112 tests / 91% coverage, covering config validation, alerts, discovery, buffering, retries, persistence, HTTP endpoints, logging, and entry-point wiring.
- CI: pinned actions to commit SHAs, merged Codecov upload into main CI, removed duplicate workflow, Snyk no longer non-gating, pinned dependency versions, fixed Dependabot pip directory, added `ruff format --check`.
- README and add-on docs updated to match actual behaviour and options.

## 2.4.3

### Bug Fixes
- Fix pre-commit failure caused by tool version drift. The pre-commit config pinned ruff `v0.6.9` and mypy `v1.11.2` while CI installed both unpinned, so the three environments (local, CI, pre-commit) disagreed on formatting. The pre-commit config now pins ruff `v0.16.9` and mypy `v1.19.1`, and CI installs those exact versions. No source changes.

## 2.4.2

### Bug Fixes
- Fix mypy errors in `tests/test_parse.py` that failed the pre-commit job. The new discovery-payload test helper was missing type annotations. CI now also runs mypy across all sources rather than only `km140f/km140f.py`, matching what the pre-commit hook already checked.

## 2.4.1

### Improvements
- **Set Capacity is now a diagnostic entity** — it is a configuration value rather than a live measurement, so it now appears under the device's Diagnostics section instead of on the main entity list. Matches the approach used by the companion BLE scanner project. To change capacity, edit it on the monitor itself; this entity reflects what the device reports.

## 2.4.0

### New Features
- **Automatic battery voltage class detection** — alert thresholds are now derived from the observed pack voltage (12 V / 24 V / 36 V / 48 V) instead of being hardcoded. Previously a single set of thresholds was applied to every install, so a 12 V or 24 V pack would be judged against 48 V limits and raise constant false alerts. Set `ALERT_VOLTAGE_MIN` and `ALERT_VOLTAGE_MAX` explicitly to override detection.
- **Actionable alerts in Home Assistant** — alerts are published to MQTT (`<device>/alerts` as JSON, `<device>/alert_state` as `ok`/`alert`) instead of only appearing in the add-on log, so automations can react to them. New **Alert State** sensor exposes this as a normal entity.
- **Nominal Voltage sensor** — reports the detected pack size (12/24/36/48 V).
- **Time Remaining is now a duration sensor** — sets `device_class: duration` so Home Assistant renders `1086` minutes as `18 h 6 min` natively.

### Notes
- The `Alert State` and `Nominal Voltage` sensors appear on their own device page (`Junctek KM140F Alerts`) because they update independently of the throttled sensor stream.

## 2.3.1

### Bug Fixes
- **Firmware version now reports the actual add-on version** — `sw_version` was a user-configurable option, but Home Assistant persists saved options to `/data/options.json` and does not update them when defaults change in `config.yaml`. Existing installs therefore kept exporting the original `1.2.0` and stayed stuck on it after every upgrade. The version is now baked into the image at build time from `config.yaml` and the option has been removed, so it can never drift.

### Notes
- The `sw_version` option has been removed from the schema. Home Assistant may show a warning about an unknown option until it is cleared from the saved configuration. See the release notes for the one-line fix.

## 2.3.0

### Bug Fixes
- **Entities no longer stay unavailable after a Home Assistant restart** — the bridge now subscribes to `homeassistant/status` and re-publishes discovery on the HA birth message. Previously discovery was only sent on MQTT connect, so an HA restart left entities permanently unavailable
- **SQLite database no longer grows unbounded** — `cleanup_old_data()` was implemented but never called; old rows are now purged on a timer (default every 6 hours, 30-day retention)
- **Removed dead `TCP_CONNECTED` global** — it was a bool copy, not a reference, so it was permanently `False`
- **Fixed doubled entity names** — entity names no longer include the device name, which Home Assistant already prefixes automatically (previously rendered as "Junctek KM140F Junctek KM140F Voltage")
- **Synced `sw_version` with add-on version** — was stuck at `1.2.0` while the add-on was at `2.2.3`

### Improvements
- **MQTT device discovery** — single discovery message covering all 10 components instead of 10 separate messages, reducing broker IO. Recommended by HA for multi-component devices
- **Added `origin` block** — required for device discovery; lets HA show which add-on created each entity
- **Rate-limited database writes** — downsampled to once per minute (`DB_WRITE_INTERVAL`) instead of writing every incoming frame
- **Cumulative fields merged before persisting** — `:C=` energy totals are no longer lost on `:A=` frames
- **Wired up `get_recent()`** — exposed as `/api/history?limit=N` on the web UI, previously dead code
- **Availability via array form** — standard HA pattern for availability topics

### New Options
- `DB_WRITE_INTERVAL` — seconds between database writes (default: 60)
- `DB_CLEANUP_INTERVAL` — seconds between database purges (default: 21600 / 6 hours)

## 2.2.3

### Bug Fixes
- Fix BrokenPipeError in health check and web UI handlers when client disconnects early
- Update default alert thresholds for 48V battery systems (40-60V range)

## 2.2.2

### Bug Fixes
- Add return type annotations to all test functions (mypy compliance)
- Add type annotations for class variables in test_integration.py
- Fix ruff-format formatting in km140f.py and test files

## 2.2.1

### Bug Fixes
- Fix pre-commit CI: add missing `pip install pre-commit` step
- Fix Snyk CI: add `--file` flag and conditional SARIF upload

## 2.2.0

### New Features
- **Configuration hot-reload**: Reload config via SIGHUP without restarting
- **Data persistence**: SQLite storage for historical data (30-day retention)
- **Alerting**: Threshold-based alerts for voltage and SOC
- **Web UI**: Simple web interface at port 8082 for live data
- **Codecov integration**: Coverage reporting with Codecov
- **Snyk security scanning**: Automated vulnerability scanning
- **Docker Compose**: Easy local development with docker-compose up
- **Pre-commit CI**: Run pre-commit hooks in GitHub Actions
- **Documentation**: Added demo, tutorial, and wiki docs

### Configuration Options
- `ENABLE_PERSISTENCE`: Enable SQLite data persistence (default: true)
- `DB_PATH`: Database file path (default: /data/km140f.db)
- `DB_RETENTION_DAYS`: Data retention period (default: 30)
- `ENABLE_ALERTS`: Enable threshold alerts (default: true)
- `ALERT_VOLTAGE_MIN`: Minimum voltage threshold (default: 10.0)
- `ALERT_VOLTAGE_MAX`: Maximum voltage threshold (default: 15.0)
- `ALERT_SOC_MIN`: Minimum SOC threshold (default: 20.0)
- `ENABLE_WEB_UI`: Enable web interface (default: true)
- `WEB_UI_PORT`: Web UI port (default: 8082)

## 2.1.1

### Bug Fixes
- Clean up ruff errors in test_integration.py (unused imports, import sorting, socket.timeout, unused variables)

## 2.1.0

### New Features
- **Data buffering**: Messages are buffered when MQTT is unavailable and flushed on reconnect
- **Health check endpoint**: HTTP endpoint at `/health` for monitoring (port 8081)
- **Prometheus metrics**: Metrics endpoint at `/metrics` (port 8080) with connection stats, message counts, and buffer size
- **Multiple device support**: Configure multiple KM140F devices via `MONITOR_HOSTS` (comma-separated)
- **Graceful degradation**: Data written to fallback file when MQTT is unavailable
- **Structured logging**: JSON log format support via `LOG_FORMAT=json`
- **Configuration validation**: Validates config at startup with helpful error messages
- **Docker healthcheck**: Added HEALTHCHECK instruction to Dockerfile

### Testing
- Added integration tests with mock TCP server and MQTT broker
- Added test coverage reporting with pytest-cov
- Total tests: 28 (21 unit + 7 integration)

### CI/CD
- Updated CI pipeline to include coverage reporting
- Uploads coverage reports as artifacts

## 2.0.3

### Bug Fixes
- Move requirements.txt into km140f/ directory for Docker build context

## 2.0.2

### Reliability
- Add MQTT publish failure handling with return code checking
- Improve MQTT disconnect logging for better diagnostics

### Developer Experience
- Add requirements.txt for reproducible builds
- Add .dockerignore for faster Docker builds
- Add mypy.ini for centralized type checking config
- Add Makefile with common dev tasks (test, lint, typecheck, format)
- Add .pre-commit-config.yaml for pre-commit hooks

### Community & Maintenance
- Add CONTRIBUTING.md with contribution guidelines
- Add SECURITY.md with security policy
- Add CODE_OF_CONDUCT.md with community standards
- Add .github/dependabot.yml for automated dependency updates
- Add .github/stale.yml for stale issue management

## 2.0.1

### Bug Fixes
- Add type annotations to SENSORS and TEXT_SENSORS for mypy compliance
- Fixes CI pipeline failure in mypy type checking

## 2.0.0

### Bug Fixes
- Protocol parsing now uses `startswith` for reliable `:A=`/`:C=` frame matching
- Handle `\r\n` line endings from device
- Consistent documentation URLs and default values across README/DOCS/config
- MQTT callbacks and signal handlers have full type hints
- Extra protocol fields logged at debug level
- Replace `socket.timeout` with builtin `TimeoutError`
- Catch specific exceptions instead of blind `except Exception`
- Signal handler logs errors instead of silent `try-except-pass`

### New Features
- **Staleness watchdog**: Reconnects if no data received for 60 seconds (configurable)
- **Exponential backoff**: TCP reconnection delay doubles up to 5 minutes max
- **MQTT TLS support**: Optional TLS encryption with custom CA certificate
- **Full config exposure**: All settings (`sw_version`, `socket_timeout`, `mqtt_keepalive`) configurable via HA add-on UI
- **BridgeState class**: Encapsulates mutable state for better testability
- **Unit tests**: 21 tests covering all parsing functions
- **CI/CD pipeline**: GitHub Actions with ruff, mypy, and pytest
- **Project infrastructure**: `.gitignore`, `LICENSE`, issue templates, PR template

### Breaking Changes
- None — fully backward compatible with v1.0.0

## 1.0.1

- Fix: added `init: false` to config.yaml — required for s6-overlay base images.
  Without this, Supervisor adds its own Docker `--init` wrapper which conflicts
  with s6-overlay's own PID 1 process, causing
  `s6-overlay-suexec: fatal: can only run as pid 1`.

## 1.0.0

- Initial release
- TCP → MQTT bridge for Junctek KM140F via WiFi module
- MQTT Discovery: 9 sensors + 1 text sensor auto-created in Home Assistant
- Automatic TCP reconnection
- Periodic `:C=` polling for energy totals (charged/discharged kWh)
