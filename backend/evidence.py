"""Everything chat collected for one answer: dated, numbered [P-n]·[NEWS-n]·[DOC-n] evidence and what is missing."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
import logging
from typing import Literal
from urllib.parse import urlsplit

from backend import dart_rag, fundamentals, price_card
from backend.citations import mask_receipts
from backend.finance_calc import OVERHANG_BASIS_NOTES
from backend.market_time import CONFIRMATION_TIME, KST, krx_calendar, previous_close, session_close
from backend.news_body import BodyReader
from backend.price_bands import pct, with_fundamental_warning
from backend.report import verdict_phrase, won
from backend.stock_analysis import LEVEL_LABELS, SHARE_FACTS, WEB_LINK, fact_text, mask_accounts
from backend.stock_master import fetch_stocks
from backend.sync_stock_master import Stock
from backend.timing import measured


logger = logging.getLogger(__name__)
# The whole chat collection: MarketData.collect(), then the workers, against one deadline.
COLLECT_SECONDS = 15
MASTER_SECONDS = 3
LIST_SECONDS = 4
# A new filing is usually searchable within this wait; ingestion goes on in the background either way.
INGEST_WAIT = 3
NEWS_LIMIT = 10
CHUNK_LIMIT = 5
# Title-only filings; a stock never ingested before can list dozens.
TITLE_LIMIT = 10
DISCLOSURE_DAYS = 60
DART_LINK = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
SCORES = {"flow": "수급", "momentum": "모멘텀", "earnings": "실적", "overhang": "오버행"}
MACRO = {"usd_krw": "원/달러 환율", "base_rate": "한국은행 기준금리",
         "treasury_3y": "국고채 3년 금리", "treasury_10y": "국고채 10년 금리"}
PREFIX = {"news": "NEWS", "filing": "DOC"}
CASH = "주문 가능 현금"
CASH_UNAVAILABLE = f"{CASH}을 제때 확인하지 못해 시뮬레이션을 하지 못했습니다."


@dataclass(frozen=True)
class Evidence:
    id: str  # global "P-1" | "NEWS-1" | "DOC-1"; empty until bundle() numbers it
    kind: Literal["price", "flow", "macro", "score", "card", "news", "filing"]
    stock_code: str | None
    title: str
    text: str  # model input; 14-digit receipts and account numbers are masked
    source: str
    link: str | None  # the DART viewer or an http(s) article
    published_at: datetime | None
    collected_at: datetime
    partial: bool = False  # only a summary or a title was read


@dataclass(frozen=True)
class EvidenceBundle:
    items: tuple[Evidence, ...]
    missing: tuple[str, ...]
    # Close before the latest started session: older material cannot directly explain that session's move.
    previous_close_at: datetime | None
    names: tuple[str, ...] = ()  # the stocks asked about and held


@dataclass
class StockEvidence:
    """One worker's unnumbered evidence, and the card update it was answered with."""
    code: str
    name: str
    items: list[Evidence] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    card: dict | None = None
    chunks: list[dict] = field(default_factory=list)  # the searched passages behind the filing items, in rank order


def account_numbers(broker) -> list[str]:
    """Configured account identifiers (KIS CANO for both domains, Toss account seq) to mask."""
    settings = getattr(broker, "settings", None)
    candidates = [getattr(getattr(settings, domain, None), "account_no", None) for domain in ("live", "virtual")]
    candidates.append(getattr(getattr(getattr(broker, "account", None), "settings", None), "account_seq", None))
    return [value.strip() for value in candidates if isinstance(value, str) and value.strip()]


def loop_time() -> float:
    return asyncio.get_running_loop().time()


def remaining(deadline) -> float:
    return max(0.0, deadline - loop_time())


def volume_multiple(today: Decimal, previous: Decimal) -> Decimal | None:
    return (today / previous).quantize(Decimal("0.01"), ROUND_HALF_UP) if previous > 0 else None


def day_start(day: date) -> datetime:
    return datetime.combine(day, time(), KST)


def trading_now(now) -> bool:
    """Today is a KRX session that has opened, so a bar dated today holds today's trades."""
    calendar = krx_calendar()
    return calendar.is_session(now.date()) and now >= calendar.session_open(now.date())


def price_items(stock, candles, now):
    """Today's bar, or nothing but the dated latest bar; an earlier bar is never called today's."""
    today, code, name = now.date(), stock.stock_code, stock.corp_name
    bars = sorted((c for c in candles if c.time <= today), key=lambda c: c.time)
    bar = bars[-1] if bars and bars[-1].time == today and bars[-1].volume > 0 and trading_now(now) else None
    if bar is None:
        # A row dated today that carries no trades of today repeats an older price.
        older = [c for c in bars if c.time < today]
        if not older:
            return [], False
        last = older[-1]
        return [Evidence("", "price", code, f"{name} 최근 거래일 일봉 ({last.time.isoformat()})",
                         f"{name} {last.time.isoformat()} {_ohlc(last, '종가')}", "국내 시세", None,
                         session_close(last.time) if krx_calendar().is_session(last.time) else day_start(last.time),
                         now)], False
    close = session_close(today)
    at = min(now, close)
    text = f"{name} {at:%Y-%m-%d %H:%M} 기준 당일 {_ohlc(bar, '현재가')}"
    if now.time() < CONFIRMATION_TIME:
        text += " (장중 미확정 누적값)"
    # The differences a reader wants are computed here, so the model never has to.
    gaps = [("고가", bar.high), ("저가", bar.low), ("시가", bar.open)]
    prior = next((c for c in bars if c.time == krx_calendar().previous_session(today).date()), None)
    if prior is not None:
        gaps.append((f"전일 종가 {won(prior.close)}", prior.close))
    gaps = [(label, bar.close - base, pct(bar.close, base)) for label, base in gaps]
    if gaps := [f"{label} 대비 {gap:+,.0f}원({change:+f}%)" for label, gap, change in gaps if change is not None]:
        text += ". " + ", ".join(gaps)
    if prior is not None:
        multiple = volume_multiple(bar.volume, prior.volume)
        if multiple is not None:
            text += f". 거래량은 전일 {prior.volume:,.0f}주의 {multiple:f}배"
    return [Evidence("", "price", code, f"{name} 당일 시세", text, "국내 시세", None, at, now)], True


def _ohlc(bar, close_label):
    return (f"시가 {won(bar.open)}, 고가 {won(bar.high)}, 저가 {won(bar.low)}, {close_label} {won(bar.close)}, "
            f"거래량 {bar.volume:,.0f}주")


def flow_item(stock, flow, now):
    name, on = stock.corp_name, flow.as_of
    return Evidence(
        "", "flow", stock.stock_code, f"{name} 최근 5거래일 확정 수급 (기준일 {on.isoformat()})",
        f"{name} {flow.days[0].session.isoformat()}~{on.isoformat()} 5거래일 누적 순매수: "
        f"외국인 {flow.foreign_net_buy:,f}주, 기관 {flow.institution_net_buy:,f}주",
        "거래소 확정 수급", None, session_close(on) if krx_calendar().is_session(on) else day_start(on), now)


def card_items(stock, update, now):
    """The card's prices and chart figures. Its reasons, summary and risks are never evidence."""
    band, code, name = update["band"], stock.stock_code, stock.corp_name
    try:
        at = datetime.fromisoformat(update["as_of"])
    except (KeyError, TypeError, ValueError):
        at = None
    basis = {"local": "기본 계산", "partial": "AI·기본 계산 혼합"}.get(band.get("ai_status"), "AI")
    levels = ", ".join(f"{LEVEL_LABELS[key]} {won(band['levels'][key]['price'])}"
                       for key in LEVEL_LABELS if key in band["levels"])
    # The 매수·관망·매도 word reflects this account's position and cash; a buy or sell answer still needs P-/DOC-.
    verdict = f", {phrase}" if (phrase := verdict_phrase(band)) else ""
    items = [Evidence("", "card", code, f"{name} 2주 가격 카드", f"{name} 2주 가격 카드({basis}): {levels}{verdict}",
                      "FinGuard 가격 카드", None, at, now)]
    facts = [fact_text(name, fact) for fact in band["facts"]
             if fact["label"] != "현재가" and fact["label"] not in SHARE_FACTS]
    if facts:
        items.append(Evidence("", "price", code, f"{name} 기술 지표", ", ".join(facts), "확정 일봉 계산", None, at, now))
    return items


def news_items(stock, articles, now, body=lambda link: None):
    """The article's body where it was read, else the search summary."""
    items = []
    for article in articles[:NEWS_LIMIT]:
        link = article.get("link") or ""
        link = link if WEB_LINK.match(link) else None
        published = article.get("published_at")
        text = body(link)
        items.append(Evidence("", "news", stock.stock_code, article["title"], text or article.get("description") or "",
                              urlsplit(link).hostname or "뉴스" if link else "뉴스", link,
                              published if isinstance(published, datetime) else None, now, partial=not text))
    return items


def filing_items(stock, chunks, unindexed, now):
    """One item per filing: searched chunks first, then the title and date of filings not indexed yet."""
    texts, rows = {}, {}
    for row in chunks:
        rows.setdefault(row["rcept_no"], row)
        texts.setdefault(row["rcept_no"], []).append(row["chunk_text"])

    def item(row, text, partial=False):
        on = row.get("rcept_dt")
        return Evidence("", "filing", stock.stock_code, row["report_nm"], text, "DART 공시", DART_LINK + row["rcept_no"],
                        day_start(on) if on else None, now, partial)

    items = [item(row, "\n".join(dict.fromkeys(texts[receipt]))) for receipt, row in rows.items()]
    titles = [row for row in unindexed if row["rcept_no"] not in rows][:TITLE_LIMIT]
    return items + [item(row, f"{row['report_nm']} (접수일 {row['rcept_dt'].isoformat()}, 본문은 확인하지 못함)", True)
                    for row in titles]


def score_items(name, code, card, now):
    if not card:
        return [], []
    scores = card.get("scores")
    if scores is None:
        # ETF cards have no scores by design; a status marks a stock whose inputs failed.
        return [], [f"{name} 정량 점수"] if card.get("status") else []
    items, missing = [], []
    for key, label in SCORES.items():
        if scores.get(key) is None:
            missing.append(f"{name} {label} 점수")
        else:
            items.append(Evidence("", "score", code, f"{name} {label} 점수",
                                  f"{name} {label} 점수 {scores[key]}점 (25점 만점)", "FinGuard 로컬 계산", None, None, now))
    if card.get("dilution_pct") is not None:
        items.append(Evidence("", "score", code, f"{name} 오버행 희석률", f"{name} 오버행 희석률 {card['dilution_pct']:f}%",
                              "FinGuard 로컬 계산", None, None, now))
    if card.get("excluded_dilution_pct"):
        items.append(Evidence("", "score", code, f"{name} 오버행 제외 물량",
                              f"{name} 현재가가 전환가액의 80% 미만이어서 오버행에서 제외한 전환 물량 "
                              f"{card['excluded_dilution_pct']:f}%", "FinGuard 로컬 계산", None, None, now))
    for basis in card.get("overhang_basis") or ():
        items.append(Evidence("", "score", code, f"{name} 오버행 산정 기준",
                              f"{name} {OVERHANG_BASIS_NOTES[basis]}", "FinGuard 로컬 계산", None, None, now))
    return items, missing


def macro_items(context, now):
    if not context:
        return [], ["환율·금리"]
    items, missing = [], []
    for key, label in MACRO.items():
        series = context.get(key)
        if not series:
            missing.append(label)
            continue
        unit, change_unit = ("%", "%p") if series["unit"] == "%" else ("원", "원")
        text = f"{label} {series['value']:,f}{unit} (기준일 {series['date']})"
        changes = [f"{name} {series[field]:+,f}{change_unit}"
                   for field, name in (("day_change", "직전 관측일 대비"), ("month_change", "최근 30일"))
                   if series.get(field) is not None]
        items.append(Evidence("", "macro", None, f"{label} (기준일 {series['date']})", ", ".join([text, *changes]),
                              "한국은행 ECOS", None, day_start(date.fromisoformat(series["date"])), now))
    return items, missing


async def resolve_stock(state, code, deadline) -> Stock | None:
    """The stock's mapping: collected with the account, from stock_master, or as the broker holds it."""
    if inputs := state.get("score_inputs", {}).get(code):
        return inputs.stock
    try:
        async with asyncio.timeout(min(MASTER_SECONDS, remaining(deadline) / 2)):
            if stock := (await fetch_stocks([code])).get(code):
                return stock
    except Exception as exc:
        logger.warning("Evidence stock lookup failed (%s)", type(exc).__name__)
    held = next((h for h in state["holdings"] if h["stock_code"] == code), None)
    if held is None:
        return None
    return Stock(code, held.get("corp_code"), held.get("isin_cd"), None, held["name"], held.get("asset_type"),
                 None, Decimal(0))


async def collect_stock(market, state, code, question, deadline, bodies=None) -> StockEvidence:
    """One stock's evidence, each source on its own. Returns by `deadline` with whatever arrived.

    `bodies` is the question's BodyReader, shared by all of its stocks.
    """
    bodies = bodies or BodyReader()
    now = market.broker.clock().astimezone(KST)
    stock = await resolve_stock(state, code, deadline)
    part = StockEvidence(code, stock.corp_name if stock else code)
    known = stock or Stock(code, None, None, None, code, None, None, Decimal(0))
    name, listed, checked = known.corp_name, [], asyncio.Event()
    chunks, ingest, articles = [], None, []
    start, end = now.date() - timedelta(days=DISCLOSURE_DAYS), now.date()

    async def prices():
        candles = await market.broker.get_candle_history(code, "D", recent=True)
        items, today = price_items(known, candles, now)
        part.items += items
        if not today:
            part.missing.append(f"{name} 당일 시세")

    async def flow():
        inputs = state.get("score_inputs", {}).get(code)
        data = inputs.flow if inputs else await market.broker.get_five_day_flow(
            code, as_of=now, asset_type=known.asset_type)
        part.items.append(flow_item(known, data, now))

    async def card():
        card = await price_card.first_update(market, code)
        # Price levels ignore fundamentals; a zero earnings or overhang score marks the buy level instead.
        # A stock the account does not hold has no scorecard; the card screen may have cached its scores.
        scorecard = state.get("quant_scorecards", {}).get(code)
        if scorecard is None and stock is not None:
            scorecard = (fundamentals.NOT_APPLICABLE if stock.asset_type != "STOCK"
                         else await fundamentals.cached(market.broker, code, now.date()))
        part.card = {**card, "band": with_fundamental_warning(card["band"], scorecard)}
        part.items += card_items(known, part.card, now)

    async def news():
        # Most of the time left, so one slow search still hands over the other's articles.
        articles.extend(await market.external.search_news(
            name, mask_accounts(question, account_numbers(market.broker)), limit=NEWS_LIMIT,
            timeout=remaining(deadline) * 2 / 3))
        # Also without articles: another stock may use this one's share.
        await bodies.read(market.external, [article.get("link") for article in articles[:NEWS_LIMIT]], deadline)

    async def new_filings():
        nonlocal ingest
        try:
            async with asyncio.timeout(min(LIST_SECONDS, remaining(deadline) / 2)):
                listed.extend(await market.etl.unindexed_filings(known.corp_code, start, end))
            if any(row["has_document"] for row in listed):
                ingest = market.etl.start_ingest(code, known.corp_code, start, end)
        finally:
            checked.set()

    async def filings():
        await checked.wait()
        if ingest is not None:
            # asyncio.wait never cancels the ingest; it keeps indexing for the next question.
            await asyncio.wait({ingest}, timeout=min(INGEST_WAIT, remaining(deadline) / 3))
        chunks.extend(await dart_rag.search(known.corp_code, question, limit=CHUNK_LIMIT, since=start, until=end))

    jobs = {"가격 카드": card}
    if stock is None:
        part.missing.append(f"{name} 종목 정보")
    else:
        jobs = {"당일 시세": prices, "수급": flow, **jobs, "뉴스": news}
        if stock.asset_type == "STOCK" and stock.corp_code:
            jobs |= {"새 공시 확인": new_filings, "공시 본문": filings}
    failed = [label for label in await run_jobs(jobs, deadline, code) if label != "뉴스"]
    # Late bodies cost neither the articles the search found nor the bodies already read.
    part.items += news_items(known, list(articles), now, bodies.body)
    if "뉴스" in jobs and not articles:
        failed.append("뉴스")
    part.missing += [f"{name} {label}" for label in failed]
    part.items += filing_items(known, list(chunks), list(listed), now)
    items, missing = score_items(name, code, state.get("quant_scorecards", {}).get(code), now)
    part.items += items
    part.missing += missing
    # A late source must not change what was already handed over.
    return StockEvidence(code, name, list(part.items), list(part.missing), part.card, list(chunks))


# Strong references to jobs abandoned at the deadline, until their cancellation finishes.
_abandoned: set[asyncio.Task] = set()


async def run_jobs(jobs, deadline, code) -> list[str]:
    """Run every job; return the labels that failed or did not finish by the deadline.

    Abandoned jobs are cancelled but not awaited, so one that is slow to stop cannot hold the answer.
    """
    tasks = {asyncio.create_task(measured("chat.evidence", job(), code=code, source=label.replace(" ", "_"))): label
             for label, job in jobs.items()}
    try:
        await asyncio.wait(tasks, timeout=remaining(deadline))
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
                _abandoned.add(task)
                task.add_done_callback(_settle)
    failed = []
    for task, label in tasks.items():
        if not task.done():
            logger.warning("Evidence source timed out (%s)", label)
            failed.append(label)
        elif task.cancelled() or task.exception() is not None:
            # Provider errors can carry credential-bearing URLs; log the type only.
            logger.warning("Evidence source failed (%s: %s)", label,
                           "cancelled" if task.cancelled() else type(task.exception()).__name__)
            failed.append(label)
    return failed


def _settle(task):
    _abandoned.discard(task)
    if not task.cancelled():
        task.exception()


def bundle(market, state, parts) -> EvidenceBundle:
    """Number the stocks' and the macro evidence in one namespace per kind, masked for the model."""
    now = market.broker.clock().astimezone(KST)
    numbers = account_numbers(market.broker)

    def masked(text):
        return mask_accounts(mask_receipts(text), numbers)

    macro, missing = macro_items(state.get("macro_context"), now)
    missing = [label for part in parts for label in part.missing] + missing
    if (state.get("simulation_result") or {}).get("message") == CASH_UNAVAILABLE:
        missing.append(CASH)
    items, counts, seen = [], {}, {}
    for item in [item for part in parts for item in part.items] + macro:
        item = replace(item, title=masked(" ".join(item.title.split())), text=masked(item.text))
        key = (item.kind, item.link) if item.link else None
        if key in seen:
            # Two stocks share a filing (common and preferred) or an article: one number, all of its text.
            first = items[seen[key]]
            if item.partial == first.partial and item.kind == "filing":
                lines = dict.fromkeys((first.text + "\n" + item.text).split("\n"))
                items[seen[key]] = replace(first, text="\n".join(lines))
            elif first.partial and not item.partial:
                items[seen[key]] = replace(item, id=first.id, stock_code=first.stock_code)
            continue
        prefix = PREFIX.get(item.kind, "P")
        counts[prefix] = counts.get(prefix, 0) + 1
        if key:
            seen[key] = len(items)
        items.append(replace(item, id=f"{prefix}-{counts[prefix]}"))
    names = [part.name for part in parts] + [holding["name"] for holding in state.get("holdings", [])]
    return EvidenceBundle(tuple(items), tuple(dict.fromkeys(missing)), previous_close(now), tuple(dict.fromkeys(names)))


async def collect_evidence(market, state, codes: list[str], question: str) -> EvidenceBundle:
    """Every stock's evidence within the chat's collection deadline. The graph runs its two halves itself:
    stock_worker calls collect_stock() and synthesizer_node calls bundle()."""
    deadline = state.get("collect_deadline") or loop_time() + COLLECT_SECONDS
    bodies = BodyReader(max(len(codes), 1))
    parts = await asyncio.gather(*(collect_stock(market, state, code, question, deadline, bodies) for code in codes))
    return bundle(market, state, parts)
