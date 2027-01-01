# FinGuard AI

[![CI](https://github.com/kimps005/finguard-ai/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/kimps005/finguard-ai/actions/workflows/ci.yml)

**국내 주식 계좌 진단 도구. 공시·오버행·수급·거시 지표를 병렬로 수집하고, 수치는 `Decimal` 엔진이 계산하며, LLM은 번호를 붙인 자료를 근거로 사실과 판단을 구분해 답합니다.**

> **채팅 답변의 할루시네이션 검증은 아직 통과하지 못했습니다.** Judge(`qwen3.8-max`) 보정은 통과했지만, 답변 검증은 축약 1회 실행(30문항 × 1회, 답변 모델 `qwen3.7-flash`)에서 `contradicted`·`unsupported` 4건, `mislabeled` 39건, 입력에 없는 숫자 1건이 남았습니다. 런타임에는 숫자·인용 번호·매수·매도 의견의 근거만 코드가 검사하고, 주장의 내용이 자료에 있는지는 확인하지 않습니다. [결과](#74-채팅-답변-할루시네이션-검증기)

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-SSE-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1.x-1C3C3C?logo=langchain&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15%20%2B%20pgvector-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![PyTorch](https://img.shields.io/badge/PyTorch-2.8%20%2B%20CUDA%2012.8-EE4C2C?logo=pytorch&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-14-000000?logo=nextdotjs&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-5.8-3178C6?logo=typescript&logoColor=white)
![Docker](https://img.shields.io/badge/Docker%20Compose-GPU-2496ED?logo=docker&logoColor=white)

<!--
[데모 영상/스크린샷 자리]
추천 캡처 순서:
1. PIN 입력 화면 → 계좌 대시보드 첫 화면(보유 종목 표, 평가액, 주문 가능 현금).
2. "내 계좌 지금 위험한 거 없어?" 질의 직후의 진행 타임라인.
   router_node → market_data_node → quant_scorecard_node → 종목별 stock_worker(병렬 3개) → guardrail_node → synthesizer_node
   단계가 실시간으로 바뀌는 모습을 GIF로 녹화하면 SSE 스트리밍이 잘 드러납니다.
3. 완성된 리포트의 "### 핵심 답변 / ### 판단 근거" 섹션. [DOC-N] 링크가 DART 원문으로 연결되는 부분을 포함합니다.
4. DASHSCOPE_API_KEY와 GEMINI_API_KEY를 비운 상태에서 같은 질의를 실행한 화면.
   경고 배너와 함께 로컬 스코어카드·희석률이 그대로 나오는 장면은 장애 격리 설계를 보여 줍니다.
5. 종목 검색 → 2주 가격 카드(매수가·현재가·매도가, AI/기본 계산 배지)와 캔들 차트의 매수·매도·현재가 선와 10분봉 캔들 차트.
-->
<!-- ![대시보드 데모](docs/images/demo.gif) -->

---

## 목차

1. [기획 배경과 해결하려는 문제](#1-기획-배경과-해결하려는-문제)
2. [시스템 아키텍처](#2-시스템-아키텍처)
3. [기술적 의사결정과 트레이드오프](#3-기술적-의사결정과-트레이드오프)
4. [트러블슈팅과 성능 최적화](#4-트러블슈팅과-성능-최적화)
5. [엔지니어링 구현 포인트](#5-엔지니어링-구현-포인트)
6. [로컬 실행과 환경 설정](#6-로컬-실행과-환경-설정)
7. [평가와 테스트](#7-평가와-테스트)
8. [알려진 한계](#8-알려진-한계)

---

## 1. 기획 배경과 해결하려는 문제

### 기존 방식의 한계

| 한계 | 구체적 상황 |
| --- | --- |
| 정보가 흩어져 있음 | 보유 종목의 전환사채(CB)·신주인수권부사채(BW) 발행, 의무보호예수 해제, 외국인·기관 수급, 환율·금리는 각각 DART, 금융위원회 공공데이터, 증권사, 한국은행 ECOS에 따로 있습니다. 개인 투자자가 이를 계좌 기준으로 매일 대조하기는 어렵습니다. |
| LLM이 숫자를 지어냄 | 범용 LLM에 "평단가가 얼마가 되나", "희석률이 몇 %인가"를 물으면 그럴듯한 숫자를 만들어 냅니다. 금융 진단에서 숫자 하나가 틀리면 리포트 전체를 믿을 수 없습니다. |
| 출처를 확인할 수 없음 | LLM 답변이 어떤 공시를 근거로 했는지 확인할 수 없고, 존재하지 않는 공시번호를 인용하기도 합니다. |
| 데이터 예외가 많음 | 우선주는 DART 고유번호(`corp_code`)가 없습니다. ETF·ETN은 재무제표가 없습니다. 장중 수급은 확정값이 아닙니다. 1~3월에는 전년도 사업보고서가 아직 없습니다(`status: 013`). |

### 목표

1. **수치와 해석을 분리합니다.** 재무·수급·희석률·평단가·스코어카드는 Python `Decimal` 엔진이 계산하고, LLM은 뉴스·공시와 계산된 수치를 해석하는 일만 맡습니다.
2. **모든 인용을 검증할 수 있게 합니다.** LLM에는 14자리 공시번호 대신 `DOC-N` 별칭만 보여 주고, 등록되지 않은 별칭을 인용한 주장이나 문장은 그것만 제거합니다.
3. **외부 의존성이 실패해도 결과를 냅니다.** LLM 공급자나 데이터 소스 일부가 실패해도 SSE 스트림은 로컬 계산 결과와 경고를 담아 정상 종료합니다.
4. **로컬 GPU 하나로 운영합니다.** RTX 5060 8GB VRAM에서 임베딩과 리랭킹 모델을 함께 상주시켜 OOM 없이 돌립니다.
5. **조회만 합니다.** 매매 주문 API는 구현하지 않습니다. LLM 오작동으로 주문이 나갈 경로를 처음부터 없앴습니다.

상세 요구사항: [PRD v3.9](docs/finguard_ai_prd_v3.9.md)

---

## 2. 시스템 아키텍처

### 전체 데이터 흐름

```mermaid
flowchart LR
    subgraph Client["브라우저"]
        UI["Next.js 대시보드<br/>analysisReducer · streamChat"]
    end

    subgraph Edge["Next.js 14 서버 · 127.0.0.1:3000"]
        Proxy["Route Handler<br/>X-App-Pin 검증 · SSE 중계"]
    end

    subgraph API["FastAPI · Uvicorn workers=1"]
        Graph["LangGraph 진단 그래프"]
        Bands["2주 가격 카드 스트림"]
        Candles["캔들 API<br/>키별 Lock + Redis 캐시"]
        ETL["DartETL<br/>공시 인제스트 · 오버행 Upsert"]
        RAG["dart_rag<br/>하이브리드 검색"]
        GPU["bge-m3 · bge-reranker-v2-m3<br/>FP16 · gpu_semaphore(1)"]
        Calc["finance_calc<br/>Decimal 엔진"]
    end

    subgraph Store["저장소"]
        PG[("PostgreSQL 15<br/>pgvector · TSVECTOR GIN")]
        RD[("Redis 7<br/>OAuth · 캐시 · 분산 락")]
    end

    subgraph External["외부 API"]
        Broker["토스증권 / KIS<br/>잔고 · 시세 · 수급"]
        PyKRX["PyKRX<br/>시세 대체 경로"]
        DART["OpenDART"]
        FSC["금융위원회<br/>보호예수 · 상장정보"]
        ECOS["한국은행 ECOS"]
        Naver["네이버 뉴스"]
    end

    subgraph LLM["LLM 공급자"]
        Qwen["DashScope Qwen<br/>분석가 · 답변 · 검증 Judge"]
        Gemini["Gemini<br/>대체 호출 · RAGAS 채점"]
    end

    UI -->|"POST /api/chat"| Proxy
    Proxy -->|"POST /api/v1/chat/stream"| Graph
    Proxy --> Bands
    Proxy --> Candles
    Graph --> Calc
    Graph --> ETL
    Graph --> RAG
    RAG --> GPU
    ETL --> GPU
    RAG --> PG
    ETL --> PG
    ETL --> DART
    Graph --> Broker
    Broker -.->|"실패 시"| PyKRX
    Graph --> FSC
    Graph --> ECOS
    Graph --> Naver
    Graph --> Qwen
    Qwen -.->|"403·429·할당량"| Gemini
    Graph --> Gemini
    Broker --> RD
    ETL --> RD
    Candles --> RD
    Graph -.->|"status · token · done"| Proxy
    Proxy -.-> UI
```

### LangGraph 워크플로우

```mermaid
flowchart TD
    dashboard["Next.js 대시보드"] -->|"POST /api/chat · X-App-Pin"| proxy["Next.js PIN 검증 및 SSE 프록시"]
    proxy -->|"POST /api/v1/chat/stream · user_query"| http["FastAPI chat_events"]
    http --> startNode(["START"])
    startNode --> router["router_node · 로컬 정규식, LLM 없음"]
    router -->|"fast_lookup"| fastQuote["fast_quote_node · 증권사 잔고 조회"]
    router -->|"deep_diagnosis / simulation"| market["market_data_node · 보유 종목 시장 데이터, ECOS, DART 동기 인제스트"]
    market --> quant["quant_scorecard_node · Decimal 스코어카드 및 선택적 매수 시뮬레이션"]
    quant --> fanOut["fan_out_node"]
    fanOut -->|"Command · Send × 최대 3"| stockWorker["Stock Worker · 시세·수급·뉴스·공시·카드(캐시 또는 로컬) 수집"]
    stockWorker -->|"stock_analysis_results · 병렬 누적"| guardrail["guardrail_node · 카드 검증 및 verified_stock_results 기록"]
    guardrail --> synthesizer["Synthesizer · 근거 번호 · 답변 qwen4-35b-a3b · 주장 검사 · 실패 시 로컬 리포트"]
    fanOut -->|"대상 0건 · synthesizer_node"| synthesizer
    fastQuote -->|"로컬 조회 리포트"| synthesizer
    stockWorker -.->|"403 / 429 / 할당량 · 시간초과 · 5xx"| fallback["Gemini 대체 호출 · 1회"]
    synthesizer -.->|"403 / 429 / 할당량 · 시간초과 · 5xx"| fallback
    synthesizer --> endNode(["END"])
    http -.->|"status · token · done 또는 error 후 done"| proxy
    proxy -.->|"타임라인과 Markdown 업데이트"| dashboard
```

FastAPI는 그래프 실행 전에 첫 `status(router_node, started)`를 먼저 보냅니다. 그래서 첫 이벤트(TTFE)가 LLM 응답 시간과 무관합니다. 완료 프레임(`done`)에는 `final_report`와 함께 `intent_type`, `account_summary`, `holdings`, `quant_scorecards`, `macro_context`, `simulation_result`, `verified_stock_results`, `guardrail_warnings`가 담깁니다. 내부 필드(`balance`, `score_inputs`, `stock_analysis_results`)는 `output_keys=PUBLIC_FIELDS`로 걸러 클라이언트에 보내지 않습니다.

| 역할 | 모델 설정 및 기본값 | 공급자 키 |
| --- | --- | --- |
| 2주 가격 카드 분석가 | `ANALYST_MODEL=qwen3.7-plus` | `DASHSCOPE_API_KEY` |
| 채팅 질문 답변 (Node 6) | `ANSWER_MODEL=qwen4-35b-a3b` | `DASHSCOPE_API_KEY` |
| 장애 대체 (분석가·답변 공통) | `FALLBACK_MODEL=gemini-3.8-flash` | `GEMINI_API_KEY` |
| Module 8 답변 검증 Judge | `JUDGE_MODEL=qwen3.8-max` | `DASHSCOPE_API_KEY` |
| Module 8 RAGAS Judge | `eval_ragas.py --judge-model` (기본 `gemini-3.5-flash-lite`) | `GEMINI_API_KEY` |

의도 분류는 LLM 없이 로컬 정규식이 맡고, 종목별 위험 분석문을 쓰던 워커 LLM 호출도 없앴습니다. Gemini는 평소 호출하지 않고 DashScope가 429·403·할당량 오류, 시간초과, 5xx를 내면 한 번만 호출합니다. 그래도 실패하면 로컬 결과를 냅니다.

DashScope의 기본 주소는 `DASHSCOPE_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1`입니다.

| 공개 경로 (Next.js) | 동작 | 내부 경로 (FastAPI) |
| --- | --- | --- |
| `GET /api/account` | PIN 검증 후 잔고와 주문 가능 현금 조회 | `GET /api/v1/account` |
| `POST /api/chat` | PIN 검증 후 `{ "user_query": "…" }` 또는 `{ "mode": "price_bands" }` 전송, SSE 중계 | `POST /api/v1/chat/stream` |
| `GET /api/stocks/search` | PIN 검증 후 종목 코드·이름 검색 (최대 8건) | `GET /api/v1/stocks/search` |
| `GET /api/v1/stocks/{code}/candles` | PIN 검증 후 10분·일·주·연봉 캔들 조회, `X-Candle-Poll-After` 전달 | `GET /api/v1/stocks/{code}/candles` |
| `GET /api/bot`, `PUT /api/bot/power`, `PUT /api/bot/settings`, `POST /api/bot/run`, `POST /api/bot/restart`, `POST·DELETE /api/bot/fills` | PIN 검증 후 봇 결과 조회, 설정 저장, 계산 요청, 체결 기록. 값을 바꾸는 요청은 같은 사이트에서 보낸 것만 받음. 주문 기능 없음 | `/api/v1/bot/*` |
| — | 생존 확인 | `GET /health` |
| — | 준비 확인: DB·Redis·증권사 자격증명·모델 warm-up 상태를 `checks`로 반환. DB·Redis·증권사 중 하나라도 정상이 아니거나 모델이 `loading`이면 503 | `GET /health/ready` |

### 디렉터리 구조

```text
finguard-ai/
├── backend/
│   ├── main.py               # FastAPI lifespan(풀·브로커·ETL 생명주기), SSE 엔드포인트, 캔들 캐시
│   ├── server.py             # Uvicorn 진입점: workers=1, SelectorEventLoop 고정
│   ├── portfolio_graph.py    # LangGraph 상태(PortfolioState)와 8개 노드, Fan-Out 라우팅
│   ├── portfolio_market.py   # 계좌 스냅샷 수집: 소스별 장애 격리, 기업 단위 병렬 수집
│   ├── finance_calc.py       # Module 3: 100점 스코어카드, 4분기 역산, PER/PBR, 매수 시뮬레이션 (I/O 없음)
│   ├── stock_analysis.py     # 답변 프롬프트와 입력, 주장 단위 검사, 확신 정도
│   ├── citations.py          # DOC-N 별칭 체계(AliasBook)와 14자리 공시번호 마스킹
│   ├── llm.py                # 역할별 공급자 선택, 할당량 대체, 재시도, 키가 지워진 실패 로그
│   ├── report.py             # LLM 없이도 동작하는 결정론적 리포트 생성
│   ├── price_bands.py        # 로컬 가격 밴드 계산과 SSE 스트림: 로컬 결과를 먼저 전송
│   ├── price_card.py         # 선택 종목 2주 가격 카드: 재료 번호 부여, 분석가 호출, 검증, 로컬 대체, Redis 캐시
│   ├── card_verdict.py       # 카드 종합 판정(매수·관망·매도): 계좌 맥락, 사유 검증, 논리 가드, 로컬 판정, 캐시 지문
│   ├── card_validation.py    # 분석가 출력 검증: 순서·ATR 범위·근거 번호·인용·숫자 대조
│   ├── chart_levels.py       # 이동평균·스윙 고저점·매물대·ATR14 (Decimal)
│   ├── card_log.py           # 가격 카드 기록(price_card_log)과 10거래일 적중 판정
│   ├── card_scoring.py       # 가격 카드 10거래일 자동 채점(평일 15:45)과 AI·로컬 적중률 집계
│   ├── dart_etl.py           # DART 공시·CB/BW/EB 인제스트, Redis 분산 락, 오버행 Upsert
│   ├── dart_chunks.py        # DART HTML/XML → Markdown 표 청킹(rowspan·colspan, 헤더 복제)
│   ├── dart_rag.py           # 하이브리드 SQL, Kiwi 토큰화, FP16 임베딩·리랭킹, gpu_semaphore
│   ├── connectors.py         # 금융위 보호예수, 네이버 뉴스, ECOS 환율·금리 (재시도·캐시)
│   ├── lockup_disclosures.py # 보호예수 API 실패 시 DART 증자 공시에서 해제 물량 추출
│   ├── sync_stock_master.py  # KRX·DART 스냅샷 → stock_master, 우선주 corp_code 전파
│   ├── stock_master.py       # stock_master 조회·검색 저장소
│   ├── toss_broker.py        # 토스증권 계좌 공급자 (BrokerConnector에 조합)
│   ├── broker/               # KIS 커넥터(OAuth 캐시, Semaphore(2), 재시도), PyKRX 대체 경로, 캔들 집계
│   ├── bot_api.py            # 봇 화면 API: 결과 조회, 설정 저장, 계산 요청, 체결 기록 (주문 없음)
│   ├── bot_ledger.py         # 직접 매매 장부: 적은 체결만으로 현금·보유 계산 (Decimal)
│   ├── bot_schedule.py       # 봇이 계산해도 되는 시각과 대상 거래일
│   ├── bot_signals.py        # 할 일과 보유를 종목마다 신호 하나로 합치고 이유를 적음
│   ├── db.py                 # 프로세스 공유 AsyncConnectionPool (min 1, max 8)
│   ├── market_time.py        # KRX 캘린더, 15:40 KST 확정 시각, 캔들 폴링 간격
│   ├── serialization.py      # Decimal을 문자열로 유지하는 단일 JSON 인코더
│   ├── schema_migrations.py  # 미적용 마이그레이션만 파일별 트랜잭션으로 적용하고 schema_migrations 이력을 남김
│   ├── migrations/           # 001(stock_master·overhang_events), 004(dart_chunks), 005(market 컬럼), 006(price_card_log), 007(오버행 리픽싱), 008(가격 카드 2단계), 009(봇 설정·결과·체결 기록)
│   └── start.sh              # 컨테이너 기동: 마이그레이션 → 조건부 종목 동기화 → 서버
├── frontend/
│   ├── app/api/              # PIN 검증 Route Handler (account, chat, stocks/search, candles)
│   ├── app/dashboard.tsx     # 대시보드, 진단 타임라인
│   ├── app/bot/              # 봇 화면: 켜기, 지금 신호, 계좌 요약, 지난 매매 성적, 기록, 조정
│   ├── app/price-outlook.tsx # 가격 밴드 카드
│   ├── app/toss-ten-minute-chart.tsx  # lightweight-charts 캔들 차트
│   ├── lib/backend-proxy.ts  # 상수 시간 PIN 비교, 업스트림 에러 차단 프록시
│   ├── lib/chat-stream.ts    # fetch 기반 SSE 파서 (CRLF·청크 경계 처리)
│   ├── lib/analysis-run.ts   # 진단 상태 reducer (task_id 단위 병렬 워커 상태)
│   └── tests/                # node --test 단위 테스트
├── scripts/
│   ├── dev.py                # 로컬 개발 스택 일괄 실행
│   ├── bot_worker.py         # 거래일 저녁마다 봇을 계산하는 별도 프로세스 (dev.py가 함께 실행)
│   ├── bot_engine.py         # 저장소 밖 시험판 엔진을 불러 하루치를 계산하는 자식 프로세스
│   ├── eval_ragas.py         # RAGAS 20건 평가 (dry-run / 실측, --answer-model 모델 비교)
│   ├── verify_answers.py     # 채팅 답변 할루시네이션 검증기 (요청 경로 밖, 문항 30개·라벨 80개)
│   ├── score_price_cards.py  # 10거래일 지난 가격 카드의 AI·로컬 적중률 채점
│   ├── benchmark_latency.py  # TTFE·TTFT·Warm/Cold 지연시간 벤치마크
│   └── smoke_test_e2e.py     # FP16 VRAM 피크 + FastAPI·Next.js 실제 HTTP 스트림 검증
├── data/eval/ragas_benchmark_20.json  # 5대 공시 유형 × 4개 발행사 평가 데이터셋
├── tests/                    # pytest (354개, CI에서 전부 실행, DB 통합 테스트 16개 포함)
├── docs/finguard_ai_prd_v3.9.md  # PRD (Module 1~8 진단, Module 9~14 매매 신호 모델)
├── docs/signal_model_design.md   # LightGBM 매매 신호 모델 설계 (미구현)
├── docker-compose.yml        # frontend · backend(GPU) · db(pgvector) · redis
├── docker-compose.dev.yml    # 로컬 개발용 DB·Redis 루프백 포트 공개
└── Dockerfile                # nvidia/cuda:12.8.1 + uv + BuildKit pip 캐시
```

---

## 3. 기술적 의사결정과 트레이드오프

### 3.1 LLM 수치 생성 대신 결정론적 `Decimal` 엔진

**결정.** 스코어카드, 오버행 희석률, 4분기 실적 역산, PER/PBR, 매수 시뮬레이션은 [`finance_calc.py`](backend/finance_calc.py)의 순수 함수가 계산합니다. 이 모듈은 외부 I/O가 없습니다. 연산은 `Context(prec=64, rounding=ROUND_HALF_UP)`에서 수행합니다. BIGINT 크기의 두 값을 곱해도 중간 자릿수가 잘리지 않습니다.

**LLM 입력 범위.** 채팅은 [`grounded_answer()`](backend/stock_analysis.py)가 보낼 값을 새로 만듭니다. 현재 시각, 질문 원문과 같은 대화의 직전 최대 3개 질문 원문 `history`(계좌번호 형태의 숫자는 `(계좌번호 생략)`으로 치환, 이전 답변 본문은 보내지 않음), 종목명·코드·수량·평단가·현재가·비중·수익률, 예수금·총평가액, 번호를 붙인 근거(당일 시세·거래량, 수급, 환율·금리, 종목 점수와 희석률, 가격 카드의 가격, 뉴스 본문 또는 요약, 14자리 번호를 가린 공시 청크)와 출처·시각, 로컬 시뮬레이션 결과, 확인하지 못한 자료 이름입니다. 가격 카드의 설명문과 위험은 보내지 않습니다. 계좌번호, 증권사·외부 API 키와 토큰, PIN은 나가지 않습니다. 이 경계는 `test_answer_context_has_question_and_account_but_no_account_number`와 `test_model_input_is_only_the_allowed_fields`가 검증합니다.

**후속 질문.** 프론트는 최근 3턴(질문·의도·대상 종목)을 `history`로 보냅니다. [`conversation.py`](backend/conversation.py)는 LLM 없이 정규식으로 후속 여부를 정합니다. 후속이면 생략된 종목·의도·시뮬레이션 비율을 직전 턴에서 이어받습니다. 예를 들어 "한온시스템 20%로 추매하면?" 다음의 "그거 30%로 하면?"은 한온시스템 30% 시뮬레이션이 되고, "그럼 삼성전자는?"은 삼성전자 20% 시뮬레이션이 됩니다. "그건 그렇고", 후속 신호 없는 조회·시뮬레이션 질문, 계좌 전체·매크로 질문이면 맥락을 버리며, 화면의 "새 대화" 버튼으로도 지울 수 있습니다. 답변 모델에는 이전 질문 원문만 가서 지시어 해석에 쓰이고, 이전 질문의 숫자는 사용자가 입력한 값이라 숫자 검증에서 허용합니다(`test_history_numbers_are_allowed`).

**직렬화.** [`serialization.encode`](backend/serialization.py)는 `Decimal`을 `format(value, "f")` 문자열로 내보냅니다. API 응답, SSE 프레임, Redis 캐시, LLM 프롬프트가 모두 이 인코더 하나를 씁니다. 그래서 어느 경로에서도 float로 바뀌지 않습니다. 프론트엔드 타입도 `` DecimalString = `${number}` ``으로 선언했습니다.

**미확정 입력 처리.** 입력 하나라도 알 수 없으면(재무제표 없음, 일봉 20개 미만 등) 해당 항목 점수는 `None`이 되고 합계(`total`)도 비워 둡니다. 추정값으로 채우지 않습니다.

| 대안 | 선택하지 않은 이유 |
| --- | --- |
| LLM이 수치까지 생성 | 수치 오류를 탐지할 방법이 없습니다. 평가 목표 "정형 수치 오차율 0.0%"를 보장할 수 없습니다. |
| `float` 연산 | 평단가·비중 계산에서 이진 부동소수점 오차가 생기고, 화면 반올림 결과가 달라질 수 있습니다. |

**트레이드오프.** 스코어 규칙(수급·모멘텀·실적·오버행 각 25점)을 코드로 명시해야 하므로 유연성이 떨어집니다. 대신 같은 입력에는 항상 같은 결과가 나오고, 19개의 단위 테스트로 경계값을 고정할 수 있습니다.

### 3.2 전역 HNSW 사후 필터링 대신 기업 범위 Exact Scan + 하이브리드 랭킹

**결정.** 공시 검색은 질문이 항상 특정 기업(`corp_code`)에 한정됩니다. [`HYBRID_SQL`](backend/dart_rag.py)은 아래 순서로 실행합니다.

1. `issuer AS MATERIALIZED` CTE가 `idx_dart_chunks_corp` B-tree로 해당 기업·기간의 청크만 먼저 고정합니다.
2. 이 집합 안에서 `1 - (embedding <=> query)` 코사인 유사도를 **전수 계산**합니다.
3. 독립된 `lexical` 브랜치가 Kiwi 형태소를 `simple` 설정으로 저장한 `search_tsv` GIN 인덱스에서 `ts_rank(…, 32)`를 구합니다.
4. 두 결과를 `LEFT JOIN`으로 합산해 후보 32개를 뽑고, `bge-reranker-v2-m3` CrossEncoder로 다시 정렬해 상위 5개를 반환합니다.

`LEFT JOIN`을 쓰기 때문에 키워드가 하나도 맞지 않는 벡터 후보도 결과에서 빠지지 않습니다. 새로 적재한 볼륨에는 통계가 없어 플래너가 순차 스캔을 고를 수 있으므로, 트랜잭션 범위에서 `SET LOCAL enable_seqscan = off`를 설정합니다. `test_exact_hybrid_candidates_are_scoped_before_limit_and_reranked`는 `EXPLAIN` 결과에 `idx_dart_chunks_corp`와 `CTE Scan`이 나오는지 직접 확인합니다.

| 대안 | 선택하지 않은 이유 |
| --- | --- |
| 전역 HNSW 인덱스 + `WHERE corp_code` 사후 필터 | ANN이 먼저 상위 k개를 자른 뒤 필터를 적용하므로 해당 기업 청크가 후보에서 빠질 수 있습니다(재현율 손실). |
| 벡터 검색 단독 | "전환사채", "보호예수" 같은 정확한 용어와 숫자·영문 약어(CB, BW)를 놓칩니다. |
| PostgreSQL 기본 한국어 FTS | 기본 제공 한국어 사전이 없습니다. Kiwi로 명사·외국어·숫자·어근 품사(`NN*`, `SL`, `SN`, `SH`, `XR`)만 뽑아 `simple` 설정으로 저장했습니다. |

**트레이드오프.** 기업 하나의 청크 수(수백~수천 건)에 비례해 전수 계산 비용이 듭니다. 단일 사용자의 보유 종목 범위에서는 감당할 수 있는 크기이고, 그 대가로 검색 누락이 구조적으로 생기지 않습니다.

### 3.3 외부 임베딩 래퍼 대신 FP16 직접 로드 + 단일 GPU 세마포어

**결정.** [`dart_rag._models()`](backend/dart_rag.py)는 `sentence-transformers`의 `SentenceTransformer("BAAI/bge-m3")`와 `CrossEncoder("BAAI/bge-reranker-v2-m3", max_length=1024)`를 `torch_dtype=torch.float16`, `device="cuda"`로 직접 로드합니다. 런타임은 RTX 5060(Blackwell, `sm_120`) 커널 호환을 위해 `nvidia/cuda:12.8.1` 이미지와 `torch==2.8.0+cu128`로 고정했습니다.

- **프로세스 1개**: [`server.py`](backend/server.py)가 `workers=1`을 고정합니다. 워커가 여럿이면 각 프로세스가 모델을 따로 올려 VRAM이 배로 듭니다.
- **GPU 직렬화**: 임베딩과 리랭킹은 `gpu_semaphore = asyncio.Semaphore(1)` 하나를 공유합니다. 리랭킹 후보는 `batch_size=8`로 나눠 추론해 어텐션 메모리 스파이크를 막습니다.
- **CPU 작업 분리**: Kiwi 토큰화와 문장 분리는 `asyncio.to_thread()`로 이벤트 루프 밖에서 실행합니다.
- **VRAM 검증**: [`smoke_test_e2e.py`](scripts/smoke_test_e2e.py)가 두 모델 적재 직후 `torch.cuda.max_memory_allocated()`를 측정하고, 2.5GB(`VRAM_BUDGET_BYTES`)를 넘거나 FP16이 아닌 파라미터가 있으면 실패 처리합니다. PRD는 두 모델 합계를 약 2.2GB로 추정합니다.

| 대안 | 선택하지 않은 이유 |
| --- | --- |
| `fastembed` 등 외부 래퍼 | 모델·정밀도 지원 범위가 라이브러리에 묶입니다. 프로젝트 규칙으로 사용을 금지했습니다. |
| 클라우드 임베딩 API | 공시 청크마다 외부 호출이 생기고, 비용과 지연이 공시 수에 비례합니다. |
| FP32 로드 | VRAM 사용량이 약 2배가 되어 8GB 환경에서 여유가 줄어듭니다. |

**트레이드오프.** GPU 추론을 직렬화했으므로 동시 요청이 몰리면 대기열이 생깁니다. 이 대기가 다른 자원(DB 연결)을 붙잡지 않도록 [4.1](#41-gpu-대기-중-db-연결-풀-고갈)에서 트랜잭션 경계를 조정했습니다.

### 3.4 단일 LLM 공급자 대신 역할별 다중 공급자와 단계적 대체

**결정.** [`llm.invoke()`](backend/llm.py)는 역할(`analyst`, `answer`, `judge`)마다 모델을 고르고, 장애 대체 모델(`fallback`)은 별도로 둡니다. 두 공급자 모두 같은 Pydantic 스키마와 같은 메시지를 받습니다. 모델 이름은 `ANALYST_MODEL`·`ANSWER_MODEL`·`FALLBACK_MODEL`·`JUDGE_MODEL`로 바꿀 수 있습니다.

| 역할 | 1차 | 실패 시 |
| --- | --- | --- |
| 가격 카드 분석가 | Qwen 3.7-plus (`timeout=60`) | 403·429·할당량·시간초과·5xx면 Gemini를 한 번 호출하고, 그래도 실패하면 로컬 카드와 경고를 반환 |
| 채팅 답변 | Qwen4-35b-a3b (30초) | 같은 조건에서 Gemini를 한 번(15초) 호출하고, 실패하면 로컬 `diagnosis_report`로 완결 |
| 답변 검증 Judge | Qwen 3.8-max | 같은 조건에서 Gemini를 한 번 호출하지만 검증기는 그 판정을 실패로 센다 |
| RAGAS Judge | Gemini 3.5-flash-lite (`--judge-model`) | 평가 전용이며 대체 경로 없음 |

- **할당량 판정**: HTTP 상태 코드를 예외의 `__cause__` 체인을 따라 찾고, 메시지의 `quota`, `free tier`, `allocation exhausted` 패턴도 확인합니다.
- **응답 검증**: Gemini의 안전 필터 차단(`SAFETY`, `PROHIBITED_CONTENT` 등)이나 빈 응답, 스키마 불일치는 모두 `LLMUnavailable`로 바꿔 상위에 전달합니다. DashScope는 `json_mode`에 스키마를 함께 넣고 Qwen의 추론 토큰을 역할별 `thinking_budget`(분석가 1024, 답변 1024, Judge 1024)으로 제한합니다.
- **로그 보안**: 공급자 트레이스백에 인증 헤더나 키가 담긴 URL이 섞일 수 있어, 로그에 남기기 전에 `DASHSCOPE_API_KEY`, `GEMINI_API_KEY` 값을 `[REDACTED]`로 치환합니다. SSE 에러 메시지에는 예외 내용을 넣지 않습니다.

**트레이드오프.** 공급자마다 구조화 출력 방식(`with_structured_output` vs `json_mode`)이 달라 어댑터가 둘 필요합니다. `test_real_langchain_adapters_parse_gemini_fallback`이 실제 LangChain 어댑터로 대체 경로를 검증합니다.

### 3.5 LangGraph 상태 설계: 리듀서는 버퍼에만

**결정.** [`PortfolioState`](backend/portfolio_graph.py)는 공개 필드와 내부 필드를 주석으로 나누고, 리듀서를 최소한으로 둡니다.

- `stock_analysis_results: Annotated[list, operator.add]`: 병렬 워커가 각자 결과 하나씩을 붙이는 **버퍼**입니다.
- `verified_stock_results: list`: 리듀서가 **없습니다**. 가드레일 노드가 한 번만 기록하므로 병렬 키 충돌이나 중복 누적이 생기지 않습니다.
- `fan_out_node`는 `Command(goto=...)`로 비중 상위 3종목에 `Send`를 보냅니다. 대상이 없으면 문자열 `"synthesizer_node"`를 반환합니다. 빈 `Send` 목록을 반환하면 그래프가 종합 단계 없이 끝나기 때문입니다(`test_empty_fanout_reaches_synthesis`).
- `StateGraph(PortfolioState, input_schema=Query)`이므로 요청 경계를 넘는 값은 `user_query` 하나뿐입니다. 체크포인터가 없어 이전 요청의 리듀서 채널이 남지 않습니다.

### 3.6 근거 번호와 주장 단위 검사

**결정.** 채팅의 모든 자료는 [`evidence.py`](backend/evidence.py)가 질문마다 하나의 번호 체계(`[P-n]`·`[NEWS-n]`·`[DOC-n]`)로 묶습니다. 공시 제목과 본문의 14자리 숫자는 `(공시번호 생략)`으로 가립니다. 답변 모델은 자유 문장 대신 사실(`fact`)·판단(`judgement`)·개념(`concept`) 주장 목록을 내고, [`check_answer()`](backend/stock_analysis.py)가 LLM 없이 주장마다 검사합니다.

1. 형식이 틀린 주장은 그것만 빼고 나머지는 유지합니다. 모델이 쓴 링크·HTML·제목 표시는 지웁니다.
2. 등록되지 않은 번호, 14자리 공시번호, 근거 번호가 없는 사실·판단, `[P-n]`·`[DOC-n]` 근거가 없거나 '반드시·무조건·당장·꼭'처럼 단정하는 매수·매도 지시를 뺍니다. 근거를 인용한 매수·매도 의견, 방향 전망과 조건은 남깁니다.
3. 숫자는 **그 주장이 인용한 근거**나 질문(이전 질문 포함)·계좌·시뮬레이션에 있어야 합니다. 단위(조·억·만, %, 배, 주)와 부호도 맞아야 하고, 쓴 자릿수의 반올림·버림은 오차 2% 안에서 허용합니다(원 금액은 정수 원까지). 숫자가 틀린 문장만 빼되 남은 문장의 뜻이 바뀌면 주장 전체를 뺍니다. 뉴스 본문에는 다른 종목의 숫자가 많아 입력 전체와 비교하면 걸러지지 않기 때문입니다.
4. 확신 정도는 이유를 직접 설명하는 공시·기사의 수와 매체로 코드가 정합니다. 직전 종가 이전 자료는 세지 않고, 미래 전망은 최대 "보통"입니다.
5. 뺀 개수는 `guardrail_warnings`에 남깁니다. 결론이 모두 빠지면 로컬 리포트를 냅니다.

화면에는 판단을 "(판단)"으로 표시하고, 실제 인용한 출처와 시각만 씁니다.

**트레이드오프.** 문장을 자료와 대조하는 LLM 호출은 하지 않습니다. 자료에 있는 숫자로 만든 틀린 설명은 런타임에서 걸러지지 않습니다.

가격 카드는 AI가 가격까지 정하되 코드가 검증합니다([`card_validation.py`](backend/card_validation.py)). 카드는 매수가 · 현재가 · 매도가 세 줄입니다. 매도가는 10거래일 안에 닿을 수 있는 가장 가까운 저항입니다. 도달 범위 `[현재가 + 1 × ATR14, 현재가 + 3 × ATR14]` 안의 저항 후보(현재가 위 스윙 고점, 매물대 하단, 현재가 위 20·60일선) 중 현재가에 가장 가까운 값을 쓰고 사유에 저항 종류를 적습니다. 범위 안 후보가 없으면 외국인+기관 5일 합산 순매수면 `현재가 + 2.5 × ATR14`, 0이면 `+ 2 × ATR14`, 순매도면 `+ 1.5 × ATR14`입니다. ATR14가 없으면(15거래일 미만) 가정 변동폭(현재가의 5%) 방식으로 냅니다. 매도가는 현재가와 매수가보다 항상 높습니다. 매수가는 최근 20거래일 저가·평균 일중 변동폭·20일선으로 정하는 기존 단기 저점 계산입니다.

분석가가 낸 `low`(매수가)·`high`(매도가)는 레벨마다 다음을 통과해야 합니다.

- 양의 정수 `Decimal`이며 KRX 호가 단위로 반올림, `low < 현재가 < high`(순서가 깨지면 두 레벨 모두 로컬 값).
- 현재가와의 차이가 `4 × ATR14` 이내.
- `basis`에 실제 존재하는 `[P-n]`이 하나 이상이고 인용 지표값에서 `2 × ATR14`를 넘으면 거부. 매수가는 `max(1 × ATR14, 3%)`보다 멀면 `[NEWS-n]`·`[DOC-n]` 인용이 필요.
- 매도가는 현재가 위 저항 `[P-n]`(스윙 고점·매물대·5·20·60일선)을 인용해야 하고, 그 값에서 `1 × ATR14`보다 멀거나 도달 범위(현재가 + 1~3 × ATR14)를 벗어나면 `[NEWS-n]`·`[DOC-n]` 인용이 필요.
- 미등록 번호·14자리 공시번호가 있는 문장, `원·주·%` 숫자가 재료에 없는 문장은 Drop.

실패한 레벨만 로컬 계산값으로 바꾸고 화면에 `기본 계산` 배지를 붙입니다(통과한 레벨은 `AI`). 채팅 답변은 문장이 아니라 주장 단위로 검사합니다.

**종합 판정(매수·관망·매도).** 분석가는 가격과 함께 `verdict`와 `verdict_reason`을 냅니다. 현재가와 매수가(`low`)·매도가(`high`)의 거리, 보유 여부·수익률·비중, 예수금(매수 가능 금액)·총평가액·다른 보유 종목 비중, 수급·공시를 종합합니다. 계좌번호는 보내지 않습니다. 검증과 대체는 [`card_verdict.py`](backend/card_verdict.py)가 맡습니다.

- 사유는 카드 설명과 같은 문장 규칙을 통과하고 근거 번호가 있어야 합니다. 매수·매도는 `[P-n]`·`[DOC-n]` 인용이 필수이고 단정 표현('반드시·무조건·당장·꼭')이 있으면 거부합니다. 실패하면 로컬 판정과 경고, LLM 장애면 로컬 판정을 씁니다.
- 논리 가드: 미보유 종목의 매도, 현재가 ≥ 매도가의 매수, 예수금으로 1주를 못 사는 매수는 관망(`기본 계산`)으로 바꿉니다.
- 로컬 판정(`Decimal`): 현재가 ≤ 매수가이고 1주를 살 수 있으면 매수, 보유 중이고 현재가 ≥ 매도가면 매도, 그 외 관망.
- 캐시 키 `finguard:price-card:v3:{code}:{session}:{account}`의 `account`는 보유 수량·평단가 해시(미보유 `none`, 잔고 실패 `unknown`)입니다. 매매하면 다시 판정하고, 예수금·시세 변화만으로는 다시 빌드하지 않습니다.
- 화면은 카드 상단에 판정 배지(매수 파랑·관망 회색·매도 빨강)·사유·출처 배지를 보이고, 채팅 근거와 로컬 리포트에는 판정 단어와 출처만 넣습니다.

### 3.7 데이터 정합성: 정정공시·우선주·회계기준

| 문제 | 해결 | 위치 |
| --- | --- | --- |
| CB/BW 기재정정 공시가 같은 사채를 여러 번 보고함. 회차(`bond_type_issue_no`)가 `NULL`인 경우도 있음 | `UNIQUE NULLS NOT DISTINCT (corp_code, bond_type_issue_no, board_resolution_date)`로 `NULL` 회차도 같은 키로 묶습니다. `ON CONFLICT DO UPDATE … WHERE overhang_events.rcept_no <= EXCLUDED.rcept_no`이므로 공시가 순서 없이 다시 적재돼도 옛 공시가 최신 정정을 덮지 않습니다. | `001_module1.sql`, `dart_etl.UPSERT_EVENT` |
| 우선주는 DART `corp_code`가 없어 공시를 추적할 수 없음 | 같은 법인등록번호(`crno`)를 가진 보통주의 `corp_code`가 **정확히 하나**일 때만 우선주에 전파합니다. ETF·ETN·리츠는 전파 대상에서 뺍니다. | `sync_stock_master.build_stock_master` |
| 종목 마스터를 다시 동기화하면 모든 행의 `updated_at`이 바뀜 | `WHERE (…) IS DISTINCT FROM (…)` 조건으로 값이 실제로 바뀐 행만 갱신합니다. | `sync_stock_master.UPSERT` |
| 4분기 실적을 구할 때 연간(CFS)에서 3분기(OFS)를 빼는 오류 | 같은 `fs_div` 쌍(CFS끼리, 없으면 OFS끼리)만 차감합니다. 계정은 XBRL `account_id`를 1순위로, 한글 계정명 정규식을 2순위로 매칭하고, 같은 순위에 서로 다른 값이 있으면 판단하지 않습니다(`None`). | `finance_calc.fourth_quarter`, `_account_amount` |
| 4분기를 같은 해 3분기와 비교하면 4분기 일회성 비용(성과급·재고 평가손실)이 실적 악화로 잡힘 | 실적 점수는 4분기를 전년 4분기(같은 `fs_div`의 전년 연간 − 전년 3분기 누적)와 비교합니다(YoY). 3분기 단독 값은 보조 정보로만 남깁니다. DART 요청에 전년 연간·3분기 보고서를 함께 넣습니다. | `finance_calc.fourth_quarter`, `earnings_score`, `portfolio_market.financial_reports` |
| 1~3월에는 전년도 사업보고서가 없음(`status: 013`) | CFS·OFS 모두 `013`일 때만 한 해 전 보고서로 넘어갑니다. | `finance_calc`, `portfolio_market.financial_reports` |
| 장중 수급·일봉은 확정값이 아님 | 15:40 KST 이전이면 전일까지만 확정 데이터로 봅니다(`confirmed_day`). | `market_time.py` |
| ETF·ETN은 재무·공시가 없음 | `asset_type != 'STOCK'`이면 DART·보호예수·재무 스코어카드·워커를 건너뛰고 가격·수익률·수급만 요약합니다. DB에도 `CHECK (asset_type NOT IN ('ETF','ETN') OR corp_code IS NULL)` 제약을 둡니다. | `finance_calc.calculate_scorecard`, `001_module1.sql` |

### 3.8 Redis를 캐시이자 분산 조정자로 사용

| 용도 | 구현 | 위치 |
| --- | --- | --- |
| 증권사 OAuth 토큰 | 앱 키·시크릿의 SHA-256 지문을 키로 씁니다. 만료 60초 전까지 캐시를 재사용하고, 갱신은 `redis.lock(…:refresh)` 안에서 **이중 확인** 후 한 번만 발급합니다. | `broker/kis.py::_cached_oauth` |
| 기업별 공시 인제스트 | `etl_lock:{corp_code}`(600초)를 `blocking=False`로 잡아 같은 기업을 동시에 적재하지 않습니다. 작업 중에는 200초마다 `reacquire()`로 락을 연장합니다. 같은 프로세스 안의 중복 요청은 `_pending_ingests` 작업 하나를 `asyncio.shield`로 공유합니다. | `dart_etl.py` |
| 캔들 | 캐시 키별 `asyncio.Lock`(`WeakValueDictionary`)으로 동시 요청 중 하나만 증권사를 조회합니다. TTL은 10분봉 15초, 일·주봉 1시간, 연봉 24시간입니다. 빈 결과는 캐시하지 않습니다. | `main.stock_candles` |
| ECOS 환율·금리 | 24시간 TTL, 프로세스 내 `asyncio.Lock`으로 캐시 미스 시 중복 호출을 막습니다. | `connectors.get_macro_context` |

### 3.9 로그인 없는 단일 사용자 보안: PIN 프록시

**결정.** 회원 체계 대신, 브라우저는 Next.js 서버에만 접근하고 FastAPI는 Compose 내부(`expose: 8000`)에만 노출합니다. 프론트엔드 포트는 `127.0.0.1:3000`에만 바인딩합니다.

- [`hasValidPin()`](frontend/lib/backend-proxy.ts)은 입력 PIN과 `APP_ACCESS_PIN`을 각각 SHA-256으로 해시한 뒤 `timingSafeEqual`로 비교합니다. 해시로 길이를 맞추므로 길이 차이로 인한 타이밍 정보도 새지 않습니다.
- 틀린 PIN이 5분에 5번이면 15분 동안 모든 PIN 라우트가 `429`와 `Retry-After`를 줍니다. 헤더를 위조할 수 있어 IP별이 아니라 전역 카운터 하나로 셉니다. 잠금 중에는 맞는 PIN도 거절합니다.
- 내부 토큰: Next.js 프록시는 백엔드로 보내는 모든 요청에 `X-Internal-Token` 헤더를 붙이고, FastAPI 미들웨어는 `/health`와 `/health/ready`(정확히 일치, Compose 헬스체크용)를 뺀 모든 요청에서 이 값을 `BACKEND_INTERNAL_TOKEN`과 SHA-256 해시 후 상수 시간으로 비교해 틀리면 401을 냅니다. PIN을 거치지 않은 로컬 프로세스가 백엔드를 직접 불러 계좌 잔고를 읽는 것을 막습니다. 토큰이 없거나 32자 미만이면 백엔드는 시작하지 않으며, `scripts/dev.py`는 비어 있으면 실행마다 새로 만들어 두 서버에 넘깁니다.
- `forwardJson()`과 채팅 프록시는 백엔드의 에러 본문을 브라우저로 전달하지 않고 고정된 한국어 메시지로 바꿉니다. 모든 응답은 `Cache-Control: no-store`이고, `redirect: "error"`로 리다이렉트를 따라가지 않습니다.
- 계좌 공급자는 상속 대신 조합으로 구성했습니다. `BrokerConnector`의 `account`에 KIS 또는 토스 공급자를 넣고, 시세·일봉·수급은 두 경우 모두 KIS 실전 도메인을 쓰며 실패하면 PyKRX로 대체합니다.

---

## 4. 트러블슈팅과 성능 최적화

아래 사례는 모두 커밋 이력과 회귀 테스트로 확인할 수 있습니다.

### 4.1 GPU 대기 중 DB 연결 풀 고갈

> 관련 커밋: `5c22701`, `876466b` · 테스트: `test_pool_commits_rolls_back_and_resets_connection_state`, `test_embedding_runs_without_holding_a_database_connection`

**문제 상황.** 비동기 DB 접근 9곳이 모두 요청마다 `AsyncConnection.connect()`로 새 연결을 열었습니다. 심층 진단 한 번에 TCP 연결과 인증이 종목 수에 비례해 수십 번 반복됐고, 공시 적재는 공시 1건마다 연결을 두 번 열었습니다. 동시 요청이 몰려도 DB 연결 수에 상한이 없었습니다.

**1차 해결.** [`db.py`](backend/db.py)에 프로세스 공유 `AsyncConnectionPool(min_size=1, max_size=8, timeout=5)`를 도입했습니다.
- `open(wait=False)`로 열어 DB가 늦게 떠도 앱 기동을 막지 않습니다.
- 블록이 성공하면 커밋, 예외가 나면 롤백합니다. 기존 직접 연결과 트랜잭션 의미가 같습니다.
- 연결이 재사용되므로 체크아웃할 때마다 `row_factory`를 다시 지정합니다. 앞 요청의 `dict_row` 설정이 다음 요청으로 새지 않게 하기 위해서입니다.
- 종료는 `AsyncExitStack`으로 ETL 작업 취소 → 브로커 클라이언트 → 풀 순서로 진행합니다.

**새로 드러난 원인.** 풀 상한이 8개가 되자 기존 코드의 다른 문제가 드러났습니다. `_index_report`는 트랜잭션을 먼저 연 뒤 그 안에서 8청크씩 GPU 임베딩을 기다리며 INSERT를 반복했습니다. GPU는 `gpu_semaphore(1)`로 직렬화되어 있어서, 다른 요청이 GPU를 쓰는 동안 연결이 `idle in transaction` 상태로 수 초에서 수십 초씩 묶였습니다. Cold Cache 진단에서 여러 종목을 동시에 적재하면 풀이 고갈되고, 종목 검색처럼 짧은 요청까지 5초 획득 제한에 걸려 실패할 수 있었습니다. 긴 트랜잭션은 VACUUM도 지연시킵니다.

**해결 방안.** 모든 청크의 임베딩과 토큰화를 **먼저** 끝내 INSERT 행을 메모리에 만든 뒤, 연결을 열어 한 트랜잭션에서 `executemany`로 넣습니다. "공시 1건 = 트랜잭션 1개" 원자성은 그대로입니다. 임베딩이 실패하면 연결을 열기 전에 예외가 나므로 아무 행도 남지 않습니다. 추가 메모리는 공시 1건 분량(청크 수 × 1024차원 벡터)입니다.

**개선 결과.**
- 임베딩 함수가 호출되는 시점에 열린 DB 연결이 없음을 테스트로 고정했습니다. 이 테스트는 수정 전 코드에서 실패하고 수정 후 통과합니다.
- 두 번째 배치에서 실패하면 0행, 재시도하면 9행이 적재되는 원자성 테스트도 계속 통과합니다.
- `[측정 수치 기입 필요: 예) Cold Cache 심층 진단 1회당 DB 연결 수립 OO회 → OO회, 동시 진단 3건 중 종목 검색 p95 지연 OOms → OOms]`

### 4.2 데이터 소스 하나의 실패가 심층 진단 전체를 중단

> 관련 커밋: `91003a9` · 테스트: `test_one_failing_source_degrades_only_its_holding`, `test_slow_dart_ingest_is_bounded`

**문제 상황.** 다음 중 하나만 일어나도 SSE가 "계좌 분석을 완료할 수 없습니다"로 끝났습니다.
- 신규 상장 종목이라 5거래일 확정 수급이 없음
- DART 공시 목록·재무제표 API가 500을 내거나 시간초과
- 한 종목의 일봉 조회가 KIS와 PyKRX 모두 실패

**원인 분석.**
- [`MarketData.collect()`](backend/portfolio_market.py)는 모든 종목의 수집 작업을 `asyncio.TaskGroup` 하나로 묶었습니다. `TaskGroup`은 작업 하나가 예외를 내면 나머지를 모두 취소합니다.
- DART 공시 적재에는 시간 제한이 없어서 Cold Cache 25초 목표를 보장할 장치가 없었습니다.
- 프로젝트 원칙("LLM 전면 장애에도 로컬 점수·희석률·시뮬레이션·근거와 경고를 반환")이 LLM 장애에만 적용되고 데이터 소스 장애에는 적용되지 않았습니다.

**해결 방안.**
- `optional()` 헬퍼로 소스별 실패를 격리했습니다. 예외가 나면 로그와 한국어 경고를 남기고 기본값을 돌려줍니다. `CancelledError`는 `Exception`의 하위 클래스가 아니므로 계속 전파되어 요청 취소는 그대로 동작합니다.
- 실패한 소스에 해당하는 점수만 미산정으로 둡니다. 수급 실패 종목은 점수 입력에서 빠지고 카드에 `{"status": "unavailable"}`을 표시해, 종목 마스터 미등록(`"unmapped"`)과 구분합니다.
- 채팅 수집 15초 중 시장 데이터 단계는 `MARKET_SECONDS = 9`초, 공시 적재는 `INGEST_TIMEOUT = 6`초입니다. 적재는 공시 단위로 커밋되므로 시간초과 전에 끝난 공시는 남고, 다음 요청이 이어서 적재합니다.
- 잔고 조회와 종목 마스터 조회 실패만 치명적 오류로 둡니다. 계좌가 없으면 진단 자체가 성립하지 않기 때문입니다.

**개선 결과.**
- 수급·DART 적재·재무제표가 동시에 실패해도 `done(ok=true)`가 오고, 정상 종목만 Fan-Out되며, 각 경고가 한 번씩 담깁니다.
- 멈춘 적재는 제한 시간에 취소되고, 이미 저장된 오버행 이벤트로 희석률을 계산합니다.
- 두 테스트 모두 수정 전 코드에서 실패하고 수정 후 통과합니다.
- `[측정 수치 기입 필요: 예) DART API 장애 주입 시 심층 진단 성공률 0% → 100%, Cold Cache 최악 소요 시간 OO초 → OO초]`

### 4.3 PyKRX 첫 로그인(약 8초)이 조회 타임아웃(10초)을 잠식

> 관련 커밋: `bab19be`

**문제 상황.** KIS 키 없이 실행하면 시세·일봉·수급이 PyKRX로 대체됩니다. 이때 (당시) 1개월 가격 밴드 분석이 "현재가와 최근 종가를 불러올 수 없습니다"로 자주 실패했습니다.

**원인 분석.** PyKRX는 첫 호출 때 KRX에 지연 로그인하는데 약 8초가 걸리고, 세션은 한 시간마다 만료됩니다. 가격 밴드는 시세·일봉·수급을 `asyncio.gather`로 동시에 요청하고 각각 10초 제한(`optional_data(…, 10)`)을 두는데, 세 요청이 모두 같은 로그인을 기다리다 제한 시간을 넘겼습니다.

**해결 방안.**
- [`PykrxMarketData.keep_session()`](backend/broker/pykrx_source.py)이 클래스 수준 `threading.Lock`으로 로그인을 직렬화합니다.
- FastAPI lifespan이 백그라운드 작업 [`keep_krx_session`](backend/main.py)을 띄워 300초마다 세션 만료 시각을 확인하고, 남은 시간이 900초 미만이면 미리 갱신합니다.

**개선 결과.**
- 요청 경로에서 로그인 대기가 사라져, 조회가 처음부터 10초 제한을 온전히 씁니다.
- `[측정 수치 기입 필요: 예) KIS 키 없는 환경에서 가격 밴드 첫 요청 소요 시간 OO초 → OO초, 실패율 OO% → OO%]`

### 4.4 기타 최적화와 방어 로직

| 문제 | 원인 | 해결 | 근거 |
| --- | --- | --- | --- |
| 요청이 취소되면 GPU 세마포어 permit이 너무 일찍 반환됨 | `asyncio` 취소로는 이미 실행 중인 스레드를 멈출 수 없습니다. 기다리던 코루틴이 취소되며 permit을 반환하면, 실제로는 아직 GPU를 쓰는 중인데 다음 작업이 동시에 GPU에 들어갑니다. | `_gpu_call`이 스레드 작업을 `asyncio.shield`로 감싸고, **스레드가 실제로 끝났을 때** `add_done_callback`에서 permit을 반환합니다. | `dart_rag.py`, `test_fp16_models_and_serial_inference_even_when_caller_is_cancelled` |
| Windows에서 비동기 psycopg 실패 | Uvicorn은 Windows에서 기본으로 `ProactorEventLoop`를 쓰는데 비동기 psycopg가 이를 지원하지 않습니다. | `server.py`가 `loop="asyncio:SelectorEventLoop"`과 `workers=1`을 고정합니다. Docker `start.sh`도 같은 진입점을 씁니다. | `3a9f8f8`, `test_backend_server.py` |
| 컨테이너를 재시작할 때마다 기동이 외부 API 속도에 묶임 | `start.sh`가 매번 KRX·DART 전체 스냅샷을 내려받은 뒤에야 서버를 띄웠습니다. | `--check-populated`로 DB만 확인해, 테이블이 비었을 때만 동기화를 기다리고 데이터가 있으면 백그라운드로 갱신합니다. | `ca9321b`, `backend/start.sh` |
| `requirements.txt`가 한 줄만 바뀌어도 수 GB짜리 torch 휠을 다시 받음 | 설치 레이어가 무효화되고 `--no-cache-dir`로 pip 캐시도 없었습니다. | BuildKit `RUN --mount=type=cache,target=/root/.cache/pip`을 씁니다. 이미지 크기는 그대로이고 휠은 재사용됩니다. | `8ceb7b3`, `Dockerfile` |
| 백엔드가 준비되기 전에 프론트엔드가 먼저 붙음 | `depends_on`이 컨테이너 시작만 기다렸습니다. | 백엔드 `/health/ready` 헬스체크(`start_period: 120s`)가 통과한 뒤에 프론트엔드를 시작합니다. | `f325859`, `docker-compose.yml` |
| 증권사 API 호출 제한 | 병렬 수집이 KIS에 동시 호출을 몰아 보내면 제한 응답(`EGW00201`, `EGW00133`)이나 429·5xx가 돌아옵니다. | 프로세스 공유 `Semaphore(2)`로 동시 호출을 2개로 묶고, 408·429·5xx와 위 응답 코드는 0.25초 → 0.5초 → 1초 간격으로 재시도합니다. | `broker/kis.py` |
| Fast Path 첫 토큰 지연 | (당시) 라우터 LLM 응답 시간이 단순 조회의 첫 토큰을 늦췄습니다. | 처음에는 정규식 분류가 `fast_lookup`이면 LLM 대기를 250ms로 제한했고, 이후 라우터 LLM 자체를 없애 분류를 정규식만으로 합니다. Fast Path는 DART·ECOS·RAG·ETL을 거치지 않습니다. | `portfolio_graph.router_node`, `test_fast_path_stream_and_latency` |

---

## 5. 엔지니어링 구현 포인트

- **SSE 이벤트 프로토콜**: `status`(노드·단계·`task_id`), `token`, `price_bands`, `error`, `done`의 5종입니다. 실패할 때도 `error` 다음에 `done(ok=false)`을 보내, 클라이언트가 스트림 종료를 항상 같은 방식으로 처리합니다. `stock_worker`의 시작 이벤트에만 종목 코드와 이름을 싣고, 이후 단계에는 클라이언트 reducer가 `task_id` 기준으로 이어 붙입니다.
- **fetch 기반 SSE 파서**: `EventSource`는 커스텀 헤더(PIN)를 보낼 수 없어서 [`readChatEvents`](frontend/lib/chat-stream.ts)를 직접 구현했습니다. 청크 경계에서 `\r\n`이 나뉘는 경우까지 처리합니다.
- **점진적 결과 전송**: 가격 카드는 로컬 엔진 결과(현재가·20일선·평균 변동폭·5일 수급)를 먼저 `price_bands` 이벤트로 보냅니다. 이어서 지표·뉴스·공시를 모아 분석가를 호출하고, 검증을 통과한 2주 카드를 `done`으로 보냅니다. 결과는 종목·기준 거래일 키로 Redis에 캐시되어 채팅이 같은 카드를 재사용합니다. LLM이 실패해도 첫 결과는 이미 화면에 있습니다.
- **LLM 없이 완결되는 리포트**: [`report.diagnosis_report`](backend/report.py)는 시뮬레이션, 20일선 시나리오, 수급, 희석률, 점수, 오버행 공시 링크를 결정론적으로 만듭니다. LLM 요약은 그 뒤에 덧붙는 선택 항목입니다(`test_total_llm_outage_streams_scores_simulation_and_disclosure_evidence`).
- **DART 표 청킹**: `rowspan`·`colspan`을 펼치고, 중첩 표를 분리하고, 셀 안의 `|`를 이스케이프합니다. 1,800자를 넘는 표는 헤더 행을 모든 청크에 복제합니다. 헤더 자체가 너무 넓으면 열 단위로 쪼개 값이 항상 자기 열 제목 아래 있게 합니다. DART가 `<th>` 대신 `<td>`로 헤더를 쓰는 경우와 `cp949` 인코딩도 처리합니다.
- **매수 시뮬레이션 자연어 파싱**: 보유 종목명·코드는 긴 이름부터 정규식으로 매칭하고, 예산은 `%`, `퍼센트`, `원`, `만원`, `억원` 중 정확히 하나만 받습니다. 모호하면 계산하지 않고 다시 묻는 메시지를 돌려줍니다. 계산은 증권사 장부가(`purchase_amount`)를 기준으로 해, 반올림된 평단가가 원가를 바꾸지 않습니다.
- **캔들 폴링 간격 서버 지정**: 10분봉 응답의 `X-Candle-Poll-After` 헤더는 `exchange_calendars`의 XKRX 캘린더로 계산합니다. 장중에는 15초, 장 마감 후에는 다음 개장까지의 초를 알려 줍니다.
- **종목 검색 정렬**: 코드 정확 일치 → 이름 정확 일치 → 접두 일치 → 부분 일치 순으로, 같은 순위는 이름 길이 순으로 최대 8건을 반환합니다.
- **보호예수 대체 경로**: 금융위원회 보호예수 API(`isin_cd`)가 실패하면 DART "증자결정"·"증권발행실적보고서"에서 해제일과 물량을 추출합니다.
- **뉴스 정제**: 제목에 종목명이 없는 기사는 제외하고, 제목이나 원문·네이버 링크가 겹치는 기사는 최신 기사 하나만 남깁니다.

---

## 6. 로컬 실행과 환경 설정

### 사전 요구사항

| 항목 | 버전 |
| --- | --- |
| NVIDIA GPU + 드라이버 | CUDA 12.8 지원 (Compose의 `gpus: all`) |
| Docker | Compose v2, BuildKit |
| Python (로컬 개발) | 3.11 (`uv venv`) |
| Node.js (로컬 개발) | 22.18 이상 (`package.json` `engines`) |

### 6.1 Docker Compose

```powershell
Copy-Item .env.example .env
```

`.env`에서 최소한 다음 값을 지정합니다.

| 변수 | 용도 |
| --- | --- |
| `POSTGRES_PASSWORD` | 필수. 비어 있으면 Compose가 기동을 거부합니다. |
| `APP_ACCESS_PIN` | 대시보드 접속 PIN |
| `BACKEND_INTERNAL_TOKEN` | 프록시와 백엔드 사이 내부 토큰(32자 이상). dev.py는 비면 자동 생성, Docker는 필수 |
| `DART_API_KEY`, `FSC_SERVICE_KEY` | 종목 마스터 동기화에 둘 다 필요합니다. `FSC_SERVICE_KEY`는 공공데이터포털 일반 인증키(Decoding)이며, KRX상장종목정보·주식시세정보·증권상품시세정보·주식발행정보 각각에 활용신청이 필요합니다. |
| `BOT_ENGINE_DIR` | 선택. 봇 화면이 쓰는 시험판 엔진 폴더(예: `data/signal_spike`). 비우면 봇은 계산하지 않고 이유를 보여 줍니다. 가상 계좌가 봇 B를 쓰면 `v90_live.py`와 `v90_bot.py`, 봇 C를 쓰면 여기에 `v91_mix.py`와 `v99_live.py`, 봇 E를 쓰면 거기에 `v113_live.py`, 봇 S를 쓰면 `v122_live.py`와 `v124_live.py`, 봇 M을 쓰면 `v113_live.py`에 더해 `v135_live.py`, 봇 P를 쓰면 거기에 `v149_live.py`, 봇 Q를 쓰면 거기에 `v164_peer.py`와 `v165_live.py`, 봇 R을 쓰면 거기에 `v254_live.py`, 봇 T를 쓰면 거기에 `v351_live.py`까지 있어야 합니다. 봇 M, P, Q, R, T는 저녁마다 FRED에서 나스닥과 공포지수(VIX) 공개 자료를 받습니다. |
| `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET` | 기본 계좌 공급자(`BROKER_PROVIDER=toss`) |
| `DASHSCOPE_API_KEY`, `GEMINI_API_KEY` | LLM. 비어 있어도 진단은 로컬 결과와 경고로 완료됩니다. |

```powershell
docker compose up -d --build
docker compose ps
```

브라우저에서 [http://127.0.0.1:3000](http://127.0.0.1:3000)을 열고 PIN을 입력합니다.

기동 순서는 다음과 같습니다.
1. 새 PostgreSQL 볼륨에 `001_module1.sql`, `004_module4.sql`이 적용됩니다.
2. 백엔드 `start.sh`가 `004`, `005` 마이그레이션을 다시 적용합니다(멱등).
3. `DART_API_KEY`와 `FSC_SERVICE_KEY`가 모두 있으면, `stock_master`가 비어 있을 때만 동기화를 마친 뒤 서버를 띄웁니다. 데이터가 있으면 백그라운드에서 갱신합니다. 동기화가 실패해도 서버는 뜹니다.
4. 프론트엔드는 백엔드 `/health/ready`가 통과한 뒤 시작합니다.

GPU 모델 파일은 `data/huggingface`, DB와 Redis 데이터는 `data/postgres`, `data/redis`에 저장됩니다. Compose 내부 기본 주소는 PostgreSQL `db:5432`, Redis `redis:6379`, FastAPI `http://backend:8000`입니다. 바꾸려면 `COMPOSE_PGHOST`, `COMPOSE_PGPORT`, `COMPOSE_REDIS_URL`, `COMPOSE_BACKEND_INTERNAL_URL`을 설정합니다.

### 6.2 계좌 공급자

**토스증권 (기본값).** 토스증권 웹의 설정 → Open API에서 발급한 Client ID와 Client Secret을 `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`에 입력합니다. 종합매매 계좌가 하나면 자동 선택합니다. 여러 개면 계좌 목록 API의 `accountSeq`를 `TOSS_ACCOUNT_SEQ`에 지정합니다. 설정을 바꾼 뒤 `docker compose up -d backend`를 실행합니다. [토스증권 공식 API 가이드](https://developers.tossinvest.com/docs)

토스증권 API는 전체 예수금을 제공하지 않습니다. 그래서 요약에는 국내 주식 평가액만 표시하고, 전체 계좌 기준 현금 비중과 시뮬레이션 예상 비중은 표시하지 않습니다.

**한국투자증권 (KIS).** `BROKER_PROVIDER=kis`로 바꿉니다. 실전 계좌만 쓸 때는 `IS_VIRTUAL=false`, `KIS_APP_KEY`, `KIS_APP_SECRET`, `KIS_ACCOUNT_NO`를 입력합니다. 계좌 상품 코드 기본값은 `01`입니다. `KIS_VIRTUAL_*`는 시연·테스트에서 모의 계좌를 쓸 때만 필요하며, 모의 계좌를 써도 시세 조회에는 실전 앱 키가 필요합니다.

> `IS_VIRTUAL` 기본값은 `.env.example`에서 `false`, `docker-compose.yml`에서 `true`입니다. Compose는 `.env`에 적힌 값을 우선 적용하므로, `.env.example`을 복사해 사용하면 `false`가 적용됩니다.

**시장 데이터.** 두 공급자 모두 KIS 실전 키가 있으면 KIS로 시세·일봉·수급을 조회하고, 실패하거나 키가 없으면 PyKRX로 조회합니다. PyKRX 인증 데이터에는 `KRX_ID`, `KRX_PW`가 쓰입니다.

나머지 환경 변수(ECOS, 네이버 뉴스, 모델 이름 등)는 [`.env.example`](.env.example)의 주석을 참고합니다.

### 6.3 로컬 개발

처음 한 번 가상환경을 만듭니다.

```powershell
uv venv --python 3.11 --seed .venv
```

```powershell
.\.venv\Scripts\pip.exe install -r tests/requirements.txt
```

이후에는 명령 하나로 개발 스택을 띄웁니다. `frontend/node_modules`가 없거나 lock 파일과 다르면 스크립트가 `npm ci`를 먼저 실행합니다.

```powershell
.\.venv\Scripts\python.exe scripts/dev.py
```

[`scripts/dev.py`](scripts/dev.py)의 동작은 다음과 같습니다.
1. `.env`를 읽습니다. 셸에 이미 설정된 환경 변수가 `.env`보다 우선합니다.
2. `docker-compose.dev.yml`로 DB(`127.0.0.1:${PGPORT:-55432}`)와 Redis(`127.0.0.1:56379`)를 띄웁니다.
3. 마이그레이션을 적용하고, `stock_master`가 비어 있을 때만 동기화합니다.
4. FastAPI(자동 리로드, http://127.0.0.1:8000)와 Next.js(http://127.0.0.1:3000), 봇 계산 프로세스를 함께 실행합니다. 봇은 화면의 스위치를 켜기 전까지 아무것도 하지 않습니다.

Ctrl+C를 누르면 모두 함께 종료되고 DB와 Redis는 계속 실행됩니다.

스키마 변경은 `backend/migrations/`에 다음 번호 파일(`010_이름.sql`)로 추가하고, 이미 적용한 파일은 고치지 않습니다. [`schema_migrations.py`](backend/schema_migrations.py)가 `schema_migrations` 이력 테이블에 없는 파일만 번호순으로 적용하고, 고친 파일은 checksum이 달라 오류로 멈춥니다. 이력이 없던 기존 DB는 첫 실행 때 이미 있는 스키마를 감지해 이력만 채우고(baseline) 다시 실행하지 않습니다.

| 옵션 | 동작 |
| --- | --- |
| `--sync` | 종목 마스터를 강제로 다시 동기화 |
| `--api-only` | FastAPI만 실행 |
| `--api-port`, `--web-port` | 포트 변경. Compose의 프론트엔드가 3000을 쓰고 있으면 `--web-port 3001` |
| `--no-reload` | 백엔드 자동 리로드 끄기 |
| `--no-infra` | Docker 대신 직접 설치한 PostgreSQL·Redis 사용(`.env`의 `PGHOST`, `PGPORT`, `REDIS_URL`) |

**봇 쓰는 법.** `.env`에 `BOT_ENGINE_DIR`을 적고 `scripts/dev.py`로 사이트를 켠 뒤 http://127.0.0.1:3000/bot 에서 스위치를 켭니다. 거래일 저녁 8시 35분부터 다음 거래일 아침 7시 50분 사이에 한 번 계산하므로 그때 PC와 사이트가 켜져 있어야 합니다. 주문은 직접 해야 합니다. 가상 계좌는 '처음부터 다시 시작'에서 봇 B(기본)나 봇 Y를 고릅니다. Docker Compose로 띄운 사이트에는 엔진이 없어 봇이 계산하지 않습니다. 설계는 [`docs/bot_design.md`](docs/bot_design.md)에 있습니다.

백엔드만 따로 실행할 때는 `python -m backend.server [--reload]`를 사용합니다. Linux·macOS에서는 `./.venv/bin/python scripts/dev.py`로 실행합니다.

### 6.4 요청 지표

채팅 요청마다 `request_id`(12자리 16진수)를 발급해 응답 헤더 `X-Request-ID`와 SSE `done`·`error`에 싣고, 요청 하나당 지표 한 줄을 `data/metrics/requests-YYYY-MM-DD.jsonl`(KST 날짜)에 덧붙입니다. 화면의 오류 문구 끝에 `(요청 ID: …)`가 붙으므로 그 ID로 해당 줄을 찾을 수 있습니다.

- **기록 항목**: 의도, 대상 종목 수, 성공·실패·중단 상태, 단계별·전체 소요 시간, 모델별 LLM 호출 수·실패 수·입력/출력 토큰, Gemini 전환 여부와 사유 종류(`quota`·`timeout`·`server_error`·`no_dashscope_key`), 남은·Drop된 주장 수와 Drop된 문장 수, 경고 수, 로컬 리포트 대체 여부.
- **기록하지 않는 것**: 질문 원문, 계좌번호, 금액, API 키·토큰, 경고 문구, 예외 메시지, 종목명·코드.
- **보존**: 무기한이며 자동 삭제는 없습니다. 지표를 쓰다 실패해도 채팅 답변은 정상적으로 나갑니다.
- **위치 변경**: `METRICS_DIR` 환경 변수. Compose는 `./data/metrics`를 백엔드 컨테이너의 `/app/data/metrics`에 연결합니다.

기간별 집계(성공·대체·로컬 리포트·Drop 비율, p50/p95 지연, 모델별 토큰 합계)는 다음 명령으로 봅니다. `--by`는 `day`(기본)·`week`·`month`·`all`, `--since`·`--until`은 `YYYY-MM-DD`입니다.

```powershell
.\.venv\Scripts\python.exe scripts\report_metrics.py --by day
```

---

## 7. 평가와 테스트

### 7.1 RAGAS 공시 20건 (Module 8)

OpenDART 공개 공시에서 5개 유형(전환사채·신주인수권부사채 발행, 유상증자, 최대주주 변경, 단일판매·공급계약 체결, 영업잠정실적)마다 4개 발행사씩 골랐습니다. 각 사례에는 DART 접수번호와 원문 URL, 질문, 기준 답변, 관련·비관련 사실 발췌가 있습니다. [평가 데이터셋](data/eval/ragas_benchmark_20.json)

| 지표 | 목표 | 오프라인 dry-run | 실측 |
| --- | ---: | ---: | --- |
| Faithfulness | ≥ 0.90 | 1.0000 | **0.7600 (미달)** |
| Context Precision | ≥ 0.85 | 1.0000 | 0.9750 |
| 정형 수치 오차율 | 0.0% | 0.0% (0/80) | 0.0% (0/80) |

**실측 결과 (2026-12-06, 목표 미달).** 결과 파일은 `data/eval/results/ragas_live_2026-12-06.json`이며, git이 무시하는 경로라 저장소에는 없습니다.
- 실행 조건: commit `3e4cdc6`, 20건, 답변 모델 `qwen4-35b-a3b`, Judge `gemini-3.5-flash-lite`(호출 간격 13초), CUDA GPU, 일회용 pgvector 컨테이너.
- 답변 모델 실패(로컬 리포트 대체) 0건, Gemini 대체 응답 0건.
- Faithfulness는 사례별 0.5652~1.0000이고, 0.90 이상은 20건 중 5건입니다.
- Context Precision은 `control_change-4` 한 건만 0.5000이고 나머지 19건은 1.0000입니다.
- 미달 원인은 아직 분석하지 않았습니다.

- **dry-run**: 고정된 검색 순위와 발췌 답변으로 점수를 계산합니다. 실제 그래프, 가격 카드 빌더, 답변 검증, SSE 토큰 재구성, 최종 Markdown 채점은 두 모드 모두에서 실행됩니다. 분석가는 두 모드 모두 막아 카드를 로컬 카드로 고정하므로 비교 실행에서는 답변 모델만 달라집니다.
- **수치 채점**: 오버행 희석률, 보유 평단가, 예상 평단가, 100점 스코어카드를 각각 `Decimal`로 대조합니다(20건 × 4항목 = 80). 예상 평단가는 화면의 시뮬레이션 줄에서, 나머지는 답변 모델에 보낸 계좌와 점수 근거에서 읽고, 누락·중복·불일치는 각각 오류로 집계합니다.
- **실측**: 연결한 PostgreSQL의 임시 스키마에 발췌 코퍼스를 색인하고 운영 코드의 임베딩·하이브리드 검색·리랭킹·답변 생성을 실행합니다. public 스키마에 pgvector가 활성화된 DB, 스키마 생성 권한, CUDA GPU, `GEMINI_API_KEY`가 필요합니다. RAGAS는 Gemini 클라이언트로 채점하므로 Judge는 `JUDGE_MODEL`과 따로 `--judge-model`(기본 `gemini-3.5-flash-lite`)로 정합니다. 무료 티어(분당 5회)에 맞춰 Judge 호출 사이에 `--judge-interval`(기본 13초) 간격을 두고, 429·`RESOURCE_EXHAUSTED`를 받으면 65초 기다렸다가 최대 3번 다시 호출합니다. `--output`을 주면 보고서를 UTF-8 JSON으로 저장하고, 보고서의 `run`에 실행 commit·시작 시각·호출 간격을 남깁니다. `--answer-model`은 실행 동안만 `ANSWER_MODEL`을 바꾸고, 결과 JSON에 `answer_model`·`judge_model`을 기록합니다. [RAGAS Faithfulness](https://docs.ragas.io/en/v0.3.9/concepts/metrics/available_metrics/faithfulness/) · [RAGAS Context Precision](https://docs.ragas.io/en/v0.3.9/concepts/metrics/available_metrics/context_precision/)

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/eval_ragas.py --dry-run --format markdown
```

```powershell
.\.venv\Scripts\pip.exe install -r scripts/requirements-eval.txt
```

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/eval_ragas.py --judge-model gemini-3.5-flash-lite --format markdown
```

```powershell
.\.venv\Scripts\python.exe -m scripts.eval_ragas --answer-model qwen4-35b-a3b
.\.venv\Scripts\python.exe -m scripts.eval_ragas --answer-model gemini-3.8-flash
```

### 7.2 SSE 지연시간

| 지표 | 목표 | 오프라인 시뮬레이션 | 실측 |
| --- | ---: | ---: | --- |
| TTFE (첫 `status`) | ≤ 0.5초 | 0.120초 | 0.039초 |
| Fast Path TTFT (첫 비어 있지 않은 `token`) | ≤ 1.0초 | 0.350초 | 0.644초 |
| Deep Analysis Warm Cache (`done`까지) | ≤ 12.0초 | 8.000초 | **24.894초 (미달)** |
| Deep Analysis Cold Cache (`done`까지) | ≤ 25.0초 | 18.000초 | **25.536초 (미달)** |

**실측 결과 (2026-12-06, 목표 미달).** 결과 파일은 `data/eval/results/latency_live_2026-12-06.json`이고, 실행 조건은 같은 이름의 `.meta.json`에 있습니다. 두 파일 모두 git이 무시합니다.
- 실행 조건: commit `e3811ab`, 토스 실계좌(조회만 함, 매핑된 주식 1종목), 표본 Fast 3회·Warm 3회·Cold 1회, 답변 모델 `qwen4-35b-a3b`, CUDA GPU, 일회용 pgvector·Redis 컨테이너.
- Cold는 공시 청크·카드 기록·Redis를 비운 상태에서 쟀습니다. 백엔드 로그의 모델 예열(`startup.warm_models`)이 끝난 뒤 시작했습니다.
- Warm 3회는 18.154초, 22.577초, 24.894초입니다.
- 백엔드 로그를 보면 심층 진단 시간 대부분은 답변 LLM 호출(12~15초)입니다. 공시 본문 근거 수집은 Warm에서도 약 4초 걸렸습니다.
- 수치는 계좌 하나와 표본 몇 개로 잰 값이라, 보유 종목 수와 LLM 응답 시간에 따라 달라집니다.

TTFE, Fast Path TTFT, Warm Cache는 표본의 최댓값을 사용하고 Cold Cache는 1회 측정합니다. dry-run은 가상 시계와 분할된 SSE 프레임으로 파서와 집계를 재현합니다.

실측은 직접 접근할 수 있는 FastAPI와 일회용 테스트 DB를 씁니다. 최근 90일에 공시가 있는 주식으로 테스트 계좌를 구성하고, 테스트 DB는 대상 기업의 최근 공시 청크가 없는 상태에서 시작합니다. 스크립트는 Fast Path 다음에 Cold를 실행해 청크 적재를 확인하고, 같은 계좌로 Warm을 반복합니다. `LATENCY_TEST_DSN`에는 FastAPI와 같은 DB의 접속 문자열을 지정하고, `--corp-code`는 실제 보유 종목마다 반복합니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/benchmark_latency.py --dry-run --format markdown
```

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/benchmark_latency.py --base-url http://127.0.0.1:8000 --corp-code 00126380 --samples 3 --format markdown
```

두 스크립트는 기본적으로 JSON을 출력합니다. 종료 코드 0은 목표 충족, 1은 목표 미달, 2는 설정 또는 실행 오류입니다.

### 7.3 2주 가격 카드 적중률

선택 종목의 카드는 기준일마다 [`price_card_log`](backend/migrations/006_price_card_log.sql)(종목·기준일당 한 행)에 AI 값과 같은 날 로컬 값을 함께 기록합니다. 10거래일이 지나면 확정된 일봉으로 채점합니다. 매수가 유지(기간 최저가 ≥ low × 0.99)와 매도가 도달(기간 최고가 ≥ high)을 AI 카드와 로컬 카드로 나눠 비교해, AI가 로컬 계산보다 나은지 수치로 확인합니다.

백엔드가 기동 직후와 평일 15:45 KST에 자동으로 채점합니다. 이미 채점한 행은 건너뛰고, 미완성 봉은 채점하지 않으며, 놓친 날은 다음 실행에서 따라잡습니다. 집계는 `GET /api/v1/price-cards/hit-rate`로 읽습니다. `days=30|90|all`(기본 90)과 선택 항목 `stock_code`를 받고, 응답에는 `scored`, `pending`, `min_sample`, `last_scored_at`, `metrics[].ai`·`local_same`·`local_all`(각 `{hits, total, rate}`), `stocks[]`(종목별 같은 집계)가 들어 있습니다. AI 적중률은 레벨이 분석가에게서 나온 행만 세고, `rate`는 소수 첫째 자리까지 반올림(half-up)한 Decimal 문자열입니다. 채점된 카드가 20건 미만이면 표본이 적다는 안내를 보여 줍니다. 대시보드의 "카드 적중률" 패널이 이 값을 AI와 로컬 막대로 보여 줍니다. 아래 수동 스크립트도 그대로 쓸 수 있습니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/score_price_cards.py
```

### 7.4 채팅 답변 할루시네이션 검증기

**현재 상태: Judge 보정은 통과했고, 답변 검증은 축약 1회 실행에서 기준을 통과하지 못했습니다.** 아래 결과 JSON은 git이 무시하는 `data/verify/`에만 있으므로 파일명과 실행 commit을 함께 적습니다. 두 실행 모두 작업 트리에 커밋하지 않은 변경이 있는 상태(`dirty=true`)였습니다.

| 실행 | 결과 |
| --- | --- |
| Judge 보정 `calibration-20261204-164725-626830.json` (commit `8fb7323`) | **통과.** `qwen3.8-max`, 라벨 80개, 거짓 검출률 100% (40/40), 오탐률 5% (2/40), `error` 0건 |
| 답변 검증 `run-20261204-180643-081630.json` (commit `c731c36`) | **미통과, 판정 없음(`passed=null`).** `--repeat 1` 축약 실행(`reduced=true`)이라 30문항 × 1회만 돌았고 PRD의 3회가 아닙니다. 답변 모델은 운영 기본값 `qwen4-35b-a3b`가 아닌 `qwen3.7-flash`이고, 대체 모델 응답은 0건입니다 |

| 기준 | 이전 `run-20261204-171147-213911.json` (commit `ed7c874`) | 최신 `run-20261204-180643-081630.json` (commit `c731c36`) |
| --- | ---: | ---: |
| `contradicted`·`unsupported` 0건 | 5 ✗ | 4 ✗ |
| `mislabeled` 0건 | 55 ✗ | 39 ✗ |
| 입력에 없는 숫자 0건 | 0 ✓ | 1 ✗ |
| 질문의 부분에 답함 95% 이상 | 86.36% ✗ | 97.73% ✓ |
| 번호·지시·시각 위반 0건 | 0 ✓ | 0 ✓ |
| `error` 0건 | 0 ✓ | 0 ✓ |
| 완료 문항 | 30/30 | 30/30 |

답변 지시문을 보강한 뒤(commit `c731c36`) `mislabeled`와 답하지 않은 질문 부분은 줄었지만, 입력에 없는 숫자가 1건 새로 나왔습니다. 최신 실행의 문제 사유는 직접 근거(`direct`) 표시 오류 30건, `fact` 표시 오류 8건, 숫자 1건, 기타 4건으로, 주장 표시를 잘못 붙이는 문제가 가장 큽니다. 통과를 주장하려면 이 문제를 고친 뒤 운영 답변 모델 `qwen4-35b-a3b`로 `--repeat 3` 전체 실행을 다시 해야 합니다.

[`verify_answers.py`](scripts/verify_answers.py)는 서비스가 호출하지 않는 스크립트입니다. 가상 회사·기사·공시·계좌로 만든 [문항 30개](data/eval/answer_cases.json)에 실제 답변 코드를 3회씩 돌리고, `JUDGE_MODEL`이 답변 하나의 주장 전체를 한 번의 호출로 받아 문장별로 인용 근거와 대조하고, 질문의 각 부분에 답했는지는 따로 한 번 판정합니다. 라벨 80개로 Judge를 재는 보정도 라벨을 문항별로 묶어 같은 방식으로 판정합니다. 묶음 응답의 판정 개수가 맞지 않으면 그 묶음 전체가 `error`입니다. 런타임 검사가 잡지 못하는 반대 방향, 다른 회사의 일, 없는 인과, 오래된 자료, 잘못된 fact·direct·concept 표시, 바뀐 전제를 봅니다.

| 항목 | 기준 |
| --- | --- |
| 검증기의 거짓 검출률 / 오탐률 ([라벨 80개](data/eval/verifier_labels.json)) | 95% 이상 / 10% 이하 |
| `contradicted`·`unsupported`, `mislabeled`, 입력에 없는 숫자, 번호·지시·시각 위반, `error` | 각각 0건 |
| 질문의 부분에 답함 | 95% 이상 (로컬 리포트는 답하지 않은 것) |
| 실행 | 90회 모두 그 모델의 답 (대체 모델이 답한 실행은 세지 않음) |

통과 여부는 사용자에게 보이는 검사 후 답변으로 정하고, 검사 전 원본의 판정은 따로 집계합니다. 0건은 이 문항에서 발견되지 않았다는 뜻이며 할루시네이션이 없다는 증명은 아닙니다. Judge(qwen3.8-max)는 답변 모델(qwen4-35b-a3b)과 같은 Qwen 계열이라 Qwen 답변을 너그럽게 채점하는 편향이 있을 수 있습니다. 무료 토큰 한도 안에서 돌리려고 받아들인 편향입니다. Judge 호출이 Gemini로 넘어가면 그 판정은 실패로 셉니다. Judge가 Qwen이면 `--calibrate`에는 `DASHSCOPE_API_KEY`만 필요하고, `--run`은 답변의 Gemini 대체 경로 때문에 `GEMINI_API_KEY`도 필요합니다.

1. 검수 파일을 만들어 라벨 80개를 사람이 확인하고 `verifier_labels.json`의 `reviewed`를 `true`로 바꿉니다. LLM을 호출하지 않습니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/verify_answers.py --review
```

2. Judge 자체를 검증합니다(유료). `--yes` 없이 실행하면 호출 횟수만 보여 줍니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/verify_answers.py --calibrate
```

3. 같은 Judge 모델·프롬프트·라벨로 통과한 결과가 있어야 답변을 검증할 수 있습니다(유료). 다른 모델은 `--answer-model`로 따로 돌립니다. `--repeat N`으로 문항당 답변 횟수(기본 3)를 바꿀 수 있고, 3보다 작으면 결과에 `repeat`과 함께 축소 실행으로 남고 통과 판정을 내지 않습니다.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/verify_answers.py --run
```

결과 JSON은 git이 무시하는 `data/verify/`에 남습니다. 종료 코드는 0 통과, 1 미달, 2 시작하지 않음, 3 축소 실행(`--limit`, 또는 3보다 작은 `--repeat`)이라 판정 없음입니다. 답변 모델·프롬프트·근거 형식이 바뀌면 다시 돌립니다.

### 7.5 테스트 스위트

| 영역 | 내용 |
| --- | --- |
| Python (pytest 354개, [CI](.github/workflows/ci.yml)에서 전부 실행: 단위 338개 + `db` 마커 PostgreSQL 통합 테스트 16개) | Decimal 계산 경계값, 스키마 제약, 정정공시 순서 역전 재적재, 원문 없는 공시(014) 건너뛰기, 표 청킹, 하이브리드 검색 실행계획, GPU 직렬화·취소, 분산 락, LLM 대체 경로, 빈 Fan-Out, 가드레일, LLM 전면 장애, 소스별 장애 격리, 커넥션 풀 상태 초기화 |
| 프론트엔드 (`node --test`) | PIN 프록시, JSON 프록시 에러 차단, SSE 파서, 진단 reducer, 진행 단계 라벨 |
| E2E 스모크 | FP16 VRAM 피크 측정 + 임시 루프백 서버에서 FastAPI·Next.js 실제 HTTP 스트림 검증 |

```powershell
.\.venv\Scripts\python.exe -m pytest
```

```powershell
npm --prefix frontend test
```

```powershell
npm --prefix frontend run build
```

DB 통합 테스트는 기본적으로 내장 PostgreSQL 18(`embedded-postgres`)을 띄우고, 띄울 수 없으면 안내와 함께 건너뜁니다. `MODULE4_TEST_DSN`을 지정하면 그 DB에 별도 스키마를 만들고 끝나면 삭제합니다. 테스트가 `TRUNCATE`를 실행하므로 운영 DB(`.env`의 `POSTGRES_DB`, `finguard`)와 평가 DB(`finguard_eval`)로는 실행을 거부합니다([tests/db_guard.py](tests/db_guard.py)).

기준 버전은 CI와 compose가 함께 쓰는 PostgreSQL 15(`pgvector/pgvector:0.8.7-pg15`)입니다. PG15에서 확인할 때는 compose DB 대신 일회용 컨테이너를 쓰는 것을 권장합니다. 데이터 볼륨이 없어 멈추면 사라지고, 포트와 DB 이름이 달라 운영·평가 DB와 섞이지 않습니다. 새 PowerShell 창에서 실행합니다(`PGDATABASE`·`PGUSER`가 `finguard`이면 거부됩니다).

```powershell
docker run -d --rm --name finguard-pytest -e POSTGRES_USER=pytest -e POSTGRES_PASSWORD=pytest -e POSTGRES_DB=finguard_test -p 127.0.0.1:55499:5432 pgvector/pgvector:0.8.7-pg15
```

```powershell
do { Start-Sleep 1; docker exec finguard-pytest pg_isready -q -h 127.0.0.1 -U pytest -d finguard_test } until ($LASTEXITCODE -eq 0)
```

```powershell
$env:MODULE4_TEST_DSN = 'host=127.0.0.1 port=55499 user=pytest password=pytest dbname=finguard_test'
```

```powershell
.\.venv\Scripts\python.exe -m pytest
```

```powershell
docker stop finguard-pytest
Remove-Item Env:MODULE4_TEST_DSN
```

최종 스모크는 스크립트가 임시 PIN과 포트를 지정합니다. Hugging Face 캐시가 이미 준비된 환경에서는 `HF_HUB_OFFLINE=1`을 추가할 수 있습니다.

```powershell
npm --prefix frontend run build
$env:HF_HOME = Join-Path $PWD 'data/huggingface'
.\.venv\Scripts\python.exe -X utf8 scripts/smoke_test_e2e.py
```

---

## 8. 알려진 한계

- **할루시네이션 검증 미통과**: Judge 보정은 통과했지만 답변 검증은 `qwen3.7-flash`로 돌린 축약 1회 실행에서 `contradicted`·`unsupported` 4건, `mislabeled` 39건, 입력에 없는 숫자 1건이 남았고, 운영 답변 모델 `qwen4-35b-a3b`로는 아직 돌리지 않았습니다. 런타임 검사는 주장의 내용을 자료와 대조하지 않으므로 [오프라인 검증기](#74-채팅-답변-할루시네이션-검증기)를 통과하기 전에는 완료로 보지 않습니다.
- **실측 지표 미기록**: RAGAS와 지연시간은 dry-run 결과만 있습니다. 실측 값은 위 표의 플레이스홀더에 기록해야 합니다.
- **종목 마스터 갱신 주기**: 종목 마스터는 서버를 재시작할 때만 갱신됩니다. 운영 환경이라면 스케줄러로 매일 정해진 시각에 갱신하는 편이 맞습니다.
- **토스증권 예수금**: 토스증권 연결에서는 전체 예수금을 알 수 없어 현금 비중과 시뮬레이션 예상 비중을 표시하지 않습니다.
- **단일 사용자 전제**: `workers=1`과 GPU 직렬화는 단일 사용자 기준 설계입니다. 동시 사용자가 늘면 임베딩·리랭킹 대기열이 병목이 됩니다.
