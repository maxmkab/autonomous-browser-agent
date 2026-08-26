#!/usr/bin/env bash
# Шаг 4: сборка образа и запуск демона на VPS с монтированием state.
# Запускать на сервере из каталога проекта:  ./scripts/deploy-vps.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/browser-agent}"
IMAGE="${IMAGE:-browser-agent}"
NAME="${NAME:-browser-agent}"
SHM="${SHM:-1g}"

command -v docker >/dev/null || { echo "Docker не найден"; exit 1; }

if [ "$(pwd)" != "$APP_DIR" ]; then
  echo "Перехожу в $APP_DIR"
  mkdir -p "$APP_DIR"
  cd "$APP_DIR"
fi

mkdir -p "$APP_DIR/state"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "!! Создан .env — впиши ключ LLM и запусти скрипт снова"
  exit 1
fi

if [ ! -f state/storage_state.json ]; then
  echo "i Сессий нет (state/storage_state.json). Для сайтов с логином сначала локально:"
  echo "    HEADLESS=false python main.py login --url https://site.ru/login"
  echo "    scp state/storage_state.json root@SERVER:$APP_DIR/state/"
fi

echo "== Сборка образа $IMAGE =="
docker build -t "$IMAGE" .

echo "== Перезапуск контейнера $NAME =="
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" \
  --restart unless-stopped \
  --shm-size="$SHM" \
  --env-file .env \
  -v "$APP_DIR/state:/app/state" \
  "$IMAGE"

sleep 5

echo
echo "== Статус =="
docker ps --filter "name=$NAME" --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'

echo
echo "== Smoke-test внутри контейнера (headless Chromium) =="
if docker exec "$NAME" python main.py snapshot --url https://example.com >/tmp/smoke.txt 2>&1; then
  tail -3 /tmp/smoke.txt
  echo "OK: Chromium в контейнере работает"
else
  echo "!! Smoke-test не прошёл:"
  tail -20 /tmp/smoke.txt
  echo "   Частая причина — малый /dev/shm. Перезапусти с SHM=2g ./scripts/deploy-vps.sh"
  exit 1
fi

echo
echo "== Логи демона =="
docker logs --tail 20 "$NAME"

echo
echo "Задачи ставь строками JSONL в $APP_DIR/state/tasks.jsonl, результаты — state/results.jsonl"
echo "Разовая задача: docker exec -it $NAME python main.py run --task '...' --url https://..."
