#!/usr/bin/env bash
# Шаги 1-3 одной командой: установка -> проверка снимка -> прогон headful и headless.
#
# Использование:
#   ./scripts/bootstrap.sh                                  # только установка + снимок example.com
#   ./scripts/bootstrap.sh https://site.ru                   # снимок своего сайта
#   ./scripts/bootstrap.sh https://site.ru "Задача..."      # + сравнение headful/headless
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"
URL="${1:-https://example.com}"
TASK="${2:-}"

echo "== Шаг 1: зависимости и Chromium =="
if [ ! -d .venv ]; then "$PY" -m venv .venv; fi
# shellcheck disable=SC1091
. .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
playwright install chromium
mkdir -p state

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Создан .env из шаблона."
fi

if ! grep -Eq '^ANTHROPIC_API_KEY=.+' .env && ! grep -Eq '^OPENAI_API_KEY=.+' .env; then
  echo
  echo "!! В .env не заполнен ключ (ANTHROPIC_API_KEY или OPENAI_API_KEY)."
  echo "   Команда snapshot работает и без ключа, а run — нет."
  echo
fi

echo
echo "== Шаг 2: снимок страницы (без затрат на LLM) =="
HEADLESS=true python main.py snapshot --url "$URL"
echo "Полный снимок сохранён в state/last_snapshot.txt"

if [ -z "$TASK" ]; then
  echo
  echo "Готово. Для шага 3 передай задачу вторым аргументом:"
  echo "  ./scripts/bootstrap.sh \"$URL\" \"Найди цены и извлеки тарифы через extract\""
  exit 0
fi

echo
echo "== Шаг 3a: прогон с видимым браузером (HEADLESS=false) =="
HEADLESS=false python main.py run --task "$TASK" --url "$URL" --json state/report_headful.json || true

echo
echo "== Шаг 3b: та же задача headless (HEADLESS=true) =="
HEADLESS=true python main.py run --task "$TASK" --url "$URL" --json state/report_headless.json || true

echo
echo "== Сравнение результатов =="
python - <<'PYEOF'
import json
import pathlib

rows = []
for mode in ("headful", "headless"):
    p = pathlib.Path(f"state/report_{mode}.json")
    if not p.exists():
        rows.append((mode, "нет отчёта", "-", "-", "-"))
        continue
    d = json.loads(p.read_text(encoding="utf-8"))
    rows.append(
        (
            mode,
            "success" if d.get("success") else "fail",
            d.get("steps"),
            f'{d.get("tokens_in", 0)}/{d.get("tokens_out", 0)}',
            ", ".join((d.get("extracted") or {}).keys()) or "-",
        )
    )

print(f'{"режим":<10}{"итог":<12}{"шагов":<8}{"токены":<14}extracted')
for r in rows:
    print(f"{r[0]:<10}{r[1]:<12}{str(r[2]):<8}{str(r[3]):<14}{r[4]}")

if len(rows) == 2 and rows[0][1] != rows[1][1]:
    print("\n!! Результаты расходятся — разница рендеринга headful/headless.")
    print("   Сравни state/report_headful.json и state/report_headless.json (поле history)")
    print("   и проверь: lazy-load, cookie-баннеры, антибот-защиту. До деплоя на VPS не выкатывать.")
else:
    print("\nОК: поведение совпадает, можно деплоить: scripts/deploy-vps.sh")
PYEOF
