use crate::model::{format_percent, Reading};
use crate::storage::AlertRulesMap;
use chrono::{DateTime, FixedOffset};

pub fn evaluate_alerts<F>(
    readings: &[Reading],
    rules: &mut AlertRulesMap,
    refresh_minutes: u32,
    now: DateTime<FixedOffset>,
    send: &mut F,
) -> bool
where
    F: FnMut(&str, &str) -> Result<(), String>,
{
    let mut failures = false;
    let max_age_secs = i64::from(refresh_minutes) * 60;

    for reading in readings {
        let age = (now - reading.checked_at).num_seconds();
        if reading.error.is_some() || age < 0 || age >= max_age_secs {
            continue;
        }
        let Some(source_rules) = rules.get_mut(&reading.source) else {
            continue;
        };
        for window in &reading.windows {
            let Some(rule) = source_rules.get_mut(window.alert_key()) else {
                continue;
            };
            if let Some(reset_at) = window.reset_at {
                if reset_at <= reading.checked_at {
                    continue;
                }
            }
            let used = window.used_percent();
            if rule.observe(used, window.reset_at, reading.checked_at) {
                let msg = format!(
                    "{}: {}% used (threshold {}%).",
                    window.label,
                    format_percent(used),
                    rule.threshold
                );
                match send(&reading.source, &msg) {
                    Ok(()) => {
                        rule.fired.insert(rule.threshold);
                    }
                    Err(_) => {
                        failures = true;
                    }
                }
            }
        }
    }
    !failures
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Basis, Window};
    use crate::storage::AlertRule;
    use std::collections::BTreeMap;

    #[test]
    fn evaluate_alerts_fires_once_skips_stale_and_rearms_on_rollover() {
        let t0 = DateTime::parse_from_rfc3339("2026-12-12T10:00:00+02:00").unwrap();
        let r1 = DateTime::parse_from_rfc3339("2026-12-12T15:00:00+02:00").unwrap();
        let t1 = DateTime::parse_from_rfc3339("2026-12-12T15:05:00+02:00").unwrap();
        let r2 = DateTime::parse_from_rfc3339("2026-12-12T20:00:00+02:00").unwrap();

        let mut rules = AlertRulesMap::new();
        let mut codex_rules = BTreeMap::new();
        codex_rules.insert(
            "primary".into(),
            AlertRule {
                enabled: true,
                threshold: 80,
                ..Default::default()
            },
        );
        rules.insert("Codex".into(), codex_rules);

        let fresh = vec![Reading::ok(
            "Codex",
            t0,
            vec![Window::new(
                "5-hour",
                85.0,
                Basis::Used,
                None,
                Some(r1),
                Some("primary".into()),
            )],
        )];

        let mut sent = Vec::new();
        assert!(evaluate_alerts(&fresh, &mut rules, 3, t0, &mut |src, msg| {
            sent.push((src.to_string(), msg.to_string()));
            Ok(())
        }));
        assert_eq!(sent.len(), 1);
        assert!(sent[0].1.contains("85% used (threshold 80%)"));

        // Duplicate reading in same window must not fire again.
        assert!(evaluate_alerts(&fresh, &mut rules, 3, t0, &mut |src, msg| {
            sent.push((src.to_string(), msg.to_string()));
            Ok(())
        }));
        assert_eq!(sent.len(), 1);

        // Stale reading (> 3 min old) or errored reading must be ignored.
        let stale_now = DateTime::parse_from_rfc3339("2026-12-12T10:05:00+02:00").unwrap();
        let rolled_fresh = vec![Reading::ok(
            "Codex",
            t1,
            vec![Window::new(
                "5-hour",
                82.0,
                Basis::Used,
                None,
                Some(r2),
                Some("primary".into()),
            )],
        )];
        assert!(evaluate_alerts(
            &fresh,
            &mut rules,
            3,
            stale_now,
            &mut |src, msg| {
                sent.push((src.to_string(), msg.to_string()));
                Ok(())
            }
        ));
        assert_eq!(sent.len(), 1);

        // Rollover into new reset window re-arms and fires.
        assert!(evaluate_alerts(
            &rolled_fresh,
            &mut rules,
            3,
            t1,
            &mut |src, msg| {
                sent.push((src.to_string(), msg.to_string()));
                Ok(())
            }
        ));
        assert_eq!(sent.len(), 2);
    }
}
