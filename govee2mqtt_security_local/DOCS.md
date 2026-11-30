# In-context source build

Add `https://github.com/micschr0/govee2mqtt` as a Supervisor add-on repository.
Select Govee to MQTT Bridge and configure a reachable MQTT broker. Start it
manually the first time to check logs and MQTT devices. Enable LAN Control on
supported devices. The H60C1 supports [LAN RGB segments](../docs/LAN.md#h60c1-rgb-segments),
not dedicated white or segment brightness. Govee account/API credentials are
optional. HTTP/WebUI stay disabled without `http_bind`; an
enabled API has no authentication. AppArmor and host networking remain enabled.

The sole application lives in `local-source/`. Both amd64 and aarch64 build it
locally with pinned Rust/HA bases, signed Debian snapshots and `Cargo.lock`. Docker calls
aarch64 `linux/arm64`; native execution or configured emulation is required.
The default `verification` Cargo profile is a dev build with debug info and
incremental compilation off. Release builds require separate human approval.

The store context is this whole directory. There is no export script or parent
source dependency. `SHA256SUMS` verifies inputs before compilation; SOURCE.json
records content hashes and historical origin, and SOURCE_TAG matches config.yaml.
From the repository root, refresh generated metadata after source or package edits:
`python3 scripts/check-store-source.py --write`. This is not a release or acceptance.

The store URL and app slug are preserved across updates. Supervisor `/data` options and the writable
`addon_config` mount at `/app/config` retain their existing meanings; do not delete
or recreate them during an upgrade. Automatic startup is enabled by default and
can be disabled in Supervisor. A previously saved startup setting takes precedence;
check the switch after updating. The launcher waits briefly for the
Supervisor-provided MQTT broker; an explicit `mqtt_host` uses that configuration.

## Optional H60C1 color palettes

1. Enable LAN Control on the H60C1. In the add-on log, look under **Devices
   discovered on LAN** and copy the complete colon-separated ID shown next
   to `H60C1`, for example `00:00:00:00:00:00:00:01`.
2. In the add-on's **Configuration** tab, add an item under **H60C1 color
   palettes**. Enter the ID, a stable key such as `evening`, and the scene
   name. Enter at least one `#RRGGBB` color in the segment fields. Leave any
   other segment blank to keep it unchanged.
3. Save and restart the add-on. Find the new scene on the lamp's Home Assistant
   MQTT device page. Activate it to apply the selected colors over LAN. Black
   is an RGB color, not an off command. The bridge sends no main-light power
   or segment brightness command and cannot confirm the physical colors.

Keep the device ID and key when editing colors or renaming the scene. To remove
a palette, remove its row, save and restart. Remove it while Home Assistant's
MQTT integration is online so it can process the removal. If the scene remains
listed, it cannot apply the old colors. See [cleanup and rollback](../docs/CONFIG.md#remove-a-palette).

- [Configuration](../docs/CONFIG.md)
- [Development](../docs/DEVELOPMENT.md)
- [Source comparison and rationale](../docs/SOURCE-LAYOUT.md)
- [Build and isolated upgrade verification](../docs/ADDON-VERIFICATION.md)
- [Security acceptance](../docs/security/TEST-MATRIX.md)

Installation and a help smoke run do not establish HA/MQTT/device acceptance.
Never use real devices or user data for disposable upgrade verification.
