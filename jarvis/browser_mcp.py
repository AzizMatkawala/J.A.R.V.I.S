"""Shared Playwright + CDP browser DOM controller and official MCP stdio server."""

from __future__ import annotations

import atexit
import concurrent.futures
import json
import logging
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

DEFAULT_CDP_URL = "http://127.0.0.1:9222"
DEFAULT_PROFILE_DIR = Path.home() / ".jarvis" / "browser-profile"

_DOM_SNAPSHOT_JS = """
({ filterText, roleFilter, maxElements }) => {
  const INTERACTIVE_SELECTOR = [
    'a[href]',
    'button',
    'input:not([type="hidden"])',
    'textarea',
    'select',
    'summary',
    '[role="button"]',
    '[role="link"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="switch"]',
    '[role="textbox"]',
    '[role="searchbox"]',
    '[role="combobox"]',
    '[role="option"]',
    '[contenteditable="true"]',
    '[tabindex]:not([tabindex="-1"])',
    '[onclick]'
  ].join(',');

  function isVisible(el) {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    if (parseFloat(style.opacity || '1') === 0) return false;
    const rect = el.getBoundingClientRect();
    return rect.width >= 3 && rect.height >= 3;
  }

  function cleanText(s) {
    return (s || '').replace(/\\s+/g, ' ').trim();
  }

  function accessibleName(el) {
    const aria = cleanText(el.getAttribute('aria-label'));
    if (aria) return aria;
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const joined = cleanText(
        labelledBy.split(/\\s+/).map(id => {
          const refEl = document.getElementById(id);
          return refEl ? refEl.innerText : '';
        }).join(' ')
      );
      if (joined) return joined;
    }
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && cleanText(lbl.innerText)) return cleanText(lbl.innerText);
      } catch (e) {}
    }
    const parentLabel = el.closest('label');
    if (parentLabel && cleanText(parentLabel.innerText)) {
      return cleanText(parentLabel.innerText);
    }
    return cleanText(
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      el.getAttribute('alt') ||
      el.innerText ||
      el.value ||
      el.getAttribute('name') ||
      ''
    );
  }

  function inferRole(el) {
    const explicit = cleanText(el.getAttribute('role'));
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return 'combobox';
    if (tag === 'input') {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (t === 'submit' || t === 'button' || t === 'reset') return 'button';
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'search') return 'searchbox';
      return 'textbox';
    }
    return tag;
  }

  function uniqueSelector(el) {
    if (el.id) {
      try {
        const cand = '#' + CSS.escape(el.id);
        if (document.querySelectorAll(cand).length === 1) return cand;
      } catch (e) {}
    }
    for (const attr of ['data-testid', 'data-test', 'name', 'aria-label']) {
      const val = el.getAttribute(attr);
      if (val && val.length <= 80) {
        try {
          const cand = `${el.tagName.toLowerCase()}[${attr}="${CSS.escape(val)}"]`;
          if (document.querySelectorAll(cand).length === 1) return cand;
        } catch (e) {}
      }
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body && parts.length < 5) {
      let part = cur.tagName.toLowerCase();
      if (cur.id) {
        part = '#' + CSS.escape(cur.id);
        parts.unshift(part);
        break;
      }
      const parent = cur.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
        if (siblings.length > 1) {
          part += `:nth-of-type(${siblings.indexOf(cur) + 1})`;
        }
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(' > ') || el.tagName.toLowerCase();
  }

  const chromeLeft = (window.outerWidth && window.innerWidth)
    ? Math.max(0, (window.outerWidth - window.innerWidth) / 2)
    : 0;
  const chromeTop = (window.outerHeight && window.innerHeight)
    ? Math.max(0, window.outerHeight - window.innerHeight - chromeLeft)
    : 0;

  const q = (filterText || '').trim().toLowerCase();
  const rf = (roleFilter || '').trim().toLowerCase();
  const seen = new Set();
  const candidates = Array.from(document.querySelectorAll(INTERACTIVE_SELECTOR));
  const elements = [];
  let idx = 0;

  for (const el of candidates) {
    if (seen.has(el) || !isVisible(el)) continue;
    seen.add(el);

    const role = inferRole(el);
    const name = accessibleName(el).slice(0, 140);
    const href = el.tagName.toLowerCase() === 'a' ? (el.getAttribute('href') || '').slice(0, 200) : '';
    const selector = uniqueSelector(el);
    const inputType = el.tagName.toLowerCase() === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';

    if (rf && role.toLowerCase() !== rf && !role.toLowerCase().includes(rf)) continue;
    if (q) {
      const hay = `${name} ${role} ${href} ${selector} ${el.getAttribute('placeholder') || ''}`.toLowerCase();
      if (!hay.includes(q)) continue;
    }

    idx += 1;
    const ref = `e${idx}`;
    el.setAttribute('data-jarvis-ref', ref);
    const rect = el.getBoundingClientRect();
    const cx = Math.round(rect.left + rect.width / 2);
    const cy = Math.round(rect.top + rect.height / 2);
    const screenX = Math.round((window.screenX || 0) + chromeLeft + cx);
    const screenY = Math.round((window.screenY || 0) + chromeTop + cy);
    const inViewport = rect.bottom >= 0 && rect.right >= 0 &&
      rect.top <= window.innerHeight && rect.left <= window.innerWidth;

    let valuePreview = '';
    if (el.tagName.toLowerCase() === 'input' || el.tagName.toLowerCase() === 'textarea' || el.tagName.toLowerCase() === 'select') {
      valuePreview = inputType === 'password' ? '***' : cleanText(el.value || '').slice(0, 80);
    }

    elements.push({
      ref,
      tag: el.tagName.toLowerCase(),
      role,
      name,
      placeholder: cleanText(el.getAttribute('placeholder') || '').slice(0, 80),
      value: valuePreview,
      href,
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      checked: typeof el.checked === 'boolean' ? el.checked : undefined,
      selector,
      in_viewport: inViewport,
      rect: {
        x: Math.round(rect.left),
        y: Math.round(rect.top),
        w: Math.round(rect.width),
        h: Math.round(rect.height)
      },
      screen_x: screenX,
      screen_y: screenY
    });
    if (elements.length >= maxElements) break;
  }

  return {
    url: window.location.href,
    title: document.title || '',
    viewport: {
      width: window.innerWidth,
      height: window.innerHeight,
      device_pixel_ratio: window.devicePixelRatio || 1
    },
    elements,
    page_text: cleanText(document.body ? document.body.innerText : '').slice(0, 1800)
  };
}
"""


def _parse_cdp_port(cdp_url: str) -> int:
    parsed = urllib.parse.urlparse(cdp_url)
    return parsed.port or 9222


def _cdp_is_ready(cdp_url: str, timeout: float = 0.6) -> bool:
    base = cdp_url.rstrip("/")
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/json/version", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _resolve_cdp_ws_url(cdp_url: str, timeout: float = 2.5) -> str:
    """Resolve webSocketDebuggerUrl directly (bypassing any HTTP proxy env)."""
    base = cdp_url.strip().rstrip("/")
    if base.startswith(("ws://", "wss://")):
        return base
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/json/version", timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                ws_url = str(data.get("webSocketDebuggerUrl") or "").strip()
                if ws_url.startswith(("ws://", "wss://")):
                    return ws_url
    except Exception:
        pass
    return base


def _safe_page_title(page: Any) -> str:
    """Read page title safely without hanging on internal/sleeping tabs."""
    try:
        url = str(getattr(page, "url", "") or "")
        if url.startswith(("chrome://", "opera://", "devtools://")):
            return url
        return str(page.title() or "")
    except Exception:
        return ""


def _validate_nav_url(url: str) -> str | None:
    raw = url.strip()
    if not raw:
        return "URL cannot be empty."
    lowered = raw.lower()
    if lowered.startswith(("javascript:", "vbscript:", "file:")):
        return f"Blocked unsafe URL scheme in: {raw}"
    if not lowered.startswith(("http://", "https://", "about:", "data:text/")):
        return f"URL must use http://, https://, about:, or data:text/ scheme: {raw}"
    return None


class BrowserController:
    """Thread-safe persistent Playwright + CDP browser controller for DOM inspection & actions."""

    def __init__(
        self,
        cdp_url: str = DEFAULT_CDP_URL,
        profile_dir: Path | None = None,
        headless: bool = False,
        screenshot_path: Path | None = None,
        auto_launch_cdp: bool = True,
    ) -> None:
        self.cdp_url = os.environ.get("JARVIS_CDP_URL", cdp_url).strip() or DEFAULT_CDP_URL
        self.profile_dir = Path(profile_dir or DEFAULT_PROFILE_DIR).expanduser()
        self.headless = headless
        self.screenshot_path = Path(
            screenshot_path or (Path.home() / ".jarvis" / "browser_screen.png")
        ).expanduser()
        self.auto_launch_cdp = auto_launch_cdp

        self._queue: queue.Queue[tuple[Callable[[], Any], concurrent.futures.Future[Any]] | None] = (
            queue.Queue()
        )
        self._worker_lock = threading.Lock()
        self._worker_thread: threading.Thread | None = None

        # Accessed exclusively on the Playwright worker thread:
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._active_page: Any = None
        self._spawned_proc: subprocess.Popen[bytes] | None = None
        self._temp_profile: tempfile.TemporaryDirectory[str] | None = None
        self._last_refs: dict[str, dict[str, Any]] = {}

        atexit.register(self.close)

    def _ensure_worker(self) -> None:
        with self._worker_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return

            def loop() -> None:
                while True:
                    item = self._queue.get()
                    if item is None:
                        self._close_on_worker()
                        break
                    fn, fut = item
                    if fut.set_running_or_notify_cancel():
                        try:
                            fut.set_result(fn())
                        except Exception as exc:
                            fut.set_exception(exc)

            self._worker_thread = threading.Thread(
                target=loop, name="jarvis-playwright", daemon=True
            )
            self._worker_thread.start()

    def _run(self, fn: Callable[[], Any], timeout: float = 30.0) -> Any:
        self._ensure_worker()
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._queue.put((fn, fut))
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError as exc:
            # Reset a wedged worker so subsequent browser calls are never permanently deadlocked.
            with self._worker_lock:
                self._worker_thread = None
                self._browser = None
                self._context = None
                self._active_page = None
                self._pw = None
                while not self._queue.empty():
                    try:
                        self._queue.get_nowait()
                    except queue.Empty:
                        break
            raise TimeoutError(
                f"Playwright CDP operation timed out after {timeout:.0f}s for {self.cdp_url}."
            ) from exc

    def _close_on_worker(self) -> None:
        for obj in (self._browser, self._pw):
            if obj is not None:
                try:
                    obj.close() if obj is self._browser else obj.stop()
                except Exception:
                    pass
        self._browser = None
        self._context = None
        self._active_page = None
        self._pw = None
        if self.headless and self._spawned_proc is not None and self._spawned_proc.poll() is None:
            self._spawned_proc.terminate()
            try:
                self._spawned_proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._spawned_proc.kill()
        self._spawned_proc = None
        if self._temp_profile is not None:
            try:
                self._temp_profile.cleanup()
            except Exception:
                pass
            self._temp_profile = None

    def close(self) -> None:
        """Cleanly tear down Playwright worker and any browser process owned by this instance."""
        with self._worker_lock:
            t = self._worker_thread
            self._worker_thread = None
        if t is not None and t.is_alive():
            self._queue.put(None)
            t.join(timeout=4.0)

    def _ensure_playwright(self) -> Any:
        if self._pw is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
        return self._pw

    def _launch_cdp_chromium(self, pw: Any) -> None:
        port = _parse_cdp_port(self.cdp_url)
        exe = pw.chromium.executable_path
        if self.headless:
            self._temp_profile = tempfile.TemporaryDirectory(prefix="jarvis_pw_")
            user_data_dir = Path(self._temp_profile.name)
        else:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            user_data_dir = self.profile_dir

        args = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if self.headless:
            args.append("--headless=new")
        else:
            args.append("--window-size=1280,820")
        args.append("about:blank")

        # Keep launched browser detached in interactive desktop mode so sibling MCP clients share CDP.
        self._spawned_proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=not self.headless,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if _cdp_is_ready(self.cdp_url, timeout=0.35):
                return
            if self._spawned_proc.poll() is not None:
                raise RuntimeError("Playwright Chromium exited before opening CDP port.")
            time.sleep(0.12)
        raise RuntimeError(f"Timed out waiting for Chromium CDP endpoint at {self.cdp_url}.")

    def _ensure_page(self) -> Any:
        pw = self._ensure_playwright()

        if self._browser is not None and self._browser.is_connected():
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else self._browser.new_context()
            pages = [p for p in self._context.pages if not p.is_closed()]
            if self._active_page is not None and not self._active_page.is_closed():
                return self._active_page
            self._active_page = pages[0] if pages else self._context.new_page()
            return self._active_page

        self._browser = None
        if self.headless:
            # Isolated headless mode runs directly over Playwright pipes without needing a local CDP socket.
            self._browser = pw.chromium.launch(headless=True)
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else self._browser.new_context(
                viewport={"width": 1280, "height": 800}
            )
            pages = [p for p in self._context.pages if not p.is_closed()]
            self._active_page = pages[0] if pages else self._context.new_page()
            return self._active_page

        if not _cdp_is_ready(self.cdp_url):
            if not self.auto_launch_cdp:
                raise RuntimeError(
                    f"No Chromium/Opera CDP browser listening at {self.cdp_url}. Launch with --remote-debugging-port or enable auto_launch_cdp."
                )
            self._launch_cdp_chromium(pw)

        ws_or_url = _resolve_cdp_ws_url(self.cdp_url)
        self._browser = pw.chromium.connect_over_cdp(ws_or_url, timeout=12000)
        contexts = self._browser.contexts
        self._context = contexts[0] if contexts else self._browser.new_context()
        pages = [p for p in self._context.pages if not p.is_closed()]
        self._active_page = pages[0] if pages else self._context.new_page()
        return self._active_page

    def _resolve_locator(
        self,
        page: Any,
        target: str = "",
        selector: str = "",
        ref: str = "",
        role: str = "",
    ) -> tuple[Any, dict[str, Any]]:
        meta: dict[str, Any] = {}
        ref_clean = ref.strip()
        if ref_clean:
            meta = dict(self._last_refs.get(ref_clean) or {})
            ref_loc = page.locator(f'[data-jarvis-ref="{ref_clean}"]').first
            if ref_loc.count() > 0:
                return ref_loc, meta
            saved_sel = meta.get("selector")
            if saved_sel:
                sel_loc = page.locator(saved_sel).first
                if sel_loc.count() > 0:
                    return sel_loc, meta

        sel_clean = selector.strip()
        if sel_clean:
            return page.locator(sel_clean).first, meta

        t = target.strip()
        r = role.strip().lower()
        if t and r:
            loc = page.get_by_role(r, name=re.compile(re.escape(t), re.I)).first
            if loc.count() > 0:
                return loc, meta

        if t:
            if re.fullmatch(r"e\d+", t) and t in self._last_refs:
                return self._resolve_locator(page, ref=t)

            if t.startswith(("#", ".", "[")) or " >> " in t:
                loc = page.locator(t).first
                if loc.count() > 0:
                    return loc, meta

            pattern = re.compile(re.escape(t), re.I)
            for candidate_role in ("button", "link", "tab", "menuitem", "checkbox", "radio", "textbox", "searchbox", "combobox"):
                try:
                    loc = page.get_by_role(candidate_role, name=pattern).first
                    if loc.count() > 0:
                        return loc, meta
                except Exception:
                    continue

            for finder in (
                lambda: page.get_by_label(pattern).first,
                lambda: page.get_by_placeholder(pattern).first,
                lambda: page.get_by_text(pattern).first,
            ):
                try:
                    loc = finder()
                    if loc.count() > 0:
                        return loc, meta
                except Exception:
                    continue

            return page.locator(t).first, meta

        raise ValueError("Provide at least one of 'ref', 'selector', or 'target'.")

    def connect_cdp(self, cdp_url: str = DEFAULT_CDP_URL) -> dict[str, Any]:
        """Connect Playwright to a running browser exposing Chrome DevTools Protocol."""
        url = (cdp_url or DEFAULT_CDP_URL).strip()

        def work() -> dict[str, Any]:
            if self._browser is not None:
                try:
                    self._browser.close()
                except Exception:
                    pass
                self._browser = None
                self._context = None
                self._active_page = None
            self.cdp_url = url
            pw = self._ensure_playwright()
            ws_or_url = _resolve_cdp_ws_url(url)
            self._browser = pw.chromium.connect_over_cdp(ws_or_url, timeout=12000)
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else self._browser.new_context()
            pages = [p for p in self._context.pages if not p.is_closed()]
            self._active_page = pages[0] if pages else self._context.new_page()
            return {
                "status": "connected",
                "cdp_url": url,
                "tabs": [{"index": i, "title": _safe_page_title(p), "url": p.url} for i, p in enumerate(pages)],
            }

        return self._run(work)

    def navigate(
        self,
        url: str,
        new_tab: bool = False,
        wait_until: str = "domcontentloaded",
    ) -> dict[str, Any]:
        """Navigate active tab or open a new tab to URL and return page metadata."""
        err = _validate_nav_url(url)
        if err:
            return {"error": err}

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            if new_tab and self._context is not None:
                page = self._context.new_page()
                self._active_page = page
            resp = page.goto(url.strip(), wait_until=wait_until, timeout=20000)
            self._last_refs.clear()
            return {
                "status": "navigated",
                "url": page.url,
                "title": page.title(),
                "http_status": resp.status if resp is not None else None,
            }

        return self._run(work)

    def manage_tabs(
        self,
        action: str = "list",
        index: int | None = None,
        url: str = "",
    ) -> dict[str, Any]:
        """List, switch, open, or close tabs in the connected browser context."""
        act = action.strip().lower()

        def work() -> dict[str, Any]:
            self._ensure_page()
            assert self._context is not None
            pages = [p for p in self._context.pages if not p.is_closed()]

            if act == "new":
                if url:
                    err = _validate_nav_url(url)
                    if err:
                        return {"error": err}
                page = self._context.new_page()
                if url:
                    page.goto(url.strip(), wait_until="domcontentloaded", timeout=20000)
                self._active_page = page
            elif act == "switch":
                if index is None or index < 0 or index >= len(pages):
                    return {"error": f"Tab index {index} out of range (0..{max(0, len(pages) - 1)})."}
                self._active_page = pages[index]
                self._active_page.bring_to_front()
            elif act == "close":
                target_idx = index if index is not None else (
                    pages.index(self._active_page) if self._active_page in pages else -1
                )
                if 0 <= target_idx < len(pages):
                    closing = pages[target_idx]
                    closing.close()
                    remaining = [p for p in self._context.pages if not p.is_closed()]
                    self._active_page = remaining[0] if remaining else self._context.new_page()

            pages = [p for p in self._context.pages if not p.is_closed()]
            tabs = []
            for i, p in enumerate(pages):
                tabs.append(
                    {
                        "index": i,
                        "active": p == self._active_page,
                        "title": _safe_page_title(p),
                        "url": p.url,
                    }
                )
            return {"status": "ok", "action": act, "tabs": tabs}

        return self._run(work)

    def inspect_dom(
        self,
        filter_text: str = "",
        role: str = "",
        max_elements: int = 60,
        include_text: bool = True,
    ) -> dict[str, Any]:
        """Inspect live DOM interactive elements with ref IDs, selectors, ARIA names, and rects."""
        limit = max(1, min(150, int(max_elements)))

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            data = page.evaluate(
                _DOM_SNAPSHOT_JS,
                {
                    "filterText": filter_text,
                    "roleFilter": role,
                    "maxElements": limit,
                },
            )
            self._last_refs = {el["ref"]: el for el in data.get("elements", [])}
            if not include_text:
                data.pop("page_text", None)
            data["status"] = "ok"
            data["element_count"] = len(data.get("elements", []))
            return data

        return self._run(work)

    def click_element(
        self,
        target: str = "",
        selector: str = "",
        ref: str = "",
        role: str = "",
        button: str = "left",
        double_click: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Directly click a DOM element by snapshot ref (e.g. 'e1'), CSS selector, ARIA role/name, or text."""

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            loc, meta = self._resolve_locator(
                page, target=target, selector=selector, ref=ref, role=role
            )
            loc.scroll_into_view_if_needed(timeout=5000)
            box = loc.bounding_box(timeout=5000)
            btn = "right" if button.strip().lower() == "right" else "left"
            if double_click:
                loc.dblclick(button=btn, timeout=7000, force=force)
            else:
                loc.click(button=btn, timeout=7000, force=force)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=1500)
            except Exception:
                pass
            return {
                "status": "clicked",
                "target": target or ref or selector,
                "ref": ref or meta.get("ref", ""),
                "selector": selector or meta.get("selector", ""),
                "button": btn,
                "double_click": double_click,
                "viewport_rect": box,
                "screen_x": meta.get("screen_x"),
                "screen_y": meta.get("screen_y"),
                "url": page.url,
                "title": page.title(),
            }

        return self._run(work)

    def type_element(
        self,
        text: str,
        target: str = "",
        selector: str = "",
        ref: str = "",
        role: str = "",
        clear_first: bool = True,
        press_return: bool = False,
    ) -> dict[str, Any]:
        """Focus and fill/type text directly into a web input, search box, textarea, or editable DOM node."""

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            loc, meta = self._resolve_locator(
                page, target=target, selector=selector, ref=ref, role=role
            )
            loc.scroll_into_view_if_needed(timeout=5000)
            if clear_first:
                try:
                    loc.fill(text, timeout=7000)
                except Exception:
                    loc.click(timeout=5000)
                    loc.press("Meta+a")
                    loc.press("Backspace")
                    loc.type(text, delay=12)
            else:
                loc.click(timeout=5000)
                loc.type(text, delay=12)
            if press_return:
                loc.press("Enter")
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=1500)
                except Exception:
                    pass
            return {
                "status": "typed",
                "target": target or ref or selector,
                "ref": ref or meta.get("ref", ""),
                "length": len(text),
                "pressed_return": press_return,
                "url": page.url,
                "title": page.title(),
            }

        return self._run(work)

    def select_option(
        self,
        value: str,
        target: str = "",
        selector: str = "",
        ref: str = "",
    ) -> dict[str, Any]:
        """Select a <select> dropdown option by value or visible label."""

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            loc, _ = self._resolve_locator(
                page, target=target, selector=selector, ref=ref, role="combobox"
            )
            try:
                chosen = loc.select_option(label=value, timeout=5000)
            except Exception:
                chosen = loc.select_option(value=value, timeout=5000)
            return {"status": "selected", "chosen": chosen, "url": page.url}

        return self._run(work)

    def press_key(
        self,
        key: str,
        target: str = "",
        selector: str = "",
        ref: str = "",
    ) -> dict[str, Any]:
        """Press a keyboard key (e.g. 'Enter', 'Escape', 'Tab', 'ArrowDown') in the active page."""

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            if target or selector or ref:
                loc, _ = self._resolve_locator(page, target=target, selector=selector, ref=ref)
                loc.press(key, timeout=5000)
            else:
                page.keyboard.press(key)
            return {"status": "pressed", "key": key, "url": page.url}

        return self._run(work)

    def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        """Scroll the active web page smoothly using DOM scrollBy."""
        dir_norm = direction.strip().lower()
        amt = max(50, min(5000, int(amount)))
        dx, dy = 0, 0
        if dir_norm == "down":
            dy = amt
        elif dir_norm == "up":
            dy = -amt
        elif dir_norm == "right":
            dx = amt
        elif dir_norm == "left":
            dx = -amt
        else:
            return {"error": "direction must be 'down', 'up', 'left', or 'right'"}

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            pos = page.evaluate(
                "({dx, dy}) => { window.scrollBy(dx, dy); return {x: window.scrollX, y: window.scrollY}; }",
                {"dx": dx, "dy": dy},
            )
            return {"status": "scrolled", "direction": dir_norm, "scroll": pos}

        return self._run(work)

    def eval_js(self, script: str) -> dict[str, Any]:
        """Evaluate JavaScript in the active web page DOM and return the result."""
        if not script.strip():
            return {"error": "script cannot be empty"}

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            # Wrap multi-statement bodies transparently if caller passed an expression or statements.
            code = script.strip()
            result = page.evaluate(f"() => ({code})" if "\n" not in code and ";" not in code else f"() => {{ {code} }}")
            return {"status": "ok", "url": page.url, "result": result}

        return self._run(work)

    def screenshot(self, path: str = "", full_page: bool = False) -> dict[str, Any]:
        """Capture a 1:1 CSS-pixel screenshot of the browser page for visual inspection."""
        out_path = Path(path).expanduser() if path.strip() else self.screenshot_path

        def work() -> dict[str, Any]:
            page = self._ensure_page()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(out_path), full_page=full_page)
            vp = page.viewport_size or {"width": 1280, "height": 800}
            return {
                "status": "captured",
                "path": str(out_path),
                "width": vp["width"],
                "height": vp["height"],
                "coordinate_space": "viewport_css",
                "url": page.url,
                "title": page.title(),
            }

        return self._run(work)


_SHARED_LOCK = threading.Lock()
_SHARED_CONTROLLER: BrowserController | None = None


def get_shared_browser_controller(
    cdp_url: str = DEFAULT_CDP_URL,
    headless: bool | None = None,
) -> BrowserController:
    """Return process-wide shared BrowserController instance."""
    global _SHARED_CONTROLLER
    with _SHARED_LOCK:
        if _SHARED_CONTROLLER is None:
            resolved_headless = (
                headless
                if headless is not None
                else os.environ.get("JARVIS_BROWSER_HEADLESS", "").strip() in ("1", "true", "yes")
            )
            _SHARED_CONTROLLER = BrowserController(
                cdp_url=cdp_url,
                headless=resolved_headless,
            )
        return _SHARED_CONTROLLER


def create_mcp_server(controller: BrowserController | None = None) -> MCPServer:
    """Build the official MCP stdio/HTTP server backed by Playwright + CDP."""
    mcp = MCPServer(
        "playwright",
        instructions=(
            "Playwright and Chrome DevTools Protocol (CDP) browser automation server. "
            "Use browser_snapshot before clicking or filling by 'ref' (e.g. e1) or selector."
        ),
    )

    def ctrl() -> BrowserController:
        return controller or get_shared_browser_controller()

    def _as_json(data: dict[str, Any]) -> str:
        return json.dumps(data, ensure_ascii=False)

    @mcp.tool(description="Navigate the active browser tab (or open a new tab) to an http/https URL.")
    def browser_navigate(url: str, new_tab: bool = False) -> str:
        return _as_json(ctrl().navigate(url=url, new_tab=new_tab))

    @mcp.tool(description="List, switch, open, or close open browser tabs.")
    def browser_tabs(action: str = "list", index: int | None = None, url: str = "") -> str:
        return _as_json(ctrl().manage_tabs(action=action, index=index, url=url))

    @mcp.tool(description="Inspect live DOM elements and return interactive refs (e1, e2...), ARIA roles, labels, selectors, and screen coordinates.")
    def browser_snapshot(
        filter_text: str = "",
        role: str = "",
        max_elements: int = 60,
        include_text: bool = True,
    ) -> str:
        return _as_json(
            ctrl().inspect_dom(
                filter_text=filter_text,
                role=role,
                max_elements=max_elements,
                include_text=include_text,
            )
        )

    @mcp.tool(description="Click a DOM element directly by snapshot ref (e.g. 'e1'), CSS selector, visible text, or ARIA role+target.")
    def browser_click(
        target: str = "",
        selector: str = "",
        ref: str = "",
        role: str = "",
        button: str = "left",
        double_click: bool = False,
    ) -> str:
        return _as_json(
            ctrl().click_element(
                target=target,
                selector=selector,
                ref=ref,
                role=role,
                button=button,
                double_click=double_click,
            )
        )

    @mcp.tool(description="Focus and type/fill text into a web form input, search bar, textarea, or editable element.")
    def browser_type(
        text: str,
        target: str = "",
        selector: str = "",
        ref: str = "",
        role: str = "",
        clear_first: bool = True,
        press_return: bool = False,
    ) -> str:
        return _as_json(
            ctrl().type_element(
                text=text,
                target=target,
                selector=selector,
                ref=ref,
                role=role,
                clear_first=clear_first,
                press_return=press_return,
            )
        )

    @mcp.tool(description="Select an option in a <select> dropdown element by label or value.")
    def browser_select_option(
        value: str,
        target: str = "",
        selector: str = "",
        ref: str = "",
    ) -> str:
        return _as_json(
            ctrl().select_option(value=value, target=target, selector=selector, ref=ref)
        )

    @mcp.tool(description="Press a keyboard key (e.g. 'Enter', 'Escape', 'Tab', 'ArrowDown') in the active web page.")
    def browser_press_key(
        key: str,
        target: str = "",
        selector: str = "",
        ref: str = "",
    ) -> str:
        return _as_json(
            ctrl().press_key(key=key, target=target, selector=selector, ref=ref)
        )

    @mcp.tool(description="Scroll the active web page up, down, left, or right.")
    def browser_scroll(direction: str = "down", amount: int = 600) -> str:
        return _as_json(ctrl().scroll(direction=direction, amount=amount))

    @mcp.tool(description="Evaluate JavaScript in the active browser tab and return JSON-serializable output.")
    def browser_eval(script: str) -> str:
        return _as_json(ctrl().eval_js(script))

    @mcp.tool(description="Capture a 1:1 CSS viewport screenshot of the active web page.")
    def browser_screenshot(path: str = "", full_page: bool = False) -> str:
        return _as_json(ctrl().screenshot(path=path, full_page=full_page))

    @mcp.tool(description="Connect Playwright to a running browser exposing Chrome DevTools Protocol (e.g. http://127.0.0.1:9222).")
    def browser_connect_cdp(cdp_url: str = DEFAULT_CDP_URL) -> str:
        return _as_json(ctrl().connect_cdp(cdp_url=cdp_url))

    return mcp


def main(argv: list[str] | None = None) -> int:
    transport = "stdio"
    if argv and "--http" in argv:
        transport = "streamable-http"
    server = create_mcp_server()
    server.run(transport=transport)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
