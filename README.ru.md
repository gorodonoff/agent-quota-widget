# Agent Quotas

[English documentation](README.md)

Компактный кроссплатформенный виджет (Windows 11, macOS, Linux) для мониторинга квот **Codex**, **Claude Code** и **Google Antigravity**. Для каждого окна отображаются процент израсходованной квоты и время сброса в едином 24-часовом формате (`Today, 17:00`, `Tomorrow, 09:00`, `8 Dec, 01:00`). У Antigravity блоки Gemini и сторонних моделей Claude/GPT показаны отдельно, а во всех карточках соблюдается единый порядок окон — от короткого (5-часового / текущей сессии) к недельному. Виджет отслеживает лимиты подписок; баланс и стоимость дополнительных AI Credits находятся за его пределами.

![Дашборд Agent Quotas с демоданными](docs/dashboard.png)

В карточках показаны компактные индикаторы с процентом внутри шкалы, время сброса и свежесть данных. При 80% шкала становится янтарной, при 95% — красной (независимо от порогов уведомлений). В шапке можно переключать **Light** и **Dark** темы, менять порядок карточек (фиксированной ширины, свободно перестраиваются в сетку до 8 колонок при изменении ширины окна) и включать/выключать отдельные модели через меню **Cards**.

## Нативное приложение на Rust (v2 — рекомендуется)

Основная версия приложения — автономный нативный бинарник на Rust (`agent-quota-widget`) с системным треем (`tray-icon`), безконсольным запуском на Windows и дашбордом на `iced` (`tiny-skia`), открываемым по требованию. Использует ту же папку конфигурации и формат JSON (`alerts.json`, `channels.json`, `preferences.json`, `last_readings.json`), что и Python-версия.

### Скачивание или сборка

1. Войдите в официальные CLI (`codex`, `claude`, `agy`) для нужных подписок.
2. Скачайте готовый архив из **GitHub Releases** (или артефактов GitHub Actions CI для Windows, macOS и Linux) **либо** соберите из исходников через Rust (`cargo`):

   ```powershell
   cargo build --release
   ```

   На Linux перед сборкой установите зависимости трея и GUI (`libgtk-3-dev`, `libayatana-appindicator3-dev`, `libxdo-dev`, `libxkbcommon-dev`, `pkg-config`).

3. Варианты запуска:
   - **Трей + дашборд (по умолчанию, на Windows без окна консоли):** `agent-quota-widget` (`./target/release/agent-quota-widget`)
   - **Создать нативный ярлык с иконкой в Пуск / Док / Меню приложений:** `agent-quota-widget --install-shortcut` (на Windows можно добавить `--desktop` для ярлыка на Рабочем столе)
   - **Только фоновый трей (открывать окно позже из трея):** `agent-quota-widget --tray`
   - **Открыть окно дашборда напрямую:** `agent-quota-widget --gui`
   - **Разовый CLI-снимок квот:** `agent-quota-widget --snapshot`
   - **Отправить тестовое уведомление по включённым каналам:** `agent-quota-widget --test-notify`
   - **Версия / справка:** `agent-quota-widget --version` / `agent-quota-widget --help`

### Поведение и системный трей

- **Обновление и сохранение состояния:** кнопка **Refresh** обновляет квоты сразу, а фоновый трей проверяет их автоматически (по умолчанию каждые 3 минуты; интервал от 1 до 1440 минут задаётся в нижней панели). Размер и положение окна, тема, порядок/видимость карточек и интервал обновления сохраняются между запусками.
- **Аккаунты:** кнопка **Accounts** (и **Sign in** на недоступной карточке) запускает официальный CLI-вход нужного провайдера в терминале.
- **Системный трей:** закрытие окна дашборда оставляет нативный трей в фоне, чтобы мониторинг и алерты продолжали работать. Левый клик по значку открывает окно, наведение показывает текущие проценты, а правый клик открывает меню (**Open Dashboard**, **Refresh now**, **Test notification**, **Open config folder**, **Quit**).

## Python-версия (альтернатива / fallback)

Исходная версия на Python + Tkinter сохранена в репозитории:

1. Установите Python 3.10+ с Tk и войдите в нужные CLI.
2. Запуск:
   - **Windows:** дважды нажмите **Agent Quotas.pyw** (без консоли) или **Open Agent Quotas.cmd**
   - **macOS / Linux:** запустите `./open-agent-quotas.sh`
   - **Ярлык:** `python quota_widget.py --install-shortcut` (`--desktop` опционально на Windows)
   - **CLI / Тесты:** `python quota_widget.py --snapshot` и `python -B -m unittest -v`

## Провайдеры

Виджет использует текущие входы в CLI. Codex определяется по `codex` / `codex.exe` в `PATH` или стандартных путях npm / Homebrew. Для Claude Code и Antigravity нужны команды `claude` и `agy` в `PATH`. При ошибке источник помечает последнее успешное чтение как **Stale**, если оно есть.

## Уведомления и каналы доставки

В **Alerts** → **Thresholds** выберите окно квоты, включите уведомление, задайте порог от 1 до 100 процентов использования и нажмите **Save window**. Настройки независимы для каждого окна, по умолчанию уведомления выключены.

Во вкладке **Alerts** → **Channels** настраиваются каналы доставки:
- **Desktop** (включён по умолчанию: Windows, macOS через `osascript`, Linux через `notify-send`)
- **Email (SMTP)** (STARTTLS / SSL, подходит для Gmail App Password или любого SMTP)
- **Telegram** (Bot token + Chat ID)
- **WhatsApp (Twilio)** и **SMS (Twilio)** (Account SID, Auth token, номера From / To)
- **Webhook (HTTP POST)** (отправляет JSON `{app, title, message}` — работает с ntfy, CallMeBot, Slack, Discord и любыми шлюзами)

Кнопки **Test notification** / **Test channel** отправляют пробное уведомление сразу.

Уведомление срабатывает на первом свежем замере, достигшем порога, и повторяется только после сброса. Если время сброса неизвестно, повторное срабатывание становится возможным после свежего замера с нулевым использованием.

Настройки (`alerts.json`, `channels.json`, `preferences.json`, `last_readings.json`) хранятся локально в:
- **Windows:** `%LOCALAPPDATA%\AgentQuotas\`
- **macOS:** `~/Library/Application Support/AgentQuotas/`
- **Linux:** `~/.config/AgentQuotas/` (или `$XDG_CONFIG_HOME/AgentQuotas/`)

## Разработка и тесты

```powershell
cargo test
cargo build --release
python -B -m unittest -v
```

Команда `--snapshot` выводит данные ответивших источников и завершается с кодом 1, если хотя бы один источник недоступен.

## Лицензия

Лицензия MIT — см. [LICENSE](LICENSE).
