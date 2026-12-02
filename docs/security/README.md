# Security and acceptance

## Current behavior and acceptance

The [HTTP API and WebUI](../CONFIG.md#http-api-and-webui) are disabled by
default and have no authentication when enabled. In the add-on, `http_bind`
opts in. Use MQTT for Home Assistant and [LAN control](../LAN.md) for
supported devices. Govee credentials are optional; [cloud discovery](../CONFIG.md#govee-cloud-opt-in)
runs separately from LAN and MQTT, and cloud-only functions can still fail
during an outage.

Use the [manual acceptance handoff](../qa/manual-acceptance.md) for new reports.
Record the exact build and inputs, and distinguish automated protocol results,
device readback, last-sent values and owner observations. Real Home Assistant,
MQTT and device acceptance is partly pending; local tests and package checksums
do not establish it.
The versioned store package is in `govee2mqtt_security_local/`;
[development](../DEVELOPMENT.md) explains the source tree and package integrity.

## Historical requirements and evidence

[SPEC.md](SPEC.md#anforderungen) and [TEST-MATRIX.md](TEST-MATRIX.md#abnahmen)
are immutable historical originals. Their reports, logs, fixtures and other
evidence retain their original dates, commits and references. Some referenced
artifacts are absent from this repository; a reference alone proves no result.
The original upstream baseline was `6f5a8449ca63da8bdc7cc696288a993681ff2a69`
(2026-04-12). The table maps the original requirements to recorded results and
gaps; it does not assign acceptance to the current build.

| Requirement | Original target and acceptance criteria | Historical record |
| --- | --- | --- |
| [SEC-01](SPEC.md#sec-01-http-steuerung-standardmäßig-deaktiviert) | **Must:** With HTTP unset, the running bridge connects to MQTT and opens no TCP listener on port `8056` or any other port. Verify device switching separately under LAN-01. | `LOCAL-03` records 300 seconds without a listener and a restart check. Target Home Assistant acceptance was open. |
| [SEC-02](SPEC.md#sec-02-http-nur-mit-expliziter-konfiguration-aktivierbar) | **Should (first release):** HTTP binds only to the explicitly configured address. CLI overrides ENV; an invalid or empty effective CLI/ENV value fails startup without fallback. A non-loopback bind warns at startup. Verify the add-on's `http_bind`-to-ENV path with the option set and unset. | `LOCAL-04` records local CLI/ENV checks; `LOCAL-14` records the warning check. `LOCAL-08` inspected add-on setup without running it in Home Assistant. |
| [MQTT-01](SPEC.md#mqtt-01-mqtt-discovery-und-entity-ids-bleiben-erhalten) | **Must:** Compare discovery with the pinned upstream baseline for the agreed devices: preserve `unique_id`, device identifiers and entity names, with no added, missing or duplicate entities in Home Assistant. | `LOCAL-05` records an identity-field comparison for five payloads of a synthetic H6022 fixture; `sw_version` differed as build metadata. `LOCAL-13` records a fixture restart check. Real entity checks were open. |
| [LAN-01](SPEC.md#lan-01-lan-steuerung-ohne-cloud-zugangsdaten-funktionsfähig) | **Must:** Discover and control LAN-capable devices without `GOVEE_EMAIL`, `GOVEE_PASSWORD` or `GOVEE_API_KEY`; switch the agreed device while access to Govee's cloud is blocked. If the confirmed model lacks LAN API support, seek owner approval before configuring cloud access. | `LOCAL-06` records simulated on/off with no credentials and an unreachable proxy. Real device switching and network isolation were open. |
| [ROB-01](SPEC.md#rob-01-dienst-bleibt-bei-cloud-ausfall-funktionsfähig) | **Should:** LAN control continues during a cloud outage. After access returns, observe at least 10 minutes without a bridge restart, verify MQTT session recovery, and confirm no restart loop within 15 minutes. | `LOCAL-12` records three simulated broker outage/recovery cycles while cloud access was unavailable through the proxy. `LOCAL-16` adds a simulated HTTP `503` phase. Real cloud failure and recovery were open. |
| [CLOUD-01](SPEC.md#cloud-01-account-betrieb-trotz-govee-2fa-mauer-status-454) | **Must for account use:** With email and password configured, application status `454` on primary login triggers Community API login. Check JWT account-ID decoding, `454` detection (including cached errors), and the local suite, including SEC-01/02 regressions. In test Home Assistant, confirm startup without a restart loop, the fallback warning and H60C1 control. The fallback lacks an account-level IoT topic, so status uses polling instead of account push updates. | The matrix records a local pass and a test Home Assistant pass on 2026-10-14 at 00:14 MESZ for build `0.3.0-local-338611708f77` (baseline `458c2e59`). The cited end-to-end log is absent here; this is a historical report for that build. |

`PKG-*` entries are supporting packaging checks. The matrix lists the `PKG-06`
installation and acceptance check as open and unexecuted.
