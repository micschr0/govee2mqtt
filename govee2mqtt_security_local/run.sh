#!/usr/bin/with-contenv bashio
# shellcheck shell=bash

export RUST_BACKTRACE=full
export RUST_LOG_STYLE=always
export XDG_CACHE_HOME=/data
export GOVEE_H60C1_PALETTE_OPTIONS=/data/options.json

wait_for_mqtt() {
  local max_attempts=30
  local attempt=1

  bashio::log.info "mqtt_host was not explicitly configured, waiting for the Supervisor MQTT service"

  while [ $attempt -le $max_attempts ]; do
    if [[ -z "$GOVEE_MQTT_HOST" ]] && LOG_FD=2 bashio::services.available mqtt 2>/dev/null; then
      read_mqtt_service
    fi
    # Expand the endpoint arguments in the child shell.
    # shellcheck disable=SC2016
    if [[ -n "$GOVEE_MQTT_HOST" ]] &&
      timeout 2 bash -c 'exec 3<>"/dev/tcp/$1/$2"' bash "$GOVEE_MQTT_HOST" "$GOVEE_MQTT_PORT" 2>/dev/null; then
      bashio::log.info "MQTT broker is ready!"
      return 0
    fi

    bashio::log.info "MQTT broker not ready yet (attempt ${attempt}/${max_attempts}), waiting 2 seconds..."
    sleep 2
    attempt=$((attempt + 1))
  done

  bashio::log.error "MQTT broker did not become available after ${max_attempts} attempts"
  return 1
}

set_option() {
  if bashio::config.has_value "$1"; then
    local value
    value="$(bashio::config "$1")" || bashio::exit.nok "Cannot read add-on option $1"
    export "$2=$value"
  fi
}

read_mqtt_service() {
  local service ssl
  # Bashio can log the full service response to LOG_FD at debug level.
  service="$(LOG_FD=2 bashio::services mqtt 2>/dev/null)" ||
    bashio::exit.nok "Cannot read the MQTT service configuration; configure mqtt_host and mqtt_tls_ca explicitly for a TLS broker"
  # Bashio's individual field lookup flattens JSON booleans and strings.
  ssl="$(jq -c '.ssl' <<< "$service" 2>/dev/null)" ||
    bashio::exit.nok "Cannot read the MQTT service TLS setting; configure mqtt_host and mqtt_tls_ca explicitly for a TLS broker"
  case "$ssl" in
    false) ;;
    true) bashio::exit.nok "The MQTT service requires TLS; configure mqtt_host and mqtt_tls_ca explicitly" ;;
    *) bashio::exit.nok "Invalid MQTT service TLS setting; configure mqtt_host and mqtt_tls_ca explicitly for a TLS broker" ;;
  esac

  if ! GOVEE_MQTT_HOST="$(jq -er '.host | strings | select(length > 0)' <<< "$service" 2>/dev/null)" ||
     ! GOVEE_MQTT_PORT="$(jq -er '.port | numbers' <<< "$service" 2>/dev/null)" ||
     ! GOVEE_MQTT_USER="$(jq -r '.username' <<< "$service" 2>/dev/null)" ||
     ! GOVEE_MQTT_PASSWORD="$(jq -r '.password' <<< "$service" 2>/dev/null)"; then
    bashio::exit.nok "Cannot read the MQTT service configuration"
  fi
  set_option mqtt_port GOVEE_MQTT_PORT
  if [[ ! "$GOVEE_MQTT_PORT" =~ ^[0-9]{1,5}$ ]] ||
    (( 10#$GOVEE_MQTT_PORT < 1 || 10#$GOVEE_MQTT_PORT > 65535 )); then
    bashio::exit.nok "MQTT port must be a whole number from 1 to 65535; check mqtt_port or the Supervisor MQTT service"
  fi
}

if bashio::config.has_value mqtt_host; then
  set_option mqtt_host GOVEE_MQTT_HOST
  set_option mqtt_port GOVEE_MQTT_PORT
else
  if bashio::config.has_value mqtt_tls_ca; then
    bashio::exit.nok "mqtt_tls_ca requires mqtt_host; configure the TLS broker explicitly"
  fi
  GOVEE_MQTT_HOST=
  if ! wait_for_mqtt; then
    bashio::exit.nok "Mosquitto MQTT broker is not available"
  fi
  export GOVEE_MQTT_HOST GOVEE_MQTT_PORT GOVEE_MQTT_USER GOVEE_MQTT_PASSWORD
fi

set_option mqtt_tls_ca GOVEE_MQTT_TLS_CA
set_option mqtt_username GOVEE_MQTT_USER
set_option mqtt_password GOVEE_MQTT_PASSWORD
set_option http_bind GOVEE_HTTP_BIND
set_option debug_level RUST_LOG
set_option govee_email GOVEE_EMAIL
set_option govee_password GOVEE_PASSWORD
set_option govee_api_key GOVEE_API_KEY
set_option no_multicast GOVEE_LAN_NO_MULTICAST
set_option broadcast_all GOVEE_LAN_BROADCAST_ALL
set_option global_broadcast GOVEE_LAN_BROADCAST_GLOBAL
set_option scan GOVEE_LAN_SCAN
set_option temperature_scale GOVEE_TEMPERATURE_SCALE

cd /app || bashio::exit.nok "Cannot enter the application directory"
exec /app/govee serve
