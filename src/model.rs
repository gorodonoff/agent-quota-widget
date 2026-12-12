use chrono::{DateTime, FixedOffset};
use regex::Regex;
use std::collections::BTreeMap;
use std::sync::OnceLock;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Basis {
    Used,
    Remaining,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Window {
    pub label: String,
    pub percent: f64,
    pub basis: Basis,
    pub reset: Option<String>,
    pub reset_at: Option<DateTime<FixedOffset>>,
    pub key: Option<String>,
}

impl Window {
    pub fn new(
        label: impl Into<String>,
        percent: f64,
        basis: Basis,
        reset: Option<String>,
        reset_at: Option<DateTime<FixedOffset>>,
        key: Option<String>,
    ) -> Self {
        Self {
            label: label.into(),
            percent,
            basis,
            reset,
            reset_at,
            key,
        }
    }

    pub fn used_percent(&self) -> f64 {
        match self.basis {
            Basis::Used => self.percent,
            Basis::Remaining => {
                // Avoid binary float noise like 100.0 - 98.3 = 1.7000000000000028.
                ((100.0 - self.percent) * 1_000_000.0).round() / 1_000_000.0
            }
        }
    }

    #[allow(dead_code)]
    pub fn alert_key(&self) -> &str {
        self.key.as_deref().unwrap_or(&self.label)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Reading {
    pub source: String,
    pub checked_at: DateTime<FixedOffset>,
    pub windows: Vec<Window>,
    pub error: Option<String>,
}

impl Reading {
    pub fn ok(
        source: impl Into<String>,
        checked_at: DateTime<FixedOffset>,
        windows: Vec<Window>,
    ) -> Self {
        Self {
            source: source.into(),
            checked_at,
            windows,
            error: None,
        }
    }

    pub fn err(
        source: impl Into<String>,
        checked_at: DateTime<FixedOffset>,
        error: impl Into<String>,
    ) -> Self {
        Self {
            source: source.into(),
            checked_at,
            windows: Vec::new(),
            error: Some(error.into()),
        }
    }
}

pub fn format_time(date: &DateTime<FixedOffset>) -> String {
    date.format("%Y-%m-%d %H:%M%:z").to_string()
}

pub fn format_percent(value: f64) -> String {
    let rounded = (value * 1_000_000.0).round() / 1_000_000.0;
    if (rounded - rounded.round()).abs() < 1e-9 {
        format!("{}", rounded.round() as i64)
    } else {
        let s = format!("{:.6}", rounded);
        s.trim_end_matches('0').trim_end_matches('.').to_string()
    }
}

pub fn window_sort_key(window: &Window) -> (u8, i32, String) {
    static MIN_RE: OnceLock<Regex> = OnceLock::new();
    static HOUR_RE: OnceLock<Regex> = OnceLock::new();
    static DAY_RE: OnceLock<Regex> = OnceLock::new();

    let min_re = MIN_RE.get_or_init(|| Regex::new(r"^(\d+)\s*min$").unwrap());
    let hour_re = HOUR_RE.get_or_init(|| Regex::new(r"^(\d+)-hour$").unwrap());
    let day_re = DAY_RE.get_or_init(|| Regex::new(r"^(\d+)-day$").unwrap());

    let short = window
        .label
        .rsplit_once(" / ")
        .map(|(_, right)| right)
        .unwrap_or(&window.label);
    let name = short.trim().to_lowercase();

    if let Some(caps) = min_re.captures(&name) {
        if let Ok(n) = caps[1].parse::<i32>() {
            return (0, n, name);
        }
    }
    if let Some(caps) = hour_re.captures(&name) {
        if let Ok(n) = caps[1].parse::<i32>() {
            return (1, n, name);
        }
    }
    if name == "current session" {
        return (1, 5, name);
    }
    if let Some(caps) = day_re.captures(&name) {
        if let Ok(n) = caps[1].parse::<i32>() {
            return (2, n, name);
        }
    }
    if name == "weekly" {
        return (2, 7, name);
    }
    if name.starts_with("current week") {
        let rank = if name.contains("all models") { 7 } else { 8 };
        return (2, rank, name);
    }
    (3, 0, name)
}

pub fn quota_groups(reading: &Reading) -> Vec<(String, Vec<(String, &Window)>)> {
    let mut order: Vec<String> = Vec::new();
    let mut map: BTreeMap<String, Vec<(String, &Window)>> = BTreeMap::new();

    for window in &reading.windows {
        let (group, label) = if reading.source == "Google Antigravity" {
            if let Some((g, l)) = window.label.rsplit_once(" / ") {
                (g.to_string(), l.to_string())
            } else {
                (String::new(), window.label.clone())
            }
        } else {
            (String::new(), window.label.clone())
        };
        if !map.contains_key(&group) {
            order.push(group.clone());
        }
        map.entry(group).or_default().push((label, window));
    }

    let mut groups = Vec::with_capacity(order.len());
    for group in order {
        if let Some(mut entries) = map.remove(&group) {
            entries.sort_by(|a, b| window_sort_key(a.1).cmp(&window_sort_key(b.1)));
            groups.push((group, entries));
        }
    }
    groups
}

pub fn reading_lines(reading: &Reading, cached: Option<&Reading>) -> Vec<String> {
    let mut lines = vec![reading.source.clone()];
    let active = if let Some(err) = &reading.error {
        lines.push(format!("  {} | {}", format_time(&reading.checked_at), err));
        match cached {
            Some(c) => {
                lines.push(format!(
                    "  Stale | last successful reading {}",
                    format_time(&c.checked_at)
                ));
                c
            }
            None => return lines,
        }
    } else {
        lines.push(format!("  Updated {}", format_time(&reading.checked_at)));
        reading
    };

    for (group, windows) in quota_groups(active) {
        let indent = if group.is_empty() {
            "  "
        } else {
            lines.push(format!("  {}", group));
            "    "
        };
        for (label, window) in windows {
            let reset = window.reset.as_deref().unwrap_or("unknown");
            lines.push(format!(
                "{}{}   {}% used   |   reset {}",
                indent,
                label,
                format_percent(window.used_percent()),
                reset
            ));
        }
    }
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alert_key_prefers_explicit_key_over_label() {
        let with_key = Window::new("5-hour", 10.0, Basis::Used, None, None, Some("primary".into()));
        let without_key = Window::new("Current session", 10.0, Basis::Used, None, None, None);
        assert_eq!(with_key.alert_key(), "primary");
        assert_eq!(without_key.alert_key(), "Current session");
    }

    #[test]
    fn remaining_basis_converts_cleanly_to_used_percent() {
        let w = Window::new("Weekly", 98.3, Basis::Remaining, None, None, None);
        assert_eq!(w.used_percent(), 1.7);
        assert_eq!(format_percent(w.used_percent()), "1.7");
    }

    #[test]
    fn failed_refresh_labels_cached_results_stale() {
        let checked_at = DateTime::parse_from_rfc3339("2026-12-02T03:00:00+02:00").unwrap();
        let failed_at = DateTime::parse_from_rfc3339("2026-12-02T03:15:00+02:00").unwrap();
        let cached = Reading::ok(
            "Codex",
            checked_at,
            vec![Window::new("5-hour", 12.0, Basis::Used, None, None, None)],
        );
        let failed = Reading::err("Codex", failed_at, "CLI timed out.");
        let output = reading_lines(&failed, Some(&cached)).join("\n");
        assert!(output.contains("2026-12-02 03:15+02:00 | CLI timed out."));
        assert!(output.contains("Stale | last successful reading 2026-12-02 03:00+02:00"));
        assert!(output.contains("5-hour   12% used   |   reset unknown"));
    }
}
