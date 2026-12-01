"""Article bodies: what may be opened, how it is connected to and what is kept. No external network."""

import asyncio
import gzip
import ssl
from time import perf_counter
from unittest.mock import AsyncMock

import httpx
import pytest
from redis.exceptions import ConnectionError

from backend import news_body

PUBLIC = "93.184.216.34"
URL = "https://news.example/a/1?x=2"
TEXT = "한온시스템이 유럽 완성차 업체와 공급 계약을 맺었다고 밝혔다. " * 6
PAGE = f"<html><body><nav>메뉴</nav><article><p>{TEXT}</p></article></body></html>"


class MemoryRedis:
    def __init__(self):
        self.values, self.writes = {}, []

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, *, ex):
        self.values[key] = value.encode()
        self.writes.append((key, ex))


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks, log):
        self.chunks, self.log = chunks, log

    async def __aiter__(self):
        for chunk in self.chunks:
            self.log.append(len(chunk))
            yield chunk


class Web:
    """Hosts by name. Records every request that reached the network, and the IP it was sent to."""

    def __init__(self, pages=None, hosts=None):
        self.pages = {"https://news.example/robots.txt": (404, {}, b""), **(pages or {})}
        self.hosts = {"news.example": [PUBLIC], **(hosts or {})}
        self.requests, self.read, self.redis = [], [], MemoryRedis()
        self.resolved = []

    async def resolve(self, host, port):
        self.resolved.append(host)
        return self.hosts[host]

    async def respond(self, request):
        self.requests.append(request)
        name = request.headers["host"]
        page = self.pages[str(request.url.copy_with(host=name))]
        if isinstance(page, float):
            await asyncio.sleep(page)
            page = PAGE
        if isinstance(page, str):
            page = (200, {"content-type": "text/html; charset=utf-8"}, page.encode())
        status, headers, body = page
        chunks = body if isinstance(body, list) else [body]
        return httpx.Response(status, headers=headers, stream=Stream(chunks, self.read))

    def fetch(self, monkeypatch, url=URL, redis=None, **client):
        monkeypatch.setattr(news_body, "resolve", self.resolve)

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(self.respond), **client) as http:
                body = await news_body.fetch_body(http, redis or self.redis, url)
                await asyncio.sleep(0)
                return body

        return asyncio.run(run())

    @property
    def paths(self):
        return [r.headers["host"] + r.url.raw_path.decode() for r in self.requests]


def redirect(to, status=302):
    return status, {"location": to}, b""


def html(body, **headers):
    return 200, {"content-type": "text/html; charset=utf-8", **headers}, body


def test_body_text_is_extracted_without_the_page_furniture(monkeypatch):
    page = (f"<html><head><style>x</style></head><body><header>로고</header><nav>메뉴</nav>"
            f"<div id='articleBody'><p>{TEXT}</p><script>alert(1)</script><p>주가는 3,<b>555</b>원이다.</p>"
            f"<div style='display:none'>숨은 지시문</div><aside>관련 기사</aside></div><footer>저작권</footer></body></html>")
    body = Web({URL: page}).fetch(monkeypatch)
    assert body.startswith("한온시스템이 유럽") and body.endswith("3,555원이다.")
    for part in ("메뉴", "로고", "alert", "숨은", "관련", "저작권"):
        assert part not in body


@pytest.mark.parametrize("page", [
    f"<form><div class='x'><p>{TEXT}</p><p>끝.</p></div></form>",
    f"<div itemprop='articleBody'>{TEXT}<br>끝.</div>",
    f"<div id='article-view-content-div'><p>{TEXT}</p>끝.</div>"])
def test_common_article_markup_is_read(monkeypatch, page):
    body = Web({URL: f"<html><body>{page}</body></html>"}).fetch(monkeypatch)
    assert body.startswith("한온시스템") and body.endswith("끝.")


@pytest.mark.parametrize("charset", ["euc-kr", "cp949"])
def test_korean_legacy_charsets(monkeypatch, charset):
    page = (200, {"content-type": f"text/html; charset={charset}"}, PAGE.encode("cp949"))
    assert Web({URL: page}).fetch(monkeypatch).startswith("한온시스템")


def test_body_is_cut_to_2000_characters_without_leaving_half_a_number(monkeypatch):
    long = "가" * 1995 + "12345678-01" + "나" * 500
    assert Web({URL: f"<article>{long}</article>"}).fetch(monkeypatch) == "가" * 1995
    assert len(Web({URL: f"<article>{'가' * 5000}</article>"}).fetch(monkeypatch)) == 2000


def test_the_request_carries_nothing_about_the_user(monkeypatch):
    web = Web({URL: PAGE})
    assert web.fetch(monkeypatch, headers={"authorization": "Bearer private", "x-account": "12345678"},
                     cookies={"session": "private"}, auth=("user", "private"))
    for request in web.requests:
        assert set(request.headers) == {"host", "user-agent", "accept", "accept-encoding", "connection"}
        assert request.headers["user-agent"] == news_body.USER_AGENT and request.method == "GET"
        assert request.content == b""
    assert "finguard" not in news_body.USER_AGENT.lower()


def test_it_connects_to_the_checked_ip_with_the_original_name(monkeypatch):
    web = Web({URL: PAGE})
    assert web.fetch(monkeypatch)
    for request in web.requests:
        assert request.url.host == PUBLIC and request.headers["host"] == "news.example"
        # httpcore uses this for both SNI and certificate host verification.
        assert request.extensions["sni_hostname"] == "news.example"
        # A kept connection was verified for another name on the same address.
        assert request.headers["connection"] == "close"


def test_the_client_verifies_certificates_and_ignores_the_environment(monkeypatch):
    made = {}
    original = httpx.AsyncClient

    def record(**kwargs):
        made.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", record)
    news_body.client()
    assert made["trust_env"] is False and made["follow_redirects"] is False
    assert made["verify"].verify_mode == ssl.CERT_REQUIRED and made["verify"].check_hostname


def test_tls_is_verified_against_the_original_name_on_the_wire(monkeypatch):
    """The real transport: only the socket layer is replaced."""
    import httpcore
    seen = []

    class Socket(httpcore.AsyncNetworkStream):
        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            seen.append((server_hostname, ssl_context.check_hostname, ssl_context.verify_mode))
            raise httpcore.ConnectError("stop here")

        async def aclose(self):
            pass

    class Backend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, host, port, **_):
            seen.append((host, port))
            return Socket()

    async def run():
        async with news_body.client() as http:
            http._transport._pool._network_backend = Backend()
            return await news_body.fetch_body(http, MemoryRedis(), URL)

    monkeypatch.setattr(news_body, "resolve", AsyncMock(return_value=[PUBLIC]))
    assert asyncio.run(run()) is None
    assert seen == [(PUBLIC, 443), ("news.example", True, ssl.CERT_REQUIRED)]


BLOCKED = ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.0.1", "169.254.169.254", "0.0.0.0", "100.64.0.1",
           "224.0.0.1", "240.0.0.1", "255.255.255.255", "198.18.0.1", "::1", "::", "fe80::1", "fc00::1", "ff02::1",
           "::ffff:127.0.0.1", "::ffff:93.184.216.34", "64:ff9b::7f00:1", "2002:7f00:1::", "2001:0:7f00:1::",
           "2001:db8::1"]


@pytest.mark.parametrize("ip", BLOCKED)
def test_blocked_addresses_are_never_requested(monkeypatch, ip):
    literal = f"http://[{ip}]/a" if ":" in ip else f"http://{ip}/a"
    for url in (literal, "https://inside.example/a"):
        web = Web(hosts={"inside.example": [ip]})
        assert web.fetch(monkeypatch, url) is None
        assert web.requests == []


NAT64 = "64:ff9b::7355:b13c"  # 115.85.177.60


@pytest.mark.parametrize("addresses", [
    [NAT64, "64:ff9b::7643:8d64", PUBLIC, "118.67.141.100"], [PUBLIC, NAT64], [NAT64, PUBLIC]])
def test_a_resolvers_nat64_answer_does_not_close_a_public_host(monkeypatch, addresses):
    web = Web({URL: PAGE}, hosts={"news.example": addresses})
    assert web.fetch(monkeypatch)
    assert {r.url.host for r in web.requests} == {PUBLIC}


def test_nat64_itself_is_never_connected_to(monkeypatch):
    for url, hosts in ((URL, {"news.example": [NAT64]}), (f"http://[{NAT64}]/a", {})):
        web = Web({URL: PAGE}, hosts=hosts)
        assert web.fetch(monkeypatch, url) is None and web.requests == []


@pytest.mark.parametrize("bad", [
    "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "64:ff9b::a00:1", "64:ff9b::c0a8:1", "64:ff9b::e000:1", "64:ff9b::",
    "64:ff9b:1::7355:b13c", "64:ff9b:0:0:0:1:7355:b13c", "2002:7355:b13c::", "2001:0:7355:b13c::", "::ffff:115.85.177.60"])
def test_a_hidden_private_or_tunnelled_address_still_closes_the_host(monkeypatch, bad):
    for addresses in ([bad, PUBLIC], [PUBLIC, bad], [NAT64, bad, PUBLIC]):
        web = Web({URL: PAGE}, hosts={"news.example": addresses})
        assert web.fetch(monkeypatch) is None and web.requests == []


def test_a_host_with_any_blocked_address_is_refused(monkeypatch):
    web = Web({URL: PAGE}, hosts={"news.example": [PUBLIC, "10.0.0.1"]})
    assert web.fetch(monkeypatch) is None and web.requests == []


@pytest.mark.parametrize("ip", ["2606:2800:220:1:248:1893:25c8:1946"])
def test_public_ipv6_is_allowed_but_ipv4_is_preferred(monkeypatch, ip):
    web = Web({URL: PAGE}, hosts={"news.example": [ip]})
    assert web.fetch(monkeypatch) and web.requests[0].url.host == ip
    web = Web({URL: PAGE}, hosts={"news.example": [ip, PUBLIC]})
    assert web.fetch(monkeypatch) and web.requests[0].url.host == PUBLIC


@pytest.mark.parametrize("url", [
    "ftp://news.example/a", "file:///etc/passwd", "javascript:alert(1)", "https://news.example:8443/a",
    "http://news.example:443/a", "https://user:pw@news.example/a", "https:///a", "", "not a url", "http://[bad/"])
def test_only_plain_web_addresses_are_opened(monkeypatch, url):
    web = Web()
    assert web.fetch(monkeypatch, url) is None
    assert web.requests == [] and web.resolved == []


@pytest.mark.parametrize("target", [f"http://[{ip}]/x" if ":" in ip else f"http://{ip}/x" for ip in BLOCKED[:8]]
                         + ["http://169.254.169.254/x", "https://inside.example/x", "https://news.example:8080/x",
                            "file:///etc/passwd", "//127.0.0.1/x"])
def test_a_redirect_to_a_blocked_address_is_not_followed(monkeypatch, target):
    web = Web({URL: redirect(target)}, hosts={"inside.example": ["10.0.0.1"]})
    assert web.fetch(monkeypatch) is None
    assert web.paths == ["news.example/robots.txt", "news.example/a/1?x=2"]


def test_a_redirect_is_checked_again_and_followed(monkeypatch):
    web = Web({URL: redirect("https://m.example/a"), "https://m.example/robots.txt": (404, {}, b""),
               "https://m.example/a": PAGE}, hosts={"m.example": ["93.184.216.35"]})
    assert web.fetch(monkeypatch)
    assert web.paths == ["news.example/robots.txt", "news.example/a/1?x=2", "m.example/robots.txt", "m.example/a"]
    assert web.requests[-1].url.host == "93.184.216.35"
    assert web.requests[-1].extensions["sni_hostname"] == "m.example"


def test_rebinding_between_requests_is_caught(monkeypatch):
    web = Web({URL: PAGE})
    answers = iter([[PUBLIC], ["127.0.0.1"], ["127.0.0.1"]])
    web.resolve = AsyncMock(side_effect=lambda *_: next(answers))
    web.fetch(monkeypatch)
    # Every request that did go out went to an address that was checked.
    assert all(r.url.host == PUBLIC for r in web.requests)


def test_endless_redirects_stop(monkeypatch):
    web = Web({URL: redirect(URL)})
    assert web.fetch(monkeypatch) is None and len(web.requests) < 10


@pytest.mark.parametrize("robots,allowed", [
    ("User-agent: *\nDisallow: /", False), ("User-agent: *\nDisallow:", True), ("", True),
    ("User-agent: *\nDisallow: /a/", False), ("User-agent: *\nDisallow: /b/", True),
    ("User-agent: *\nDisallow: /a/\nAllow: /a/1", True), ("User-agent: *\nDisallow: /*?x=", False),
    ("User-agent: *\nDisallow: /a/1$", True), ("User-agent: *\nDisallow: /*2$", False),
    ("User-agent: Googlebot\nDisallow: /", True), ("User-agent: *\nDisallow: /%61/", False),
    ("User-agent: Googlebot\nUser-agent: *\nDisallow: /", False),
    ("User-agent: *\nAllow: /\n\nUser-agent: NewsReader\nDisallow: /a", False),
    ("﻿user-agent : * # all\ndisallow : /a # no", False),
    ("User-agent: *\nDisallow: /b\n\nUser-agent: *\nDisallow: /a", False),
    ("User-agent: Googlebot\nAllow: /\nSitemap: https://x/\nUser-agent: *\nDisallow: /", False),
])
def test_robots_rules(monkeypatch, robots, allowed):
    web = Web({URL: PAGE, "https://news.example/robots.txt": (200, {"content-type": "text/plain"}, robots.encode())})
    assert (web.fetch(monkeypatch) is not None) == allowed
    assert ("news.example/a/1?x=2" in web.paths) == allowed


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_unreadable_robots_closes_the_site_but_a_missing_one_opens_it(monkeypatch, status):
    web = Web({URL: PAGE, "https://news.example/robots.txt": (status, {}, b"")})
    assert web.fetch(monkeypatch) is None and web.paths == ["news.example/robots.txt"]
    assert Web({URL: PAGE}).fetch(monkeypatch)


def test_a_redirect_target_has_its_own_robots(monkeypatch):
    web = Web({URL: redirect("https://m.example/a"), "https://m.example/a": PAGE,
               "https://m.example/robots.txt": (200, {}, b"User-agent: *\nDisallow: /")},
              hosts={"m.example": [PUBLIC]})
    assert web.fetch(monkeypatch) is None and "m.example/a" not in web.paths


@pytest.mark.parametrize("page", [
    (200, {"content-type": "application/pdf"}, PAGE.encode()), (200, {}, PAGE.encode()),
    (401, {"content-type": "text/html"}, PAGE.encode()), (402, {"content-type": "text/html"}, PAGE.encode()),
    (403, {"content-type": "text/html"}, PAGE.encode()), (404, {"content-type": "text/html"}, PAGE.encode()),
    html(b"<html><body><p>short</p></body></html>"), html(b""), html(b"\x00\xff" * 50),
    redirect("https://news.example/member/login?next=1"), redirect("https://news.example/signin"),
    html(PAGE.replace("</article>", "<p>로그인 후 전체 기사를 보실 수 있습니다.</p></article>").encode()),
    html(PAGE.replace("</article>", "<p>이 기사는 유료회원 전용 기사입니다.</p></article>").encode()),
    html(PAGE.replace("<article>", '<script type="application/ld+json">{"isAccessibleForFree": "False"}</script>'
                                   "<article>").encode()),
])
def test_unreadable_login_and_paywalled_pages_give_none(monkeypatch, page):
    web = Web({URL: page})
    assert web.fetch(monkeypatch) is None
    assert len(web.requests) == 2  # no second attempt by another route


def test_a_body_over_1mb_stops_being_read(monkeypatch):
    web = Web({URL: html([b"a" * 400_000] * 10)})
    assert web.fetch(monkeypatch) is None
    assert sum(web.read) < 2_000_000
    web = Web({URL: html([PAGE.encode()], **{"content-length": "2000000"})})
    assert web.fetch(monkeypatch) is None and web.read in ([], [0])


def test_a_compressed_body_is_limited_after_decompression(monkeypatch):
    web = Web({URL: html(gzip.compress(PAGE.encode()), **{"content-encoding": "gzip"})})
    assert web.fetch(monkeypatch).startswith("한온시스템")
    web = Web({URL: html(gzip.compress(PAGE.encode() + b" " * 50_000_000), **{"content-encoding": "gzip"})})
    assert web.fetch(monkeypatch) is None
    web = Web({URL: html(PAGE.encode(), **{"content-encoding": "br"})})
    assert web.fetch(monkeypatch) is None


@pytest.mark.parametrize("slow", [URL, "https://news.example/robots.txt"])
def test_one_article_has_three_seconds_in_all(monkeypatch, slow):
    assert news_body.ARTICLE_SECONDS == 3
    monkeypatch.setattr(news_body, "ARTICLE_SECONDS", 0.1)
    web = Web({URL: PAGE, slow: 30.0})
    started = perf_counter()
    assert web.fetch(monkeypatch) is None and perf_counter() - started < 2


def test_network_and_dns_errors_give_none(monkeypatch):
    web = Web()
    web.resolve = AsyncMock(side_effect=OSError("no such host"))
    assert web.fetch(monkeypatch) is None
    web = Web({URL: PAGE})
    web.respond = AsyncMock(side_effect=httpx.ConnectError("refused"))
    assert web.fetch(monkeypatch) is None


def test_the_body_and_the_robots_are_cached_for_ten_minutes(monkeypatch):
    web = Web({URL: PAGE, "https://news.example/a/2": PAGE})
    body = web.fetch(monkeypatch)
    assert {ex for _, ex in web.redis.writes} == {600} and len(web.redis.writes) == 2
    assert not any("news.example" in key for key, _ in web.redis.writes)
    count = len(web.requests)
    assert web.fetch(monkeypatch) == body and len(web.requests) == count
    assert web.fetch(monkeypatch, "https://news.example/a/2") and web.paths.count("news.example/robots.txt") == 1


@pytest.mark.parametrize("failure", ["error", "hang"])
def test_redis_is_optional(monkeypatch, failure):
    monkeypatch.setattr(news_body, "REDIS_SECONDS", 0.05)

    async def hang(*_, **__):
        await asyncio.sleep(30)

    redis = AsyncMock()
    redis.get.side_effect = redis.set.side_effect = hang if failure == "hang" else ConnectionError("down")
    started = perf_counter()
    assert Web({URL: PAGE}).fetch(monkeypatch, redis=redis) and perf_counter() - started < 2


def reader(external_bodies, stocks=1):
    class External:
        def __init__(self):
            self.urls = []

        async def read_body(self, url):
            self.urls.append(url)
            body = external_bodies(url)
            return await body if asyncio.iscoroutine(body) else body

    return news_body.BodyReader(stocks), External()


def read(stocks, bodies=lambda url: "본문 " + url, deadline=1.0):
    async def run():
        shared, external = reader(bodies, len(stocks))
        until = asyncio.get_running_loop().time() + deadline
        await asyncio.gather(*(shared.read(external, links, until) for links in stocks))
        return shared, external.urls

    return asyncio.run(run())


def links(prefix, count=10):
    return [f"https://news.example/{prefix}{n}" for n in range(count)]


def test_one_stock_reads_its_top_four():
    shared, urls = read([links("a")])
    assert urls == links("a", 4) and shared.body(urls[0]) == "본문 " + urls[0] and shared.body(links("a")[4]) is None


@pytest.mark.parametrize("count", [2, 3])
def test_the_question_not_the_stock_has_four_bodies(count):
    stocks = [links(p) for p in "abc"[:count]]
    _, urls = read(stocks)
    assert len(urls) == 4 and all(set(urls) & set(own) for own in stocks)
    assert all(own[0] in urls for own in stocks)


def test_a_share_one_stock_cannot_use_goes_to_the_other():
    _, urls = read([links("a", 1), links("b")])
    assert len(urls) == 4
    _, urls = read([links("b"), links("a", 1)])
    assert len(urls) == 4


def test_the_same_article_is_read_once_and_its_share_is_not_spent():
    shared_article = links("s", 1)
    _, urls = read([shared_article + links("a"), shared_article + links("b")])
    assert urls.count(shared_article[0]) == 1 and len(urls) == len(set(urls)) == 4


def test_only_web_links_and_failed_bodies_stay_unread():
    shared, urls = read([["", "javascript:alert(1)", *links("a", 2)]], lambda url: None if url.endswith("0") else "본문")
    assert urls == links("a", 2)
    assert shared.body(urls[0]) is None and shared.body(urls[1]) == "본문" and shared.body("") is None


def test_finished_bodies_survive_the_deadline_and_slow_ones_are_cancelled():
    cancelled = []

    async def slow():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(1)
            raise

    started = perf_counter()
    shared, urls = read([links("a")], lambda url: slow() if url.endswith("1") else "본문", deadline=0.1)
    assert perf_counter() - started < 2 and cancelled == [1]
    assert [shared.body(u) for u in urls] == ["본문", None, "본문", "본문"]


def test_a_body_that_raises_is_only_unread():
    async def broken():
        raise ValueError("private")

    shared, urls = read([links("a")], lambda url: broken())
    assert shared.body(urls[0]) is None
