"""
MCP-сервер поверх агента: любой MCP-клиент (Claude Code, Cursor, свой оркестратор)
получает управление браузером через структурные снимки страницы — без скриншотов.

Запуск (stdio):  python mcp_server.py
С реальным Chrome:  CDP_URL=http://127.0.0.1:9222 python mcp_server.py

Сессия браузера живёт между вызовами инструментов, поэтому клиент может вести
многошаговый сценарий: browser_open -> browser_snapshot -> browser_click -> browser_snapshot ...
"""

from __future__ import annotations

import asyncio
import json
import os

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from agent import BrowserAgent
from browser import BrowserConfig, BrowserSession
from llm import Planner

load_dotenv()

mcp = FastMCP("browser-agent")

_session: BrowserSession | None = None
_lock = asyncio.Lock()


async def _get() -> BrowserSession:
    global _session
    async with _lock:
        if _session is None or _session.page is None or _session.page.is_closed():
            _session = await BrowserSession(BrowserConfig()).start()
        return _session


@mcp.tool()
async def browser_open(url: str) -> str:
    """Открыть URL в управляемом браузере."""
    s = await _get()
    await s.page.goto(url, wait_until="domcontentloaded")
    return f"OK, текущий URL: {s.page.url}"


@mcp.tool()
async def browser_snapshot(max_text: int = 3000) -> str:
    """Структурный снимок страницы: строки 'ref | role | "name" | состояния' плюс текст.
    Используй ref из этого снимка в browser_click / browser_type. Скриншоты не нужны."""
    s = await _get()
    snap = await s.observe()
    return snap.to_prompt(max_text=max_text)


@mcp.tool()
async def browser_click(ref: str) -> str:
    """Клик по элементу с указанным ref из последнего снимка."""
    s = await _get()
    return await s.execute({"action": "click", "ref": ref})


@mcp.tool()
async def browser_type(ref: str, text: str, press_enter: bool = False, clear: bool = True) -> str:
    """Ввести текст в поле с указанным ref."""
    s = await _get()
    return await s.execute(
        {"action": "type", "ref": ref, "text": text, "press_enter": press_enter, "clear": clear}
    )


@mcp.tool()
async def browser_select(ref: str, label: str) -> str:
    """Выбрать опцию в select по видимому тексту."""
    s = await _get()
    return await s.execute({"action": "select", "ref": ref, "label": label})


@mcp.tool()
async def browser_check(ref: str, checked: bool = True) -> str:
    """Отметить/снять чекбокс или радиокнопку."""
    s = await _get()
    return await s.execute({"action": "check", "ref": ref, "checked": checked})


@mcp.tool()
async def browser_scroll(dy: int = 900) -> str:
    """Прокрутить страницу на dy пикселей (отрицательное значение — вверх)."""
    s = await _get()
    return await s.execute({"action": "scroll", "dy": dy})


@mcp.tool()
async def browser_press(key: str) -> str:
    """Нажать клавишу (Enter, Escape, Tab, PageDown и т.д.)."""
    s = await _get()
    return await s.execute({"action": "press", "key": key})


@mcp.tool()
async def browser_back() -> str:
    """Вернуться на предыдущую страницу."""
    s = await _get()
    return await s.execute({"action": "back"})


@mcp.tool()
async def browser_tabs(action: str = "list", index: int = 0, url: str = "") -> str:
    """Работа с вкладками: action = list | new | switch."""
    s = await _get()
    if action == "list":
        return json.dumps([p.url for p in s.context.pages], ensure_ascii=False)
    if action == "new":
        return await s.execute({"action": "new_tab", "url": url or None})
    return await s.execute({"action": "switch_tab", "index": index})


@mcp.tool()
async def browser_save_session() -> str:
    """Сохранить cookies/localStorage в storage_state.json для переноса на сервер."""
    s = await _get()
    await s.save_state()
    return "Сессия сохранена"


@mcp.tool()
async def browser_run_task(task: str, url: str = "") -> str:
    """Полностью автономный режим: агент сам выполняет задачу в отдельной сессии
    и возвращает JSON-отчёт (success, result, extracted, history, токены)."""
    agent = BrowserAgent(session=BrowserSession(BrowserConfig()), planner=Planner())
    report = await agent.run(task, start_url=url or None)
    return report.to_json()


@mcp.tool()
async def browser_close() -> str:
    """Закрыть браузерную сессию MCP-сервера."""
    global _session
    if _session is not None:
        await _session.stop()
        _session = None
    return "Закрыто"


if __name__ == "__main__":
    os.makedirs("state", exist_ok=True)
    mcp.run()
