"""Web tools: fetch pages and search the web (stdlib-safe, requests-based).

web_fetch pulls a URL and strips it down to readable text.
web_search queries DuckDuckGo's HTML endpoint and parses the result
links + snippets with regex (no bs4 dependency). If the endpoint changes
or blocks the request, the tool degrades to a clear error message the
model can react to instead of fake results.
"""

from __future__ import annotations

import html
import re

import requests

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def strip_html(page: str) -> str:
    """Very small HTML -> text conversion (script/style dropped)."""
    page = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    page = re.sub(r"(?s)<!--.*?-->", " ", page)
    page = re.sub(r"(?i)<(br|/p|/div|/li|/h[1-6])[^>]*>", "\n", page)
    page = re.sub(r"(?s)<[^>]+>", " ", page)
    page = html.unescape(page)
    page = re.sub(r"[ \t]+", " ", page)
    page = re.sub(r"\n\s*\n+", "\n\n", page)
    return page.strip()


def web_fetch(url: str, max_chars: int = 12000, timeout: int = 20) -> str:
    """Fetch a URL; returns status line + readable text."""
    try:
        resp = requests.get(
            url, timeout=timeout, allow_redirects=True,
            headers={"User-Agent": UA, "Accept": "text/html,application/json,text/plain"},
        )
    except requests.RequestException as exc:
        return f"ERROR fetching {url}: {exc}"
    content_type = resp.headers.get("content-type", "")
    body = resp.text or ""
    if "html" in content_type:
        body = strip_html(body)
    return f"HTTP {resp.status_code} {url} ({len(body)} chars)\n\n{body[:max_chars]}"


_RESULT_RE = re.compile(
    r'(?s)<a[^>]+class="result__a"[^>]+href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>.*?'
    r'class="result__snippet"[^>]*>(?P<snippet>.*?)</(?:a|div|span)>'
)


def web_search(query: str, max_results: int = 6, timeout: int = 20) -> str:
    """Search DuckDuckGo; returns 'title - url\nsnippet' blocks."""
    try:
        resp = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query}, timeout=timeout,
            headers={"User-Agent": UA},
        )
    except requests.RequestException as exc:
        return f"ERROR searching for {query!r}: {exc}"
    if resp.status_code != 200:
        return f"ERROR: search returned HTTP {resp.status_code}; try web_fetch on a known site instead"
    results: list[tuple[str, str, str]] = []
    for match in _RESULT_RE.finditer(resp.text):
        title = strip_html(match.group("title"))[:120]
        snippet = strip_html(match.group("snippet"))[:280]
        href = html.unescape(match.group("href"))
        # DuckDuckGo wraps links in /l/?uddg=<encoded>
        wrapped = re.search(r"[?&]uddg=([^&]+)", href)
        if wrapped:
            import urllib.parse
            href = urllib.parse.unquote(wrapped.group(1))
        if title and href:
            results.append((title, href, snippet))
        if len(results) >= max_results:
            break
    if not results:
        return (f"No parsed results for {query!r} (endpoint may have changed). "
                "Try web_fetch on a relevant URL instead.")
    blocks = [f"{i}. {title}\n   {href}\n   {snippet}" for i, (title, href, snippet) in enumerate(results, 1)]
    return "\n\n".join(blocks)
