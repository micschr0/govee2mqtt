use crate::hass_mqtt::base::{Device, EntityConfig, Origin};
use crate::hass_mqtt::button::ButtonConfig;
use crate::hass_mqtt::climate::TargetTemperatureEntity;
use crate::hass_mqtt::humidifier::Humidifier;
use crate::hass_mqtt::instance::EntityList;
use crate::hass_mqtt::light::DeviceLight;
use crate::hass_mqtt::number::WorkModeNumber;
use crate::hass_mqtt::scene::SceneConfig;
use crate::hass_mqtt::select::{SceneModeSelect, WorkModeSelect};
use crate::hass_mqtt::sensor::{CapabilitySensor, DeviceStatusDiagnostic, GlobalFixedDiagnostic};
use crate::hass_mqtt::switch::CapabilitySwitch;
use crate::hass_mqtt::work_mode::ParsedWorkMode;
use crate::lan_api::H60C1_RGB_SEGMENTS;
use crate::platform_api::{DeviceCapability, DeviceCapabilityKind, DeviceType};
use crate::service::device::Device as ServiceDevice;
use crate::service::hass::{availability_topic, oneclick_topic, purge_cache_topic};
use crate::service::palette::{self, APPLY};
use crate::service::state::StateHandle;
use crate::version_info::govee_version;

use uuid::Uuid;

pub async fn enumerate_all_entites(state: &StateHandle) -> anyhow::Result<EntityList> {
    let mut entities = EntityList::new();

    enumerate_global_entities(state, &mut entities).await?;
    enumerate_scenes(state, &mut entities).await;

    let devices = state.devices().await;

    for d in &devices {
        if let Err(err) = enumerate_entities_for_device(d, state, &mut entities).await {
            log::warn!("Could not enumerate all entities for {d}: {err:#}");
        }
    }

    Ok(entities)
}

async fn enumerate_global_entities(
    _state: &StateHandle,
    entities: &mut EntityList,
) -> anyhow::Result<()> {
    entities.add(GlobalFixedDiagnostic::new("Version", govee_version()));
    entities.add(ButtonConfig::new("Purge Caches", purge_cache_topic()));
    Ok(())
}

async fn enumerate_scenes(state: &StateHandle, entities: &mut EntityList) {
    for name in state.one_click_names.lock().await.iter() {
        let unique_id = format!(
            "gv2mqtt-one-click-{}",
            Uuid::new_v5(&Uuid::NAMESPACE_DNS, name.as_bytes()).simple()
        );
        entities.add(SceneConfig {
            base: EntityConfig {
                availability_topic: availability_topic(),
                name: Some(name.clone()),
                entity_category: None,
                origin: Origin::default(),
                device: Device::this_service(),
                unique_id,
                device_class: None,
                icon: None,
            },
            command_topic: oneclick_topic(),
            payload_on: name.clone(),
            default_entity_id: None,
        });
    }
}

pub async fn enumerate_palette_scenes(state: &StateHandle) -> Vec<SceneConfig> {
    let mut scenes = Vec::new();
    for ((id, key), palette) in &state.palettes.entries {
        let Some(device) = state.palette_device(id).await else {
            continue;
        };
        // HA entity IDs cannot contain hyphens; escape them without colliding with underscores.
        let object_key = key.replace('_', "_u").replace('-', "_h");
        scenes.push(SceneConfig {
            base: EntityConfig {
                availability_topic: availability_topic(),
                name: Some(palette.name.clone()),
                device: Device::for_device(&device),
                unique_id: palette::scene_id(id, key),
                ..EntityConfig::default()
            },
            command_topic: format!("gv2mqtt/light/{id}/palettes/{key}/command"),
            payload_on: APPLY.to_owned(),
            default_entity_id: Some(format!("scene.gv2mqtt_h60c1_palette_{id}_{object_key}")),
        });
    }
    scenes
}

async fn entities_for_work_mode(
    d: &ServiceDevice,
    state: &StateHandle,
    cap: &DeviceCapability,
    entities: &mut EntityList,
) -> anyhow::Result<()> {
    let mut work_modes = ParsedWorkMode::with_capability(cap)?;
    work_modes.adjust_for_device(&d.sku);

    let quirk = d.resolve_quirk();

    for work_mode in work_modes.modes.values() {
        let Some(mode_num) = work_mode.value.as_i64() else {
            continue;
        };

        let range = work_mode.contiguous_value_range();

        let show_as_preset = work_mode.should_show_as_preset()
            || quirk
                .as_ref()
                .map(|q| q.should_show_mode_as_preset(&work_mode.name))
                .unwrap_or(false);

        if show_as_preset {
            if work_mode.values.is_empty() {
                entities.add(ButtonConfig::activate_work_mode_preset(
                    d,
                    &format!("Activate Mode: {}", work_mode.label()),
                    &work_mode.name,
                    mode_num,
                    work_mode.default_value(),
                ));
            } else {
                for value in &work_mode.values {
                    if let Some(mode_value) = value.value.as_i64() {
                        entities.add(ButtonConfig::activate_work_mode_preset(
                            d,
                            &value.computed_label,
                            &work_mode.name,
                            mode_num,
                            mode_value,
                        ));
                    }
                }
            }
        } else {
            let label = work_mode.label().to_string();

            entities.add(WorkModeNumber::new(
                d,
                state,
                label,
                &work_mode.name,
                work_mode.value.clone(),
                range,
            ));
        }
    }

    entities.add(WorkModeSelect::new(d, &work_modes, state));

    Ok(())
}

pub async fn enumerate_entities_for_device(
    d: &ServiceDevice,
    state: &StateHandle,
    entities: &mut EntityList,
) -> anyhow::Result<()> {
    if !d.is_controllable() {
        return Ok(());
    }

    entities.add(DeviceStatusDiagnostic::new(d, state));
    entities.add(ButtonConfig::request_platform_data_for_device(d));

    if d.supports_rgb() || d.get_color_temperature_range().is_some() || d.supports_brightness() {
        entities.add(DeviceLight::for_device(d, state, None).await?);
    }

    if matches!(
        d.device_type(),
        DeviceType::Humidifier | DeviceType::Dehumidifier
    ) {
        entities.add(Humidifier::new(d, state).await?);
    }

    if d.device_type() != DeviceType::Light {
        if let Some(scenes) = SceneModeSelect::new(d, state).await? {
            entities.add(scenes);
        }
    }

    if let Some(info) = &d.http_device_info {
        for cap in &info.capabilities {
            match &cap.kind {
                DeviceCapabilityKind::Toggle | DeviceCapabilityKind::OnOff => {
                    entities.add(CapabilitySwitch::new(d, state, cap).await?);
                }
                DeviceCapabilityKind::ColorSetting
                | DeviceCapabilityKind::SegmentColorSetting
                | DeviceCapabilityKind::MusicSetting
                | DeviceCapabilityKind::Event
                | DeviceCapabilityKind::Mode
                | DeviceCapabilityKind::DynamicScene => {}

                DeviceCapabilityKind::Range if cap.instance == "brightness" => {}
                DeviceCapabilityKind::Range if cap.instance == "humidity" => {}
                DeviceCapabilityKind::WorkMode => {
                    entities_for_work_mode(d, state, cap, entities).await?;
                }

                DeviceCapabilityKind::Property => {
                    entities.add(CapabilitySensor::new(d, state, cap).await?);
                }

                DeviceCapabilityKind::TemperatureSetting => {
                    entities.add(TargetTemperatureEntity::new(d, state, cap).await?);
                }

                kind => {
                    log::warn!(
                        "Do something about {kind:?} {} for {d} {cap:?}",
                        cap.instance
                    );
                }
            }
        }
    }

    let segments = if d.lan_rgb_segment_device().is_some() {
        Some(0..H60C1_RGB_SEGMENTS)
    } else {
        d.http_device_info
            .as_ref()
            .and_then(|info| info.supports_segmented_rgb())
    };
    if let Some(segments) = segments {
        for n in segments {
            entities.add(DeviceLight::for_device(d, state, Some(n)).await?);
        }
    }
    Ok(())
}
