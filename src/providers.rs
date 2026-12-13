use crate::model::{format_time, window_sort_key, Basis, Reading, Window};
use chrono::{
    DateTime, Datelike, Duration as ChronoDuration, FixedOffset, Local, NaiveDate, NaiveDateTime,
    NaiveTime, Offset, TimeZone, Utc,
};
use chrono_tz::Tz;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fmt;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::sync::OnceLock;
use std::time::{Duration, Instant};

const CODEX_TIMEOUT: Duration = Duration::from_secs(30);
const CLI_TIMEOUT: Duration = Duration::from_secs(30);

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SourceError(pub String);

impl fmt::Display for SourceError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for SourceError {}

fn apply_hidden_flags(cmd: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(windows))]
    let _ = cmd;
}

fn current_local_time() -> DateTime<FixedOffset> {
    Local::now().fixed_offset()
}

pub fn parse_codex(reply: &Value) -> Vec<Window> {
    let mut windows = Vec::new();
    let Some(rate_limits) = reply.get("rateLimits").and_then(Value::as_object) else {
        return windows;
    };

    for key in ["primary", "secondary"] {
        let Some(value) = rate_limits.get(key).and_then(Value::as_object) else {
            continue;
        };
        let Some(percent) = value.get("usedPercent").and_then(Value::as_f64) else {
            continue;
        };
        if !(0.0..=100.0).contains(&percent) {
            continue;
        }
        let minutes = value
            .get("windowDurationMins")
            .and_then(Value::as_i64)
            .filter(|&m| m > 0);
        let label = match minutes {
            Some(m) if m % 1440 == 0 => format!("{}-day", m / 1440),
            Some(m) if m % 60 == 0 => format!("{}-hour", m / 60),
            Some(m) => format!("{} min", m),
            None => {
                let mut chars = key.chars();
                match chars.next() {
                    Some(first) => format!("{}{}", first.to_uppercase(), chars.as_str()),
                    None => String::new(),
                }
            }
        };

        let reset_at = value
            .get("resetsAt")
            .and_then(Value::as_f64)
            .filter(|&epoch| epoch > 0.0)
            .and_then(|epoch| {
                let secs = epoch.trunc() as i64;
                let nanos = ((epoch.fract()) * 1_000_000_000.0).round() as u32;
                DateTime::<Utc>::from_timestamp(secs, nanos.min(999_999_999))
            })
            .map(|utc| utc.with_timezone(&Local).fixed_offset());

        let reset = reset_at.as_ref().map(format_time);
        windows.push(Window::new(
            label,
            percent,
            Basis::Used,
            reset,
            reset_at,
            Some(key.to_string()),
        ));
    }

    windows.sort_by_key(window_sort_key);
    windows
}

fn parse_month(abbr: &str) -> Option<u32> {
    match abbr.to_ascii_lowercase().as_str() {
        "jan" => Some(1),
        "feb" => Some(2),
        "mar" => Some(3),
        "apr" => Some(4),
        "may" => Some(5),
        "jun" => Some(6),
        "jul" => Some(7),
        "aug" => Some(8),
        "sep" => Some(9),
        "oct" => Some(10),
        "nov" => Some(11),
        "dec" => Some(12),
        _ => None,
    }
}

fn parse_clock(clock: &str) -> Option<NaiveTime> {
    let lower = clock.trim().to_ascii_lowercase();
    let (time_part, is_pm) = if let Some(stripped) = lower.strip_suffix("am") {
        (stripped, false)
    } else if let Some(stripped) = lower.strip_suffix("pm") {
        (stripped, true)
    } else {
        return None;
    };

    let (hour_str, minute_str) = match time_part.split_once(':') {
        Some((h, m)) => (h, m),
        None => (time_part, "0"),
    };
    let hour12: u32 = hour_str.parse().ok()?;
    let minute: u32 = minute_str.parse().ok()?;
    if !(1..=12).contains(&hour12) || minute >= 60 {
        return None;
    }
    let hour24 = match (hour12, is_pm) {
        (12, false) => 0,
        (12, true) => 12,
        (h, false) => h,
        (h, true) => h + 12,
    };
    NaiveTime::from_hms_opt(hour24, minute, 0)
}

fn resolve_reset_with_tz<T: TimeZone>(
    tz: &T,
    checked_at: DateTime<FixedOffset>,
    day_parts: Option<(&str, u32)>,
    clock: NaiveTime,
) -> Option<DateTime<FixedOffset>> {
    let local_now = checked_at.with_timezone(tz);
    let naive_dt = if let Some((month_abbr, day_num)) = day_parts {
        let month = parse_month(month_abbr)?;
        let mut year = local_now.year();
        if month == 1 && local_now.month() == 12 {
            year += 1;
        }
        let date = NaiveDate::from_ymd_opt(year, month, day_num)?;
        NaiveDateTime::new(date, clock)
    } else {
        let mut candidate = NaiveDateTime::new(local_now.date_naive(), clock);
        if candidate <= local_now.naive_local() {
            candidate += ChronoDuration::days(1);
        }
        candidate
    };
    tz.from_local_datetime(&naive_dt)
        .earliest()
        .map(|dt| dt.fixed_offset())
}

pub fn claude_reset_at(
    reset: Option<&str>,
    checked_at: DateTime<FixedOffset>,
) -> Option<DateTime<FixedOffset>> {
    static RESET_RE: OnceLock<Regex> = OnceLock::new();
    let reset = reset?;
    let re = RESET_RE.get_or_init(|| {
        Regex::new(r"(?i)^(?:([A-Za-z]{3}) +(\d{1,2}), )?(\d{1,2}(?::\d{2})?[ap]m) \(([^)]+)\)$")
            .unwrap()
    });
    let caps = re.captures(reset.trim())?;
    let day_parts = match (caps.get(1), caps.get(2)) {
        (Some(m), Some(d)) => Some((m.as_str(), d.as_str().parse::<u32>().ok()?)),
        _ => None,
    };
    let clock = parse_clock(&caps[3])?;
    let zone = caps[4].trim();

    if let Ok(tz) = zone.parse::<Tz>() {
        return resolve_reset_with_tz(&tz, checked_at, day_parts, clock);
    }
    if zone.eq_ignore_ascii_case("UTC") {
        let utc_offset = Utc.fix();
        return resolve_reset_with_tz(&utc_offset, checked_at, day_parts, clock);
    }
    let fallback_offset = *checked_at.offset();
    resolve_reset_with_tz(&fallback_offset, checked_at, day_parts, clock)
}

pub fn parse_claude(
    stdout: &str,
    checked_at: Option<DateTime<FixedOffset>>,
) -> Result<Vec<Window>, SourceError> {
    static CLAUDE_WINDOW_RE: OnceLock<Regex> = OnceLock::new();
    let re = CLAUDE_WINDOW_RE.get_or_init(|| {
        Regex::new(
            r"(?i)^(Current (?:session|week)(?: \([\w /+.-]+\))?):\s*(\d{1,3}(?:\.\d+)?)% used(?:(?:\s*·\s*[^·\r\n]+)*?\s*·\s*resets\s+([^·\r\n]{1,100})(?:\s*·\s*[^·\r\n]+)*|(?:\s*·\s*[^·\r\n]+)*)$",
        )
        .unwrap()
    });

    let reply: Value = serde_json::from_str(stdout)
        .map_err(|_| SourceError("CLI returned an unexpected response.".into()))?;

    let is_error = reply
        .get("is_error")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let msg_type = reply.get("type").and_then(Value::as_str);
    let subtype = reply.get("subtype").and_then(Value::as_str);
    if is_error
        || msg_type != Some("result")
        || !matches!(subtype, Some("success") | Some("local_command"))
    {
        return Err(SourceError("Claude did not return a /usage result.".into()));
    }

    let now = checked_at.unwrap_or_else(current_local_time);
    let result_text = reply.get("result").and_then(Value::as_str).unwrap_or("");
    let mut windows = Vec::new();

    for line in result_text.lines() {
        let trimmed = line.trim();
        let Some(caps) = re.captures(trimmed) else {
            continue;
        };
        let Ok(percent) = caps[2].parse::<f64>() else {
            continue;
        };
        if !(0.0..=100.0).contains(&percent) {
            continue;
        }
        let raw_reset = caps.get(3).map(|m| m.as_str().trim().to_string());
        let reset_at = claude_reset_at(raw_reset.as_deref(), now);
        let reset = match &reset_at {
            Some(dt) => Some(format_time(&dt.with_timezone(&Local).fixed_offset())),
            None => raw_reset,
        };
        windows.push(Window::new(
            &caps[1],
            percent,
            Basis::Used,
            reset,
            reset_at,
            None,
        ));
    }

    windows.sort_by_key(window_sort_key);
    Ok(windows)
}

pub fn parse_agy(stdout: &str) -> Vec<Window> {
    static GROUP_RE: OnceLock<Regex> = OnceLock::new();
    static PERCENT_RE: OnceLock<Regex> = OnceLock::new();
    let group_re = GROUP_RE.get_or_init(|| Regex::new(r"^[\w /+.-]{1,60}$").unwrap());
    let percent_re = PERCENT_RE.get_or_init(|| Regex::new(r"^(\d{1,3}(?:\.\d+)?)%$").unwrap());

    let mut group_order: Vec<String> = Vec::new();
    let mut grouped: BTreeMap<String, Vec<Window>> = BTreeMap::new();

    for line in stdout.lines() {
        let fields: Vec<&str> = line.trim().split('\t').collect();
        if fields.len() != 4 {
            continue;
        }
        let (raw_group, limit, raw_percent, timestamp) =
            (fields[0], fields[1], fields[2], fields[3]);
        let short_limit = match limit {
            "Weekly Limit Remaining" => "Weekly",
            "Five Hour Limit Remaining" => "5-hour",
            _ => continue,
        };
        if !group_re.is_match(raw_group) {
            continue;
        }
        let Some(pct_caps) = percent_re.captures(raw_percent) else {
            continue;
        };
        let Ok(percent) = pct_caps[1].parse::<f64>() else {
            continue;
        };
        if !(0.0..=100.0).contains(&percent) {
            continue;
        }

        let mut reset = None;
        let mut reset_at = None;
        if let Ok(parsed) = DateTime::parse_from_rfc3339(timestamp) {
            if parsed.year() > 1970 {
                reset = Some(format_time(&parsed.with_timezone(&Local).fixed_offset()));
                reset_at = Some(parsed);
            }
        }

        let group = if raw_group.eq_ignore_ascii_case("claude and gpt models") {
            "Third-party models (Claude / GPT)".to_string()
        } else {
            raw_group.to_string()
        };

        if !grouped.contains_key(&group) {
            group_order.push(group.clone());
        }
        grouped.entry(group.clone()).or_default().push(Window::new(
            format!("{} / {}", group, short_limit),
            percent,
            Basis::Remaining,
            reset,
            reset_at,
            None,
        ));
    }

    group_order.sort_by_key(|g| match g.as_str() {
        "Gemini Models" => 0usize,
        "Third-party models (Claude / GPT)" => 1,
        _ => 2,
    });

    let mut windows = Vec::new();
    for group in group_order {
        if let Some(mut entries) = grouped.remove(&group) {
            entries.sort_by_key(window_sort_key);
            windows.extend(entries);
        }
    }
    windows
}

fn find_npm_codex_exe(appdata: &Path) -> Option<PathBuf> {
    let base = appdata
        .join("npm")
        .join("node_modules")
        .join("@openai")
        .join("codex")
        .join("node_modules")
        .join("@openai");
    let entries = std::fs::read_dir(base).ok()?;
    let mut matches = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name_str = name.to_string_lossy();
        if !name_str.starts_with("codex-win32-") {
            continue;
        }
        let vendor_dir = entry.path().join("vendor");
        if let Ok(vendors) = std::fs::read_dir(vendor_dir) {
            for vendor in vendors.flatten() {
                let candidate = vendor.path().join("bin").join("codex.exe");
                if candidate.is_file() {
                    matches.push(candidate);
                }
            }
        }
    }
    matches.sort();
    matches.into_iter().next()
}

pub fn codex_executable() -> Result<PathBuf, SourceError> {
    #[cfg(windows)]
    {
        if let Ok(path) = which::which("codex.exe") {
            return Ok(path);
        }
        if let Some(appdata) = std::env::var_os("APPDATA") {
            if let Some(candidate) = find_npm_codex_exe(Path::new(&appdata)) {
                return Ok(candidate);
            }
        }
        if let Ok(path) = which::which("codex") {
            return Ok(path);
        }
    }

    #[cfg(not(windows))]
    {
        let _ = find_npm_codex_exe;
        if let Ok(path) = which::which("codex") {
            return Ok(path);
        }
        if let Some(home) = std::env::var_os("HOME") {
            let candidate = PathBuf::from(home).join(".npm-global/bin/codex");
            if candidate.is_file() {
                return Ok(candidate);
            }
        }
        for candidate in ["/opt/homebrew/bin/codex", "/usr/local/bin/codex"] {
            let p = Path::new(candidate);
            if p.is_file() {
                return Ok(p.to_path_buf());
            }
        }
    }

    Err(SourceError("Unable to locate the Codex executable.".into()))
}

struct ChildGuard(Child);

impl Drop for ChildGuard {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn read_codex_once(executable: &Path) -> Result<Vec<Window>, SourceError> {
    let mut cmd = Command::new(executable);
    cmd.arg("app-server")
        .current_dir(std::env::temp_dir())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    apply_hidden_flags(&mut cmd);

    let mut child = cmd
        .spawn()
        .map_err(|_| SourceError("Could not run or communicate with the CLI.".into()))?;
    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| SourceError("Could not run or communicate with the CLI.".into()))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| SourceError("Could not run or communicate with the CLI.".into()))?;
    let _guard = ChildGuard(child);

    let (tx, rx) = mpsc::channel::<Option<String>>();
    std::thread::spawn(move || {
        let reader = BufReader::new(stdout);
        for line in reader.lines() {
            match line {
                Ok(text) => {
                    if tx.send(Some(text)).is_err() {
                        return;
                    }
                }
                Err(_) => break,
            }
        }
        let _ = tx.send(None);
    });

    let deadline = Instant::now() + CODEX_TIMEOUT;

    let mut send = |method: &str, id: Option<u64>, params: Option<Value>| -> Result<(), SourceError> {
        let mut msg = json!({
            "jsonrpc": "2.0",
            "method": method,
        });
        if let Some(req_id) = id {
            msg["id"] = json!(req_id);
        }
        if let Some(p) = params {
            msg["params"] = p;
        }
        let serialized = serde_json::to_string(&msg)
            .map_err(|_| SourceError("Could not run or communicate with the CLI.".into()))?;
        writeln!(stdin, "{}", serialized)
            .and_then(|_| stdin.flush())
            .map_err(|_| SourceError("Could not run or communicate with the CLI.".into()))
    };

    let receive = |request_id: u64| -> Result<Value, SourceError> {
        loop {
            let now = Instant::now();
            if now >= deadline {
                return Err(SourceError("Codex app-server timed out.".into()));
            }
            let remaining = deadline.saturating_duration_since(now);
            let line = match rx.recv_timeout(remaining) {
                Ok(Some(line)) => line,
                Ok(None) => {
                    return Err(SourceError(
                        "Codex app-server ended before returning a response.".into(),
                    ))
                }
                Err(_) => return Err(SourceError("Codex app-server timed out.".into())),
            };
            let Ok(reply) = serde_json::from_str::<Value>(&line) else {
                continue;
            };
            if reply.get("id").and_then(Value::as_u64) != Some(request_id) {
                continue;
            }
            let Some(result) = reply.get("result").filter(|v| v.is_object()) else {
                return Err(SourceError(
                    "Codex app-server rejected the quota request.".into(),
                ));
            };
            return Ok(result.clone());
        }
    };

    send(
        "initialize",
        Some(1),
        Some(json!({ "clientInfo": { "name": "quota-widget", "version": "1.0.0" } })),
    )?;
    receive(1)?;
    send("initialized", None, None)?;
    send("account/rateLimits/read", Some(2), None)?;
    let result = receive(2)?;
    Ok(parse_codex(&result))
}

pub fn read_codex() -> Result<Vec<Window>, SourceError> {
    let executable = codex_executable()?;
    let mut last_error: Option<SourceError> = None;
    for attempt in 0..2 {
        match read_codex_once(&executable) {
            Ok(windows) => return Ok(windows),
            Err(err) => {
                if err.0.contains("rejected") || attempt == 1 {
                    return Err(err);
                }
                last_error = Some(err);
            }
        }
    }
    Err(last_error.unwrap_or_else(|| SourceError("Codex app-server timed out.".into())))
}

pub fn run_cli(executable: &str, args: &[&str]) -> Result<String, SourceError> {
    let path = which::which(executable)
        .map_err(|_| SourceError("CLI executable is missing from PATH.".into()))?;
    let mut cmd = Command::new(path);
    cmd.args(args)
        .current_dir(std::env::temp_dir())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    apply_hidden_flags(&mut cmd);

    let mut child = cmd
        .spawn()
        .map_err(|_| SourceError("Could not run or communicate with the CLI.".into()))?;
    let mut stdout = child
        .stdout
        .take()
        .ok_or_else(|| SourceError("Could not run or communicate with the CLI.".into()))?;
    let mut stderr = child
        .stderr
        .take()
        .ok_or_else(|| SourceError("Could not run or communicate with the CLI.".into()))?;

    let out_handle = std::thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = stdout.read_to_end(&mut buf);
        String::from_utf8_lossy(&buf).into_owned()
    });
    let err_handle = std::thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = stderr.read_to_end(&mut buf);
    });

    let deadline = Instant::now() + CLI_TIMEOUT;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    let _ = out_handle.join();
                    let _ = err_handle.join();
                    return Err(SourceError("CLI timed out.".into()));
                }
                std::thread::sleep(Duration::from_millis(25));
            }
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(SourceError("Could not run or communicate with the CLI.".into()));
            }
        }
    };

    let stdout_str = out_handle.join().unwrap_or_default();
    let _ = err_handle.join();
    if !status.success() {
        let code = status.code().unwrap_or(-1);
        return Err(SourceError(format!("CLI exited with code {}.", code)));
    }
    Ok(stdout_str)
}

pub fn read_claude() -> Result<Vec<Window>, SourceError> {
    let stdout = run_cli(
        "claude",
        &[
            "-p",
            "/usage",
            "--permission-mode",
            "plan",
            "--strict-mcp-config",
            "--tools",
            "",
            "--settings",
            "{\"disableAllHooks\":true}",
            "--no-session-persistence",
            "--output-format",
            "json",
        ],
    )?;
    parse_claude(&stdout, None)
}

pub fn read_agy() -> Result<Vec<Window>, SourceError> {
    let stdout = run_cli("agy", &["--print-timeout", "20s", "--print", "/usage"])?;
    Ok(parse_agy(&stdout))
}

pub fn check<F>(source: &str, read: F) -> Reading
where
    F: FnOnce() -> Result<Vec<Window>, SourceError>,
{
    match read() {
        Ok(windows) if windows.is_empty() => {
            Reading::err(source, current_local_time(), "CLI returned no quota windows.")
        }
        Ok(windows) => Reading::ok(source, current_local_time(), windows),
        Err(err) => Reading::err(source, current_local_time(), err.0),
    }
}

pub fn snapshot() -> Vec<Reading> {
    std::thread::scope(|scope| {
        let codex = scope.spawn(|| check("Codex", read_codex));
        let claude = scope.spawn(|| check("Claude Code", read_claude));
        let agy = scope.spawn(|| check("Google Antigravity", read_agy));
        vec![
            codex
                .join()
                .unwrap_or_else(|_| Reading::err("Codex", current_local_time(), "Worker panicked.")),
            claude.join().unwrap_or_else(|_| {
                Reading::err("Claude Code", current_local_time(), "Worker panicked.")
            }),
            agy.join().unwrap_or_else(|_| {
                Reading::err("Google Antigravity", current_local_time(), "Worker panicked.")
            }),
        ]
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codex_reads_only_primary_and_secondary_and_sorts_short_first() {
        let reply = json!({
            "rateLimits": {
                "secondary": {"usedPercent": 72, "windowDurationMins": 10080, "resetsAt": null},
                "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1893456000},
                "additional": {"usedPercent": 99, "windowDurationMins": 600}
            }
        });
        let windows = parse_codex(&reply);
        assert_eq!(windows.len(), 2);
        assert_eq!(windows[0].label, "5-hour");
        assert_eq!(windows[0].percent, 12.0);
        assert_eq!(windows[0].basis, Basis::Used);
        assert!(windows[0].reset.is_some());
        assert_eq!(windows[1].label, "7-day");
        assert_eq!(windows[1].percent, 72.0);
        assert!(windows[1].reset.is_none());
    }

    #[test]
    fn claude_reads_legacy_and_elapsed_segments_before_and_after_reset() {
        let checked = DateTime::parse_from_rfc3339("2026-12-12T11:45:00+00:00").unwrap();
        let payload = json!({
            "type": "result",
            "subtype": "success",
            "is_error": false,
            "result": "Header\n\
                Current session: 14% used · 38m of 5h · resets Dec 12, 4:10pm (UTC)\n\
                Current week (all models): 86% used · day 5 of 7 · resets Dec 15, 1am (UTC)\n\
                Current week (Opus): 0% used · day 5 of 7\n\
                Current week (Sonnet): 5% used · day 5 of 7 · resets Dec 15, 1am (UTC) · extra\n\
                Unrelated counter: 1% used"
        })
        .to_string();

        let windows = parse_claude(&payload, Some(checked)).unwrap();
        assert_eq!(windows.len(), 4);
        assert_eq!(windows[0].label, "Current session");
        assert_eq!(windows[0].percent, 14.0);
        assert_eq!(
            windows[0].reset_at,
            Some(DateTime::parse_from_rfc3339("2026-12-12T16:10:00+00:00").unwrap())
        );

        assert_eq!(windows[1].label, "Current week (all models)");
        assert_eq!(windows[1].percent, 86.0);
        assert_eq!(
            windows[1].reset_at,
            Some(DateTime::parse_from_rfc3339("2026-12-15T01:00:00+00:00").unwrap())
        );

        assert_eq!(windows[2].label, "Current week (Opus)");
        assert!(windows[2].reset_at.is_none());
        assert!(windows[2].reset.is_none());

        assert_eq!(windows[3].label, "Current week (Sonnet)");
        assert_eq!(
            windows[3].reset_at,
            Some(DateTime::parse_from_rfc3339("2026-12-15T01:00:00+00:00").unwrap())
        );
    }

    #[test]
    fn claude_rejects_error_payload_and_rolls_time_only_reset() {
        assert!(parse_claude(
            r#"{"type":"result","subtype":"success","is_error":true}"#,
            None
        )
        .is_err());

        let checked = DateTime::parse_from_rfc3339("2026-12-12T22:00:00+00:00").unwrap();
        let rolled = claude_reset_at(Some("1am (UTC)"), checked).unwrap();
        assert_eq!(
            rolled,
            DateTime::parse_from_rfc3339("2026-12-13T01:00:00+00:00").unwrap()
        );
    }

    #[test]
    fn agy_orders_groups_and_windows_and_ignores_epoch_and_invalid() {
        let stdout = "\
Group\tLimit\tRemaining\tReset\n\
Claude and GPT models\tWeekly Limit Remaining\t100%\t2026-12-08T19:53:46Z\n\
Gemini Models\tWeekly Limit Remaining\t97%\t2026-12-08T19:53:46Z\n\
Gemini Models\tFive Hour Limit Remaining\t95%\t1970-01-01T00:00:00Z\n\
Claude and GPT models\tFive Hour Limit Remaining\t100%\t2026-12-02T14:53:46Z\n\
Gemini Models\tWeekly Limit Remaining\t120%\t2026-12-08T19:53:46Z\n";

        let windows = parse_agy(stdout);
        let labels: Vec<&str> = windows.iter().map(|w| w.label.as_str()).collect();
        assert_eq!(
            labels,
            vec![
                "Gemini Models / 5-hour",
                "Gemini Models / Weekly",
                "Third-party models (Claude / GPT) / 5-hour",
                "Third-party models (Claude / GPT) / Weekly",
            ]
        );
        assert!(windows[0].reset.is_none());
        assert_eq!(windows[0].used_percent(), 5.0);
        assert_eq!(windows[1].used_percent(), 3.0);
        assert!(windows[1].reset.is_some());
    }
}
