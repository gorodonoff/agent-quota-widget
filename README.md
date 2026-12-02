# Agent Quotas for Windows

[Русская инструкция](README.ru.md)

A small desktop dashboard for **Codex**, **Claude Code**, and **Google Antigravity**. Each quota window displays its share **used** and its reset time when available. Antigravity shows the Gemini and third-party (Claude / GPT) groups separately, with the five-hour and weekly windows reported by the CLI. This dashboard tracks subscription quotas. Antigravity AI credit overages and charges are outside its scope.

![Agent Quotas dashboard with sample data](docs/dashboard.png)

Each card shows usage, the reset time, and source freshness. Meters turn amber at 80% and red at 95%. These highlights are independent of your notification thresholds.

## Run

1. Install Python 3.10+ with Tk and sign into the Windows CLI for each service you want to monitor.
2. Clone or download this repository and double-click **Open Agent Quotas.cmd**. You can also run `python quota_widget.py` from the project directory.
3. Use **Refresh** to check immediately or leave the window open for automatic checks every 15 minutes. **Always on top** keeps the dashboard above other windows.

Codex is detected as `codex.exe` on PATH or in its standard user npm installation. Claude Code (`claude`) and Antigravity (`agy`) use `/usage` through the installed CLIs. Each source works independently. An unavailable source displays its last successful reading as **Stale** when available. The widget uses the clients' existing sign-ins and stores only alert rules and deduplication state.

## Alerts

Open **Alerts…**, choose a quota window, enable its alert, set a threshold from 1 to 100 percent used, and click **Save window**. Each window is configured independently and starts with alerts off. **Test notification** sends a native Windows notification so you can check your Windows settings.

An alert fires on the first fresh reading at or above the threshold and repeats only after a reset. When a reset time is unavailable, an observed zero usage rearms the rule. This can miss a reset between checks. Claude reset dates use the time zone reported by Claude. If Windows Python lacks the IANA time zone database, install the optional `tzdata` package to enable timestamp-based rollover for those dates.

Rules are stored in `%LOCALAPPDATA%\AgentQuotas\alerts.json`. Alerts work while the widget is open or minimized. Closing it ends the checks. Windows controls whether and when banners appear.

## Command line

```powershell
python quota_widget.py --snapshot
python -B -m unittest -v
```

The snapshot returns exit code 1 if any source fails and still prints readings from the sources that responded.
