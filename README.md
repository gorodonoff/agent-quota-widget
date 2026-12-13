# Agent Quotas

[Русская инструкция](README.ru.md)

A compact cross-platform desktop dashboard (Windows 11, macOS, Linux) for **Codex**, **Claude Code**, and **Google Antigravity**. Each quota window displays its share **used** and its reset time in a unified 24-hour format (`Today, 17:00`, `Tomorrow, 09:00`, `8 Dec, 01:00`). Antigravity shows the Gemini and third-party (Claude / GPT) groups separately, with the five-hour and weekly windows ordered consistently from shortest to longest. This dashboard tracks subscription quotas. Antigravity AI credit overages and charges are outside its scope.

![Agent Quotas dashboard with sample data](docs/dashboard.png)

Each card shows compact inline-percentage usage bars, reset time, and source freshness. Meters turn amber at 80% and red at 95%. These highlights are independent of your notification thresholds. Switch between **Light** and **Dark** themes directly from the header, drag or move cards to reorder the grid (fixed-width tiles that reflow dynamically across up to 8 columns as you resize the window), or use **Cards** to hide/show individual models.

## Native Rust App (v2 — Recommended)

The primary application is a standalone native Rust binary (`agent-quota-widget`) with a native system tray (`tray-icon`), console-free execution on Windows, and an on-demand `iced` (`tiny-skia`) Bento dashboard. It shares the exact same config directory and JSON format (`alerts.json`, `channels.json`, `preferences.json`, `last_readings.json`) as the Python version.

### Download or Build

1. Sign into the official CLIs (`codex`, `claude`, `agy`) for the services you want to monitor.
2. Download a prebuilt archive from **GitHub Releases** (or GitHub Actions CI artifacts for Windows, macOS, and Linux) **or** build from source with Rust (`cargo`):

   ```powershell
   cargo build --release
   ```

   On Linux, install the system tray/GUI development libraries first (`libgtk-3-dev`, `libayatana-appindicator3-dev`, `libxdo-dev`, `libxkbcommon-dev`, `pkg-config`).

3. Run the binary:
   - **Launch tray + dashboard (default, console-free on Windows):** `agent-quota-widget` (`./target/release/agent-quota-widget`)
   - **Install native Start Menu / App / Desktop shortcut with icon:** `agent-quota-widget --install-shortcut` (add `--desktop` on Windows to also create a Desktop shortcut)
   - **Tray background mode only (open dashboard later from tray):** `agent-quota-widget --tray`
   - **Open dashboard window directly:** `agent-quota-widget --gui`
   - **One-shot CLI snapshot:** `agent-quota-widget --snapshot`
   - **Send test notification across enabled channels:** `agent-quota-widget --test-notify`
   - **Print version / help:** `agent-quota-widget --version` / `agent-quota-widget --help`

### Behavior & Tray

- **Refresh & Persistence:** click **Refresh** to check immediately or leave the app running in the tray for automatic background checks (every 3 minutes by default; configurable in the footer from 1 to 1440 minutes). Window size, position, theme, card order, hidden cards, and refresh interval are persisted across restarts.
- **Accounts:** open **Accounts** (or click **Sign in** on an unavailable card) to launch each provider's official CLI sign-in flow in a terminal.
- **System Tray:** closing the dashboard leaves the native tray daemon active for background monitoring and alerts. Left-click the tray icon to open the dashboard, hover to see live usage percentages, or right-click for **Open Dashboard**, **Refresh now**, **Test notification**, **Open config folder**, and **Quit**.

## Python Version (Alternative / Fallback)

The original Python + Tkinter version remains included in the repository:

1. Install Python 3.10+ with Tk and sign into the CLIs.
2. Launch:
   - **Windows:** double-click **Agent Quotas.pyw** (console-free) or **Open Agent Quotas.cmd**
   - **macOS / Linux:** run `./open-agent-quotas.sh`
   - **Shortcut:** `python quota_widget.py --install-shortcut` (`--desktop` optional on Windows)
   - **CLI / Tests:** `python quota_widget.py --snapshot` and `python -B -m unittest -v`

## Providers

Codex is detected via `codex` / `codex.exe` on `PATH` or standard user npm/Homebrew locations. Claude Code (`claude`) and Antigravity (`agy`) use `/usage` through the installed CLIs. Each source works independently. An unavailable source displays its last successful reading as **Stale** when available. The widget uses the clients' existing sign-ins and stores only alert rules, channel config, theme/layout preferences, and deduplication state.

## Alerts & Notification Channels

Open **Alerts** → **Thresholds**, choose a quota window, enable its alert, set a threshold from 1 to 100 percent used, and click **Save window**. Each window is configured independently and starts with alerts off.

Open **Alerts** → **Channels** to configure where notifications are delivered:
- **Desktop** (enabled by default: native OS notification on Windows, macOS Notification Center via `osascript`, or Linux `notify-send`)
- **Email (SMTP)** (STARTTLS / SSL, e.g. Gmail App Password or any SMTP server)
- **Telegram** (Bot token + Chat ID)
- **WhatsApp (Twilio)** and **SMS (Twilio)** (Twilio Account SID, Auth token, From / To numbers)
- **Webhook (HTTP POST)** (generic JSON `{app, title, message}` for ntfy, CallMeBot, Slack, Discord, or custom gateways)

**Test notification** / **Test channel** sends a test alert right away.

An alert fires on the first fresh reading at or above the threshold and repeats only after a reset. When a reset time is unavailable, an observed zero usage rearms the rule. This can miss a reset between checks.

Settings are stored locally in:
- **Windows:** `%LOCALAPPDATA%\AgentQuotas\` (`alerts.json`, `channels.json`, `preferences.json`, `last_readings.json`)
- **macOS:** `~/Library/Application Support/AgentQuotas/`
- **Linux:** `~/.config/AgentQuotas/` (or `$XDG_CONFIG_HOME/AgentQuotas/`)

## Development & Tests

```powershell
cargo test
cargo build --release
python -B -m unittest -v
```

The `--snapshot` command returns exit code 1 if any source fails and still prints readings from the sources that responded.

## License

MIT License — see [LICENSE](LICENSE).
