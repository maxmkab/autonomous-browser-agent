"""
Ядро агента: цикл observe -> decide -> act на LangGraph.

Особенности:
  * контекст модели — только текстовые снимки (без скриншотов);
  * история сжимается: полный снимок отдаётся только для последнего шага,
    предыдущие шаги остаются как краткие "action -> result";
  * human-in-the-loop на необратимых действиях (оплата, отправка, удаление);
  * детект зацикливания по fingerprint снимка;
  * учёт токенов и лимит шагов/времени.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from langgraph.graph import END, StateGraph

from browser import ActionError, BrowserConfig, BrowserSession
from llm import Planner

log = logging.getLogger("agent")

MAX_STEPS = int(os.getenv("MAX_STEPS", "40"))
MAX_SECONDS = int(os.getenv("MAX_SECONDS", "600"))
HISTORY_WINDOW = int(os.getenv("HISTORY_WINDOW", "12"))

RISKY_PATTERNS = re.compile(
    os.getenv(
        "RISKY_PATTERNS",
        r"оплат|плат[еи]ж|купить|заказать|удал|удалить|подтверд|отправ|submit|checkout|pay|delete",
    ),
    re.I,
)


class AgentState(TypedDict, total=False):
    task: str
    step: int
    started_at: float
    messages: list[dict[str, str]]
    history: list[dict[str, Any]]
    last_fingerprint: str
    repeat_count: int
    failures: int
    done: bool
    success: bool
    result: str
    extracted: dict[str, Any]
    tokens_in: int
    tokens_out: int
    pending_action: dict[str, Any] | None
    snapshot_text: str


@dataclass
class AgentReport:
    task: str
    success: bool
    result: str
    steps: int
    seconds: float
    tokens_in: int
    tokens_out: int
    extracted: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, indent=2)


class ApprovalGate:
    """Подтверждение необратимых действий. По умолчанию — консоль.
    На VPS подменяется на Telegram-callback (см. notify_telegram в main.py)."""

    def __init__(self, mode: str | None = None) -> None:
        self.mode = (mode or os.getenv("APPROVAL_MODE", "console")).lower()
        self.hook = None  # async callable(question, action) -> bool

    def needs_approval(self, action: dict[str, Any], element_name: str = "") -> bool:
        if os.getenv("REQUIRE_APPROVAL", "true").lower() != "true":
            return False
        if action.get("action") not in ("click", "press", "check", "navigate"):
            return False
        haystack = f'{element_name} {action.get("url", "")} {action.get("key", "")}'
        return bool(RISKY_PATTERNS.search(haystack))

    async def ask(self, question: str, action: dict[str, Any]) -> bool:
        if self.mode == "auto":
            return True
        if self.mode == "deny":
            return False
        if self.mode == "hook" and self.hook:
            return await self.hook(question, action)
        answer = await asyncio.to_thread(input, f"\n[HITL] {question} [y/N]: ")
        return answer.strip().lower() in ("y", "yes", "д", "да")


class BrowserAgent:
    def __init__(
        self,
        session: BrowserSession | None = None,
        planner: Planner | None = None,
        gate: ApprovalGate | None = None,
        start_url: str | None = None,
    ) -> None:
        self.session = session or BrowserSession(BrowserConfig())
        self.planner = planner or Planner()
        self.gate = gate or ApprovalGate()
        self.start_url = start_url
        self.graph = self._build_graph()

    async def _observe(self, state: AgentState) -> AgentState:
        snap = await self.session.observe()
        fp = snap.fingerprint()
        repeat = state.get("repeat_count", 0)
        repeat = repeat + 1 if fp == state.get("last_fingerprint") else 0

        prompt = snap.to_prompt()
        hint = ""
        if repeat >= 2:
            hint = (
                "\n\nВНИМАНИЕ: страница не изменилась после последних действий. "
                "Смени стратегию: прокрути, открой другой раздел или заверши задачу."
            )
        messages = list(state.get("messages", []))
        messages.append({"role": "user", "content": f"[СНИМОК ШАГ {state['step']}]\n{prompt}{hint}"})

        return {
            **state,
            "messages": self._compact(messages),
            "last_fingerprint": fp,
            "repeat_count": repeat,
            "snapshot_text": prompt,
        }

    async def _decide(self, state: AgentState) -> AgentState:
        decision = await self.planner.decide(state["messages"])
        usage = decision.pop("_usage", {}) or {}
        raw = decision.pop("_raw", "")
        log.info("шаг %s | %s | %s", state["step"], decision.get("action"), decision.get("thought"))

        messages = list(state["messages"])
        messages.append(
            {"role": "assistant", "content": raw or json.dumps(decision, ensure_ascii=False)}
        )

        return {
            **state,
            "messages": messages,
            "pending_action": decision,
            "tokens_in": state.get("tokens_in", 0) + int(usage.get("in", 0)),
            "tokens_out": state.get("tokens_out", 0) + int(usage.get("out", 0)),
        }

    async def _act(self, state: AgentState) -> AgentState:
        action = dict(state["pending_action"] or {})
        kind = action.get("action")

        if kind == "done":
            return {
                **state,
                "done": True,
                "success": bool(action.get("success", True)),
                "result": str(action.get("result", "")),
                "extracted": dict(self.session.extracted),
            }

        element_name = self._name_of_ref(action.get("ref", ""), state)
        if self.gate.needs_approval(action, element_name):
            question = (
                f'Агент хочет выполнить: {kind} по элементу "{element_name}" '
                f'на {self.session.page.url}. Причина: {action.get("thought", "-")}'
            )
            if not await self.gate.ask(question, action):
                observation = "ОТКЛОНЕНО человеком. Выбери другой путь или заверши задачу."
                return self._with_observation(state, action, observation, failed=True)

        try:
            observation = await self.session.execute(action)
            failed = False
        except (ActionError, Exception) as exc:  # noqa: BLE001
            observation = f"ОШИБКА: {type(exc).__name__}: {str(exc)[:300]}"
            failed = True

        return self._with_observation(state, action, observation, failed=failed)

    def _with_observation(
        self, state: AgentState, action: dict, observation: str, failed: bool
    ) -> AgentState:
        messages = list(state["messages"])
        messages.append({"role": "user", "content": f"[РЕЗУЛЬТАТ] {observation}"})
        history = list(state.get("history", []))
        history.append(
            {
                "step": state["step"],
                "thought": action.get("thought"),
                "action": {k: v for k, v in action.items() if k != "thought"},
                "observation": observation[:400],
            }
        )
        return {
            **state,
            "messages": messages,
            "history": history,
            "step": state["step"] + 1,
            "failures": state.get("failures", 0) + (1 if failed else 0),
            "pending_action": None,
        }

    def _name_of_ref(self, ref: str, state: AgentState) -> str:
        if not ref:
            return ""
        pattern = r"^\s*" + re.escape(ref) + r"\s*\|[^|]*\|\s*\"(.*?)\""
        match = re.search(pattern, state.get("snapshot_text", ""), re.M)
        return match.group(1) if match else ref

    def _compact(self, messages: list[dict[str, str]]) -> list[dict[str, str]]:
        """Держим полный снимок только для свежих шагов — главный рычаг экономии токенов."""
        if len(messages) <= HISTORY_WINDOW:
            return messages
        head, tail = messages[:-HISTORY_WINDOW], messages[-HISTORY_WINDOW:]
        squeezed = []
        for m in head:
            content = m["content"]
            if content.startswith("[СНИМОК"):
                first_line = content.split("\n", 2)[1] if "\n" in content else content
                content = f"[СНИМОК свёрнут] {first_line[:160]}"
            squeezed.append({**m, "content": content[:400]})
        return [*squeezed, *tail]

    def _route(self, state: AgentState) -> Literal["observe", "stop"]:
        if state.get("done"):
            return "stop"
        if state["step"] >= MAX_STEPS:
            return "stop"
        if time.time() - state["started_at"] > MAX_SECONDS:
            return "stop"
        if state.get("failures", 0) >= int(os.getenv("MAX_FAILURES", "8")):
            return "stop"
        return "observe"

    def _build_graph(self):
        g = StateGraph(AgentState)
        g.add_node("observe", self._observe)
        g.add_node("decide", self._decide)
        g.add_node("act", self._act)
        g.set_entry_point("observe")
        g.add_edge("observe", "decide")
        g.add_edge("decide", "act")
        g.add_conditional_edges("act", self._route, {"observe": "observe", "stop": END})
        return g.compile()

    async def run(self, task: str, start_url: str | None = None) -> AgentReport:
        started = time.time()
        await self.session.start()
        try:
            url = start_url or self.start_url
            if url:
                await self.session.page.goto(url, wait_until="domcontentloaded")

            init: AgentState = {
                "task": task,
                "step": 1,
                "started_at": started,
                "messages": [{"role": "user", "content": f"ЗАДАЧА: {task}"}],
                "history": [],
                "extracted": {},
                "tokens_in": 0,
                "tokens_out": 0,
            }
            final = await self.graph.ainvoke(init, config={"recursion_limit": MAX_STEPS * 4})
            return AgentReport(
                task=task,
                success=bool(final.get("success", False)),
                result=final.get("result") or "Лимит шагов/времени исчерпан без явного завершения",
                steps=final.get("step", 0) - 1,
                seconds=round(time.time() - started, 1),
                tokens_in=final.get("tokens_in", 0),
                tokens_out=final.get("tokens_out", 0),
                extracted=final.get("extracted") or dict(self.session.extracted),
                history=final.get("history", []),
            )
        finally:
            await self.session.stop()
