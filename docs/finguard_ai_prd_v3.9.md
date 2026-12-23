# \[최종 동결 마스터 PRD v3.9\] FinGuard AI: 개인 계좌 및 다중 금융 데이터 기반 멀티 에이전트 포트폴리오 진단 플랫폼

> **v3.9 개정 (2026-12-07):** LightGBM 매매 신호 모델을 Module 9~14로 추가했다. 상세 설계는 [`docs/signal_model_design.md`](signal_model_design.md)다. 바뀐 곳은 1절 원칙 1·3의 신호 모델 주석, 3.1 답변 모델 입력·검증의 신호 요약과 `[SIG-n]`, 3.4절(신설), 5.1·5.3의 `signal_context`, 6절 5항(신설), 7절 Module 9~14, 8.1·8.2·8.4의 Decimal 예외와 모듈 범위다. Module 1~8의 기존 요구사항은 바꾸지 않았다.

## 1. 프로젝트 개요 (Overview)

* **제품명:** FinGuard AI

* **타겟 시장 및 범위:** 국내 주식 포트폴리오 전용 (Domestic Stock Market Only — 일반 상장주식, 우선주 및 ETF/ETN 혼합 계좌 지원)

* **제품 형태:** Single-Tenant(단일 사용자) 전용 초개인화 AI 금융 리스크 진단 플랫폼 (로그인/회원가입 배제, Next.js PIN 프록시 및 `.env` 기반 보안 관리)

* **한 줄 정의:** 사용자의 실제 국내 주식 계좌 데이터를 중심축으로, 전자공시(DART)·의무보호예수·실시간 뉴스·거시경제 지표를 병렬 에이전트로 교차 검증하여 초개인화된 리스크 진단과 대응 시나리오를 제공하는 AI 금융 비서 플랫폼.

* **핵심 엔지니어링 원칙 (8대 수칙):**

  1. **Read-Only & 안전성:** LLM의 주문 오작동 리스크를 원천 차단하기 위해 매매 실행 API는 배제하고 조회, 분석, 시뮬레이션에 집중. (v3.9: 신호 모델은 신호와 기록 전용 dry-run 주문 의도만 만들고 주문 API를 호출하지 않으므로 이 원칙을 유지한다. 자동 주문 실행기(Module 14)는 이 원칙을 바꾸는 일이라 개발자 논의와 PRD 개정 뒤에만 시작한다.)

  2. **Router 최상단 배치 & Fast Path 경량화 (**$\text{TTFT} \le 1.0\text{s}$ **달성):** 최상단 Router 분기 후 `fast_lookup`은 DART/ECOS/RAG/ETL을 우회하고 전용 경량 시세·잔고 노드(`Fast Quote Node`)만 거쳐 즉시 스트리밍.

  3. **Single-Tenant 프로세스 & GPU 메모리 격리 (`workers = 1`):** Uvicorn 워커 1개 동결로 VRAM 모델 중복 적재(OOM)를 원천 차단하며, CPU 바운드 연산(`kiwipiepy` 등)은 `asyncio.to_thread()`로 비동기 처리. (v3.9: 신호 모델 학습·추론은 Uvicorn 밖의 별도 `signal_worker` 프로세스에서 CPU로만 돌며 GPU를 쓰지 않는다.)

  4. **통합 GPU 동시성 제어 (`gpu_semaphore`) & Blackwell/FP16 직접 로드:** CUDA 12.8+ 환경에서 `sentence-transformers`/`CrossEncoder` FP16(`torch.float16`)으로 `BAAI/bge-m3` 임베딩과 `BAAI/bge-reranker-v2-m3` 리랭킹 모델을 직접 로드하고, 공유 `gpu_semaphore = asyncio.Semaphore(1)`을 적용하여 RTX 5060 8GB VRAM 환경의 CUDA OOM(VRAM 2.2GB 유지) 및 커널 호환성 에러를 원천 차단.

  5. **정형 vs 비정형 데이터 처리 완벽 분리 (Zero-Hallucination):**

     * **정형 데이터** (재무제표, PER/PBR, 이격도, 수급, 평단가, 100점 스코어카드): DART 정형 API(XBRL `account_id` 기반), 증권사 API, DB 캐싱된 CB/BW 희석률(`overhang_events`), Python `Decimal` 연산 Engine으로 100% 처리.

     * **비정형 데이터** (사업 내용, CB/유증 특약, 뉴스): DART 표 Markdown 변환 & 헤더 보존 청킹, PostgreSQL 15+ `kiwipiepy` 형태소 토큰화 `TSVECTOR` GIN 인덱스(`ts_rank` 정렬) + `pgvector` 코사인 Exact Scan(`corp_code` 인덱스 태핑) 및 로컬 Reranker 사용.

  6. **종목 단위 통합 워커 Fan-Out & 워커 단위 `doc_map` 캡슐화:** 비중 상위 Top-N 종목별 통합 워커로 LLM 호출을 단축하고, 각 워커의 반환 객체 내부에 `"doc_map": {"DOC-1": "rcept_no", ...}`를 캡슐화하며, Guardrail 검증 결과는 리듀서가 없는 별도 상태 필드(`verified_stock_results`)로 분리하여 병렬 키 충돌 및 상태 중복 누적을 구조적으로 방지. (Fan-Out 대상 종목 0개 시 `"synthesizer_node"` 문자열 엣지 반환으로 LangGraph 조기 종료 방지)

  7. **`DOC-N` 인용 별칭 기반 Guardrail & 형태소 문장 단위 Drop Fallback:** LLM 컨텍스트 주입 시 14자리 공시번호 대신 `DOC-1`, `DOC-2` 별칭을 부여하고, `kiwi.split_into_sents()`로 문장을 분리한 뒤 매핑 실패 인용 문장만 정밀 Drop 처리 후 경고 플래그 전달.

  8. **금융 데이터 엣지케이스 완전 정복:** 우선주 `crno` 기반 보통주 `corp_code` 전파 매핑, 동일 회계기준(`fs_div`) 쌍 기반 DART 4분기 역산, ETF/ETN 비재무 종목 파이프라인 자동 우회, 부동소수점 기울기 허용 오차, 장중(15:40 KST 이전) 5거래일 확정 수급 적용, 금융업종 부채/영업이익 예외 분기, DART `status: 013` Fallback 및 `UNIQUE NULLS NOT DISTINCT` 복합키 Upsert 적용.

## 2. 타겟 유저 및 핵심 유스케이스 (User Stories)

* **타겟 유저:** 국내 주식(보통주, 우선주 및 ETF/ETN 혼합)을 보유하고 있으나, 보유 종목의 공시, 보호예수 해제 일정, 환율·금리 변동 영향, 실시간 악재 뉴스를 종합적으로 추적하기 어려운 개인 투자자.

* **핵심 유스케이스:**

  1. **단순 조회 (Fast Path):** *"내 잔고랑 현재가 얼마야?"* 요청 시 Router가 `fast_lookup`으로 판별, DART/RAG/ETL을 우회하고 `Fast Quote Node`에서 증권사 잔고·현재가만 단일 조회한 뒤 1.0초 이내 스트리밍 시작.

  2. **원클릭 종합 리스크 스캔 (Warm/Cold Path):** *"내 계좌 지금 위험한 거 없어?"* 요청 시 Router가 `deep_diagnosis`로 판별, 비중 상위 Top-N 종목의 가격 카드·공시 근거와 로컬에서 계산한 미상환 CB 희석률·수집한 뉴스 제목을 리포트에서 종목별로 브리핑 (우선주는 보통주 공시 추적, ETF/ETN은 공시·재무 단계를 우회하여 수급·수익률 브리핑).

  3. **이벤트·공시 맞춤형 영향도 정밀 진단:** *"보유 중인 A 종목 최근 전환사채 발행이랑 보호예수 해제가 내 평단가 기준으로 얼마나 위험해?"* 요청 시 원문 조항과 `overhang_events` 캐싱 데이터를 결합하여 대응 전략 제시.

  4. **매크로-기업 펀더멘털 연결 진단:** *"최근 원/달러 환율 급등이 내 포트폴리오에 유리해, 불리해?"* 요청 시 ECOS 환율 추이(Node 2 수집 `macro_context`)와 DART 정기보고서 내 외화부채/수출 비중을 대조해 유불리 분석.

  5. **예수금 기반 물타기/리밸런싱 정밀 시뮬레이션:** *"주문 가능 현금의 40%로 손실 중인 B 종목을 추매하면 평단가와 비중이 어떻게 변하고, 물타기 적합도는 어때?"* 요청 시 정확한 수치 계산과 함께 100점 만점 차등 정량 스코어카드를 결합하여 실행 가치 평가.

## 3. 시스템 아키텍처 및 기술 스택 (Tech Stack)

### 3.1 프론트엔드, 백엔드 및 보안 인프라

* **Frontend:** React / Next.js 14 (App Router, TypeScript, Tailwind CSS, Lucide Icons)

  * 좌측 계좌/예수금 요약 카드 + 우측 에이전트 실시간 진행 타임라인 트래커 & 마크다운 리포트 스트리밍.

  * **보안 & 프록시:** Next.js Route Handler(`app/api/chat/route.ts`)에서 단일 `APP_ACCESS_PIN` 헤더 검증 후 Docker 내부 네트워크의 FastAPI SSE 스트림을 프록시.

* **Backend:** Python 3.11, FastAPI (Docker 내부 노출 전용 `expose: 8000`, `workers = 1` 지정)

* **Agent Orchestration:** LangGraph (`StateGraph`, 최상단 Router 분기, `Fast Quote Node` 경량 분기, Top-N 종목별 통합 Fan-Out `Send` API)

* **Database & Cache:**

  * **PostgreSQL 15+ & `pgvector`:** `stock_master` 통합 매핑 테이블, `overhang_events`(미상환 CB/BW 희석률 캐싱), DART 공시 청크 저장. `kiwipiepy` 형태소 토큰화 기반 `TSVECTOR` GIN 키워드 인덱스(`search_tsv`) + `corp_code` B-Tree 인덱스 기반 Exact Cosine Scan.

  * **Redis:** 컨테이너 재시작 시에도 증권사 OAuth 토큰, ECOS 환율/금리 데이터(24시간 TTL) 및 공공 API 캐시 유지, `etl_lock:{corp_code}` (`SETNX`, TTL 10분) 중복 백그라운드 인제스트 방지.

#### 생성형 LLM 배치 및 개인정보 경계

| 역할 | 모델 환경변수와 기본값 | 제공자 |
| --- | --- | --- |
| 가격 카드 분석가 (선택 종목 2주 매수가·매도가) | `ANALYST_MODEL=qwen3.7-plus` | Alibaba Cloud Model Studio (DashScope) |
| Node 6 채팅 질문 답변 | `ANSWER_MODEL=qwen4-35b-a3b` | DashScope |
| 장애 대체 (분석가·답변 공통) | `FALLBACK_MODEL=gemini-3.8-flash` | Google AI Studio (Gemini API) |
| Module 8 답변 검증 Judge | `JUDGE_MODEL=qwen3.8-max` | DashScope |
| Module 8 RAGAS Judge | `scripts/eval_ragas.py --judge-model` (기본 `gemini-3.5-flash-lite`) | Google AI Studio (Gemini API) |

* DashScope는 `DASHSCOPE_API_KEY` 및 `DASHSCOPE_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1`로 접속한다. 429·403·할당량 소진, 시간초과, 5xx 시 즉시 같은 입력으로 Gemini를 한 번 호출하고 Gemini도 실패하면 로컬 결과를 낸다. Gemini는 평소 호출하지 않으며 `GEMINI_API_KEY`를 사용한다.
* **분석가 입력:** 일봉 지표 `[P-n]`(5·20·60일선, 스윙 저점·고점, 매물대, ATR14, 현재가), 최근 5거래일 외국인·기관 순매수, 뉴스 `[NEWS-n]`, 공시 `[DOC-n]`, 보유 종목이면 평단가·비중·수익률. 출력은 `low`(매수가)·`high`(매도가) 가격과 근거 번호, 이유, 카드 설명, 이벤트 위험이다.
* **가격 카드 구조:** 매수가 · 현재가 · 매도가 세 줄이다(2주 상단은 두지 않는다). 매도가는 10거래일 안에 닿을 수 있는 가장 가까운 저항이다. 도달 범위 `[현재가 + 1 × ATR14, 현재가 + 3 × ATR14]` 안의 저항 후보(현재가 위 스윙 고점, 매물대 하단, 현재가 위 20·60일선) 중 현재가에 가장 가까운 값을 쓰고 사유에 저항 종류를 적는다. 범위 안 후보가 없으면 외국인+기관 5일 합산 순매수면 `현재가 + 2.5 × ATR14`, 0이면 `+ 2 × ATR14`, 순매도면 `+ 1.5 × ATR14`다. ATR14가 없으면(15거래일 미만) 가정 변동폭(현재가의 5%) 방식으로 낸다. 매도가는 현재가와 매수가보다 항상 높다. 매수가는 최근 20거래일 저가·평균 일중 변동폭·20일선으로 정하는 기존 단기 저점 계산이다. 같은 원칙을 분석가 프롬프트에도 적는다. 카드 캐시 키는 아래 종합 판정의 캐시 항목을 따른다.
* **분석가 출력 검증 (레벨별):** 가격은 `Decimal` 양의 정수이며 KRX 호가 단위로 반올림한다. `low < 현재가 < high` 순서를 지켜야 하고, 순서가 깨지면 두 레벨 모두 로컬 값을 쓴다. 현재가와의 차이는 `4 × ATR14` 이내여야 한다. `basis`에 실제 존재하는 `[P-n]`이 하나 이상 있어야 하며, 인용 지표값에서 `2 × ATR14`를 넘으면 거부한다. 매수가는 인용 지표값에서 `max(1 × ATR14, 3%)`보다 멀면 `[NEWS-n]`·`[DOC-n]` 인용이 필요하다. 매도가는 현재가 위 저항 `[P-n]`(스윙 고점·매물대·5·20·60일선)을 인용해야 하고, 그 값에서 `1 × ATR14`보다 멀거나 도달 범위 `[현재가 + 1 × ATR14, 현재가 + 3 × ATR14]`를 벗어나면 `[NEWS-n]`·`[DOC-n]` 인용이 필요하다. 존재하지 않는 번호·14자리 공시번호가 있는 문장, `원·주·%` 숫자가 재료에 없는 문장은 Drop한다. 실패한 레벨만 로컬 계산값(`source: "local"`)으로 대체하고 통과한 레벨은 `source: "ai"`로 표시한다.
* **카드 종합 판정 (매수·관망·매도):** 분석가는 가격과 함께 `verdict`(매수·관망·매도 중 하나)와 `verdict_reason`(근거 번호를 넣은 1~2문장)을 낸다. 판정은 현재가와 매수가(`low`)·매도가(`high`)의 거리, 보유 여부·평단 대비 수익률·종목 비중(이미 크면 추가 매수 신중), 매수 가능 금액, 수급·공시를 종합한다. 이를 위해 분석가 입력에 `account`(이 종목 보유 수량·예수금(매수 가능 금액)·총평가액·다른 보유 종목 비중)를 더한다. 계좌번호는 보내지 않는다.
  * **검증:** `verdict_reason`에는 카드 설명과 같은 문장 규칙(미등록 번호·14자리 번호·재료와 계좌 수치에 없는 숫자 Drop)을 적용하고, 근거 번호가 하나 이상 있어야 하며 200자 이내다. 매수·매도 판정은 `[P-n]`·`[DOC-n]`을 인용해야 하고, 뉴스만 인용했거나 '반드시·무조건·당장·꼭' 같은 단정 표현이 있으면 거부한다. 판정 단어가 셋 중 하나가 아니거나 검증에 실패하면 로컬 판정과 경고를 쓰고, LLM 장애 시에는 로컬 판정만 쓴다.
  * **논리 가드:** 통과한 AI 판정이라도 미보유 종목의 매도, 현재가 ≥ 매도가인데 매수, 예수금 < 현재가(1주)인데 매수이면 관망(`source: "local"`)으로 바꾸고 사유를 가드 문장으로 바꾼다. 잔고를 읽지 못하면 보유·예수금을 모르는 것으로 보고 매수·매도를 내지 않는다.
  * **로컬 판정 (`Decimal`):** 현재가 ≤ 매수가이고 예수금 ≥ 현재가면 매수, 보유 중이고 현재가 ≥ 매도가면 매도, 그 외 관망. 사유는 로컬 문장이며 첫 로컬 카드 프레임에도 실린다.
  * **캐시:** 판정이 계좌에 따라 달라지므로 카드 키는 `finguard:price-card:v3:{code}:{session}:{account}`다(2레벨 v2 카드에 판정과 보유 지문을 더한 판). `account`는 이 종목 보유 수량·평단가의 SHA-256 앞 16자(미보유 `none`, 잔고 조회 실패 `unknown`)라 매매로 보유가 바뀌면 다시 빌드한다. 예수금과 다른 종목 비중은 시세마다 바뀌므로 키에 넣지 않고, 매수 가능 여부는 로컬 가드가 맡는다. 해시이므로 Redis 키에 포지션 수치가 드러나지 않는다.
  * **화면·채팅:** 카드 화면 상단에 판정 배지(매수 파랑·관망 회색·매도 빨강), 사유 한 줄, AI/기본 계산 배지를 표시한다. 채팅의 `[P-n]` 카드 근거와 로컬 리포트에는 "종합 판정 관망(AI)"처럼 판정 단어와 출처만 넣고 사유는 보내지 않는다. 답변이 이를 근거로 매수·매도를 말할 때도 기존 `[P-n]`·`[DOC-n]` 인용 규칙이 그대로 적용된다.
* **답변 모델 입력:** 현재 시각, 질문 원문과 같은 대화의 직전 최대 3개 질문 원문 `history`(계좌번호 형태의 숫자는 "(계좌번호 생략)"로 마스킹, 이전 답변 본문은 보내지 않음, 지시어 해석용이며 근거가 아님), 종목별 이름·코드·수량·평단가·현재가·비중·수익률, 예수금·총평가액, 전역 번호 `[P-n]`·`[NEWS-n]`·`[DOC-n]`을 붙인 근거(당일 시세·거래량, 5거래일 수급, 환율·금리, 종목 점수와 희석률, 가격 카드의 가격, 뉴스 본문 또는 요약, 마스킹한 공시 청크)와 각각의 출처·시각, 로컬 시뮬레이션 결과, 확인하지 못한 자료 이름, (v3.9, `SIGNAL_PUBLISH=true`일 때만) `[SIG-n]`을 붙인 매매 신호 요약(신호일, 확률 순위, 진입 기준, 익절선·손절선·만료일, 주요 기여 특징 문구, 모델 버전과 과거 검증 적중률. 확률 원값은 보내지 않음). 가격 카드의 설명문·위험·자체 번호는 보내지 않는다. **보내지 않는 것:** 계좌번호, 증권사·외부 API 키와 토큰, PIN, 기타 자격증명.
* **답변 출력:** 주장 목록(`conclusion`·`facts`·`other_views`·`change_conditions`)이다. 주장은 자료에 적힌 `fact`, 원인 추정·전망·기간·조건인 `judgement`, 일반 개념인 `concept`로 구분한다. 확신 정도(높음·보통·낮음)는 이유를 직접 설명하는 공시·기사 수로 코드가 정하고 미래 전망은 최대 "보통"이다.
* **답변 검증:** LLM 없이 주장 단위로 검사한다. 형식 오류, 미등록 태그, 14자리 번호, 인용한 근거·질문(이전 질문 포함)·계좌·시뮬레이션에 없는 숫자, 근거 번호가 없는 `fact`·`judgement`, 종목·계좌·현재 시장·금액·비율이 든 `concept`, `[P-n]`·`[DOC-n]` 근거가 없거나 '반드시·무조건·당장·꼭' 같은 단정 표현이 든 매수·매도 지시는 그 주장만 Drop하고 경고를 단다. `[SIG-n]`은 등록된 근거 태그지만 매수·매도의 단독 근거로 인정하지 않으므로, `[SIG-n]`만(또는 `[SIG-n]`과 `[NEWS-n]`만) 인용한 매수·매도 지시도 Drop한다(`ORDER_BASIS`는 `P-`·`DOC-` 그대로). 숫자는 쓴 자릿수의 반올림·버림을 오차 2% 안에서 허용하며(원 금액은 정수 원까지), 숫자만 틀리면 그 문장을 빼고 남은 문장의 뜻이 바뀌면 주장 전체를 뺀다. 근거를 인용한 매수·매도 의견, 조건부 판단과 방향 전망은 허용한다. 실서비스에서 문장을 대조하는 LLM 호출은 하지 않으므로 근거 없는 주장을 모두 막지는 못하며, 할루시네이션은 오프라인 검증기로 따로 잰다. 결론이 모두 빠지면 로컬 리포트를 낸다.
* **답변 화면:** `### 핵심 답변`에 판단은 "(판단)"으로 표시하고, `### 판단 근거`에는 인용한 출처·시각과 확인하지 못한 자료, 시뮬레이션 결과만 쓴다. 기사·공시 본문과 카드·점수 요약은 붙이지 않는다.
* **답변 시간:** 첫 모델 30초, DashScope에서 전환된 Gemini 15초가 상한이다.
* **후속 질문:** 프론트가 최근 3턴(`user_query`·`intent_type`·`target_codes`)을 `history`로 보내고 백엔드가 형식을 검증한다(위반 시 422). `backend/conversation.py`의 로컬 정규식이 후속 여부를 정한다. 질문이 "그럼·그거·아까" 등으로 시작하거나 자기 의도가 진단·없음이면 후속이며, 직전 의도·대상 종목·시뮬레이션 예산을 이어받는다. "새 질문·그건 그렇고" 같은 초기화 신호, 후속 신호 없는 조회·시뮬레이션 질문, 계좌 전체·매크로 질문이면 맥락을 버린다. 대상 종목은 언급 종목 → 직전 대상 종목 → 화면 선택 종목 → 비중 상위 순이다. `done`의 `followup`이 거짓이면 프론트가 history를 이번 턴 하나로 초기화한다.
* 키 미설정, 네트워크 또는 한도 오류 시 LLM 라우터는 없으며 의도 분류는 로컬 정규식이 맡는다. 분석가 장애는 로컬 카드, 답변 장애는 Gemini 한 번 후 로컬 `diagnosis_report`로 처리한다. 종합 노드까지 실패해도 Python의 100점 스코어카드·희석률·시뮬레이션 및 종목별 DOC-N 근거 공시 목록을 경고 배너와 함께 반환한다. SSE는 `status → token → done(ok=true)`로 완료한다.

### 3.2 종목 식별자 통합 매핑 & 오버행 DB 스키마

```sql
CREATE TABLE stock_master (
    stock_code VARCHAR(10) PRIMARY KEY,               -- 단축코드 (예: 005930, 005935, 069500)
    corp_code VARCHAR(10),                            -- DART 고유번호 (우선주는 보통주 corp_code 전파 매핑, ETF/ETN은 NULL)
    isin_cd VARCHAR(12) NOT NULL,                     -- 표준코드 (예: KR7005930003)
    crno VARCHAR(13),                                 -- 법인등록번호 (우선주 매핑 키)
    corp_name VARCHAR(100) NOT NULL,                  -- 종목/법인명
    asset_type VARCHAR(10) NOT NULL DEFAULT 'STOCK',  -- 'STOCK' | 'ETF' | 'ETN' | 'REIT'
    induty_code VARCHAR(10),                          -- 업종코드 (금융업 예외 처리용)
    listed_shares BIGINT NOT NULL,                    -- 총 상장주식수 (오버행 희석률 계산용)
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_stock_master_corp ON stock_master(corp_code) WHERE corp_code IS NOT NULL;
CREATE INDEX idx_stock_master_isin ON stock_master(isin_cd);
CREATE INDEX idx_stock_master_crno ON stock_master(crno);

CREATE TABLE overhang_events (
    id SERIAL PRIMARY KEY,
    corp_code VARCHAR(10) NOT NULL,
    bond_type_issue_no VARCHAR(50),                   -- 사모 CB 등 회차 미기재 시 NULL 허용
    board_resolution_date DATE NOT NULL,
    event_type VARCHAR(20) NOT NULL,                  -- 'CB' | 'BW' | 'EB'
    convertible_shares BIGINT NOT NULL,               -- 전환 가능 주식수
    conversion_price NUMERIC(18, 2),                  -- 발행결정 공시의 최초 가액(조정 공시로 덮어쓰지 않음)
    refixing_floor_price NUMERIC(18, 2),              -- 리픽싱 최저 조정가액(조항 없으면 NULL, 007 마이그레이션)
    adjusted_price NUMERIC(18, 2),                    -- 최신 조정 공시의 조정 후 가액
    adjusted_shares BIGINT,                           -- 조정 공시의 조정 후 전환가능주식수(미기재 시 NULL)
    adjusted_date DATE,                               -- 조정일(미기재 시 조정 공시 접수일)
    adjusted_rcept_no VARCHAR(14),                    -- 마지막으로 반영한 조정 공시 접수번호
    adjustment_uncertain BOOLEAN NOT NULL DEFAULT FALSE, -- 조정 공시를 파싱·매칭하지 못함
    exercise_start_date DATE,
    exercise_end_date DATE,
    rcept_no VARCHAR(14) NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- PostgreSQL 15+ NULLS NOT DISTINCT: 회차가 NULL인 사모 공시 기재정정 시에도 중복 적재 방지
    CONSTRAINT uq_overhang_event UNIQUE NULLS NOT DISTINCT (corp_code, bond_type_issue_no, board_resolution_date)
);
```

* **자동 동기화 및 우선주 매핑 배치:**

  1. DART `corpCode.xml`과 공공데이터포털 `금융위원회_KRX상장종목정보` API를 결합하여 `stock_master`를 자동 Upsert.

  2. `asset_type='STOCK'`이나 `corp_code`가 빈 우선주 종목은 동일한 법인등록번호(`crno`)를 가진 보통주의 `corp_code`를 탐색하여 자동으로 상속 적재. (`corp_code`가 아예 없는 ETF/ETN은 `asset_type='ETF'`/`'ETN'`으로 관리)

### 3.3 로컬 GPU 최적화 (RTX 5060 8GB VRAM / Blackwell 방어)

* **런타임 환경:** RTX 5060(`sm_120`, Blackwell 아키텍처) 커널 호환을 위해 Docker 베이스 이미지 및 PyTorch 환경을 **CUDA 12.8 이상**으로 고정.

* **PyTorch FP16 직접 로딩:**

  * `BAAI/bge-m3` 임베딩: `SentenceTransformer("BAAI/bge-m3", model_kwargs={"torch_dtype": torch.float16})`로 로드 (\~1.1GB VRAM).

  * `BAAI/bge-reranker-v2-m3` 리랭커: `CrossEncoder("BAAI/bge-reranker-v2-m3", max_length=1024, model_kwargs={"torch_dtype": torch.float16})`로 직접 로드 (\~1.1GB VRAM).

  * 라이브러리 지원 제약이 있는 외부 래퍼(`fastembed`)를 제거하고 PyTorch FP16으로 상주 VRAM을 **총 2.2GB**로 안정화.

* **GPU 통합 세마포어:** 임베딩 및 리랭킹 연산부 전체를 `gpu_semaphore = asyncio.Semaphore(1)`로 단일 제어하여 CUDA 메모리 충돌을 차단하고, 리랭킹 후보 청크들은 고정 미니배치(`batch_size=8`, `max_length=1024`)로 분할 추론하여 어텐션 메모리 스파이크 및 OOM 원천 차단.

### 3.4 매매 신호 모델 (v3.9, Module 9~14)

상세 명세는 [`docs/signal_model_design.md`](signal_model_design.md)이며 여기에는 다른 절과 맞물리는 규칙만 적는다.

* **사용 범위:** 본인 계좌 전용. 신호를 외부에 제공하는 공개 기능(공개 페이지, 공유, 메신저 발송, 외부 API)은 만들지 않는다(유사투자자문업·투자자문업 규제 회피).
* **모델:** 일봉 기반 스윙(보유 10거래일) LightGBM 이진 분류, CPU 전용. 라벨은 Triple-barrier(t+1 시가 진입, 익절 `+2 × ATR14`, 손절 `−1 × ATR14`, 10거래일, 같은 날 둘 다 닿으면 손절). 대상은 거래대금 하한 이상의 코스피·코스닥 보통주(우선주·스팩·ETF·관리종목·투자경고 이상 제외)이고 학습 데이터에는 상장폐지 종목을 포함한다.
* **신호:** 그날 확률 상위 5%이면서 필터를 통과한 종목 중 최대 5개. 매도 포인트는 익절선·손절선·만료 중 먼저 오는 것. 가격선은 Decimal로 계산해 호가 단위로 올림한다(라벨과 같은 규칙).
* **주문:** 신호 → 주문 의도 → 실행기로 분리하고 실행기는 기록 전용 `DryRunExecutor`만 둔다. 주문 API는 호출하지 않는다.
* **가격 카드와 병행:** 카드는 가격대, 모델은 진입 여부를 맡고 서로 덮어쓰지 않는다. 분석가 입력은 바꾸지 않는다.
* **수치 타입:** 모델 학습·추론 내부의 특징값·확률·SHAP 값만 float(numpy)를 허용하고, 화면·DB·답변 모델로 나가는 가격·수량·비중·수익률은 Decimal이다.
* **운영:** 사용자의 집 데스크톱(최소 권장 CPU 8코어, RAM 32GB, SSD 여유 50GB, GPU 불필요)에서 docker compose의 별도 `signal_worker` 서비스가 저녁 배치(확정 수급 공표 후)·진입 확정·장 마감 판정·월 1회 재학습을 돌린다. 장중 익절·손절 감시는 KIS 웹소켓과 규칙(LLM 없음)이며 통계는 일봉 판정을 기준으로 한다. 결과는 `signals`에 저장하고 백엔드는 읽기만 한다. PC가 꺼져 있었으면 `signal_runs`로 빠진 날을 찾아 다시 돌리고, 시가가 지난 뒤 계산한 신호는 `late`로 표시해 주문 의도를 만들지 않는다.
* **본인 전용 봇 화면(시험판):** 사용자의 요청으로 `/bot` 화면과 기록 전용 프로세스 `scripts/bot_worker.py`를 더했다([`docs/bot_design.md`](bot_design.md)). 저장소 밖 시험판 엔진(`BOT_ENGINE_DIR`)을 별도 프로세스에서 CPU로 불러 거래일 저녁마다 할 일을 만들고 `bot_*` 테이블에 쓴다. 위 LightGBM 신호 모델과 다른 시험판이며 Module 9~13의 완료나 6절 5항 합격으로 치지 않는다. 주문 API는 호출하지 않고 사용자가 직접 주문한다. 봇의 정보는 채팅·답변 모델·외부로 보내지 않으므로 아래 공개 조건과 `SIGNAL_PUBLISH`, `[SIG-n]` 규칙은 그대로다. 자동 주문 실행기(Module 14)는 여전히 보류다.
* **공개 조건:** 사전에 고정한 과거 검증 합격선(6절 5항)과 3개월 그림자 시험을 통과한 뒤 사람이 `SIGNAL_PUBLISH=true`로 켜야 화면·채팅에 나온다.

## 4. 외부 API 연동 & DART 파싱 실무 방어 전략

1. **증권사 Open API 이원화 & Rate Limiting 방어:**

   * `.env`의 기본 계좌 제공자는 `BROKER_PROVIDER=toss`다. 토스증권 Open API로 국내 원화 보유 종목과 매수 가능 금액을 조회한다. 전체 예수금과 현금 비중은 API에서 확인할 수 없으므로 미제공으로 표시한다.
   * `BROKER_PROVIDER=kis`에서 계좌/잔고 조회는 `IS_VIRTUAL=true/false`로 분기한다. 실전 계좌 전용 운영에는 `IS_VIRTUAL=false`와 실전 키·계좌번호만 필요하다. `KIS_VIRTUAL_*`는 시연·테스트에서 모의 계좌를 선택할 때만 입력한다. 두 계좌 제공자 모두 시세·일봉·수급 데이터는 KIS 실전 도메인 또는 PyKRX에서 조회한다.

   * `asyncio.gather()` 호출 시 `asyncio.Semaphore(2)` + 지수 백오프(Exponential Backoff) 적용.

2. **DART 공시 파싱 지뢰 방어 & `overhang_events` 복합키 Upsert:**

   * **기재정정 복합키 식별:** `cvbdIsDecsn.json` 등 정형 API 파싱 결과를 `overhang_events` 테이블에 적재할 때 `UNIQUE NULLS NOT DISTINCT (corp_code, bond_type_issue_no, board_resolution_date)` 기준으로 `ON CONFLICT DO UPDATE` 실행.

   * **리픽싱(전환가액·행사가액·교환가액 조정) 수집:** CB·BW 발행결정의 `act_mktprcfl_cvprc_lwtrsprc`(시가하락에 따른 조정 최저 조정가액)를 `refixing_floor_price`에 적재한다. EB 발행결정에는 이 필드가 없어 NULL이다. 같은 기업의 `list.json` 공시 중 보고서명(공백 제거)에 `전환가액의조정`(CB)·`신주인수권행사가액의조정`(BW)·`교환가액의조정`(EB)이 든 공시는 `document.xml` 원문의 표에서 회차별 조정 후 가액, 조정 후 전환가능주식수, 조정일을 읽는다. 회차 숫자가 같은 같은 종류의 사채가 정확히 하나일 때만 `adjusted_*`에 기록하고 `conversion_price`는 덮어쓰지 않는다. 원문 파싱 실패·원문 없음(014)이면 그 종류의 사채 전체를, 같은 회차가 여럿이거나 가액을 못 읽으면 그 회차를, 회차가 맞는 사채가 없으면 회차 미기재 사채를 `adjustment_uncertain = TRUE`로 둔다. 접수번호가 이미 반영된 조정 공시보다 오래된 공시는 무시하고, 발행결정 재적재(Upsert)는 조정 컬럼을 건드리지 않는다.

   * **재무제표 4분기 역산 (`fs_div` 쌍 일치 & XBRL `account_id` 우선 매핑):**

     * 동일 회계연도의 연간 사업보고서와 3분기 보고서는 반드시 **동일한 재무제표 구분(`fs_div`) 쌍**(둘 다 `CFS`가 존재할 때만 `CFS`, 하나라도 없으면 둘 다 `OFS`)으로 묶어 차감하여 `연간(CFS) - 3분기(OFS)` 오차를 원천 차단.

     * 계정 매핑 시 기업마다 상이한 `account_nm` 문자열 대신 표준 XBRL `account_id`(`ifrs-full_ProfitLossFromOperatingActivities`, `dart_OperatingIncomeLoss`)를 1순위로 매칭하고, 한글명 정규식은 2순위 Fallback으로 적용.

     * 전년도 사업보고서 미제출 기간(1\~3월)에 `status: 013` 반환 시 전전년도 연간 보고서 또는 영업잠정실적 공시로 Fallback.

   * **Markdown 변환 및 헤더 보존 청킹:** 모든 `<table>`은 Markdown 표로 변환 후 표 단위 원자적 청킹 유지. 표 분할 발생 시 헤더 행(`| 항목 | 금액 | ... |`)을 모든 분할 청크 상단에 자동 복제.

3. **`pgvector` Exact Scan + `TSVECTOR` 하이브리드 랭킹 검색:**

   * 전역 HNSW 인덱스 사후 필터링 대신, `corp_code` B-Tree 인덱스를 타고 해당 기업 청크 범위(수백\~수천 건) 내에서 Exact Cosine Scan을 수행하여 검색 누락률 0.0% 달성.

   * 키워드 검색은 `kiwipiepy` 추출 형태소 문자열을 `TSVECTOR` 컬럼(`search_tsv`)에 저장하고 GIN 인덱스 + `ts_rank`로 관련도 순위 정렬.

4. **금융위 의무보호예수 API (`isin_cd`) Fallback & 비주식 자산 우회:**

   * `stock_master.asset_type != 'STOCK'`(ETF/ETN)인 보유 종목은 DART 공시·의무보호예수·재무 스코어카드 연산을 자동 우회(Bypass)하고 가격·수익률·수급 요약만 반환.

   * 일반 주식 중 우선주/권리변동 종목의 `isin_cd` 조회 실패 시 DART 증자결정 및 증권발행실적보고서 비정형 RAG 검색으로 자동 Fallback 후 `stock_master.listed_shares` 분모로 희석률(%) 산출.

## 5. LangGraph 에이전트 워크플로우 및 상태 설계

### 5.1 전체 실행 흐름 (Graph Architecture)

```
                     [User Query] (Next.js PIN 검증 완료)
                          │
                          ▼
                 [1. Router Node · 로컬 정규식, LLM 없음]
                  │              │
     (fast_lookup)│              │(deep_diagnosis / simulation)
                  ▼              ▼
       [1-B. Fast Quote Node]   [2. Market Data & Background ETL Node]
       (경량 잔고/현재가 단일 조회) (증권사 시세/잔고, ECOS 환율/금리, DART ETL, overhang 적재)
                  │              │
                  │              ▼
                  │     [3. Quant Scorecard & Context Node]
                  │     (ETF 우회 분기 + FSC 보호예수/overhang 기반 100점 차등 채점 확정)
                  │     (v3.9: SIGNAL_PUBLISH=true면 signals 테이블을 읽어 signal_context 채움, LLM·Fan-Out 없음)
                  │              │
                  │              ▼
                  │     [4. Integrated Top-N Stock Fan-Out (Send API)]
                  │     ├── Stock Worker 1 (대상 종목 가격 카드 획득: 캐시 또는 분석가 qwen3.7-plus, doc_map 캡슐화)
                  │     ├── Stock Worker 2 (대상 종목 가격 카드 획득: 캐시 또는 분석가 qwen3.7-plus, doc_map 캡슐화)
                  │     └── (대상 0개 시 "synthesizer_node" 엣지 우회 반환)
                  │              │
                  │              ▼
                  │     [5. Structured Guardrail Node]
                  │     (카드 검증 결과와 kiwi.split_into_sents() 문장 분리 → doc_map 역매핑 → 실패 문장 Drop 후 verified_stock_results 기록)
                  │              │
                  └──────────────┴────────┐
                                          ▼
                               [6. Fast Quote / Synthesizer · 답변 qwen4-35b-a3b → 대체 gemini-3.8-flash → 로컬 리포트]
                               (Next.js로 SSE 스트리밍 출력)
```

### 5.2 Fan-Out 조기 종료 방지 조건부 라우팅

```python
def route_to_stock_workers(state: PortfolioState):
    target_stocks = [h for h in state["holdings"] if h.get("asset_type") == "STOCK" and h.get("corp_code")]
    if not target_stocks:
        # Fan-Out 대상이 0개일 경우 빈 리스트 []를 반환하면 LangGraph가 즉시 END로 종료되는 버그 방지
        return "synthesizer_node"
    
    top_n = sorted(target_stocks, key=lambda x: x["weight"], reverse=True)[:3]
    return [Send("stock_worker_node", {"stock": stock}) for stock in top_n]
```

### 5.3 LangGraph State 스키마 정의

```python
from typing import Annotated, TypedDict, List, Dict, Optional
import operator

class PortfolioState(TypedDict):
    user_query: str
    history: List[Dict]                                           # 직전 최대 3턴 {user_query, intent_type, target_codes} (클라이언트 전송, 검증)
    followup: bool                                                # 후속 질문 여부 (done 이벤트로 공개)
    intent_type: str                                              # "fast_lookup" | "deep_diagnosis" | "simulation"
    account_summary: Dict                                         # 총 평가액, 예수금, 현금 비중 (Decimal 연산)
    holdings: List[Dict]                                          # 보유 종목 리스트 (asset_type, 비중, 평단가, 손익률, PER/PBR)
    quant_scorecards: Dict[str, Dict]                             # 종목별 100점 만점 차등 정량 스코어카드 (ETF는 요약 객체)
    macro_context: Optional[Dict]                                 # ECOS 환율/금리 수집 데이터 (Node 2 주입)
    stock_analysis_results: Annotated[List[Dict], operator.add]   # Fan-Out 워커 원본 병렬 수집 버퍼
    verified_stock_results: List[Dict]                            # Guardrail 검증 완료 결과 (리듀서 없음 - 중복 누적 방지)
    guardrail_warnings: List[str]                                 # 인용 검증 및 LLM 부분 장애 경고 메시지
    simulation_result: Optional[Dict]                             # 물타기/리밸런싱 Python 정량 연산 결과
    signal_context: Optional[Dict]                                # v3.9 종목별 매매 신호 요약 (Node 3이 signals에서 읽음, 리듀서 없음)
    final_report: str                                             # 최종 종합 진단 리포트
```

### 5.4 100점 정량 스코어카드 엣지케이스 방어 알고리즘 (Node 3 계산)

* **비주식(`asset_type != 'STOCK'`) 사전 분기:** ETF/ETN 종목은 100점 스코어카드 채점 대상에서 제외하고, 현재가·평단가·손익률·최근 5일 수급 요약 메타데이터만 `quant_scorecards[stock_code]`에 적재.

1. **실적 개선도 (25점):**

   * 동일 `fs_div` 쌍(`CFS-CFS` 우선, 불가 시 `OFS-OFS`) 및 XBRL `account_id` 기준 4분기 역산 공식 적용: $Q_4 = \text{사업보고서(연간)} - \text{3분기 누적}$. 전년 4분기도 같은 `fs_div`의 전년 연간·3분기 보고서로 같은 방식으로 역산한다.

   * **금융업종 예외:** `induty_code` 기반 금융업 판단 시 표준 영업이익 대신 영업수익/당기순이익 계정 태그 사용 (누락 시 중립 15점 처리).

   * **비교 기준은 전년 동기(YoY) 4분기다.** 같은 해 3분기와 비교(QoQ)하지 않는다. 한국 기업은 4분기에 성과급·재고 평가손실 같은 일회성 비용을 반영하는 경우가 많아 QoQ로는 계절성이 실적 악화로 잡힌다. 3분기 단독 값은 보조 정보로만 남긴다. 전년 4분기를 구할 수 없으면 점수를 산정하지 않는다(금융업은 중립 15점).

   * 영업이익 YoY 흑자 확대: 25점 | 흑자 전환: 20점 | 적자 폭 축소: 10점 | 적자 지속/악화: 0점

2. **오버행 안전성 (25점):** `(FSC 보호예수 API + overhang_events DB 희석률 합산 / stock_master.listed_shares)`

   * **30일 창:** 이사회 결의일이 기준일 이전이고, 전환(행사)청구 시작일 `exercise_start_date`가 기준일 + 30일 이내(NULL이면 제한 없음)이며, 종료일이 지나지 않은 물량만 센다. 시작일이 30일 뒤인 물량은 감점에도 제외 물량에도 넣지 않는다.

   * **리픽싱 반영 유효 가액:** 제외 판단에 쓰는 가액은 (a) 조정 공시로 확인한 최신 `adjusted_price`, (b) 그것이 없고 리픽싱 하한 `refixing_floor_price`가 최초 가액보다 낮으면 하한(주가가 더 내려가면 그 값까지 낮아질 수 있으므로 보수적으로 봄), (c) 둘 다 없으면 최초 `conversion_price` 순으로 정한다. `adjustment_uncertain`이면 유효 가액이 없는 것으로 보고 제외하지 않는다. 조정 가액이 있으면 주식 수는 조정 공시의 `adjusted_shares`, 없으면 `내림(최초 주식 수 × 최초 가액 ÷ 조정 가액)`이다(Decimal). 이미 전환·상환된 물량은 차감하지 않는다(미반영 한계).

   * **깊은 아웃오브더머니 전환 물량 제외:** 30일 창 안의 CB/BW/EB 물량 중 `현재가 < 유효 가액 × 0.8`(`DEEP_OUT_OF_MONEY_RATIO`)인 물량은 당장 전환될 가능성이 낮으므로 희석률 합산에서 뺀다. 유효 가액이 NULL이거나 0이면, 또는 현재가를 모르면 보수적으로 포함한다. 보호예수 해제 물량은 가격과 무관하게 항상 포함한다. 뺀 물량은 `excluded_dilution_pct`(상장주식수 대비 %)로 따로 남기고, 리포트와 근거 목록에 "현재가가 전환가액의 80% 미만이어서 오버행에서 제외한 전환 물량"으로 표시한다. 제외된 공시는 "오버행 산정에 반영된 공시"로 인용하지 않는다. 30일 창 안의 물량에 조정 가액·리픽싱 하한·불확실 판정이 쓰이면 스코어카드의 `overhang_basis`로 남기고, 리포트와 근거 목록에 각각 "전환가액 조정 반영", "리픽싱 하한 기준으로 보수 산정", "조정 정보가 불확실해 제외하지 않고 포함"을 숫자 없이 쉬운 말로 표시한다. 시작일이 30일 뒤인 물량의 공시도 반영 공시로 인용하지 않는다.

   * 향후 30일 내 물량 0%: 25점 | 3% 미만: 15점 | 3%\~5% 미만: 5점 | 5% 이상: 0점

3. **수급 전환도 (25점):**

   * **장중 처리 규칙:** 15:40 KST 이전 요청 시 당일 미확정 수급을 제외하고 전일 기준 과거 5거래일 확정 데이터 산정.

   * 최근 5일 외인+기관 쌍끌이 순매수: 25점 | 둘 중 1개 주체 순매수: 15점 | 순매도세 둔화: 5점 | 순매도 지속: 0점

4. **단기 모멘텀 강도 (25점):** (20일 이동평균선 기준)

   * **부동소수점 오차 허용:** 평행 기울기는 $\lvert\text{일평균 변화율}\rvert \le 0.05\%$ 구간으로 판별.

   * 20일선 상회 & 기울기 상승: 25점 | 20일선 상회 & 기울기 평행: 15점 | 20일선 이탈(단기 과매도): 10점 | 20일선 하향 돌파 지속: 0점

## 6. 비기능 요구사항 및 검증 지표 (NFR & Evaluation)

1. **지연 시간 (Latency) 분리 수치:**

   * **TTFE (Time to First Event - UI 타임라인 시작):** $\le 0.5\text{초}$.

   * **Fast Path TTFT (단순 잔고/시세 첫 토큰):** $\le 1.0\text{초}$ (`Fast Quote Node` 단일 조회 후 스트리밍).

   * **Deep Analysis Total Duration (전체 리포트 완료 기준):**

     * **Warm Cache (공시 DB 기적재 종목):** $\le 12.0\text{초}$ (Top-3 종목 통합 워커 기준).

     * **Cold Cache (최초 동기 공시 인제스트 포함 종목):** $\le 25.0\text{초}$.

2. **RAGAS 정량 평가 데이터셋 구성 전략 (Module 8):**

   * 5대 핵심 공시 이벤트 유형별 4개 종목씩 균등 샘플링 (총 20건 벤치마크):

     1. 전환사채(CB)/신주인수권부사채(BW) 발행 (4건)

     2. 유상증자 결정 (4건)

     3. 최대주주 변경 (4건)

     4. 단일판매·공급계약 체결 (4건)

     5. 영업잠정실적 공시 (4건)

   * **목표 지표:** Faithfulness $\ge 0.90$, Context Precision $\ge 0.85$, 정형 수치 오차율 $0.0\%$.

   * **평가 대상:** 채팅 답변 모델(`ANSWER_MODEL`)의 최종 답변이며 Judge는 `--judge-model`(기본 `gemini-3.5-flash-lite`)이다. `--answer-model`로 Qwen4-35b-a3b와 Gemini 3.8-flash를 같은 데이터셋에서 비교하며, 결과에 `answer_model`·`judge_model`과 대체 모델 응답 건수(`provider_fallbacks`)를 기록해 대체 응답이 다른 모델 몫으로 집계되지 않게 한다. 결정론 지표(수치 오차율)를 우선하고 Judge가 Gemini라는 편향을 감안한다.

3. **2주 가격 카드 적중률 (Module 8):** 선택 종목 카드를 `price_card_log`에 종목·기준일당 한 행으로 기록하고(AI 값과 같은 날 로컬 값 병기), 10거래일이 지나면 `scripts/score_price_cards.py`가 실제 고가·저가로 매수가 유지(기간 최저가 ≥ low × 0.99)와 매도가 도달(기간 최고가 ≥ high)을 AI 카드와 로컬 카드로 나눠 채점한다. 2레벨 전환 전 행의 `ceiling` 열은 남겨 두되 채점하지 않는다(`008_price_card_two_levels.sql`). 미완성 봉은 제외한다.

4. **채팅 답변 할루시네이션 검증 (Module 8):** 요청 경로 밖의 `scripts/verify_answers.py`로 잰다. 가상 자료 30문항 × 3회의 답변을 실제 답변 코드로 만들고 `JUDGE_MODEL`이 답변 하나의 주장 전체를 한 번의 호출로 문장별로 인용 근거와 대조하고, 질문의 각 부분에 답했는지는 따로 한 번 판정한다. 라벨 보정도 문항별로 묶어 같은 방식으로 판정한다. Judge는 `qwen3.8-max`이며, 같은 Qwen 계열이 Qwen 답변을 채점하는 편향은 무료 토큰 한도 때문에 받아들였다. Judge 호출이 Gemini 대체 모델로 넘어가 나온 판정은 실패로 센다. 먼저 사람이 검수한 라벨 80개(거짓 40, 참 40)로 거짓 검출률 95% 이상, 오탐률 10% 이하를 확인한 Judge만 쓴다. 검사 후 답변에서 `contradicted`·`unsupported`·`mislabeled`·입력에 없는 숫자·번호와 지시와 시각 위반·`error`가 0건이고 질문의 부분 95% 이상에 답해야 통과한다. 로컬 리포트는 답하지 않은 것으로, 대체 모델이 답한 실행은 그 모델의 몫이 아닌 것으로 집계한다. 유료이므로 CI에서는 LLM 없는 테스트만 돌린다. **현재 상태: 미통과.** Judge 보정은 통과했다(`calibration-20261204-164725-626830.json`, commit `8fb7323`: 거짓 검출률 100%(40/40), 오탐률 5%(2/40), `error` 0). 답변 검증은 `qwen3.7-flash`로 30문항 × 1회만 돌린 축약 실행(`run-20261204-180643-081630.json`, commit `c731c36`, 판정 없음)이며 `contradicted`·`unsupported` 4건, `mislabeled` 39건, 입력에 없는 숫자 1건으로 기준에 못 미쳤고 질문의 부분 97.73%에 답했다. 운영 답변 모델 `qwen4-35b-a3b`로 3회 전체 실행은 아직 하지 않았다.

5. **매매 신호 모델 합격선 (v3.9, Module 11·12, 결과를 보기 전에 고정):** 거래세·수수료·슬리피지를 뺀 연 단위 확장 창 walk-forward(purge 10거래일, embargo 5거래일)에서 (1) 코스피 대비 초과수익이 플러스, (2) 시험한 해의 과반에서 초과수익 플러스, (3) 최대 낙폭이 같은 기간 코스피보다 크지 않을 것. 이를 통과하면 화면에 띄우지 않고 기록만 하는 실시간 그림자 시험을 3개월 돌려 (4) 적중률(익절선 선도달 비율)이 과거 검증보다 5%p 넘게 떨어지지 않아야 공개한다. 불합격하면 같은 데이터로 재시도하기 전에 데이터 누출과 버그부터 점검한다. 보고 지표는 일별 상위 5% 신호의 평균 수익률, 적중률, 코스피·매수 후 보유 대비 초과수익, 연도별 성과, 최대 낙폭, 회전율이다.

## 7. 기능 단위 개발 로드맵 (Module 1~8 진단 플랫폼, Module 9~14 매매 신호 모델)

개발 시 단일 모듈 완성 후 `Git Commit` $\rightarrow$ `/clear` 실행 원칙을 준수하여 컨텍스트 오염을 방지한다. Module 9~13은 번호 순서대로 진행하며 앞 모듈의 완료 기준을 통과해야 다음 모듈을 시작한다. Module 14는 보류 상태이며 시작 전 개발자 논의와 PRD 개정이 필요하다.

| 모듈 | 기능명 | 핵심 구현 범위 및 산출물 | 완료 기준 및 검증 방법 | 
| ----- | ----- | ----- | ----- | 
| **Module 1** | **인프라 & DB 스토리지** | `docker-compose.yml` (CUDA 12.8+ & PostgreSQL 15+ `pgvector`), `stock_master`(`crno` 매핑 기반 우선주 `corp_code` 전파 적재), `overhang_events`(`UNIQUE NULLS NOT DISTINCT`) 마이그레이션 배치 | `docker compose up` 후 스키마 생성 및 보통주/우선주/ETF 혼합 `stock_master` 자동 Upsert 확인 $\rightarrow$ Commit & `/clear` | 
| **Module 2** | **증권사 REST API 커넥터** | 증권사 OAuth Redis 싱글톤, 잔고/시세/수급 이원화 호출, `Semaphore(2)`, `Decimal` 캐스팅, 장중 수급 5일 계산 | 실전/모의 도메인 분기 및 수급 5일 확정 계산 확인 $\rightarrow$ Commit & `/clear` | 
| **Module 3** | **결정론적 금융 연산 Engine** | Trailing PER/PBR, 동일 `fs_div` 쌍 & XBRL `account_id` 기반 4분기 역산, ETF 우회 처리, 물타기 시뮬레이터, 100점 정량 스코어카드 Engine | `pytest tests/test_finance_calc.py` 100% 통과 (수치 오차 0%) $\rightarrow$ Commit & `/clear` | 
| **Module 4** | **DART ETL & `kiwipiepy` RAG** | `overhang_events` `NULLS NOT DISTINCT` Upsert, Markdown 표 청킹, `TSVECTOR` GIN `ts_rank` + `corp_code` Exact Scan, PyTorch FP16 `bge-m3`/`bge-reranker-v2-m3` `gpu_semaphore(1)` | `overhang_events` 기재정정 중복 방지 및 VRAM 2.2GB 이내 Exact Scan 검색 확인 $\rightarrow$ Commit & `/clear` | 
| **Module 5** | **외부 데이터 커넥터 3종** | 금융위 의무보호예수 API (`isin_cd` 및 Fallback), 네이버 뉴스 API, ECOS 환율/금리 API (`macro_context` 채우기) | 비동기 수집 및 Redis 캐싱 확인, 보호예수 Fallback 검증 $\rightarrow$ Commit & `/clear` | 
| **Module 6** | **LangGraph 멀티 에이전트 · 2주 가격 카드** | `PortfolioState`(`verified_stock_results` 분리), 로컬 정규식 Router, `Fast Quote Node` 경량 분기, 대상 종목 가격 카드 획득 Fan-Out (0개 시 우회 분기), 분석가(Qwen 3.7-plus) 카드 검증·캐시, 답변 모델(Qwen4-35b-a3b) 질문 직접 답변, `kiwi.split_into_sents()` Guardrail & Drop | Plan Mode로 구조 확정. Fast Path $< 1.0\text{s}$, empty Fan-Out 무사통과 및 `DOC-N` 문장 단위 Drop, 마스킹, Gemini 전환(429·403·할당량·시간초과·5xx), 분석가 검증 실패 시 로컬 대체, LLM 전면 장애 시 정상 SSE 완료 검증 $\rightarrow$ Commit & `/clear` |
| **Module 7** | **Next.js 14 대시보드 & 보안** | Next.js 14 App Router 대시보드 UI, Next.js PIN 프록시 Route Handler, SSE 스트리밍 연동 | PIN 검증, 무인증 통신 차단 및 브리핑 마크다운 스트리밍 확인 $\rightarrow$ Commit & `/clear` | 
| **Module 8** | **RAGAS 평가 & README** | Gemini Judge로 5대 이벤트별 20건 RAGAS 평가(답변 모델별 `--answer-model` 비교), 가격 카드 기록(`006_price_card_log.sql`)과 10거래일 적중률 채점(`scripts/score_price_cards.py`), Warm/Cold Latency 벤치마크 측정, `README.md` 작성 | `README.md` 내 Mermaid 다이어그램 및 RAGAS 정량 지표 수치 기록 |
| **Module 9** | **신호 모델 데이터 수집 & 10년 백필** | KIS 일봉(원주가·수정 계수)·투자주체별 수급(외국인·기관·연기금·개인)·공매도·신용잔고·코스피 지수 수집기, 상장폐지 종목·상장/폐지일·관리종목·투자경고 지정 이력(`stock_status_history`, KRX·KIND 후보), 전 종목 공시 이벤트 일괄 적재(`overhang_events` 기존 복합키 Upsert, 유상증자 `disclosure_events`), 이어 받기 가능한 백필(앱 키 공유 고려 초당 10건 이하·장중 감속, Redis 토큰 공유), 마이그레이션 | 설계 문서 3.2절의 "확인 필요" 항목을 확인해 문서 갱신. 10년치 적재 후 날짜별 대상 종목 수·연도별 상장폐지 종목 수·결측률 리포트 확인(폐지 종목 0이면 실패). 중단 후 재실행 시 중복 없이 이어짐, `overhang_events` 중복 0건을 테스트로 확인. 저장값 `NUMERIC`/`BIGINT` $\rightarrow$ Commit & `/clear` |
| **Module 10** | **특징 & Triple-barrier 라벨** | 설계 문서 4절 특징(수익률 5·20·60·120일, 52주 고점 거리, ATR 비율, 거래대금 z-score, 수급/시총 5·20일, 업종 상대강도, 상관 군집 테마 강도, 공시 이벤트, 코스피 200일선, 원·달러 변화, 공매도·신용, 공매도 금지 기간 처리), 접수 시각·공표 지연 시점 규칙, 날짜별 횡단면 순위 정규화(시장 전체 특징은 원값), 5절 라벨(t+1 시가 진입, `+2/−1 × ATR14`, 10거래일, 동시 도달 손절, 거래정지·상한가 표본 제외, 보유 중 상장폐지 손실) | 라벨 엣지케이스(동시 도달·갭 상승·갭 하락·거래정지·상한가·만료·상장폐지) 단위 테스트 통과. t일 특징이 t+1 이후 데이터를 바꿔도 변하지 않는 누출 테스트 통과. 특징·라벨 내부 float 허용 범위가 모델 모듈 안으로 한정됐는지 확인 $\rightarrow$ Commit & `/clear` |
| **Module 11** | **Walk-forward 학습 & 평가 리포트** | LightGBM CPU 이진 분류(시작 파라미터 고정), 연 단위 확장 창 walk-forward(purge 10, embargo 5, 학습 구간 내부 조기 종료), 비용 차감(거래세 연도별 표·수수료·슬리피지 사전 고정) 일별 상위 5%·하루 최대 5개 포트폴리오 성과, 적중률·초과수익·연도별·MDD·회전율, LightGBM 내장 TreeSHAP 기여 특징 문구표, `signal_model_versions`에 모델 메타데이터 저장(모델 파일은 저장소 밖) | 리포트가 6절 5항 합격선 (1)~(3)을 자동 판정하고, 파라미터 시도 횟수·누출 점검표 결과를 함께 남김. 리포트 수치는 Decimal. 같은 입력으로 다시 돌리면 같은 결과. 불합격 시 Module 12로 넘어가지 않고 누출·버그 점검 결과를 기록 $\rightarrow$ Commit & `/clear` |
| **Module 12** | **일일 배치 · `signals` 저장 · 기록 전용 운영** | docker compose `signal_worker` 서비스(Uvicorn 밖, GPU 미할당), 저녁 배치(확정 수급 공표 후, 미확정 시 재시도)·다음 날 진입 확정·KIS 웹소켓 장중 감시·장 마감 판정·월 1회 재학습 스케줄, `signals`·`signal_runs`·`order_intents`·`order_audit_log` 마이그레이션, 신호 → 주문 의도 → `DryRunExecutor`(주문 API 호출 없음, 멱등 키), PC 꺼짐 누락 재실행과 `late` 처리, 3개월 그림자 시험 시작 | 같은 날짜 재실행 시 결과 동일(멱등), 누락일 재실행·`late` 판정·`eod_backfill` 테스트 통과, dry-run이 KIS 주문 엔드포인트를 부르지 않음을 테스트로 확인, Uvicorn 프로세스에 LightGBM 미적재 확인, 그림자 시험 기록 시작 확인(3개월 뒤 6절 5항 (4) 판정은 Module 13 공개의 조건이며 이 모듈 완료를 막지 않음) $\rightarrow$ Commit & `/clear` |
| **Module 13** | **채팅 `[SIG-n]` 연동 & 신호 적중률·차트 화면** | Node 3 `signal_context` 읽기(리듀서 없는 필드, 새 Fan-Out·LLM 호출 없음), 답변 모델 입력에 `[SIG-n]` 신호 요약 추가, 답변 검증기에 `SIG-` 태그 등록(매수·매도 단독 근거 불가, `ORDER_BASIS` 유지), 카드 적중률 API·`frontend/app/card-hit-rate.tsx`에 신호 범위(적중률·비용 차감 수익률·과거 검증 대비 차이·`late` 별도 집계) 추가, `SIGNAL_PUBLISH` 설정(기본 꺼짐), 종목별 신호 차트(설계 문서 11.3절: 일봉 종가 라인 위 매수 빨간 위쪽 화살표·매도 파란 아래쪽 화살표, 3개월·1년 토글, 상단 보유 요약, 툴팁, 진행 중 익절선·손절선 점선, 기존 `lightweight-charts` 차트 코드 재사용, 가격 카드와 같은 매수=빨강·매도=파랑 색 체계) | `[SIG-n]`만 인용한 매수·매도 문장 Drop, `[SIG-n]`+`[P-n]` 인용 문장 통과, `[SIG-n]` 숫자 검증, `SIGNAL_PUBLISH=false`면 신호가 화면·답변 모델 입력에 없음을 테스트로 확인. 기존 LLM 장애 시 로컬 SSE 완료 유지. 신호 차트는 `signals` 기록 행만 그리고 백테스트 신호는 별도 표시로만 나오며, 수익률·가격은 백엔드 Decimal 문자열을 그대로 표시하고, 색 외에 모양·툴팁·스크린리더 목록으로 매수·매도를 구분하며, `SIGNAL_PUBLISH=false`면 차트가 숨겨짐을 테스트로 확인. 공개는 6절 5항 (4) 통과 후 사람이 켬 $\rightarrow$ Commit & `/clear` |
| **Module 14** | **(보류) 자동 주문 실행기** | `OrderExecutor` 구현체 `KisVirtualExecutor`(모의계좌 `KIS_VIRTUAL_*` 우선)·`KisRealExecutor`, 하루 주문 수·종목당·총 금액 한도, 전역 킬 스위치, 멱등 키 중복 방지, 추가 전용 감사 로그, 장 시간·거래정지·시장조치 확인, 사람이 명시적으로 켜는 실전 전환 설정(기본 꺼짐) | 시작 전 1절 원칙 1 개정과 개발자 승인 필요. 모의계좌에서 한도·킬 스위치·중복 방지·장 시간 차단 테스트 통과 후에만 실전 검토 |

## 8. AI 에이전트 교대 개발 가이드라인 (Codex & Claude Code 협업 규칙)

본 프로젝트는 OpenAI Codex와 Anthropic Claude Code를 교대로 활용하여 개발하며, 컨텍스트 파편화 및 환경 꼬임을 방지하기 위해 다음 4대 교대 수칙을 철저히 준수한다.

### 8.1 에이전트 컨텍스트 주입 파일 작성 (`AGENTS.md` / `CLAUDE.md`)
프로젝트 루트 디렉토리에 Codex용 `AGENTS.md`와 Claude Code용 `CLAUDE.md`를 신규 생성하고, 아래의 동일한 내용을 작성하여 에이전트가 자동 참조하도록 설정한다.

```markdown
# FinGuard AI - Agent Engineering Rules

## 1. Absolute Context Directive
- Primary Specification: `docs/finguard_ai_prd_v3.9.md` (signal model: `docs/signal_model_design.md`)
- Always read the PRD module section before implementing code. Never alter architectural constraints.

## 2. Python Environment & Execution Constraints
- Python Environment: ALWAYS use `.venv` executable (e.g., `.venv/Scripts/python.exe` or `.venv/bin/python`).
- Package Management: Always install dependencies inside `.venv`.
- Process Concurrency: Uvicorn MUST run with `workers=1` (Single-Tenant VRAM protection).

## 3. Mandatory Engineering Rules
- Cloud models: use DashScope Qwen for the price-card analyst (`ANALYST_MODEL`) and chat answers (`ANSWER_MODEL`); Gemini only as fallback (`FALLBACK_MODEL`) and RAGAS judge (`eval_ragas.py --judge-model`); the offline answer verifier's judge (`JUDGE_MODEL`) is Qwen 3.8-max. There are no router or worker LLM calls. Follow section 3.1 for fallback triggers, the outbound field rules and deterministic reports during outages.
- Model Loading: NEVER use `fastembed`. ALWAYS use `sentence-transformers` & `CrossEncoder` with `torch.float16` for `BAAI/bge-m3` and `BAAI/bge-reranker-v2-m3`.
- Financial Calculations: ALWAYS use Python `decimal.Decimal` (No `float` rounding errors). Only the signal model's internal features, probabilities and SHAP values may use float (numpy); prices, quantities, weights and returns leaving the model (screen, DB, answer model) stay `Decimal`.
- Signal evidence: `[SIG-n]` is a registered evidence tag but never the sole basis of a buy/sell statement; such a statement must also cite `[P-n]` or `[DOC-n]`, otherwise it is dropped.
- DB Schema: Respect `UNIQUE NULLS NOT DISTINCT` on `overhang_events` and `crno`-based `corp_code` inheritance for preferred stocks (`stock_master`).
- LangGraph Fan-Out: Fan-Out function MUST return `"synthesizer_node"` string if target stock list is empty.
```

### 8.2 모듈 단위 엄격 교대 수칙
1. **단위 작업 완결:** 교대는 반드시 PRD 7절의 **Module (1\~13, Module 14는 개정·승인 후) 단위 작업이 100% 완료된 시점**에만 수행한다. 모듈 중간 구현 중 교대하는 행위는 엄격히 금지한다.
2. **Commit 후 교대:** 모듈 완결 후 단위 테스트(`pytest`) 통과를 확인하고 `git add .` $\rightarrow$ `git commit -m "feat(module-N): ..."` 완료 상태에서만 에이전트를 변경한다.
3. **교대 직후 세션 초기화:** 새 에이전트를 시작할 때는 이전 세션의 잔여 컨텍스트 오염을 막기 위해 반드시 세션 초기화(`/clear` 또는 새 셸 기동)를 실행한다.

### 8.3 가상환경 실행 표준화
* 모든 명령어 실행 시 시스템 파이썬 대신 저장소 내 가상환경 경로를 명시한다:
  * Windows: `.venv\Scripts\python.exe -m pytest` 또는 `.venv\Scripts\pip.exe install ...`
  * Linux/macOS: `./.venv/bin/python -m pytest`

### 8.4 변경 사항 불변 규칙 (Immutability Rules)
* Codex 또는 Claude Code가 코드를 작성할 때 다음 핵심 아키텍처는 에이전트 판단으로 임의 수정할 수 없으며, 수정이 필요할 시 반드시 개발자와 논의한다:
  1. `fastembed` 도입 금지 (`sentence-transformers` FP16 고정)
  2. Uvicorn 멀티 워커(`workers > 1`) 변경 금지
  3. `quant_scorecards` 및 금융 금액 계산의 `float` 전환 금지 (`Decimal` 고정). 유일한 예외는 v3.9 신호 모델 학습·추론 내부의 특징값·확률·SHAP 값이며, 모델 밖으로 나가는 가격·수량·비중·수익률은 `Decimal`이다.
  4. LangGraph `verified_stock_results` 상태 필드의 리듀서(`operator.add`) 추가 금지
  5. (v3.9) 매매 실행 API 호출 금지 유지: 신호 모델의 실행기는 기록 전용 dry-run만 허용하며, 실전·모의 주문 실행기(Module 14)는 개발자 논의와 PRD 개정 뒤에만 구현한다.
