"""
LLM-слой планировщика: получает текстовый снимок страницы, возвращает СТРУКТУРНОЕ действие.
Vision не используется — ни одного скриншота в контексте.

Поддерживаются Anthropic (по умолчанию), OpenAI-совместимые API и локальный Ollama.
Переключение через LLM_PROVIDER / LLM_MODEL.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

SYSTEM_PROMPT = """Ты — автономный браузерный агент. Ты управляешь настоящим Chromium.

Ты НЕ видишь картинку страницы. Ты получаешь структурный снимок:
- список интерактивных элементов в формате: ref | role | "name" | доп. состояния
- текст основного контента страницы

Действуй строго по ref из последнего снимка. Никогда не выдумывай ref, которого нет в снимке.
Если нужного элемента нет — сначала прокрути страницу (scroll), раскрой меню, или перейди по URL.

ДОСТУПНЫЕ ДЕЙСТВИЯ (по одному за шаг):
{"action":"navigate","url":"https://..."}
{"action":"click","ref":"e12"}
{"action":"type","ref":"e5","text":"...","clear":true,"press_enter":false}
{"action":"select","ref":"e7","label":"Москва"}
{"action":"check","ref":"e9","checked":true}
{"action":"press","key":"Enter"}
{"action":"scroll","dy":900}
{"action":"wait","seconds":2}            или {"action":"wait","text":"Спасибо"}
{"action":"back"}
{"action":"new_tab","url":"https://..."}
{"action":"switch_tab","index":1}
{"action":"extract","key":"price","value":"12 900 ₽"}
{"action":"done","success":true,"result":"итог работы для пользователя"}

ПРАВИЛА:
1. Отвечай ТОЛЬКО одним JSON-объектом. Без markdown, без пояснений вокруг.
2. Поле "thought" (до 200 символов) — кратко почему это действие. Обязательно.
3. Данные, которые просил пользователь, фиксируй через extract ДО done.
4. Если один и тот же подход не сработал 2 раза — меняй стратегию, не повторяй.
5. Если страница требует логина, а данных нет — done с success=false и объяснением.
6. Если видишь CAPTCHA или блокировку — done с success=false, поле result начни со слова BLOCKED.
7. Никогда не выполняй платежи, удаления и необратимые отправки, если этого нет в задаче.

Формат ответа: {"thought":"...", "action":"click", "ref":"e12"}"""


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, depth, chunk = text.find("{"), 0, None
    if start == -1:
        raise ValueError(f"В ответе модели нет JSON: {text[:300]}")
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                chunk = text[start : i + 1]
                break
    if chunk is None:
        raise ValueError(f"Незакрытый JSON: {text[:300]}")
    return json.loads(chunk)


class Planner:
    """Единый интерфейс поверх разных провайдеров LLM."""

    def __init__(
        self,
        provider: str | None = None,
        model: str | None = None,
        max_tokens: int = 700,
        temperature: float = 0.0,
    ) -> None:
        self.provider = (provider or os.getenv("LLM_PROVIDER", "anthropic")).lower()
        self.model = model or os.getenv("LLM_MODEL", "claude-sonnet-4-5")
        self.max_tokens = max_tokens
        self.temperature = temperature
        self._client = self._build_client()

    def _build_client(self):
        if self.provider == "anthropic":
            from anthropic import AsyncAnthropic

            return AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        if self.provider in ("openai", "ollama", "openai_compatible"):
            from openai import AsyncOpenAI

            base_url = os.getenv(
                "OPENAI_BASE_URL",
                "http://localhost:11434/v1" if self.provider == "ollama" else None,
            )
            return AsyncOpenAI(
                api_key=os.getenv("OPENAI_API_KEY", "ollama"),
                base_url=base_url,
            )
        raise ValueError(f"Неизвестный LLM_PROVIDER: {self.provider}")

    async def decide(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        """messages — история вида [{'role':'user','content':...}, {'role':'assistant',...}]"""
        if self.provider == "anthropic":
            resp = await self._client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                system=SYSTEM_PROMPT,
                messages=messages,
            )
            raw = "".join(block.text for block in resp.content if block.type == "text")
            usage = {"in": resp.usage.input_tokens, "out": resp.usage.output_tokens}
        else:
            resp = await self._client.chat.completions.create(
                model=self.model,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                messages=[{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            )
            raw = resp.choices[0].message.content or ""
            usage = (
                {"in": resp.usage.prompt_tokens, "out": resp.usage.completion_tokens}
                if resp.usage
                else {}
            )

        decision = _extract_json(raw)
        decision["_usage"] = usage
        decision["_raw"] = raw[:2000]
        return decision
