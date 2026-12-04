"""Everything chat collected for one answer: dated, numbered [P-n]·[NEWS-n]·[DOC-n] evidence and what is missing."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
import logging
import re
from typing import Literal
from urllib.parse import urlsplit

from backend import dart_rag, fundamentals, price_card
from backend.citations import mask_receipts
from backend.finance_calc import OVERHANG_BASIS_NOTES
from backend.market_time import CONFIRMATION_TIME, KST, krx_calendar, previous_close, session_close
from backend.news_body import BodyReader
from backend.price_bands import pct, with_fundamental_warning
from backend.report import card_basis, verdict_phrase, won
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
# Dated closes the price items carry, so the question's premise can be checked against the real move.
EARLIER_CLOSES = 2
PREMISE_MISMATCH = "질문의 전제와 실제 시세가 다름"
PRICE_LIMIT = Decimal("0.30")  # KRX daily price limit
SHARP_MOVE = Decimal(5)  # a day's move of at least this many percent is 급등·급락
# (label, direction, strength, pattern). Forms that ask about the future ("급등할까", "상한가 갈까") are no premise.
MOVES = (
    ("상한가", 1, "limit", r"상한가(?!\s*(?:갈|가[면려나기는]|칠|치[면나기]|가능|찍을|찍으면|도달할))"),
    ("하한가", -1, "limit", r"하한가(?!\s*(?:갈|가[면려나기는]|칠|치[면나기]|가능|찍을|찍으면|도달할))"),
    ("급등", 1, "sharp", r"(?:급등|폭등|급상승)(?!할|하[면지기려]|해도|해야)"),
    ("급락", -1, "sharp", r"(?:급락|폭락|급하락)(?!할|하[면지기려]|해도|해야)"),
    ("상승", 1, "plain", r"올랐|오른(?!다면|쪽)|오르(?:고|는)|올라(?:가고|가는|갔|서|(?![가-힣]))|"
                         r"상승(?:했|한|하고|하는|세|중)|뛰었|뛰고|뛰는"),
    ("하락", -1, "plain", r"떨어(?:졌|진|지고|지는|져(?![야도]))|내렸|내린(?!다면)|내리(?:고|는)|"
                          r"하락(?:했|한|하고|하는|세|중)|빠졌|빠진|빠지(?:고|는)|빠져(?![야도])"),
)
STRENGTH = {"plain": 0, "sharp": 1, "limit": 2}
# "환율 오르는데" or "원가가 올랐어" moves something else.
OTHER_SUBJECT = re.compile(r"(?:환율|금리|유가|달러|원가|물가|지수|코스피|코스닥|나스닥|채권|매출|이익|실적)[이가은는도]?\s*"
                           r"(?:많이\s*|크게\s*|계속\s*|좀\s*)?$")
YESTERDAY = re.compile(r"어제|전일|전날|지난\s*거래일")
# A move over several days is not one session's move.
SPAN = re.compile(r"요즘|최근|며칠|이번\s*주|지난\s*주|한\s*달|올해|연일")
DATED_CLOSE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:\s+[0-9]{1,2}:[0-9]{2})?(?:\s+기준\s+당일)?\s+"
                         r"(?:[^.\n]*?(종가|현재가)\s+)?([0-9][0-9,]*)원")
PREVIOUS_CLOSE = re.compile(r"전일 종가 ([0-9][0-9,]*)원")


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
                         f"{name} {last.time.isoformat()} {_ohlc(last, '종가')}{_earlier(older[:-1])}", "국내 시세", None,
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
    text += _earlier([c for c in bars if c.time < today])
    return [Evidence("", "price", code, f"{name} 당일 시세", text, "국내 시세", None, at, now)], True


def _earlier(bars):
    """The latest earlier closes, dated, newest first."""
    bars = bars[-EARLIER_CLOSES:][::-1]
    return ". 이전 종가: " + ", ".join(f"{bar.time.isoformat()} {won(bar.close)}" for bar in bars) if bars else ""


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
    basis = card_basis(band)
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
    checked = EvidenceBundle(tuple(items), tuple(dict.fromkeys(missing)), previous_close(now), tuple(dict.fromkeys(names)))
    return with_premise(checked, masked(state.get("user_query", "")))


def _decimal(text):
    return Decimal(text.replace(",", ""))


def _session_before(day):
    calendar = krx_calendar()
    try:
        return calendar.previous_session(calendar.date_to_session(day, direction="previous")).date()
    except Exception:  # outside the calendar's range
        return None


def daily_moves(items) -> dict[str, dict[date, tuple[Decimal, Decimal, str]]]:
    """Per stock and session: (previous close, close or current price, its label), read from the price items.

    The texts are the ones price_items() writes; sessions are paired on the KRX calendar, never by list order.
    """
    closes: dict[str, dict[date, tuple[Decimal, str]]] = {}
    previous: dict[str, dict[date, Decimal]] = {}
    for item in items:
        if item.kind != "price" or not item.stock_code:
            continue
        found = closes.setdefault(item.stock_code, {})
        first = None
        for match in DATED_CLOSE.finditer(item.text):
            day = date.fromisoformat(match[1])
            first = first or day
            found.setdefault(day, (_decimal(match[3]), match[2] or "종가"))
        if first and (match := PREVIOUS_CLOSE.search(item.text)) and (before := _session_before(first)):
            previous.setdefault(item.stock_code, {})[before] = _decimal(match[1])
    moves = {}
    for code, found in closes.items():
        known = {day: close for day, (close, _) in found.items()} | previous.get(code, {})
        for day, (close, label) in found.items():
            before = _session_before(day)
            if before in known and known[before] > 0:
                moves.setdefault(code, {})[day] = (known[before], close, label)
    return moves


def _tick(price):
    """KRX stock tick size at this price."""
    for bound, tick in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if price < bound:
            return Decimal(tick)
    return Decimal(1000)


def limit_price(previous, direction):
    """The day's upper (direction 1) or lower (-1) price limit, on the tick grid inside the ±30% band."""
    raw = previous * (1 + direction * PRICE_LIMIT)
    tick = _tick(raw)
    steps = raw / tick
    steps = steps.to_integral_value(rounding="ROUND_FLOOR" if direction > 0 else "ROUND_CEILING")
    return steps * tick


def asked_move(question):
    """(label, direction, strength) of the one-session move the question takes for granted, or None."""
    found = []
    for label, direction, strength, pattern in MOVES:
        for match in re.finditer(pattern, question):
            if not OTHER_SUBJECT.search(question[max(0, match.start() - 12):match.start()]):
                found.append((label if strength == "plain" else match[0], direction, strength))
    if not found or len({direction for _, direction, _ in found}) > 1:
        return None  # nothing taken for granted, or both ways: no single premise to check
    if SPAN.search(question) and not re.search(r"오늘|어제|지금|당일|금일", question):
        return None
    return max(found, key=lambda move: STRENGTH[move[2]])


def premise_items(question, bundle: EvidenceBundle) -> list[Evidence]:
    """Unnumbered evidence that the question's premise (급등, 하한가, 올랐다 …) does not match the real move.

    Local Decimal arithmetic over the bundle's own price items; no model is asked. Nothing when they agree.
    """
    move = asked_move(question)
    if move is None or not bundle.items:
        return []
    label, direction, strength = move
    compact = re.sub(r"\s", "", question)
    names = sorted(bundle.names, key=len, reverse=True)
    moves, prices = daily_moves(bundle.items), {}
    for item in bundle.items:
        if item.kind == "price" and item.stock_code in moves and item.stock_code not in prices:
            name = next((n for n in names if item.text.startswith(n) or item.title.startswith(n)), None)
            if name:
                prices[item.stock_code] = (name, item)
    asked = {code: value for code, value in prices.items() if re.sub(r"\s", "", value[0]) in compact}
    if not asked and len(prices) == 1:
        asked = prices
    now = max(item.collected_at for item in bundle.items).date()
    yesterday = bool(YESTERDAY.search(question))
    items = []
    for code, (name, source) in asked.items():
        days = [day for day in moves[code] if (day < now if yesterday else day <= now)]
        if not days:
            continue
        day = max(days)
        previous, close, close_label = moves[code][day]
        change = pct(close, previous)
        limit = limit_price(previous, direction)
        if strength == "limit":
            holds = close >= limit if direction > 0 else close <= limit
            rule = f"가격제한폭 ±30% 기준 {label} 가격은 {won(limit)}"
        elif strength == "sharp":
            holds = change * direction >= SHARP_MOVE
            rule = f"급등·급락은 전일 종가 대비 ±{SHARP_MOVE}% 이상으로 판정"
        else:
            holds = change * direction > 0
            rule = None
        if holds:
            continue
        actual = "상승" if change > 0 else "하락" if change < 0 else "보합"
        text = (f"{PREMISE_MISMATCH}: 질문은 {label}, 실제 {name} {day.isoformat()} {close_label}는 {won(close)}이며 "
                f"전일 종가 {won(previous)} 대비 {change:+f}% {actual}")
        items.append(Evidence("", "price", code, f"{name} 질문 전제 확인 ({day.isoformat()})",
                              text + (f". {rule}" if rule else ""), "FinGuard 로컬 계산", None,
                              source.published_at, source.collected_at))
    return items


def with_premise(bundle: EvidenceBundle, question) -> EvidenceBundle:
    """The bundle with its premise checks appended as the next P- numbers."""
    extra = premise_items(question, bundle)
    if not extra:
        return bundle
    last = max((int(item.id[2:]) for item in bundle.items if item.id.startswith("P-")), default=0)
    numbered = [replace(item, id=f"P-{last + n}") for n, item in enumerate(extra, 1)]
    return replace(bundle, items=bundle.items + tuple(numbered))
