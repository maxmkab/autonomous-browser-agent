# Образ Playwright уже содержит Chromium и все системные зависимости —
# на headless-VPS это снимает боль с libnss3/libgbm/шрифтами.
#
# ВАЖНО: версия этого образа должна точно совпадать с версией пакета playwright
# в requirements.txt. Иначе pip подтянет более новый Playwright, который будет искать
# браузерные бинарники по другому пути и упадёт с ошибкой
# "Executable doesn't exist at /ms-playwright/chromium_headless_shell-...".
FROM mcr.microsoft.com/playwright/python:v1.62.0-jammy

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HEADLESS=true \
    BLOCK_MEDIA=true \
    TZ=Europe/Moscow

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Страховка: докачать ровно те бинарники, которые ждёт установленный playwright.
RUN python -m playwright install chromium

COPY snapshot.py browser.py llm.py agent.py main.py mcp_server.py ./
RUN mkdir -p /app/state

VOLUME ["/app/state"]

# По умолчанию — фоновый режим с файловой очередью задач.
CMD ["python", "main.py", "daemon", "--interval", "300"]
