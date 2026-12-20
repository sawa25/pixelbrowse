# pixelbrowse — управление браузером через CDP (глобальный инструмент)

Один инструмент для всех проектов: отладочные Chrome (порт 9223) и Яндекс Браузеры (порт 9222 — чистый профиль, порт 9224 — клон штатного профиля),
в которых пользователь логинится сам, а LLM-агент управляет залогиненными вкладками —
через MCP (playwright / chrome-devtools) или через CDP-скрипты. **Основная инструкция —
[`doc/browser_control_brief.md`](doc/browser_control_brief.md)** (читать первой: выбор
инструмента, железные правила, каталог граблей, правила Яндекс:9222).

## Быстрый старт

```bash
export PIXELBROWSE_ROOT=${PIXELBROWSE_ROOT:-/home/sawa/GitHub/tools/pixelbrowse}

chrome9223      # Google Chrome   :9223, профиль ~/.config/pixelrag-chrome-cdp
yandex9222      # Яндекс Браузер  :9222, профиль ~/.config/pixelrag-yandex-cdp
yandex9224      # Яндекс Браузер  :9224, профиль ~/.config/yandex9224-cdp (клон штатного)
                # все три идемпотентны; основные браузеры пользователя не трогают

curl -s http://localhost:9223/json/version    # проверка Chrome
curl -s http://localhost:9222/json/version    # проверка Яндекса :9222
curl -s http://localhost:9224/json/version    # проверка Яндекса :9224
```

В командах CDP-скриптов указывается **имя браузера, не порт**: `--browser chrome|yandex|yandex9224`.
Дальше — логин пользователя в открывшемся окне, после чего работает агент.

## Состав

| Путь | Назначение |
|---|---|
| `start-chrome-cdp.sh` / `start-yandex-cdp.sh` / `start-yandex9224-cdp.sh` | лаунчеры (отдельный профиль, идемпотентно; Яндекс — с замком от гонки двойного старта) |
| `bin/chrome9223`, `bin/yandex9222`, `bin/yandex9224` | команды-шорткаты над лаунчерами |
| `bin/mcp-attach` | MCP-обёртка (одна реализация; режим — по имени вызова: `mcp-{playwright,devtools}-attach[-yandex|-yandex9224]`) |
| `install.sh` | ставит симлинки `bin/*` в `~/.local/bin` (идемпотентно, старые файлы → `*.bak-<дата>`) |
| `pixelbrowse_browsers.py` | имя браузера → CDP URL (`yandex`→9222, `yandex9224`→9224, `chrome`→9223; env `MT_CDP_URL` — удалённый стенд) |
| `cdp-screenshot-tab.py` | скриншот открытой вкладки (тайлами; опционально `--expand-scroll` для SPA-контейнеров, `--wait-stable`, `--lazy-scroll`, `--css`, `--width`, `--stitch`) |
| `pixelbrowse_design_qa.py`, `design_qa_collect.js`, `bin/pixelbrowse-design-qa` | рендер-аудит живого UI по WCAG 2.2 AA прямо поверх CDP-вкладки (реальный контраст, размеры таргетов, обрезка текста, реальный проход `Tab`-фокуса, reflow 320 px, waivers) |
| `verified_loop.py` | возобновляемый JSON-контроллер `execute → verify → retry(≤N) → escalate` для идемпотентных браузерных батчей (бриф R4) |
| `mt_navigate.py` | click / click-text / eval / scroll / info на открытой вкладке |
| `cdp-set-input-file.py` | подставить локальный файл в `<input type=file>` (без лимита 50 МБ) |
| `dialog_guard.py` | фоновый страж нативных `alert/confirm/prompt` вкладки (страница не зависает; `--prompt-text`, журнал) — бриф B9 |
| `cdp_events.py` | фоновый сборщик консоли (error/warn/исключения/Log) и сети (≥400, обрывы) вкладки в JSONL — замена MCP chrome-devtools |
| `cdp_spa.py` | CDP-обёртка для SPA (trusted-клики/ввод, poll, API из контекста страницы); браузер — env `PIXELBROWSE_BROWSER=chrome\|yandex\|yandex9224` |
| `pixelbrowse_eyes.py`, `bin/pixelbrowse-eyes` | **необязательный** слой «глаза» (Jev): рейтинг кандидатов по цели, поиск элемента по описанию, проверка результата; кадры маскируются по DOM (см. ниже) |
| `tests/` | `pytest tests` — unit-тесты (`pixelbrowse-eyes`, `design-qa`, `cdp-screenshot-tab`, `verified_loop`); `PIXELBROWSE_LIVE=1 pytest tests/test_eyes_live.py` — живой прогон в Chrome:9223 |
| `browser_cases/` | доменные кейсы (по протоколу брифа §7): `mytracker_cabinet.md` |
| `doc/browser_control_brief.md` | основная инструкция для агента |

## Рендер-аудит живого UI (`pixelbrowse-design-qa`)

Измеряет **фактически отрендеренную страницу** прямо в залогиненной вкладке по CDP (без запуска отдельного Playwright): композитный контраст текста (1.4.3), размеры интерактивных таргетов `<24×24 px` (2.5.8), доступные имена (4.1.2), реальный клавиатурный проход `Tab` для видимости и неперекрытия фокуса (2.1.1 / 2.4.7 / 2.4.11), обрезку текста и reflow на `320 px` (1.4.10). Коды выхода: `0` CLEAN, `2` FINDINGS, `4` BLOCKED (есть BLOCKER), `3` ошибка.

```bash
pixelbrowse-design-qa --browser chrome --tab 127.0.0.1:8001                  # аудит + реальный Tab-проход
pixelbrowse-design-qa --browser chrome --tab 127.0.0.1:8001 --reflow --json  # + проверка reflow 320px
pixelbrowse-design-qa --browser chrome --tab my-app --no-tab-pass --save-snapshot /tmp/snap.json
pixelbrowse-design-qa --snapshot /tmp/snap.json --waivers waivers.csv        # оффлайн-аудит с исключениями
```

## Необязательный слой «глаза» (Jev)

Когда DOM не подсказывает, что нажать (меню без доступных подписей, иконки, «та ли страница
открылась»), `pixelbrowse-eyes` просит у Jev (TypeSafe System One) **суждение** по кадру; действие
всегда делает DOM (координаты из `getBoundingClientRect`, hit-test перед кликом, проверка эффекта).

```bash
pixelbrowse-eyes status                                              # ключ Jev, маска, доступность
pixelbrowse-eyes --browser yandex --tab tracker.my.com frame         # что именно уйдёт в Jev (кадр с маской)
pixelbrowse-eyes --browser yandex --tab tracker.my.com click "open the devices report" --dry-run
pixelbrowse-eyes --browser yandex --tab tracker.my.com ground "the Export button" --no-click
```

- **Затвор по ключу.** Слой работает только при валидном ключе (проверка минимальным запросом,
  кэш 6 ч): нет ключа / 401 / сервер недоступен ⇒ «глаза выключены», код 3. Остальной pixelbrowse
  от Jev не зависит.
- **Маска кадров — по умолчанию ВКЛЮЧЕНА при валидном ключе** (`--mask auto|on|off`, env
  `PIXELBROWSE_MASK`). В Jev уходит копия скриншота, где по DOM закрашены: пароли и поля
  email/tel/карт/OTP; любой текст, похожий на email, телефон, карту, длинное число или токен;
  кросс-доменные iframe; `[data-pixelbrowse-mask]`, `.pixelbrowse-mask` и селекторы из
  `PIXELBROWSE_MASK_SELECTORS` (через запятую). Подписи, идущие в вопросы, чистятся теми же
  шаблонами. Маску построить не удалось ⇒ кадр не отправляется. Ограничения: закрытые shadow root
  и текст внутри canvas маской не покрываются — такие страницы запускать с `--scope` и
  `[data-pixelbrowse-mask]`/`PIXELBROWSE_MASK_SELECTORS` на нужных блоках.
- **Затворы действий:** порог уверенности (0.45) и отрыв от второго кандидата (0.08); подписи
  «удалить/выйти/оплатить/…» не кликаются без `--allow-destructive`; `--dry-run`; бюджет запросов
  (`--max-calls`, `PIXELBROWSE_EYES_MAX_CALLS`, по умолчанию 60).
- **Журнал:** `/tmp/pixelbrowse_eyes/<время>/events.jsonl` + замаскированные кадры (ровно то, что
  ушло в Jev). Ключа и query-части URL в журнале нет.
- **Ключ и прокси** — в `~/.config/jev/.env` (права 600; `TYPESAFE_API_KEY`, при необходимости
  `TYPESAFE_PROXY`), либо в окружении. Клиент Jev — общий пакет
  [`/home/sawa/GitHub/tools/jev-core`](../jev-core/README.md) (его же использует агент Мозаики).

## Cursor MCP

В `~/.cursor/mcp.json` зарегистрированы серверы, подключённые к отладочным браузерам:
`playwright` / `chrome-devtools` (Chrome:9223), `playwright-yandex` / `chrome-devtools-yandex`
(Яндекс:9222) и `playwright-yandex9224` / `chrome-devtools-yandex9224` (Яндекс:9224). Обёртки сами поднимают браузер, если порт мёртв (`PIXELBROWSE_AUTOSTART=0` —
отключить). Подробности — brief §1.3.

## Зависимости

`python3` с `websockets` (CDP-скрипты) и `websocket-client` (`cdp_spa.py`); для слоя «глаза» —
`pillow`, `requests` и пакет `jev-core` (`bash ../jev-core/install.sh`); `curl`, `flock`;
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
