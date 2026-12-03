"""Refixing (전환가액·행사가액·교환가액 조정) collection from OpenDART. Every DART response is a fixture."""

import asyncio
from datetime import date
from decimal import Decimal as D
from io import BytesIO
import sys
from unittest.mock import AsyncMock
from zipfile import ZipFile

import httpx
import pytest

from backend import dart_etl as etl, dart_rag as rag


CORP = "00126380"
ISSUE = "20260115000001"


def run(coro):
    if sys.platform == "win32":  # libpq async connections require a selector loop.
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            return runner.run(coro)
    return asyncio.run(coro)


def cb(**changes):
    return {"corp_code": CORP, "bd_tm": "5", "bddd": "2026년 01월 15일", "cvisstk_cnt": "1,000",
            "cv_prc": "10,000", "cvrqpd_bgd": "20270115", "cvrqpd_edd": "20290115",
            "act_mktprcfl_cvprc_lwtrsprc": "7,000", "act_mktprcfl_cvprc_lwtrsprc_bs": "발행 당시 전환가액의 70%",
            "rcept_no": ISSUE, **changes}


# The body of a KOSDAQ "전환가액의조정" filing: adjustment table, share-count table, adjustment date.
ADJUSTMENT = """
<P>1. 조정에 관한 사항</P>
<TABLE><TR><TH>회차</TH><TH>조정전 전환가액 (원)</TH><TH>조정후 전환가액 (원)</TH></TR>
<TR><TD>5</TD><TD>10,000</TD><TD>8,000</TD></TR></TABLE>
<P>2. 전환가능주식수 변동</P>
<TABLE><TR><TH>회차</TH><TH>미전환사채의 권면(전자등록)총액</TH><TH>통화단위</TH>
<TH>조정전 전환가능주식수 (주)</TH><TH>조정후 전환가능주식수 (주)</TH></TR>
<TR><TD>5</TD><TD>10,000,000,000</TD><TD>KRW</TD><TD>1,000</TD><TD>1,250</TD></TR></TABLE>
<TABLE><TR><TD>3. 조정사유</TD><TD>시가하락에 따른 전환가액 조정</TD></TR>
<TR><TD>4. 전환가액 조정일</TD><TD>2026년 11월 20일</TD></TR></TABLE>
"""


def chunks(markup):
    return etl.chunk_document(markup)


def archive(markup):
    data = BytesIO()
    with ZipFile(data, "w") as package:
        package.writestr("원문.xml", markup)
    return data.getvalue()


# --- refixing floor from the issue decision --------------------------------------------------

@pytest.mark.parametrize("kind,shares,price,period", [
    ("CB", "cvisstk_cnt", "cv_prc", "cvrqpd"), ("BW", "nstk_isstk_cnt", "ex_prc", "expd"),
])
def test_refixing_floor_is_read_from_cb_and_bw_decisions(kind, shares, price, period):
    row = {"corp_code": CORP, "bd_tm": "5", "bddd": "2026-01-15", shares: "1,000", price: "10,000",
           period + "_bgd": "-", period + "_edd": "-", "act_mktprcfl_cvprc_lwtrsprc": "7,000.50",
           "rcept_no": ISSUE}
    event = etl.parse_event(CORP, kind, row)
    assert event[5:7] == (D("10000"), D("7000.50"))


@pytest.mark.parametrize("floor", ["-", "", None, "해당없음"])
def test_missing_refixing_clause_leaves_the_floor_null(floor):
    row = cb(act_mktprcfl_cvprc_lwtrsprc=floor)
    if floor is None:
        del row["act_mktprcfl_cvprc_lwtrsprc"]  # decisions filed before 2020-07-06 lack the key
    assert etl.parse_event(CORP, "CB", row)[6] is None


def test_exchangeable_bonds_have_no_refixing_floor_field():
    row = {"corp_code": CORP, "bd_tm": "2", "bddd": "2026-01-15", "extg_stkcnt": "500", "ex_prc": "9,000",
           "exrqpd_bgd": "-", "exrqpd_edd": "-", "act_mktprcfl_cvprc_lwtrsprc": "1", "rcept_no": ISSUE}
    assert etl.parse_event(CORP, "EB", row)[6] is None


def test_invalid_refixing_floor_is_rejected():
    with pytest.raises(ValueError):
        etl.parse_event(CORP, "CB", cb(act_mktprcfl_cvprc_lwtrsprc="1.234"))


# --- adjustment filings ----------------------------------------------------------------------

@pytest.mark.parametrize("name,kind", [
    ("전환가액의조정", "CB"), ("[기재정정]전환가액의조정", "CB"), ("전환가액의 조정", "CB"),
    ("신주인수권행사가액의조정", "BW"), ("교환가액의조정", "EB"),
    ("전환사채권발행결정", None), ("주요사항보고서(전환사채권발행결정)", None),
])
def test_adjustment_filings_are_recognised_by_report_name(name, kind):
    assert etl.adjustment_kind(name) == kind


def test_adjustment_price_shares_and_date_are_parsed():
    parsed = etl.parse_adjustment(chunks(ADJUSTMENT))
    assert parsed.adjusted_on == date(2026, 11, 20)
    assert parsed.issues == {"5": (D("8000"), 1250)}


def test_adjustment_without_share_table_keeps_shares_unknown():
    markup = ADJUSTMENT.split("<P>2.")[0]
    assert etl.parse_adjustment(chunks(markup)).issues == {"5": (D("8000"), None)}


def test_unreadable_adjusted_price_is_kept_as_unknown():
    markup = ADJUSTMENT.replace("<TD>8,000</TD>", "<TD>-</TD>")
    assert etl.parse_adjustment(chunks(markup)).issues["5"] == (None, 1250)


@pytest.mark.parametrize("markup", ["<P>전환가액이 조정되었습니다.</P>",
                                    "<TABLE><TR><TD>회차</TD><TD>비고</TD></TR><TR><TD>5</TD><TD>-</TD></TR></TABLE>"])
def test_adjustment_without_a_price_table_fails_to_parse(markup):
    with pytest.raises(ValueError):
        etl.parse_adjustment(chunks(markup))


def event(id, issue="5", board=date(2026, 1, 15), kind="CB", receipt=None):
    return {"id": id, "event_type": kind, "bond_type_issue_no": issue, "board_resolution_date": board,
            "adjusted_rcept_no": receipt}


FILED = date(2026, 11, 20)
NEW = "20261120000001"
CONFIRMED = {"adjusted_price": D("8000"), "adjusted_shares": 1250, "adjusted_date": FILED,
             "adjusted_rcept_no": NEW, "adjustment_uncertain": False}
UNCERTAIN = {"adjusted_rcept_no": NEW, "adjustment_uncertain": True}


def test_adjustment_is_matched_to_its_issue_number():
    parsed = etl.parse_adjustment(chunks(ADJUSTMENT))
    events = [event(1, "제5회"), event(2, "6"), event(3, "5", kind="BW")]
    assert etl.plan_adjustment("CB", NEW, FILED, parsed, events) == {1: CONFIRMED}


def test_older_adjustment_filing_is_ignored():
    parsed = etl.parse_adjustment(chunks(ADJUSTMENT))
    newer = event(1, receipt="20261201000001")
    assert etl.plan_adjustment("CB", NEW, FILED, parsed, [newer]) == {}
    older = event(1, receipt="20260801000001")
    assert etl.plan_adjustment("CB", NEW, FILED, parsed, [older]) == {1: CONFIRMED}


def test_adjustment_filed_before_the_issue_does_not_apply():
    parsed = etl.parse_adjustment(chunks(ADJUSTMENT))
    assert etl.plan_adjustment("CB", NEW, FILED, parsed, [event(1, board=date(2026, 12, 1))]) == {}


def test_parse_failure_marks_every_issue_of_that_kind_uncertain():
    events = [event(1, "5"), event(2, "6"), event(3, "5", kind="BW")]
    assert etl.plan_adjustment("CB", NEW, FILED, None, events) == {1: UNCERTAIN, 2: UNCERTAIN}


def test_unmatched_issue_marks_only_issues_without_a_number_uncertain():
    parsed = etl.parse_adjustment(chunks(ADJUSTMENT.replace("<TD>5</TD>", "<TD>9</TD>")))
    events = [event(1, "5"), event(2, None)]
    assert etl.plan_adjustment("CB", NEW, FILED, parsed, events) == {2: UNCERTAIN}


def test_ambiguous_or_priceless_match_is_uncertain():
    parsed = etl.parse_adjustment(chunks(ADJUSTMENT))
    twins = [event(1, "5"), event(2, "5", board=date(2026, 2, 1))]
    assert etl.plan_adjustment("CB", NEW, FILED, parsed, twins) == {1: UNCERTAIN, 2: UNCERTAIN}
    priceless = etl.parse_adjustment(chunks(ADJUSTMENT.replace("<TD>8,000</TD>", "<TD>-</TD>")))
    assert etl.plan_adjustment("CB", NEW, FILED, priceless, [event(1)]) == {1: UNCERTAIN}


def test_adjustment_date_falls_back_to_the_filing_date():
    markup = ADJUSTMENT.split("<TABLE><TR><TD>3.")[0]
    parsed = etl.parse_adjustment(chunks(markup))
    assert parsed.adjusted_on is None
    assert etl.plan_adjustment("CB", NEW, date(2026, 11, 21), parsed, [event(1)])[1]["adjusted_date"] == \
        date(2026, 11, 21)


# --- end to end against PostgreSQL ------------------------------------------------------------

def test_ingest_applies_the_latest_adjustment_without_touching_the_original_price(db, monkeypatch):
    filings = [("20261120000001", "전환가액의조정", ADJUSTMENT),
               ("20260820000001", "전환가액의조정", ADJUSTMENT.replace("8,000", "9,000")),
               ("20261121000001", "신주인수권행사가액의조정", "<P>본문 없음</P>")]
    documents = {receipt: archive(markup) for receipt, _, markup in filings}

    def handle(request):
        endpoint = request.url.path.split("/")[-1]
        if endpoint == "document.xml":
            return httpx.Response(200, content=documents[request.url.params["rcept_no"]])
        if endpoint == "list.json":
            return httpx.Response(200, json={"status": "000", "total_page": 1, "list": [
                {"corp_code": CORP, "rcept_no": r, "report_nm": n, "rcept_dt": r[:8]} for r, n, _ in filings]})
        if endpoint == "cvbdIsDecsn.json":
            return httpx.Response(200, json={"status": "000", "list": [cb()]})
        if endpoint == "bdwtIsDecsn.json":
            return httpx.Response(200, json={"status": "000", "list": [{
                "corp_code": CORP, "bd_tm": "3", "bddd": "2026-01-15", "nstk_isstk_cnt": "400",
                "ex_prc": "5,000", "expd_bgd": "-", "expd_edd": "-", "rcept_no": ISSUE}]})
        return httpx.Response(200, json={"status": "013"})

    monkeypatch.setattr(rag, "keywords", AsyncMock(return_value=["조정"]))
    monkeypatch.setattr(rag, "embed", AsyncMock(side_effect=lambda batch: [[1] + [0] * 1023] * len(batch)))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            await etl.DartETL(None, http, "test")._ingest(CORP, date(2026, 1, 1), date(2026, 11, 30))

    run(scenario())
    rows = db.execute("SELECT event_type, conversion_price, refixing_floor_price, adjusted_price, "
                      "adjusted_shares, adjusted_date, adjusted_rcept_no, adjustment_uncertain "
                      "FROM overhang_events ORDER BY event_type").fetchall()
    assert rows == [
        ("BW", D("5000.00"), None, None, None, None, "20261121000001", True),
        ("CB", D("10000.00"), D("7000.00"), D("8000.00"), 1250, date(2026, 11, 20), "20261120000001", False),
    ]
    # Re-ingesting the issue decision keeps the adjustment.
    run(scenario())
    assert db.execute("SELECT adjusted_price FROM overhang_events WHERE event_type = 'CB'").fetchone() == \
        (D("8000.00"),)


def test_outstanding_events_carry_the_refixing_columns(db):
    from backend.finance_calc import effective_conversion
    from backend.portfolio_market import outstanding_events

    db.execute(etl.UPSERT_EVENT, etl.parse_event(CORP, "CB", cb()))
    db.execute("UPDATE overhang_events SET adjusted_price = 8000, adjusted_shares = 1250, "
               "adjusted_date = '2026-11-20', adjusted_rcept_no = '20261120000001'")
    row, = run(outstanding_events(CORP, date(2026, 12, 1)))
    assert {k: row[k] for k in ("refixing_floor_price", "adjusted_price", "adjusted_shares",
                                "adjustment_uncertain")} == {
        "refixing_floor_price": D("7000.00"), "adjusted_price": D("8000.00"), "adjusted_shares": 1250,
        "adjustment_uncertain": False}
    assert effective_conversion(row) == (D(1250), D("8000.00"), "adjusted")
