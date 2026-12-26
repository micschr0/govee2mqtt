# Troubleshooting and limitations

## LAN device not discovered

Enable LAN Control for the device in the Govee app. Check UDP ports, return
routes, Wi-Fi isolation and multicast. If needed, assign a fixed device IP and
use `scan`. See [LAN](LAN.md).

## Devices unavailable in Home Assistant

**Broker connection.** In the bridge log, look for `Connected to mqtt broker`
and any later `MQTT disconnected with reason=` messages. The add-on's
`MQTT broker is ready!` confirms only that its TCP probe succeeded. If the
connection fails, check the broker log and the
[MQTT configuration](CONFIG.md#mqtt-configuration). The bridge and Home
Assistant must use the same broker.

**MQTT discovery.** Use Home Assistant's MQTT topic listener to watch
`homeassistant/sensor/global-version/config` before restarting the bridge.
Replace `homeassistant` if the bridge uses a custom discovery prefix. The
bridge sends its Version sensor config even if no LAN device responds.
Normal discovery configs are not retained, so listening after startup can
miss them. If the config does not arrive, check the bridge log for
registration errors and verify broker publish and subscribe permissions.
If it arrives but the sensor is missing, check that discovery is enabled in
Home Assistant with the same prefix, and check its MQTT log for errors.

For rediscovery after a Home Assistant restart, change its
[MQTT Birth settings](https://www.home-assistant.io/integrations/mqtt/#birth-and-last-will-messages)
only if Birth is disabled or its topic differs from `<prefix>/status`.
Enable Birth on that topic, using the bridge's discovery prefix. On receiving
any message there, the bridge waits 15 seconds and republishes discovery.

**LAN reachability.** An `online` message on `gv2mqtt/availability` reports
the bridge's status only. For a missing or unresponsive LAN device, check the
bridge's startup log for the device's `LAN API: ip=` entry and follow the
[LAN troubleshooting steps](LAN.md#if-discovery-fails).

Before sharing log excerpts, remove broker credentials and other sensitive data.

## Segments cannot be switched off

Govee's segment API exposes color and brightness but no separate power state.
Home Assistant still shows a switch. Support for brightness 0 and independent
segment brightness also depends on the device.
The [H60C1 LAN segment path](LAN.md#h60c1-rgb-segments) sends only RGB; use
the whole-lamp entity for power and brightness.

## Video effects are missing

Create a Tap-to-Run or Snapshot for the mode in the Govee app, then use
“Purge Caches”. With a configured Govee account, Tap-to-Run entries appear as
scenes and Snapshots as device effects where the API exposes them.

## Missing model or “devices not belong you”

Check [device support](SKUS.md). BLE-only devices are unsupported and may cause
the Platform API to return “devices not belong you”. For unexpected failures,
open an issue in the fork with the model, version and sanitized logs.
Remove passwords, tokens and personal device data.

## Device ID does not match a network MAC

Govee device IDs are not reliable network MAC addresses. Use the IP address
from DHCP or your router for LAN scans.
