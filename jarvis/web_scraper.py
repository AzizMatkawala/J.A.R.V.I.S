"""Scrapling-powered web scraping and live price extraction for JARVIS."""

from __future__ import annotations

import re
from typing import Any

_PRICE_RE = re.compile(
    r"(?:£|\$|€|₹|Rs\.?\s*|INR\s*|GBP\s*|USD\s*)\s*\d[\d,]*(?:\.\d{1,2})?"
    r"|\d[\d,]*(?:\.\d{1,2})?\s*(?:INR|GBP|USD|EUR)",
    re.IGNORECASE,
)


def _clean_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def extract_prices_from_html(html: str, limit: int = 25) -> list[dict[str, str]]:
    """Extract structured currency price mentions alongside their nearest container context."""
    from scrapling import Selector

    doc = Selector(html)
    seen: set[tuple[str, str]] = set()
    results: list[dict[str, str]] = []

    for node in doc.css("article, li, tr, div, span, p, td, strong, a"):
        raw = _clean_whitespace(node.get_all_text())
        if not raw or len(raw) > 260:
            continue
        match = _PRICE_RE.search(raw)
        if not match:
            continue
        price = _clean_whitespace(match.group(0))
        ctx_node = node.parent if node.parent is not None and len(raw) < 24 else node
        context = _clean_whitespace(ctx_node.get_all_text())[:180]
        key = (price, context[:80])
        if key in seen:
            continue
        seen.add(key)
        results.append({"price": price, "context": context})
        if len(results) >= limit:
            break
    return results


def parse_scraped_html(
    html: str,
    url: str = "",
    status: int = 200,
    selector: str = "",
    extract_prices: bool = False,
    max_chars: int = 4000,
) -> dict[str, Any]:
    """Parse raw HTML with Scrapling Selector into clean Markdown, CSS matches, and prices."""
    from markdownify import markdownify as html_to_markdown
    from scrapling import Selector

    doc = Selector(html, url=url) if url else Selector(html)
    title = _clean_whitespace(str(doc.css("title::text").get() or ""))

    matches: list[str] = []
    if selector.strip():
        for el in doc.css(selector.strip())[:40]:
            txt = _clean_whitespace(el.get_all_text())
            if txt:
                matches.append(txt[:400])

    # Strip scripts/styles for readable Markdown output
    clean_html = re.sub(r"<(script|style|noscript)\b[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
    markdown = re.sub(r"\n{3,}", "\n\n", html_to_markdown(clean_html, heading_style="ATX")).strip()

    out: dict[str, Any] = {
        "status": "ok",
        "http_status": status,
        "url": url,
        "title": title,
        "markdown": markdown[: max(200, int(max_chars))],
    }
    if selector.strip():
        out["selector"] = selector.strip()
        out["matches"] = matches
        out["match_count"] = len(matches)
    if extract_prices:
        prices = extract_prices_from_html(html)
        out["prices"] = prices
        out["price_count"] = len(prices)
    return out


def scrape_webpage(
    url: str,
    selector: str = "",
    extract_prices: bool = False,
    stealth: bool = False,
    timeout: float = 20.0,
    max_chars: int = 4000,
) -> dict[str, Any]:
    """Fetch a webpage via Scrapling (HTTP TLS impersonation or headless StealthyFetcher)."""
    target = url.strip()
    if not target.startswith(("http://", "https://")):
        return {"error": "URL must start with https:// or http://"}

    try:
        from scrapling.fetchers import Fetcher, StealthyFetcher
    except ImportError:
        return {"error": "Optional scraper dependencies missing. Run: pip install 'jarvis-assistant[scraper]'"}

    if stealth:
        resp = StealthyFetcher.fetch(
            target,
            headless=True,
            network_idle=False,
            timeout=int(max(5.0, float(timeout)) * 1000),
        )
    else:
        resp = Fetcher.get(target, stealthy_headers=True, timeout=float(timeout))

    body = getattr(resp, "html_content", None) or getattr(resp, "text", None) or ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    status_code = int(getattr(resp, "status", 200) or 200)
    final_url = str(getattr(resp, "url", target) or target)
    return parse_scraped_html(
        str(body),
        url=final_url,
        status=status_code,
        selector=selector,
        extract_prices=extract_prices,
        max_chars=max_chars,
    )
