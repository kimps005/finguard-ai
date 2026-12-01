import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from redis.exceptions import ConnectionError

from backend import connectors
from backend.broker import KST, RETRY_DELAYS


AS_OF = date(2026, 11, 21)
STOCK = {"asset_type": "STOCK", "stock_code": "005930", "corp_code": "00126380",
         "isin_cd": "KR7005930003", "corp_name": "삼성전자", "crno": "1301110006246",
         "listed_shares": 3_125_000}


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.writes = []

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, *, ex):
        self.values[key] = value.encode()
        self.writes.append((key, ex))


def fsc_response(rows, *, total=None):
    return httpx.Response(200, json={"response": {
        "header": {"resultCode": "00"},
        "body": {"totalCount": len(rows) if total is None else total, "items": {"item": rows}},
    }})


@pytest.mark.parametrize("asset_type", ["ETF", "ETN", "REIT"])
def test_non_stock_bypasses_network_and_dart(monkeypatch, asset_type):
    search = AsyncMock()
    monkeypatch.setattr(connectors.dart_rag, "search", search)

    def unexpected(request):
        pytest.fail(f"unexpected HTTP request to {request.url.host}")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as http:
            api = connectors.ExternalConnectors(http, MemoryRedis(), fsc_key="test")
            result = await api.get_lockup({"asset_type": asset_type}, as_of=AS_OF)
            assert result["applicable"] is False
            assert result["status"] == "not_applicable"
            assert type(result["dilution_pct"]) is Decimal
            assert result["dilution_pct"] == Decimal("0")
            search.assert_not_awaited()

    asyncio.run(run())


def test_fsc_matches_isin_paginates_and_calculates_decimal_through_day_30(monkeypatch):
    search = AsyncMock()
    monkeypatch.setattr(connectors.dart_rag, "search", search)
    pages = []

    def release(on, shares, isin=STOCK["isin_cd"]):
        return {"isinCd": isin, "rsrnDt": on, "rsrnStckCnt": shares}

    def respond(request):
        assert str(request.url.copy_with(query=None)) == connectors.FSC_URL
        assert request.url.params["isinCd"] == STOCK["isin_cd"]
        assert request.url.params["crno"] == STOCK["crno"]
        assert request.url.params["serviceKey"] == "a+b="
        page = int(request.url.params["pageNo"])
        pages.append(page)
        if page == 1:
            return fsc_response([release("20261121", "25,000"), release("20261120", "900")], total=5)
        return fsc_response([release("20261221", "7"), release("20261222", "800"),
                             release("20261201", "750", "KR7005931001")], total=5)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            api = connectors.ExternalConnectors(http, MemoryRedis(), fsc_key="a%2Bb%3D")
            result = await api.get_lockup(STOCK, as_of=AS_OF)
            assert pages == [1, 2]
            assert result["source"] == "fsc"
            assert result["release_shares"] == Decimal("25007")
            assert type(result["dilution_pct"]) is Decimal
            assert result["dilution_pct"] == Decimal("0.800224")
            assert [row.release_date for row in result["releases"]] == [AS_OF, date(2026, 12, 21)]
            search.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["429", "empty"])
def test_failed_isin_lookup_uses_module4_reports(monkeypatch, failure):
    stock = STOCK | {"isin_cd": "KR7005931001", "corp_name": "삼성전자우"}
    report = {"report_nm": "증권발행실적보고서", "rcept_no": "20261106000001", "rcept_dt": date(2026, 11, 6),
              "chunk_text": "| 주식 종류 | 의무보유 해제일 | 의무보유 주식수 |\n"
                            "| --- | --- | --- |\n"
                            "| 우선주 | 2026년 12월 1일 | 12,500 |\n"
                            "| 보통주 | 2026-12-02 | 7,000 |\n"
                            "| 우선주 | 2026-12-31 | 5,000 |"}
    prose = report | {"report_nm": "[기재정정]유상증자 결정", "rcept_no": "20261105000001",
                      "chunk_text": "우선주 12,500주 보호예수 해제 예정일은 2026.12.01이다."}
    future = prose | {"rcept_dt": date(2026, 11, 26), "chunk_text": "우선주 100주 보호예수 해제일 2026.12.07"}
    unrelated = report | {"report_nm": "사업보고서", "chunk_text": "우선주 500주 보호예수 해제일 2026.12.07"}
    search = AsyncMock(side_effect=[[prose, unrelated, future], [report, report]])
    monkeypatch.setattr(connectors.dart_rag, "search", search)
    sleep = AsyncMock()
    attempts = []

    def respond(request):
        attempts.append(request)
        return httpx.Response(429) if failure == "429" else fsc_response([])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            api = connectors.ExternalConnectors(http, MemoryRedis(), fsc_key="test", sleep=sleep)
            result = await api.get_lockup(stock, as_of=AS_OF)
            assert result["source"] == "dart_rag"
            assert result["release_shares"] == Decimal("12500")
            assert result["dilution_pct"] == Decimal("0.4")
            assert result["dart_receipts"] == ["20261105000001", "20261106000001"]
            assert len(result["releases"]) == 1
            for call, report_name in zip(search.await_args_list, connectors.DART_REPORTS, strict=True):
                assert call.args[0] == stock["corp_code"]
                assert report_name in call.args[1]
            assert len(attempts) == (4 if failure == "429" else 1)
            assert [call.args[0] for call in sleep.await_args_list] == (
                list(RETRY_DELAYS) if failure == "429" else []
            )

    asyncio.run(run())


@pytest.mark.parametrize(("hub", "url", "id_header", "secret_header"), [
    (False, "https://openapi.naver.com/v1/search/news.json", "X-Naver-Client-Id", "X-Naver-Client-Secret"),
    (True, "https://naverapihub.apigw.ntruss.com/search/v1/news", "X-NCP-APIGW-API-KEY-ID", "X-NCP-APIGW-API-KEY"),
])
def test_naver_news_sanitizes_normalizes_and_deduplicates(monkeypatch, hub, url, id_header, secret_header):
    monkeypatch.setenv("NAVER_CLIENT_ID", "id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "secret")
    monkeypatch.setenv("NAVER_API_HUB", str(hub).lower())

    def article(title, link, hour, *, original=""):
        return {"title": title, "link": link, "originallink": original,
                "description": '<b>실적</b> &quot;발표&quot; &amp; 전망',
                "pubDate": f"Fri, 20 Nov 2026 {hour}:00:00 +0000"}

    def respond(request):
        assert str(request.url.copy_with(query=None)) == url
        assert request.url.params["query"] == "삼성전자"
        assert request.url.params["sort"] == "date"
        assert request.headers[id_header] == "id"
        assert request.headers[secret_header] == "secret"
        return httpx.Response(200, json={"items": [
            article("삼성전자 &amp; 반도체", "https://news.test/duplicate-title", "04"),
            article("<b>삼성전자</b> &amp; 반도체", "https://naver.test/1", "06",
                    original="https://news.test/1?a=1&amp;b=2"),
            article("다른 제목", "https://naver.test/1#article", "05"),
            article("&lt;b&gt;삼성전자 업계 동향&lt;/b&gt;", "https://news.test/2", "03"),
            article("종목명 없는 업계 동향", "https://news.test/3", "02"),
            {"title": "잘못된 기사", "pubDate": "invalid"},
        ]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            api = connectors.ExternalConnectors.from_env(http, MemoryRedis())
            news = await api.get_news(STOCK["corp_name"])
            # Articles whose title does not name the issuer are dropped as unrelated.
            assert [item["title"] for item in news] == ["삼성전자 & 반도체", "삼성전자 업계 동향"]
            assert news[0] == {"title": "삼성전자 & 반도체", "description": '실적 "발표" & 전망',
                               "link": "https://news.test/1?a=1&b=2", "naver_link": "https://naver.test/1",
                               "published_at": datetime(2026, 11, 20, 15, tzinfo=KST)}
            assert news[0]["published_at"].tzinfo is KST

    asyncio.run(run())


def test_naver_news_fetches_a_full_page_before_the_title_filter(monkeypatch):
    # Most of the newest results only mention the issuer in the body. Fetching just `limit` rows
    # left 0-1 titled articles for 000660/005930, so the page is filled first and then capped.
    monkeypatch.setenv("NAVER_CLIENT_ID", "id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "secret")
    displays = []

    def respond(request):
        display = int(request.url.params["display"])
        displays.append(display)
        rows = [{"title": f"삼성전자 기사 {i}" if i % 10 == 9 else f"업계 기사 {i}",
                 "link": f"https://news.test/{i}", "description": "삼성전자 언급",
                 "pubDate": f"Fri, 20 Nov 2026 {i % 24:02d}:00:00 +0000"} for i in range(100)]
        return httpx.Response(200, json={"items": rows[:display]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            api = connectors.ExternalConnectors.from_env(http, MemoryRedis())
            news = await api.get_news(STOCK["corp_name"], limit=3)
            assert len(news) == 3
            assert displays == [100]  # Naver's maximum page; one request regardless of limit.
            assert all("삼성전자" in item["title"] for item in news)

    asyncio.run(run())


NEWS_NOW = datetime(2026, 11, 20, 18, tzinfo=KST)


def naver_row(title, n, *, summary="", pub="Fri, 20 Nov 2026 01:00:00 +0000"):
    return {"title": title, "link": f"https://news.test/{n}", "description": summary, "pubDate": pub}


def search_news(respond, question, name="삼성전자", now=NEWS_NOW, **kwargs):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            api = connectors.ExternalConnectors(http, MemoryRedis(), naver_id="id", naver_secret="secret",
                                                clock=lambda: now, sleep=AsyncMock())
            return await api.search_news(name, question, **kwargs)

    return asyncio.run(run())


def test_search_news_merges_the_latest_and_the_question_search():
    queries = []

    def respond(request):
        sort = request.url.params["sort"]
        queries.append((request.url.params["query"], sort))
        rows = ([naver_row("삼성전자 급등", 1), naver_row("삼성전자 관련", 2)] if sort == "sim" else
                [naver_row("삼성전자 관련", 2), naver_row("삼성전자 최신", 3)])
        return httpx.Response(200, json={"items": rows})

    news = search_news(respond, "지금 삼성전자가 급등하는 이유가 뭐고 언제 팔아야 해?")
    assert sorted(queries) == [("삼성전자", "date"), ("삼성전자 급등", "sim")]
    assert [a["title"] for a in news] == ["삼성전자 급등", "삼성전자 관련", "삼성전자 최신"]
    assert set(news[0]) == {"title", "description", "link", "naver_link", "published_at"}


def test_search_news_keeps_ten_and_room_for_the_latest():
    def respond(request):
        sort = request.url.params["sort"]
        return httpx.Response(200, json={"items": [naver_row(f"삼성전자 {sort} {n}", f"{sort}{n}") for n in range(20)]})

    titles = [a["title"] for a in search_news(respond, "수주 전망은?")]
    assert titles == [f"삼성전자 sim {n}" for n in range(5)] + [f"삼성전자 date {n}" for n in range(5)]


def test_search_news_fills_up_with_relevant_articles_when_few_are_new():
    def respond(request):
        sort = request.url.params["sort"]
        count = 20 if sort == "sim" else 1
        return httpx.Response(200, json={"items": [naver_row(f"삼성전자 {sort} {n}", f"{sort}{n}") for n in range(count)]})

    assert len(search_news(respond, "급등 이유?")) == 10


@pytest.mark.parametrize("question", [
    "", "어떻게 생각해?", "나 홍길동인데 hong@example.com 평단 71,300원 120주 12345678-01 언제 팔아?", "분할매수 할까?"])
def test_search_news_without_a_topic_searches_the_name_only(question):
    queries = []

    def respond(request):
        queries.append(dict(request.url.params))
        return httpx.Response(200, json={"items": [naver_row("삼성전자 최신", 1)]})

    assert len(search_news(respond, question)) == 1
    assert queries == [{"query": "삼성전자", "sort": "date", "display": "100"}]


@pytest.mark.parametrize("question,keywords", [
    ("홍길동인데 12345678-01 계좌 삼성전자 71,300원 120주 본전이야 왜 올랐어?", "상승"),
    ("2차전지 배터리 수주랑 유상증자, 실적 알려줘", "배터리 수주"),
    ("왜 폭락해? 유상증자 때문이야?", "급락 유상증자"),
    ("삼성전자 떨어지는 이유", "하락"),
])
def test_only_listed_topic_words_leave_with_the_search(question, keywords):
    assert connectors.search_keywords("삼성전자", question) == keywords


def test_the_stocks_own_name_gives_no_keyword():
    assert connectors.search_keywords("한미반도체", "한미반도체 왜 이래?") == ""


@pytest.mark.parametrize("failing", ["date", "sim"])
@pytest.mark.parametrize("how", ["error", "hang"])
def test_one_failed_search_leaves_the_other(failing, how):
    async def respond(request):
        if request.url.params["sort"] == failing:
            if how == "hang":
                await asyncio.sleep(30)
            return httpx.Response(401)
        return httpx.Response(200, json={"items": [naver_row("삼성전자 기사", 1)]})

    assert [a["title"] for a in search_news(respond, "급등?", timeout=0.2)] == ["삼성전자 기사"]


def test_relevance_accepts_a_whole_name_in_the_summary_only():
    rows = [naver_row("반도체 강세", 1, summary="이날 <b>삼성전자</b>는 올랐다"),
            naver_row("우선주 강세", 2, summary="삼성전자우가 올랐다"),
            naver_row("삼성전자우 급등", 3), naver_row("시장", 4, summary="코스피가 올랐다"),
            naver_row("업종", 5, summary="삼성전자에도 호재"), naver_row("묶음", 6, summary="(삼성전자, 하이닉스)")]

    def respond(request):
        return httpx.Response(200, json={"items": rows if request.url.params["sort"] == "sim" else []})

    assert [a["title"] for a in search_news(respond, "급등?")] == ["반도체 강세", "업종", "묶음"]


def test_relevance_drops_old_articles():
    rows = [naver_row("삼성전자 옛 급등", 1, pub="Mon, 19 Oct 2026 01:00:00 +0000"), naver_row("삼성전자 급등", 2)]

    def respond(request):
        return httpx.Response(200, json={"items": rows if request.url.params["sort"] == "sim" else []})

    assert [a["title"] for a in search_news(respond, "급등?")] == ["삼성전자 급등"]


def test_read_body_uses_its_own_client(monkeypatch):
    fetch = AsyncMock(return_value="본문")
    monkeypatch.setattr(connectors.news_body, "fetch_body", fetch)

    async def run():
        broker, redis = object(), MemoryRedis()
        assert await connectors.ExternalConnectors(broker, redis).read_body("https://news.test/1") == "본문"
        http, used, url = fetch.await_args.args
        assert http is not broker and http.is_closed and used is redis and url == "https://news.test/1"

    asyncio.run(run())


# What the reference question returned on 2026-12-01, in that order: (published, title, summary).
HANON_NEWS = [
    ("01 Dec 2026 11:40", "[특징주] 외국인·기관, 한온시스템 동반 순매수…삼성중공업·두산에너...", "한온시스템을 순매수 1위에 올린"),
    ("05 Nov 2026 09:30", "[특징주] 현대차·기아 5~6% 급등⋯美 민주당 승리에 관세 완화 기대↑", "한온시스템(2.43%), 현대모비스"),
    ("05 Nov 2026 11:21", "민주당 '블루웨이브'에 자동차주 급등...현대차, 美 전기차 반전 오나", "비롯해 한온시스템, 현대위아"),
    ("06 Nov 2026 06:00", "‘장중 8% 급등’ 현대차 “무슨 일 있나요?”…30% 폭락하더니 급반등...", "현대위아, 한온시스템, HL만도"),
    ("24 Nov 2026 19:40", "[주식마감] 젠슨황 복귀에 '로봇주' 현대오토에버 상한가... 대성하이텍...", "삼성전자, 한온시스템, SK하이닉스"),
    ("17 Nov 2026 19:40", "[주식마감] 'AI 시험 부정행위 논란'에 지슨 이틀 연속 상한가… 인디에...", "한화솔루션, 한온시스템, 후성"),
    ("01 Dec 2026 16:06", "【리스크 모니터링】한온시스템 美 법인 장애 차별 소송, 한서실업 멕시...", "한온시스템 美 앨라배마 법인"),
    ("01 Dec 2026 14:12", "LS ELECTRIC·한온시스템 '폭풍쇼'…전기차 전력·열관리 시장 커진다", "한온시스템이 전일 대비 9.59% 오른"),
    ("01 Dec 2026 13:58", "한온시스템 3475원…거래량 1224만주 넘어", "한온시스템이 1일 3500원 선을"),
    ("01 Dec 2026 10:42", "[특징주] 한온시스템, 3분기 수익성 개선·수급 유입 속 3500원대 돌파", "한온시스템이 장중 강한 매수세"),
]
HANON_NOW = datetime(2026, 12, 1, 18, tzinfo=KST)


def hanon(question, rows=HANON_NEWS, now=HANON_NOW):
    def respond(request):
        items = [naver_row(title, n, summary=summary, pub=f"{at}:00 +0900")
                 for n, (at, title, summary) in enumerate(rows)]
        return httpx.Response(200, json={"items": items})

    return [(a["published_at"].strftime("%m-%d %H:%M"), a["title"])
            for a in search_news(respond, question, name="한온시스템", now=now)]


def test_a_question_about_todays_move_reads_todays_named_articles_first():
    news = hanon("지금 한온시스템이 급등하는 이유가 뭐고 내가 지금 본전인데 언제 팔아야 해?")
    assert [at for at, _ in news] == [
        "12-01 16:06", "12-01 14:12", "12-01 13:58", "12-01 11:40", "12-01 10:42",
        "11-06 06:00", "11-05 11:21", "11-05 09:30", "11-24 19:40", "11-17 19:40"]


@pytest.mark.parametrize("word", ["급락", "왜 올랐어", "떨어져"])
def test_every_move_word_orders_by_the_last_close(word):
    assert hanon(f"한온시스템 {word}?")[4][0] == "12-01 10:42"


def test_the_boundary_is_the_close_before_the_latest_started_session():
    rows = [("30 Nov 2026 15:29", "한온시스템 종료 전", ""), ("30 Nov 2026 15:30", "공급망 소식", "한온시스템이 올랐다"),
            ("30 Nov 2026 15:31", "한온시스템 종료 후", "")]
    assert [t for _, t in hanon("급등 이유?", rows)] == ["한온시스템 종료 후", "공급망 소식", "한온시스템 종료 전"]
    # Before the open the last session is still the one being asked about.
    early = hanon("급등 이유?", rows, HANON_NOW.replace(hour=8))
    assert [t for _, t in early] == ["한온시스템 종료 후", "한온시스템 종료 전", "공급망 소식"]


def test_a_roundup_never_comes_first_even_when_it_is_new_and_names_the_stock():
    rows = [("01 Dec 2026 19:40", "[주식마감] 한온시스템 상한가... 인디에프", "한온시스템"),
            ("01 Dec 2026 15:40", "[마감시황] 코스피 상승", "한온시스템이 올랐다"),
            ("20 Nov 2026 10:00", "한온시스템 공장 증설", "")]
    for question in ("급등 이유?", "수주 전망은?"):
        assert hanon(question, rows, HANON_NOW.replace(hour=20))[0][1] == "한온시스템 공장 증설"


def test_the_whole_name_in_the_title_counts_not_a_longer_name():
    rows = [("01 Dec 2026 12:00", "한온시스템우 강세", "한온시스템우가 올랐다"), ("01 Dec 2026 10:00", "한온시스템 강세", "")]
    assert [t for _, t in hanon("급등 이유?", rows)] == ["한온시스템 강세", "한온시스템우 강세"]


def test_other_questions_also_read_articles_about_the_stock_before_mentions():
    titles = [t for _, t in hanon("한온시스템 수주 전망은?")]
    named = ["한온시스템" in title for title in titles]
    assert named == sorted(named, reverse=True) and titles[0].startswith("[특징주] 외국인·기관")


def test_old_mentions_make_room_for_the_newest_named_articles():
    rows = HANON_NEWS + [(f"30 Nov 2026 1{n}:00", f"한온시스템 소식 {n}", "") for n in range(5)]
    assert [at for at, _ in hanon("급등 이유?", rows)][5:] == [f"11-30 1{n}:00" for n in range(4, -1, -1)]


def ecos_response():
    return httpx.Response(200, json={"StatisticSearch": {"row": [
        {"TIME": "20261120", "DATA_VALUE": "3.125"},
        {"TIME": "20261022", "DATA_VALUE": "2.99"},
        {"TIME": "20261119", "DATA_VALUE": "3.100"},
        {"TIME": "20261021", "DATA_VALUE": "2.9"},
    ]}})


def test_ecos_parallel_context_and_24_hour_redis_cache():
    redis = MemoryRedis()
    calls = []

    async def run():
        all_started = asyncio.Event()

        async def respond(request):
            calls.append(request.url.path.split("/")[-1])
            assert "20261022/20261121" in request.url.path
            if len(calls) == 4:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), timeout=2)
            return ecos_response()

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            api = connectors.ExternalConnectors(
                http, redis, ecos_key="test", clock=lambda: datetime(2026, 11, 20, 15, tzinfo=timezone.utc),
            )
            context, concurrent = await asyncio.gather(api.get_macro_context(), api.get_macro_context())
            second_instance = connectors.ExternalConnectors(http, redis, ecos_key="test")
            assert await second_instance.get_macro_context(as_of=AS_OF) == concurrent == context
            assert sorted(calls) == sorted(item for _, item, _ in connectors.ECOS_SERIES.values())
            assert redis.writes == [("finguard:ecos:macro:v1:2026-11-21", 86_400)]
            assert context["as_of"] == "2026-11-21"
            assert set(context) == {"as_of", "usd_krw", "base_rate", "treasury_3y", "treasury_10y"}
            assert context["usd_krw"]["change_unit"] == "KRW/USD"
            assert context["treasury_10y"]["change_unit"] == "percentage_point"
            rate = context["base_rate"]
            assert rate["date"] == "2026-11-20"
            assert rate["previous_date"] == "2026-11-19"
            assert rate["day_change"] == Decimal("0.025")
            assert rate["month_change"] == Decimal("0.135")
            assert [item["value"] for item in rate["history"]] == [
                Decimal("2.99"), Decimal("3.100"), Decimal("3.125"),
            ]
            assert type(concurrent["base_rate"]["value"]) is Decimal

    asyncio.run(run())


def test_timeout_and_http_5xx_retries_with_ecos_and_redis_partial_failure(monkeypatch):
    monkeypatch.setattr(connectors.dart_rag, "search", AsyncMock(side_effect=RuntimeError))
    redis = MemoryRedis()
    redis.get = AsyncMock(side_effect=ConnectionError)
    redis.set = AsyncMock(side_effect=ConnectionError)
    sleep = AsyncMock()
    attempts = {}

    def respond(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        attempts[endpoint] = attempts.get(endpoint, 0) + 1
        if endpoint == "010210000":
            raise httpx.ReadTimeout("test", request=request)
        if endpoint in {"news.json", "getLockUpRetuInfo_V3"}:
            return httpx.Response(503)
        return ecos_response()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            api = connectors.ExternalConnectors(http, redis, fsc_key="test", ecos_key="test",
                                                naver_id="test", naver_secret="test", sleep=sleep,
                                                clock=lambda: datetime(2026, 11, 21, tzinfo=KST))
            database = AsyncMock()
            database.__aenter__.return_value = database
            database.execute.return_value.fetchone.return_value = STOCK
            connect = AsyncMock(return_value=database)
            monkeypatch.setattr(connectors.psycopg.AsyncConnection, "connect", connect)
            result = await api.collect("A005930")
            assert database.execute.await_args.args[1] == ("005930",)
            assert result["lockup"]["status"] == "unavailable"
            assert result["lockup"]["dilution_pct"] is None
            assert result["news"] == []
            assert result["macro_context"]["treasury_10y"] is None
            assert result["macro_context"]["usd_krw"]["value"] == Decimal("3.125")
            assert [attempts[key] for key in ("news.json", "getLockUpRetuInfo_V3", "010210000")] == [4] * 3
            assert sorted(call.args[0] for call in sleep.await_args_list) == sorted(RETRY_DELAYS * 3)
            assert redis.set.await_args.kwargs["ex"] == 86_400

    asyncio.run(run())
