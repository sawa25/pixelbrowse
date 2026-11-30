# pixelbrowse — управление браузером через CDP (глобальный инструмент)

Один инструмент для всех проектов: отладочные Chrome (порт 9223) и Яндекс Браузер (порт 9222),
в которых пользователь логинится сам, а LLM-агент управляет залогиненными вкладками —
через MCP (playwright / chrome-devtools) или через CDP-скрипты. **Основная инструкция —
[`doc/browser_control_brief.md`](doc/browser_control_brief.md)** (читать первой: выбор
инструмента, железные правила, каталог граблей, правила Яндекс:9222).

## Быстрый старт

```bash
export PIXELBROWSE_ROOT=${PIXELBROWSE_ROOT:-/home/sawa/GitHub/tools/pixelbrowse}

chrome9223      # Google Chrome   :9223, профиль ~/.config/pixelrag-chrome-cdp
yandex9222      # Яндекс Браузер  :9222, профиль ~/.config/pixelrag-yandex-cdp
                # оба идемпотентны; основные браузеры пользователя не трогают

curl -s http://localhost:9223/json/version    # проверка Chrome
curl -s http://localhost:9222/json/version    # проверка Яндекса
```

В командах CDP-скриптов указывается **имя браузера, не порт**: `--browser chrome|yandex`.
Дальше — логин пользователя в открывшемся окне, после чего работает агент.

## Состав

| Путь | Назначение |
|---|---|
| `start-chrome-cdp.sh` / `start-yandex-cdp.sh` | лаунчеры (отдельный профиль, идемпотентно; Яндекс — с замком от гонки двойного старта) |
| `bin/chrome9223`, `bin/yandex9222` | команды-шорткаты над лаунчерами |
| `bin/mcp-attach` | MCP-обёртка (одна реализация; режим — по имени вызова: `mcp-{playwright,devtools}-attach[-yandex]`) |
| `install.sh` | ставит симлинки `bin/*` в `~/.local/bin` (идемпотентно, старые файлы → `*.bak-<дата>`) |
| `pixelbrowse_browsers.py` | имя браузера → CDP URL (`yandex`→9222, `chrome`→9223; env `MT_CDP_URL` — удалённый стенд) |
| `cdp-screenshot-tab.py` | тихий скриншот уже открытой вкладки (тайлами) |
| `mt_navigate.py` | click / click-text / eval / scroll / info на открытой вкладке |
| `cdp-set-input-file.py` | подставить локальный файл в `<input type=file>` (без лимита 50 МБ) |
| `cdp_spa.py` | CDP-обёртка для SPA (trusted-клики/ввод, poll, API из контекста страницы); браузер — env `PIXELBROWSE_BROWSER=chrome\|yandex` |
| `doc/browser_control_brief.md` | основная инструкция для агента |

## Cursor MCP

В `~/.cursor/mcp.json` зарегистрированы серверы, подключённые к отладочным браузерам:
`playwright` / `chrome-devtools` (Chrome:9223) и `playwright-yandex` / `chrome-devtools-yandex`
(Яндекс:9222). Обёртки сами поднимают браузер, если порт мёртв (`PIXELBROWSE_AUTOSTART=0` —
отключить). Подробности — brief §1.3.

## Зависимости

`python3` с `websockets` (CDP-скрипты) и `websocket-client` (`cdp_spa.py`); `curl`, `flock`;
Node из nvm для MCP-обёрток (путь — переменная `NODE_DIR` в `bin/mcp-attach`);
Google Chrome (`/usr/bin/google-chrome-stable`) и Яндекс Браузер из `.deb` (`/opt/yandex/browser/`).

## Кто использует (при переносе/переименовании инструмента править эти места)

- `vca-platform`: `CLAUDE.md`, `.cursor/rules/p0.mdc`, `.cursor/skills/pixelbrowse/SKILL.md`,
  `.claude/commands/pixelbrowse.md`, `doc/instr/{refac_FULL_TEST2,cdp_spa_case_yaga,DEMO-READINESS-TEST,uihard-manual-check,vnc_console_typing}.md`
- `oura`: `CLAUDE.md`, `doc/instr/oura-browser.md`, `.claude/commands/pixelbrowse.md`, `start-chrome-cdp.sh`
- глобальные: `~/.hermes/skills/pixelbrowse/SKILL.md`, `~/.cursor/mcp.json`,
  `~/.claude/pixelrag-ops.md` и `~/.claude-glm/pixelrag-ops.md`
- **не потребители** (замороженные копии): `~/speedlim_work`, `~/namelm_work`;
  `/home/sawa/GitHub/pixelrag` — исходник апстрима (форк PixelRAG, `pixelshot`), своя копия
  скриптов в нём **не канон** (нет `MT_CDP_URL`, `cdp_spa.py`; старый опасный `start-yandex-cdp.sh`).

## История

До 2026-11-30 скрипты жили в двух расходящихся копиях: `pixelrag` (исходник) и
`vca-platform/tools/dev/pixelbrowse/` (доработанная вендорная копия). Теперь единственный канон —
этот каталог. История вендорной копии осталась в git `vca-platform`
(`git log -- tools/dev/pixelbrowse`).
