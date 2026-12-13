use crate::alerts::evaluate_alerts;
use crate::icon::build_tray_icon_rgba;
use crate::instance::InstanceGuard;
use crate::model::{format_percent, quota_groups, window_sort_key, Reading};
use crate::notify::dispatch_notification;
use crate::providers;
use crate::storage::{
    alerts_path, channels_path, config_dir, load_cached_readings, load_channels,
    load_preferences, load_rules, preferences_path, readings_cache_path, save_cached_readings,
    save_rules,
};
use chrono::Local;
use std::collections::BTreeMap;
use std::path::Path;
use std::process::{Child, Command, ExitCode};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::time::Duration;
use tray_icon::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tray_icon::{Icon, MouseButton, TrayIconBuilder, TrayIconEvent};

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn short_source_name(source: &str) -> &str {
    match source {
        "Codex" => "Codex",
        "Claude Code" => "Claude",
        "Google Antigravity" => "AGY",
        other => other,
    }
}

fn short_agy_group(group: &str) -> &str {
    match group {
        "Gemini Models" => "AGY Gemini",
        "Third-party models (Claude / GPT)" => "AGY Claude/GPT",
        other => other,
    }
}

fn short_window_tag(label: &str) -> &str {
    let lower = label.to_ascii_lowercase();
    if lower.contains("5-hour") || lower.contains("session") {
        "5h"
    } else if lower.contains("7-day") {
        "7d"
    } else if lower.contains("week") {
        "Wk"
    } else {
        label
    }
}

pub fn format_tray_tooltip(readings: &[Reading]) -> String {
    let mut lines: Vec<String> = Vec::new();
    for reading in readings {
        if reading.error.is_some() || reading.windows.is_empty() {
            continue;
        }
        if reading.source == "Google Antigravity" {
            for (group, mut entries) in quota_groups(reading) {
                entries.sort_by_key(|(_, w)| window_sort_key(w));
                let parts: Vec<String> = entries
                    .into_iter()
                    .take(2)
                    .map(|(lbl, w)| {
                        format!("{} {}%", short_window_tag(&lbl), format_percent(w.used_percent()))
                    })
                    .collect();
                if !parts.is_empty() {
                    lines.push(format!("{}: {}", short_agy_group(&group), parts.join(" | ")));
                }
            }
        } else {
            let mut windows: Vec<_> = reading.windows.iter().collect();
            windows.sort_by_key(|w| window_sort_key(w));
            let parts: Vec<String> = windows
                .into_iter()
                .take(2)
                .map(|w| {
                    format!(
                        "{} {}%",
                        short_window_tag(&w.label),
                        format_percent(w.used_percent())
                    )
                })
                .collect();
            if !parts.is_empty() {
                lines.push(format!(
                    "{}: {}",
                    short_source_name(&reading.source),
                    parts.join(" | ")
                ));
            }
        }
    }

    if lines.is_empty() {
        return "Agent Quotas\nWaiting for quota data...".into();
    }

    let mut result = "Agent Quotas".to_string();
    for line in lines {
        if result.len() + 1 + line.len() <= 127 {
            result.push('\n');
            result.push_str(&line);
        }
    }
    result
}

fn open_folder(dir: &Path) {
    let _ = std::fs::create_dir_all(dir);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = Command::new("explorer.exe")
            .arg(dir)
            .creation_flags(CREATE_NO_WINDOW)
            .spawn();
    }
    #[cfg(target_os = "macos")]
    {
        let _ = Command::new("open").arg(dir).spawn();
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        let _ = Command::new("xdg-open").arg(dir).spawn();
    }
}

enum WorkerCmd {
    RefreshNow,
    Quit,
}

struct TrayUpdate {
    tooltip: String,
    status_label: String,
}

fn readings_list_from_cache(cache: &BTreeMap<String, Reading>) -> Vec<Reading> {
    let order = ["Codex", "Claude Code", "Google Antigravity"];
    let mut out = Vec::new();
    for name in order {
        if let Some(r) = cache.get(name) {
            out.push(r.clone());
        }
    }
    out
}

fn pump_native_events() {
    #[cfg(windows)]
    unsafe {
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            DispatchMessageW, PeekMessageW, TranslateMessage, MSG, PM_REMOVE,
        };
        let mut msg: MSG = std::mem::zeroed();
        while PeekMessageW(&mut msg, std::ptr::null_mut(), 0, 0, PM_REMOVE) != 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

fn spawn_gui_if_needed(gui_child: &mut Option<Child>, allow_multiple: bool) {
    if let Some(child) = gui_child.as_mut() {
        match child.try_wait() {
            Ok(None) => {
                crate::instance::focus_existing_gui_window();
                return;
            }
            Ok(Some(_)) | Err(_) => *gui_child = None,
        }
    }
    let Ok(exe) = std::env::current_exe() else {
        return;
    };
    let mut cmd = Command::new(exe);
    cmd.arg("--gui");
    if allow_multiple {
        cmd.arg("--allow-multiple");
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    if let Ok(child) = cmd.spawn() {
        *gui_child = Some(child);
    }
}

pub fn run_tray_daemon(allow_multiple: bool, open_gui_on_start: bool) -> ExitCode {
    let _guard = if allow_multiple {
        None
    } else {
        match InstanceGuard::acquire() {
            Some(g) => Some(g),
            None => {
                crate::instance::focus_existing_gui_window();
                eprintln!("Agent Quotas is already running.");
                return ExitCode::SUCCESS;
            }
        }
    };

    let prefs = load_preferences(&preferences_path());
    let cache_path = readings_cache_path();
    let mut last_success = load_cached_readings(&cache_path);
    let initial_readings = readings_list_from_cache(&last_success);

    let (rgba, w, h) = build_tray_icon_rgba();
    let icon = match Icon::from_rgba(rgba, w, h) {
        Ok(ic) => ic,
        Err(err) => {
            eprintln!("Failed to build tray icon: {}", err);
            return ExitCode::from(1);
        }
    };

    let initial_status = if initial_readings.is_empty() {
        "Status: refreshing...".to_string()
    } else {
        format!("Status: cached ({} sources)", initial_readings.len())
    };
    let status_item = MenuItem::new(&initial_status, false, None);
    let open_dashboard_item = MenuItem::new("Open Dashboard", true, None);
    let refresh_item = MenuItem::new("Refresh now", true, None);
    let test_notify_item = MenuItem::new("Test notification", true, None);
    let open_config_item = MenuItem::new("Open config folder", true, None);
    let quit_item = MenuItem::new("Quit", true, None);

    let menu = Menu::new();
    let _ = menu.append_items(&[
        &open_dashboard_item,
        &status_item,
        &PredefinedMenuItem::separator(),
        &refresh_item,
        &test_notify_item,
        &open_config_item,
        &PredefinedMenuItem::separator(),
        &quit_item,
    ]);

    let initial_tooltip = format_tray_tooltip(&initial_readings);
    let tray = match TrayIconBuilder::new()
        .with_menu(Box::new(menu))
        .with_tooltip(&initial_tooltip)
        .with_icon(icon)
        .build()
    {
        Ok(t) => t,
        Err(err) => {
            eprintln!("Failed to create tray icon: {}", err);
            return ExitCode::from(1);
        }
    };

    let (cmd_tx, cmd_rx) = mpsc::channel::<WorkerCmd>();
    let (ui_tx, ui_rx) = mpsc::channel::<TrayUpdate>();
    let refresh_minutes = prefs.refresh_minutes;

    let worker = std::thread::spawn(move || {
        let mut rules = load_rules(&alerts_path()).unwrap_or_default();
        let interval = Duration::from_secs(u64::from(refresh_minutes) * 60);

        loop {
            let readings = providers::snapshot();
            let mut updated_cache = false;
            for reading in &readings {
                if reading.error.is_none() && !reading.windows.is_empty() {
                    last_success.insert(reading.source.clone(), reading.clone());
                    updated_cache = true;
                }
            }
            if updated_cache {
                let _ = save_cached_readings(&cache_path, &last_success);
            }

            let channels = load_channels(&channels_path()).unwrap_or_default();
            let now = Local::now().fixed_offset();
            let mut alerts_changed = false;
            let _ = evaluate_alerts(
                &readings,
                &mut rules,
                refresh_minutes,
                now,
                &mut |source, msg| {
                    alerts_changed = true;
                    dispatch_notification(&channels, source, msg)
                },
            );
            if alerts_changed || !rules.is_empty() {
                let _ = save_rules(&alerts_path(), &rules);
            }

            let merged = readings_list_from_cache(&last_success);
            let ok_count = readings.iter().filter(|r| r.error.is_none()).count();
            let status_label = format!(
                "Updated {} ({}/{} ok)",
                now.format("%H:%M"),
                ok_count,
                readings.len()
            );
            let tooltip = format_tray_tooltip(&merged);
            let _ = ui_tx.send(TrayUpdate {
                tooltip,
                status_label,
            });

            match cmd_rx.recv_timeout(interval) {
                Ok(WorkerCmd::RefreshNow) => continue,
                Ok(WorkerCmd::Quit) | Err(RecvTimeoutError::Disconnected) => break,
                Err(RecvTimeoutError::Timeout) => continue,
            }
        }
    });

    let menu_rx = MenuEvent::receiver();
    let tray_rx = TrayIconEvent::receiver();
    let mut gui_child: Option<Child> = None;
    if open_gui_on_start {
        spawn_gui_if_needed(&mut gui_child, allow_multiple);
    }

    loop {
        pump_native_events();

        while let Ok(update) = ui_rx.try_recv() {
            let _ = tray.set_tooltip(Some(&update.tooltip));
            status_item.set_text(update.status_label);
        }

        while let Ok(tray_event) = tray_rx.try_recv() {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                ..
            } = tray_event
            {
                spawn_gui_if_needed(&mut gui_child, allow_multiple);
            }
        }

        if let Ok(event) = menu_rx.try_recv() {
            if event.id == quit_item.id() {
                let _ = cmd_tx.send(WorkerCmd::Quit);
                break;
            } else if event.id == open_dashboard_item.id() {
                spawn_gui_if_needed(&mut gui_child, allow_multiple);
            } else if event.id == refresh_item.id() {
                status_item.set_text("Status: refreshing...");
                let _ = cmd_tx.send(WorkerCmd::RefreshNow);
            } else if event.id == test_notify_item.id() {
                std::thread::spawn(|| {
                    let channels = load_channels(&channels_path()).unwrap_or_default();
                    let _ = dispatch_notification(
                        &channels,
                        "Agent Quotas",
                        "Test notification across enabled channels.",
                    );
                });
            } else if event.id == open_config_item.id() {
                open_folder(&config_dir());
            }
        }

        std::thread::sleep(Duration::from_millis(40));
    }

    if let Some(mut child) = gui_child.take() {
        let _ = child.kill();
        let _ = child.wait();
    }
    drop(tray);
    let _ = worker.join();
    ExitCode::SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Basis, Window};

    #[test]
    fn format_tray_tooltip_stays_under_127_chars_and_splits_antigravity_groups() {
        let now = Local::now().fixed_offset();
        let readings = vec![
            Reading::ok(
                "Codex",
                now,
                vec![
                    Window::new("5-hour", 49.0, Basis::Used, None, None, Some("primary".into())),
                    Window::new("7-day", 8.0, Basis::Used, None, None, Some("secondary".into())),
                ],
            ),
            Reading::ok(
                "Claude Code",
                now,
                vec![
                    Window::new("Current session", 20.0, Basis::Used, None, None, None),
                    Window::new("Current week (all models)", 87.0, Basis::Used, None, None, None),
                ],
            ),
            Reading::ok(
                "Google Antigravity",
                now,
                vec![
                    Window::new("Gemini Models / 5-hour", 92.0, Basis::Remaining, None, None, None),
                    Window::new("Gemini Models / Weekly", 14.0, Basis::Remaining, None, None, None),
                    Window::new(
                        "Third-party models (Claude / GPT) / 5-hour",
                        100.0,
                        Basis::Remaining,
                        None,
                        None,
                        None,
                    ),
                    Window::new(
                        "Third-party models (Claude / GPT) / Weekly",
                        90.0,
                        Basis::Remaining,
                        None,
                        None,
                        None,
                    ),
                ],
            ),
        ];

        let tip = format_tray_tooltip(&readings);
        assert!(tip.len() <= 127, "tooltip too long: {} chars\n{}", tip.len(), tip);
        assert!(tip.contains("Codex: 5h 49% | 7d 8%"));
        assert!(tip.contains("Claude: 5h 20% | Wk 87%"));
        assert!(tip.contains("AGY Gemini: 5h 8% | Wk 86%"));
        assert!(tip.contains("AGY Claude/GPT: 5h 0% | Wk 10%"));
    }
}
