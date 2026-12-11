"""Read-only instrument research.

Two inputs are supported:

* a datasheet/manual URL (HTTP/HTTPS only, public hosts only, size/time limited);
* an optional web search (DuckDuckGo HTML) enabled with
  ``LAB_OS_WEB_RESEARCH=1``.

Neither path executes JavaScript, follows file:// URLs, or talks to a LAN
address.  The result is evidence for a proposed profile; a human still has to
confirm the profile, and a separate driver proposal is required before any
actuation is possible.
"""
from __future__ import annotations

import html
import ipaddress
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

MAX_BYTES = 1_000_000
MAX_TEXT = 60_000
TIMEOUT_SEC = 10.0
BLOCKED_HOSTS = {
    "localhost", "localhost.localdomain", "metadata.google.internal",
    "instance-data", "169.254.169.254",
}
ALLOWED_CONTENT_TYPES = {
    "text/html", "application/xhtml+xml", "text/plain", "application/json",
}
DOCUMENT_REJECTS = {
    "application/pdf": "PDF is not parsed here; download it and provide the relevant text",
    "application/zip": "archives are not opened",
}


class ResearchError(ValueError):
    pass


class ResearchDisabled(ResearchError):
    pass


def _validate_url(url: str) -> urllib.parse.ParseResult:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except ValueError as exc:
        raise ResearchError(f"invalid URL: {exc}") from exc
    if parsed.scheme not in ("http", "https"):
        raise ResearchError("only http and https URLs are allowed")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ResearchError("URL has no host")
    if host in BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        raise ResearchError("local/metadata hosts are not allowed")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        _check_ip(literal)
        return parsed
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ResearchError(f"could not resolve host: {exc}") from exc
    for info in infos:
        try:
            _check_ip(ipaddress.ip_address(info[4][0]))
        except ValueError:
            continue
    return parsed


def _check_ip(address) -> None:
    if (address.is_private or address.is_loopback or address.is_link_local
            or address.is_multicast or address.is_reserved or address.is_unspecified):
        raise ResearchError("private, loopback, link-local and reserved addresses are not allowed")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_raw(url: str, *, timeout: float = TIMEOUT_SEC,
               max_bytes: int = MAX_BYTES) -> dict:
    _validate_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "lab-os-instrument-research/1.0 (read-only datasheet fetch)",
            "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.8",
        },
    )
    opener = urllib.request.build_opener(_SafeRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            final_url = response.geturl()
            _validate_url(final_url)
            content_type = response.headers.get_content_type()
            charset = response.headers.get_content_charset() or "utf-8"
            raw = response.read(max_bytes + 1)
    except ResearchError:
        raise
    except urllib.error.HTTPError as exc:
        raise ResearchError(f"fetch failed: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ResearchError(f"fetch failed: {exc.reason}") from exc
    except OSError as exc:
        raise ResearchError(f"fetch failed: {exc}") from exc
    if content_type in DOCUMENT_REJECTS:
        raise ResearchError(DOCUMENT_REJECTS[content_type])
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise ResearchError(f"unsupported content type '{content_type}'")
    truncated = len(raw) > max_bytes
    return {
        "url": url,
        "final_url": final_url,
        "content_type": content_type,
        "charset": charset,
        "body": raw[:max_bytes],
        "truncated": truncated,
    }


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "section", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4", "section", "article"):
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
            return
        self.parts.append(data)


def _decode(raw: dict) -> str:
    try:
        return raw["body"].decode(raw.get("charset") or "utf-8", errors="replace")
    except LookupError:
        return raw["body"].decode("utf-8", errors="replace")


def _collapse(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def fetch_document(url: str, *, timeout: float = TIMEOUT_SEC,
                   max_bytes: int = MAX_BYTES) -> dict:
    raw = _fetch_raw(url, timeout=timeout, max_bytes=max_bytes)
    text = _decode(raw)
    title = ""
    if raw["content_type"] in ("text/html", "application/xhtml+xml"):
        parser = _TextExtractor()
        try:
            parser.feed(text)
        except Exception:  # noqa: BLE001 - malformed HTML is still evidence
            pass
        title = _collapse(html.unescape(parser.title))
        text = _collapse("".join(parser.parts))
    else:
        text = _collapse(text)
    truncated = raw["truncated"] or len(text) > MAX_TEXT
    return {
        "url": raw["url"],
        "final_url": raw["final_url"],
        "content_type": raw["content_type"],
        "title": title[:300],
        "text": text[:MAX_TEXT],
        "truncated": truncated,
        "note": "document text is evidence, not a verified command set",
    }


class _SearchParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self._current = None
        self._field = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        if "result__a" in classes:
            self._current = {"title": "", "url": attrs.get("href") or "", "snippet": ""}
            self._field = "title"
        elif "result__snippet" in classes and self.results:
            self._current = self.results[-1]
            self._field = "snippet"

    def handle_endtag(self, tag):
        if tag.lower() == "a":
            if self._current is not None and self._field == "title":
                if self._current.get("title"):
                    self.results.append(self._current)
                self._current = None
            self._field = None

    def handle_data(self, data):
        if self._current is not None and self._field:
            self._current[self._field] += data


def _decode_result_url(href: str) -> str:
    href = html.unescape(href or "").strip()
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg")
        if target:
            return urllib.parse.unquote(target[0])
    return href


def search_web(query: str, limit: int = 5) -> dict:
    if os.getenv("LAB_OS_WEB_RESEARCH") != "1":
        raise ResearchDisabled(
            "web search is disabled; set LAB_OS_WEB_RESEARCH=1 or provide a datasheet URL"
        )
    query = str(query or "").strip()
    if not query or len(query) > 300:
        raise ResearchError("query must be 1-300 characters")
    limit = max(1, min(int(limit), 8))
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query)
    raw = _fetch_raw(url, max_bytes=2 * MAX_BYTES)
    parser = _SearchParser()
    try:
        parser.feed(_decode(raw))
    except Exception:  # noqa: BLE001
        pass
    results = []
    seen = set()
    for item in parser.results:
        target = _decode_result_url(item.get("url") or "")
        if not target.startswith(("http://", "https://")) or target in seen:
            continue
        seen.add(target)
        results.append({
            "title": _collapse(html.unescape(item.get("title") or ""))[:200],
            "url": target[:1000],
            "snippet": _collapse(html.unescape(item.get("snippet") or ""))[:500],
        })
        if len(results) >= limit:
            break
    return {
        "query": query,
        "provider": "duckduckgo-html",
        "results": results,
        "note": "search snippets are leads; fetch the vendor document before proposing a profile",
    }

