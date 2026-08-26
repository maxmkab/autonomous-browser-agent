#!/usr/bin/env bash
# Запускает твой обычный Chrome с открытым CDP-портом, чтобы агент работал
# в реальном браузере с реальным профилем (лучший фингерпринт, живые сессии).
# Использование: ./scripts/chrome-cdp.sh [порт]
set -e
PORT="${1:-9222}"
PROFILE="${CHROME_AGENT_PROFILE:-$HOME/.chrome-agent-profile}"

case "$(uname -s)" in
  Darwin) CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" ;;
  *) CHROME="$(command -v google-chrome || command -v google-chrome-stable || command -v chromium)" ;;
esac

if [ -z "$CHROME" ]; then echo "Chrome не найден"; exit 1; fi
mkdir -p "$PROFILE"

echo "CDP: http://127.0.0.1:$PORT  профиль: $PROFILE"
echo "Дальше: CDP_URL=http://127.0.0.1:$PORT python main.py run --task '...'"
"$CHROME" \
  --remote-debugging-port="$PORT" \
  --user-data-dir="$PROFILE" \
  --no-first-run --no-default-browser-check \
  --disable-blink-features=AutomationControlled \
  "about:blank"
