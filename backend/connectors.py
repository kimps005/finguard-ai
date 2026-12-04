"""Module 5 data collectors. Share the broker's HTTP and Redis clients."""

import asyncio
from collections.abc import Awaitable, Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException, localcontext
from email.utils import parsedate_to_datetime
import html
import json
import logging
import os
import re
from urllib.parse import quote, unquote, urldefrag

import httpx
import psycopg
from psycopg.rows import dict_row
from redis.exceptions import RedisError

from backend import dart_rag, db, news_body
from backend.broker import KST, RETRY_DELAYS, day_string, number, symbol
from backend.finance_calc import CALC_CONTEXT, LockupRelease
from backend.lockup_disclosures import disclosed_releases
from backend.market_time import previous_close
from backend.stock_master import PARTICLES


FSC_URL = "https://apis.data.go.kr/1160100/GetStocIssuInfoService_V3/getLockUpRetuInfo_V3"
NAVER_URL = "https://openapi.naver.com/v1/search/news.json"
NAVER_HUB_URL = "https://naverapihub.apigw.ntruss.com/search/v1/news"
# Naver's page maximum. Most of the newest rows only mention the issuer in the body, so the title filter
# below needs a full page to keep `limit` articles (10 rows left 0-1 for 000660/005930).
NAVER_DISPLAY = 100
# Relevance ranking ignores dates; an older article says nothing about a question asked now.
NEWS_DAYS = 30
SEARCH_SECONDS = 5
MOVES = {"급등", "급락", "상승", "하락"}
# A title about the price itself is the likeliest to say why it moved.
MOVE_TITLE = re.compile(r"특징주|급등|급락|폭등|폭락|강세|약세|상승|하락|돌파|신고가|신저가|거래량|순매수|순매도|[0-9]%")
# Articles that list the whole market explain no single stock.
ROUNDUP = re.compile(r"(?:주식|증시|장)\s?마감|마감\s?시황")
# Long queries match almost no titles, so at most this many topics join the name.
MAX_KEYWORDS = 2
# The only question words that leave the server: whatever else was typed (names, amounts, accounts) stays.
TOPICS = tuple((re.compile(pattern, re.IGNORECASE), keyword) for pattern, keyword in (
    ("급등|폭등|치솟|상한가", "급등"), ("급락|폭락|하한가", "급락"),
    ("상승|오르|오른|오름|올라|올랐", "상승"), ("하락|내려|내렸|떨어|빠지|빠졌|빠져", "하락"),
    (r"유상\s?증자", "유상증자"), (r"무상\s?증자", "무상증자"), ("감자", "감자"),
    ("전환사채|(?<![a-z])CB(?![a-z])", "전환사채"), ("신주인수권", "신주인수권"), ("오버행", "오버행"),
    ("블록딜", "블록딜"), ("공매도", "공매도"), ("자사주", "자사주"), ("배당", "배당"),
    ("실적|영업이익|매출|어닝", "실적"), ("수주", "수주"), ("계약", "계약"), ("인수(?!권)", "인수"),
    ("합병", "합병"), ("매각", "매각"), ("경영권", "경영권"), ("최대주주", "최대주주"),
    (r"분할(?!\s?(?:매|로))", "분할"), ("상장폐지", "상장폐지"), ("거래정지", "거래정지"), ("횡령", "횡령"),
    ("배임", "배임"), ("소송", "소송"), ("파업", "파업"), ("리콜", "리콜"), ("규제", "규제"), ("제재", "제재"),
    ("관세", "관세"), ("환율", "환율"), ("금리", "금리"), ("외국인", "외국인"), ("기관", "기관"), ("수급", "수급"),
    ("목표가|목표주가", "목표주가"), ("전망", "전망"), ("신약", "신약"), ("임상", "임상"), ("특허", "특허"),
    ("신제품|출시", "출시"), ("배터리|[이2]차전지", "배터리"), ("반도체", "반도체"), ("HBM", "HBM"),
    ("전기차", "전기차"), ("로봇", "로봇"), ("인공지능|(?<![a-z])AI(?![a-z])", "AI"), ("방산", "방산"), ("원전", "원전"),
))
ECOS_URL = "https://ecos.bok.or.kr/api/StatisticSearch"
ECOS_TTL = 86_400
ECOS_SERIES = {
    "usd_krw": ("731Y001", "0000001", "KRW/USD"),
    "base_rate": ("722Y001", "0101000", "%"),
    "treasury_3y": ("817Y002", "010200000", "%"),
    "treasury_10y": ("817Y002", "010210000", "%"),
}
DART_REPORTS = ("증자결정", "증권발행실적보고서")
ZERO = Decimal("0")
_PAYLOAD_ERRORS = (KeyError, TypeError, ValueError, DecimalException)
logger = logging.getLogger(__name__)


class ConnectorError(Exception):
    pass


class ExternalConnectors:
    def __init__(self, http: httpx.AsyncClient, redis, *, fsc_key="", naver_id="",
                 naver_secret="", naver_api_hub=False, ecos_key="", clock=None, sleep=asyncio.sleep):
        self.http = http
        self.redis = redis
        self.fsc_key = fsc_key
        self.naver_id = naver_id
        self.naver_secret = naver_secret
        self.naver_api_hub = naver_api_hub
        self.ecos_key = ecos_key
        self.clock = clock or (lambda: datetime.now(KST))
        self.sleep = sleep
        self._macro_lock = asyncio.Lock()

    @classmethod
    def from_env(cls, http: httpx.AsyncClient, redis):
        return cls(http, redis, fsc_key=os.getenv("FSC_SERVICE_KEY", "").strip(),
                   naver_id=os.getenv("NAVER_CLIENT_ID", "").strip(),
                   naver_secret=os.getenv("NAVER_CLIENT_SECRET", "").strip(),
                   naver_api_hub=os.getenv("NAVER_API_HUB", "").strip().lower() == "true",
                   ecos_key=os.getenv("ECOS_API_KEY", "").strip())

    async def _get_json(self, provider, url, **kwargs):
        for delay in (*RETRY_DELAYS, None):
            try:
                response = await self.http.get(url, timeout=5, **kwargs)
            except httpx.TransportError:
                if delay is None:
                    raise ConnectorError(f"{provider} transport retries exhausted") from None
            else:
                status = response.status_code
                if status not in {408, 429} and status < 500:
                    if not response.is_success:
                        raise ConnectorError(f"{provider} HTTP {status}")
                    try:
                        payload = response.json(parse_float=Decimal)
                    except ValueError:
                        raise ConnectorError(f"{provider} invalid JSON") from None
                    if not isinstance(payload, dict):
                        raise ConnectorError(f"{provider} invalid response object")
                    return payload
                if delay is None:
                    raise ConnectorError(f"{provider} HTTP {status} retries exhausted")
            await self.sleep(delay)

    async def _fsc_releases(self, stock, start, end):
        isin = stock["isin_cd"]
        if not self.fsc_key or not isin:
            return None
        params = {"serviceKey": unquote(self.fsc_key), "resultType": "json",
                  "isinCd": isin, "numOfRows": 1000}
        if stock.get("crno"):
            # The return endpoint also supports issuer queries. Match ISIN locally
            # because a single issuer can have both common and preferred listings.
            params["crno"] = stock["crno"]
        expected = None
        seen = 0
        page = 1
        has_schedule = False
        releases = []
        while True:
            payload = await self._get_json("FSC", FSC_URL, params=params | {"pageNo": page})
            response = payload["response"]
            code = str(response["header"]["resultCode"])
            if code == "03" and page == 1:
                return None
            if code not in {"00", "0"}:
                raise ConnectorError("FSC rejected the ISIN lookup")
            body = response["body"]
            total = int(body["totalCount"])
            items = body.get("items") or {}
            rows = items.get("item", []) if isinstance(items, dict) else items
            if isinstance(rows, dict):
                rows = [rows]
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ConnectorError("FSC invalid release rows")
            if expected is None:
                expected = total
            seen += len(rows)
            if total != expected or seen > total or (not rows and seen < total):
                raise ConnectorError("FSC inconsistent release pagination")
            for row in rows:
                if row.get("isinCd") != isin:
                    continue
                released = date.fromisoformat(str(row["rsrnDt"]))
                shares = number(row["rsrnStckCnt"])
                if shares < ZERO or shares != shares.to_integral_value():
                    raise ConnectorError("FSC invalid release quantity")
                if released >= start:
                    has_schedule = True
                    if released <= end:
                        releases.append(LockupRelease(isin, released, shares))
            if seen == total:
                return releases if has_schedule else None
            page += 1

    async def _dart_releases(self, stock, start, end):
        corp_code = stock.get("corp_code")
        if not corp_code:
            return [], []

        async def search(report):
            try:
                return await dart_rag.search(
                    corp_code, f"{report} {stock['corp_name']} 의무보유 보호예수 해제일 반환 주식수",
                    limit=12, candidates=48,
                )
            except Exception:
                logger.warning("DART lockup retrieval failed for %s", report)
                return []

        pages = await asyncio.gather(*(search(report) for report in DART_REPORTS))
        evidence = {}
        isin = stock["isin_cd"]
        for row in (row for page in pages for row in page):
            report_name = re.sub(r"\s+", "", row["report_nm"])
            if not any(report in report_name for report in DART_REPORTS):
                continue
            if row["rcept_dt"] > start:
                continue
            for released, shares in disclosed_releases(row["chunk_text"], isin, stock["corp_name"]):
                if start <= released <= end:
                    evidence.setdefault((released, shares), set()).add(row["rcept_no"])
        releases = [LockupRelease(isin, released, shares) for released, shares in sorted(evidence)]
        return releases, sorted({receipt for receipts in evidence.values() for receipt in receipts})

    async def get_lockup(self, stock: Mapping, *, as_of: date | None = None,
                         indexed: Awaitable | None = None) -> dict:
        """Use a Module 1 stock_master row and return Module 3-compatible releases.

        `indexed` ends when this request's disclosure ingest does. Only the DART RAG fallback reads
        those filings, so the FSC lookup starts at once and the fallback alone waits for it.
        """
        asset_type = stock["asset_type"]
        result = {"asset_type": asset_type, "applicable": asset_type == "STOCK",
                  "source": None, "status": "unavailable", "release_shares": None,
                  "dilution_pct": None, "releases": [], "dart_receipts": []}
        if not result["applicable"]:
            return result | {"status": "not_applicable", "release_shares": ZERO, "dilution_pct": ZERO}
        start = as_of or self.clock().astimezone(KST).date()
        end = start + timedelta(days=30)
        releases = None
        try:
            releases = await self._fsc_releases(stock, start, end)
        except (ConnectorError, *_PAYLOAD_ERRORS):
            logger.warning("FSC lockup lookup failed")
        source, receipts = "fsc", []
        if releases is None:
            source = "dart_rag"
            if indexed is not None:
                await indexed
            try:
                releases, receipts = await self._dart_releases(stock, start, end)
            except _PAYLOAD_ERRORS:
                logger.warning("DART lockup evidence is invalid")
                return result
            if not releases:
                return result
        try:
            with localcontext(CALC_CONTEXT):
                listed = number(stock["listed_shares"])
                if listed <= ZERO:
                    return result
                total = sum((release.shares for release in releases), ZERO)
                dilution = total / listed * Decimal("100")
        except _PAYLOAD_ERRORS:
            logger.warning("Invalid stock_master listed_shares")
            return result
        return result | {"source": source, "status": "ok", "release_shares": total,
                         "dilution_pct": dilution, "releases": releases, "dart_receipts": receipts}

    async def get_news(self, corp_name: str, *, limit: int = 10) -> list[dict]:
        """The newest articles whose title names the issuer."""
        corp_name = corp_name.strip()
        titled = [a for a in await self._news_search(corp_name, "date")
                  if corp_name.casefold() in a["title"].casefold()]
        return _unique_news(sorted(titled, key=lambda a: a["published_at"], reverse=True))[:limit]

    async def search_news(self, corp_name: str, question: str, *, limit: int = 10,
                          timeout: float = SEARCH_SECONDS) -> list[dict]:
        """Articles relevant to the question's topics first, then the newest; whichever search answers in time."""
        corp_name = corp_name.strip()
        keywords = search_keywords(corp_name, question)
        searches = [asyncio.create_task(self.get_news(corp_name, limit=limit))]
        if keywords:
            searches.append(asyncio.create_task(self._relevant_news(corp_name, keywords)))
        try:
            await asyncio.wait(searches, timeout=min(timeout, SEARCH_SECONDS))
        finally:
            for search in searches:
                search.cancel()
        latest, relevant = [*(s.result() if s.done() and not s.exception() else [] for s in searches), []][:2]
        name = _whole_name(corp_name)

        def aside(article):
            return bool(ROUNDUP.search(article["title"])), not name.search(article["title"])

        if MOVES.intersection(_topics(corp_name, question)):
            now = self.clock().astimezone(KST)
            since = previous_close(now)

            def order(article):
                roundup, unnamed = aside(article)
                about_move = MOVE_TITLE.search(article["title"])
                return (roundup, article["published_at"] < since, unnamed, not about_move,
                        now - article["published_at"])

            return sorted(_unique_news(relevant + latest), key=order)[:limit]
        half = limit // 2
        merged = relevant[:half] + latest[:limit - half] + relevant[half:] + latest[limit - half:]
        return sorted(_unique_news(merged)[:limit], key=aside)

    async def read_body(self, url: str) -> str | None:
        """An article's text, through a client that shares nothing with the broker's."""
        async with news_body.client() as http:
            return await news_body.fetch_body(http, self.redis, url)

    async def _relevant_news(self, corp_name, keywords):
        since = self.clock().astimezone(KST) - timedelta(days=NEWS_DAYS)
        name = _whole_name(corp_name)
        return _unique_news([a for a in await self._news_search(f"{corp_name} {keywords}", "sim")
                             if a["published_at"] >= since and name.search(f"{a['title']}\n{a['description']}")])

    async def _news_search(self, query, sort):
        if not self.naver_id or not self.naver_secret or not query:
            return []
        if self.naver_api_hub:
            url = NAVER_HUB_URL
            headers = {"X-NCP-APIGW-API-KEY-ID": self.naver_id, "X-NCP-APIGW-API-KEY": self.naver_secret}
        else:
            url = NAVER_URL
            headers = {"X-Naver-Client-Id": self.naver_id, "X-Naver-Client-Secret": self.naver_secret}
        try:
            payload = await self._get_json(
                "Naver", url, params={"query": query, "sort": sort, "display": NAVER_DISPLAY},
                headers=headers,
            )
            items = payload["items"]
            if not isinstance(items, list):
                raise ConnectorError("Naver invalid article list")
        except (ConnectorError, *_PAYLOAD_ERRORS):
            logger.warning("Naver news lookup failed")
            return []

        articles = []
        for row in items:
            try:
                title = _news_text(row["title"])
                summary = _news_text(row["description"])
                original = urldefrag(html.unescape(row.get("originallink") or "").strip()).url
                link = urldefrag(html.unescape(row.get("link") or "").strip()).url
                published = parsedate_to_datetime(row["pubDate"])
                if (original or link) and published.utcoffset() is not None:
                    articles.append({"title": title, "description": summary, "link": original or link,
                                     "naver_link": link, "published_at": published.astimezone(KST)})
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                continue
        return articles

    async def _ecos_history(self, table, item, start, end):
        key = quote(self.ecos_key, safe="")
        url = f"{ECOS_URL}/{key}/json/kr/1/100/{table}/D/{day_string(start)}/{day_string(end)}/{item}"
        try:
            payload = await self._get_json("ECOS", url)
            rows = payload["StatisticSearch"]["row"]
            if not isinstance(rows, list):
                raise ConnectorError("ECOS invalid observation list")
        except (ConnectorError, *_PAYLOAD_ERRORS):
            logger.warning("ECOS lookup failed for %s/%s", table, item)
            return {}
        values = {}
        for row in rows:
            try:
                on = date.fromisoformat(str(row["TIME"]))
                if start <= on <= end:
                    values[on.isoformat()] = number(row["DATA_VALUE"])
            except _PAYLOAD_ERRORS:
                continue
        return values

    async def get_macro_context(self, *, as_of: date | None = None) -> dict | None:
        """Latest versus preceding observation and first-to-last change over 30 calendar days."""
        end = as_of or self.clock().astimezone(KST).date()
        start = end - timedelta(days=30)
        key = f"finguard:ecos:macro:v1:{end.isoformat()}"
        async with self._macro_lock:
            try:
                raw = await self.redis.get(key)
                if raw is not None:
                    cached = json.loads(raw)
                    if not isinstance(cached, dict):
                        raise ValueError("invalid ECOS cache")
                    histories = {name: {date.fromisoformat(on).isoformat(): number(value)
                                        for on, value in cached[name].items()} for name in ECOS_SERIES}
                    return _macro_context(end, histories)
            except (RedisError, AttributeError, *_PAYLOAD_ERRORS):
                logger.warning("ECOS Redis cache read failed")
            if not self.ecos_key:
                return None
            series = await asyncio.gather(*(
                self._ecos_history(table, item, start, end) for table, item, _ in ECOS_SERIES.values()
            ))
            histories = dict(zip(ECOS_SERIES, series, strict=True))
            if not any(histories.values()):
                return None
            try:
                await self.redis.set(key, json.dumps(histories, default=str), ex=ECOS_TTL)
            except RedisError:
                logger.warning("ECOS Redis cache write failed")
            return _macro_context(end, histories)

    async def collect(self, stock_code: str) -> dict:
        """Load the canonical stock_master row and collect all available data concurrently."""
        as_of = self.clock().astimezone(KST).date()
        stock = None
        try:
            async with db.connection(row_factory=dict_row) as conn:
                cursor = await conn.execute(
                    "SELECT asset_type, corp_code, isin_cd, corp_name, listed_shares, crno "
                    "FROM stock_master WHERE stock_code = %s", (symbol(stock_code),),
                )
                stock = await cursor.fetchone()
        except psycopg.Error:
            logger.warning("Module 5 stock_master lookup failed")
        if stock is None:
            return {"lockup": None, "news": [], "macro_context": await self.get_macro_context(as_of=as_of)}
        lockup, news, macro = await asyncio.gather(
            self.get_lockup(stock, as_of=as_of), self.get_news(stock["corp_name"]),
            self.get_macro_context(as_of=as_of),
        )
        return {"lockup": lockup, "news": news, "macro_context": macro}


def _whole_name(corp_name):
    return re.compile(rf"(?<!\w){re.escape(corp_name)}(?:{PARTICLES})*(?!\w)", re.IGNORECASE)


def search_keywords(corp_name: str, question: str) -> str:
    return " ".join(_topics(corp_name, question)[:MAX_KEYWORDS])


def _topics(corp_name, question):
    """The question's topics in the order asked, from the fixed list only."""
    # The stock's own name is no topic ("한미반도체").
    question = question.casefold().replace(corp_name.strip().casefold() or "\0", " ")
    found = sorted((match.start(), keyword) for pattern, keyword in TOPICS if (match := pattern.search(question)))
    return [keyword for _, keyword in found]


def _unique_news(articles):
    unique, titles, links = [], set(), set()
    for article in articles:
        title = article["title"].casefold()
        urls = {article["link"], article["naver_link"]} - {""}
        duplicate = title in titles or bool(urls & links)
        titles.add(title)
        links.update(urls)
        if not duplicate:
            unique.append(article)
    return unique


def _news_text(value: str) -> str:
    return " ".join(re.sub(r"</?[a-zA-Z][^<>]*>", "", html.unescape(value)).split())


def _macro_context(as_of, histories):
    context = {"as_of": as_of.isoformat()}
    for name, (_, _, unit) in ECOS_SERIES.items():
        context[name] = None
        history = sorted(histories[name].items())
        if not history:
            continue
        latest_date, latest = history[-1]
        previous_date, previous = history[-2] if len(history) > 1 else (None, None)
        with localcontext(CALC_CONTEXT):
            context[name] = {
                "unit": unit, "change_unit": "percentage_point" if unit == "%" else unit,
                "date": latest_date, "value": latest, "previous_date": previous_date,
                "previous_value": previous, "day_change": latest - previous if previous is not None else None,
                "month_change": latest - history[0][1] if previous is not None else None,
                "history": [{"date": on, "value": value} for on, value in history],
            }
    return context
