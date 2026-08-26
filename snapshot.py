"""
Текстовый снимок страницы для LLM: БЕЗ скриншотов и без сырого HTML.

Идея: инжектим JS, который проходит по DOM (включая iframes на уровне Playwright),
отбирает только видимые интерактивные элементы, присваивает каждому стабильный
ref (data-agent-ref) и отдаёт компактный JSON. Это тот же принцип, что использует
accessibility snapshot в Playwright MCP: роль + имя + состояние + ref.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

MAX_ELEMENTS_PER_FRAME = 250
MAX_TEXT_CHARS = 3500

_JS_SNAPSHOT = r"""
(cfg) => {
  const SEL = [
    'a[href]', 'button', 'input', 'select', 'textarea', 'summary', 'label[for]',
    '[role=button]', '[role=link]', '[role=tab]', '[role=checkbox]', '[role=radio]',
    '[role=switch]', '[role=menuitem]', '[role=option]', '[role=combobox]',
    '[role=searchbox]', '[role=textbox]', '[contenteditable=true]', '[onclick]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  const seen = new Set();
  const out = [];
  let counter = 0;

  const visible = (el) => {
    const s = window.getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none') return false;
    if (parseFloat(s.opacity || '1') < 0.05) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    if (r.bottom < -400) return false;
    if (r.top > window.innerHeight + 4000) return false;
    return true;
  };

  const clean = (v) => (v || '').replace(/\s+/g, ' ').trim().slice(0, 140);

  const roleOf = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return 'select';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const t = (el.type || 'text').toLowerCase();
      if (['checkbox', 'radio', 'range', 'file'].includes(t)) return t;
      if (['submit', 'button', 'reset', 'image'].includes(t)) return 'button';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return 'generic';
  };

  const nameOf = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria) return clean(aria);
    const labelledby = el.getAttribute('aria-labelledby');
    if (labelledby) {
      const parts = labelledby.split(/\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((n) => n.innerText || n.textContent || '');
      if (parts.length) return clean(parts.join(' '));
    }
    if (el.id) {
      const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lab) return clean(lab.innerText);
    }
    const closestLabel = el.closest('label');
    if (closestLabel && closestLabel !== el) {
      const t = clean(closestLabel.innerText);
      if (t) return t;
    }
    const own = clean(el.innerText || el.textContent);
    if (own) return own;
    for (const attr of ['placeholder', 'title', 'alt', 'name', 'value', 'aria-placeholder']) {
      const v = clean(el.getAttribute(attr));
      if (v) return v;
    }
    return '';
  };

  const stateOf = (el) => {
    const st = {};
    if (el.disabled) st.disabled = true;
    if (el.required) st.required = true;
    if (el.readOnly) st.readonly = true;
    if (typeof el.checked === 'boolean' && el.type !== 'text') st.checked = el.checked;
    const expanded = el.getAttribute('aria-expanded');
    if (expanded !== null) st.expanded = expanded === 'true';
    if (el === document.activeElement) st.focused = true;
    if ('value' in el && typeof el.value === 'string' && el.value && el.type !== 'password') {
      st.value = clean(el.value);
    }
    if (el.type === 'password' && el.value) st.value = '***';
    if (el.tagName === 'A' && el.href) {
      try { st.href = new URL(el.href, location.href).href.slice(0, 200); } catch (e) {}
    }
    if (el.tagName === 'SELECT') {
      st.options = Array.from(el.options).slice(0, 25).map((o) => clean(o.text || o.value));
    }
    return st;
  };

  const collect = (root) => {
    let nodes;
    try { nodes = root.querySelectorAll(SEL); } catch (e) { return; }
    for (const el of nodes) {
      if (out.length >= cfg.maxElements) return;
      if (seen.has(el)) continue;
      seen.add(el);
      if (!visible(el)) continue;
      const name = nameOf(el);
      const role = roleOf(el);
      if (!name && role === 'generic') continue;
      const ref = `${cfg.framePrefix}e${++counter}`;
      el.setAttribute('data-agent-ref', ref);
      out.push({ ref, role, name, ...stateOf(el) });
    }
    try {
      const all = root.querySelectorAll('*');
      for (const el of all) {
        if (el.shadowRoot) collect(el.shadowRoot);
        if (out.length >= cfg.maxElements) return;
      }
    } catch (e) {}
  };

  collect(document);

  const main = document.querySelector('main, [role=main], article') || document.body;
  const text = (main.innerText || '').replace(/\n{3,}/g, '\n\n').trim().slice(0, cfg.maxText);

  return {
    url: location.href,
    title: document.title,
    scroll: {
      y: Math.round(window.scrollY),
      height: Math.round(document.documentElement.scrollHeight),
      viewport: Math.round(window.innerHeight)
    },
    elements: out,
    text
  };
}
"""


@dataclass
class PageSnapshot:
    url: str
    title: str
    frames: list[dict[str, Any]] = field(default_factory=list)
    scroll: dict[str, Any] = field(default_factory=dict)

    @property
    def elements(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for fr in self.frames:
            items.extend(fr.get("elements", []))
        return items

    def fingerprint(self) -> str:
        payload = json.dumps(
            [self.url, [(e["ref"], e.get("role"), e.get("name")) for e in self.elements]],
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha1(payload.encode()).hexdigest()[:12]

    def to_prompt(self, max_text: int = MAX_TEXT_CHARS) -> str:
        """Компактный текстовый вид для LLM. Дешевле скриншота на порядок."""
        lines = [f"URL: {self.url}", f"TITLE: {self.title}"]
        s = self.scroll or {}
        if s:
            lines.append(
                f"SCROLL: y={s.get('y')} of {s.get('height')} (viewport {s.get('viewport')})"
            )
        for fr in self.frames:
            prefix = fr.get("prefix", "")
            if fr.get("is_main"):
                lines.append("\n[ELEMENTS — main frame]")
            else:
                lines.append(f"\n[ELEMENTS — iframe {prefix} url={fr.get('url', '')[:120]}]")
            for e in fr.get("elements", []):
                bits = [f'{e["ref"]}', f'{e.get("role", "")}', f'"{e.get("name", "")}"']
                for key in ("value", "checked", "expanded", "disabled", "required", "options"):
                    if key in e:
                        bits.append(f"{key}={e[key]}")
                if e.get("href"):
                    bits.append(f'href={e["href"]}')
                lines.append("  " + " | ".join(str(b) for b in bits))

        main_text = next((fr.get("text", "") for fr in self.frames if fr.get("is_main")), "")
        if main_text:
            lines.append("\n[PAGE TEXT]\n" + main_text[:max_text])
        return "\n".join(lines)


async def take_snapshot(
    page,
    max_elements: int = MAX_ELEMENTS_PER_FRAME,
    max_text: int = MAX_TEXT_CHARS,
    include_iframes: bool = True,
) -> PageSnapshot:
    """Снимает структурный снимок страницы и всех её фреймов."""
    frames = page.frames if include_iframes else [page.main_frame]
    collected: list[dict[str, Any]] = []
    main_scroll: dict[str, Any] = {}

    for idx, frame in enumerate(frames):
        prefix = "" if frame is page.main_frame else f"f{idx}-"
        try:
            data = await frame.evaluate(
                _JS_SNAPSHOT,
                {"maxElements": max_elements, "maxText": max_text, "framePrefix": prefix},
            )
        except Exception:
            continue
        if not data:
            continue
        is_main = frame is page.main_frame
        if is_main:
            main_scroll = data.get("scroll", {})
        if not is_main and not data.get("elements"):
            continue
        collected.append(
            {
                "prefix": prefix,
                "frame_index": idx,
                "is_main": is_main,
                "url": data.get("url", ""),
                "elements": data.get("elements", []),
                "text": data.get("text", "") if is_main else "",
            }
        )

    return PageSnapshot(
        url=page.url,
        title=await page.title(),
        frames=collected,
        scroll=main_scroll,
    )
