# FinGuard AI 매매 신호 모델 설계 (LightGBM + Triple-barrier)

- 상태: 설계 확정, 미구현. PRD v3.9의 Module 9~14가 이 문서를 구현 명세로 참조한다.
- 범위: 이 문서는 설계만 다룬다. 코드, 마이그레이션, 의존성은 각 모듈에서 추가한다.
- 관련 문서: [PRD v3.9](finguard_ai_prd_v3.9.md) 7절, [CLAUDE.md](../CLAUDE.md)의 Decimal 예외와 `[SIG-n]` 규칙
- "확인 필요"로 표시한 항목은 외부 API 사양이나 데이터 공급 여부를 아직 실제로 확인하지 않은 것이다. 해당 모듈을 시작할 때 먼저 확인하고 이 문서를 고친다.

## 1. 목적과 사용 범위

FinGuard AI에 일봉 기반 스윙 매매 신호를 더한다. 신호 모델은 "오늘 종가 기준으로 다음 거래일에 들어갈 만한 종목인가"를 확률 순위로 고르고, 매도 시점은 미리 정한 익절선·손절선·기한으로 정한다.

- **본인 계좌 전용.** 신호는 FinGuard 단일 사용자(PIN 보호) 화면과 채팅에만 쓴다. 외부 제공 계획은 없다.
- **공개 기능을 만들지 않는다.** 신호를 다른 사람에게 보내는 기능(공개 페이지, 공유 링크, 메신저 채널 발송, 구독, API 외부 공개)은 만들지 않는다. 불특정 다수에게 투자 판단 정보를 주면 유사투자자문업 신고나 투자자문업 등록 대상이 될 수 있으므로, 이 범위를 바꾸려면 법률 검토를 먼저 한다. 알림을 만들더라도 사용자 본인에게만 보낸다.
- **지금은 신호만 낸다.** 주문은 내지 않는다. 다만 나중에 자동 주문을 붙일 수 있게 신호 → 주문 의도 → 실행기를 분리하고, 실행기는 기록만 하는 dry-run 구현만 둔다(8절).

## 2. 설계 근거

### 2.1 강화학습 대신 지도학습 분류기

| 쟁점 | 강화학습(RL) | LightGBM + Triple-barrier |
| --- | --- | --- |
| 시장 영향 | 개인 계좌의 주문은 가격에 영향을 주지 않는다. 행동이 환경을 바꾸지 않으므로 RL의 장점(행동-환경 상호작용 학습)이 없다. | 각 날짜·종목을 독립 표본으로 보고 분류하면 충분하다. |
| 과적합 | 보상이 희소하고 잡음이 커서 같은 과거 데이터를 반복 탐색하면 과적합이 심하다. | 정규화된 트리 모델과 walk-forward 검증으로 과적합을 통제하고 측정한다. |
| 설명 가능성 | 정책망의 행동 이유를 설명하기 어렵다. | SHAP으로 종목별 기여 특징을 뽑아 `[SIG-n]` 근거 문구로 보여 줄 수 있다. FinGuard의 "근거 없는 주장은 Drop" 원칙과 맞는다. |
| 운영 | GPU 학습이 필요한 경우가 많다. | CPU만으로 학습·추론이 끝나 bge-m3 GPU 자원과 부딪히지 않는다. |

### 2.2 국내 시장 특성 반영

대화에서 검토한 국내 연구들은 다음을 보고했다. 출처 목록은 Module 11 평가 리포트에 붙인다.

- **단기 모멘텀은 약하고 단기 반전 효과가 강하다.** 그래서 1주·1개월 수익률을 "추세 추종" 가정으로 넣지 않고 중립 특징으로 넣어 모델이 방향을 배우게 한다. 기존 100점 스코어카드의 단기 모멘텀 항목(20일선 상회 가점, PRD 5.4)과 신호 모델이 다른 결론을 낼 수 있고, 둘은 서로 다른 출력으로 함께 보여 준다(10.2절).
- **외국인 수급이 중요하다.** 투자주체별 순매수를 시가총액으로 나눈 값을 5·20일로 넣는다.
- **테마 순환매가 중요하다.** 업종 상대강도와 별도로 테마 강도 특징을 둔다(4.2절).

### 2.3 기존 ATR 가격 카드와의 역할 분담

| | 가격 카드 (기존, Module 6·8) | 신호 모델 (신규, Module 9~13) |
| --- | --- | --- |
| 질문 | "어느 가격대에서 사고팔까" | "지금 들어갈 종목인가" |
| 대상 | 사용자가 고른 종목 | 대상 종목 전체에서 하루 최대 5개 |
| 출력 | 매수가·매도가, 매수·관망·매도 판정 | 매수 신호, 익절선·손절선·만료일 |
| 계산 | 로컬 Decimal + 분석가 LLM 검증 | LightGBM 확률 순위 + Decimal 가격선 |
| 채점 | `price_card_log` 10거래일 적중률 | `signals` 익절선 선도달 적중률 |

둘은 병행한다. 카드의 매도가와 신호의 익절선은 서로 다른 값일 수 있으며, 서로 덮어쓰지 않는다.

## 3. 대상 종목과 데이터

### 3.1 대상 종목(universe)

날짜 t마다 아래 조건을 **그날 알 수 있던 정보로** 판정한다.

- 코스피·코스닥 상장 보통주. 코넥스는 제외한다.
- 거래대금 하한: 직전 20거래일 평균 거래대금 10억 원 이상(`SIGNAL_MIN_TURNOVER_KRW`, 결과를 보기 전에 고정).
- 제외: 우선주, 스팩, ETF·ETN·리츠, 관리종목, 투자경고 이상(투자경고·투자위험) 지정 종목, 그날 거래정지 종목, 상장 후 120거래일 미만 종목(120일 수익률을 못 구함).
- **상장폐지 종목을 학습 데이터에 반드시 포함한다.** 살아남은 종목만으로 학습하면 생존편향으로 성과가 부풀려진다. 상장폐지 전까지의 표본은 정상 표본과 똑같이 쓰고, 보유 중 상장폐지되면 마지막 거래 가격으로 청산한 것으로 본다(손실 라벨).

관리종목·투자경고 지정 이력은 날짜별로 필요하다. 현재 상태만 있는 `stock_master`로는 과거 판정을 할 수 없으므로 Module 9에서 `stock_status_history`를 만든다.

### 3.2 데이터 소스

| 데이터 | 1순위 소스 | 비고 |
| --- | --- | --- |
| 일봉(시고저종·거래량·거래대금, 수정주가 계수) | KIS 국내주식 기간별 시세 | 호출당 최대 100봉 내외(확인 필요). 원주가와 수정 계수를 함께 저장한다. |
| 투자주체별 순매수(외국인·기관·연기금·개인) | KIS 투자자별 매매동향 | 10년치 과거 조회 가능 기간과 연기금 분리 제공 여부는 확인 필요. 부족하면 PyKRX(KRX 정보데이터시스템)를 대안으로 쓴다(이용 조건 확인 필요). |
| 공매도 거래량·잔고 | KIS 공매도 일별추이 | 제공 기간·공표 지연(잔고는 T+2 공표로 알려짐) 확인 필요 |
| 신용잔고 | KIS 신용잔고 일별추이 | 제공 기간·공표 지연 확인 필요 |
| 지수(코스피 일봉) | KIS 업종 기간별 시세 | |
| 원·달러 환율 | 기존 ECOS 커넥터(Module 5) | 과거 일별 조회 |
| 공시 이벤트(유상증자·CB·BW·EB·보호예수 해제) | 기존 DART ETL·`overhang_events`·금융위 보호예수 API | 전 종목 과거 일괄 적재가 필요하다(3.4절). |
| 상장폐지 종목의 과거 일봉·수급, 상장·폐지일, 관리·경고 지정 이력 | KRX 정보데이터시스템, KIND(상장폐지·시장조치 현황) | 무료 공개 데이터 후보. 자동 수집 허용 여부와 과거 범위는 **확인 필요**. KIS가 폐지 종목 코드를 조회해 주는지도 확인 필요. |
| 업종 분류 | `stock_master.induty_code`(KSIC) 중분류 | 과거 분류 변경 이력은 반영하지 못한다(한계로 기록). |

컨센서스·목표주가 같은 유료 데이터는 쓰지 않는다.

### 3.3 백필 계획 (Module 9)

- 최초 10년치를 받는다. 대략 상장 종목 2,500개 + 상장폐지 종목 수백 개 × 2,500거래일이다.
- KIS 호출 제한은 실전 계정 기준 초당 20건 내외로 알려져 있다(확인 필요). 백엔드의 실시간 조회와 같은 앱 키를 쓰므로 백필은 초당 10건 이하로 제한하고, 장중(08:30~15:40)에는 멈추거나 초당 2건으로 낮춘다.
- 일봉만 보면 종목당 약 25회, 전체 약 7만 회로 초당 10건이면 2시간 정도다. 수급·공매도·신용까지 합쳐 하룻밤 몇 회에 나눠 끝내는 것을 목표로 한다.
- OAuth 토큰은 백엔드와 같은 Redis 싱글톤을 쓴다. 토큰 재발급 빈도 제한 때문에 워커가 따로 발급하지 않는다.
- 진행 상태를 `(source, stock_code, 마지막 수집일)`로 저장해 중단 후 이어 받는다. 같은 날짜 행은 Upsert한다.
- 저장 단위는 원 단위 정수·주 단위 정수이며 DB 컬럼은 `NUMERIC`/`BIGINT`다(Decimal 규칙 유지).

### 3.4 공시 이벤트 과거 적재

기존 DART ETL은 보유·조회 종목 위주로 적재한다. 학습에는 대상 종목 전체의 10년치 이벤트가 필요하므로 Module 9에서 일괄 적재 스크립트를 둔다.

- `overhang_events` 적재는 기존과 같이 `UNIQUE NULLS NOT DISTINCT (corp_code, bond_type_issue_no, board_resolution_date)` 기준 Upsert를 쓴다. 키와 스키마는 바꾸지 않는다.
- 유상증자 결정은 기존 DART 수집 경로에서 같은 방식으로 이벤트 행을 만든다(새 테이블 `disclosure_events`, Module 9에서 정의).
- 우선주는 대상에서 빠지지만, 보통주 공시 매핑은 기존 `crno` 기반 `corp_code` 전파 규칙을 그대로 쓴다.
- DART 일일 호출 한도(약 2만 회, 확인 필요) 안에서 나눠 받는다.

## 4. 특징

### 4.1 시점 규칙(누출 방지)

- 신호일 t의 특징은 **t일 저녁 배치 시점에 실제로 알 수 있었던 값만** 쓴다.
- 공시는 **접수 시각** 기준이다. 15:30 이전 접수는 t일 특징에, 15:30 이후 접수는 다음 거래일 특징에 넣는다. 접수 시각을 모르면 다음 거래일로 미룬다(보수적).
- 공매도 잔고·신용잔고처럼 공표가 늦는 값은 공표 지연만큼 늦춘 값을 쓴다(지연 일수는 Module 9에서 확인해 고정).
- 보호예수 해제 "예정" 물량은 해제일이 미래여도 t일 이전에 공시돼 알 수 있었으면 쓴다.
- 수정주가는 원주가와 수정 계수로 매번 다시 계산한다. 액면분할은 정보가 아니라 기계적 조정이므로 누출로 보지 않는다.

### 4.2 특징 목록

| 그룹 | 특징 | 정의 |
| --- | --- | --- |
| 가격 | `ret_5`, `ret_20`, `ret_60`, `ret_120` | 수정 종가 수익률 |
| 가격 | `dist_52w_high` | 종가 ÷ 직전 250거래일 최고가 − 1 |
| 변동성 | `atr_ratio` | ATR14 ÷ 종가 |
| 거래 | `turnover_z` | log(5일 평균 거래대금)의 직전 120거래일 평균·표준편차 기준 z-score |
| 수급 | `flow_{foreign,inst,pension,retail}_{5,20}` | 해당 기간 순매수 금액 합 ÷ t일 시가총액 (8개) |
| 업종 | `sector_rs_20` | 종목 20일 수익률 − 같은 업종(KSIC 중분류) 중앙값 |
| 테마 | `theme_strength_5` | 종목이 속한 테마 군집의 5일 평균 수익률. 군집은 매월 첫 거래일에 직전 60거래일 일수익률 상관관계로 다시 묶는다(과거 데이터만 사용). 외부 테마 목록은 쓰지 않는다. |
| 공시 | `rights_offer_20`, `cb_bw_eb_20` | 직전 20거래일 안 결정 공시의 발행 규모 ÷ 시가총액(없으면 0) |
| 공시 | `lockup_release_next_20` | 앞으로 20거래일 안 보호예수 해제 예정 주식 수 ÷ 상장주식수 |
| 공매도 | `short_volume_ratio_5`, `short_balance_ratio` | 5일 공매도 거래량 ÷ 거래량, 공매도 잔고 ÷ 상장주식수 |
| 신용 | `credit_balance_ratio`, `credit_balance_chg_20` | 신용잔고 ÷ 상장주식수, 20일 변화 |
| 시장 | `kospi_above_200d` | 코스피 종가 > 200일 이동평균이면 1 |
| 시장 | `usdkrw_chg_5`, `usdkrw_chg_20` | 원·달러 환율 변화율 |

### 4.3 정규화

- 종목별 특징은 **날짜별 횡단면 백분위 순위**(0~1)로 바꾼다. 결측은 결측으로 두고 LightGBM이 처리한다.
- 시장 전체 특징(`kospi_above_200d`, `usdkrw_chg_*`)은 그날 모든 종목이 같은 값이라 순위가 의미 없으므로 원값을 쓴다.
- **공매도 금지 기간**(2020-03~2021-05 전면·부분 금지, 2023-11~2025-03 전면 금지 등)에는 공매도 특징을 결측으로 두고 `short_ban` 표시 특징을 더한다. 0으로 채우면 모델이 금지 기간 자체를 신호로 배운다.

## 5. 라벨 (Triple-barrier)

- **진입:** t일 종가에 신호가 나면 t+1일 시가에 진입한다. 진입가 `P0`.
- **익절선:** `P0 + 2 × ATR14(t)`. **손절선:** `P0 − 1 × ATR14(t)`. ATR14는 신호일 t까지의 값이다.
- **시간 제한:** 10거래일. t+1일(진입일)을 1일째로 세어 10일째 종가에 청산한다.
- **판정 순서:** 진입일 포함 매일 고가·저가로 확인한다.
  - 같은 날 두 선에 모두 닿으면 **손절**로 본다.
  - 시가가 이미 익절선 위(갭 상승)면 그날 시가에 익절, 손절선 아래(갭 하락)면 그날 시가에 손절로 계산한다.
- **라벨:** 익절선에 먼저 닿으면 `y = 1`, 손절 또는 기한 만료면 `y = 0`(이진). 적중률은 `y = 1` 비율과 같은 정의다.
- **표본 제외:** t+1일 거래정지, t+1일 시가가 상한가(매수 불가)인 표본은 뺀다. ATR14를 구할 수 없는 표본(15거래일 미만)도 뺀다.
- **보유 중 사건:** 보유 기간 중 거래정지는 기간을 늘리지 않고 거래 재개 후 첫 가격으로 판정한다. 상장폐지는 마지막 거래 가격으로 청산하고 `y = 0`.
- 라벨 계산은 모델 내부 연산이라 numpy float를 쓸 수 있지만, 백테스트 수익률 리포트와 `signals` 저장값은 Decimal로 다시 계산한다(9절).

## 6. 학습과 검증

### 6.1 모델

- LightGBM 이진 분류, **CPU 전용**(`device_type=cpu`). GPU는 bge-m3·리랭커의 `gpu_semaphore`와 부딪히지 않도록 쓰지 않는다. `num_threads`는 코어 수 − 2로 둬 백엔드 응답을 지킨다.
- 시작 파라미터: `learning_rate=0.03`, `num_leaves=31`, `min_data_in_leaf=500`, `feature_fraction=0.7`, `bagging_fraction=0.7`, `bagging_freq=1`, `lambda_l2=1.0`, `objective=binary`. 트리 개수는 학습 구간 안의 마지막 1년 검증 구간으로 조기 종료해 정한다.
- 파라미터 탐색을 하더라도 시험 연도 결과를 보고 고르지 않는다. 고른 파라미터와 시도 횟수를 리포트에 남긴다.

### 6.2 Walk-forward

- **확장 창, 연 단위.** 예: 2016~2019 학습 → 2020 시험, 2016~2020 학습 → 2021 시험, … 마지막 해까지.
- **Purge 10거래일:** 학습 구간 끝의 마지막 10거래일 표본은 라벨이 시험 구간으로 넘어가므로 학습에서 뺀다. 조기 종료용 내부 검증 구간 앞에도 같은 purge를 둔다.
- **Embargo 5거래일:** 시험·내부 검증 구간이 끝난 직후 5거래일 표본은 그 뒤 학습에 쓰지 않는다(특징의 시계열 상관으로 인한 누출 방지).
- 각 연도는 그 연도 직전까지의 데이터로만 학습한 모델로 평가한다.

### 6.3 재학습

- 월 1회(매월 첫 주말 밤). 새 모델은 `candidate`로 저장하고, 직전 12개월 시험 성과가 현재 모델보다 합격선 기준(7절)에서 나빠지지 않을 때만 교체한다.
- 모델 파일은 저장소에 넣지 않고 `data/models/signal/{model_version}/`에 둔다(`.gitignore`). 메타데이터(특징 목록, 학습 기간, 파라미터, git 커밋, 평가 요약)는 `signal_model_versions` 테이블에 저장한다.

## 7. 평가와 합격선

### 7.1 지표

모두 거래비용을 뺀 값이다.

- **비용:** 매도 시 증권거래세(매매일 기준 연도별 법정 세율 표 적용, 2026년 세율 확인 필요), 매수·매도 수수료 각 0.015%(계좌 실제 요율로 확인 필요), 슬리피지 각 0.1%. 결과를 보기 전에 고정한다.
- 일별 상위 5% 신호의 평균 수익률
- 실제 신호 규칙(하루 최대 5개, 8.1절) 포트폴리오: 신호당 자본의 2%(동시 최대 50개 = 5개 × 10거래일)를 배정해 계산한 누적 수익률
- 적중률(익절선 선도달 비율)
- 코스피 대비, 같은 대상 종목 매수 후 보유(동일 가중) 대비 초과수익
- 연도별 성과, 최대 낙폭(MDD), 회전율

### 7.2 합격선 (결과를 보기 전에 고정)

1. **과거 검증:** 비용 차감 후 코스피 대비 초과수익이 플러스다.
2. 시험한 해의 **과반**에서 초과수익이 플러스다.
3. 최대 낙폭이 같은 기간 코스피 최대 낙폭보다 크지 않다.
4. **실시간 그림자 시험 3개월:** 화면·채팅에 띄우지 않고 `signals`에 기록만 한다. 이 기간 적중률이 과거 검증 적중률보다 5%p 넘게 떨어지지 않는다.

- 1~3을 통과해야 4를 시작하고, 4까지 통과해야 화면·채팅 공개(Module 13 기능 켜기)를 한다. 공개는 사람이 설정(`SIGNAL_PUBLISH=true`)으로 켠다.
- **불합격하면** 같은 데이터로 파라미터·특징을 바꿔 재시도하기 전에 데이터 누출과 버그부터 점검한다(아래 점검표). 점검 결과와 재시도 횟수를 리포트에 남긴다.

### 7.3 누출·버그 점검표

- 특징 계산에 t일 이후 값(수정주가 재계산 오류, 공시 접수 시각, 수급 확정 시각, 공표 지연)이 섞이지 않았는가
- 대상 종목 판정에 미래 정보(나중에 상장폐지·관리종목 지정된 사실)가 쓰이지 않았는가
- 상장폐지 종목이 실제로 들어 있는가(연도별 폐지 종목 수 확인)
- purge·embargo가 적용됐는가, 날짜별 순위 정규화가 날짜를 넘어 섞이지 않았는가
- 라벨의 같은 날 두 선 동시 도달·갭·거래정지·상한가 처리가 명세와 같은가
- 비용이 매수·매도 양쪽에 들어갔는가

### 7.4 설명(SHAP)

- LightGBM 내장 TreeSHAP(`predict(..., pred_contrib=True)`)으로 종목별 기여도를 구한다. 별도 `shap` 패키지는 필요하지 않다.
- 양의 기여가 큰 특징 상위 3개를 고정 문구 표로 바꾼다. 예: `flow_foreign_20` → "최근 20거래일 외국인 순매수 비중 상위 N%". LLM으로 문구를 만들지 않는다.
- 이 문구가 `[SIG-n]` 근거의 "주요 기여 특징"이 된다(10.2절).

## 8. 신호 규칙과 주문 인터페이스

### 8.1 신호 규칙

- 매수 신호: 그날 대상 종목 중 **확률 상위 5%** 이면서 유동성·제외 필터를 통과한 종목. 그중 확률 순으로 **하루 최대 5개**.
- 이미 열린 신호(10거래일 안)가 있는 종목에는 새 신호를 내지 않는다.
- 매도 포인트: 익절선, 손절선, 10거래일 만료 중 **먼저 오는 것**. 판정 규칙은 5절 라벨과 같다.
- 신호일에는 진입가를 모르므로 종가 기준 참고 가격선(`ref_take_profit`, `ref_stop_loss`)을 먼저 내고, t+1일 시가가 확정되면 실제 가격선을 다시 계산한다. 가격선은 Decimal로 계산해 KRX 호가 단위로 맞춘다. 익절선과 손절선 모두 올림한다(익절은 더 어렵게, 손절은 더 빨리 닿아 적중률이 보수적으로 잡히도록). 라벨(5절)도 같은 반올림을 쓴다.

### 8.2 신호 → 주문 의도 → 실행기

```
SignalEngine ──▶ OrderIntentBuilder ──▶ OrderExecutor (Protocol)
 (signals 행)     (order_intents 행,      ├─ DryRunExecutor   ← 이번에 구현(Module 12)
                   멱등 키, 사전 점검)      ├─ KisVirtualExecutor ← 나중(Module 14)
                                           └─ KisRealExecutor    ← 나중(Module 14), 사람이 명시적으로 켬
```

- `OrderIntent`: 종목, 매수·매도, 사유(`entry`·`take_profit`·`stop_loss`·`expiry`), 수량, 지정가 또는 시장가, 멱등 키, 신호 id. 수량·가격은 Decimal.
- `DryRunExecutor`는 주문 API를 호출하지 않는다. 의도와 사전 점검 결과를 `order_intents`(`executor='dry_run'`)와 감사 로그에 기록만 한다. 수량은 가상 자본(`SIGNAL_DRY_RUN_CAPITAL`)의 2%를 기준으로 계산한다.
- 이번 범위에서는 KIS 주문 API를 부르는 코드를 만들지 않는다. PRD 1절 원칙 1(Read-Only)은 그대로 유지된다.

### 8.3 자동 주문을 붙일 때의 선행 요구사항 (Module 14, 이번 범위 아님)

1. **KIS 모의계좌(`KIS_VIRTUAL_*`)를 먼저 쓴다.** 모의계좌에서 일정 기간 문제없이 돈 뒤에만 실전을 검토한다.
2. **한도:** 하루 주문 수, 종목당 금액, 총 금액 한도. 한도를 넘는 의도는 `blocked`로 기록하고 실행하지 않는다.
3. **전역 킬 스위치:** 설정 한 개로 모든 실행기를 즉시 멈춘다. 켜져 있으면 모든 의도가 `blocked`.
4. **주문 중복 방지 키:** `order_intents.idempotency_key`(`{signal_id}:{side}:{reason}`) UNIQUE. 재시작·재시도 때 같은 주문을 두 번 내지 않는다.
5. **감사 로그:** 모든 의도·점검·주문·응답·체결·취소를 추가 전용(append-only) 로그에 남긴다.
6. **장 시간과 거래정지 확인:** 정규장 시간이 아니거나 거래정지·투자경고 이상·상·하한가 상태면 주문하지 않는다.
7. **실전 전환은 사람이 명시적으로 켠다.** 예: `SIGNAL_LIVE_ORDERS=true`와 실전 확인 문구를 함께 설정해야 하며, 기본값은 꺼짐. 에이전트나 코드가 자동으로 켜지 않는다.
8. PRD 1절 원칙 1(매매 실행 API 배제)을 바꾸는 일이므로 개발자와 먼저 논의하고 PRD를 개정한 뒤 시작한다.

## 9. 수치 타입 경계 (Decimal 예외)

- **float(numpy) 허용:** 특징 행렬, 라벨 계산, 학습, 추론 확률, SHAP 값 등 모델 학습·추론 내부.
- **Decimal만 사용:** 화면·DB·답변 모델로 나가는 가격·수량·비중·수익률. 익절선·손절선·진입가·청산가, 백테스트 리포트의 수익률·MDD, `signals` 저장값, 주문 의도 수량·가격.
- 경계에서 `Decimal(str(x))`로 바꾸고 정해진 자릿수로 반올림한다. 확률과 SHAP 값은 DB에 `NUMERIC`으로 저장한다.
- 기존 `quant_scorecards`와 금융 금액 계산의 Decimal 고정(PRD 8.4 #3)은 그대로다.

## 10. 운영

### 10.1 실행 환경

- **사용자의 집 데스크톱**에서 돌린다. 사양은 아직 확인하지 않았으므로 최소 권장 사양을 둔다: CPU 8코어 이상, RAM 32GB 이상, SSD 여유 50GB 이상, GPU 불필요. 10년치 약 750만 행 × 특징 30여 개는 float32로 1~2GB 수준이라 32GB면 학습에 충분하다.
- 학습과 추론은 **Uvicorn(`workers=1`) 밖의 별도 프로세스**에서 돈다. docker compose에 백엔드와 같은 이미지로 `signal_worker` 서비스를 추가하고(GPU 장치 미할당, CPU·메모리 상한 지정), 자체 스케줄러로 작업을 돌린다. Uvicorn 프로세스에는 LightGBM을 적재하지 않는다.
- 백엔드는 `signals` 테이블을 읽기만 한다.

### 10.2 일정

| 작업 | 시각(KST, 거래일) | 내용 |
| --- | --- | --- |
| 저녁 배치 | 19:30 시작, 데이터 미확정 시 22:00까지 30분마다 재시도 | 당일 일봉·확정 수급(확정치 공표 시각 확인 필요)·공매도·신용 수집 → 특징 → 추론 → 신호 저장 → SHAP 문구 → 주문 의도(dry-run) 기록 |
| 진입 확정 | 다음 거래일 09:05 이후 | 시가로 진입가·실제 익절선·손절선·만료일 계산. 진입 불가(거래정지·상한가 시가)면 `not_entered` |
| 장중 감시 | 09:00~15:30 | KIS 웹소켓 실시간 체결가로 익절선·손절선 도달을 규칙으로 감지해 알림·dry-run 의도 기록. LLM 없음 |
| 장 마감 판정 | 15:40 이후 | 일봉 고가·저가로 5절과 같은 규칙으로 최종 판정. **통계의 기준은 일봉 판정**이며 웹소켓 결과는 알림·조기 기록용이다(과거 검증과 같은 규칙 유지). |
| 재학습 | 매월 첫 주말 밤 | 6.3절 |

- KIS 웹소켓은 세션당 구독 종목 수 제한(41건 내외, 확인 필요)이 있다. 열린 신호는 최대 50개이므로 손절선에 가까운 순으로 구독하고 나머지는 장 마감 판정에 맡긴다.
- 웹소켓 접속키는 백엔드와 별도로 받되 앱 키는 공유하므로 호출 한도를 함께 계산한다.

### 10.3 PC가 꺼져 있었을 때

- `signal_runs`에 `(as_of, run_kind)`별 상태를 남긴다. 워커가 켜지면 마지막 성공 이후 빠진 거래일을 찾는다.
- **데이터:** 빠진 날의 일봉·수급을 먼저 채운다.
- **저녁 배치를 놓친 경우:** t일 신호는 t+1일 시가 전까지만 행동할 수 있다. t+1일 09:00 전에 켜지면 정상 실행한다. 그 뒤에 켜지면 t일 기준 데이터와 그때 운영 중이던 모델 버전으로 계산해 `late=true`로 저장한다. 계산에 미래 데이터가 들어가지 않으므로 모델 적중률 통계에는 포함하되, "오늘의 신호"로 보여 주지 않고 주문 의도도 만들지 않는다.
- **장중 감시를 놓친 경우:** 장 마감 후 일봉으로 판정하고 `exit_source='eod_backfill'`로 표시한다. 통계 기준이 원래 일봉이므로 결과는 같다.
- **재학습을 놓친 경우:** 다음 실행 때 한 번만 돌린다(여러 달을 놓쳐도 한 번).
- 모든 작업은 같은 날짜로 다시 돌려도 같은 결과가 나오게 Upsert한다(멱등).

### 10.4 저장 스키마 초안 (Module 12 마이그레이션에서 확정)

```sql
CREATE TABLE signal_model_versions (
    model_version TEXT PRIMARY KEY,                 -- 예: 'lgbm-2026-12'
    trained_at TIMESTAMPTZ NOT NULL,
    train_start DATE NOT NULL,
    train_end DATE NOT NULL,
    feature_set TEXT NOT NULL,                      -- 특징 목록 해시
    params JSONB NOT NULL,
    git_commit TEXT NOT NULL,
    artifact_path TEXT NOT NULL,
    backtest_report JSONB,                          -- 연도별 성과·합격선 판정(수치는 문자열 Decimal)
    status TEXT NOT NULL DEFAULT 'candidate'        -- 'candidate' | 'shadow' | 'live' | 'retired'
);

CREATE TABLE signal_runs (
    as_of DATE NOT NULL,
    run_kind TEXT NOT NULL,                         -- 'daily' | 'entry' | 'close' | 'retrain' | 'backfill'
    status TEXT NOT NULL,                           -- 'running' | 'ok' | 'failed' | 'skipped'
    late BOOLEAN NOT NULL DEFAULT FALSE,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    error TEXT,
    PRIMARY KEY (as_of, run_kind)
);

CREATE TABLE signals (
    id BIGSERIAL PRIMARY KEY,
    as_of DATE NOT NULL,                            -- 신호일 t (종가 기준)
    stock_code VARCHAR(12) NOT NULL,
    model_version TEXT NOT NULL REFERENCES signal_model_versions(model_version),
    score NUMERIC(8, 6) NOT NULL,                   -- 모델 확률(보정 전). 화면에는 순위만 보인다
    rank_pct NUMERIC(6, 4) NOT NULL,                -- 그날 대상 종목 중 상위 비율(0.0123 = 상위 1.23%)
    daily_rank SMALLINT NOT NULL,                   -- 그날 신호 순위 1~5
    signal_close NUMERIC(18, 2) NOT NULL,
    atr14 NUMERIC(18, 2) NOT NULL,
    ref_take_profit NUMERIC(18, 2) NOT NULL,        -- 종가 기준 참고 익절선
    ref_stop_loss NUMERIC(18, 2) NOT NULL,          -- 종가 기준 참고 손절선
    entry_date DATE,
    entry_price NUMERIC(18, 2),
    take_profit NUMERIC(18, 2),
    stop_loss NUMERIC(18, 2),
    expires_on DATE,                                -- 10거래일째
    status TEXT NOT NULL DEFAULT 'pending_entry',   -- 'pending_entry' | 'open' | 'take_profit' | 'stop_loss'
                                                    -- | 'expired' | 'not_entered' | 'delisted'
    exit_date DATE,
    exit_price NUMERIC(18, 2),
    exit_source TEXT,                               -- 'eod' | 'websocket' | 'eod_backfill'
    gross_return NUMERIC(10, 6),
    net_return NUMERIC(10, 6),                      -- 비용 차감
    top_features JSONB NOT NULL,                    -- [{"feature", "phrase", "contribution"}] 상위 3개, 수치는 문자열
    late BOOLEAN NOT NULL DEFAULT FALSE,
    shadow BOOLEAN NOT NULL DEFAULT TRUE,           -- 그림자 시험 중 생성
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_signal UNIQUE (as_of, stock_code, model_version)
);
CREATE INDEX idx_signals_open ON signals (status) WHERE status IN ('pending_entry', 'open');
CREATE INDEX idx_signals_stock ON signals (stock_code, as_of DESC);

CREATE TABLE order_intents (
    id BIGSERIAL PRIMARY KEY,
    signal_id BIGINT NOT NULL REFERENCES signals(id),
    idempotency_key TEXT NOT NULL UNIQUE,           -- '{signal_id}:{side}:{reason}'
    side TEXT NOT NULL,                             -- 'buy' | 'sell'
    reason TEXT NOT NULL,                           -- 'entry' | 'take_profit' | 'stop_loss' | 'expiry'
    stock_code VARCHAR(12) NOT NULL,
    quantity BIGINT NOT NULL,
    order_type TEXT NOT NULL,                       -- 'market' | 'limit'
    limit_price NUMERIC(18, 2),
    executor TEXT NOT NULL,                         -- 'dry_run' (이번 범위) | 'kis_virtual' | 'kis_real' (Module 14)
    status TEXT NOT NULL,                           -- 'recorded' | 'blocked' | 'submitted' | 'filled' | 'rejected'
    block_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE order_audit_log (                      -- 추가 전용. UPDATE·DELETE 하지 않는다
    id BIGSERIAL PRIMARY KEY,
    intent_id BIGINT REFERENCES order_intents(id),
    event TEXT NOT NULL,                            -- 'intent' | 'check' | 'blocked' | 'submit' | 'response' | 'fill' | 'kill_switch'
    detail JSONB NOT NULL,                          -- 계좌번호·키·토큰은 넣지 않는다
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

Module 9의 시장 데이터 테이블(`daily_bars`, `investor_flows`, `short_credit_daily`, `index_daily`, `stock_status_history`, `listing_history`, `disclosure_events`)은 Module 9에서 정의한다.

## 11. 화면과 채팅 연동 (Module 13)

### 11.1 성과 화면

- 기존 카드 적중률 화면(`frontend/app/card-hit-rate.tsx`)과 `backend/card_scoring.py`의 적중률 API를 확장해 "신호" 범위를 더한다: 적중률(익절선 선도달), 비용 차감 평균 수익률, 손절·만료 비율, 기간(30일·90일·전체) 선택, 표본 수 안내.
- 과거 검증 적중률을 함께 보여 주고, 실시간 적중률과의 차이를 표시한다(합격선 4와 같은 비교).
- `late` 신호는 별도로 센다. 그림자 시험 중(`SIGNAL_PUBLISH=false`)에는 화면에 띄우지 않는다.

### 11.2 `[SIG-n]` 근거

- 질문 대상 종목에 열린 신호가 있거나 그날 점수가 있으면 Node 3(컨텍스트)에서 `signals`를 읽어 `[SIG-n]` 근거를 만든다. 새 Fan-Out이나 LLM 호출은 없다.
- 내용(신호 요약): 신호일, 확률 순위(예: "그날 대상 종목 중 상위 1.2%, 3위"), 진입 기준, 익절선·손절선·만료일, 주요 기여 특징 문구 3개, 모델 버전과 과거 검증 적중률. 확률 원값은 보내지 않는다(보정되지 않은 값이라 오해를 부른다).
- 이 숫자들은 답변 검증기의 "입력에 있는 숫자"로 등록된다.
- **검증기 규칙:** `[SIG-n]`은 등록된 근거 태그로 인정한다. 하지만 매수·매도 문장의 **단독 근거로는 인정하지 않는다.** 매수·매도 문장은 `[P-n]` 또는 `[DOC-n]`을 함께 인용해야 하고, `[SIG-n]`만(또는 `[SIG-n]`과 `[NEWS-n]`만) 인용한 매수·매도 문장은 Drop한다. 구현은 `backend/citations.py`의 `ORDER_BASIS = ("P-", "DOC-")`를 그대로 두고 `SIG-`를 등록 태그 목록에만 더하는 방향이다.
- 분석가(가격 카드) 입력은 바꾸지 않는다. 카드는 가격대만 맡는다.
- 신호는 공개 전까지 답변 모델에도 보내지 않는다(`SIGNAL_PUBLISH=false`면 `[SIG-n]`을 만들지 않음).

### 11.3 종목별 신호 차트

종목 화면에 매수·매도 시점을 표시하는 차트를 둔다. 디자인은 FinGuard 자체 디자인(`globals.css` 토큰)을 따르며, 다른 앱의 이름·로고·문구는 쓰지 않는다.

- **차트:** 종목 일봉 **종가 라인 차트**. 그 위에 신호를 표시한다.
  - **매수:** 빨간 **위쪽 화살표**를 가격선 **아래**에 둔다(진입일 기준).
  - **매도(청산):** 파란 **아래쪽 화살표**를 가격선 **위**에 둔다(청산일 기준).
  - 국내 관례(상승 빨강, 하락 파랑)를 따른다. 색만으로 구분하지 않도록 화살표 방향·위치, 짧은 글자 표시("매수"·"매도"), 툴팁, 스크린리더용 목록을 함께 둔다.
- **기간 토글:** 최근 3개월(기본), 최근 1년.
- **상단 요약:**
  - 진행 중인 신호가 있으면 "[종목명 보유중] M월 D일 가격 매수 후 N거래일째"를 보여 주고, 보조 문구로 "매수가 대비 현재 수익률 x.xx%"를 단다. 여기서 "보유"는 신호의 가상 포지션이다. 실제 계좌에 그 종목이 없으면 "(신호 기준)"을 붙여 실제 보유로 오해하지 않게 한다.
  - 신호가 없으면 "최근 신호 없음"과 마지막 청산 결과(날짜, 익절·손절·기간 만료, 수익률)를 보여 준다.
- **툴팁:** 화살표에 마우스를 올리거나 탭하면 날짜, 진입가, 익절선·손절선, 결과(익절·손절·기간 만료와 수익률)를 보여 준다. 진행 중이면 현재가에서 익절선·손절선까지의 거리(원, %)를 보여 준다.
- **가격선:** 진행 중인 신호는 익절선·손절선을 가로 점선으로 표시한다. 청산된 신호는 표시하지 않는다.
- **수치:** 수익률·가격·거리는 백엔드가 Decimal로 계산해 문자열로 보내고, 프런트는 표시만 한다. 차트 라이브러리에 좌표로 넘기는 값만 `Number`로 바꾼다(기존 가격 카드 차트와 같은 방식). 수익률은 비용 차감 전후를 구분해 표시한다(기본: 비용 차감 후, 7.1절 비용 가정).
- **데이터 출처:** 화살표는 실제로 기록된 `signals` 행만 그린다(`not_entered`는 그리지 않고, `late` 신호는 툴팁에 "늦게 계산됨"을 적는다). 과거 백테스트 신호는 실시간 기록처럼 섞지 않는다. 보여 주려면 Module 11 평가 결과에서 따로 읽고, 기본 꺼짐 토글로 켜며, 속이 빈 회색 화살표와 "백테스트" 표시로 구분한다(성과 부풀리기 방지). 백테스트 신호는 `signals` 테이블에 넣지 않는다.
- **그림자 시험 중:** `SIGNAL_PUBLISH=false`인 동안(3개월 기록 전용 기간 포함)에는 이 차트를 숨긴다. 1절과 7.2절의 "화면에 띄우지 않고 기록만" 원칙에 맞추려고 "검증 중" 표시보다 숨김을 택했다.
- **API 초안:** `GET /api/v1/stocks/{code}/signals?period=3m|1y` → 일봉 종가 목록, 신호 목록(진입·청산일, 가격, 상태, 수익률 문자열, 익절선·손절선, `late`), 상단 요약 문자열. PIN 헤더는 기존 프록시 규칙을 따른다. 백엔드는 `signals`를 읽기만 한다.

**기존 차트 재사용 검토**

- `frontend/app/toss-ten-minute-chart.tsx`는 `lightweight-charts`(v5)로 캔들 차트를 그리고, `createPriceLine`으로 매수가·매도가·현재가 점선을, `subscribeCrosshairMove`로 마우스 위치 시세를 처리한다. PIN 헤더 fetch, 401·잠금 처리, `Number` 변환과 검증(`normalizeCandles`), 빨강·파랑 색상 상수도 있다. **재사용 가능:** 차트 생성·크기 조절·정리 코드, 점선 가격선(익절선·손절선), 크로스헤어 기반 툴팁, PIN·잠금 처리, 색상 토큰. **새로 필요:** 캔들 대신 `LineSeries`, v5의 `createSeriesMarkers`(`arrowUp`·`belowBar`, `arrowDown`·`aboveBar`)로 화살표, 탭(`subscribeClick`)으로 툴팁 고정. 공통 부분은 작은 차트 훅으로 뽑아 두 컴포넌트가 같이 쓰는 방향을 권한다. 새 차트 라이브러리는 추가하지 않는다.
- `frontend/app/price-outlook.tsx`는 종목 검색·카드 화면이며 차트는 위 컴포넌트를 불러 쓴다. 신호 차트도 이 화면의 종목 선택 상태를 받아 카드 아래에 붙이는 것이 자연스럽다.
- **색 의미 충돌 주의:** 기존 가격 카드 차트는 매수가 점선을 파랑, 매도가 점선을 빨강으로 그린다(가격대 위치 기준). 신호 차트는 요청대로 매수 화살표가 빨강, 매도 화살표가 파랑이라 같은 화면에서 뜻이 반대로 보일 수 있다. 신호 차트에 범례("빨간 위 화살표 = 매수 신호")를 두고, 두 차트를 한 화면에 함께 둘 때 색 체계를 통일할지는 Module 13 착수 때 사용자와 정한다.

## 12. 모듈 분할 요약

| 모듈 | 내용 | 비고 |
| --- | --- | --- |
| Module 9 | 데이터 수집·백필 | KIS 일봉·수급·공매도·신용, 상장폐지 종목, 시장조치 이력, 공시 이벤트 일괄 적재 |
| Module 10 | 특징·라벨 | 시점 규칙, 횡단면 순위, Triple-barrier 라벨, 누출 테스트 |
| Module 11 | walk-forward 학습·평가 리포트 | 합격선 1~3 판정 |
| Module 12 | 일일 배치·`signals` 저장·기록 전용 운영 | `signal_worker`, dry-run 실행기, 누락 재실행, 그림자 시험 3개월 시작(합격선 4 판정은 Module 13 공개 조건) |
| Module 13 | 채팅 `[SIG-n]` 연동, 적중률 화면, 종목별 신호 차트(11.3절) | 합격선 4 통과 후 사람이 켬 |
| Module 14 | (나중) 자동 주문 실행기 | 8.3절 요구사항, PRD 개정·개발자 논의 선행 |

각 모듈의 완료 기준은 PRD v3.9 7절에 있다.

## 13. 기존 PRD 규칙과의 관계

| 기존 규칙 | 영향 | 처리 |
| --- | --- | --- |
| 1절 원칙 1 Read-Only(매매 실행 API 배제) | 자동 주문은 정면으로 충돌 | 이번 범위는 dry-run만이라 유지. Module 14 시작 전 개발자 논의와 PRD 개정 필요 |
| Decimal 고정(8.4 #3, CLAUDE.md 수칙 3) | 모델 내부는 float가 필요 | 모델 학습·추론 내부만 예외. 밖으로 나가는 값은 Decimal(9절) |
| `workers=1`, `gpu_semaphore` | 학습이 Uvicorn과 GPU를 쓰면 충돌 | 별도 프로세스, CPU 전용. 충돌 없음 |
| LLM 외부 입력 제한(3.1) | 신호 요약이 새 입력 | 입력 목록에 신호 요약을 더함. 계좌번호·키·토큰은 계속 보내지 않음 |
| 매수·매도는 `[P-n]`·`[DOC-n]` 근거 필수 | `[SIG-n]`이 새 태그 | `[SIG-n]`은 단독 근거 불가. 기존 규칙 강화 방향 |
| LangGraph Fan-Out 빈 대상 `"synthesizer_node"`, `verified_stock_results` 리듀서 금지 | 상태 필드 추가 | 새 Fan-Out 없음. Node 3에서 읽는 `signal_context`는 리듀서 없는 필드 |
| `overhang_events` 복합키, `crno` 우선주 전파 | 과거 일괄 적재 | 같은 키로 Upsert, 스키마 변경 없음 |
| 5.4 스코어카드 단기 모멘텀(20일선 상회 가점) | 국내 단기 반전 연구와 방향이 다를 수 있음 | 스코어카드는 바꾸지 않는다. 두 출력이 엇갈릴 수 있음을 화면·답변에서 그대로 보여 준다 |
| 4절 KIS 호출 `Semaphore(2)` | 백필·배치가 같은 앱 키 사용 | 워커는 자체 제한(초당 10건 이하, 장중 감속)과 Redis 토큰 공유 |
| `KIS_VIRTUAL_*`는 선택 사항 | Module 14에서는 모의계좌 우선 | 지금은 선택 사항 유지. Module 14에서 필수로 바뀜 |
| 카드 채점은 Uvicorn 수명주기 안에서 실행(`card_scoring.score_daily`) | 신호 배치는 밖에서 실행 | 의도된 차이. 신호 작업은 CPU 부하가 커서 분리 |
