# Docker

The Compose file uses a locally built fork image. An upstream image does not
include this project's changes.

## Prerequisites

Requires Docker with Buildx and native or configured emulated execution for the
target architecture. From the repository root, run `mise run docker` to check
package integrity and build the verification image for Docker's default platform.
For a tagged image and an explicit platform:

```sh
./scripts/build-docker.sh linux/amd64 --load -t govee2mqtt:local
```

For ARM64 use `linux/arm64`. To call Docker directly, use
`docker build -t govee2mqtt:local -f Dockerfile govee2mqtt_security_local`.
Both Dockerfiles use the add-on directory as their context, including its
generated file allowlist. Do not build with the repository root as context.
No host binary or `cross` installation is required. The default `verification` profile inherits dev,
with debug info and incremental compilation disabled. It checks packaging, not
release performance. Release profiles require separate explicit approval.

[Verification](ADDON-VERIFICATION.md) covers both contexts and architectures,
including a network-disabled `govee --help` smoke run. Refresh package metadata
as described in [development](DEVELOPMENT.md) before building modified sources.

## Configuration

Create a local `.env` and adjust the values:

```dotenv
GOVEE_MQTT_HOST=192.168.1.10
GOVEE_MQTT_PORT=1883
GOVEE_MQTT_USER=govee
GOVEE_MQTT_PASSWORD=replace-me
GOVEE_TEMPERATURE_SCALE=C
TZ=Europe/Berlin
```

LAN devices do not require Govee credentials. Optional:
`GOVEE_EMAIL`, `GOVEE_PASSWORD`, `GOVEE_API_KEY`.
HTTP stays disabled without `GOVEE_HTTP_BIND`. See [configuration](CONFIG.md).
Keep `.env` and persistent data out of Git; they contain sensitive information.

## Start and logs

```sh
docker compose up -d
docker compose logs -f govee2mqtt
```

Host networking enables UDP discovery on Linux. The broker must be reachable
from the host; `localhost` refers to the host here. A Docker service name such as
`mqtt` only works with suitable DNS resolution.
Cache data and IoT keys live at `/data`. The bundled Compose file uses the
image's anonymous volume, which a new container after `docker compose down`
does not automatically reuse. Back up `/data` before removing the container.
If switching to a named volume, migrate the existing data before recreation.
Network requirements: [LAN](LAN.md).
