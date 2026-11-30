import httpx
import pytest

from scripts import build_retrieval_eval as build


def receipts():
    filing = {"corp_code": "00000001", "corp_name": "가", "stock_code": "000001", "corp_cls": "K",
              "report_nm": "주요사항보고서", "rcept_no": "20261101000001", "flr_nm": "가",
              "rcept_dt": "20261101", "rm": ""}
    return {"period": ["2026-08-01", "2026-11-27"], "issuers": {"00000001": {"filings": [
        {**filing, "role": "target", "eval_type": "CB", "ingestable": True},
        {**filing, "rcept_no": "20261101000002", "role": "distractor", "eval_type": None,
         "ingestable": False, "skip_reason": "zip 아님"},
    ]}}}


def test_offline_list_replays_only_ingestable_filings_without_eval_fields():
    client = httpx.Client(transport=build.offline_transport(receipts()))
    payload = client.get(build.DART_API + "list.json", params={"corp_code": "00000001"}).json()
    assert payload["status"] == "000"
    assert [row["rcept_no"] for row in payload["list"]] == ["20261101000001"]
    assert set(payload["list"][0]) == {"corp_code", "corp_name", "stock_code", "corp_cls", "report_nm",
                                       "rcept_no", "flr_nm", "rcept_dt", "rm"}


def test_offline_bond_endpoints_report_no_data():
    client = httpx.Client(transport=build.offline_transport(receipts()))
    assert client.get(build.DART_API + "cvbdIsDecsn.json").json()["status"] == "013"


def test_eval_database_must_differ_from_operating_database(monkeypatch):
    monkeypatch.setattr(build, "dotenv", lambda: {"POSTGRES_DB": "finguard"})
    monkeypatch.delenv("PGDATABASE", raising=False)
    with pytest.raises(SystemExit):
        build.pg_env("finguard")
    assert build.pg_env("finguard_eval")["PGDATABASE"] == "finguard_eval"
