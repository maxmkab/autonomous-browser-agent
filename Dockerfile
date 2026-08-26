# Официальный образ Playwright уже содержит Chromium и все системные зависимости —
# на headless-VPS это снимает всю боль с libnss3/libgbm/шрифтами.
FROM mcr.microsoft.com/playwright/python:v1.48.0-jammy

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HEADLESS=true \
    BLOCK_MEDIA=true \
    TZ=Europe/Moscow

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY snapshot.py browser.py llm.py agent.py main.py mcp_server.py ./
RUN mkdir -p /app/state

VOLUME ["/app/state"]

# По умолчанию — фоновый режим с файловой очередью задач.
CMD ["python", "main.py", "daemon", "--interval", "300"]
