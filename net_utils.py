"""Shared URL, text, and network-safety helpers for BBbot.

Only public HTTP(S) resources are fetched by default. Redirects are validated
individually and responses are bounded so a malformed subscription cannot make
the bot download an unlimited response.
"""

import asyncio
import hashlib
import html
import ipaddress
import os
import re
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import aiohttp


_TRACKING_KEYS = {
    "fbclid", "gclid", "dclid", "igshid", "mc_cid", "mc_eid", "mibextid",
    "ref_src", "spm", "ved",
}
_TITLE_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in",
    "is", "it", "of", "on", "or", "that", "the", "this", "to", "with",
}


def canonicalize_url(url):
    """Return a stable article URL without fragments or tracking parameters."""
    try:
        parts = urlsplit(str(url or "").strip())
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return str(url or "").strip()
        host = parts.hostname.encode("idna").decode("ascii").lower()
        port = parts.port
        netloc = host
        if ":" in host and not host.startswith("["):
            netloc = f"[{host}]"
        if port and not ((parts.scheme.lower() == "http" and port == 80)
                         or (parts.scheme.lower() == "https" and port == 443)):
            netloc += f":{port}"
        query = []
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            low = key.lower()
            if low.startswith("utm_") or low in _TRACKING_KEYS:
                continue
            query.append((key, value))
        query.sort()
        path = re.sub(r"/{2,}", "/", parts.path or "/")
        return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(query), ""))
    except (TypeError, ValueError, UnicodeError):
        return str(url or "").strip()


def normalize_title(title):
    text = html.unescape(str(title or "")).casefold()
    return " ".join(re.findall(r"[\w]+", text, flags=re.UNICODE))


def _title_tokens(title):
    return {
        token for token in normalize_title(title).split()
        if token not in _TITLE_STOPWORDS and len(token) > 1
    }


def titles_similar(left, right, threshold=0.86):
    """Conservative cross-source headline similarity (exact, Jaccard, sequence)."""
    a, b = normalize_title(left), normalize_title(right)
    if not a or not b:
        return False
    if a == b:
        return True
    ta, tb = _title_tokens(a), _title_tokens(b)
    if len(ta) >= 4 and len(tb) >= 4:
        union = ta | tb
        intersection = len(ta & tb)
        jaccard = intersection / len(union) if union else 0
        containment = intersection / min(len(ta), len(tb))
        if jaccard >= threshold or (containment >= 0.85 and jaccard >= 0.55):
            return True
    # SequenceMatcher handles small word-order/editing differences. Requiring a
    # reasonable token overlap prevents short generic headlines from colliding.
    from difflib import SequenceMatcher
    return bool(ta & tb) and SequenceMatcher(None, a, b).ratio() >= 0.93


def parse_keywords(value):
    if isinstance(value, (list, tuple, set)):
        raw = value
    else:
        raw = re.split(r"[,\n]", str(value or ""))
    result = []
    seen = set()
    for item in raw:
        keyword = " ".join(str(item).casefold().split())
        if keyword and keyword not in seen:
            seen.add(keyword)
            result.append(keyword)
    return result


def keywords_match(text, keywords):
    haystack = str(text or "").casefold()
    terms = parse_keywords(keywords)
    return any(term in haystack for term in terms)


def stable_hash(value):
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


class _TextExtractor(HTMLParser):
    """Small dependency-free HTML-to-text converter."""

    _SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    _BLOCKS = {
        "article", "aside", "blockquote", "br", "div", "h1", "h2", "h3",
        "h4", "h5", "h6", "header", "footer", "li", "main", "p", "section",
        "tr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip_depth += 1
        elif not self.skip_depth and tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skip_depth:
            self.skip_depth -= 1
        elif not self.skip_depth and tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)

    def text(self):
        lines = [" ".join(line.split()) for line in "".join(self.parts).splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(value, limit=60000):
    parser = _TextExtractor()
    try:
        parser.feed(str(value or "")[:2_000_000])
        parser.close()
        text = parser.text()
    except Exception:
        text = html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
    return text[:limit].strip()


@dataclass
class FetchResult:
    status: int
    url: str
    headers: dict
    body: bytes


async def validate_remote_url(url, *, allow_private=None):
    """Validate scheme, credentials, and every resolved address for a URL."""
    parts = urlsplit(str(url or "").strip())
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("only http:// and https:// URLs are allowed")
    if not parts.hostname:
        raise ValueError("URL has no hostname")
    if parts.username or parts.password:
        raise ValueError("URLs containing credentials are not allowed")
    if allow_private is None:
        allow_private = os.getenv("RSS_ALLOW_PRIVATE_NETWORKS", "").lower() in {
            "1", "true", "yes", "on"
        }
    if allow_private:
        return
    host = parts.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("local/private network URLs are blocked")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = await asyncio.to_thread(
                socket.getaddrinfo, host, parts.port or
                (443 if parts.scheme.lower() == "https" else 80),
                0, socket.SOCK_STREAM,
            )
            addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
        except (socket.gaierror, ValueError, OSError) as exc:
            raise ValueError(f"could not resolve feed host: {exc}") from exc
    if not addresses:
        raise ValueError("URL host did not resolve to an address")
    for address in addresses:
        if not address.is_global:
            raise ValueError("local/private/reserved network URLs are blocked")


async def fetch_bytes(
    session,
    url,
    *,
    headers=None,
    max_bytes=3_000_000,
    max_redirects=5,
    allowed_content=None,
    allow_private=None,
):
    """Fetch a bounded response, validating each redirect destination.

    Returns FetchResult, including status 304 with an empty body. HTTP errors
    raise aiohttp.ClientResponseError with a safely truncated response available
    through the normal exception metadata.
    """
    current = str(url or "").strip()
    request_headers = dict(headers or {})
    for redirect_count in range(max_redirects + 1):
        await validate_remote_url(current, allow_private=allow_private)
        async with session.get(
            current, headers=request_headers, allow_redirects=False
        ) as resp:
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    raise ValueError("redirect response had no Location header")
                if redirect_count >= max_redirects:
                    raise ValueError("too many redirects")
                current = urljoin(str(resp.url), location)
                continue
            if resp.status == 304:
                return FetchResult(304, str(resp.url), dict(resp.headers), b"")
            if resp.status < 200 or resp.status >= 300:
                # Consume only a small error response; never an unlimited body.
                await resp.content.read(4096)
                resp.raise_for_status()
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if allowed_content and not any(
                marker in content_type for marker in allowed_content
            ):
                raise ValueError(f"unexpected Content-Type: {content_type[:100]}")
            length = resp.headers.get("Content-Length")
            if length:
                try:
                    declared_length = int(length)
                except (TypeError, ValueError):
                    declared_length = None
                if declared_length is not None and declared_length > max_bytes:
                    raise ValueError(f"response exceeds {max_bytes} bytes")
            body = bytearray()
            async for chunk in resp.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise ValueError(f"response exceeds {max_bytes} bytes")
            return FetchResult(
                resp.status, str(resp.url), dict(resp.headers), bytes(body)
            )
    raise ValueError("too many redirects")
