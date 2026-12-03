# Agent Quotas

[Русская инструкция](README.ru.md)

A compact cross-platform desktop dashboard (Windows 11, macOS, Linux) for **Codex**, **Claude Code**, and **Google Antigravity**. Each quota window displays its share **used** and its reset time in a unified 24-hour format (`Today, 17:00`, `Tomorrow, 09:00`, `8 Dec, 01:00`). Antigravity shows the Gemini and third-party (Claude / GPT) groups separately, with the five-hour and weekly windows ordered consistently from shortest to longest. This dashboard tracks subscription quotas. Antigravity AI credit overages and charges are outside its scope.

![Agent Quotas dashboard with sample data](docs/dashboard.png)

Each card shows compact inline-percentage usage bars, reset time, and source freshness. Meters turn amber at 80% and red at 95%. These highlights are independent of your notification thresholds. Switch between **Light** and **Dark** themes directly from the header (synced with the Windows 11 title bar), drag any card to reorder the grid (fixed-width tiles that reflow dynamically across up to 8 columns or 8 rows as you resize the window), or use **Cards** (or right-click any card) to hide/show individual models.

## Run

1. Install Python 3.10+ with Tk and sign into the CLI for each service you want to monitor.
2. Clone or download this repository:
   - **Windows:** double-click **Agent Quotas.pyw** (console-free) or **Open Agent Quotas.cmd**
   - **macOS / Linux:** run `./open-agent-quotas.sh`
   - **Native Start Menu / App / Desktop shortcut with icon (Windows / macOS / Linux):** run `python quota_widget.py --install-shortcut` (add `--desktop` on Windows to also place a shortcut on the Desktop)
   - Or run `python quota_widget.py` (`python3 quota_widget.py`) from the project directory.
3. Use **Refresh** to check immediately or leave the window open for automatic checks (every 3 minutes by default; change the **Every ... min** interval directly in the footer from 1 to 1440 minutes). **Accounts** (or the inline **Sign in** button when a provider is unavailable) opens each provider's official CLI sign-in flow so you can connect or switch your own accounts. **Always on top** keeps the dashboard above other windows, and your window position, size, theme, card order, hidden cards, and refresh interval are remembered across restarts.

When a system tray backend is detected (built-in on Windows; optional `pip install pystray pillow` on macOS/Linux), closing the window hides it to the tray/menu bar so background quota checks and alerts keep running. Left-click the tray icon to show/hide, hover to see peak usage, or right-click for **Refresh now** / **Quit** (`Ctrl+Q`).

Codex is detected via `codex` / `codex.exe` on PATH or standard user npm/Homebrew locations. Claude Code (`claude`) and Antigravity (`agy`) use `/usage` through the installed CLIs. Each source works independently. An unavailable source displays its last successful reading as **Stale** when available. The widget uses the clients' existing sign-ins and stores only alert rules, theme preference, and deduplication state.

## Alerts

Open **Alerts** → **Thresholds**, choose a quota window, enable its alert, set a threshold from 1 to 100 percent used, and click **Save window**. Each window is configured independently and starts with alerts off.

Open **Alerts** → **Channels** to configure where notifications are delivered:
- **Desktop** (enabled by default: Windows shell, macOS Notification Center via `osascript`, or Linux `notify-send`)
- **Email (SMTP)** (STARTTLS / SSL, e.g. Gmail App Password or any SMTP server)
- **Telegram** (Bot token + Chat ID)
- **WhatsApp (Twilio)** and **SMS (Twilio)** (Twilio Account SID, Auth token, From / To numbers)
- **Webhook (HTTP POST)** (generic JSON `{app, title, message}` for ntfy, CallMeBot, Slack, Discord, or custom gateways)

**Test notification** / **Test channel** sends a test alert right away.

An alert fires on the first fresh reading at or above the threshold and repeats only after a reset. When a reset time is unavailable, an observed zero usage rearms the rule. This can miss a reset between checks. Claude reset dates use the time zone reported by Claude (falling back to the local system time zone if `tzdata` is not installed).

Settings are stored locally in:
- **Windows:** `%LOCALAPPDATA%\AgentQuotas\` (`alerts.json`, `channels.json`, `preferences.json`)
- **macOS:** `~/Library/Application Support/AgentQuotas/`
- **Linux:** `~/.config/AgentQuotas/` (or `$XDG_CONFIG_HOME/AgentQuotas/`)

Alerts work while the widget is open or minimized. Closing it ends the checks.

## Command line

```powershell
python quota_widget.py --snapshot
python -B -m unittest -v
```

The snapshot returns exit code 1 if any source fails and still prints readings from the sources that responded.
