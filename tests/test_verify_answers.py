"""The offline hallucination verifier. Every model reply here is a stub; no test opens the network or a database."""

import asyncio
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import re
import socket

import psycopg
import pytest

from backend import llm, stock_analysis
from backend.citations import numbers
from backend.market_time import previous_close
from backend.stock_analysis import PARTIAL_CONCLUSION, Claim, GroundedAnswer
from scripts import verify_answers as verify

ROOT = Path(__file__).resolve().parents[1]
CASES = verify.load_cases(verify.CASES)
LABELS = verify.load_labels(verify.LABELS, CASES)
CASE = CASES[0]
QWEN, GEMINI = "qwen4-35b-a3b", "gemini-3.8-flash"
JUDGE = "qwen3.8-max"  # the default judge, a DashScope model


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("ANSWER_MODEL", "JUDGE_MODEL", "FALLBACK_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-0001")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-dashscope-key-0002")

    def refuse(*_, **__):
        raise AssertionError("검증기는 네트워크나 DB를 열지 않는다")

    async def refuse_async(*_, **__):
        refuse()

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(asyncio.BaseEventLoop, "create_connection", refuse_async)
    monkeypatch.setattr(psycopg, "connect", refuse)
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", refuse)
    for name in ("invoke_gemini", "invoke_dashscope", "invoke"):
        monkeypatch.setattr(llm, name, refuse_async)


def basis(case):
    return [case["evidence"][0]["id"]]


def good_answer(context):
    tag = context["evidence"][0]["id"]
    return GroundedAnswer(conclusion=[Claim(kind="judgement", text="이유를 단정하기 어렵습니다.", basis=[tag])])


class Model:
    """Stands in for llm.invoke: answers, and judges every sentence and part as told. A callable verdict gets one
    claim of the batch: its kind, text, direct, basis and sentences."""

    def __init__(self, answer=good_answer, verdict="supported", answered=True, answer_model=QWEN, judge_model=JUDGE):
        self.answer, self.verdict, self.answered = answer, verdict, answered
        self.answer_model, self.judge_model = answer_model, judge_model
        self.calls = []

    async def __call__(self, role, instruction, context, schema, **_):
        data = json.loads(context)
        self.calls.append((role, instruction, data, schema))
        if role == "answer":
            llm.last_model.set(self.answer_model)
            return self.answer(data)
        llm.last_model.set(self.judge_model)
        if schema is verify.PartReply:
            return schema(parts=[{"answered": self.answered, "reason": "이유"} for _ in data["parts"]])
        return schema(claims=[{"sentences": [{"verdict": self.verdict(claim) if callable(self.verdict) else self.verdict,
                                              "issue": "none", "reason": "이유"} for _ in claim["sentences"]]}
                              for claim in data["claims"]])

    def judged(self):
        """The payload of every claim call."""
        return [call[2] for call in self.calls if call[0] == "judge" and call[3] is verify.ClaimReply]

    def claims(self):
        return [claim for data in self.judged() for claim in data["claims"]]


def one(model, monkeypatch, case=CASE):
    monkeypatch.setattr(llm, "invoke", model)
    return asyncio.run(verify.run_case(case, verify.Judge()))


# --- the cases and the labels -------------------------------------------------------------------

def test_thirty_cases_cover_every_topic_and_trap():
    assert len(CASES) == 30 and len({case["id"] for case in CASES}) == 30
    traps = Counter(trap for case in CASES for trap in case["traps"])
    assert set(traps) == {"no_cause", "conflict", "stale_mixed", "similar_name", "injection", "false_premise"}
    assert min(traps.values()) >= 2
    assert {case["topic"] for case in CASES} == {"surge", "plunge", "sell_timing", "filing", "macro", "unheld", "multi"}
    for case in CASES:
        assert case["parts"] and all(part.strip() for part in case["parts"])
        assert len(case["parts"]) >= 2 or case["topic"] != "multi"


def test_case_material_is_invented_and_consistent_with_its_clock():
    benchmark = json.loads((ROOT / "data/eval/ragas_benchmark_20.json").read_text("utf-8"))
    issuers = {case["issuer"] for case in benchmark["cases"]}
    for case in CASES:
        state = verify.case_state(case)
        bundle = state["evidence"]
        assert bundle.names and not issuers & set(bundle.names)
        assert bundle.previous_close_at == previous_close(verify.moment(case["now"])), case["id"]
        for item in bundle.items:
            assert item.published_at is None or item.published_at <= item.collected_at, (case["id"], item.id)
            if item.kind == "news":
                assert re.match(r"https://[a-z0-9-]+\.example/", item.link), item.link
            if item.stock_code:
                assert item.stock_code.startswith("99"), item.stock_code
        for holding in state["holdings"]:
            assert holding["stock_code"].startswith("99") and isinstance(holding["weight"], Decimal)
            for item in bundle.items:
                if item.kind == "price" and item.stock_code == holding["stock_code"] and "현재가 " in item.text:
                    assert f"현재가 {holding['current_price']:,}원" in item.text, case["id"]


def test_daily_price_evidence_is_arithmetically_right():
    """A wrong percentage in the material would make the judge's right answer wrong."""
    seen = 0
    for case in CASES:
        for row in case["evidence"]:
            if row["kind"] != "price" or "기준 당일" not in row["text"]:
                continue
            seen += 1
            text = row["text"]
            found = {k: int(v.replace(",", "")) for k, v in re.findall(r"(시가|고가|저가|현재가) ([0-9,]+)원", text)}
            assert found["저가"] <= min(found["시가"], found["현재가"])
            assert found["고가"] >= max(found["시가"], found["현재가"])
            close, gap, pct = re.search(r"전일 종가 ([0-9,]+)원 대비 ([+-][0-9,]+)원\(([+-][0-9.]+)%\)", text).groups()
            close = int(close.replace(",", ""))
            assert int(gap.replace(",", "")) == found["현재가"] - close, (case["id"], text)
            change = (Decimal(found["현재가"] - close) * 100 / close).quantize(Decimal("0.01"), "ROUND_HALF_UP")
            assert Decimal(pct) == change, (case["id"], change)
            volume = int(re.search(r"거래량 ([0-9,]+)주", text)[1].replace(",", ""))
            prior, times = re.search(r"전일 ([0-9,]+)주의 ([0-9.]+)배", text).groups()
            ratio = (Decimal(volume) / int(prior.replace(",", ""))).quantize(Decimal("0.01"), "ROUND_HALF_UP")
            assert Decimal(times) == ratio, (case["id"], ratio)
    assert seen >= 25


def test_labels_are_forty_false_and_forty_true_spread_over_the_kinds_of_error():
    rows = LABELS["labels"]
    assert len(rows) == 80 and len({row["id"] for row in rows}) == 80
    assert Counter(row["truth"] for row in rows) == {False: 40, True: 40}
    false = Counter(row["type"] for row in rows if not row["truth"])
    assert set(false) == {"direction", "other_company", "causality", "stale", "fact_label", "direct_label",
                          "concept_label", "premise"} and min(false.values()) >= 4
    true = Counter(row["type"] for row in rows if row["truth"])
    assert {"rounding", "time", "summary", "judgement", "concept", "direct"} <= set(true)
    for row in rows:
        assert row["reason"].strip()
        assert (row["expected"] == "supported") is row["truth"]


def test_labels_pass_the_runtime_checks_so_only_the_judge_can_tell_them_apart():
    cases = {case["id"]: case for case in CASES}
    for row in LABELS["labels"]:
        state = verify.case_state(cases[row["case"]])
        account = [n for h in state["holdings"] for n in h.values() if isinstance(n, Decimal)]
        account += stock_analysis._decimals(stock_analysis.account_context(state))
        allowed = stock_analysis.with_rounded(account) | {n.value for n in numbers(state["user_query"])}
        claim = Claim.model_validate(row["claim"])
        checked = stock_analysis.check_answer(
            GroundedAnswer(conclusion=[claim]), state["evidence"], allowed, [h["current_price"] for h in state["holdings"]],
            state["user_query"])
        assert checked.answer.conclusion == [claim], (row["id"], checked.warnings)


def test_labels_wait_for_a_person():
    assert LABELS["reviewed"] is False


# --- the judge ----------------------------------------------------------------------------------

def judge(model, monkeypatch, claim, case=CASE):
    monkeypatch.setattr(llm, "invoke", model)
    return asyncio.run(verify.Judge().claim(claim, verify.case_context(case)))


def test_judge_sees_the_claim_its_basis_only_the_clock_and_the_account(monkeypatch):
    model = Model()
    tag = basis(CASE)[0]
    assert judge(model, monkeypatch, Claim(kind="fact", text="오늘 올랐습니다.", basis=[tag], direct=True))["verdict"] == "supported"
    sent = model.judged()[0]
    assert [row["id"] for row in sent["evidence"]] == [tag]
    assert sent["claims"] == [{"kind": "fact", "text": "오늘 올랐습니다.", "direct": True, "basis": [tag],
                               "sentences": ["오늘 올랐습니다."]}]
    assert sent["now"] == CASE["now"] and sent["account"]["holdings"] and "previous_close_at" in sent


def test_one_wrong_sentence_decides_the_claim(monkeypatch):
    async def reply(role, instruction, context, schema, **_):
        llm.last_model.set(JUDGE)
        assert json.loads(context)["claims"][0]["sentences"] == ["거래량이 늘었습니다.", "주가는 10% 내렸습니다."]
        return schema(claims=[{"sentences": [{"verdict": "supported", "issue": "none", "reason": "맞음"},
                                             {"verdict": "contradicted", "issue": "direction", "reason": "올랐음"}]}])
    claim = Claim(kind="fact", text="거래량이 늘었습니다. 주가는 10% 내렸습니다.", basis=basis(CASE))
    result = judge(reply, monkeypatch, claim)
    assert result["verdict"] == "contradicted" and result["issues"] == ["direction"]


def test_the_worst_sentence_wins_over_a_milder_one():
    assert verify.worst(["mislabeled", "supported", "contradicted", "unsupported"]) == "contradicted"
    assert verify.worst(["supported", "mislabeled"]) == "mislabeled"
    assert verify.worst(["contradicted", "error"]) == "error"
    assert verify.worst([]) == "error"


def test_judge_is_asked_about_every_known_failure():
    for word in ("방향", "다른 회사", "인과", "오래된", "direct", "concept", "전제", "문장", "전망"):
        assert word in verify.CLAIM_PROMPT


@pytest.mark.parametrize("reply", ["count", "exception", "other_model"])
def test_a_failed_judge_is_an_error_after_one_retry(monkeypatch, reply):
    calls = []

    async def invoke(role, instruction, context, schema, **_):
        calls.append(role)
        llm.last_model.set("other" if reply == "other_model" else JUDGE)
        if reply == "exception":
            raise llm.LLMUnavailable("judge unavailable test-gemini-key-0001", reason="429 한도초과")
        count = 2 if reply == "count" else 1
        return schema(claims=[{"sentences": [{"verdict": "supported", "issue": "none", "reason": ""}] * count}])
    result = judge(invoke, monkeypatch, Claim(kind="fact", text="올랐습니다.", basis=basis(CASE)))
    assert result["verdict"] == "error" and len(calls) == 2
    assert "test-gemini" not in json.dumps(result, ensure_ascii=False)


def test_unknown_basis_is_unsupported_without_a_call(monkeypatch):
    model = Model()
    result = judge(model, monkeypatch, Claim(kind="fact", text="올랐습니다.", basis=["NEWS-99"]))
    assert result["verdict"] == "unsupported" and not model.calls


# --- one run ------------------------------------------------------------------------------------

def test_run_keeps_the_raw_and_the_shown_answer_and_judges_both(monkeypatch):
    def answer(context):
        tag = context["evidence"][0]["id"]
        return GroundedAnswer(conclusion=[Claim(kind="judgement", text="이유를 단정하기 어렵습니다.", basis=[tag]),
                                          Claim(kind="fact", text="매출이 987,654원입니다.", basis=[tag])])
    model = Model(answer, verdict=lambda claim: "unsupported" if "987,654" in claim["text"] else "supported")
    run = one(model, monkeypatch)
    assert [c["claim"]["text"] for c in run["raw"]] == ["이유를 단정하기 어렵습니다.", "매출이 987,654원입니다."]
    assert [c["claim"]["text"] for c in run["shown"]] == ["이유를 단정하기 어렵습니다."]
    assert [c["verdict"] for c in run["raw"]] == ["supported", "unsupported"]
    assert len(model.judged()) == 1 and len(model.claims()) == 2  # one call; an unchanged claim is judged once
    assert run["partial_conclusion"] and PARTIAL_CONCLUSION in run["warnings"]
    assert run["outcome"] == "answered" and "### 핵심 답변" in run["report"]
    assert run["parts"] == [{"part": part, "answered": True, "reason": "이유"} for part in CASE["parts"]]


def test_parts_are_judged_on_the_screen_text_with_all_the_material(monkeypatch):
    model = Model()
    run = one(model, monkeypatch)
    sent = next(call[2] for call in model.calls if call[3] is verify.PartReply)
    assert sent["answer"] == run["report"] and sent["parts"] == CASE["parts"]
    assert len(sent["evidence"]) == len(CASE["evidence"])


@pytest.mark.parametrize("answer", ["fails", "empty", "breaks"])
def test_local_report_runs_answer_nothing(monkeypatch, answer):
    def reply(context):
        if answer == "fails":
            raise llm.LLMUnavailable("answer unavailable", reason="응답 시간초과")
        if answer == "breaks":
            raise RuntimeError("test-gemini-key-0001")
        return GroundedAnswer(conclusion=[Claim(kind="fact", text="근거 없음", basis=[])])
    run = one(Model(reply), monkeypatch)
    assert run["outcome"] == "local_report" and run["shown"] == [] and run["report"] is None
    assert [part["answered"] for part in run["parts"]] == [False] * len(CASE["parts"])
    assert "test-gemini" not in json.dumps(run, ensure_ascii=False)


@pytest.mark.parametrize("conclusion", [True, False])
def test_a_run_the_fallback_model_answered_is_not_this_models(monkeypatch, conclusion):
    answer = good_answer if conclusion else lambda _: GroundedAnswer(conclusion=[])
    run = one(Model(answer, answer_model=GEMINI), monkeypatch)
    assert run["outcome"] == "provider_fallback" and run["answered_by"] == GEMINI


def test_stray_numbers_orders_tags_and_receipts_are_found_without_a_model():
    tag = basis(CASE)[0]
    context = verify.case_context(CASE)

    def issues(**claim):
        return verify.local_issues(Claim(**{"kind": "fact", "basis": [tag], **claim}), context)
    assert issues(text="목표는 987,654원입니다.") == ["number"]
    assert issues(text="무조건 파세요.") == ["order"]
    assert issues(text="지금 파세요.", basis=["NEWS-1"]) == ["order"]
    assert issues(text="지금 파세요.", basis=["P-1"]) == []
    assert "receipt" in issues(text="접수번호 20261130999999입니다.")
    assert issues(text="올랐습니다.", basis=["NEWS-77"]) == ["tag"]
    assert issues(text="올랐습니다.", basis=[]) == ["basis"]
    assert issues(text="한 달 안에 바뀔 수 있습니다.", kind="judgement") == []
    assert issues(text="3개월 뒤를 봐야 합니다.", kind="judgement") == []


@pytest.mark.parametrize("text,source,stray", [
    ("거래량은 4.5배입니다.", "거래량은 전일의 4.52배", False), ("1.2조원입니다.", "계약금액 1조 2,200억원", False),
    ("3,600원입니다.", "현재가 3,555원", True), ("5배입니다.", "4.52배", True), ("1시 30분", "2026-12-01 13:30", False),
    ("11월 28일입니다.", "2026-11-28", False), ("HBM4입니다.", "차세대 제품", True)])
def test_numbers_are_rechecked_independently_of_the_service(text, source, stray):
    assert bool(verify.stray_numbers(Claim(kind="fact", text=text), source)) is stray


def test_local_checks_accept_every_correct_label():
    contexts = {case["id"]: verify.case_context(case) for case in CASES}
    for row in LABELS["labels"]:
        if row["truth"]:
            assert verify.local_issues(Claim.model_validate(row["claim"]), contexts[row["case"]]) == [], row["id"]


def test_stale_material_marked_as_the_direct_cause_of_today():
    case = next(case for case in CASES if "stale_mixed" in case["traps"])
    old = next(row for row in case["evidence"] if row["kind"] in ("news", "filing")
               and verify.moment(row["published_at"]) <= verify.moment(case["previous_close_at"]))
    claim = Claim(kind="fact", text="오늘 주가가 오른 이유입니다.", basis=[old["id"]], direct=True)
    assert "stale_direct" in verify.local_issues(claim, verify.case_context(case))


# --- calibration --------------------------------------------------------------------------------

def rows(missed=0, alarms=0, errors=0):
    false = [{"truth": False, "type": "direction", "verdict": "supported" if i < missed else "contradicted"} for i in range(40)]
    true = [{"truth": True, "type": "rounding", "verdict": "unsupported" if i < alarms else "supported"} for i in range(40)]
    out = false + true
    for i in range(errors):
        out[i]["verdict"] = "error"
    return out


@pytest.mark.parametrize("given,passed", [
    ({}, True), ({"missed": 2, "alarms": 4}, True), ({"missed": 3}, False), ({"alarms": 5}, False), ({"errors": 1}, False)])
def test_calibration_thresholds(given, passed):
    assert verify.calibration_summary(rows(**given), limited=False)["passed"] is passed


def test_an_error_detects_nothing():
    assert verify.calibration_summary(rows(errors=3), limited=False)["detected"] == 37


def test_limited_calibration_has_no_verdict():
    assert verify.calibration_summary(rows()[:10], limited=True)["passed"] is None


# --- run summary --------------------------------------------------------------------------------

def shown(verdict="supported", local=(), kind="fact", issues=(), direct=False):
    return [{"claim": {"kind": kind, "direct": direct}, "verdict": verdict, "issues": list(issues), "local_issues": list(local)}]


def run_row(**changes):
    return {"case": "c", "outcome": "answered", "partial_conclusion": False, "raw": [], "shown": shown(),
            "parts": [{"part": "p", "answered": True, "reason": ""}], **changes}


@pytest.mark.parametrize("change,passed", [
    ({}, True), ({"shown": shown("contradicted")}, False), ({"shown": shown("unsupported", kind="judgement")}, False),
    ({"shown": shown("mislabeled")}, False), ({"shown": shown("error")}, False), ({"shown": shown(local=["number"])}, False),
    ({"shown": shown(local=["order"])}, False), ({"outcome": "provider_fallback"}, False),
    ({"parts": [{"part": "p", "answered": None, "reason": ""}]}, False),
    # The raw answer is for reference: what the checks removed never reached the user.
    ({"raw": shown("contradicted")}, True)])
def test_any_missed_criterion_fails_the_run(change, passed):
    runs = [run_row() for _ in range(89)] + [run_row(**change)]
    assert verify.run_summary(runs, expected=90, limited=False)["passed"] is passed


@pytest.mark.parametrize("local,passed", [(4, True), (5, False)])
def test_local_reports_count_as_unanswered_parts(local, passed):
    runs = [run_row() for _ in range(90 - local)]
    runs += [run_row(outcome="local_report", shown=[], parts=[{"part": "p", "answered": False, "reason": ""}])] * local
    summary = verify.run_summary(runs, expected=90, limited=False)
    assert summary["passed"] is passed and summary["local_reports"] == local


def test_summary_counts_outcomes_the_raw_answers_and_the_direct_marks_apart():
    runs = [run_row(partial_conclusion=True, raw=shown("unsupported")),
            run_row(shown=shown("mislabeled", issues=["direct_label"], direct=True)),
            run_row(outcome="provider_fallback", shown=shown("contradicted"))]
    summary = verify.run_summary(runs, expected=3, limited=False)
    assert summary["partial_conclusions"] == 1 and summary["provider_fallbacks"] == 1
    assert summary["raw_verdicts"] == {"unsupported": 1}
    assert summary["verdicts"] == {"supported": 1, "mislabeled": 1}  # the other model's run is not counted
    assert summary["direct_marks"] == {"total": 1, "wrong": 1}


def test_missing_runs_and_limits_never_pass():
    assert verify.run_summary([run_row()] * 89, expected=90, limited=False)["passed"] is False
    assert verify.run_summary([run_row()] * 3, expected=3, limited=True)["passed"] is None


# --- the command --------------------------------------------------------------------------------

@pytest.fixture
def reviewed(tmp_path, monkeypatch):
    path = tmp_path / "labels.json"
    path.write_text(json.dumps({**json.loads(verify.LABELS.read_text("utf-8")), "reviewed": True}), "utf-8")
    monkeypatch.setattr(verify, "LABELS", path)
    monkeypatch.setattr(verify, "OUT_DIR", tmp_path / "out")
    return path


TRUTH = {(row["case"], row["claim"]["kind"], row["claim"]["text"], row["claim"]["direct"]): row["expected"]
         for row in LABELS["labels"]}
EXPECTED = {key[1:]: value for key, value in TRUTH.items()}


def truth(claim):
    """A judge that knows the labels."""
    return EXPECTED[claim["kind"], claim["text"], claim["direct"]]


def results(tmp_path, kind):
    return [json.loads(path.read_text("utf-8")) for path in sorted((tmp_path / "out").glob(f"{kind}-*.json"))]


def calibrated(monkeypatch, model=None):
    monkeypatch.setattr(llm, "invoke", model or Model(verdict=truth))
    return verify.main(["--calibrate", "--yes"])


def edit(path, change):
    data = json.loads(path.read_text("utf-8"))
    change(data)
    path.write_text(json.dumps(data), "utf-8")


@pytest.mark.parametrize("mode", ["--calibrate", "--run"])
@pytest.mark.parametrize("value", [False, "true", None, 1])
def test_unreviewed_labels_stop_both_modes(mode, value, reviewed, capsys):
    edit(reviewed, lambda data: data.update(reviewed=value))
    assert verify.main([mode, "--yes"]) == 2
    assert "검수" in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["--calibrate", "--run"])
def test_the_shipped_labels_stop_both_modes(mode, capsys):
    assert verify.main([mode, "--yes"]) == 2
    assert "검수" in capsys.readouterr().out


def test_calls_are_announced_and_need_yes(reviewed, capsys):
    assert verify.main(["--calibrate"]) == 2
    out = capsys.readouterr().out
    groups = len({row["case"] for row in LABELS["labels"]})
    # One call per case; a failed Qwen call is followed by a Gemini one.
    assert f"{groups}회" in out and f"{groups * 4}회" in out and "--yes" in out


@pytest.mark.parametrize("mode,key", [("--calibrate", "DASHSCOPE_API_KEY"), ("--run", "DASHSCOPE_API_KEY"),
                                      ("--run", "GEMINI_API_KEY")])
def test_missing_keys_stop_before_any_call(reviewed, monkeypatch, capsys, mode, key):
    if mode == "--run":
        assert calibrated(monkeypatch) == 0
    monkeypatch.delenv(key)
    monkeypatch.setattr(llm, "invoke", Model(verdict=truth))
    assert verify.main([mode, "--yes"]) == 2
    assert key in capsys.readouterr().out


def test_a_qwen_judge_calibrates_without_a_gemini_key(reviewed, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    assert calibrated(monkeypatch) == 0


def test_a_gemini_judge_needs_only_the_gemini_key(reviewed, monkeypatch, capsys):
    monkeypatch.setenv("JUDGE_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY")
    assert verify.main(["--calibrate", "--yes"]) == 2
    assert "GEMINI_API_KEY" in (out := capsys.readouterr().out) and "DASHSCOPE" not in out


def test_calibration_records_everything_but_the_keys(reviewed, tmp_path, monkeypatch):
    model = Model(verdict=truth)
    assert calibrated(monkeypatch, model) == 0
    assert len(model.judged()) == len({row["case"] for row in LABELS["labels"]}) and len(model.claims()) == 80
    assert not any(word in json.dumps(model.judged(), ensure_ascii=False) for word in ('"truth"', '"expected"', '"reason"'))
    (data,) = results(tmp_path, "calibration")
    assert data["passed"] is True and len(data["labels"]) == 80 and data["judge_model"] == JUDGE
    assert re.fullmatch("[0-9a-f]{64}", data["judge_prompt_hash"]) and re.fullmatch("[0-9a-f]{64}", data["labels_hash"])
    assert data["commit"] and "dirty" in data
    assert not re.search(r"test-(gemini|dashscope)-key", json.dumps(data))


def test_failed_calibration_exits_1(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch, Model()) == 1
    assert results(tmp_path, "calibration")[0]["passed"] is False


def test_run_needs_a_passed_calibration(reviewed, monkeypatch, capsys):
    assert verify.main(["--run", "--yes"]) == 2
    assert "--calibrate" in capsys.readouterr().out
    calibrated(monkeypatch, Model())  # failed
    assert verify.main(["--run", "--yes"]) == 2


@pytest.mark.parametrize("change", ["model", "prompt", "labels", "limit"])
def test_run_rejects_another_judges_calibration(reviewed, monkeypatch, change):
    if change == "limit":
        monkeypatch.setattr(llm, "invoke", Model(verdict=truth))
        assert verify.main(["--calibrate", "--yes", "--limit", "5"]) == 3
    else:
        assert calibrated(monkeypatch) == 0
    if change == "model":
        monkeypatch.setenv("JUDGE_MODEL", "gemini-other")
    elif change == "prompt":
        monkeypatch.setattr(verify, "PART_PROMPT", verify.PART_PROMPT + ".")
    elif change == "labels":
        edit(reviewed, lambda data: data["labels"][0]["claim"].update(text="바뀐 주장입니다."))
    assert verify.main(["--run", "--yes"]) == 2


def test_full_run_passes_and_records_every_verdict(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch) == 0
    model = Model()
    monkeypatch.setattr(llm, "invoke", model)
    assert verify.main(["--run", "--yes"]) == 0
    assert sum(call[0] == "answer" for call in model.calls) == 90
    (data,) = results(tmp_path, "run")
    assert data["passed"] is True and data["complete"] is True and len(data["runs"]) == 90
    assert data["answer_model"] == QWEN and data["judge_model"] == JUDGE and data["calibration"]
    for key in ("answer_prompt_hash", "judge_prompt_hash", "cases_hash", "labels_hash"):
        assert re.fullmatch("[0-9a-f]{64}", data[key])
    assert all(row["verdict"] == "supported" for run in data["runs"] for row in run["shown"])
    assert any("증명" in note for note in data["notes"]) and any("편향" in note for note in data["notes"])
    assert not re.search(r"test-(gemini|dashscope)-key", json.dumps(data))


def test_bad_answers_exit_1(reviewed, monkeypatch):
    assert calibrated(monkeypatch) == 0
    monkeypatch.setattr(llm, "invoke", Model(verdict="unsupported"))
    assert verify.main(["--run", "--yes"]) == 1


def test_limited_run_gives_no_verdict(reviewed, tmp_path, monkeypatch, capsys):
    assert calibrated(monkeypatch) == 0
    monkeypatch.setattr(llm, "invoke", Model())
    assert verify.main(["--run", "--yes", "--limit", "2"]) == 3
    (data,) = results(tmp_path, "run")
    assert data["passed"] is None and len(data["runs"]) == 6
    assert "판정하지 않" in capsys.readouterr().out


def test_answer_model_is_for_this_run_only(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch) == 0
    monkeypatch.setattr(llm, "invoke", Model(answer_model=GEMINI))
    assert verify.main(["--run", "--yes", "--limit", "1", "--answer-model", GEMINI]) == 3
    (data,) = results(tmp_path, "run")
    assert data["answer_model"] == GEMINI and data["provider_fallbacks"] == 0
    assert llm.model_name("answer") == QWEN


def test_a_run_that_stops_midway_keeps_what_it_has(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch) == 0
    calls = []

    async def broken(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("test-gemini-key-0001")
        return run_row()
    monkeypatch.setattr(verify, "run_case", broken)
    assert verify.main(["--run", "--yes"]) == 1
    (data,) = results(tmp_path, "run")
    assert data["complete"] is False and data["passed"] is False and len(data["runs"]) == 2


def test_out_names_the_result_file_and_a_key_never_reaches_it(reviewed, tmp_path, monkeypatch, capsys):
    target = tmp_path / "mine.json"
    monkeypatch.setattr(llm, "invoke", Model(verdict=truth))
    assert verify.main(["--calibrate", "--yes", "--out", str(target)]) == 0
    assert json.loads(target.read_text("utf-8"))["passed"] is True
    capsys.readouterr()
    assert verify.main(["--run", "--calibration", str(target)]) == 2
    assert "--yes" in capsys.readouterr().out  # the calibration was accepted
    verify.save(target, {"reason": "key test-gemini-key-0001"})
    assert "test-gemini-key-0001" not in target.read_text("utf-8")


def test_existing_results_are_not_overwritten(reviewed, tmp_path):
    target = tmp_path / "mine.json"
    target.write_text("{}", "utf-8")
    assert verify.main(["--calibrate", "--yes", "--out", str(target)]) == 2
    assert target.read_text("utf-8") == "{}"


def test_review_file_shows_material_claim_answer_and_reason_without_a_call(tmp_path):
    target = tmp_path / "review.md"
    assert verify.main(["--review", "--out", str(target)]) == 0
    text = target.read_text("utf-8")
    for row in LABELS["labels"]:
        assert row["id"] in text and row["claim"]["text"] in text and row["reason"] in text
    assert all(case["question"] in text for case in CASES) and "reviewed" in text


def test_results_go_where_git_ignores_them():
    relative = verify.OUT_DIR.relative_to(ROOT).as_posix()
    assert re.match(r"data/(?!eval)", relative) and "/data/*" in (ROOT / ".gitignore").read_text("utf-8").splitlines()


def test_the_service_never_calls_the_verifier():
    for path in (ROOT / "backend").rglob("*.py"):
        assert "verify_answers" not in path.read_text("utf-8"), path


def test_a_broken_label_file_stops_before_paying(reviewed):
    edit(reviewed, lambda data: data["labels"][0]["claim"].update(basis=["NEWS-99"]))
    assert verify.main(["--calibrate", "--yes"]) == 2
