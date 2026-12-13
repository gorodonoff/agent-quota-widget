// Stage 1 exposes storage and alert rules ahead of Stage 2 background polling/notifications.
#![allow(dead_code)]

use crate::model::{Basis, Reading, Window};
use chrono::{DateTime, FixedOffset};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

pub const DEFAULT_REFRESH_MINUTES: u32 = 3;
pub const MIN_REFRESH_MINUTES: u32 = 1;
pub const MAX_REFRESH_MINUTES: u32 = 1440;
pub const DEFAULT_TILE_ORDER: [&str; 4] = ["codex", "claude", "agy_gemini", "agy_third_party"];

static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

pub fn config_dir() -> PathBuf {
    #[cfg(windows)]
    {
        let base = std::env::var_os("LOCALAPPDATA")
            .or_else(|| std::env::var_os("USERPROFILE"))
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        base.join("AgentQuotas")
    }
    #[cfg(target_os = "macos")]
    {
        let home = std::env::var_os("HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        home.join("Library")
            .join("Application Support")
            .join("AgentQuotas")
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        let base = std::env::var_os("XDG_CONFIG_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| {
                std::env::var_os("HOME")
                    .map(PathBuf::from)
                    .unwrap_or_else(|| PathBuf::from("."))
                    .join(".config")
            });
        base.join("AgentQuotas")
    }
}

#[allow(dead_code)]
pub fn alerts_path() -> PathBuf {
    config_dir().join("alerts.json")
}

#[allow(dead_code)]
pub fn channels_path() -> PathBuf {
    config_dir().join("channels.json")
}

#[allow(dead_code)]
pub fn preferences_path() -> PathBuf {
    config_dir().join("preferences.json")
}

pub fn readings_cache_path() -> PathBuf {
    config_dir().join("last_readings.json")
}

#[derive(Serialize, Deserialize)]
struct CachedWindowDisk {
    label: String,
    percent: f64,
    basis: String,
    reset: Option<String>,
    reset_at: Option<String>,
    key: Option<String>,
}

#[derive(Serialize, Deserialize)]
struct CachedReadingDisk {
    source: String,
    checked_at: String,
    windows: Vec<CachedWindowDisk>,
}

pub fn save_cached_readings(path: &Path, readings: &BTreeMap<String, Reading>) -> io::Result<()> {
    let mut payload = Vec::new();
    for reading in readings.values() {
        if reading.error.is_some() || reading.windows.is_empty() {
            continue;
        }
        let windows = reading
            .windows
            .iter()
            .map(|w| CachedWindowDisk {
                label: w.label.clone(),
                percent: w.percent,
                basis: match w.basis {
                    Basis::Used => "used".into(),
                    Basis::Remaining => "remaining".into(),
                },
                reset: w.reset.clone(),
                reset_at: w.reset_at.map(|dt| dt.to_rfc3339()),
                key: w.key.clone(),
            })
            .collect();
        payload.push(CachedReadingDisk {
            source: reading.source.clone(),
            checked_at: reading.checked_at.to_rfc3339(),
            windows,
        });
    }
    atomic_write_json(path, &payload, false)
}

pub fn load_cached_readings(path: &Path) -> BTreeMap<String, Reading> {
    let mut loaded = BTreeMap::new();
    let Ok(raw_text) = fs::read_to_string(path) else {
        return loaded;
    };
    let Ok(Value::Array(entries)) = serde_json::from_str::<Value>(&raw_text) else {
        return loaded;
    };
    for entry in entries {
        let Ok(disk) = serde_json::from_value::<CachedReadingDisk>(entry) else {
            continue;
        };
        let Ok(checked_at) = DateTime::parse_from_rfc3339(&disk.checked_at) else {
            continue;
        };
        let mut windows = Vec::new();
        for w in disk.windows {
            let basis = match w.basis.as_str() {
                "used" => Basis::Used,
                "remaining" => Basis::Remaining,
                _ => continue,
            };
            let reset_at = w
                .reset_at
                .as_deref()
                .and_then(|s| DateTime::parse_from_rfc3339(s).ok());
            windows.push(Window::new(w.label, w.percent, basis, w.reset, reset_at, w.key));
        }
        if !windows.is_empty() {
            loaded.insert(
                disk.source.clone(),
                Reading::ok(disk.source, checked_at, windows),
            );
        }
    }
    loaded
}

fn atomic_write_bytes(path: &Path, bytes: &[u8], restricted_unix: bool) -> io::Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "missing parent directory"))?;
    fs::create_dir_all(parent)?;

    let pid = std::process::id();
    let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let tmp_name = format!(
        ".{}.{}.{}.tmp",
        path.file_name().and_then(|s| s.to_str()).unwrap_or("data"),
        pid,
        seq
    );
    let tmp_path = parent.join(tmp_name);

    let write_res = (|| -> io::Result<()> {
        fs::write(&tmp_path, bytes)?;
        #[cfg(unix)]
        if restricted_unix {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&tmp_path, fs::Permissions::from_mode(0o600));
        }
        #[cfg(not(unix))]
        let _ = restricted_unix;
        fs::rename(&tmp_path, path)?;
        Ok(())
    })();

    if write_res.is_err() {
        let _ = fs::remove_file(&tmp_path);
    }
    write_res
}

fn atomic_write_json<T: Serialize>(
    path: &Path,
    value: &T,
    restricted_unix: bool,
) -> io::Result<()> {
    let mut bytes = serde_json::to_vec_pretty(value)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    bytes.push(b'\n');
    atomic_write_bytes(path, &bytes, restricted_unix)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AlertRule {
    pub enabled: bool,
    pub threshold: u8,
    pub fired: BTreeSet<u8>,
    pub boundary: Option<DateTime<FixedOffset>>,
}

impl Default for AlertRule {
    fn default() -> Self {
        Self {
            enabled: false,
            threshold: 80,
            fired: BTreeSet::new(),
            boundary: None,
        }
    }
}

impl AlertRule {
    pub fn observe(
        &mut self,
        used: f64,
        reset_at: Option<DateTime<FixedOffset>>,
        checked_at: DateTime<FixedOffset>,
    ) -> bool {
        if let Some(reset_dt) = reset_at.filter(|&dt| dt > checked_at) {
            if let Some(prev_boundary) = self.boundary {
                if checked_at >= prev_boundary && reset_dt > prev_boundary {
                    self.fired.clear();
                }
            }
            self.boundary = Some(reset_dt);
        } else if reset_at.is_none()
            && used == 0.0
            && self.boundary.is_none_or(|b| checked_at >= b)
        {
            self.fired.clear();
            self.boundary = None;
        }
        self.enabled && used >= f64::from(self.threshold) && !self.fired.contains(&self.threshold)
    }
}

pub fn valid_threshold(value: u8) -> bool {
    (1..=100).contains(&value)
}

#[derive(Serialize, Deserialize)]
struct AlertRuleDisk {
    enabled: bool,
    threshold: u8,
    fired: Vec<u8>,
    boundary: Option<String>,
}

pub type AlertRulesMap = BTreeMap<String, BTreeMap<String, AlertRule>>;

pub fn load_rules(path: &Path) -> Result<AlertRulesMap, String> {
    let raw_text = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(BTreeMap::new()),
        Err(_) => return Err("Could not read alert settings.".into()),
    };
    let disk: BTreeMap<String, BTreeMap<String, AlertRuleDisk>> =
        serde_json::from_str(&raw_text).map_err(|_| "Invalid alert settings.".to_string())?;
    let mut rules = AlertRulesMap::new();
    for (source, entries) in disk {
        let mut out_entries = BTreeMap::new();
        for (label, entry) in entries {
            if !valid_threshold(entry.threshold)
                || !entry.fired.iter().copied().all(valid_threshold)
            {
                return Err("Invalid alert rule.".into());
            }
            let boundary = match entry.boundary {
                Some(ref raw) => Some(
                    DateTime::parse_from_rfc3339(raw)
                        .map_err(|_| "Invalid alert rule.".to_string())?,
                ),
                None => None,
            };
            out_entries.insert(
                label,
                AlertRule {
                    enabled: entry.enabled,
                    threshold: entry.threshold,
                    fired: entry.fired.into_iter().collect(),
                    boundary,
                },
            );
        }
        rules.insert(source, out_entries);
    }
    Ok(rules)
}

pub fn save_rules(path: &Path, rules: &AlertRulesMap) -> io::Result<()> {
    let mut disk: BTreeMap<String, BTreeMap<String, AlertRuleDisk>> = BTreeMap::new();
    for (source, entries) in rules {
        let mut out_entries = BTreeMap::new();
        for (label, rule) in entries {
            out_entries.insert(
                label.clone(),
                AlertRuleDisk {
                    enabled: rule.enabled,
                    threshold: rule.threshold,
                    fired: rule.fired.iter().copied().collect(),
                    boundary: rule.boundary.map(|dt| dt.to_rfc3339()),
                },
            );
        }
        disk.insert(source.clone(), out_entries);
    }
    atomic_write_json(path, &disk, false)
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct DesktopChannel {
    pub enabled: bool,
}

impl Default for DesktopChannel {
    fn default() -> Self {
        Self { enabled: true }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct EmailChannel {
    pub enabled: bool,
    pub host: String,
    pub port: u16,
    pub username: String,
    pub password: String,
    pub from_addr: String,
    pub to_addr: String,
    pub use_tls: bool,
}

impl Default for EmailChannel {
    fn default() -> Self {
        Self {
            enabled: false,
            host: String::new(),
            port: 587,
            username: String::new(),
            password: String::new(),
            from_addr: String::new(),
            to_addr: String::new(),
            use_tls: true,
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct TelegramChannel {
    pub enabled: bool,
    pub bot_token: String,
    pub chat_id: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct TwilioChannel {
    pub enabled: bool,
    pub account_sid: String,
    pub auth_token: String,
    pub from_number: String,
    pub to_number: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct WebhookChannel {
    pub enabled: bool,
    pub url: String,
    pub auth_header: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ChannelsConfig {
    pub desktop: DesktopChannel,
    pub email: EmailChannel,
    pub telegram: TelegramChannel,
    pub whatsapp: TwilioChannel,
    pub sms: TwilioChannel,
    pub webhook: WebhookChannel,
}

pub fn load_channels(path: &Path) -> Result<ChannelsConfig, String> {
    let raw_text = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(ChannelsConfig::default()),
        Err(_) => return Err("Invalid notification channel settings.".into()),
    };
    let value: Value = serde_json::from_str(&raw_text)
        .map_err(|_| "Invalid notification channel settings.".to_string())?;
    if !value.is_object() {
        return Err("Invalid notification channel settings.".into());
    }
    serde_json::from_value(value).map_err(|_| "Invalid notification channel settings.".to_string())
}

pub fn save_channels(path: &Path, channels: &ChannelsConfig) -> io::Result<()> {
    atomic_write_json(path, channels, true)
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WindowState {
    pub topmost: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub width: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub height: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub x: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub y: Option<i32>,
}

impl Default for WindowState {
    fn default() -> Self {
        Self {
            topmost: false,
            width: None,
            height: None,
            x: None,
            y: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Preferences {
    pub theme: String,
    pub refresh_minutes: u32,
    pub tile_order: Vec<String>,
    pub hidden_tiles: Vec<String>,
    pub window: WindowState,
}

impl Default for Preferences {
    fn default() -> Self {
        Self {
            theme: "light".into(),
            refresh_minutes: DEFAULT_REFRESH_MINUTES,
            tile_order: DEFAULT_TILE_ORDER.iter().map(|s| (*s).to_string()).collect(),
            hidden_tiles: Vec::new(),
            window: WindowState::default(),
        }
    }
}

pub fn normalize_tile_order(order: &[String]) -> Vec<String> {
    let mut result = Vec::with_capacity(DEFAULT_TILE_ORDER.len());
    for item in order {
        if DEFAULT_TILE_ORDER.contains(&item.as_str()) && !result.contains(item) {
            result.push(item.clone());
        }
    }
    for item in DEFAULT_TILE_ORDER {
        if !result.iter().any(|existing| existing == item) {
            result.push(item.to_string());
        }
    }
    result
}

pub fn normalize_hidden_tiles(hidden: &[String]) -> Vec<String> {
    let mut result = Vec::new();
    for item in hidden {
        if DEFAULT_TILE_ORDER.contains(&item.as_str()) && !result.contains(item) {
            result.push(item.clone());
        }
    }
    result
}

pub fn load_preferences(path: &Path) -> Preferences {
    let mut prefs = Preferences::default();
    let Ok(raw_text) = fs::read_to_string(path) else {
        return prefs;
    };
    let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&raw_text) else {
        return prefs;
    };

    if let Some(theme) = map.get("theme").and_then(Value::as_str) {
        if theme == "light" || theme == "dark" {
            prefs.theme = theme.to_string();
        }
    }
    if let Some(mins) = map.get("refresh_minutes").and_then(Value::as_u64) {
        if (u64::from(MIN_REFRESH_MINUTES)..=u64::from(MAX_REFRESH_MINUTES)).contains(&mins) {
            prefs.refresh_minutes = mins as u32;
        }
    }
    if let Some(arr) = map.get("tile_order").and_then(Value::as_array) {
        let items: Vec<String> = arr
            .iter()
            .filter_map(Value::as_str)
            .map(ToString::to_string)
            .collect();
        prefs.tile_order = normalize_tile_order(&items);
    }
    if let Some(arr) = map.get("hidden_tiles").and_then(Value::as_array) {
        let items: Vec<String> = arr
            .iter()
            .filter_map(Value::as_str)
            .map(ToString::to_string)
            .collect();
        prefs.hidden_tiles = normalize_hidden_tiles(&items);
    }
    if let Some(win_val) = map.get("rust_window") {
        if let Ok(win) = serde_json::from_value::<WindowState>(win_val.clone()) {
            prefs.window = win;
        }
    }
    prefs
}

pub fn save_preferences(path: &Path, prefs: &Preferences) -> io::Result<()> {
    let mut map: Map<String, Value> = match fs::read_to_string(path) {
        Ok(text) => match serde_json::from_str::<Value>(&text) {
            Ok(Value::Object(existing)) => existing,
            _ => Map::new(),
        },
        Err(_) => Map::new(),
    };

    let theme = if prefs.theme == "dark" {
        "dark"
    } else {
        "light"
    };
    let refresh = prefs
        .refresh_minutes
        .clamp(MIN_REFRESH_MINUTES, MAX_REFRESH_MINUTES);

    map.insert("theme".into(), Value::String(theme.into()));
    map.insert("refresh_minutes".into(), Value::from(refresh));
    map.insert(
        "tile_order".into(),
        serde_json::to_value(normalize_tile_order(&prefs.tile_order)).unwrap(),
    );
    map.insert(
        "hidden_tiles".into(),
        serde_json::to_value(normalize_hidden_tiles(&prefs.hidden_tiles)).unwrap(),
    );
    map.insert(
        "rust_window".into(),
        serde_json::to_value(&prefs.window).unwrap(),
    );

    atomic_write_json(path, &Value::Object(map), false)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "agent_quota_widget_test_{}_{}",
            name,
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn alert_rule_deduplicates_and_resets_on_rollover_or_zero() {
        let t0 = DateTime::parse_from_rfc3339("2026-12-12T10:00:00+02:00").unwrap();
        let r1 = DateTime::parse_from_rfc3339("2026-12-12T15:00:00+02:00").unwrap();
        let t1 = DateTime::parse_from_rfc3339("2026-12-12T15:05:00+02:00").unwrap();
        let r2 = DateTime::parse_from_rfc3339("2026-12-12T20:00:00+02:00").unwrap();

        let mut rule = AlertRule {
            enabled: true,
            threshold: 80,
            ..Default::default()
        };
        assert!(rule.observe(85.0, Some(r1), t0));
        rule.fired.insert(rule.threshold);
        assert!(!rule.observe(90.0, Some(r1), t0));
        assert!(rule.observe(82.0, Some(r2), t1));

        let mut no_date_rule = AlertRule {
            enabled: true,
            threshold: 80,
            ..Default::default()
        };
        assert!(no_date_rule.observe(85.0, None, t0));
        no_date_rule.fired.insert(80);
        assert!(!no_date_rule.observe(0.0, None, t0));
        assert!(no_date_rule.observe(81.0, None, t1));
    }

    #[test]
    fn alerts_channels_and_preferences_roundtrip_and_preserve_unknown_keys() {
        let dir = temp_dir("storage_roundtrip");

        let alerts_file = dir.join("alerts.json");
        let mut rules = AlertRulesMap::new();
        rules.entry("Codex".into()).or_default().insert(
            "primary".into(),
            AlertRule {
                enabled: true,
                threshold: 90,
                fired: [90].into_iter().collect(),
                boundary: Some(
                    DateTime::parse_from_rfc3339("2026-12-12T16:30:00+02:00").unwrap(),
                ),
            },
        );
        save_rules(&alerts_file, &rules).unwrap();
        let loaded_rules = load_rules(&alerts_file).unwrap();
        assert_eq!(loaded_rules, rules);

        let channels_file = dir.join("channels.json");
        let mut channels = ChannelsConfig::default();
        channels.telegram.enabled = true;
        channels.telegram.chat_id = "12345".into();
        save_channels(&channels_file, &channels).unwrap();
        assert_eq!(load_channels(&channels_file).unwrap(), channels);

        let prefs_file = dir.join("preferences.json");
        fs::write(&prefs_file, r#"{"custom_flag": true, "theme": "dark"}"#).unwrap();
        let mut prefs = load_preferences(&prefs_file);
        assert_eq!(prefs.theme, "dark");
        prefs.refresh_minutes = 5;
        save_preferences(&prefs_file, &prefs).unwrap();

        let raw: Value =
            serde_json::from_str(&fs::read_to_string(&prefs_file).unwrap()).unwrap();
        assert_eq!(raw["custom_flag"], Value::Bool(true));
        assert_eq!(raw["refresh_minutes"], Value::from(5));
        assert!(alerts_path().ends_with("alerts.json"));
        assert!(channels_path().ends_with("channels.json"));
        assert!(preferences_path().ends_with("preferences.json"));
        assert!(readings_cache_path().ends_with("last_readings.json"));

        let cache_file = dir.join("last_readings.json");
        let checked = DateTime::parse_from_rfc3339("2026-12-12T14:15:00+02:00").unwrap();
        let reset_at = DateTime::parse_from_rfc3339("2026-12-12T16:30:00+02:00").unwrap();
        let mut cached_map = BTreeMap::new();
        cached_map.insert(
            "Codex".into(),
            Reading::ok(
                "Codex",
                checked,
                vec![Window::new(
                    "5-hour",
                    49.0,
                    Basis::Used,
                    Some("2026-12-12 16:30+02:00".into()),
                    Some(reset_at),
                    Some("primary".into()),
                )],
            ),
        );
        save_cached_readings(&cache_file, &cached_map).unwrap();
        let loaded_cache = load_cached_readings(&cache_file);
        assert_eq!(loaded_cache, cached_map);

        fs::write(&cache_file, "{not valid json").unwrap();
        assert!(load_cached_readings(&cache_file).is_empty());

        let _ = fs::remove_dir_all(&dir);
    }
}
