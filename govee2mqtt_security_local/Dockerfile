# Build the authoritative sources inside the Home Assistant context.
# No published govee image and no precompiled host binary are inputs.
# Runs on TARGET platform: native builder or already configured QEMU.
FROM rust:1.100.1-trixie@sha256:6dcfb310c01d394058c01a3ab1ce8aea6a6c2b837ec4a8d0ce388251d7abcfc5 AS source-builder
RUN rm -f /etc/apt/sources.list /etc/apt/sources.list.d/* \
    && printf '%s\n' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261204T000000Z trixie main' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261204T000000Z trixie-updates main' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20261204T000000Z trixie-security main' \
        > /etc/apt/sources.list \
    && apt-get -o APT::Update::Error-Mode=any update \
    && apt-get install -y --no-install-recommends cmake pkg-config \
    && rm -rf /var/lib/apt/lists/*
ARG CARGO_PROFILE=verification
ENV CARGO_BUILD_JOBS=2
WORKDIR /context
COPY . .
RUN sha256sum --strict -c SHA256SUMS
WORKDIR /context/local-source
RUN GOVEE_CI_TAG="$(cat ../SOURCE_TAG)" cargo build --locked --profile "$CARGO_PROFILE" --bin govee \
    && cp "target/$CARGO_PROFILE/govee" /context/govee

# The signed Home Assistant index contains both supported target architectures.
FROM ghcr.io/home-assistant/base-debian:trixie-2026.11.1@sha256:a7e1db1748f4b3c2d5c01d680f5f85ab32bfd3a0d320d1a9647e6a74e049ed9e
ARG BUILD_ARCH
ARG BUILD_VERSION
RUN rm -f /etc/apt/sources.list /etc/apt/sources.list.d/* \
    && printf '%s\n' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261204T000000Z trixie main' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261204T000000Z trixie-updates main' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20261204T000000Z trixie-security main' \
        > /etc/apt/sources.list \
    && apt-get -o APT::Update::Error-Mode=any update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 libssl3t64 zlib1g \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=source-builder /context/govee /app/govee
COPY --from=source-builder /context/local-source/assets /app/assets
COPY --from=source-builder /context/local-source/AmazonRootCA1.pem /app/AmazonRootCA1.pem
COPY --from=source-builder /context/SOURCE.json /app/SOURCE.json
COPY --from=source-builder /context/SHA256SUMS /app/BUILD-INPUT-SHA256SUMS
COPY --from=source-builder /context/run.sh /run.sh
# Check target loader/shared libraries without starting serve.
RUN chmod 0755 /run.sh && /app/govee --help > /dev/null
LABEL io.hass.type="app" io.hass.arch="${BUILD_ARCH}" io.hass.version="${BUILD_VERSION}"
CMD ["/run.sh"]
