"""Evidence bundle: what chat collects for the answer, how it is numbered and how long it may take."""

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal as D
import json
from time import perf_counter, sleep
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend import dart_rag, evidence, llm, portfolio_graph, price_card
from backend.broker import KST, Balance, Candle, Quote
from backend.news_body import BodyReader
from backend.portfolio_graph import build_graph
from backend.portfolio_market import ScoreInputs
from backend.sync_stock_master import Stock
from test_module6_langgraph import NOW, RECEIPT, card_fixture, position, setup_market

REAL_CARD_UPDATES = price_card.card_updates
TODAY = NOW.date()
PREVIOUS = date(2026, 11, 19)
HANON = Stock("018880", "00161125", "KR7018880005", None, "한온시스템", "STOCK", "303", D(1000))
SAMSUNG = Stock("005930", "00126380", "KR7005930003", None, "삼성전자", "STOCK", "264", D(1000))
MACRO = {"as_of": "2026-11-20",
         "usd_krw": {"date": "2026-11-20", "value": D("1400.5"), "day_change": D("-3.1"), "month_change": D("10"),
                     "unit": "KRW/USD"},
         "base_rate": {"date": "2026-11-20", "value": D("2.50"), "day_change": D(0), "month_change": D(0), "unit": "%"},
         "treasury_3y": None,
         "treasury_10y": {"date": "2026-11-19", "value": D("3.011"), "day_change": None, "month_change": None,
                          "unit": "%"}}


def candle(day, volume, close=3555):
    return Candle(day, D(3100), D(3600), D(3050), D(close), D(volume))


def article(n=1, code="1", **changes):
    return {"title": f"기사 {code}-{n}", "description": f"요약 {n}", "link": f"https://news.example/{code}/{n}",
            "naver_link": "", "published_at": datetime(2026, 11, 20, 9, n, tzinfo=KST), **changes}


def chunk(receipt=RECEIPT, text="본문입니다.", name="주요사항보고서"):
    return {"rcept_no": receipt, "report_nm": name, "chunk_text": text, "rcept_dt": date(2026, 11, 20)}


def filing(receipt="20261120000777", name="최대주주변경", has_document=True):
    return {"rcept_no": receipt, "report_nm": name, "rcept_dt": TODAY, "has_document": has_document}


@pytest.fixture
def market(monkeypatch):
    data = setup_market(monkeypatch, [position()])
    data.broker.get_candle_history.return_value = [candle(PREVIOUS, 2711597), candle(TODAY, 8453963)]
    data.external.search_news.side_effect = lambda name, *_, **__: [article(code=name)]
    data.external.read_body.return_value = None
    data.etl.unindexed_filings.return_value = []
    monkeypatch.setattr(evidence, "fetch_stocks", AsyncMock(side_effect=lambda codes: {
        s.stock_code: s for s in (HANON, SAMSUNG) if s.stock_code in codes}))
    monkeypatch.setattr(dart_rag, "search", AsyncMock(side_effect=lambda corp, *_, **__: [
        chunk(RECEIPT[:-5] + corp[-5:])]))
    return data


def state(**changes):
    return {"user_query": "왜 올라?", "holdings": [], "score_inputs": {}, "quant_scorecards": {},
            "macro_context": MACRO, "simulation_result": None, **changes}


async def collect_evidence(market, snapshot, codes, question):
    """Both halves the graph runs apart: stock_worker's collect_stock() per stock, then synthesizer_node's bundle()."""
    deadline = snapshot.get("collect_deadline") or evidence.loop_time() + evidence.COLLECT_SECONDS
    bodies = BodyReader(max(len(codes), 1))
    parts = await asyncio.gather(*(evidence.collect_stock(market, snapshot, code, question, deadline, bodies)
                                   for code in codes))
    return evidence.bundle(market, snapshot, parts)


def collect(market, codes=("018880",), question="한온시스템 왜 올라?", **changes):
    return asyncio.run(collect_evidence(market, state(**changes), list(codes), question))


def texts(bundle, kind):
    return [item.text for item in bundle.items if item.kind == kind]


def today_items(bundle):
    return [item for item in bundle.items if item.kind == "price" and "당일" in item.title + item.text]


def test_today_bar_and_volume_multiple_are_evidence(market):
    bundle = collect(market)
    item, = today_items(bundle)
    for part in ("시가 3,100원", "고가 3,600원", "저가 3,050원", "현재가 3,555원", "거래량 8,453,963주", "3.12배",
                 "2,711,597주", "고가 대비 -45원(-1.25%)", "저가 대비 +505원(+16.56%)", "시가 대비 +455원(+14.68%)",
                 "전일 종가 3,555원 대비 +0원(+0.00%)"):
        assert part in item.text, part
    assert item.stock_code == "018880" and item.published_at.date() == TODAY
    assert item.collected_at == NOW and item.link is None
    assert market.broker.get_candle_history.await_args.kwargs == {"recent": True}


def test_price_items_date_the_earlier_closes(market):
    market.broker.get_candle_history.return_value = [
        candle(date(2026, 11, 18), 100, close=3400), candle(PREVIOUS, 2711597, close=3500), candle(TODAY, 8453963)]
    item, = today_items(collect(market))
    assert item.text.endswith("이전 종가: 2026-11-19 3,500원, 2026-11-18 3,400원")
    assert evidence.daily_moves([item])["018880"] == {TODAY: (D(3500), D(3555), "현재가"),
                                                      PREVIOUS: (D(3400), D(3500), "종가")}


def test_the_graph_bundle_flags_a_false_premise(market):
    question = "한온시스템 왜 급등해?"
    bundle = collect(market, question=question, user_query=question)
    item = bundle.items[-1]
    assert item.text.startswith(evidence.PREMISE_MISMATCH) and "+0.00% 보합" in item.text
    assert item.id == f"P-{sum(i.id.startswith('P-') for i in bundle.items)}"
    assert not collect(market, user_query="한온시스템 지금 사도 돼?").items[-1].text.startswith(evidence.PREMISE_MISMATCH)


def test_volume_multiple_is_decimal():
    assert evidence.volume_multiple(D(8453963), D(2711597)) == D("3.12")
    assert isinstance(evidence.volume_multiple(D(1), D(3)), D)
    assert evidence.volume_multiple(D(1), D(0)) is None


@pytest.mark.parametrize("now,bars", [
    (NOW, [candle(PREVIOUS, 100)]),
    (NOW, []),
    (NOW, [candle(PREVIOUS, 100), candle(TODAY, 0)]),  # a carried-over row without trades
    (NOW.replace(hour=8, minute=30), [candle(PREVIOUS, 100), candle(TODAY, 5)]),  # before the open
    (NOW + timedelta(days=1), [candle(PREVIOUS, 100), candle(TODAY, 200)]),  # Saturday
])
def test_without_a_bar_for_today_no_earlier_bar_is_called_today(market, now, bars):
    market.broker.clock = lambda: now
    market.broker.get_candle_history.return_value = bars
    bundle = collect(market)
    assert today_items(bundle) == []
    assert "한온시스템 당일 시세" in bundle.missing
    assert all(item.published_at.date() < now.date() for item in bundle.items
               if item.kind == "price" and "일봉" in item.title)


def test_volume_multiple_needs_the_previous_session(market):
    market.broker.get_candle_history.return_value = [candle(date(2026, 11, 18), 100), candle(TODAY, 300)]
    item, = today_items(collect(market))
    assert "배" not in item.text and "전일" not in item.text


@pytest.mark.parametrize("now,closed", [
    (NOW, PREVIOUS), (NOW.replace(hour=8), date(2026, 11, 18)),
    (NOW + timedelta(days=1), PREVIOUS), (NOW + timedelta(days=3), TODAY)])
def test_previous_close_precedes_the_latest_started_session(market, now, closed):
    market.broker.clock = lambda: now
    assert collect(market).previous_close_at == datetime(closed.year, closed.month, closed.day, 15, 30, tzinfo=KST)


def test_flow_is_dated_and_never_called_today(market):
    bundle = collect(market)
    item, = [i for i in bundle.items if i.kind == "flow"]
    assert "2026-11-20" in item.title and "당일" not in item.title + item.text
    assert "외국인 5주" in item.text and "기관 10주" in item.text
    assert item.published_at.date() == TODAY
    market.broker.get_five_day_flow.assert_awaited_once()


def test_held_stock_reuses_the_collected_flow(market):
    inputs = ScoreInputs(HANON, market.broker.get_five_day_flow.return_value)
    assert texts(collect(market, score_inputs={"018880": inputs}), "flow")
    market.broker.get_five_day_flow.assert_not_awaited()
    evidence.fetch_stocks.assert_not_awaited()


def test_macro_series_and_scores_are_separate_evidence(market):
    card = {"scores": {"flow": 25, "momentum": 15, "earnings": None, "overhang": 5}, "total": None,
            "dilution_pct": D("3.5")}
    bundle = collect(market, quant_scorecards={"018880": card})
    macro = texts(bundle, "macro")
    assert len(macro) == 3 and any("1,400.5원" in t and "2026-11-20" in t and "-3.1" in t for t in macro)
    assert any("2.50%" in t for t in macro) and any("3.011%" in t and "2026-11-19" in t for t in macro)
    score = texts(bundle, "score")
    assert len(score) == 4 and any("3.5%" in t for t in score) and any("수급 점수 25점" in t for t in score)
    assert not any("실적" in t for t in score)
    assert not any("제외" in t for t in score)
    assert "한온시스템 실적 점수" in bundle.missing and "국고채 3년 금리" in bundle.missing


def test_excluded_out_of_the_money_shares_are_their_own_evidence(market):
    card = {"scores": {"flow": 25, "momentum": 15, "earnings": None, "overhang": 15}, "total": None,
            "dilution_pct": D("1.5"), "excluded_dilution_pct": D("4")}
    score = texts(collect(market, quant_scorecards={"018880": card}), "score")
    excluded, = [t for t in score if "제외" in t]
    assert "전환가액의 80% 미만" in excluded and "4%" in excluded


@pytest.mark.parametrize("basis,phrase", [
    ("adjusted", "전환가액 조정 반영"), ("floor", "리픽싱 하한 기준으로 보수 산정"),
    ("uncertain", "조정 정보가 불확실"),
])
def test_refixing_basis_is_shown_as_evidence(market, basis, phrase):
    card = {"scores": {"flow": 25, "momentum": 15, "earnings": None, "overhang": 15}, "total": None,
            "dilution_pct": D("1.5"), "overhang_basis": (basis,)}
    note, = [t for t in texts(collect(market, quant_scorecards={"018880": card}), "score") if "산정 기준" in t]
    assert phrase in note and "한온시스템" in note


def test_no_scores_and_no_macro_make_no_evidence(market):
    bundle = collect(market, macro_context=None)
    assert texts(bundle, "score") == [] and texts(bundle, "macro") == []
    assert "환율·금리" in bundle.missing


def test_card_evidence_carries_levels_but_not_the_cards_own_sentences(market):
    card, = texts(collect(market), "card")
    for part in ("매수가(매수 검토) 95원", "매도가(차익 실현 검토) 105원"):
        assert part in card
    assert "상단" not in card and "110원" not in card
    assert "지지" not in card and "거래됩니다" not in card


def test_filings_are_searched_with_the_question(market):
    bundle = collect(market, question="급등 이유가 뭐야?")
    args, kwargs = dart_rag.search.await_args
    assert args == ("00161125", "급등 이유가 뭐야?") and kwargs["limit"] == 5
    assert (kwargs["since"], kwargs["until"]) == (TODAY - timedelta(days=60), TODAY)
    item, = [i for i in bundle.items if i.kind == "filing"]
    assert item.text == "본문입니다." and item.partial is False
    assert item.link == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + RECEIPT[:-5] + "61125"
    assert item.published_at.date() == TODAY


def test_new_filings_are_checked_and_unindexed_ones_give_title_and_date_only(market):
    market.etl.unindexed_filings.return_value = [filing()]
    market.etl.start_ingest = Mock(side_effect=lambda *_: asyncio.ensure_future(asyncio.sleep(0)))
    bundle = collect(market)
    market.etl.unindexed_filings.assert_awaited_once_with("00161125", TODAY - timedelta(days=60), TODAY)
    market.etl.start_ingest.assert_called_once_with("018880", "00161125", TODAY - timedelta(days=60), TODAY)
    partial, = [i for i in bundle.items if i.kind == "filing" and i.partial]
    assert partial.title == "최대주주변경" and "2026-11-20" in partial.text and "본문" in partial.text
    assert partial.link.endswith("20261120000777")


def test_a_filing_indexed_while_waiting_is_not_repeated_as_title_only(market):
    market.etl.unindexed_filings.return_value = [filing(RECEIPT[:-5] + "61125", "주요사항보고서")]
    market.etl.start_ingest = Mock(side_effect=lambda *_: asyncio.ensure_future(asyncio.sleep(0)))
    item, = [i for i in collect(market).items if i.kind == "filing"]
    assert item.partial is False


def test_filing_without_a_document_starts_no_ingest(market):
    market.etl.unindexed_filings.return_value = [filing(name="[첨부정정]보고서", has_document=False)]
    market.etl.start_ingest = Mock()
    bundle = collect(market)
    market.etl.start_ingest.assert_not_called()
    assert any(i.partial and i.title == "[첨부정정]보고서" for i in bundle.items)


def test_slow_ingest_is_not_cancelled_and_search_still_runs(market, monkeypatch):
    monkeypatch.setattr(evidence, "INGEST_WAIT", 0.05)
    market.etl.unindexed_filings.return_value = [filing()]

    async def run():
        ingest = asyncio.create_task(asyncio.sleep(30))
        market.etl.start_ingest = Mock(return_value=ingest)
        bundle = await collect_evidence(market, state(), ["018880"], "왜?")
        alive = not ingest.done()
        ingest.cancel()
        return bundle, alive

    bundle, alive = asyncio.run(run())
    assert alive and {i.partial for i in bundle.items if i.kind == "filing"} == {True, False}


def test_list_of_unindexed_filings_is_bounded_newest_first(market):
    market.etl.unindexed_filings.return_value = [
        filing(f"202611200{n:05}", f"공시 {n}", False) for n in range(40, 0, -1)]
    partial = [i.title for i in collect(market).items if i.partial and i.kind == "filing"]
    assert partial == [f"공시 {n}" for n in range(40, 30, -1)]


@pytest.mark.parametrize("source,label", [("list", "한온시스템 새 공시 확인"), ("search", "한온시스템 공시 본문")])
def test_failed_filing_steps_keep_the_other(market, source, label):
    market.etl.unindexed_filings.return_value = [filing(has_document=False)]
    if source == "list":
        market.etl.unindexed_filings.side_effect = ValueError("DART_API_KEY is required")
    else:
        dart_rag.search.side_effect = RuntimeError("no GPU")
    bundle = collect(market)
    assert label in bundle.missing
    assert [i.partial for i in bundle.items if i.kind == "filing"] == [source == "search"]


def test_etf_has_no_filings(market):
    etf = Stock("069500", None, "KR7069500007", None, "KODEX 200", "ETF", None, D(1))
    evidence.fetch_stocks.side_effect = lambda codes: {"069500": etf}
    bundle = collect(market, ["069500"])
    assert texts(bundle, "filing") == [] and not any("공시" in m for m in bundle.missing)
    dart_rag.search.assert_not_awaited()


def test_news_is_summary_only_with_a_safe_link(market):
    market.external.search_news.side_effect = lambda *_, **__: [article(1), article(2, link="javascript:alert(1)")]
    first, second = [i for i in collect(market).items if i.kind == "news"]
    assert first.partial and first.text == "요약 1" and first.source == "news.example"
    assert first.published_at == datetime(2026, 11, 20, 9, 1, tzinfo=KST)
    assert second.link is None and second.source == "뉴스"


def test_news_is_searched_with_the_masked_question(market):
    market.broker.settings = SimpleNamespace(live=SimpleNamespace(account_no="87654321"), virtual=None)
    collect(market, question="계좌 12345678-01, 87654321 급등 이유?")
    (name, question), kwargs = market.external.search_news.await_args
    assert name == "한온시스템" and "급등 이유" in question
    assert "12345678" not in question and "87654321" not in question
    assert kwargs["limit"] == 10 and 0 < kwargs["timeout"] < evidence.COLLECT_SECONDS
    market.external.get_news.assert_not_awaited()


def many_articles(name, *_, **__):
    return [article(n, name) for n in range(1, 11)]


def news_of(bundle):
    return [item for item in bundle.items if item.kind == "news"]


def test_top_four_articles_are_read_and_the_rest_stay_summaries(market):
    market.external.search_news.side_effect = many_articles
    market.external.read_body.side_effect = lambda url: "본문 " + url
    news = news_of(collect(market))
    assert [(i.partial, i.text[:2]) for i in news] == [(False, "본문")] * 4 + [(True, "요약")] * 6
    assert [c.args for c in market.external.read_body.await_args_list] == [(i.link,) for i in news[:4]]


def test_body_is_masked_like_every_other_text(market):
    market.broker.settings = SimpleNamespace(live=SimpleNamespace(account_no="87654321"), virtual=None)
    market.external.read_body.side_effect = lambda url: f"계좌 87654321, 12345678-01, 공시 {RECEIPT} 본문"
    item, = news_of(collect(market))
    assert item.partial is False and item.text.endswith("본문")
    for number in ("87654321", "12345678", RECEIPT):
        assert number not in item.text


@pytest.mark.parametrize("failure", [None, RuntimeError("private-detail")])
def test_an_unread_body_leaves_the_summary(market, failure):
    market.external.read_body.side_effect = failure
    bundle = collect(market)
    item, = news_of(bundle)
    assert item.partial and item.text == "요약 1" and "한온시스템 뉴스" not in bundle.missing


def test_slow_bodies_keep_the_summaries_and_the_bodies_already_read(market, monkeypatch):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 0.3)
    market.external.search_news.side_effect = many_articles

    async def body(url):
        if not url.endswith("/2"):
            await asyncio.sleep(60)
        return "본문"

    market.external.read_body.side_effect = body
    started = perf_counter()
    bundle = collect(market)
    assert perf_counter() - started < 2
    assert [i.text for i in news_of(bundle)][:3] == ["요약 1", "본문", "요약 3"] and len(news_of(bundle)) == 10
    assert "한온시스템 뉴스" not in bundle.missing


def test_a_stuck_body_step_does_not_make_the_news_missing(market, monkeypatch):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 0.1)

    monkeypatch.setattr(evidence.BodyReader, "read", lambda *_: hang())
    bundle = collect(market)
    assert len(news_of(bundle)) == 1 and "한온시스템 뉴스" not in bundle.missing


def test_four_bodies_are_shared_by_the_question(market):
    market.external.search_news.side_effect = many_articles
    market.external.read_body.side_effect = lambda url: "본문"
    news = news_of(collect(market, ["018880", "005930"]))
    assert {code: sum(not i.partial for i in news if i.stock_code == code) for code in ("018880", "005930")} == {
        "018880": 2, "005930": 2}


def test_the_graphs_workers_share_four_bodies(monkeypatch):
    market = setup_market(monkeypatch, [position(f"00000{n}") for n in (1, 2, 3)])
    market.external.search_news.side_effect = many_articles
    market.external.read_body.side_effect = lambda url: "본문"
    result = run_graph(market, "내 계좌 어때?")
    read = [i for i in news_of(result["evidence"]) if not i.partial]
    assert len(read) == market.external.read_body.await_count == 4
    assert {i.stock_code for i in read} == {"000001", "000002", "000003"}


def test_the_row_for_the_client_carries_no_article_body(market):
    market.external.read_body.side_effect = lambda url: "긴 본문"
    part = asyncio.run(stock_part(market))
    part.card = {"band": card_fixture("018880", "한온시스템", docs=())["band"]}
    assert "긴 본문" not in str(portfolio_graph.worker_row(part))


async def stock_part(market):
    return await evidence.collect_stock(market, state(), "018880", "왜?", evidence.loop_time() + 5)


def test_numbers_are_global_unique_and_carry_no_private_number(market):
    account = "12345678-01"
    market.broker.settings = SimpleNamespace(live=SimpleNamespace(account_no="87654321"), virtual=None)
    market.external.search_news.side_effect = lambda name, *_, **__: [
        article(code=name, title=f"{name} {RECEIPT} {account}", description=f"계좌 87654321 {RECEIPT}")]
    dart_rag.search.side_effect = lambda corp, *_, **__: [
        chunk(RECEIPT[:-5] + corp[-5:], f"정정 {RECEIPT} 계좌 {account}", f"보고서 {RECEIPT}")]
    bundle = collect(market, ["018880", "005930"])
    ids = [item.id for item in bundle.items]
    assert len(ids) == len(set(ids)) and {"DOC-1", "DOC-2", "NEWS-1", "NEWS-2", "P-1"} <= set(ids)
    for prefix in ("P", "NEWS", "DOC"):
        numbers = [int(i.split("-")[1]) for i in ids if i.startswith(prefix + "-")]
        assert numbers == list(range(1, len(numbers) + 1))
    assert {i.stock_code for i in bundle.items if i.kind == "filing"} == {"018880", "005930"}
    for item in bundle.items:
        for text in (item.id, item.title, item.text, item.source):
            assert RECEIPT not in text and "12345678" not in text and "87654321" not in text


def test_one_number_per_filing_and_article(market):
    dart_rag.search.side_effect = lambda *_, **__: [chunk(text="첫 부분"), chunk(text="둘째 부분")]
    market.external.search_news.side_effect = lambda *_, **__: [article()]
    bundle = collect(market, ["018880", "005930"])
    item, = [i for i in bundle.items if i.kind == "filing"]
    assert "첫 부분" in item.text and item.text.count("둘째 부분") == 1
    assert len([i for i in bundle.items if i.kind == "news"]) == 1


async def hang(*args, **kwargs):
    await asyncio.sleep(60)


@pytest.mark.parametrize("source,label", [
    ("candles", "한온시스템 당일 시세"), ("flow", "한온시스템 수급"), ("news", "한온시스템 뉴스"),
    ("list", "한온시스템 새 공시 확인"), ("search", "한온시스템 공시 본문"), ("card", "한온시스템 가격 카드")])
@pytest.mark.parametrize("failure", ["hang", "error"])
def test_one_stuck_source_never_holds_the_rest(market, monkeypatch, source, label, failure):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 0.3)
    target = {"candles": market.broker.get_candle_history, "flow": market.broker.get_five_day_flow,
              "news": market.external.search_news, "list": market.etl.unindexed_filings, "search": dart_rag.search,
              "card": price_card.get_or_build_card}[source]
    target.side_effect = hang if failure == "hang" else RuntimeError("private-detail")
    started = perf_counter()
    bundle = collect(market)
    assert perf_counter() - started < 2
    assert label in bundle.missing and len(bundle.items) > 5 and "private" not in str(bundle)


def test_stuck_filing_list_does_not_take_the_search_with_it(market, monkeypatch):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 2)
    monkeypatch.setattr(evidence, "LIST_SECONDS", 0.05)
    market.etl.unindexed_filings.side_effect = hang
    bundle = collect(market)
    assert texts(bundle, "filing") == ["본문입니다."] and "한온시스템 새 공시 확인" in bundle.missing


def test_a_source_that_resists_cancellation_cannot_hold_the_answer(market, monkeypatch):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 0.1)

    async def stubborn(*args, **kwargs):
        for _ in range(8):
            try:
                await asyncio.sleep(0.2)
            except asyncio.CancelledError:
                pass
        return []

    market.external.search_news.side_effect = stubborn

    async def run():
        started = perf_counter()
        bundle = await collect_evidence(market, state(), ["018880"], "왜?")
        return perf_counter() - started, bundle

    elapsed, bundle = asyncio.run(run())
    assert elapsed < 1 and "한온시스템 뉴스" in bundle.missing


def test_abandoned_search_returns_the_gpu_permit(market, monkeypatch):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 0.1)

    async def search(*args, **kwargs):
        await dart_rag._gpu_call(sleep, 0.4)
        return []

    async def run():
        monkeypatch.setattr(dart_rag, "gpu_semaphore", asyncio.Semaphore(1))
        monkeypatch.setattr(dart_rag, "search", search)
        bundle = await collect_evidence(market, state(), ["018880", "005930"], "왜?")
        await asyncio.sleep(0.6)
        return bundle, dart_rag.gpu_semaphore.locked()

    bundle, locked = asyncio.run(run())
    assert "한온시스템 공시 본문" in bundle.missing and "삼성전자 공시 본문" in bundle.missing and not locked


def test_unknown_stock_is_reported_missing(market):
    price_card.get_or_build_card.side_effect = price_card.StockPriceUnavailable("unknown")
    bundle = collect(market, ["999999"])
    assert "999999 종목 정보" in bundle.missing
    assert {item.kind for item in bundle.items} == {"macro"}


def test_master_failure_falls_back_to_the_held_mapping(market):
    evidence.fetch_stocks.side_effect = RuntimeError("db down")
    bundle = collect(market, holdings=[{"stock_code": "018880", "name": "한온시스템", "asset_type": "STOCK",
                                        "corp_code": "00161125", "isin_cd": None}])
    assert texts(bundle, "filing") and texts(bundle, "news")


# Graph wiring ---------------------------------------------------------------------------------------

def run_graph(market, query="종목000001 왜 올라?", selected=None):
    return asyncio.run(build_graph(market).ainvoke({"user_query": query, "selected_stock_code": selected}))


def test_graph_keeps_the_numbered_bundle_in_its_internal_state(market):
    result = run_graph(market)
    bundle = result["evidence"]
    assert isinstance(bundle, evidence.EvidenceBundle)
    assert {"price", "flow", "macro", "score", "card", "news", "filing"} == {i.kind for i in bundle.items}
    assert dart_rag.search.await_args.args[1] == "종목000001 왜 올라?"
    row, = result["verified_stock_results"]
    assert set(row) <= {"stock_code", "card", "doc_map", "disclosures", "news", "warnings"}


def test_empty_fanout_still_bundles_macro(market):
    market.broker.get_balance.return_value = Balance(D(1), D(1), D(1), ())
    assert {i.kind for i in run_graph(market, "내 계좌 위험")["evidence"].items} == {"macro"}


def test_market_phase_and_workers_share_one_deadline(market, monkeypatch):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 1.0)
    collect_market = market.collect

    async def slow_collect():
        await asyncio.sleep(0.7)
        return await collect_market()

    market.collect = slow_collect
    for source in (market.broker.get_candle_history, market.external.search_news, dart_rag.search):
        source.side_effect = hang
    started = perf_counter()
    result = run_graph(market)
    assert perf_counter() - started < 1.6
    assert "종목000001 뉴스" in result["evidence"].missing


def test_stuck_orderable_cash_ends_with_the_deadline(market, monkeypatch):
    monkeypatch.setattr(evidence, "COLLECT_SECONDS", 0.5)
    market.orderable_cash = hang
    started = perf_counter()
    result = run_graph(market, "종목000001 200원 추매하면?")
    assert perf_counter() - started < 2
    assert "주문 가능 현금" in result["simulation_result"]["message"]
    assert "주문 가능 현금" in result["evidence"].missing
    # The slow cash lookup stopped in time for the workers.
    assert texts(result["evidence"], "news")


def test_chat_takes_the_first_card_update_and_never_waits(market, monkeypatch):
    closed = []

    async def updates(_, code):
        try:
            yield card_fixture(code, "종목" + code)
            await asyncio.sleep(30)
            raise AssertionError("chat must not ask for the analyst's card")
        finally:
            closed.append(code)

    monkeypatch.setattr(price_card, "card_updates", updates)
    started = perf_counter()
    result = run_graph(market)
    assert perf_counter() - started < 5 and closed == ["000001"]
    assert not hasattr(portfolio_graph, "CARD_WAIT_SECONDS")
    assert not any("가격 카드" in warning for warning in result["guardrail_warnings"])


def test_chat_starts_no_analyst_call_or_build(market, monkeypatch):
    monkeypatch.setattr(price_card, "card_updates", REAL_CARD_UPDATES)
    monkeypatch.setattr(price_card, "fetch_stocks", AsyncMock(return_value={
        "000001": Stock("000001", "00000001", None, None, "종목000001", "STOCK", "261", D(10000))}))
    market.broker.redis = AsyncMock(get=AsyncMock(return_value=None), set=AsyncMock())
    market.broker.get_quote.return_value = Quote("000001", D(100), "kis", change_pct=D(1))
    invoke = AsyncMock(side_effect=llm.LLMUnavailable("offline"))
    monkeypatch.setattr(llm, "invoke", invoke)
    result = run_graph(market)
    assert [call.args[0] for call in invoke.await_args_list] == ["answer"]
    # Chat caches its fundamental scores for the card screens, never a price card.
    written = [call.args[0] for call in market.broker.redis.set.await_args_list]
    assert price_card.card_builds == {} and not [key for key in written if key.startswith("finguard:price-card")]
    assert written == ["finguard:fundamentals:v1:000001:" + NOW.date().isoformat()]
    price_card.record_card.assert_not_awaited()
    # The local card has no filings of its own; the row still carries the collected ones.
    row, = result["verified_stock_results"]
    assert row["card"]["ai_status"] == "local" and list(row["doc_map"]) == ["DOC-1"]
    context = json.loads(invoke.await_args.args[2])
    assert {"news", "filing", "card", "price"} <= {row["kind"] for row in context["evidence"]}
    assert "본문입니다." in [row["text"] for row in context["evidence"]]


def test_card_failure_still_answers_with_the_other_evidence(market):
    price_card.get_or_build_card.side_effect = RuntimeError("private-detail")
    result = run_graph(market)
    assert "종목000001 가격 카드를 만들 수 없어 카드 없이 답변합니다." in result["guardrail_warnings"]
    assert "종목000001 가격 카드" in result["evidence"].missing
    assert texts(result["evidence"], "news")
    row, = result["verified_stock_results"]
    assert row["card"] is None and list(row["doc_map"]) == ["DOC-1"]


def test_finished_card_keeps_its_own_filing_numbers():
    row = portfolio_graph.worker_row(evidence.StockEvidence(
        "000001", "종목000001", card=card_fixture("000001", "종목000001"), chunks=[chunk("20261120000009")]))
    assert row["doc_map"] == {"DOC-1": RECEIPT}


def test_local_card_row_numbers_the_searched_filings():
    local = card_fixture("000001", "종목000001", docs=())["band"]
    row = portfolio_graph.worker_row(evidence.StockEvidence("000001", "종목000001", card={"band": local}, chunks=[
        chunk(text="첫 부분"), chunk(text="둘째 부분"), chunk("20261120000009")]))
    assert row["doc_map"] == {"DOC-1": RECEIPT, "DOC-2": "20261120000009"} and len(row["disclosures"]) == 2
    assert row["card"] is local  # a cached band is never edited in place


def test_evidence_never_reaches_the_client(market):
    from backend.main import PUBLIC_FIELDS
    assert not {"evidence", "stock_evidence", "collect_deadline"} & set(PUBLIC_FIELDS)


def test_chat_card_carries_the_fundamental_warning_of_its_scorecard(market):
    score = {"scores": {"earnings": 10, "overhang": 0, "flow": 25, "momentum": 15}, "total": 50,
             "dilution_pct": D("12.5")}

    async def run():
        return await evidence.collect_stock(
            market, state(quant_scorecards={"018880": score}), "018880", "왜?", evidence.loop_time() + 5)

    part = asyncio.run(run())
    band = part.card["band"]
    warning = "펀더멘털 위험(오버행 희석률 12.5%)이 큰 종목이라 매수가는 기술적 참고선일 뿐입니다."
    assert band["warnings"] == [warning] and band["levels"]["buy_zone"]["warning"] == warning
    assert band["levels"]["buy_zone"]["price"] == D(95)


def test_chat_card_of_an_unheld_stock_uses_the_scores_the_card_screen_cached(market):
    from backend import fundamentals
    from test_price_bands import MemoryRedis

    market.broker.redis = MemoryRedis()
    part = {"scores": {"earnings": 25, "overhang": 0}, "dilution_pct": D("12.5")}
    asyncio.run(fundamentals.remember(market.broker, TODAY, {"018880": part}))

    async def run():
        return await evidence.collect_stock(market, state(), "018880", "왜?", evidence.loop_time() + 5)

    band = asyncio.run(run()).card["band"]
    warning = "펀더멘털 위험(오버행 희석률 12.5%)이 큰 종목이라 매수가는 기술적 참고선일 뿐입니다."
    assert band["fundamental"] == {"status": "risk", "message": warning} and band["warnings"] == [warning]

    market.broker.redis = MemoryRedis()  # nothing cached: unknown, not clear
    assert asyncio.run(run()).card["band"]["fundamental"]["status"] == "unknown"


def test_card_evidence_names_a_failed_daily_bar_lookup():
    stock = SimpleNamespace(stock_code="012200", corp_name="계양전기")
    level = {"price": D(3000)}
    band = {"ai_status": "local", "range_status": "unavailable", "facts": [],
            "levels": {"buy_zone": level, "sell_zone": level}}
    now = datetime(2026, 12, 3, 10, tzinfo=KST)
    items = evidence.card_items(stock, {"band": band, "as_of": now.isoformat()}, now)
    assert len(items) == 1
    assert "계양전기 2주 가격 카드(기본 계산·시세(일봉) 조회 실패): " in items[0].text
