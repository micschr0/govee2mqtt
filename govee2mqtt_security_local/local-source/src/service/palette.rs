use crate::lan_api::{DeviceColor, SegmentRgb};
use anyhow::Context;
use serde::Deserialize;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

const SCENE_PREFIX: &str = "gv2mqtt-h60c1-palette-";
pub const APPLY: &str = "APPLY";

#[derive(Default)]
pub struct Palettes {
    pub entries: BTreeMap<(String, String), Palette>,
    pub journal: Option<PathBuf>,
}

pub struct Palette {
    pub name: String,
    pub updates: Vec<SegmentRgb>,
}

#[derive(Deserialize)]
struct PaletteOption {
    name: String,
    segment_1: Option<String>,
    segment_2: Option<String>,
    segment_3: Option<String>,
}

pub fn device_id(raw: &str) -> Option<String> {
    let bytes = raw.as_bytes();
    if bytes.len() != 23
        || !bytes.iter().enumerate().all(|(index, ch)| {
            if index % 3 == 2 {
                *ch == b':'
            } else {
                ch.is_ascii_hexdigit()
            }
        })
    {
        return None;
    }
    Some(raw.replace(':', "").to_ascii_lowercase())
}

fn valid_key(key: &str) -> bool {
    let bytes = key.as_bytes();
    (1..=32).contains(&bytes.len())
        && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
        && bytes
            .iter()
            .all(|ch| ch.is_ascii_lowercase() || ch.is_ascii_digit() || matches!(ch, b'-' | b'_'))
}

impl TryFrom<Value> for Palette {
    type Error = anyhow::Error;

    fn try_from(value: Value) -> anyhow::Result<Self> {
        let option: PaletteOption = serde_json::from_value(value)
            .map_err(|_| anyhow::anyhow!("expected a name and optional color strings"))?;
        anyhow::ensure!(!option.name.trim().is_empty(), "scene name is empty");
        let mut updates = Vec::new();
        for (segment, color) in [
            (1, option.segment_1),
            (2, option.segment_2),
            (3, option.segment_3),
        ] {
            let Some(hex) = color else { continue };
            let rgb = hex
                .strip_prefix('#')
                .filter(|s| s.len() == 6 && s.bytes().all(|ch| ch.is_ascii_hexdigit()))
                .with_context(|| format!("segment {segment} must use #RRGGBB"))?;
            let value = u32::from_str_radix(rgb, 16)?;
            updates.push(SegmentRgb {
                segment,
                color: DeviceColor {
                    r: (value >> 16) as u8,
                    g: (value >> 8) as u8,
                    b: value as u8,
                },
            });
        }
        anyhow::ensure!(
            !updates.is_empty(),
            "at least one segment color is required"
        );
        Ok(Self {
            name: option.name.trim().to_owned(),
            updates,
        })
    }
}

impl Palettes {
    pub fn from_addon_options(path: Option<PathBuf>) -> Self {
        let Some(path) = path else {
            return Self::default();
        };
        let entries = match fs::read(&path)
            .context("could not read add-on options")
            .and_then(|data| Self::parse(&data))
        {
            Ok(entries) => entries,
            Err(err) => {
                log::warn!("H60C1 palettes disabled: {err:#}");
                // A failed load is not an instruction to remove existing scenes.
                return Self::default();
            }
        };
        Self {
            entries,
            journal: Some(path.with_file_name("h60c1-palette-discovery.json")),
        }
    }

    fn parse(data: &[u8]) -> anyhow::Result<BTreeMap<(String, String), Palette>> {
        #[derive(Deserialize)]
        struct Options {
            #[serde(default)]
            h60c1_palettes: Vec<Value>,
        }

        // Serde also accepts positional arrays for structs; options must be an object.
        let options: Options = match data.iter().find(|byte| !byte.is_ascii_whitespace()) {
            Some(b'{') => serde_json::from_slice(data).ok(),
            _ => None,
        }
        .context("expected an add-on options object with a palette list")?;
        let mut entries = BTreeMap::new();
        for (index, entry) in options.h60c1_palettes.into_iter().enumerate() {
            let number = index + 1;
            let Some(id) = entry
                .get("device")
                .and_then(Value::as_str)
                .and_then(device_id)
            else {
                log::warn!(
                    "H60C1 palette row {number} ignored: expected the complete Govee LAN ID"
                );
                continue;
            };
            let Some(key) = entry
                .get("key")
                .and_then(Value::as_str)
                .filter(|key| valid_key(key))
            else {
                log::warn!("H60C1 palette row {number} ignored: invalid palette key");
                continue;
            };
            let key = (id, key.to_owned());
            match entries.entry(key) {
                std::collections::btree_map::Entry::Vacant(slot) => {
                    let palette = Palette::try_from(entry).map_err(|err| {
                        log::warn!("H60C1 palette row {number} ignored: {err:#}");
                    });
                    slot.insert(palette.ok());
                }
                std::collections::btree_map::Entry::Occupied(mut slot) => {
                    slot.insert(None);
                    log::warn!(
                        "H60C1 palette row {number}: duplicate device and key; pair disabled"
                    );
                }
            }
        }
        Ok(entries
            .into_iter()
            .filter_map(|(key, value)| Some((key, value?)))
            .collect())
    }
}

pub fn scene_id(id: &str, key: &str) -> String {
    format!("{SCENE_PREFIX}{id}-{key}")
}

pub fn read_discovery_topics(path: &Path) -> anyhow::Result<BTreeSet<String>> {
    let data = match fs::read(path) {
        Ok(data) => data,
        Err(err) if err.kind() == ErrorKind::NotFound => return Ok(BTreeSet::new()),
        Err(err) => return Err(err.into()),
    };
    let topics: BTreeSet<String> = serde_json::from_slice(&data)?;
    anyhow::ensure!(
        topics.iter().all(|topic| is_palette_discovery_topic(topic)),
        "invalid entry in the H60C1 palette discovery journal"
    );
    Ok(topics)
}

fn is_palette_discovery_topic(topic: &str) -> bool {
    if topic.contains(['+', '#', '\0']) {
        return false;
    }
    let mut parts = topic.rsplitn(4, '/');
    let (Some("config"), Some(object), Some("scene"), Some(prefix)) =
        (parts.next(), parts.next(), parts.next(), parts.next())
    else {
        return false;
    };
    !prefix.is_empty()
        && object
            .strip_prefix(SCENE_PREFIX)
            .and_then(|object| object.split_once('-'))
            .is_some_and(|(id, key)| {
                id.len() == 16
                    && id
                        .bytes()
                        .all(|ch| ch.is_ascii_hexdigit() && !ch.is_ascii_uppercase())
                    && valid_key(key)
            })
}

pub fn write_discovery_topics(path: &Path, topics: &BTreeSet<String>) -> anyhow::Result<()> {
    let temporary = path.with_extension("tmp");
    let file = File::create(&temporary)?;
    serde_json::to_writer(&file, topics)?;
    file.sync_all()?;
    fs::rename(temporary, path)?;
    File::open(
        path.parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new(".")),
    )?
    .sync_all()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_only_valid_unique_pairs_and_preserves_black_and_segment_numbers() {
        let entries = Palettes::parse(br##"{"h60c1_palettes":[
            {"device":"00:00:00:00:00:00:00:AB","key":"evening","name":" Relax ","segment_3":"#000000"},
            {"device":"00:00:00:00:00:00:00:CD","key":"evening","name":"First","segment_1":"#123456"},
            {"device":"00:00:00:00:00:00:00:cd","key":"evening","name":false},
            {"device":"00:00:00:00:00:00:00:CD","key":"evening","name":"Third","segment_2":"#ABCDEF"},
            {"device":"00:00:00:00:00:00:00:AB","key":"empty","name":"Missing colors"},
            {"device":"00:00:00:00:00:00:00:AB","key":"bad-color","name":"Bad color","segment_1":"#12345g"},
            {"device":"00:00:00:00:00:00:00:AB","key":"bad-name","name":"  ","segment_1":"#123456"},
            {"device":"00:00:00:00:00:00:00:AB","key":"Bad/key","name":"Bad key","segment_1":"#123456"},
            {"device":"00:AB","key":"short","name":"Short ID","segment_1":"#123456"}
        ]}"##).unwrap();
        assert_eq!(entries.len(), 1);
        let palette = &entries[&("00000000000000ab".into(), "evening".into())];
        assert_eq!(palette.name, "Relax");
        assert_eq!(palette.updates.len(), 1);
        assert_eq!(palette.updates[0].segment, 3);
        assert_eq!(palette.updates[0].color, DeviceColor { r: 0, g: 0, b: 0 });
    }

    #[test]
    fn accepts_missing_and_empty_lists_but_rejects_non_list() {
        assert!(Palettes::parse(br#"{"temperature_scale":"C"}"#)
            .unwrap()
            .is_empty());
        assert!(Palettes::parse(br#"{"h60c1_palettes":[]}"#)
            .unwrap()
            .is_empty());
        assert!(Palettes::parse(br#"{"h60c1_palettes":{}}"#).is_err());
    }

    #[test]
    fn failed_options_load_leaves_existing_discovery_journal_disabled_and_intact() {
        let directory =
            std::env::temp_dir().join(format!("govee-palettes-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&directory).unwrap();
        let options = directory.join("options.json");
        let journal = directory.join("h60c1-palette-discovery.json");
        let seeded =
            b"[\"homeassistant/scene/gv2mqtt-h60c1-palette-00000000000000ab-evening/config\"]\n";
        fs::write(&journal, seeded).unwrap();

        let assert_disabled = || {
            let palettes = Palettes::from_addon_options(Some(options.clone()));
            assert!(palettes.entries.is_empty() && palettes.journal.is_none());
            assert_eq!(fs::read(&journal).unwrap(), seeded);
        };
        assert_disabled(); // Missing file.
        fs::create_dir(&options).unwrap();
        assert_disabled(); // A directory cannot be read as an options file.
        fs::remove_dir(&options).unwrap();
        for data in [b"{".as_slice(), b"[]", br#"{"h60c1_palettes":{}}"#] {
            fs::write(&options, data).unwrap();
            assert_disabled();
        }

        fs::write(
            &options,
            br##"{"h60c1_palettes":[{"device":"00:00:00:00:00:00:00:AB","key":"evening",
                 "name":"Evening","segment_1":"#123456"}]}"##,
        )
        .unwrap();
        let recovered = Palettes::from_addon_options(Some(options.clone()));
        assert_eq!(recovered.journal.as_ref(), Some(&journal));
        let (id, key) = recovered.entries.keys().next().unwrap();
        let topic = format!("homeassistant/scene/{}/config", scene_id(id, key));
        assert_eq!(
            read_discovery_topics(&journal).unwrap(),
            BTreeSet::from([topic])
        );

        for valid_empty in [
            br#"{"temperature_scale":"C"}"#.as_slice(),
            br#"{"h60c1_palettes":[]}"#,
        ] {
            fs::write(&options, valid_empty).unwrap();
            let palettes = Palettes::from_addon_options(Some(options.clone()));
            assert!(palettes.entries.is_empty());
            assert_eq!(palettes.journal.as_ref(), Some(&journal));
        }
        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn cleanup_only_accepts_owned_exact_scene_topics() {
        let id = scene_id("00000000000000ab", "evening-two");
        assert!(is_palette_discovery_topic(&format!(
            "ha/bridge/scene/{id}/config"
        )));
        assert!(!is_palette_discovery_topic(&format!(
            "ha/+/scene/{id}/config"
        )));
        assert!(!is_palette_discovery_topic(&format!(
            "ha/light/{id}/config"
        )));
        assert!(!is_palette_discovery_topic(
            "ha/scene/gv2mqtt-one-click-id/config"
        ));
    }
}
