"""
Браузерная сессия и детерминированный исполнитель действий.

Один и тот же код работает:
  - локально в headful-режиме  (HEADLESS=false) — для отладки;
  - на VPS в headless-режиме   (HEADLESS=true)  — для автономной работы 24/7;
  - в твоём реальном Chrome по CDP (CDP_URL=http://127.0.0.1:9222).

Сессии (cookies/localStorage) переносятся между средами через storage_state.json.
"""

from __future__ import annotations

import asyncio
import os
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from snapshot import PageSnapshot, take_snapshot

STORAGE_STATE = Path(os.getenv("STORAGE_STATE", "state/storage_state.json"))
DOWNLOADS_DIR = Path(os.getenv("DOWNLOADS_DIR", "state/downloads"))
TRACE_DIR = Path(os.getenv("TRACE_DIR", "state/traces"))

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
)

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-features=IsolateOrigins,site-per-process",
    "--no-sandbox",
    "--disable-dev-shm-usage",
]

_STEALTH_INIT = r"""
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['ru-RU', 'ru', 'en-US']});
Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});
window.chrome = window.chrome || {runtime: {}};
const origQuery = navigator.permissions.query;
navigator.permissions.query = (p) => (
  p && p.name === 'notifications'
    ? Promise.resolve({state: Notification.permission})
    : origQuery.call(navigator.permissions, p)
);
"""


class ActionError(RuntimeError):
    """Ошибка исполнения действия — возвращается модели как observation, а не роняет агента."""


@dataclass
class BrowserConfig:
    headless: bool = os.getenv("HEADLESS", "true").lower() == "true"
    slow_mo: int = int(os.getenv("SLOW_MO", "0"))
    proxy: str | None = os.getenv("PROXY") or None
    locale: str = os.getenv("LOCALE", "ru-RU")
    timezone: str = os.getenv("TIMEZONE", "Europe/Moscow")
    viewport_width: int = int(os.getenv("VIEWPORT_WIDTH", "1440"))
    viewport_height: int = int(os.getenv("VIEWPORT_HEIGHT", "900"))
    user_agent: str = os.getenv("USER_AGENT", DEFAULT_UA)
    action_timeout_ms: int = int(os.getenv("ACTION_TIMEOUT_MS", "15000"))
    nav_timeout_ms: int = int(os.getenv("NAV_TIMEOUT_MS", "45000"))
    human_delay: bool = os.getenv("HUMAN_DELAY", "true").lower() == "true"
    trace: bool = os.getenv("TRACE", "false").lower() == "true"
    cdp_url: str | None = os.getenv("CDP_URL") or None


class BrowserSession:
    def __init__(self, config: BrowserConfig | None = None) -> None:
        self.cfg = config or BrowserConfig()
        self._pw = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self.extracted: dict[str, Any] = {}

    async def start(self) -> "BrowserSession":
        STORAGE_STATE.parent.mkdir(parents=True, exist_ok=True)
        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

        self._pw = await async_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": self.cfg.headless,
            "args": LAUNCH_ARGS,
            "slow_mo": self.cfg.slow_mo,
        }
        if self.cfg.proxy:
            launch_kwargs["proxy"] = {"server": self.cfg.proxy}

        if self.cfg.cdp_url:
            self.browser = await self._pw.chromium.connect_over_cdp(self.cfg.cdp_url)
            self.context = (
                self.browser.contexts[0]
                if self.browser.contexts
                else await self.browser.new_context()
            )
        else:
            self.browser = await self._pw.chromium.launch(**launch_kwargs)
            self.context = await self.browser.new_context(
                storage_state=str(STORAGE_STATE) if STORAGE_STATE.exists() else None,
                locale=self.cfg.locale,
                timezone_id=self.cfg.timezone,
                user_agent=self.cfg.user_agent,
                viewport={"width": self.cfg.viewport_width, "height": self.cfg.viewport_height},
                accept_downloads=True,
            )
            await self.context.add_init_script(_STEALTH_INIT)

        self.context.set_default_timeout(self.cfg.action_timeout_ms)
        self.context.set_default_navigation_timeout(self.cfg.nav_timeout_ms)

        if self.cfg.trace:
            TRACE_DIR.mkdir(parents=True, exist_ok=True)
            await self.context.tracing.start(screenshots=False, snapshots=True, sources=False)

        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        if os.getenv("BLOCK_MEDIA", "true").lower() == "true":
            await self.context.route(
                "**/*",
                lambda route: asyncio.ensure_future(
                    route.abort()
                    if route.request.resource_type in ("image", "media", "font")
                    else route.continue_()
                ),
            )
        return self

    async def save_state(self) -> None:
        if self.context and not self.cfg.cdp_url:
            await self.context.storage_state(path=str(STORAGE_STATE))

    async def stop(self) -> None:
        try:
            await self.save_state()
            if self.cfg.trace and self.context:
                await self.context.tracing.stop(path=str(TRACE_DIR / "trace.zip"))
        finally:
            if self.browser:
                await self.browser.close()
            if self._pw:
                await self._pw.stop()

    async def observe(self) -> PageSnapshot:
        await self._settle()
        return await take_snapshot(self.page)

    async def _settle(self) -> None:
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        try:
            await self.page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass

    def _locator(self, ref: str):
        target = self.page
        if ref.startswith("f"):
            try:
                idx = int(ref.split("-", 1)[0][1:])
                target = self.page.frames[idx]
            except (ValueError, IndexError) as exc:
                raise ActionError(f"Фрейм для ref={ref} не найден: {exc}") from exc
        return target.locator(f'[data-agent-ref="{ref}"]').first

    async def _pause(self) -> None:
        if self.cfg.human_delay:
            await asyncio.sleep(max(0.12, random.gauss(0.45, 0.18)))

    async def execute(self, action: dict[str, Any]) -> str:
        """Исполняет одно действие и возвращает текстовый результат для истории агента."""
        kind = (action.get("action") or "").lower()
        handler = getattr(self, f"_do_{kind}", None)
        if handler is None:
            raise ActionError(f"Неизвестное действие: {kind}")
        result = await handler(action)
        await self._pause()
        return result

    async def _do_navigate(self, a: dict) -> str:
        url = a["url"]
        await self.page.goto(url, wait_until="domcontentloaded")
        return f"Переход выполнен: {self.page.url}"

    async def _do_click(self, a: dict) -> str:
        loc = self._locator(a["ref"])
        await loc.scroll_into_view_if_needed(timeout=5000)
        await loc.click(timeout=self.cfg.action_timeout_ms)
        return f'Клик по {a["ref"]} выполнен. URL: {self.page.url}'

    async def _do_type(self, a: dict) -> str:
        loc = self._locator(a["ref"])
        await loc.scroll_into_view_if_needed(timeout=5000)
        if a.get("clear", True):
            await loc.fill("")
        await loc.type(str(a["text"]), delay=random.randint(28, 85))
        if a.get("press_enter"):
            await loc.press("Enter")
            return f'Введён текст в {a["ref"]} и нажат Enter'
        return f'Введён текст в {a["ref"]}'

    async def _do_select(self, a: dict) -> str:
        loc = self._locator(a["ref"])
        await loc.select_option(label=a.get("label") or None, value=a.get("value") or None)
        return f'Выбрана опция в {a["ref"]}'

    async def _do_check(self, a: dict) -> str:
        loc = self._locator(a["ref"])
        await (loc.check() if a.get("checked", True) else loc.uncheck())
        return f'Чекбокс {a["ref"]} -> {a.get("checked", True)}'

    async def _do_press(self, a: dict) -> str:
        await self.page.keyboard.press(a["key"])
        return f'Нажата клавиша {a["key"]}'

    async def _do_scroll(self, a: dict) -> str:
        dy = int(a.get("dy", 800))
        await self.page.mouse.wheel(0, dy)
        return f"Прокрутка на {dy}px"

    async def _do_wait(self, a: dict) -> str:
        if a.get("text"):
            try:
                await self.page.get_by_text(a["text"]).first.wait_for(timeout=15000)
                return f'Появился текст: {a["text"]}'
            except Exception:
                return f'Текст "{a["text"]}" не появился за 15с'
        await asyncio.sleep(min(float(a.get("seconds", 2)), 15))
        return "Ожидание завершено"

    async def _do_back(self, a: dict) -> str:
        await self.page.go_back(wait_until="domcontentloaded")
        return f"Назад. URL: {self.page.url}"

    async def _do_new_tab(self, a: dict) -> str:
        self.page = await self.context.new_page()
        if a.get("url"):
            await self.page.goto(a["url"], wait_until="domcontentloaded")
        return f"Открыта новая вкладка: {self.page.url}"

    async def _do_switch_tab(self, a: dict) -> str:
        idx = int(a.get("index", 0))
        pages = self.context.pages
        if idx >= len(pages):
            raise ActionError(f"Вкладки {idx} нет, доступно {len(pages)}")
        self.page = pages[idx]
        await self.page.bring_to_front()
        return f"Активна вкладка {idx}: {self.page.url}"

    async def _do_extract(self, a: dict) -> str:
        """Сохраняет данные, найденные моделью в снимке, в структурированный результат."""
        key = a.get("key", "data")
        self.extracted[key] = a.get("value")
        return f'Сохранено в результат: {key}'

    async def _do_eval(self, a: dict) -> str:
        """Только для чтения вычисляемых значений; включается через ALLOW_EVAL=true."""
        if os.getenv("ALLOW_EVAL", "false").lower() != "true":
            raise ActionError("eval отключён (ALLOW_EVAL=false)")
        value = await self.page.evaluate(a["expression"])
        return f"eval -> {str(value)[:1500]}"
