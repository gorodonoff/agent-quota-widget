"""External notification channels (Email, Telegram, WhatsApp/SMS via Twilio, Webhook)."""

import base64
from copy import deepcopy
from email.message import EmailMessage
import json
import os
from pathlib import Path
import smtplib
from tempfile import NamedTemporaryFile
from urllib import error as url_error, parse as url_parse, request as url_request

from platform_support import config_dir


CHANNEL_ORDER = ("desktop", "email", "telegram", "whatsapp", "sms", "webhook")
CHANNEL_LABELS = {
    "desktop": "Desktop",
    "email": "Email (SMTP)",
    "telegram": "Telegram",
    "whatsapp": "WhatsApp (Twilio)",
    "sms": "SMS (Twilio)",
    "webhook": "Webhook (HTTP POST)",
}
REQUEST_TIMEOUT = 10


def default_channels() -> dict[str, dict]:
    return {
        "desktop": {"enabled": True},
        "email": {
            "enabled": False, "host": "", "port": 587, "username": "",
            "password": "", "from_addr": "", "to_addr": "", "use_tls": True,
        },
        "telegram": {"enabled": False, "bot_token": "", "chat_id": ""},
        "whatsapp": {
            "enabled": False, "account_sid": "", "auth_token": "",
            "from_number": "", "to_number": "",
        },
        "sms": {
            "enabled": False, "account_sid": "", "auth_token": "",
            "from_number": "", "to_number": "",
        },
        "webhook": {"enabled": False, "url": "", "auth_header": ""},
    }


def channels_path() -> Path:
    return config_dir() / "channels.json"


def load_channels(path: Path | None = None) -> dict[str, dict]:
    target = path or channels_path()
    merged = default_channels()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return merged
    except (OSError, ValueError):
        raise ValueError("Invalid notification channel settings.")
    if not isinstance(raw, dict):
        raise ValueError("Invalid notification channel settings.")
    for name, defaults in merged.items():
        entry = raw.get(name)
        if isinstance(entry, dict):
            for key, default_val in defaults.items():
                if key in entry and isinstance(entry[key], type(default_val)):
                    defaults[key] = entry[key]
    return merged


def save_channels(path: Path, channels: dict[str, dict]) -> None:
    payload = default_channels()
    for name, defaults in payload.items():
        entry = channels.get(name, {})
        for key in defaults:
            if key in entry:
                defaults[key] = entry[key]
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            json.dump(payload, pending, indent=2)
            pending.write("\n")
            pending.close()
            temporary.replace(path)
            if os.name != "nt":
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
        finally:
            temporary.unlink(missing_ok=True)


def enabled_channel_names(channels: dict[str, dict]) -> list[str]:
    return [
        CHANNEL_LABELS[name]
        for name in CHANNEL_ORDER
        if channels.get(name, {}).get("enabled")
    ]


def _post_request(url: str, data: bytes, headers: dict[str, str], label: str) -> None:
    req = url_request.Request(url, data=data, headers=headers, method="POST")
    try:
        with url_request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
            if getattr(response, "status", 200) >= 400:
                raise OSError(f"{label} delivery failed (HTTP {response.status}).")
    except url_error.HTTPError as error:
        raise OSError(f"{label} delivery failed (HTTP {error.code}).") from None
    except (url_error.URLError, OSError):
        raise OSError(f"{label} delivery failed.") from None


def send_email(cfg: dict, title: str, message: str) -> None:
    host = str(cfg.get("host", "")).strip()
    to_addr = str(cfg.get("to_addr", "")).strip()
    username = str(cfg.get("username", "")).strip()
    password = str(cfg.get("password", ""))
    from_addr = str(cfg.get("from_addr", "")).strip() or username
    try:
        port = int(cfg.get("port", 587))
    except (TypeError, ValueError):
        raise OSError("Email SMTP port must be a number between 1 and 65535.") from None
    if not host or not (1 <= port <= 65535) or not to_addr or not from_addr:
        raise OSError("Email requires SMTP host, port, From, and To addresses.")

    email_msg = EmailMessage()
    email_msg["Subject"] = f"[Agent Quotas] {title}"
    email_msg["From"] = from_addr
    email_msg["To"] = to_addr
    email_msg.set_content(message)

    use_tls = bool(cfg.get("use_tls", True))
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=REQUEST_TIMEOUT) as smtp:
                if username:
                    smtp.login(username, password)
                smtp.send_message(email_msg)
        else:
            with smtplib.SMTP(host, port, timeout=REQUEST_TIMEOUT) as smtp:
                if use_tls:
                    smtp.starttls()
                if username:
                    smtp.login(username, password)
                smtp.send_message(email_msg)
    except (smtplib.SMTPException, OSError):
        raise OSError("Email delivery failed. Check SMTP host, port, and credentials.") from None


def send_telegram(cfg: dict, title: str, message: str) -> None:
    token = str(cfg.get("bot_token", "")).strip()
    chat_id = str(cfg.get("chat_id", "")).strip()
    if not token or not chat_id:
        raise OSError("Telegram requires Bot token and Chat ID.")
    payload = json.dumps({"chat_id": chat_id, "text": f"{title}\n{message}"}).encode("utf-8")
    _post_request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        payload,
        {"Content-Type": "application/json"},
        "Telegram",
    )


def _twilio_address(value: str, whatsapp: bool) -> str:
    cleaned = value.strip()
    if whatsapp and cleaned and not cleaned.lower().startswith("whatsapp:"):
        return f"whatsapp:{cleaned}"
    return cleaned


def send_twilio(cfg: dict, title: str, message: str, *, whatsapp: bool) -> None:
    label = "WhatsApp" if whatsapp else "SMS"
    sid = str(cfg.get("account_sid", "")).strip()
    token = str(cfg.get("auth_token", "")).strip()
    sender = _twilio_address(str(cfg.get("from_number", "")), whatsapp)
    recipient = _twilio_address(str(cfg.get("to_number", "")), whatsapp)
    if not sid or not token or not sender or not recipient:
        raise OSError(f"{label} requires Account SID, Auth token, From, and To numbers.")
    body = url_parse.urlencode({
        "From": sender,
        "To": recipient,
        "Body": f"{title}: {message}",
    }).encode("utf-8")
    credentials = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
    _post_request(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        body,
        {
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        label,
    )


def send_webhook(cfg: dict, title: str, message: str) -> None:
    url = str(cfg.get("url", "")).strip()
    if not url.startswith(("https://", "http://")):
        raise OSError("Webhook URL must start with https:// or http://.")
    headers = {"Content-Type": "application/json"}
    auth = str(cfg.get("auth_header", "")).strip()
    if auth:
        headers["Authorization"] = auth
    payload = json.dumps({"app": "Agent Quotas", "title": title, "message": message}).encode("utf-8")
    _post_request(url, payload, headers, "Webhook")


def send_external_channel(name: str, cfg: dict, title: str, message: str) -> None:
    data = deepcopy(cfg)
    if name == "email":
        send_email(data, title, message)
    elif name == "telegram":
        send_telegram(data, title, message)
    elif name == "whatsapp":
        send_twilio(data, title, message, whatsapp=True)
    elif name == "sms":
        send_twilio(data, title, message, whatsapp=False)
    elif name == "webhook":
        send_webhook(data, title, message)
    else:
        raise OSError(f"Unknown notification channel: {name}")
