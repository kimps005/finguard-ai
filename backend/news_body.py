"""Article bodies for chat. Opens only public web pages, only where robots.txt allows, and never past a login."""

import asyncio
from functools import cache
import hashlib
from ipaddress import IPv4Address, ip_address, ip_network
import logging
import re
import socket
import ssl
from urllib.parse import unquote
import zlib

from bs4 import BeautifulSoup
import httpx

from backend.stock_analysis import WEB_LINK


logger = logging.getLogger(__name__)
ROBOT = "NewsReader"
USER_AGENT = f"{ROBOT}/1.0"
BODY_LIMIT = 4  # per question
ARTICLE_SECONDS = 3  # robots.txt and redirects included
MAX_BYTES = 1024 * 1024
MAX_CHARS = 2000
MIN_CHARS = 100  # less is a notice or a script-rendered shell, not an article
MAX_REDIRECTS = 3
CACHE_TTL = 600
REDIS_SECONDS = 0.3
REDIRECTS = {301, 302, 303, 307, 308}
IPV6_UNICAST = ip_network("2000::/3")
# What a NAT64 network's DNS adds to every IPv4-only host.
NAT64 = ip_network("64:ff9b::/96")
# These carry an IPv4 address that the connection may end up at.
IPV6_TUNNELS = (ip_network("2001::/32"), ip_network("2002::/16"))
CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w-]+)", re.IGNORECASE)
LOGIN = re.compile(r"/(?:[^/]*[_-])?(?:log-?in|sign-?in|sso|auth)(?![a-z])", re.IGNORECASE)
PAYWALL_DATA = re.compile(r'"isAccessibleForFree"\s*:\s*"?false', re.IGNORECASE)
PAYWALL_TEXT = re.compile(
    r"(?:로그인|구독|유료\s?회원|회원\s?가입)[^.\n]{0,20}(?:후|하면|하시면|해야)[^.\n]{0,25}(?:읽|볼 수|보실|보려|이용|열람)"
    r"|(?:구독자|유료\s?회원|유료|회원)\s?전용\s?(?:기사|콘텐츠|서비스)")
HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)
FURNITURE = ["script", "style", "noscript", "template", "header", "footer", "nav", "aside", "button", "iframe",
             "figcaption", "svg"]
BLOCKS = ["p", "div", "br", "li", "section", "h1", "h2", "h3", "h4", "tr", "td", "blockquote"]
ARTICLE = ("[itemprop=articleBody], #articleBody, #article-body, #article-view-content-div, #articleBodyContents, "
           "#newsct_article, #dic_area, #article_body, #articleText, #newsEndContents, .article-body, .article_body, "
           ".articleBody, .article-view-body, .news_body, .view_con, .article_view")


@cache
def _ssl_context():
    return ssl.create_default_context()


def client() -> httpx.AsyncClient:
    """Shares nothing with the broker's client: no headers, cookies, proxies or kept connections."""
    return httpx.AsyncClient(verify=_ssl_context(), trust_env=False, follow_redirects=False,
                             limits=httpx.Limits(max_keepalive_connections=0))


async def resolve(host: str, port: int) -> list[str]:
    rows = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [row[4][0] for row in rows]


def _public(address: str) -> bool:
    ip = ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        return False
    return ip.version == 4 or ip in IPV6_UNICAST and not any(ip in network for network in IPV6_TUNNELS)


def _web_url(value) -> httpx.URL | None:
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, TypeError, ValueError):
        return None
    # httpx drops a scheme's own port, so any port left is another one.
    plain = url.host and "%" not in url.host and url.port is None and not url.userinfo
    return url if url.scheme in ("http", "https") and plain else None


async def _address(url) -> str | None:
    """The address to connect to; None when any of the host's addresses is not public."""
    host = url.raw_host.decode("ascii")
    try:
        ip_address(host)
        return host if _public(host) else None
    except ValueError:
        addresses = await resolve(host, 443 if url.scheme == "https" else 80)
    direct, inside = [], []
    for address in addresses:
        ip = ip_address(address)
        if ip in NAT64:
            # Judged by the IPv4 it leads to, but never connected to.
            inside.append(str(IPv4Address(int(ip) & 0xFFFFFFFF)))
        else:
            direct.append(address)
    if not direct or not all(_public(address) for address in direct + inside):
        return None
    return min(direct, key=lambda address: ":" in address)


async def _get(http, url, accept, *, gate=None) -> tuple[int, httpx.Headers, bytes | None] | None:
    """GET through checked addresses only. The body is None unless it is a whole 200 answer that `accept` takes."""
    for _ in range(MAX_REDIRECTS + 1):
        if (address := await _address(url)) is None or (gate and not await gate(url)):
            return None
        # Connect to the address that was checked, so a second DNS answer cannot move the request, while the
        # Host header, SNI and the certificate check keep the name. Built by hand: no client header or cookie joins.
        host = url.raw_host.decode("ascii")
        request = httpx.Request(
            "GET", url.copy_with(host=address, fragment=None),
            headers={"host": f"[{host}]" if ":" in host else host, "user-agent": USER_AGENT,
                     "accept": "text/html,text/plain;q=0.9", "accept-encoding": "gzip, deflate", "connection": "close"},
            extensions={"sni_hostname": host, "timeout": httpx.Timeout(ARTICLE_SECONDS).as_dict()})
        response = await http.send(request, stream=True, follow_redirects=False, auth=None)
        try:
            if response.status_code not in REDIRECTS:
                body = await _limited(response) if response.status_code == 200 and accept(response.headers) else None
                return response.status_code, response.headers, body
            target = _web_url(url.join(response.headers.get("location", "")))
        finally:
            await response.aclose()
        if target is None or LOGIN.search(target.path):
            return None
        url = target
    return None


async def _limited(response) -> bytes | None:
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding not in ("identity", "", "gzip", "deflate"):
        return None
    length = response.headers.get("content-length", "")
    if length.isdecimal() and int(length) > MAX_BYTES:
        return None
    raw = bytearray()
    async for chunk in response.aiter_raw():
        raw += chunk
        if len(raw) > MAX_BYTES:
            return None
    if encoding in ("identity", ""):
        return bytes(raw)
    body = zlib.decompressobj(zlib.MAX_WBITS | 32).decompress(bytes(raw), MAX_BYTES + 1)
    return body if len(body) <= MAX_BYTES else None


def robots_allow(text: str, path: str) -> bool:
    """RFC 9309: the rules for this robot, else for *; the longest match wins and Allow wins a tie."""
    groups, agents, has_rules = {}, [], False
    for line in text.lstrip("﻿").splitlines():
        field, _, value = line.split("#", 1)[0].partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if has_rules:
                agents, has_rules = [], False
            agents.append(value.split("/")[0].strip().lower())
            groups.setdefault(agents[-1], [])
        elif field in ("allow", "disallow"):
            has_rules = True
            for agent in dict.fromkeys(agents):
                if value:
                    groups[agent].append((field == "allow", unquote(value)))
    chosen = groups.get(ROBOT.lower(), groups.get("*", []))
    path = unquote(path)
    return max(((len(rule), allow) for allow, rule in chosen if _rule_matches(rule, path)), default=(0, True))[1]


def _rule_matches(rule, path):
    end = rule.endswith("$")
    first, *rest = rule.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    if not rest:
        return not end or path == first
    at = len(first)
    for part in rest[:-1]:
        if (found := path.find(part, at)) < 0:
            return False
        at = found + len(part)
    return path.endswith(rest[-1]) and len(path) - len(rest[-1]) >= at if end else path.find(rest[-1], at) >= 0


async def _robots(http, redis, url) -> str | None:
    """The site's robots.txt, "" when it has none, None when it could not be read."""
    root = url.copy_with(raw_path=b"/robots.txt", fragment=None)
    key = _key("robots", root)
    if (text := await _cached(redis, key)) is not None:
        return text
    answer = await _get(http, root, lambda headers: True)
    if answer is None:
        return None
    status, _, body = answer
    if status != 404 and body is None:
        return None
    text = (body or b"").decode("utf-8", "replace")
    _store(redis, key, text)
    return text


def _is_html(headers):
    return headers.get("content-type", "").split(";")[0].strip().lower() in ("text/html", "application/xhtml+xml")


def _charset(content_type, raw):
    declared = CHARSET.search(content_type) or CHARSET.search(raw[:2048].decode("latin-1"))
    name = declared and declared[1].lower()
    # What Korean sites call EUC-KR is its superset.
    return "cp949" if name in ("euc-kr", "euc_kr", "ks_c_5601-1987") else name


def extract(raw: bytes, content_type: str = "") -> str | None:
    """The article's text, or None for a page that is not one or shows only a part of one."""
    soup = BeautifulSoup(raw, "html.parser", from_encoding=_charset(content_type, raw))
    if any(PAYWALL_DATA.search(tag.string or "") for tag in soup.find_all("script", type="application/ld+json")):
        return None
    for tag in soup.find_all(lambda t: t.name in FURNITURE or t.has_attr("hidden") or HIDDEN.search(t.get("style") or "")):
        if not tag.decomposed:
            tag.decompose()
    candidates = soup.select(ARTICLE) or soup.find_all("article")
    if not candidates:
        # The element whose own paragraphs hold the most text.
        sizes = {}
        for tag in soup.find_all("p"):
            size, _ = sizes.get(id(tag.parent), (0, None))
            sizes[id(tag.parent)] = size + len(tag.get_text()), tag.parent
        candidates = [max(sizes.values(), key=lambda entry: entry[0])[1]] if sizes else []
    if not candidates:
        return None
    best = max(candidates, key=lambda tag: len(tag.get_text()))
    for tag in best.find_all(BLOCKS):
        tag.insert_after("\n")
    text = " ".join(best.get_text().split())
    if len(text) < MIN_CHARS or PAYWALL_TEXT.search(text):
        return None
    if len(text) > MAX_CHARS:
        # Half a number is a wrong number, and half an account number escapes the masks.
        cut = re.search(r"[0-9.,-]*$", text[:MAX_CHARS]).start()
        text = text[:cut] if re.match(r"[0-9.,-]", text[MAX_CHARS]) else text[:MAX_CHARS]
    return text


async def fetch_body(http, redis, url: str) -> str | None:
    """The article's text, at most 2,000 characters; None when it may not or could not be read in 3 seconds."""
    if (target := _web_url(url)) is None:
        return None
    key = _key("body", target)

    async def gate(page):
        text = await _robots(http, redis, page)
        return text is not None and robots_allow(text, page.raw_path.decode("ascii"))

    try:
        async with asyncio.timeout(ARTICLE_SECONDS):
            if (body := await _cached(redis, key)) is not None:
                return body
            answer = await _get(http, target, _is_html, gate=gate)
            if answer is None or answer[2] is None:
                return None
            # Parsing a large page would block every other request.
            body = await asyncio.to_thread(extract, answer[2], answer[1].get("content-type", ""))
    except Exception as exc:
        # Type only: a redirect's URL may carry somebody's token.
        logger.info("Article body unavailable (%s)", type(exc).__name__)
        return None
    if body:
        _store(redis, key, body)
    return body


def _key(kind, url):
    return f"finguard:news:{kind}:v1:{hashlib.sha256(str(url).encode()).hexdigest()}"


async def _cached(redis, key):
    try:
        async with asyncio.timeout(REDIS_SECONDS):
            raw = await redis.get(key)
        return raw.decode() if isinstance(raw, bytes) else raw
    except Exception:
        logger.warning("News body cache read failed")
        return None


_writes: set[asyncio.Task] = set()


def _store(redis, key, text):
    """Write behind: a slow cache must not cost the body that was already read."""
    async def write():
        try:
            async with asyncio.timeout(REDIS_SECONDS):
                await redis.set(key, text, ex=CACHE_TTL)
        except Exception:
            logger.warning("News body cache write failed")

    task = asyncio.create_task(write())
    _writes.add(task)
    task.add_done_callback(_writes.discard)


class BodyReader:
    """One question's body reads: four in all however many stocks share them, each article once."""

    def __init__(self, stocks: int = 1):
        self.share = BODY_LIMIT // stocks
        self.spare = BODY_LIMIT - self.share * stocks
        self.tasks: dict[str, asyncio.Task] = {}

    async def read(self, external, links, deadline) -> None:
        """Read the first links, within this stock's share and then what the others left, until `deadline`."""
        loop = asyncio.get_running_loop()
        links = [link for link in dict.fromkeys(links) if WEB_LINK.match(link or "")]
        started, share = [], self.share

        def start(link):
            self.tasks[link] = asyncio.create_task(external.read_body(link))
            started.append(self.tasks[link])

        for link in links:
            if share and link not in self.tasks:
                share -= 1
                start(link)
        self.spare += share
        try:
            while True:
                for link in links:
                    if self.spare and link not in self.tasks:
                        self.spare -= 1
                        start(link)
                waiting = [self.tasks[link] for link in links if link in self.tasks and not self.tasks[link].done()]
                if not waiting or loop.time() >= deadline:
                    return
                # Another stock may leave its share meanwhile, so look again as each one finishes.
                await asyncio.wait(waiting, timeout=max(0, deadline - loop.time()),
                                   return_when=asyncio.FIRST_COMPLETED)
        finally:
            # Another stock waiting for one of these ends at the same deadline.
            for task in started:
                task.cancel()

    def body(self, link) -> str | None:
        task = self.tasks.get(link)
        done = task is not None and task.done() and not task.cancelled() and task.exception() is None
        return task.result() if done else None
