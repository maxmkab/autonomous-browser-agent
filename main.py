"""
Точка входа: CLI + режим демона (очередь задач) + опциональный Telegram-контур.

Примеры:
  # локально, с видимым браузером
  HEADLESS=false python main.py run --task "Найди на example.com раздел цен и извлеки тарифы"

  # в своём реальном Chrome (сначала ./scripts/chrome-cdp.sh)
  CDP_URL=http://127.0.0.1:9222 python main.py run --task "..."

  # на VPS, headless
  python main.py run --task "..." --url https://... --json report.json

  # логин один раз руками, чтобы сохранить сессию для сервера
  HEADLESS=false python main.py login --url https://site.ru/login

  # демон: читает задачи из tasks.jsonl и пишет результаты в results.jsonl
  python main.py daemon --interval 300
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from agent import AgentReport, ApprovalGate, BrowserAgent
from browser import BrowserConfig, BrowserSession
from llm import Planner

load_dotenv()
Path("state").mkdir(exist_ok=True)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(os.getenv("LOG_FILE", "state/agent.log"), encoding="utf-8"),
    ],
)
log = logging.getLogger("main")

TASKS_FILE = Path(os.getenv("TASKS_FILE", "state/tasks.jsonl"))
RESULTS_FILE = Path(os.getenv("RESULTS_FILE", "state/results.jsonl"))


async def notify_telegram(text: str) -> None:
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return
    import httpx

    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
        )


async def telegram_approval(question: str, action: dict) -> bool:
    """Спрашивает подтверждение в Telegram и ждёт ответ 'да'/'yes' указанное время."""
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return False
    import httpx

    timeout_s = int(os.getenv("APPROVAL_TIMEOUT", "300"))
    async with httpx.AsyncClient(timeout=40) as client:
        await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": f"❗ Требуется подтверждение\n\n{question}\n\nОтветь: да / нет",
            },
        )
        offset, waited = None, 0
        while waited < timeout_s:
            r = await client.get(
                f"https://api.telegram.org/bot{token}/getUpdates",
                params={"timeout": 25, "offset": offset},
            )
            data = r.json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = (upd.get("message") or {}).get("text", "").strip().lower()
                if msg in ("да", "yes", "y", "ок", "ok"):
                    return True
                if msg in ("нет", "no", "n", "стоп"):
                    return False
            waited += 25
    return False


def build_agent(start_url: str | None = None) -> BrowserAgent:
    gate = ApprovalGate()
    if gate.mode in ("hook", "telegram"):
        gate.mode = "hook"
        gate.hook = telegram_approval
    return BrowserAgent(
        session=BrowserSession(BrowserConfig()),
        planner=Planner(),
        gate=gate,
        start_url=start_url,
    )


async def cmd_run(args) -> AgentReport:
    agent = build_agent(args.url)
    report = await agent.run(args.task, start_url=args.url)
    log.info(
        "ГОТОВО success=%s steps=%s %.1fs tokens=%s/%s",
        report.success,
        report.steps,
        report.seconds,
        report.tokens_in,
        report.tokens_out,
    )
    if args.json:
        Path(args.json).write_text(report.to_json(), encoding="utf-8")
    await notify_telegram(
        f'{"✅" if report.success else "⚠️"} Агент: {report.task[:120]}\n'
        f"Шагов: {report.steps}, {report.seconds}с, токенов: {report.tokens_in}/{report.tokens_out}\n\n"
        f"{report.result[:1200]}"
    )
    print(report.to_json())
    return report


async def cmd_login(args) -> None:
    """Ручной логин в headful-режиме: сохраняет cookies в storage_state.json,
    который затем копируется на VPS и переиспользуется headless-агентом."""
    os.environ["HEADLESS"] = "false"
    os.environ["BLOCK_MEDIA"] = "false"
    session = BrowserSession(BrowserConfig())
    await session.start()
    await session.page.goto(args.url, wait_until="domcontentloaded")
    print("Залогинься в открытом окне, затем нажми Enter здесь...")
    await asyncio.to_thread(input)
    await session.stop()
    print("Сессия сохранена. Скопируй state/storage_state.json на сервер.")


async def cmd_snapshot(args) -> None:
    """Диагностика: посмотреть, что именно видит модель. Полезно для отладки промпта."""
    session = BrowserSession(BrowserConfig())
    await session.start()
    await session.page.goto(args.url, wait_until="domcontentloaded")
    snap = await session.observe()
    text = snap.to_prompt()
    Path("state/last_snapshot.txt").write_text(text, encoding="utf-8")
    print(text[:6000])
    print(f"\n--- элементов: {len(snap.elements)}, символов: {len(text)} ---")
    await session.stop()


async def cmd_daemon(args) -> None:
    """Простейшая очередь на файлах: одна строка JSONL = одна задача."""
    TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TASKS_FILE.touch(exist_ok=True)
    processed: set[str] = set()
    while True:
        lines = [l for l in TASKS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
        for line in lines:
            try:
                job = json.loads(line)
            except json.JSONDecodeError:
                continue
            key = job.get("id") or line
            if key in processed:
                continue
            processed.add(key)
            log.info("новая задача: %s", job.get("task", "")[:120])
            agent = build_agent(job.get("url"))
            try:
                report = await agent.run(job["task"], start_url=job.get("url"))
                payload = {"id": key, **report.__dict__}
            except Exception as exc:  # noqa: BLE001
                log.exception("задача упала")
                payload = {"id": key, "success": False, "result": f"CRASH: {exc}"}
                await notify_telegram(
                    f"❌ Агент упал на задаче: {job.get('task', '')[:200]}\n{exc}"
                )
            with RESULTS_FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        await asyncio.sleep(args.interval)


def main() -> None:
    p = argparse.ArgumentParser(description="Автономный браузерный агент без скриншотов")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="выполнить одну задачу")
    r.add_argument("--task", required=True)
    r.add_argument("--url", default=None)
    r.add_argument("--json", default=None, help="куда сохранить отчёт")

    lg = sub.add_parser("login", help="ручной логин и сохранение сессии")
    lg.add_argument("--url", required=True)

    s = sub.add_parser("snapshot", help="показать снимок страницы, который получит LLM")
    s.add_argument("--url", required=True)

    d = sub.add_parser("daemon", help="фоновый режим с файловой очередью")
    d.add_argument("--interval", type=int, default=300)

    args = p.parse_args()
    handler = {"run": cmd_run, "login": cmd_login, "snapshot": cmd_snapshot, "daemon": cmd_daemon}
    asyncio.run(handler[args.cmd](args))


if __name__ == "__main__":
    main()
