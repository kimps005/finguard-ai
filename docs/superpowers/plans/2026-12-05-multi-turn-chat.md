# 후속 질문(멀티턴 채팅) 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 최근 3턴의 질문·의도·대상 종목을 이어받아 "그럼 B는?", "그거 30%로 하면?" 같은 후속 질문에 답한다.

**Architecture:** 프론트가 `history`(최근 3턴)를 보낸다. 새 모듈 `backend/conversation.py`가 로컬 정규식으로 후속 여부를 판단하고, 이어받을 의도·종목·예산을 결정한다. 라우터·`target_codes`·`simulation`이 이 결과를 쓴다. 답변 모델에는 마스킹한 이전 질문 원문만 `history`로 추가하고, 그 숫자도 검증에서 허용한다.

**Tech Stack:** FastAPI·Pydantic v2, LangGraph, pytest / Next.js 14, node:test

**Spec:** `docs/superpowers/specs/2026-12-05-multi-turn-chat-design.md`

## Global Constraints
- Python은 `.venv\Scripts\python.exe`만 사용한다. 테스트는 `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"`로 돌린다.
- 금액·비율은 `Decimal`로만 다룬다.
- 라우터·워커 LLM 호출을 추가하지 않는다. 의도 분류는 로컬 정규식이다.
- Fan-Out 대상이 비면 `"synthesizer_node"`를 반환한다. `verified_stock_results`에 리듀서를 붙이지 않는다.
- 이전 답변 본문은 어디에도 보내지 않는다. 계좌번호·접수번호는 현재 질문과 같은 함수(`mask_accounts(mask_receipts(...))`)로 가린다.
- 사용자 문구·커밋 메시지는 한국어로 쓴다. 커밋 본문은 [문제]/[해결]/[검증] 형식이고 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`를 붙인다.
- `MAX_TURNS = 3`.

## Review Focus
1. 다른 화면 카드(selected)를 고른 채 "그거 30%로 하면?"을 물으면, 직전 대상 종목이 selected보다 우선해야 한다. → Task 2 `test_followup_prefers_carried_codes_over_selected`
2. history가 있어도 "잔고 보여줘"처럼 자기 의도가 있고 후속 신호가 없으면 맥락을 초기화해야 한다. → Task 1 `test_own_intent_without_marker_resets`
3. 조작된 history(4턴, 잘못된 코드, 알 수 없는 의도, 4001자)는 422를 반환해야 한다. → Task 2 `test_history_is_validated`
4. history 질문 안의 계좌번호·접수번호가 모델 입력에 나가면 안 된다. → Task 3 경계 테스트
5. 직전 시뮬레이션이 실패해서(`target_codes` 비어 있음) 이어받을 종목이 없으면, 기존 안내 메시지를 내야 한다. → Task 2 `test_followup_simulation_without_carried_stock_asks_again`

---

### Task 1: `backend/conversation.py` 순수 해석기

**Files:**
- Create: `backend/conversation.py`
- Modify: `backend/portfolio_graph.py:62-81` (의도 정규식을 `intent_signal`로 옮겨 재사용)
- Test: `tests/test_conversation.py`

**Interfaces:**
- Produces:
  - `MAX_TURNS = 3`
  - `class Turn(TypedDict): user_query: str; intent_type: Literal["fast_lookup","deep_diagnosis","simulation"]; target_codes: list[str]`
  - `def intent_signal(query: str) -> str | None`: 질문 자체에 의도 신호가 있으면 그 의도, 없으면 None이다. 기존 router 규칙을 옮긴다. simulation이 우선이고, 다음으로 lookup만 있으면 fast_lookup, diagnosis나 judgment가 있으면 deep_diagnosis다.
  - `BUDGET = re.compile(r"([+-]?\d[\d,]*(?:\.\d+)?)\s*(%|퍼센트|만원|억원|원)")`: `portfolio_graph.simulation`의 정규식을 옮겨 와서 공유한다.
  - `@dataclass(frozen=True) class Resolution: followup: bool; intent: str; carried_codes: list[str]; carried_budget: str | None; history_questions: list[str]`
  - `def resolve(query: str, history: list[Turn]) -> Resolution`

**규칙 (resolve):**
- `q`: 공백을 없앤 소문자 질문.
- `followup`: history가 있고, `RESET` 신호가 없고, (`FOLLOWUP` 신호로 시작하거나 `intent_signal(q) is None`)일 때 참이다.
  - `RESET`: `새질문|새로운질문|다른얘기|다른질문|그건그렇고|그나저나|주제를?바꿔|처음부터`
  - `FOLLOWUP`(시작 고정): `그럼|그러면|그렇다면|그거|그건|그걸|그게|이거|이건|저거|저건|아까|방금|그종목|거기`
- `intent`: `intent_signal(q)`가 있으면 그것을 쓴다. 없으면 followup일 때 `history[-1]["intent_type"]`, 아니면 `"deep_diagnosis"`다.
- `carried_codes`: followup이면 `history[-1]["target_codes"]`, 아니면 `[]`.
- `carried_budget`: followup이고 intent가 simulation일 때, history를 최신부터 훑어 simulation 턴 질문에서 `BUDGET`이 정확히 하나 잡히는 첫 값(예 `"20%"`, `"100만원"`)이다. 없으면 None.
- `history_questions`: followup이면 history 질문 전부(오래된 것부터), 아니면 `[]`.

- [ ] **Step 1: 실패 테스트 작성** (`tests/test_conversation.py`)

```python
SIM = {"user_query": "한온시스템 주문 가능 현금의 20%로 추매하면?", "intent_type": "simulation", "target_codes": ["018880"]}
DIAG = {"user_query": "한온시스템 왜 올라?", "intent_type": "deep_diagnosis", "target_codes": ["018880"]}

def test_ratio_change_carries_stock_and_intent():
    r = resolve("그거 30%로 하면?", [SIM])
    assert (r.followup, r.intent, r.carried_codes, r.carried_budget) == (True, "simulation", ["018880"], "20%")
    assert r.history_questions == [SIM["user_query"]]

def test_stock_change_keeps_simulation_budget():
    r = resolve("그럼 삼성전자는?", [SIM])
    assert (r.followup, r.intent, r.carried_budget) == (True, "simulation", "20%")

def test_omitted_stock_carries_codes_for_diagnosis():
    r = resolve("전망은?", [DIAG])
    assert (r.followup, r.intent, r.carried_codes) == (True, "deep_diagnosis", ["018880"])

@pytest.mark.parametrize("query", ["그건 그렇고 환율 영향은?", "새 질문: 금리 영향은?", "다른 얘기인데 잔고 보여줘"])
def test_reset_words_drop_context(query):
    r = resolve(query, [SIM])
    assert (r.followup, r.carried_codes, r.carried_budget, r.history_questions) == (False, [], None, [])

def test_own_intent_without_marker_resets():
    r = resolve("잔고 보여줘", [SIM])
    assert (r.followup, r.intent) == (False, "fast_lookup")

def test_no_history_is_a_fresh_question():
    assert resolve("그거 30%로 하면?", []) == Resolution(False, "deep_diagnosis", [], None, [])
```

`tests/test_chat_routing.py`의 기존 router 파라미터 테스트는 그대로 통과해야 한다. router가 `intent_signal(...) or "deep_diagnosis"`와 같은 결과를 내기 때문이다.

- [ ] **Step 2:** `.venv\Scripts\python.exe -m pytest tests/test_conversation.py -q`를 실행한다. ImportError로 FAIL해야 한다.
- [ ] **Step 3:** `backend/conversation.py`를 구현한다. `router_node`가 쓰던 세 정규식과 simulation 정규식을 이 모듈로 옮긴다(Task 2에서 router가 `resolve`를 쓴다). 이 Task에서는 router가 `intent_signal(q) or "deep_diagnosis"`를 쓰도록만 바꾼다.
- [ ] **Step 4:** `.venv\Scripts\python.exe -m pytest tests/test_conversation.py tests/test_chat_routing.py -q -m "not gpu and not db"`를 실행한다. PASS해야 한다.
- [ ] **Step 5:** 커밋한다. `feat(module-6): 후속 질문의 의도·종목·예산을 로컬 정규식으로 이어받는 해석기를 만든다`

### Task 2: 요청·그래프 연결

**Files:**
- Modify: `backend/main.py` (`ChatRequest`, `chat_events`, `PUBLIC_FIELDS`), `backend/portfolio_graph.py` (`Query`, `PortfolioState`, `router_node`, `target_codes`, `simulation`, `quant_scorecard_node`)
- Test: `tests/test_chat_routing.py`, `tests/test_module6_langgraph.py`

**Interfaces:**
- Consumes: Task 1의 `resolve`, `Turn`, `MAX_TURNS`, `BUDGET`
- Produces:
  - `ChatRequest.history: list[TurnModel] = []`(`max_length=MAX_TURNS`). `TurnModel`은 `extra="forbid"`이며 필드는 `user_query`(strip, 1~4000자), `intent_type`(Literal), `target_codes: list[6자리 패턴 str]`(`max_length=3`)이다.
  - `chat_events(graph, query, selected_stock_code=None, history=())`: request에 `"history": [t.model_dump() for t in history]`를 넣는다(dict 리스트).
  - `Query`에 `history: NotRequired[list[Turn]]`를 추가한다.
  - `PortfolioState`: 공개 필드 `followup: bool`, 내부 필드 `carried_codes: list[str]`, `carried_budget: str | None`, `history_questions: list[str]`를 추가한다.
  - `PUBLIC_FIELDS`에 `"followup"`을 추가한다. `test_done_event_exposes_every_public_state_field_and_no_internal_one`의 internal 집합에는 `history`, `carried_codes`, `carried_budget`, `history_questions`를 넣는다.
  - `router_node`는 `resolve(state["user_query"], state.get("history") or [])`를 호출하고 `intent_type`, `followup`, `carried_*`, `history_questions`를 반환한다.
  - `target_codes` 우선순위: mentioned → `carried_codes`(있으면) → selected(계좌 전체 단어가 없을 때) → 비중 상위.
  - `simulation(query, balance, market, deadline, carried_codes=(), carried_budget=None)`: 질문에서 종목이 0개 잡히고 `carried_codes`가 보유 종목 하나를 가리키면 그 종목을 쓴다. 질문에서 `BUDGET`이 0개 잡히고 `carried_budget`이 있으면 그 값을 파싱한다. 둘 다 없으면 기존 안내 메시지를 그대로 낸다.

- [ ] **Step 1: 실패 테스트 작성**
  - `tests/test_chat_routing.py`:
    - `test_followup_prefers_carried_codes_over_selected`: `target_codes({... "user_query": "그거 어때?", "mentioned_codes": [], "selected_stock_code": "999999", "carried_codes": ["000003"]}) == ["000003"]`. 같은 상태에 `mentioned_codes=["000001"]`이면 `["000001"]`이다.
    - `test_router_carries_previous_intent`: `router_node({"user_query": "그거 30%로 하면?", "history": [SIM]})` 결과가 `intent_type == "simulation"`, `followup is True`, `carried_codes == ["018880"]`이다.
  - `tests/test_module6_langgraph.py` (`test_simulation_uses_orderable_cash_and_module3` 패턴, `setup_market`·`position` 사용):
    - `test_followup_ratio_change_simulates_previous_stock`: `history=[{"user_query": f"{h.name} 주문 가능 현금의 40%로 추매하면?", "intent_type": "simulation", "target_codes": [h.stock_code]}]`, `user_query="그거 20%로 하면?"`이다. `orderable_cash=D(500)`이면 `simulation_result["stock_code"] == h.stock_code`이고 투자 금액은 `D(100)` 기준이어야 한다(`result` 필드는 `simulate_purchase` 결과 그대로). `state["followup"] is True`이다.
    - `test_followup_stock_change_keeps_previous_budget`: 보유 2종목에서 직전 40% 질문 뒤에 "그럼 {두 번째 종목명}은?"을 물으면 두 번째 종목이 40%로 시뮬레이션되어야 한다.
    - `test_followup_simulation_without_carried_stock_asks_again`: 직전 `target_codes=[]`에 "그거 30%로 하면?"이면 `simulation_result == {"message": "시뮬레이션할 보유 종목명 또는 종목코드 한 개를 지정해 주세요."}`이다.
    - `test_topic_change_resets_context`: 직전 simulation history 뒤에 "그건 그렇고 환율 영향은?"이면 `intent_type == "deep_diagnosis"`, `followup is False`, `simulation_result is None`이다.
    - `test_history_is_validated`: 기존 `payload` 422 루프(line 373 근처)에 다음 history 4종을 추가한다. 4턴, `target_codes: ["00593"]`, `intent_type: "chat"`, `user_query: "가" * 4001`.
- [ ] **Step 2:** 위 테스트를 실행한다. FAIL해야 한다.
- [ ] **Step 3:** 위 Interfaces대로 구현한다. `chat_stream`이 `body.history`를 넘긴다.
- [ ] **Step 4:** `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"`를 실행한다. 전부 PASS해야 한다.
- [ ] **Step 5:** 커밋한다. `feat(module-6): 채팅 요청에 최근 3턴을 받아 후속 질문의 종목·의도·예산을 이어받는다`

### Task 3: 답변 모델 history와 숫자 허용

**Files:**
- Modify: `backend/stock_analysis.py:120-140` (ANSWER_PROMPT 한 줄), `:461-488` (`grounded_answer`)
- Test: `tests/test_grounded_answer.py`

**Interfaces:**
- Consumes: state의 `history_questions: list[str]`(Task 2, 없으면 `[]`)
- Produces: 모델 context 키는 `{"now", "question", "history", "account", "evidence", "simulation", "missing"}`이다. `history`는 마스킹된 이전 질문 문자열 리스트다.

- [ ] **Step 1: 테스트 갱신·추가**
  - `test_model_input_is_only_the_allowed_fields`: `graph_state(..., history_questions=["한온시스템 87654321-01 접수 " + RECEIPT + " 20%면?"])`을 추가한다. 키 집합에 `"history"`를 넣고 `context["history"] == ["한온시스템 (계좌번호 생략) 접수 (공시번호 생략) 20%면?"]`을 단언한다(접수번호 치환 문구는 `mask_receipts`의 실제 출력에 맞춘다). 기존 비밀값 루프는 그대로 통과해야 한다.
  - `test_history_numbers_are_allowed`: `history_questions=["018880 20%로 추매하면?"]`, `query="그거 30%로 하면?"`, 모델 주장 `judgement("20%일 때보다 30%가 비중이 큽니다.")`이면 그 주장이 남는다. 같은 조건에서 `"45%입니다."`는 Drop된다.
  - `test_no_history_sends_empty_list`: `history_questions`가 없으면 `context["history"] == []`이다.
- [ ] **Step 2:** 실행해서 FAIL을 확인한다.
- [ ] **Step 3:** 구현한다. 각 history 문자열에 `mask_accounts(mask_receipts(...), account_numbers)`를 적용한다. `asked` 숫자 집합에 history 문자열을 이어 붙인다. ANSWER_PROMPT에 다음 한 줄을 추가한다: `"- history는 같은 대화의 이전 질문이다. question의 '그거·그럼' 같은 지시어를 해석할 때만 쓰고 근거로 인용하지 않는다.\n"`
- [ ] **Step 4:** `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"`를 실행한다. PASS해야 한다.
- [ ] **Step 5:** 커밋한다. `feat(module-6): 답변 모델에 마스킹한 이전 질문을 history로 보내고 그 숫자를 검증에서 허용한다`

### Task 4: 프론트 history

**Files:**
- Create: `frontend/lib/conversation.ts`
- Modify: `frontend/lib/chat-stream.ts` (`ChatRequest`, `chatRequest`, `Diagnosis.followup`), `frontend/app/dashboard.tsx` (`analyze`, `lock`, 질문 입력 근처 "새 대화" 버튼)
- Test: `frontend/tests/conversation.test.ts`, `frontend/tests/stream-chat.test.ts`

**Interfaces:**
- Produces:
  - `export const MAX_TURNS = 3`
  - `export interface Turn { user_query: string; intent_type: Diagnosis["intent_type"]; target_codes: string[] }`
  - `export function turnCodes(done: Diagnosis, previous?: Turn): string[]`: `simulation_result.stock_code`(문자열일 때)가 1순위다. 다음은 `verified_stock_results`의 `stock_code`들(최대 3, 중복 제거)이다. 둘 다 비었고 `done.followup`이면 `previous?.target_codes ?? []`, 아니면 `[]`다.
  - `export function nextHistory(history: Turn[], question: string, done: Diagnosis): Turn[]`: 이번 턴을 만들고, followup이면 `[...history, turn].slice(-MAX_TURNS)`, 아니면 `[turn]`을 반환한다.
  - `chatRequest(user_query, selected_stock_code?, history: Turn[] = [])`: history가 비어 있지 않을 때만 `history` 키를 넣는다.
  - dashboard: `const [history, setHistory] = useState<Turn[]>([])`. done 성공 시 `setHistory((h) => nextHistory(h, question, result))`, 실패 시 그대로 둔다. `lock()`에서 비운다. history가 있으면 질문 입력 옆에 "새 대화" 버튼(`aria-label="이전 질문 맥락 지우기"`)을 보여 주고, 누르면 `setHistory([])`한다.

- [ ] **Step 1: 실패 테스트 작성** (`frontend/tests/conversation.test.ts`, node:test, 기존 테스트 import 방식 따름)
  - `nextHistory([], "한온시스템 20% 추매하면?", done({intent_type: "simulation", followup: false, simulation_result: {stock_code: "018880"}}))`는 턴 1개를 반환하고 `target_codes`가 `["018880"]`이다.
  - followup이 true인 done 4번을 이어 붙이면 길이 3이고, 가장 오래된 턴이 빠진다.
  - followup이 false면 이전 history를 버리고 `[turn]`을 반환한다.
  - fast_lookup이면서 followup인 done(`verified_stock_results: []`, `simulation_result: null`)은 직전 턴의 `target_codes`를 이어받는다.
  - `stream-chat.test.ts`: `chatRequest("그거 30%로 하면?", "005930", [turn])` 본문에 history가 실린다. history가 빈 배열이면 키가 없다(기존 단언 유지).
- [ ] **Step 2:** `cd frontend; npm test`를 실행한다. FAIL해야 한다.
- [ ] **Step 3:** 구현한다.
- [ ] **Step 4:** `cd frontend; npm test`와 `npm run build`를 실행한다. 둘 다 PASS해야 한다.
- [ ] **Step 5:** 커밋한다. `feat(frontend): 최근 3턴을 채팅 요청에 실어 후속 질문을 보내고 새 대화로 초기화한다`

### Task 5: 문서

**Files:** `CLAUDE.md`, `AGENTS.md`, `docs/finguard_ai_prd_v3.8.md`(3.1절 "답변 모델 입력", 5.3 State), `README.md`(253행 LLM 입력 범위, 334행 숫자 규칙, 채팅 요청 설명)

- [ ] **Step 1:** 세 규칙 문서에 같은 문구를 넣는다.
  - 외부 입력 목록의 "질문" 옆: `같은 대화의 직전 최대 3개 질문 원문(같은 마스킹, 이전 답변 본문은 보내지 않음)`
  - 숫자 규칙: `숫자는 그 주장이 인용한 근거·질문(이전 질문 포함)·계좌·시뮬레이션에 있어야 한다`
  - 다음 한 줄을 추가한다: `후속 질문의 의도·종목·시뮬레이션 예산은 backend/conversation.py의 로컬 정규식이 이어받고, 초기화 신호나 자기 의도가 있는 새 질문이면 맥락을 버린다.`
- [ ] **Step 2:** PRD 5.3 State 블록에 `history`, `followup` 줄을 추가한다. README 경계 테스트 문장에 `test_history_numbers_are_allowed`를 추가한다.
- [ ] **Step 3:** `git grep -n "질문(계좌번호"`로 네 문서의 문구가 일치하는지 확인한다.
- [ ] **Step 4:** 커밋한다. `docs: 후속 질문의 이전 질문 원문 전송과 로컬 맥락 이어받기를 규칙 문서에 반영한다`
