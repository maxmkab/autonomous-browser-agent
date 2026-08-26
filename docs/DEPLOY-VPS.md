# Деплой на VPS (Ubuntu 24.04 + Docker)

Проверено на конфигурации: 4 vCPU / 8 GB RAM / NVMe, Ubuntu 24.04, Docker + n8n + PostgreSQL на том же сервере.
Агент живёт в отдельном контейнере и не конфликтует с существующими сервисами: порты не открываются, входящий трафик не нужен.

## Шаг 1. Подготовка каталога и кода

```bash
ssh root@YOUR_SERVER_IP

mkdir -p /opt/browser-agent && cd /opt/browser-agent
git clone https://github.com/maxmkab/autonomous-browser-agent.git .
mkdir -p state
cp .env.example .env
```

## Шаг 2. Ключи и настройки

```bash
nano /opt/browser-agent/.env
```

Минимальный рабочий набор для сервера:

```dotenv
LLM_PROVIDER=anthropic
LLM_MODEL=claude-sonnet-4-5
ANTHROPIC_API_KEY=sk-ant-...
HEADLESS=true
BLOCK_MEDIA=true
APPROVAL_MODE=telegram      # подтверждения приходят в Telegram, консоли на сервере нет
REQUIRE_APPROVAL=true
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
MAX_STEPS=40
MAX_SECONDS=600
```

Важно: на сервере `APPROVAL_MODE=console` бесполезен — демон зависнет в ожидании ввода.
Используй `telegram` (ответ «да» в чате), `auto` или `deny`.

## Шаг 3. Сборка и запуск

Скриптом (собирает, перезапускает, делает smoke-test):

```bash
cd /opt/browser-agent
chmod +x scripts/*.sh
./scripts/deploy-vps.sh
```

Или через compose:

```bash
cd /opt/browser-agent
docker compose up -d --build
docker compose logs -f --tail 50
```

Ручной вариант одной командой:

```bash
docker build -t browser-agent /opt/browser-agent
docker run -d --name browser-agent --restart unless-stopped \
  --shm-size=1g \
  --env-file /opt/browser-agent/.env \
  -v /opt/browser-agent/state:/app/state \
  browser-agent
```

`--shm-size=1g` обязателен. С дефолтными 64 МБ `/dev/shm` Chromium падает на тяжёлых страницах
с ошибкой вида `Target closed` / `Browser closed unexpectedly`. Если падения остались — `SHM=2g ./scripts/deploy-vps.sh`.

## Шаг 4. Перенос авторизации

Логиниться на сервере негде — браузер headless. Поэтому сессия готовится локально и копируется файлом:

```bash
# на локальной машине: откроется окно, залогинься, затем Enter в консоли
HEADLESS=false python main.py login --url https://site.ru/login

# перенос cookies + localStorage на сервер
scp state/storage_state.json root@YOUR_SERVER_IP:/opt/browser-agent/state/

# применить без пересборки образа
docker restart browser-agent
```

Файл лежит в смонтированном томе, поэтому пересобирать контейнер не нужно. Сессии с коротким TTL
придётся обновлять периодически; агент сам перезаписывает `storage_state.json` после каждого запуска.

## Шаг 5. Проверка

```bash
docker ps --filter name=browser-agent
docker exec browser-agent python main.py snapshot --url https://example.com | tail -5
docker logs --tail 50 browser-agent
```

Первая реальная задача:

```bash
docker exec -it browser-agent python main.py run \
  --task "Открой карточку товара, извлеки цену и наличие через extract" \
  --url https://site.ru/item/123 \
  --json state/report.json
```

## Шаг 6. Постановка задач и n8n

Демон каждые 300 секунд читает `state/tasks.jsonl` и пишет в `state/results.jsonl`.

```bash
echo '{"id":"price-1","task":"Извлеки цену и наличие через extract","url":"https://site.ru/item/123"}' \
  >> /opt/browser-agent/state/tasks.jsonl

tail -f /opt/browser-agent/state/results.jsonl
```

Для n8n на том же сервере: нода Execute Command с тем же `echo ... >> tasks.jsonl`, или Read Binary File
на `results.jsonl` в паре с Schedule Trigger. Если n8n запущен в контейнере, пробрось туда
тот же том: `-v /opt/browser-agent/state:/data/browser-agent`.

## Шаг 7. Обновление и бэкап

```bash
cd /opt/browser-agent
git pull
docker compose up -d --build      # или ./scripts/deploy-vps.sh

# бэкап состояния (сессии, очередь, результаты)
tar czf /root/browser-agent-state-$(date +%F).tar.gz -C /opt/browser-agent state
```

## Типовые проблемы

| Симптом | Причина | Решение |
|---|---|---|
| `Browser closed unexpectedly`, `Target closed` | малый `/dev/shm` | `--shm-size=1g`, при повторе `SHM=2g` |
| Демон виснет на задаче | `APPROVAL_MODE=console` без TTY | поставить `telegram` / `auto` / `deny` |
| Агент видит страницу логина | нет `state/storage_state.json` | повторить шаг 4 |
| `result` начинается с `BLOCKED` | антибот / CAPTCHA | добавить `PROXY=`, снизить частоту, либо гонять через локальный Chrome по CDP |
| В снимке нет нужных элементов | lazy-load / закрытый Shadow DOM | сначала `scroll`, проверить `python main.py snapshot` локально |
| Растёт расход токенов | большие страницы | уменьшить `HISTORY_WINDOW`, `MAX_STEPS`, держать `BLOCK_MEDIA=true` |
