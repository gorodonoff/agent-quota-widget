use crate::alerts::evaluate_alerts;
use crate::icon::build_tray_icon_rgba;
use crate::model::{format_percent, quota_groups, window_sort_key, Reading, Window};
use crate::notify::{dispatch_notification, enabled_channel_names};
use crate::providers;
use crate::storage::{
    alerts_path, channels_path, load_cached_readings, load_channels, load_preferences,
    load_rules, preferences_path, readings_cache_path, save_cached_readings, save_channels,
    save_preferences, save_rules, AlertRule, AlertRulesMap, ChannelsConfig, Preferences,
    DEFAULT_TILE_ORDER, MAX_REFRESH_MINUTES, MIN_REFRESH_MINUTES,
};
use chrono::{DateTime, FixedOffset, Local, NaiveDate};
use iced::widget::{
    button, checkbox, column, container, pick_list, progress_bar, row, scrollable, stack, text,
    text_input, Space,
};
use iced::{
    font, window, Alignment, Background, Border, Color, Element, Font, Length, Point, Size,
    Subscription, Task, Theme,
};
use std::collections::BTreeMap;
use std::future::Future;
use std::pin::Pin;
use std::process::{Command, ExitCode};
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll, Waker};
use std::time::Duration;

const BOLD_FONT: Font = Font {
    weight: font::Weight::Bold,
    ..Font::DEFAULT
};

const MAX_GRID_COLS: usize = 8;
const CARD_SLOT_WIDTH: f32 = 310.0;
const GRID_HORIZONTAL_PADDING: f32 = 20.0;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Tab {
    Dashboard,
    Alerts,
    Accounts,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum AlertsSubTab {
    Thresholds,
    Channels,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ChannelKind {
    Desktop,
    Email,
    Telegram,
    WhatsApp,
    Sms,
    Webhook,
}

impl ChannelKind {
    const ALL: [Self; 6] = [
        Self::Desktop,
        Self::Email,
        Self::Telegram,
        Self::WhatsApp,
        Self::Sms,
        Self::Webhook,
    ];
}

impl std::fmt::Display for ChannelKind {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Desktop => "Desktop",
            Self::Email => "Email (SMTP)",
            Self::Telegram => "Telegram",
            Self::WhatsApp => "WhatsApp (Twilio)",
            Self::Sms => "SMS (Twilio)",
            Self::Webhook => "Webhook (HTTP POST)",
        })
    }
}

#[derive(Debug, Clone)]
struct TileView {
    id: &'static str,
    badge: &'static str,
    title: String,
    accent: Color,
    reading: Option<Reading>,
    stale: bool,
    error_note: Option<String>,
    windows: Vec<(String, Window)>,
}

#[derive(Debug, Clone)]
enum Message {
    RefreshRequested,
    RefreshCompleted(Vec<Reading>),
    Tick,
    ToggleTab(Tab),
    ToggleCardsPanel,
    ToggleTileVisible(String, bool),
    SwitchAlertsSubTab(AlertsSubTab),
    ToggleTheme,
    MoveTileLeft(String),
    MoveTileRight(String),
    HideTile(String),
    ShowAllTiles,
    ResetTileOrder,
    AdjustRefresh(i32),
    ToggleAlwaysOnTop(bool),
    WindowLevelApplied,
    WindowResized(Size),
    WindowMoved(Point),
    SelectAlertWindow(String),
    ToggleAlertEnabled(bool),
    AlertThresholdChanged(String),
    SaveAlertRule,
    TestNotifications,
    TestNotificationDone(Result<(), String>),
    SelectChannel(ChannelKind),
    ToggleChannelEnabled(bool),
    ToggleEmailTls(bool),
    ChannelFieldChanged(String, String),
    SaveChannel,
    AccountSignIn(&'static str),
}

struct BlockingFuture<T> {
    state: Arc<Mutex<(Option<T>, Option<Waker>)>>,
}

impl<T> Future for BlockingFuture<T> {
    type Output = T;

    fn poll(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Self::Output> {
        let mut guard = self.state.lock().unwrap();
        if let Some(value) = guard.0.take() {
            Poll::Ready(value)
        } else {
            guard.1 = Some(cx.waker().clone());
            Poll::Pending
        }
    }
}

fn spawn_blocking_task<T, F, M>(work: F, map: fn(T) -> M) -> Task<M>
where
    T: Send + 'static,
    F: FnOnce() -> T + Send + 'static,
    M: Send + 'static,
{
    let state: Arc<Mutex<(Option<T>, Option<Waker>)>> = Arc::new(Mutex::new((None, None)));
    let worker_state = Arc::clone(&state);
    std::thread::spawn(move || {
        let result = work();
        let mut guard = worker_state.lock().unwrap();
        guard.0 = Some(result);
        if let Some(waker) = guard.1.take() {
            waker.wake();
        }
    });
    Task::perform(BlockingFuture { state }, map)
}

pub fn columns_for_width(window_width: f32, tile_count: usize) -> usize {
    if tile_count <= 1 {
        return 1;
    }
    let usable = (window_width - GRID_HORIZONTAL_PADDING).max(CARD_SLOT_WIDTH);
    let fit = (usable / CARD_SLOT_WIDTH).floor() as usize;
    fit.clamp(1, MAX_GRID_COLS).min(tile_count)
}

fn tile_estimated_height(tile: &TileView) -> f32 {
    let mut h = 48.0;
    if tile.error_note.is_some() {
        h += 20.0;
    }
    if tile.windows.is_empty() {
        h += 20.0;
    } else {
        h += 40.0 * (tile.windows.len() as f32);
    }
    h
}

fn desired_dashboard_height(tiles: &[TileView], cols: usize, show_cards_panel: bool) -> f32 {
    let cols = cols.max(1);
    let mut height = 112.0;
    if show_cards_panel {
        height += 170.0;
    }
    if tiles.is_empty() {
        height += 80.0;
    } else {
        let rows = tiles.chunks(cols);
        let row_count = rows.len();
        for row_tiles in tiles.chunks(cols) {
            let row_h = row_tiles
                .iter()
                .map(tile_estimated_height)
                .fold(0.0_f32, f32::max);
            height += row_h;
        }
        if row_count > 1 {
            height += 7.0 * ((row_count - 1) as f32);
        }
    }
    height.clamp(220.0, 860.0)
}

fn needs_window_resize(cur_w: f32, cur_h: f32, target_w: f32, target_h: f32) -> bool {
    (cur_w - target_w).abs() >= 2.0 || (cur_h - target_h).abs() >= 2.0
}

pub fn format_ui_reset(window: &Window, today: NaiveDate) -> String {
    if let Some(reset_at) = window.reset_at {
        let local_dt = reset_at.with_timezone(&Local);
        let date = local_dt.date_naive();
        let hm = local_dt.format("%H:%M");
        if date == today {
            return format!("Today, {}", hm);
        }
        if today.succ_opt() == Some(date) {
            return format!("Tomorrow, {}", hm);
        }
        return format!("{} {}, {}", local_dt.format("%-d"), local_dt.format("%b"), hm);
    }
    window
        .reset
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("—")
        .to_string()
}

fn tile_display_name(id: &str) -> &'static str {
    match id {
        "codex" => "Codex",
        "claude" => "Claude Code",
        "agy_gemini" => "Antigravity · Gemini",
        "agy_third_party" => "Antigravity · Claude / GPT",
        _ => "Unknown",
    }
}

fn build_tiles(
    prefs: &Preferences,
    latest: &BTreeMap<String, Reading>,
    cached: &BTreeMap<String, Reading>,
) -> Vec<TileView> {
    let mut out = Vec::new();
    for id in &prefs.tile_order {
        if prefs.hidden_tiles.iter().any(|h| h == id) {
            continue;
        }
        let tile = match id.as_str() {
            "codex" => make_provider_tile(
                "codex",
                "C",
                "Codex",
                Color::from_rgb8(129, 140, 248),
                latest.get("Codex"),
                cached.get("Codex"),
                None,
            ),
            "claude" => make_provider_tile(
                "claude",
                "A",
                "Claude Code",
                Color::from_rgb8(249, 115, 22),
                latest.get("Claude Code"),
                cached.get("Claude Code"),
                None,
            ),
            "agy_gemini" => make_provider_tile(
                "agy_gemini",
                "G",
                "Antigravity · Gemini",
                Color::from_rgb8(20, 184, 166),
                latest.get("Google Antigravity"),
                cached.get("Google Antigravity"),
                Some("Gemini Models"),
            ),
            "agy_third_party" => make_provider_tile(
                "agy_third_party",
                "G",
                "Antigravity · Claude / GPT",
                Color::from_rgb8(56, 189, 248),
                latest.get("Google Antigravity"),
                cached.get("Google Antigravity"),
                Some("Third-party models (Claude / GPT)"),
            ),
            _ => continue,
        };
        out.push(tile);
    }
    out
}

fn make_provider_tile(
    id: &'static str,
    badge: &'static str,
    title: &str,
    accent: Color,
    latest: Option<&Reading>,
    cached: Option<&Reading>,
    agy_group: Option<&str>,
) -> TileView {
    let (display_reading, stale, error_note) = match (latest, cached) {
        (Some(cur), Some(prev)) if cur.error.is_some() => (
            Some(prev.clone()),
            true,
            Some(format!(
                "Cached {} · {}",
                prev.checked_at.format("%H:%M"),
                cur.error.as_deref().unwrap_or("Unavailable")
            )),
        ),
        (Some(cur), None) if cur.error.is_some() => (None, false, cur.error.clone()),
        (Some(cur), _) => (Some(cur.clone()), false, None),
        (None, Some(prev)) => (Some(prev.clone()), true, None),
        (None, None) => (None, false, None),
    };

    let mut windows = Vec::new();
    if let Some(ref reading) = display_reading {
        if let Some(target_group) = agy_group {
            for (group, entries) in quota_groups(reading) {
                if group == target_group {
                    for (lbl, w) in entries {
                        windows.push((lbl, w.clone()));
                    }
                }
            }
        } else {
            for w in &reading.windows {
                windows.push((w.label.clone(), w.clone()));
            }
            windows.sort_by_key(|(_, w)| window_sort_key(w));
        }
    }

    TileView {
        id,
        badge,
        title: title.to_string(),
        accent,
        reading: display_reading,
        stale,
        error_note,
        windows,
    }
}

fn launch_login_terminal(provider: &str) -> Result<(), String> {
    let cli_cmd = match provider {
        "Codex" => "codex login",
        "Claude Code" => "claude",
        "Google Antigravity" => "agy login",
        _ => return Err("Unknown provider.".into()),
    };

    #[cfg(windows)]
    {
        Command::new("cmd.exe")
            .args(["/c", "start", "", "cmd.exe", "/k", cli_cmd])
            .spawn()
            .map(|_| ())
            .map_err(|_| format!("Could not launch terminal for {}.", cli_cmd))
    }
    #[cfg(target_os = "macos")]
    {
        let script = format!("tell application \"Terminal\" to do script \"{}\"", cli_cmd);
        Command::new("osascript")
            .args(["-e", &script])
            .spawn()
            .map(|_| ())
            .map_err(|_| format!("Could not launch Terminal for {}.", cli_cmd))
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        Command::new("x-terminal-emulator")
            .args(["-e", "sh", "-lc", &format!("{}; exec sh", cli_cmd)])
            .spawn()
            .map(|_| ())
            .map_err(|_| format!("Could not launch terminal for {}.", cli_cmd))
    }
}

struct App {
    tab: Tab,
    alerts_subtab: AlertsSubTab,
    show_cards_panel: bool,
    window_width: f32,
    window_height: f32,
    last_cols: usize,
    prefs: Preferences,
    rules: AlertRulesMap,
    channels: ChannelsConfig,
    last_success: BTreeMap<String, Reading>,
    latest_readings: BTreeMap<String, Reading>,
    refreshing: bool,
    last_checked: Option<DateTime<FixedOffset>>,
    // Alerts form state
    alert_choices: Vec<(String, String, String)>,
    selected_alert_label: Option<String>,
    alert_enabled_input: bool,
    alert_threshold_input: String,
    alert_feedback: String,
    // Channels form state
    selected_channel: ChannelKind,
    email_port_input: String,
    channel_feedback: String,
    // Accounts feedback
    account_feedback: String,
}

impl App {
    fn new() -> (Self, Task<Message>) {
        let prefs = load_preferences(&preferences_path());
        let rules = load_rules(&alerts_path()).unwrap_or_default();
        let channels = load_channels(&channels_path()).unwrap_or_default();
        let email_port_input = channels.email.port.to_string();
        let last_success = load_cached_readings(&readings_cache_path());
        let latest_readings = last_success.clone();
        let window_width = prefs.window.width.unwrap_or(330).max(310) as f32;
        let initial_tiles = build_tiles(&prefs, &latest_readings, &last_success);
        let initial_cols = columns_for_width(window_width, initial_tiles.len());
        let initial_height = desired_dashboard_height(&initial_tiles, initial_cols, false);

        let mut app = Self {
            tab: Tab::Dashboard,
            alerts_subtab: AlertsSubTab::Thresholds,
            show_cards_panel: false,
            window_width,
            window_height: initial_height,
            last_cols: initial_cols,
            prefs,
            rules,
            channels,
            last_success,
            latest_readings,
            refreshing: true,
            last_checked: None,
            alert_choices: Vec::new(),
            selected_alert_label: None,
            alert_enabled_input: false,
            alert_threshold_input: "80".into(),
            alert_feedback: String::new(),
            selected_channel: ChannelKind::Desktop,
            email_port_input,
            channel_feedback: String::new(),
            account_feedback: String::new(),
        };
        app.rebuild_alert_choices();
        let task = spawn_blocking_task(providers::snapshot, Message::RefreshCompleted);
        (app, task)
    }

    fn theme(&self) -> Theme {
        if self.prefs.theme == "dark" {
            Theme::Dark
        } else {
            Theme::Light
        }
    }

    fn subscription(&self) -> Subscription<Message> {
        let tick = iced::time::every(Duration::from_secs(
            u64::from(self.prefs.refresh_minutes) * 60,
        ))
        .map(|_| Message::Tick);

        let win_events = iced::event::listen_with(|event, _status, _id| match event {
            iced::Event::Window(window::Event::Resized(size)) => Some(Message::WindowResized(size)),
            iced::Event::Window(window::Event::Moved(pos)) => Some(Message::WindowMoved(pos)),
            _ => None,
        });

        Subscription::batch([tick, win_events])
    }

    fn rebuild_alert_choices(&mut self) {
        let mut entries: Vec<(String, String, String)> = Vec::new();
        for (source, source_rules) in &self.rules {
            for key in source_rules.keys() {
                entries.push((format!("{} / {}", source, key), source.clone(), key.clone()));
            }
        }
        for reading in self.latest_readings.values() {
            for (_, entries_grp) in quota_groups(reading) {
                for (_, w) in entries_grp {
                    let key = w.alert_key().to_string();
                    entries.retain(|(_, s, k)| !(s == &reading.source && k == &key));
                    entries.push((
                        format!("{} / {}", reading.source, w.label),
                        reading.source.clone(),
                        key,
                    ));
                }
            }
        }
        entries.sort_by(|a, b| a.0.cmp(&b.0));
        self.alert_choices = entries;

        let current_valid = self
            .selected_alert_label
            .as_ref()
            .is_some_and(|lbl| self.alert_choices.iter().any(|(c, _, _)| c == lbl));
        if !current_valid {
            self.selected_alert_label = self.alert_choices.first().map(|(c, _, _)| c.clone());
        }
        self.sync_alert_form_from_selection();
    }

    fn sync_alert_form_from_selection(&mut self) {
        let Some(selected) = self.selected_alert_label.as_ref() else {
            return;
        };
        if let Some((_, source, key)) = self.alert_choices.iter().find(|(c, _, _)| c == selected) {
            let rule = self
                .rules
                .get(source)
                .and_then(|m| m.get(key))
                .cloned()
                .unwrap_or_default();
            self.alert_enabled_input = rule.enabled;
            self.alert_threshold_input = rule.threshold.to_string();
        }
    }

    fn persist_prefs(&self) {
        let _ = save_preferences(&preferences_path(), &self.prefs);
    }

    fn snap_height_task(&mut self) -> Task<Message> {
        let tiles = build_tiles(&self.prefs, &self.latest_readings, &self.last_success);
        let cols = columns_for_width(self.window_width, tiles.len());
        let target_h = desired_dashboard_height(&tiles, cols, self.show_cards_panel);
        let width = self.window_width.max(310.0);
        self.last_cols = cols;
        if !needs_window_resize(self.window_width, self.window_height, width, target_h) {
            return Task::none();
        }
        self.window_height = target_h;
        self.prefs.window.height = Some(target_h.round() as i32);
        self.persist_prefs();
        window::get_latest()
            .and_then(move |id| window::resize(id, Size::new(width, target_h)))
            .map(|_: ()| Message::WindowLevelApplied)
    }

    fn move_tile(&mut self, id: &str, delta: isize) {
        let visible: Vec<String> = self
            .prefs
            .tile_order
            .iter()
            .filter(|t| !self.prefs.hidden_tiles.contains(t))
            .cloned()
            .collect();
        let Some(pos) = visible.iter().position(|t| t == id) else {
            return;
        };
        let target_pos = (pos as isize + delta).clamp(0, (visible.len() as isize) - 1) as usize;
        if target_pos == pos {
            return;
        }
        let swap_id = &visible[target_pos];
        let Some(idx_a) = self.prefs.tile_order.iter().position(|t| t == id) else {
            return;
        };
        let Some(idx_b) = self.prefs.tile_order.iter().position(|t| t == swap_id) else {
            return;
        };
        self.prefs.tile_order.swap(idx_a, idx_b);
        self.persist_prefs();
    }

    fn update(&mut self, message: Message) -> Task<Message> {
        match message {
            Message::RefreshRequested | Message::Tick => {
                if self.refreshing {
                    return Task::none();
                }
                self.refreshing = true;
                spawn_blocking_task(providers::snapshot, Message::RefreshCompleted)
            }
            Message::RefreshCompleted(readings) => {
                self.refreshing = false;
                let now = Local::now().fixed_offset();
                self.last_checked = Some(now);

                let mut cache_updated = false;
                for reading in &readings {
                    self.latest_readings.insert(reading.source.clone(), reading.clone());
                    if reading.error.is_none() && !reading.windows.is_empty() {
                        self.last_success.insert(reading.source.clone(), reading.clone());
                        cache_updated = true;
                    }
                }
                if cache_updated {
                    let _ = save_cached_readings(&readings_cache_path(), &self.last_success);
                }

                let channels = self.channels.clone();
                let mut notifications_to_send: Vec<(String, String)> = Vec::new();
                let _ = evaluate_alerts(
                    &readings,
                    &mut self.rules,
                    self.prefs.refresh_minutes,
                    now,
                    &mut |source, msg| {
                        notifications_to_send.push((source.to_string(), msg.to_string()));
                        Ok(())
                    },
                );
                if !self.rules.is_empty() {
                    let _ = save_rules(&alerts_path(), &self.rules);
                }
                if !notifications_to_send.is_empty() {
                    std::thread::spawn(move || {
                        for (src, msg) in notifications_to_send {
                            let _ = dispatch_notification(&channels, &src, &msg);
                        }
                    });
                }
                self.rebuild_alert_choices();
                if self.tab == Tab::Dashboard {
                    self.snap_height_task()
                } else {
                    Task::none()
                }
            }
            Message::ToggleTab(target) => {
                self.tab = if self.tab == target {
                    Tab::Dashboard
                } else {
                    target
                };
                if self.tab != Tab::Dashboard {
                    self.show_cards_panel = false;
                    Task::none()
                } else {
                    self.snap_height_task()
                }
            }
            Message::ToggleCardsPanel => {
                if self.tab != Tab::Dashboard {
                    self.tab = Tab::Dashboard;
                    self.show_cards_panel = true;
                } else {
                    self.show_cards_panel = !self.show_cards_panel;
                }
                self.snap_height_task()
            }
            Message::ToggleTileVisible(id, visible) => {
                if visible {
                    self.prefs.hidden_tiles.retain(|t| t != &id);
                } else if !self.prefs.hidden_tiles.contains(&id) {
                    self.prefs.hidden_tiles.push(id);
                }
                self.persist_prefs();
                self.snap_height_task()
            }
            Message::SwitchAlertsSubTab(sub) => {
                self.alerts_subtab = sub;
                Task::none()
            }
            Message::ToggleTheme => {
                self.prefs.theme = if self.prefs.theme == "dark" {
                    "light".into()
                } else {
                    "dark".into()
                };
                self.persist_prefs();
                Task::none()
            }
            Message::MoveTileLeft(id) => {
                self.move_tile(&id, -1);
                Task::none()
            }
            Message::MoveTileRight(id) => {
                self.move_tile(&id, 1);
                Task::none()
            }
            Message::HideTile(id) => {
                if !self.prefs.hidden_tiles.contains(&id) {
                    self.prefs.hidden_tiles.push(id);
                    self.persist_prefs();
                }
                self.snap_height_task()
            }
            Message::ShowAllTiles => {
                self.prefs.hidden_tiles.clear();
                self.persist_prefs();
                self.snap_height_task()
            }
            Message::ResetTileOrder => {
                self.prefs.tile_order = DEFAULT_TILE_ORDER.iter().map(|s| (*s).to_string()).collect();
                self.prefs.hidden_tiles.clear();
                self.persist_prefs();
                self.snap_height_task()
            }
            Message::AdjustRefresh(delta) => {
                let next = (self.prefs.refresh_minutes as i32 + delta)
                    .clamp(MIN_REFRESH_MINUTES as i32, MAX_REFRESH_MINUTES as i32)
                    as u32;
                if next != self.prefs.refresh_minutes {
                    self.prefs.refresh_minutes = next;
                    self.persist_prefs();
                }
                Task::none()
            }
            Message::ToggleAlwaysOnTop(topmost) => {
                self.prefs.window.topmost = topmost;
                self.persist_prefs();
                let level = if topmost {
                    window::Level::AlwaysOnTop
                } else {
                    window::Level::Normal
                };
                window::get_latest()
                    .and_then(move |id| window::change_level(id, level))
                    .map(|_: ()| Message::WindowLevelApplied)
            }
            Message::WindowLevelApplied => Task::none(),
            Message::WindowResized(size) => {
                if size.width < 200.0 || size.height < 150.0 {
                    return Task::none();
                }
                self.window_width = size.width;
                self.window_height = size.height;
                self.prefs.window.width = Some(size.width.round() as i32);
                self.prefs.window.height = Some(size.height.round() as i32);
                let visible_count = self
                    .prefs
                    .tile_order
                    .iter()
                    .filter(|t| !self.prefs.hidden_tiles.contains(t))
                    .count();
                let new_cols = columns_for_width(size.width, visible_count);
                if self.tab == Tab::Dashboard && new_cols != self.last_cols {
                    return self.snap_height_task();
                }
                self.persist_prefs();
                Task::none()
            }
            Message::WindowMoved(pos) => {
                if pos.x <= -10_000.0
                    || pos.y <= -10_000.0
                    || pos.x >= 20_000.0
                    || pos.y >= 20_000.0
                {
                    return Task::none();
                }
                self.prefs.window.x = Some(pos.x.round() as i32);
                self.prefs.window.y = Some(pos.y.round() as i32);
                self.persist_prefs();
                Task::none()
            }
            Message::SelectAlertWindow(choice) => {
                self.selected_alert_label = Some(choice);
                self.alert_feedback.clear();
                self.sync_alert_form_from_selection();
                Task::none()
            }
            Message::ToggleAlertEnabled(val) => {
                self.alert_enabled_input = val;
                Task::none()
            }
            Message::AlertThresholdChanged(val) => {
                self.alert_threshold_input = val;
                Task::none()
            }
            Message::SaveAlertRule => {
                let Ok(threshold) = self.alert_threshold_input.trim().parse::<u8>() else {
                    self.alert_feedback = "Enter a whole number from 1 to 100.".into();
                    return Task::none();
                };
                if !(1..=100).contains(&threshold) {
                    self.alert_feedback = "Enter a whole number from 1 to 100.".into();
                    return Task::none();
                }
                let Some(selected) = self.selected_alert_label.as_ref() else {
                    self.alert_feedback = "Select a quota window first.".into();
                    return Task::none();
                };
                if let Some((_, source, key)) =
                    self.alert_choices.iter().find(|(c, _, _)| c == selected)
                {
                    let entry = self
                        .rules
                        .entry(source.clone())
                        .or_default()
                        .entry(key.clone())
                        .or_insert_with(AlertRule::default);
                    entry.enabled = self.alert_enabled_input;
                    entry.threshold = threshold;
                    match save_rules(&alerts_path(), &self.rules) {
                        Ok(()) => {
                            self.alert_feedback =
                                "Saved. Threshold applies on the next successful refresh.".into();
                        }
                        Err(_) => {
                            self.alert_feedback = "Could not save alert settings.".into();
                        }
                    }
                }
                Task::none()
            }
            Message::TestNotifications => {
                let channels = self.channels.clone();
                spawn_blocking_task(
                    move || {
                        dispatch_notification(
                            &channels,
                            "Agent Quotas",
                            "Test notification across enabled channels.",
                        )
                    },
                    Message::TestNotificationDone,
                )
            }
            Message::TestNotificationDone(res) => {
                let msg = match res {
                    Ok(()) => "Test notification dispatched to enabled channels.".to_string(),
                    Err(e) => e,
                };
                self.alert_feedback = msg.clone();
                self.channel_feedback = msg;
                Task::none()
            }
            Message::SelectChannel(kind) => {
                self.selected_channel = kind;
                self.channel_feedback.clear();
                Task::none()
            }
            Message::ToggleChannelEnabled(val) => {
                match self.selected_channel {
                    ChannelKind::Desktop => self.channels.desktop.enabled = val,
                    ChannelKind::Email => self.channels.email.enabled = val,
                    ChannelKind::Telegram => self.channels.telegram.enabled = val,
                    ChannelKind::WhatsApp => self.channels.whatsapp.enabled = val,
                    ChannelKind::Sms => self.channels.sms.enabled = val,
                    ChannelKind::Webhook => self.channels.webhook.enabled = val,
                }
                Task::none()
            }
            Message::ToggleEmailTls(val) => {
                self.channels.email.use_tls = val;
                Task::none()
            }
            Message::ChannelFieldChanged(field, val) => {
                match (self.selected_channel, field.as_str()) {
                    (ChannelKind::Email, "host") => self.channels.email.host = val,
                    (ChannelKind::Email, "port") => self.email_port_input = val,
                    (ChannelKind::Email, "username") => self.channels.email.username = val,
                    (ChannelKind::Email, "password") => self.channels.email.password = val,
                    (ChannelKind::Email, "from_addr") => self.channels.email.from_addr = val,
                    (ChannelKind::Email, "to_addr") => self.channels.email.to_addr = val,
                    (ChannelKind::Telegram, "bot_token") => self.channels.telegram.bot_token = val,
                    (ChannelKind::Telegram, "chat_id") => self.channels.telegram.chat_id = val,
                    (ChannelKind::WhatsApp, "account_sid") => {
                        self.channels.whatsapp.account_sid = val
                    }
                    (ChannelKind::WhatsApp, "auth_token") => {
                        self.channels.whatsapp.auth_token = val
                    }
                    (ChannelKind::WhatsApp, "from_number") => {
                        self.channels.whatsapp.from_number = val
                    }
                    (ChannelKind::WhatsApp, "to_number") => self.channels.whatsapp.to_number = val,
                    (ChannelKind::Sms, "account_sid") => self.channels.sms.account_sid = val,
                    (ChannelKind::Sms, "auth_token") => self.channels.sms.auth_token = val,
                    (ChannelKind::Sms, "from_number") => self.channels.sms.from_number = val,
                    (ChannelKind::Sms, "to_number") => self.channels.sms.to_number = val,
                    (ChannelKind::Webhook, "url") => self.channels.webhook.url = val,
                    (ChannelKind::Webhook, "auth_header") => self.channels.webhook.auth_header = val,
                    _ => {}
                }
                Task::none()
            }
            Message::SaveChannel => {
                if self.selected_channel == ChannelKind::Email {
                    match self.email_port_input.trim().parse::<u16>() {
                        Ok(port) if port >= 1 => self.channels.email.port = port,
                        _ => {
                            self.channel_feedback =
                                "Port must be a whole number from 1 to 65535.".into();
                            return Task::none();
                        }
                    }
                }
                match save_channels(&channels_path(), &self.channels) {
                    Ok(()) => {
                        self.channel_feedback = "Channel settings saved to channels.json.".into();
                    }
                    Err(_) => {
                        self.channel_feedback = "Could not save channel settings.".into();
                    }
                }
                Task::none()
            }
            Message::AccountSignIn(provider) => {
                match launch_login_terminal(provider) {
                    Ok(()) => {
                        self.account_feedback = format!("Opened sign-in terminal for {}.", provider);
                    }
                    Err(e) => {
                        self.account_feedback = e;
                    }
                }
                Task::none()
            }
        }
    }

    fn is_dark(&self) -> bool {
        self.prefs.theme == "dark"
    }

    fn view(&self) -> Element<'_, Message> {
        let dark = self.is_dark();
        let bg = if dark {
            Color::from_rgb8(11, 17, 32)
        } else {
            Color::from_rgb8(248, 250, 252)
        };
        let muted = if dark {
            Color::from_rgb8(148, 163, 184)
        } else {
            Color::from_rgb8(100, 116, 139)
        };

        // Mini brand logo matching the 3-bar quota icon
        let logo_bars = row![
            mini_bar(6.0, Color::from_rgb8(16, 185, 129)),
            mini_bar(9.0, Color::from_rgb8(245, 158, 11)),
            mini_bar(12.0, Color::from_rgb8(244, 63, 94)),
        ]
        .spacing(2)
        .align_y(Alignment::End);

        let title_row = row![
            logo_bars,
            text("Agent Quotas")
                .size(16)
                .font(BOLD_FONT)
                .wrapping(text::Wrapping::None),
        ]
        .spacing(7)
        .align_y(Alignment::Center);

        let cards_label = if self.prefs.hidden_tiles.is_empty() {
            "Cards".to_string()
        } else {
            format!("Cards ({})", self.prefs.tile_order.len() - self.prefs.hidden_tiles.len())
        };

        let controls_row = row![
            compact_button(
                cards_label,
                self.show_cards_panel,
                Some(Message::ToggleCardsPanel),
                dark
            ),
            compact_button(
                if dark { "Light" } else { "Dark" },
                false,
                Some(Message::ToggleTheme),
                dark,
            ),
            compact_button(
                "Accounts",
                self.tab == Tab::Accounts,
                Some(Message::ToggleTab(Tab::Accounts)),
                dark,
            ),
            compact_button(
                "Alerts",
                self.tab == Tab::Alerts,
                Some(Message::ToggleTab(Tab::Alerts)),
                dark,
            ),
            Space::with_width(Length::Fill),
            compact_primary_button(
                if self.refreshing {
                    "Checking..."
                } else {
                    "Refresh"
                },
                (!self.refreshing).then_some(Message::RefreshRequested),
            ),
        ]
        .spacing(4)
        .align_y(Alignment::Center);

        let header = column![title_row, controls_row].spacing(5);

        let body: Element<'_, Message> = match self.tab {
            Tab::Dashboard => self.view_dashboard(dark, muted),
            Tab::Alerts => self.view_alerts_or_channels(dark, muted),
            Tab::Accounts => self.view_accounts(dark, muted),
        };

        let checked_str = if self.refreshing {
            "Refreshing...".into()
        } else {
            self.last_checked
                .map(|dt| format!("Checked {}", dt.format("%H:%M")))
                .unwrap_or_else(|| "Cached".into())
        };

        let footer = row![
            text(checked_str)
                .size(10)
                .color(muted)
                .wrapping(text::Wrapping::None),
            Space::with_width(Length::Fill),
            text("Every")
                .size(10)
                .color(muted)
                .wrapping(text::Wrapping::None),
            button(text("-").size(10).wrapping(text::Wrapping::None))
                .style(button::secondary)
                .padding([1, 6])
                .on_press(Message::AdjustRefresh(-1)),
            text(format!("{}", self.prefs.refresh_minutes))
                .size(11)
                .font(BOLD_FONT)
                .wrapping(text::Wrapping::None),
            button(text("+").size(10).wrapping(text::Wrapping::None))
                .style(button::secondary)
                .padding([1, 6])
                .on_press(Message::AdjustRefresh(1)),
            text("min")
                .size(10)
                .color(muted)
                .wrapping(text::Wrapping::None),
            Space::with_width(4),
            checkbox("Always on top", self.prefs.window.topmost)
                .size(13)
                .text_size(10)
                .on_toggle(Message::ToggleAlwaysOnTop),
        ]
        .spacing(4)
        .align_y(Alignment::Center);

        let root_col = column![header, body, footer].spacing(7).padding(10);

        container(root_col)
            .width(Length::Fill)
            .height(Length::Fill)
            .style(move |_| container::Style {
                background: Some(Background::Color(bg)),
                ..Default::default()
            })
            .into()
    }

    fn view_cards_panel(&self, dark: bool, muted: Color) -> Element<'_, Message> {
        let mut checks = column![text("Visible cards").size(13).font(BOLD_FONT)].spacing(6);
        for id in &self.prefs.tile_order {
            let visible = !self.prefs.hidden_tiles.contains(id);
            let id_owned = id.clone();
            checks = checks.push(
                checkbox(tile_display_name(id), visible)
                    .size(15)
                    .text_size(12)
                    .on_toggle(move |val| Message::ToggleTileVisible(id_owned.clone(), val)),
            );
        }
        let actions = row![
            compact_button("Show all", false, Some(Message::ShowAllTiles), dark),
            compact_button("Reset order", false, Some(Message::ResetTileOrder), dark),
            Space::with_width(Length::Fill),
            compact_button("Done", false, Some(Message::ToggleCardsPanel), dark),
        ]
        .spacing(6)
        .align_y(Alignment::Center);

        let panel_col = column![
            checks,
            text("Tip: use < > × on each card header to reorder or hide.")
                .size(11)
                .color(muted),
            actions,
        ]
        .spacing(8);

        self.card_shell(panel_col, dark)
    }

    fn view_dashboard(&self, dark: bool, muted: Color) -> Element<'_, Message> {
        let tiles = build_tiles(&self.prefs, &self.latest_readings, &self.last_success);
        let today = Local::now().date_naive();
        let cols = columns_for_width(self.window_width, tiles.len());

        let mut content = column![].spacing(7);

        if self.show_cards_panel {
            content = content.push(self.view_cards_panel(dark, muted));
        }

        if tiles.is_empty() {
            content = content.push(
                self.card_shell(
                    column![
                        text("All cards are hidden.").size(14).font(BOLD_FONT),
                        compact_primary_button("Show all cards", Some(Message::ShowAllTiles)),
                    ]
                    .spacing(8)
                    .align_x(Alignment::Center),
                    dark,
                ),
            );
        } else {
            let total = tiles.len();
            let mut iter = tiles.into_iter().enumerate();
            loop {
                let mut row_items: Vec<Element<'_, Message>> = Vec::with_capacity(cols);
                for _ in 0..cols {
                    if let Some((idx, tile)) = iter.next() {
                        row_items.push(self.view_tile(tile, idx, total, dark, muted, today));
                    } else {
                        break;
                    }
                }
                if row_items.is_empty() {
                    break;
                }
                while row_items.len() < cols {
                    row_items.push(Space::with_width(Length::Fill).into());
                }
                let mut grid_row = row![].spacing(7);
                for item in row_items {
                    grid_row = grid_row.push(item);
                }
                content = content.push(grid_row);
            }
        }

        scrollable(content)
            .width(Length::Fill)
            .height(Length::Fill)
            .into()
    }

    fn view_tile(
        &self,
        tile: TileView,
        index: usize,
        total: usize,
        dark: bool,
        muted: Color,
        today: NaiveDate,
    ) -> Element<'_, Message> {
        let card_bg = if dark {
            Color::from_rgb8(21, 30, 49)
        } else {
            Color::WHITE
        };
        let border_col = if dark {
            Color::from_rgb8(36, 48, 74)
        } else {
            Color::from_rgb8(226, 232, 240)
        };
        let track_col = if dark {
            Color::from_rgb8(30, 41, 59)
        } else {
            Color::from_rgb8(226, 232, 240)
        };

        let tile_accent = tile.accent;
        let badge_bg = if dark {
            Color::from_rgb8(30, 41, 59)
        } else {
            Color::from_rgb8(241, 245, 249)
        };
        let badge = container(
            text(tile.badge)
                .size(10)
                .font(BOLD_FONT)
                .color(tile_accent)
                .wrapping(text::Wrapping::None),
        )
        .width(Length::Fixed(18.0))
        .height(Length::Fixed(18.0))
        .align_x(Alignment::Center)
        .align_y(Alignment::Center)
        .style(move |_| container::Style {
            background: Some(Background::Color(badge_bg)),
            border: Border::default().rounded(4.0),
            ..Default::default()
        });

        let (status_text, status_color, status_bg) = if tile.stale {
            (
                "• Stale",
                Color::from_rgb8(245, 158, 11),
                if dark {
                    Color::from_rgb8(45, 34, 18)
                } else {
                    Color::from_rgb8(254, 243, 199)
                },
            )
        } else if tile.reading.is_some() {
            (
                "• Updated",
                Color::from_rgb8(16, 185, 129),
                if dark {
                    Color::from_rgb8(13, 47, 42)
                } else {
                    Color::from_rgb8(209, 250, 229)
                },
            )
        } else if tile.error_note.is_some() {
            (
                "• Offline",
                Color::from_rgb8(244, 63, 94),
                if dark {
                    Color::from_rgb8(54, 22, 32)
                } else {
                    Color::from_rgb8(255, 228, 230)
                },
            )
        } else {
            (
                "• Checking",
                muted,
                if dark {
                    Color::from_rgb8(30, 41, 59)
                } else {
                    Color::from_rgb8(241, 245, 249)
                },
            )
        };

        let status_pill = container(
            text(status_text)
                .size(10)
                .font(BOLD_FONT)
                .color(status_color)
                .wrapping(text::Wrapping::None),
        )
        .padding([1, 6])
        .style(move |_| container::Style {
            background: Some(Background::Color(status_bg)),
            border: Border::default().rounded(8.0),
            ..Default::default()
        });

        let mut header = row![
            badge,
            text(tile.title.clone())
                .size(13)
                .font(BOLD_FONT)
                .wrapping(text::Wrapping::None),
            Space::with_width(Length::Fill),
            status_pill,
        ]
        .spacing(5)
        .align_y(Alignment::Center);

        if index > 0 {
            header = header.push(
                button(text("<").size(10).wrapping(text::Wrapping::None))
                    .style(button::secondary)
                    .padding([1, 5])
                    .on_press(Message::MoveTileLeft(tile.id.to_string())),
            );
        }
        if index + 1 < total {
            header = header.push(
                button(text(">").size(10).wrapping(text::Wrapping::None))
                    .style(button::secondary)
                    .padding([1, 5])
                    .on_press(Message::MoveTileRight(tile.id.to_string())),
            );
        }
        header = header.push(
            button(text("×").size(10).wrapping(text::Wrapping::None))
                .style(button::secondary)
                .padding([1, 5])
                .on_press(Message::HideTile(tile.id.to_string())),
        );

        let accent_bar = container(Space::with_height(3))
            .width(Length::Fill)
            .style(move |_| container::Style {
                background: Some(Background::Color(tile_accent)),
                border: Border::default().rounded(2.0),
                ..Default::default()
            });

        let mut body = column![accent_bar, header].spacing(6);

        if let Some(note) = &tile.error_note {
            body = body.push(
                text(note.clone())
                    .size(11)
                    .color(Color::from_rgb8(245, 158, 11)),
            );
        }

        if tile.windows.is_empty() {
            let empty_msg = if tile.error_note.is_some() {
                "Waiting for a successful reading."
            } else if self.refreshing {
                "Reading local quota..."
            } else {
                "No quota windows reported."
            };
            body = body.push(text(empty_msg).size(12).color(muted));
        } else {
            for (lbl, w) in &tile.windows {
                let used = w.used_percent().clamp(0.0, 100.0);
                let bar_color = if used >= 95.0 {
                    Color::from_rgb8(244, 63, 94)
                } else if used >= 80.0 {
                    Color::from_rgb8(245, 158, 11)
                } else {
                    tile_accent
                };
                let reset_label = format_ui_reset(w, today);

                let metric_header = row![
                    text(lbl.clone())
                        .size(11)
                        .font(BOLD_FONT)
                        .wrapping(text::Wrapping::None),
                    Space::with_width(Length::Fill),
                    text(reset_label)
                        .size(10)
                        .color(muted)
                        .wrapping(text::Wrapping::None),
                ]
                .align_y(Alignment::Center);

                let bar = progress_bar(0.0..=100.0, used as f32)
                    .height(16.0)
                    .style(move |_| progress_bar::Style {
                        background: Background::Color(track_col),
                        bar: Background::Color(bar_color),
                        border: Border::default().rounded(8.0),
                    });

                let pct_str = format!("{}%", format_percent(used));
                let pct_u16 = (used.round() as u16).min(100);
                let pct_overlay: Element<'_, Message> = if pct_u16 >= 20 {
                    let pct_widget = container(
                        text(pct_str)
                            .size(10)
                            .font(BOLD_FONT)
                            .color(Color::WHITE)
                            .wrapping(text::Wrapping::None),
                    )
                    .width(Length::FillPortion(pct_u16))
                    .height(Length::Fixed(16.0))
                    .align_x(Alignment::End)
                    .align_y(Alignment::Center)
                    .padding([0, 6]);
                    let rem = 100 - pct_u16;
                    if rem > 0 {
                        row![pct_widget, Space::with_width(Length::FillPortion(rem))].into()
                    } else {
                        pct_widget.into()
                    }
                } else {
                    let pct_color = if dark {
                        Color::WHITE
                    } else {
                        Color::from_rgb8(15, 23, 42)
                    };
                    let lead = pct_u16.max(4);
                    let tail = (100 - lead).max(1);
                    row![
                        Space::with_width(Length::FillPortion(lead)),
                        container(
                            text(pct_str)
                                .size(10)
                                .font(BOLD_FONT)
                                .color(pct_color)
                                .wrapping(text::Wrapping::None),
                        )
                        .width(Length::FillPortion(tail))
                        .height(Length::Fixed(16.0))
                        .align_x(Alignment::Start)
                        .align_y(Alignment::Center)
                        .padding([0, 5]),
                    ]
                    .into()
                };

                let meter = stack![bar, pct_overlay];
                body = body.push(column![metric_header, meter].spacing(3));
            }
        }

        container(body)
            .width(Length::Fill)
            .padding([8, 10])
            .style(move |_| container::Style {
                background: Some(Background::Color(card_bg)),
                border: Border {
                    color: border_col,
                    width: 1.0,
                    radius: 12.0.into(),
                },
                ..Default::default()
            })
            .into()
    }

    fn view_alerts_or_channels(&self, dark: bool, muted: Color) -> Element<'_, Message> {
        let sub_bar = row![
            compact_button(
                "Thresholds",
                self.alerts_subtab == AlertsSubTab::Thresholds,
                Some(Message::SwitchAlertsSubTab(AlertsSubTab::Thresholds)),
                dark
            ),
            compact_button(
                "Channels",
                self.alerts_subtab == AlertsSubTab::Channels,
                Some(Message::SwitchAlertsSubTab(AlertsSubTab::Channels)),
                dark
            ),
            Space::with_width(Length::Fill),
            compact_button("← Back", false, Some(Message::ToggleTab(Tab::Alerts)), dark),
        ]
        .spacing(6)
        .align_y(Alignment::Center);

        let inner = match self.alerts_subtab {
            AlertsSubTab::Thresholds => self.view_alerts_form(muted),
            AlertsSubTab::Channels => self.view_channels_form(muted),
        };

        scrollable(self.card_shell(column![sub_bar, inner].spacing(12), dark))
            .width(Length::Fill)
            .height(Length::Fill)
            .into()
    }

    fn view_alerts_form(&self, muted: Color) -> Element<'_, Message> {
        let choices: Vec<String> = self.alert_choices.iter().map(|(c, _, _)| c.clone()).collect();
        let summary = enabled_channel_names(&self.channels).join(", ");
        let summary_text = if summary.is_empty() {
            "Delivery channels: none (enable one in Channels)".to_string()
        } else {
            format!("Delivery channels: {}", summary)
        };

        if choices.is_empty() {
            return column![
                text("Quota alerts").size(16).font(BOLD_FONT),
                text("Quota windows will be available after the first successful refresh.")
                    .size(12)
                    .color(muted),
            ]
            .spacing(8)
            .into();
        }

        column![
            text("Quota alerts").size(16).font(BOLD_FONT),
            text("Choose a quota window and set its notification threshold.")
                .size(12)
                .color(muted),
            pick_list(
                choices,
                self.selected_alert_label.clone(),
                Message::SelectAlertWindow
            )
            .width(Length::Fill),
            checkbox("Enable alert for this window", self.alert_enabled_input)
                .text_size(12)
                .on_toggle(Message::ToggleAlertEnabled),
            row![
                text("Notify at").size(12),
                text_input("80", &self.alert_threshold_input)
                    .width(64)
                    .on_input(Message::AlertThresholdChanged),
                text("% used (1–100)").size(12).color(muted),
            ]
            .spacing(8)
            .align_y(Alignment::Center),
            text(summary_text).size(11).color(muted),
            row![
                compact_primary_button("Save window", Some(Message::SaveAlertRule)),
                button(text("Test notification").size(12).wrapping(text::Wrapping::None))
                    .style(button::secondary)
                    .padding([5, 10])
                    .on_press(Message::TestNotifications),
            ]
            .spacing(8),
            text(&self.alert_feedback).size(11).color(muted),
        ]
        .spacing(9)
        .into()
    }

    fn view_channels_form(&self, muted: Color) -> Element<'_, Message> {
        let enabled = match self.selected_channel {
            ChannelKind::Desktop => self.channels.desktop.enabled,
            ChannelKind::Email => self.channels.email.enabled,
            ChannelKind::Telegram => self.channels.telegram.enabled,
            ChannelKind::WhatsApp => self.channels.whatsapp.enabled,
            ChannelKind::Sms => self.channels.sms.enabled,
            ChannelKind::Webhook => self.channels.webhook.enabled,
        };

        let mut fields = column![
            text("Notification channels").size(16).font(BOLD_FONT),
            text("Configure where alerts are sent (stored locally in channels.json).")
                .size(12)
                .color(muted),
            pick_list(
                &ChannelKind::ALL[..],
                Some(self.selected_channel),
                Message::SelectChannel
            )
            .width(Length::Fill),
            checkbox("Enable this channel", enabled)
                .text_size(12)
                .on_toggle(Message::ToggleChannelEnabled),
        ]
        .spacing(8);

        match self.selected_channel {
            ChannelKind::Desktop => {
                fields = fields.push(
                    text("Uses native OS notifications (Windows / macOS / Linux).")
                        .size(11)
                        .color(muted),
                );
            }
            ChannelKind::Email => {
                fields = fields
                    .push(channel_input("SMTP host", &self.channels.email.host, "host", false))
                    .push(channel_input("SMTP port", &self.email_port_input, "port", false))
                    .push(channel_input("Username", &self.channels.email.username, "username", false))
                    .push(channel_input("Password", &self.channels.email.password, "password", true))
                    .push(channel_input("From email", &self.channels.email.from_addr, "from_addr", false))
                    .push(channel_input("To email", &self.channels.email.to_addr, "to_addr", false))
                    .push(
                        checkbox("Use STARTTLS", self.channels.email.use_tls)
                            .text_size(12)
                            .on_toggle(Message::ToggleEmailTls),
                    );
            }
            ChannelKind::Telegram => {
                fields = fields
                    .push(channel_input("Bot token", &self.channels.telegram.bot_token, "bot_token", true))
                    .push(channel_input("Chat ID", &self.channels.telegram.chat_id, "chat_id", false));
            }
            ChannelKind::WhatsApp => {
                fields = fields
                    .push(channel_input("Account SID", &self.channels.whatsapp.account_sid, "account_sid", false))
                    .push(channel_input("Auth token", &self.channels.whatsapp.auth_token, "auth_token", true))
                    .push(channel_input("From (+1415...)", &self.channels.whatsapp.from_number, "from_number", false))
                    .push(channel_input("To (+...)", &self.channels.whatsapp.to_number, "to_number", false));
            }
            ChannelKind::Sms => {
                fields = fields
                    .push(channel_input("Account SID", &self.channels.sms.account_sid, "account_sid", false))
                    .push(channel_input("Auth token", &self.channels.sms.auth_token, "auth_token", true))
                    .push(channel_input("From (+...)", &self.channels.sms.from_number, "from_number", false))
                    .push(channel_input("To (+...)", &self.channels.sms.to_number, "to_number", false));
            }
            ChannelKind::Webhook => {
                fields = fields
                    .push(channel_input("Webhook URL", &self.channels.webhook.url, "url", false))
                    .push(channel_input("Auth header", &self.channels.webhook.auth_header, "auth_header", true));
            }
        }

        fields
            .push(
                row![
                    compact_primary_button("Save channel", Some(Message::SaveChannel)),
                    button(text("Test channel").size(12).wrapping(text::Wrapping::None))
                        .style(button::secondary)
                        .padding([5, 10])
                        .on_press(Message::TestNotifications),
                ]
                .spacing(8),
            )
            .push(text(&self.channel_feedback).size(11).color(muted))
            .into()
    }

    fn view_accounts(&self, dark: bool, muted: Color) -> Element<'_, Message> {
        let rows = column![
            row![
                text("Connected CLI accounts").size(16).font(BOLD_FONT),
                Space::with_width(Length::Fill),
                compact_button("← Back", false, Some(Message::ToggleTab(Tab::Accounts)), dark),
            ]
            .align_y(Alignment::Center),
            text("Sign in using the official CLI tool in an interactive terminal.")
                .size(12)
                .color(muted),
            account_row("Codex", "Runs `codex login`", muted),
            account_row("Claude Code", "Runs `claude` (/login)", muted),
            account_row("Google Antigravity", "Runs `agy login`", muted),
            text(&self.account_feedback).size(11).color(muted),
        ]
        .spacing(10);

        scrollable(self.card_shell(rows, dark))
            .width(Length::Fill)
            .height(Length::Fill)
            .into()
    }

    fn card_shell<'a>(
        &self,
        inner: impl Into<Element<'a, Message>>,
        dark: bool,
    ) -> Element<'a, Message> {
        let card_bg = if dark {
            Color::from_rgb8(21, 30, 49)
        } else {
            Color::WHITE
        };
        let border_col = if dark {
            Color::from_rgb8(36, 48, 74)
        } else {
            Color::from_rgb8(226, 232, 240)
        };
        container(inner)
            .width(Length::Fill)
            .height(Length::Shrink)
            .padding(14)
            .style(move |_| container::Style {
                background: Some(Background::Color(card_bg)),
                border: Border {
                    color: border_col,
                    width: 1.0,
                    radius: 12.0.into(),
                },
                ..Default::default()
            })
            .into()
    }
}

fn mini_bar<'a>(height: f32, color: Color) -> Element<'a, Message> {
    container(Space::with_height(height))
        .width(Length::Fixed(4.0))
        .style(move |_| container::Style {
            background: Some(Background::Color(color)),
            border: Border::default().rounded(2.0),
            ..Default::default()
        })
        .into()
}

fn compact_button<'a>(
    label: impl Into<String>,
    active: bool,
    on_press: Option<Message>,
    _dark: bool,
) -> Element<'a, Message> {
    let lbl: String = label.into();
    let btn = button(
        text(lbl)
            .size(11)
            .font(BOLD_FONT)
            .wrapping(text::Wrapping::None),
    )
    .padding([3, 7]);
    let btn = if active {
        btn.style(button::primary)
    } else {
        btn.style(button::secondary)
    };
    btn.on_press_maybe(on_press).into()
}

fn compact_primary_button<'a>(
    label: impl Into<String>,
    on_press: Option<Message>,
) -> Element<'a, Message> {
    let lbl: String = label.into();
    button(
        text(lbl)
            .size(11)
            .font(BOLD_FONT)
            .wrapping(text::Wrapping::None),
    )
    .padding([3, 8])
    .style(button::primary)
    .on_press_maybe(on_press)
    .into()
}

fn channel_input<'a>(
    label: &'a str,
    value: &'a str,
    field: &'static str,
    secret: bool,
) -> Element<'a, Message> {
    let mut input = text_input(label, value)
        .on_input(move |v| Message::ChannelFieldChanged(field.to_string(), v))
        .width(Length::Fill);
    if secret {
        input = input.secure(true);
    }
    row![
        text(label)
            .size(12)
            .width(115)
            .wrapping(text::Wrapping::None),
        input
    ]
    .spacing(8)
    .align_y(Alignment::Center)
    .into()
}

fn account_row<'a>(provider: &'static str, hint: &'a str, muted: Color) -> Element<'a, Message> {
    row![
        column![
            text(provider).size(13).font(BOLD_FONT),
            text(hint).size(11).color(muted)
        ]
        .spacing(2),
        Space::with_width(Length::Fill),
        compact_primary_button("Sign in", Some(Message::AccountSignIn(provider))),
    ]
    .align_y(Alignment::Center)
    .into()
}

#[cfg(windows)]
fn virtual_screen_bounds() -> Option<(i32, i32, i32, i32)> {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
        SM_YVIRTUALSCREEN,
    };
    unsafe {
        let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
        let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
        let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
        let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
        if vw <= 0 || vh <= 0 {
            None
        } else {
            Some((vx, vy, vw, vh))
        }
    }
}

#[cfg(not(windows))]
fn virtual_screen_bounds() -> Option<(i32, i32, i32, i32)> {
    None
}

pub fn validate_window_position(
    x: i32,
    y: i32,
    width: i32,
    height: i32,
    bounds: Option<(i32, i32, i32, i32)>,
) -> Option<(i32, i32)> {
    if x <= -10_000 || y <= -10_000 || x >= 20_000 || y >= 20_000 {
        return None;
    }
    if let Some((vx, vy, vw, vh)) = bounds {
        if vw > 0
            && vh > 0
            && (x + width < vx + 60 || x > vx + vw - 60 || y + height < vy + 40 || y > vy + vh - 40)
        {
            return None;
        }
    }
    Some((x, y))
}

pub fn run_gui(allow_multiple: bool) -> ExitCode {
    let _gui_guard = if allow_multiple {
        None
    } else {
        match crate::instance::InstanceGuard::acquire_gui() {
            Some(g) => Some(g),
            None => {
                crate::instance::focus_existing_gui_window();
                return ExitCode::SUCCESS;
            }
        }
    };

    let prefs = load_preferences(&preferences_path());
    let cached = load_cached_readings(&readings_cache_path());
    let width = prefs.window.width.unwrap_or(330).max(310) as f32;
    let initial_tiles = build_tiles(&prefs, &cached, &cached);
    let initial_cols = columns_for_width(width, initial_tiles.len());
    let height = desired_dashboard_height(&initial_tiles, initial_cols, false);
    let position = match (prefs.window.x, prefs.window.y) {
        (Some(x), Some(y)) => {
            match validate_window_position(
                x,
                y,
                width.round() as i32,
                height.round() as i32,
                virtual_screen_bounds(),
            ) {
                Some((vx, vy)) => window::Position::Specific(Point::new(vx as f32, vy as f32)),
                None => window::Position::Centered,
            }
        }
        _ => window::Position::Centered,
    };
    let level = if prefs.window.topmost {
        window::Level::AlwaysOnTop
    } else {
        window::Level::Normal
    };
    let (rgba, w, h) = build_tray_icon_rgba();
    let icon = window::icon::from_rgba(rgba, w, h).ok();

    let win_settings = window::Settings {
        size: Size::new(width, height),
        min_size: Some(Size::new(310.0, 220.0)),
        position,
        level,
        icon,
        ..Default::default()
    };

    match iced::application("Agent Quotas", App::update, App::view)
        .theme(App::theme)
        .subscription(App::subscription)
        .window(win_settings)
        .run_with(App::new)
    {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("GUI error: {}", err);
            ExitCode::from(1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Basis;

    #[test]
    fn desired_dashboard_height_scales_snugly_by_rows_and_columns() {
        let now = Local::now().fixed_offset();
        let mut prefs = Preferences::default();
        prefs.hidden_tiles = Vec::new();
        let mut latest = BTreeMap::new();
        latest.insert(
            "Codex".into(),
            Reading::ok(
                "Codex",
                now,
                vec![
                    Window::new("5-hour", 20.0, Basis::Used, None, None, None),
                    Window::new("7-day", 10.0, Basis::Used, None, None, None),
                ],
            ),
        );
        latest.insert(
            "Claude Code".into(),
            Reading::ok(
                "Claude Code",
                now,
                vec![
                    Window::new("Current session", 15.0, Basis::Used, None, None, None),
                    Window::new("Current week", 40.0, Basis::Used, None, None, None),
                ],
            ),
        );

        let all_tiles = build_tiles(&prefs, &latest, &BTreeMap::new());
        let h_1col = desired_dashboard_height(&all_tiles, 1, false);
        let h_2col = desired_dashboard_height(&all_tiles, 2, false);
        assert!(h_1col > h_2col);

        let h_panel = desired_dashboard_height(&all_tiles, 2, true);
        assert!(h_panel > h_2col);

        prefs.hidden_tiles = vec!["agy_gemini".into(), "agy_third_party".into()];
        let two_tiles = build_tiles(&prefs, &latest, &BTreeMap::new());
        let h_two_1col = desired_dashboard_height(&two_tiles, 1, false);
        assert!(h_two_1col < h_1col);
    }

    #[test]
    fn columns_for_width_reflows_narrow_and_wide_windows() {
        assert_eq!(columns_for_width(330.0, 4), 1);
        assert_eq!(columns_for_width(600.0, 4), 1);
        assert_eq!(columns_for_width(660.0, 4), 2);
        assert_eq!(columns_for_width(980.0, 4), 3);
        assert_eq!(columns_for_width(980.0, 2), 2);
        assert_eq!(columns_for_width(980.0, 0), 1);
    }

    #[test]
    fn format_ui_reset_handles_today_tomorrow_and_future_dates() {
        let now = Local::now().fixed_offset();
        let today = now.date_naive();
        let w_today = Window::new("5-hour", 10.0, Basis::Used, None, Some(now), None);
        assert!(format_ui_reset(&w_today, today).starts_with("Today, "));

        let yesterday = today.pred_opt().unwrap();
        assert!(format_ui_reset(&w_today, yesterday).starts_with("Tomorrow, "));

        let earlier = today - chrono::TimeDelta::days(3);
        let formatted = format_ui_reset(&w_today, earlier);
        assert!(!formatted.starts_with("Today") && !formatted.starts_with("Tomorrow"));
        assert!(formatted.contains(','));
    }

    #[test]
    fn build_tiles_respects_order_hidden_and_antigravity_split() {
        let now = Local::now().fixed_offset();
        let mut prefs = Preferences::default();
        prefs.tile_order = vec![
            "agy_third_party".into(),
            "codex".into(),
            "claude".into(),
            "agy_gemini".into(),
        ];
        prefs.hidden_tiles = vec!["claude".into()];

        let mut latest = BTreeMap::new();
        latest.insert(
            "Google Antigravity".into(),
            Reading::ok(
                "Google Antigravity",
                now,
                vec![
                    Window::new("Gemini Models / 5-hour", 90.0, Basis::Remaining, None, None, None),
                    Window::new(
                        "Third-party models (Claude / GPT) / Weekly",
                        80.0,
                        Basis::Remaining,
                        None,
                        None,
                        None,
                    ),
                ],
            ),
        );

        let tiles = build_tiles(&prefs, &latest, &BTreeMap::new());
        let ids: Vec<&str> = tiles.iter().map(|t| t.id).collect();
        assert_eq!(ids, vec!["agy_third_party", "codex", "agy_gemini"]);
        assert_eq!(tiles[0].windows.len(), 1);
        assert_eq!(tiles[0].windows[0].0, "Weekly");
        assert_eq!(tiles[2].windows[0].0, "5-hour");
    }

    #[test]
    fn validate_window_position_accepts_visible_and_rejects_minimized_or_offscreen() {
        let bounds = Some((-1920, 0, 3840, 1080));
        assert_eq!(
            validate_window_position(120, 80, 330, 480, bounds),
            Some((120, 80))
        );
        assert_eq!(
            validate_window_position(-547, 152, 330, 480, bounds),
            Some((-547, 152))
        );
        assert_eq!(
            validate_window_position(-21333, -21333, 310, 478, bounds),
            None
        );
        assert_eq!(
            validate_window_position(-32000, -32000, 310, 478, None),
            None
        );
        assert_eq!(
            validate_window_position(5000, 200, 310, 478, bounds),
            None
        );
    }

    #[test]
    fn needs_window_resize_skips_unchanged_dimensions() {
        assert!(!needs_window_resize(310.0, 478.0, 310.0, 478.0));
        assert!(!needs_window_resize(310.5, 478.9, 310.0, 478.0));
        assert!(needs_window_resize(310.0, 478.0, 310.0, 480.0));
        assert!(needs_window_resize(310.0, 478.0, 312.5, 478.0));
    }
}
