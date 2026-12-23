# FinGuard AI 에이전트 협업 규칙

## 절대 수칙

1. Windows의 모든 Python 실행 및 패키지 설치는 반드시 `.venv\Scripts\python.exe` 및 `.venv\Scripts\pip.exe`만 사용한다. Linux·macOS와 Docker에서는 대응하는 `.venv/bin/python`, `.venv/bin/pip`를 사용한다.
2. `fastembed` 설치 및 사용을 금지한다. `BAAI/bge-m3`와 `BAAI/bge-reranker-v2-m3`는 `sentence-transformers`의 `SentenceTransformer`, `CrossEncoder`에서 `torch.float16`으로 직접 로드한다.
3. 모든 금융·수량·비중 계산에는 `float` 대신 Python `decimal.Decimal`만 사용한다. 유일한 예외로 매매 신호 모델 학습·추론 내부의 특징값·확률(SHAP 값 포함)은 `float`(numpy)를 허용한다. 화면·DB·답변 모델로 나가는 가격·수량·비중·수익률은 계속 `Decimal`만 쓰고, 경계에서 `Decimal(str(x))`로 바꾼다.
4. FastAPI Uvicorn은 `workers=1`로 실행한다. 임베딩과 리랭킹은 단일 공유 `gpu_semaphore = asyncio.Semaphore(1)`로 제어한다. 매매 신호 모델 학습·추론은 Uvicorn 밖의 별도 프로세스에서 CPU로만 돌린다.
5. 기능·수정 하나의 구현과 검증을 마치면 먼저 `git commit`하고, 다른 작업은 새 세션에서 시작한다.

## 명세와 변경 규칙

- 기본 명세는 `docs/finguard_ai_prd_v3.9.md`다. 구현 전에 해당 모듈의 요구사항과 완료 기준을 읽고 모듈 범위를 지킨다.
- `overhang_events`의 `UNIQUE NULLS NOT DISTINCT` 복합키와 `stock_master`의 `crno` 기반 우선주 `corp_code` 전파 규칙을 유지한다.
- LangGraph Fan-Out 대상이 비어 있으면 문자열 `"synthesizer_node"`를 반환한다. `verified_stock_results`에는 `operator.add` 리듀서를 추가하지 않는다.
- 가격 카드 분석가는 `ANALYST_MODEL=qwen3.7-plus`, 채팅 답변은 `ANSWER_MODEL=qwen4-35b-a3b`를 사용한다. 라우터·워커 LLM 호출은 없으며 의도 분류는 로컬 정규식이다.
- `FALLBACK_MODEL=gemini-3.8-flash`는 DashScope의 429·403·할당량 오류, 시간초과, 5xx에서 한 번만 호출하고 그래도 실패하면 로컬 결과를 낸다. 오프라인 답변 검증기의 Judge는 `JUDGE_MODEL=qwen3.8-max`(DashScope)이고 Gemini는 `FALLBACK_MODEL`로만 남긴다. Qwen 답변을 같은 Qwen 계열이 채점하는 편향은 무료 토큰 한도 때문에 받아들였다. Judge 호출이 Gemini로 넘어가 나온 판정은 검증기가 실패로 센다. RAGAS는 Gemini 클라이언트로 채점하므로 `scripts/eval_ragas.py --judge-model`(기본 `gemini-3.5-flash-lite`)을 따로 쓴다. `DASHSCOPE_API_KEY`, `DASHSCOPE_BASE_URL`, `GEMINI_API_KEY`의 실제 값은 로컬 `.env`에 설정한다. [모델 배치도와 환경변수 표](README.md#langgraph-워크플로우)
- 분석가·답변 모델의 외부 입력은 질문과 같은 대화의 직전 최대 3개 질문 원문(계좌번호 형태 숫자는 "(계좌번호 생략)"로 마스킹, 이전 답변 본문은 보내지 않음)·종목명·코드·수량·평단가·현재가·비중·수익률·예수금·총평가액·가격 카드·재료([P-n]·[NEWS-n]·DOC-N 공시 청크)·로컬 시뮬레이션으로 제한한다. 답변 모델에는 뉴스 본문, 당일 시세·거래량, 환율·금리, 종목 점수와 희석률, `[SIG-n]` 매매 신호 요약(신호일, 확률 순위, 진입 기준, 익절선·손절선·만료일, 주요 기여 특징, 모델 버전과 과거 검증 적중률. 확률 원값은 보내지 않음)을 더 보낼 수 있고 카드는 가격만 보낸다. 신호 요약은 `SIGNAL_PUBLISH=true`일 때만 보낸다. 계좌번호, API 키·토큰, PIN은 보내지 않는다. 미등록 태그·14자리 번호·입력에 없는 숫자가 든 문장은 Drop한다. 매수·매도 의견은 허용하되 [P-n]·[DOC-n] 근거를 인용해야 하며, 근거가 없거나 뉴스만 인용했거나 '반드시·무조건·당장·꼭' 같은 단정 표현이 든 매수·매도 문장은 Drop한다. `[SIG-n]`은 등록된 근거 태그지만 매수·매도 문장의 단독 근거로 인정하지 않는다. 그 문장은 `[P-n]` 또는 `[DOC-n]`을 함께 인용해야 하며, `[SIG-n]`만(또는 `[SIG-n]`과 `[NEWS-n]`만) 인용한 매수·매도 문장은 Drop한다. `[SIG-n]` 규칙은 Module 13에서 구현하며 아직 코드에 없다. 구현할 때 `SIG-`는 등록 태그에만 더하고 `backend/citations.py`의 `ORDER_BASIS`는 `P-`·`DOC-` 그대로 둔다. 답변은 사실과 판단을 구분한 주장 목록이며 주장 단위로 Drop하고, 숫자는 그 주장이 인용한 근거·질문(이전 질문 포함)·계좌·시뮬레이션에 있어야 한다. 방향 전망은 허용한다. 후속 질문의 의도·종목·시뮬레이션 예산은 `backend/conversation.py`의 로컬 정규식이 이어받고, 초기화 신호, 자기 조회·시뮬레이션 의도, 계좌 전체·매크로 질문이면 맥락을 버린다. 실서비스에서 문장을 대조하는 LLM 호출은 추가하지 않는다. LLM 전면 장애에도 로컬 점수·희석률·시뮬레이션·근거 목록과 경고를 SSE로 반환한다.
- KIS 실전 계좌는 `IS_VIRTUAL=false`와 실전 자격증명을 사용한다. 모의 계좌용 `KIS_VIRTUAL_*`는 선택 사항이다.
- 매매 신호 모델(PRD Module 9~14, `docs/signal_model_design.md`)은 본인 계좌 전용이며 신호를 외부에 제공하는 공개 기능을 만들지 않는다. 지금은 신호와 기록 전용 dry-run 주문 의도만 만들고 주문 API를 호출하지 않는다. 본인 전용 봇 화면(`/bot`)과 기록 전용 프로세스 `scripts/bot_worker.py`는 저장소 밖 시험판 엔진(`BOT_ENGINE_DIR`)을 불러 쓰며(`docs/bot_design.md`), Module 9~13을 대신하지 않는다. 엔진 파일과 그 기록 폴더는 고치지 않고, 봇의 정보를 답변 모델이나 외부로 보내지 않으며, `SIGNAL_PUBLISH`와 `[SIG-n]` 규칙은 봇 화면과 무관하게 그대로다. 자동 주문 실행기(Module 14)는 개발자와 논의해 PRD를 개정한 뒤에만 구현하며, 그때는 `KIS_VIRTUAL_*` 모의계좌를 먼저 쓰고 실전 전환은 사람이 설정으로 명시적으로 켠다.
- PRD의 핵심 아키텍처를 변경해야 할 때는 개발자와 먼저 논의한다.

## 모듈 완료 및 교대

- PRD 7절의 모듈 하나를 완료하기 전에는 교대하지 않는다.
- Windows에서는 `.venv\Scripts\python.exe -m pytest`로, Linux·macOS에서는 `./.venv/bin/python -m pytest`로 테스트를 실행한다. 모듈별 완료 기준도 확인한다.
- 변경사항을 확인하고 스테이징한 뒤 `종류(범위): 요약` 형식으로 커밋한다. 종류는 feat·fix·docs·refactor·test·ci·perf 중에서 고른다(예: `fix(module-6): ...`).
- 기능·수정마다 main에서 브랜치를 따로 만들어 작업한다. 완료 후 커밋·푸시하고 main 대상 PR을 연 뒤 CI 감시(Auto-fix)를 켠다. GitHub Actions CI(`.github/workflows/ci.yml`)의 모든 검사가 통과하고 main과 충돌이 없으면 에이전트가 개발자 확인 없이 `gh pr merge --merge`로 머지한다. CI가 실패했거나 진행 중이거나 충돌이 있으면 머지하지 않고, 고친 뒤 다시 확인한다. 해결되지 않은 변경 요청 리뷰가 있을 때도 머지하지 않는다.
- 개발자의 원래 저장소 폴더(worktree가 아닌 기본 체크아웃, 예: 바탕화면의 `finguard-ai`)는 항상 `main` 브랜치에 두고 `origin/main` 최신과 같게 유지한다. 기능 작업은 이 폴더가 아니라 worktree나 별도 브랜치에서 한다. PR을 머지한 직후와 작업을 시작할 때 이 폴더에서 `git fetch origin` 후 `git switch main`, `git pull --ff-only`를 실행한다. 커밋하지 않은 변경이 최신 main과 같은 파일을 건드리거나, 로컬 main에 원격에 없는 커밋이 있어 fast-forward가 안 되면 덮어쓰거나 강제로 맞추지 말고 개발자에게 먼저 알린다.
