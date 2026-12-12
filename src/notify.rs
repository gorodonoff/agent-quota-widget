use crate::storage::{
    ChannelsConfig, EmailChannel, TelegramChannel, TwilioChannel, WebhookChannel,
};
use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;
use lettre::transport::smtp::authentication::Credentials;
use lettre::{Message, SmtpTransport, Transport};
use serde_json::json;
use std::time::Duration;

const REQUEST_TIMEOUT: Duration = Duration::from_secs(10);

pub fn enabled_channel_names(channels: &ChannelsConfig) -> Vec<&'static str> {
    let mut names = Vec::new();
    if channels.desktop.enabled {
        names.push("Desktop");
    }
    if channels.email.enabled {
        names.push("Email (SMTP)");
    }
    if channels.telegram.enabled {
        names.push("Telegram");
    }
    if channels.whatsapp.enabled {
        names.push("WhatsApp (Twilio)");
    }
    if channels.sms.enabled {
        names.push("SMS (Twilio)");
    }
    if channels.webhook.enabled {
        names.push("Webhook (HTTP POST)");
    }
    names
}

fn http_agent() -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(REQUEST_TIMEOUT))
        .build()
        .new_agent()
}

fn map_ureq_error(err: ureq::Error, label: &str) -> String {
    match err {
        ureq::Error::StatusCode(code) => format!("{} delivery failed (HTTP {}).", label, code),
        _ => format!("{} delivery failed.", label),
    }
}

pub fn send_desktop(title: &str, message: &str) -> Result<(), String> {
    notify_rust::Notification::new()
        .appname("Agent Quotas")
        .summary(title)
        .body(message)
        .show()
        .map(|_| ())
        .map_err(|_| "Desktop notification failed.".to_string())
}

pub fn send_email(cfg: &EmailChannel, title: &str, message: &str) -> Result<(), String> {
    let host = cfg.host.trim();
    let to_addr = cfg.to_addr.trim();
    if host.is_empty() || to_addr.is_empty() {
        return Err("Email settings require SMTP host and recipient address.".into());
    }
    let username = cfg.username.trim();
    let from_raw = if cfg.from_addr.trim().is_empty() {
        username
    } else {
        cfg.from_addr.trim()
    };
    if from_raw.is_empty() {
        return Err("Email settings require a sender address.".into());
    }

    let from_mailbox = from_raw
        .parse()
        .map_err(|_| "Email sender address is invalid.".to_string())?;
    let to_mailbox = to_addr
        .parse()
        .map_err(|_| "Email recipient address is invalid.".to_string())?;

    let email = Message::builder()
        .from(from_mailbox)
        .to(to_mailbox)
        .subject(title)
        .body(message.to_string())
        .map_err(|_| "Email message could not be built.".to_string())?;

    let mut builder = if cfg.use_tls && cfg.port == 465 {
        SmtpTransport::relay(host)
            .map_err(|_| "Email delivery failed (TLS relay setup).".to_string())?
    } else if cfg.use_tls {
        SmtpTransport::starttls_relay(host)
            .map_err(|_| "Email delivery failed (STARTTLS setup).".to_string())?
    } else {
        SmtpTransport::builder_dangerous(host)
    };

    builder = builder.port(cfg.port).timeout(Some(REQUEST_TIMEOUT));
    if !username.is_empty() {
        builder = builder.credentials(Credentials::new(
            username.to_string(),
            cfg.password.clone(),
        ));
    }

    builder
        .build()
        .send(&email)
        .map(|_| ())
        .map_err(|_| "Email delivery failed.".to_string())
}

pub fn telegram_api_url(bot_token: &str) -> Result<String, String> {
    let token = bot_token.trim();
    if token.is_empty() || token.contains('/') || token.contains('?') || token.contains('#') {
        return Err("Telegram bot token is invalid.".into());
    }
    Ok(format!("https://api.telegram.org/bot{}/sendMessage", token))
}

pub fn send_telegram(cfg: &TelegramChannel, title: &str, message: &str) -> Result<(), String> {
    let chat_id = cfg.chat_id.trim();
    if cfg.bot_token.trim().is_empty() || chat_id.is_empty() {
        return Err("Telegram settings require Bot token and Chat ID.".into());
    }
    let url = telegram_api_url(&cfg.bot_token)?;
    let text = format!("{}: {}", title, message);
    http_agent()
        .post(&url)
        .send_json(json!({ "chat_id": chat_id, "text": text }))
        .map(|_| ())
        .map_err(|err| map_ureq_error(err, "Telegram"))
}

pub fn normalize_twilio_number(raw: &str, whatsapp: bool) -> String {
    let trimmed = raw.trim();
    if whatsapp && !trimmed.to_ascii_lowercase().starts_with("whatsapp:") {
        format!("whatsapp:{}", trimmed)
    } else {
        trimmed.to_string()
    }
}

pub fn send_twilio(
    cfg: &TwilioChannel,
    title: &str,
    message: &str,
    whatsapp: bool,
) -> Result<(), String> {
    let label = if whatsapp { "WhatsApp" } else { "SMS" };
    let sid = cfg.account_sid.trim();
    let from = cfg.from_number.trim();
    let to = cfg.to_number.trim();
    if sid.is_empty() || cfg.auth_token.is_empty() || from.is_empty() || to.is_empty() {
        return Err(format!(
            "{} settings require Account SID, Auth token, From, and To.",
            label
        ));
    }
    if sid.contains('/') || sid.contains('?') {
        return Err(format!("{} Account SID is invalid.", label));
    }

    let url = format!(
        "https://api.twilio.com/2010-04-01/Accounts/{}/Messages.json",
        sid
    );
    let auth = format!(
        "Basic {}",
        BASE64.encode(format!("{}:{}", sid, cfg.auth_token))
    );
    let from_num = normalize_twilio_number(from, whatsapp);
    let to_num = normalize_twilio_number(to, whatsapp);
    let body = format!("{}: {}", title, message);

    http_agent()
        .post(&url)
        .header("Authorization", &auth)
        .send_form([("From", from_num.as_str()), ("To", to_num.as_str()), ("Body", body.as_str())])
        .map(|_| ())
        .map_err(|err| map_ureq_error(err, label))
}

pub fn validate_webhook_url(raw: &str) -> Result<String, String> {
    let url = raw.trim();
    if url.is_empty() {
        return Err("Webhook settings require a URL.".into());
    }
    let lower = url.to_ascii_lowercase();
    if !lower.starts_with("http://") && !lower.starts_with("https://") {
        return Err("Webhook URL must start with http:// or https://.".into());
    }
    Ok(url.to_string())
}

pub fn send_webhook(cfg: &WebhookChannel, title: &str, message: &str) -> Result<(), String> {
    let url = validate_webhook_url(&cfg.url)?;
    let agent = http_agent();
    let mut req = agent.post(&url);
    let auth = cfg.auth_header.trim();
    if !auth.is_empty() {
        req = req.header("Authorization", auth);
    }
    req.send_json(json!({
        "app": "Agent Quotas",
        "title": title,
        "message": message,
    }))
    .map(|_| ())
    .map_err(|err| map_ureq_error(err, "Webhook"))
}

pub fn dispatch_notification(
    channels: &ChannelsConfig,
    title: &str,
    message: &str,
) -> Result<(), String> {
    let enabled = enabled_channel_names(channels);
    if enabled.is_empty() {
        return Err("No notification channels are enabled.".into());
    }

    let mut errors = Vec::new();
    if channels.desktop.enabled {
        if let Err(err) = send_desktop(title, message) {
            errors.push(err);
        }
    }
    if channels.email.enabled {
        if let Err(err) = send_email(&channels.email, title, message) {
            errors.push(err);
        }
    }
    if channels.telegram.enabled {
        if let Err(err) = send_telegram(&channels.telegram, title, message) {
            errors.push(err);
        }
    }
    if channels.whatsapp.enabled {
        if let Err(err) = send_twilio(&channels.whatsapp, title, message, true) {
            errors.push(err);
        }
    }
    if channels.sms.enabled {
        if let Err(err) = send_twilio(&channels.sms, title, message, false) {
            errors.push(err);
        }
    }
    if channels.webhook.enabled {
        if let Err(err) = send_webhook(&channels.webhook, title, message) {
            errors.push(err);
        }
    }

    if errors.is_empty() {
        Ok(())
    } else {
        Err(errors.join(" "))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn enabled_channels_lists_active_names_in_canonical_order() {
        let mut cfg = ChannelsConfig::default();
        cfg.telegram.enabled = true;
        cfg.webhook.enabled = true;
        assert_eq!(
            enabled_channel_names(&cfg),
            vec!["Desktop", "Telegram", "Webhook (HTTP POST)"]
        );
    }

    #[test]
    fn webhook_url_validation_rejects_non_http_schemes() {
        assert!(validate_webhook_url("").is_err());
        assert!(validate_webhook_url("ftp://example.com").is_err());
        assert_eq!(
            validate_webhook_url("  https://example.com/hook  ").unwrap(),
            "https://example.com/hook"
        );
    }

    #[test]
    fn twilio_number_normalizes_whatsapp_prefix_only_when_needed() {
        assert_eq!(normalize_twilio_number("+14155238886", true), "whatsapp:+14155238886");
        assert_eq!(
            normalize_twilio_number("whatsapp:+14155238886", true),
            "whatsapp:+14155238886"
        );
        assert_eq!(normalize_twilio_number("+14155238886", false), "+14155238886");
    }

    #[test]
    fn telegram_errors_never_expose_bot_token() {
        let token = "123456:SUPER_SECRET_TOKEN";
        let err = map_ureq_error(ureq::Error::StatusCode(401), "Telegram");
        assert!(!err.contains(token));
        assert_eq!(err, "Telegram delivery failed (HTTP 401).");
    }
}
