use crate::lan_api::Client as LanClient;
use crate::platform_api::{GoveeApiClient, HttpDeviceInfo};
use crate::service::device::Device;
use crate::service::hass::spawn_hass_integration;
use crate::service::http::run_http_server;
use crate::service::iot::start_iot_client;
use crate::service::state::StateHandle;
use crate::undoc_api::GoveeUndocumentedApi;
use crate::version_info::govee_version;
use crate::UndocApiArguments;
use anyhow::Context;
use chrono::Utc;
use once_cell::sync::Lazy;
use std::collections::HashMap;
use std::future::Future;
use std::net::SocketAddr;
use std::sync::Arc;
use tokio::time::{sleep, Duration};

pub static POLL_INTERVAL: Lazy<chrono::Duration> = Lazy::new(|| chrono::Duration::seconds(900));

#[derive(clap::Parser, Debug)]
pub struct ServeCommand {
    /// Enable the unauthenticated HTTP API on this IP:port (disabled by default).
    /// You may also set GOVEE_HTTP_BIND via the environment.
    #[arg(long)]
    http_bind: Option<SocketAddr>,
}

async fn poll_single_device(state: &StateHandle, device: &Device) -> anyhow::Result<()> {
    let now = Utc::now();

    if device.is_ble_only_device() == Some(true) {
        // We can't poll this device, we have no ble support
        return Ok(());
    }

    // Collect the device status via the LAN API, if possible.
    // This is partially redundant with the LAN discovery task,
    // but the timing of that is not as regular and predictable
    // because it employs exponential backoff.
    // Some Govee devices have bad firmware that will cause the
    // lights to flicker about a minute after polling, so it
    // is desirable to keep polling on a regular basis.
    // <https://github.com/wez/govee2mqtt/issues/250>
    if let Some(lan_device) = &device.lan_device {
        if let Some(client) = state.get_lan_client().await {
            if let Ok(status) = client.query_status(lan_device).await {
                state
                    .device_mut(&lan_device.sku, &lan_device.device)
                    .await
                    .set_lan_device_status(status);
                state.notify_of_state_change(&lan_device.device).await.ok();
            }
        }
    }

    let poll_interval = device.preferred_poll_interval();

    let can_update = match &device.last_polled {
        None => true,
        Some(last) => now - last > poll_interval,
    };

    if !can_update {
        return Ok(());
    }

    let device_state = device.device_state();
    let needs_update = match &device_state {
        None => true,
        Some(state) => now - state.updated > poll_interval,
    };

    if !needs_update {
        return Ok(());
    }

    let needs_platform = device.needs_platform_poll();

    // Don't interrogate via HTTP if we can use the LAN.
    // If we have LAN and the device is stale, it is likely
    // offline and there is little sense in burning up request
    // quota to the platform API for it
    if device.lan_device.is_some() && !needs_platform {
        log::trace!("LAN-available device {device} needs a status update; it's likely offline.");
        return Ok(());
    }

    if !needs_platform && state.poll_iot_api(device).await? {
        return Ok(());
    }

    state.poll_platform_api(device).await?;

    Ok(())
}

async fn periodic_state_poll(state: StateHandle) -> anyhow::Result<()> {
    sleep(Duration::from_secs(20)).await;
    loop {
        for d in state.devices().await {
            if let Err(err) = poll_single_device(&state, &d).await {
                log::error!("while polling {d}: {err:#}");
            }
        }

        sleep(Duration::from_secs(30)).await;
    }
}

async fn enumerate_devices_via_platform_api(
    state: &StateHandle,
    client: &GoveeApiClient,
) -> anyhow::Result<()> {
    log::info!("Querying platform API for device list");
    update_platform_inventory(state, client, client.get_devices().await?).await;
    Ok(())
}

async fn update_platform_inventory(
    state: &StateHandle,
    client: &GoveeApiClient,
    devices: Vec<HttpDeviceInfo>,
) {
    for info in devices {
        let mut device = state.device_mut(&info.sku, &info.device).await;
        device.set_http_device_info(info);
    }
    state.set_platform_client(client.clone()).await;
    state.discovery_changed.notify_one();
}

async fn enumerate_devices_via_account_api(
    state: &StateHandle,
    client: &GoveeUndocumentedApi,
    args: &UndocApiArguments,
) -> anyhow::Result<()> {
    log::info!("Querying undocumented API for device + room list");
    let acct = client.login_account_or_community().await?;
    let info = client.get_device_list(&acct.token).await?;
    let mut group_by_id = HashMap::new();
    for group in info.groups {
        group_by_id.insert(group.group_id, group.group_name);
    }
    for entry in info.devices {
        let mut device = state.device_mut(&entry.sku, &entry.device).await;
        let room_name = group_by_id.get(&entry.group_id).map(|name| name.as_str());
        device.set_undoc_device_info(entry, room_name);
    }
    state.set_undoc_client(client.clone()).await;
    state.discovery_changed.notify_one();

    if let Ok(items) = client.parse_one_clicks().await {
        *state.one_click_names.lock().await = items.into_iter().map(|item| item.name).collect();
        state.discovery_changed.notify_one();
    }
    if state.get_iot_client().await.is_none() {
        start_iot_client(args, state.clone(), Some(acct)).await?;
        state.discovery_changed.notify_one();
    }
    Ok(())
}

const CLOUD_RETRY: Duration = Duration::from_secs(60);
const CLOUD_REFRESH_INTERVAL: Duration = Duration::from_secs(600);

async fn refresh_cloud<Refresh: Future<Output = anyhow::Result<()>>, Wait: Future<Output = ()>>(
    service: &str,
    mut refresh: impl FnMut() -> Refresh,
    wait: impl Fn(Duration) -> Wait,
) {
    loop {
        let delay = match refresh().await {
            Ok(()) => CLOUD_REFRESH_INTERVAL,
            Err(err) => {
                log::warn!(
                    "{service} refresh failed; LAN and MQTT remain active; retrying in {}s",
                    CLOUD_RETRY.as_secs()
                );
                if crate::undoc_api::should_log_sensitive_data() {
                    log::debug!("{service}: {err:#}");
                }
                CLOUD_RETRY
            }
        };
        wait(delay).await;
    }
}

fn spawn_cloud_discovery(state: &StateHandle, args: &crate::Args) {
    let platform = args.api_args.api_client().ok();
    let account = args.undoc_args.api_client().ok();
    if platform.is_none() && account.is_none() {
        return;
    }

    if let Some(client) = platform {
        let state = state.clone();
        tokio::spawn(async move {
            refresh_cloud(
                "Platform API",
                || enumerate_devices_via_platform_api(&state, &client),
                sleep,
            )
            .await
        });
    }
    if let Some(client) = account {
        let state = state.clone();
        let args = args.undoc_args.clone();
        tokio::spawn(async move {
            refresh_cloud(
                "Govee account",
                || enumerate_devices_via_account_api(&state, &client, &args),
                sleep,
            )
            .await
        });
    }

    let state = state.clone();
    tokio::spawn(async move {
        loop {
            sleep(CLOUD_RETRY).await;
            state.refresh_device_scene_names().await;
        }
    });
}

impl ServeCommand {
    /// `Ipv6Addr::is_loopback` only recognizes `::1`. An IPv4-mapped IPv6
    /// bind such as `[::ffff:127.0.0.1]:8056` is effectively an IPv4 loopback
    /// bind on Linux, so normalize before classifying (review EXP-R01).
    fn is_effective_loopback(bind: &SocketAddr) -> bool {
        match bind.ip() {
            std::net::IpAddr::V4(ip) => ip.is_loopback(),
            std::net::IpAddr::V6(ip) => match ip.to_ipv4_mapped() {
                Some(v4) => v4.is_loopback(),
                None => ip.is_loopback(),
            },
        }
    }

    /// The HTTP API is unauthenticated, so make an opt-in that is reachable
    /// from the network loud: warn on non-loopback bind addresses (WB-17).
    /// Loopback binds (the recommended case) stay silent.
    fn http_bind_warning(bind: &SocketAddr) -> Option<String> {
        if Self::is_effective_loopback(bind) {
            return None;
        }
        let port = bind.port();
        Some(format!(
            "HTTP API enabled on {bind}, a non-loopback address. \
             The HTTP API is unauthenticated and anyone who can reach {bind} \
             may control your devices. Prefer 127.0.0.1:{port} or \
             [::1]:{port} unless network exposure is intended."
        ))
    }

    pub async fn run(&self, args: &crate::Args) -> anyhow::Result<()> {
        // Validate before starting discovery or MQTT. CLI takes precedence.
        let http_bind = match self.http_bind {
            Some(addr) => Some(addr),
            None => crate::opt_env_var::<SocketAddr>("GOVEE_HTTP_BIND")?,
        };
        log::info!("Starting service. version {}", govee_version());
        if let Some(warning) = http_bind.as_ref().and_then(Self::http_bind_warning) {
            log::warn!("{warning}");
        }
        let mut state = crate::service::state::State::new();
        state.palettes = crate::service::palette::Palettes::from_addon_options(
            std::env::var_os("GOVEE_H60C1_PALETTE_OPTIONS").map(Into::into),
        );
        let state = Arc::new(state);

        let options = args.lan_disco_args.to_disco_options()?;
        if !options.is_empty() {
            log::info!("Starting LAN discovery");
            let state = state.clone();
            let (client, mut scan) = LanClient::new(options).await?;

            state.set_lan_client(client.clone()).await;

            tokio::spawn(async move {
                while let Some(lan_device) = scan.recv().await {
                    log::trace!("LAN disco: {lan_device:?}");
                    {
                        let mut device =
                            state.device_mut(&lan_device.sku, &lan_device.device).await;
                        let palette_target_returned = !state.palettes.entries.is_empty()
                            && lan_device.supports_segment_rgb()
                            && !device.has_recent_lan_discovery();
                        if device.lan_device.is_none() || palette_target_returned {
                            state.discovery_changed.notify_one();
                        }
                        device.set_lan_device(lan_device.clone());
                    }

                    let state = state.clone();
                    let client = client.clone();
                    tokio::spawn(async move {
                        if let Ok(status) = client.query_status(&lan_device).await {
                            state
                                .device_mut(&lan_device.sku, &lan_device.device)
                                .await
                                .set_lan_device_status(status);

                            log::trace!("LAN disco: update and notify {}", lan_device.device);
                            state.notify_of_state_change(&lan_device.device).await.ok();
                        }
                    });
                }
            });

            // I don't love that this is 10 seconds but since our timeout
            // for query_status is 10 seconds, and we show a warning for
            // devices that didn't respond in the section below, in the
            // interest of reducing false positives we need to wait long
            // enough to provide high-signal warnings.
            log::info!("Waiting 10 seconds for LAN API discovery");
            sleep(Duration::from_secs(10)).await;
        }

        log::info!("Devices discovered on LAN");
        for device in state.devices().await {
            log::info!("{device}");
            if let Some(lan) = &device.lan_device {
                log::info!("  LAN API: ip={:?}", lan.ip);
            }
            if let Some(http_info) = &device.http_device_info {
                let kind = &http_info.device_type;
                let rgb = http_info.supports_rgb();
                let bright = http_info.supports_brightness();
                let color_temp = http_info.get_color_temperature_range();
                let segment_rgb = http_info.supports_segmented_rgb();
                log::info!(
                    "  Platform API: {kind}. supports_rgb={rgb} supports_brightness={bright}"
                );
                log::info!("                color_temp={color_temp:?} segment_rgb={segment_rgb:?}");
                log::trace!("{http_info:#?}");
            }
            if let Some(undoc) = &device.undoc_device_info {
                let room = &undoc.room_name;
                let supports_iot = undoc.entry.device_ext.device_settings.topic.is_some();
                let ble_only = undoc.entry.device_ext.device_settings.wifi_name.is_none();
                log::info!(
                    "  Undoc: room={room:?} supports_iot={supports_iot} ble_only={ble_only}"
                );
                log::trace!("{undoc:#?}");
            }
            if let Some(quirk) = device.resolve_quirk() {
                log::info!("  {quirk:?}");

                // Sanity check for LAN devices: if we don't see an API for it,
                // it may indicate a networking issue
                if quirk.lan_api_capable && device.lan_device.is_none() {
                    log::warn!(
                        "  This device should be available via the LAN API, \
                        but didn't respond to probing yet. Possible causes:"
                    );
                    log::warn!("  1) LAN API needs to be enabled in the Govee Home App.");
                    log::warn!("  2) The device is offline.");
                    log::warn!("  3) A network configuration issue is preventing communication.");
                    log::warn!(
                        "  4) The device needs a firmware update before it can enable LAN API."
                    );
                    log::warn!(
                        "  5) The hardware version of the device is too old to enable the LAN API."
                    );
                }
            } else if device.http_device_info.is_none() {
                log::warn!("  Unknown device type. Cannot map to Home Assistant.");
                if state.get_platform_client().await.is_none() {
                    log::warn!(
                        "  Recommendation: configure your Govee API Key so that \
                                  metadata can be fetched from Govee"
                    );
                }
            }

            log::info!("");
        }

        // Start periodic status polling
        {
            let state = state.clone();
            tokio::spawn(async move {
                if let Err(err) = periodic_state_poll(state).await {
                    log::error!("periodic_state_poll: {err:#}");
                }
            });
        }

        // start advertising on local mqtt
        spawn_hass_integration(state.clone(), &args.hass_args).await?;
        spawn_cloud_discovery(&state, args);

        match http_bind {
            Some(addr) => run_http_server(state.clone(), addr)
                .await
                .with_context(|| format!("Starting HTTP service on {addr}")),
            None => {
                log::info!("HTTP API disabled; MQTT and LAN service remain active");
                // The HTTP await used to keep the runtime and its background
                // tasks alive. Without HTTP, retain the same service lifetime.
                std::future::pending::<anyhow::Result<()>>().await
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::ServeCommand;
    use clap::Parser;

    #[tokio::test]
    async fn platform_inventory_recovers_without_replacing_local_identity() {
        use super::{refresh_cloud, update_platform_inventory, Duration, GoveeApiClient};
        use crate::service::{hass::topic_safe_id, state::State};
        use axum::{http::StatusCode, response::IntoResponse, routing::get, Json, Router};
        use serde_json::json;
        use std::sync::{
            atomic::{AtomicUsize, Ordering},
            Arc,
        };
        use tokio::sync::{mpsc, oneshot};

        enum Outcome {
            Unavailable,
            ConnectionRefused,
            Recovered(&'static str),
        }
        use Outcome::*;

        const ID: &str = "00:00:00:00:00:00:00:01";
        let state = Arc::new(State::new());
        let local_id = topic_safe_id(&crate::service::device::Device::new("H6072", ID));
        let lamp = tokio::net::UdpSocket::bind("127.0.0.1:4003").await.unwrap();
        state
            .device_mut("H6072", ID)
            .await
            .set_lan_device(crate::lan_api::LanDevice {
                ip: lamp.local_addr().unwrap().ip(),
                device: ID.to_string(),
                sku: "H6072".to_string(),
                ble_version_hard: String::new(),
                ble_version_soft: String::new(),
                wifi_version_hard: String::new(),
                wifi_version_soft: String::new(),
            });
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}/devices", listener.local_addr().unwrap());
        // Reserve a port without listening so connect fails without a port race.
        let refused = tokio::net::TcpSocket::new_v4().unwrap();
        refused.bind("127.0.0.1:0".parse().unwrap()).unwrap();
        let refused_url = format!("http://{}/devices", refused.local_addr().unwrap());
        let hits = Arc::new(AtomicUsize::new(0));
        let router = Router::new().route(
            "/devices",
            get(move || {
                let hits = hits.clone();
                async move {
                    let hit = hits.fetch_add(1, Ordering::Relaxed);
                    if hit.is_multiple_of(2) {
                        return StatusCode::SERVICE_UNAVAILABLE.into_response();
                    }
                    Json(json!({"code": 200, "message": "success", "data": [{
                        "sku": "H6072", "device": ID, "deviceName": format!("Cloud {hit}"),
                        "type": "devices.types.light", "capabilities": []
                    }]}))
                    .into_response()
                }
            }),
        );
        let server = tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        let (result_tx, mut results) = mpsc::unbounded_channel();
        let (wait_tx, mut waits) = mpsc::unbounded_channel();
        let worker_state = state.clone();
        let worker = tokio::spawn(async move {
            let client = GoveeApiClient::new("synthetic");
            let mut urls = [&url, &refused_url, &url].into_iter().cycle();
            refresh_cloud(
                "Fixture",
                || {
                    let url = urls.next().unwrap().clone();
                    let (client, state, tx) = (&client, &worker_state, &result_tx);
                    async move {
                        let result = match client.fetch_devices(url).await {
                            Ok(devices) => {
                                update_platform_inventory(state, client, devices).await;
                                Ok(())
                            }
                            Err(err) => Err(err),
                        };
                        tx.send(result.as_ref().copied().map_err(|err| {
                            let refused = err.chain().any(|cause| {
                                cause.downcast_ref::<std::io::Error>().is_some_and(|err| {
                                    err.kind() == std::io::ErrorKind::ConnectionRefused
                                })
                            });
                            (format!("{err:#}"), refused)
                        }))
                        .unwrap();
                        result
                    }
                },
                |delay| {
                    // Let the LAN assertion finish before allowing another cloud attempt.
                    let (resume, wait) = oneshot::channel();
                    wait_tx.send((delay, resume)).unwrap();
                    async { wait.await.unwrap() }
                },
            )
            .await;
        });

        tokio::time::timeout(Duration::from_secs(10), async {
            let mut expected_name = None;
            for outcome in [
                Unavailable,
                ConnectionRefused,
                Recovered("Cloud 1"),
                Unavailable,
                ConnectionRefused,
                Recovered("Cloud 3"),
                Unavailable,
                ConnectionRefused,
                Recovered("Cloud 5"),
            ] {
                let result = results.recv().await.unwrap();
                let (delay, resume) = waits.recv().await.unwrap();
                let seconds = match outcome {
                    Unavailable => {
                        let (error, _) = result.unwrap_err();
                        assert!(error.contains("status 503: Service Unavailable"), "{error}");
                        60
                    }
                    ConnectionRefused => {
                        let (error, refused) = result.unwrap_err();
                        assert!(refused, "expected a refused connection: {error}");
                        60
                    }
                    Recovered(name) => {
                        result.unwrap();
                        expected_name = Some(name);
                        600
                    }
                };
                assert_eq!(delay, Duration::from_secs(seconds));
                let device = state.device_by_id(ID).await.unwrap();
                assert_eq!(topic_safe_id(&device), local_id);
                assert_eq!(state.devices().await.len(), 1);
                assert_eq!(device.govee_name(), expected_name);
                assert_eq!(
                    state.get_platform_client().await.is_some(),
                    expected_name.is_some()
                );
                device
                    .lan_device
                    .unwrap()
                    .send_brightness(42)
                    .await
                    .unwrap();
                let mut bytes = [0; 128];
                let size = lamp.recv(&mut bytes).await.unwrap();
                assert_eq!(
                    serde_json::from_slice::<serde_json::Value>(&bytes[..size]).unwrap(),
                    json!({"msg": {"cmd": "brightness", "data": {"value": 42}}})
                );
                resume.send(()).unwrap();
            }
        })
        .await
        .expect("Platform API did not retry and recover three times");
        worker.abort();
        server.abort();
    }

    #[test]
    fn http_is_not_enabled_by_default() {
        let command = ServeCommand::try_parse_from(["serve"]).unwrap();
        assert!(command.http_bind.is_none());
    }

    #[test]
    fn http_opt_in_preserves_explicit_ipv4_and_ipv6_addresses() {
        for address in ["127.0.0.1:18056", "[::1]:18056"] {
            let command = ServeCommand::try_parse_from(["serve", "--http-bind", address]).unwrap();
            assert_eq!(command.http_bind, Some(address.parse().unwrap()));
        }
    }

    #[test]
    fn invalid_http_bind_is_rejected() {
        for address in ["", "localhost:8056", "127.0.0.1", "127.0.0.1:65536"] {
            assert!(ServeCommand::try_parse_from(["serve", "--http-bind", address]).is_err());
        }
    }

    #[tokio::test]
    async fn occupied_http_port_is_rejected_without_fallback() {
        let reserved = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let state = std::sync::Arc::new(crate::service::state::State::new());
        let err = crate::service::http::run_http_server(state, reserved.local_addr().unwrap())
            .await
            .unwrap_err();
        assert!(err.chain().any(|cause| {
            cause
                .downcast_ref::<std::io::Error>()
                .is_some_and(|err| err.kind() == std::io::ErrorKind::AddrInUse)
        }));
    }

    #[test]
    fn legacy_port_cannot_enable_a_wildcard_listener() {
        assert!(ServeCommand::try_parse_from(["serve", "--http-port", "8056"]).is_err());
    }

    #[test]
    fn wildcard_ipv6_http_bind_parses_but_warns() {
        let command = ServeCommand::try_parse_from(["serve", "--http-bind", "[::]:8056"]).unwrap();
        assert_eq!(command.http_bind, Some("[::]:8056".parse().unwrap()));
    }

    #[test]
    fn non_loopback_http_bind_emits_warning() {
        use std::net::SocketAddr;
        for address in [
            "0.0.0.0:8056",
            "[::]:8056",
            "10.1.2.3:18056",
            "[fd00::1]:18056",
            "[::ffff:10.1.2.3]:18056",
        ] {
            let addr: SocketAddr = address.parse().unwrap();
            let warning = ServeCommand::http_bind_warning(&addr)
                .unwrap_or_else(|| panic!("expected a warning for {addr}"));
            assert!(warning.contains("unauthenticated"), "{warning}");
            assert!(warning.contains(address), "{warning}");
        }
    }

    #[test]
    fn loopback_http_bind_does_not_warn() {
        use std::net::SocketAddr;
        for address in [
            "127.0.0.1:8056",
            "127.200.0.1:18056",
            "[::1]:8056",
            "[::ffff:127.0.0.1]:8056",
        ] {
            let addr: SocketAddr = address.parse().unwrap();
            assert!(
                ServeCommand::http_bind_warning(&addr).is_none(),
                "unexpected warning for {addr}"
            );
        }
    }

    // The add-on ENV path is the risk path of SEC-02; cover the resolver
    // semantics with unit tests (review EXP-R02). Variable names are unique
    // per test so parallel tests cannot observe each other's values.
    #[test]
    fn env_opt_in_valid_value_resolves() {
        let name = "GOVEE_TEST_HTTP_BIND_VALID";
        std::env::set_var(name, "127.0.0.1:18056");
        let resolved: anyhow::Result<Option<std::net::SocketAddr>> = crate::opt_env_var(name);
        std::env::remove_var(name);
        assert_eq!(resolved.unwrap(), Some("127.0.0.1:18056".parse().unwrap()));
    }

    #[test]
    fn env_opt_in_empty_or_invalid_values_fail_closed() {
        for (name, value) in [
            ("GOVEE_TEST_HTTP_BIND_EMPTY", ""),
            ("GOVEE_TEST_HTTP_BIND_INVALID", "not-an-address"),
        ] {
            std::env::set_var(name, value);
            let resolved: anyhow::Result<Option<std::net::SocketAddr>> = crate::opt_env_var(name);
            std::env::remove_var(name);
            assert!(resolved.is_err(), "{name} must fail closed");
        }
    }

    #[test]
    fn env_opt_in_file_variant_reads_parses_and_fails_closed() {
        let name = "GOVEE_TEST_HTTP_BIND_FILE_VARIANT";
        let file_name = "GOVEE_TEST_HTTP_BIND_FILE_VARIANT_FILE";
        // PID suffix keeps the temp path unique across concurrent runs (EXP-RB-02).
        let path = std::env::temp_dir().join(format!(
            "govee-test-http-bind-file-variant-{}",
            std::process::id()
        ));

        std::fs::write(&path, "[::1]:18057\n").unwrap();
        std::env::set_var(file_name, &path);
        let resolved: anyhow::Result<Option<std::net::SocketAddr>> = crate::opt_env_var(name);
        std::env::remove_var(file_name);
        let _ = std::fs::remove_file(&path);
        assert_eq!(resolved.unwrap(), Some("[::1]:18057".parse().unwrap()));

        std::env::set_var(file_name, "not a socket addr");
        let resolved: anyhow::Result<Option<std::net::SocketAddr>> = crate::opt_env_var(name);
        std::env::remove_var(file_name);
        assert!(
            resolved.is_err(),
            "unparsable _FILE content must fail closed"
        );
    }

    #[test]
    fn env_opt_in_missing_file_fails_closed() {
        let name = "GOVEE_TEST_HTTP_BIND_FILE_MISSING";
        let file_name = "GOVEE_TEST_HTTP_BIND_FILE_MISSING_FILE";
        // PID suffix keeps the temp path unique across concurrent runs (EXP-RB-02).
        let path = std::env::temp_dir().join(format!(
            "govee-test-http-bind-file-missing-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_file(&path);
        std::env::set_var(file_name, &path);
        let resolved: anyhow::Result<Option<std::net::SocketAddr>> = crate::opt_env_var(name);
        std::env::remove_var(file_name);
        assert!(resolved.is_err(), "missing _FILE path must fail closed");
    }

    // Bind exactly on the configured address, in-tree: the runtime smoke
    // suite proves this externally; this keeps the property next to the code
    // (review EXP-RB Top-3).
    #[tokio::test]
    async fn http_server_binds_exactly_on_configured_loopback_port() {
        use crate::service::http::run_http_server;
        use crate::service::state::State;
        use std::sync::Arc;

        let state = Arc::new(State::new());
        let reservation = std::net::TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let addr = reservation.local_addr().unwrap();
        drop(reservation);

        let server = tokio::spawn(async move { run_http_server(state, addr).await });
        // The listener appears on exactly the configured address (and only there).
        tokio::time::timeout(std::time::Duration::from_secs(10), async {
            loop {
                if tokio::net::TcpStream::connect(("127.0.0.1", addr.port()))
                    .await
                    .is_ok()
                {
                    break;
                }
                tokio::time::sleep(std::time::Duration::from_millis(50)).await;
            }
        })
        .await
        .expect("http server did not become reachable");
        // EXP-RC-07: prove "exactly" in-tree — the kernel must list the
        // listener on 127.0.0.1 only, never on a wildcard address.
        #[cfg(target_os = "linux")]
        assert_eq!(
            proc_listen_ips(addr.port()),
            vec![addr.ip().to_string()],
            "http server must bind exactly on the configured loopback address"
        );
        server.abort();
    }

    /// Linux `/proc/net/{tcp,tcp6}` IPs with a LISTEN socket on `port`,
    /// decoded to their string form — the kernel's ground truth for
    /// "bound exactly where?" (review EXP-RC-07).
    #[cfg(target_os = "linux")]
    fn proc_listen_ips(port: u16) -> Vec<String> {
        let want_port = format!("{:04X}", port);
        let mut ips = Vec::new();
        for (table, v6) in [("/proc/net/tcp", false), ("/proc/net/tcp6", true)] {
            let Ok(content) = std::fs::read_to_string(table) else {
                continue;
            };
            for line in content.lines().skip(1) {
                let fields: Vec<&str> = line.split_whitespace().collect();
                if fields.len() < 4 || fields[3] != "0A" {
                    continue; // not a LISTEN entry
                }
                let mut local = fields[1].split(':');
                let (Some(ip_hex), Some(port_hex)) = (local.next(), local.next()) else {
                    continue;
                };
                if port_hex != want_port {
                    continue;
                }
                ips.push(decode_proc_ip(ip_hex, v6));
            }
        }
        ips.sort();
        ips
    }

    #[cfg(target_os = "linux")]
    fn decode_proc_ip(hex: &str, v6: bool) -> String {
        let bytes: Vec<u8> = (0..hex.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).expect("valid hex ip"))
            .collect();
        if v6 {
            // /proc/net/tcp6 prints each 32-bit word byte-swapped; ::1 ends
            // in "01000000" (LE word = 1).
            let mut octets = [0u8; 16];
            for i in 0..4 {
                let word = u32::from_le_bytes([
                    bytes[i * 4],
                    bytes[i * 4 + 1],
                    bytes[i * 4 + 2],
                    bytes[i * 4 + 3],
                ]);
                octets[i * 4..i * 4 + 4].copy_from_slice(&word.to_be_bytes());
            }
            std::net::Ipv6Addr::from(octets).to_string()
        } else {
            // The kernel prints the IPv4 address as a little-endian u32:
            // 127.0.0.1 appears as "0100007F".
            let word = u32::from_str_radix(hex, 16).expect("valid hex ip");
            std::net::Ipv4Addr::from(word.to_le_bytes()).to_string()
        }
    }
}
