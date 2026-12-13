# Auto-Axe 수동 수집 레지스트리 및 입력 절차

> 무료 자동 수집으로 동일 정의와 시각의 데이터를 얻을 수 없을 때, 수동 기록한다. 수동 입력을 자동 수집으로 표시하지 않는다. [시장 데이터 소스 정책](./Market_Source_Policy_20261123.md)을 따른다.

## 수동 항목 목록

| series_id | 화면/공식 출처 | 입력 항목 | 기록 시기 | 구별해야 할 것 |
|---|---|---|---|---|
| `DRAM_DDR5_UDIMM_16GB_SESSION_AVG` / `DRAM_DDR5_RDIMM_32GB_SESSION_AVG` | [DRAMeXchange](https://www.dramexchange.com/) Module Spot Price | 지정 Item, Session Average, 섹션 Last Update, 단위 확인 | 주간 발표 확인 | [명세](./DRAMeXchange_Module_Spot_Prices.md) |
| `CNN_FEAR_GREED` | [CNN Fear & Greed](https://edition.cnn.com/markets/fear-and-greed) | `score` (0~100), `category`, 화면 기준시각·조회시각 | 정기 점검(예: 미국 장 중/종료 후) | CNN 제공 점수 vs 자체 심리지표 |
| `SEIBRO_OVS_STOCK_TOP50_SETTLEMENT` | [SEIBro 해외주식 종목별내역 TOP50](https://seibro.or.kr/websquare/control.jsp?w2xPath=/IPORTAL/user/ovsSec/BIP_CNTS10013V.xml&menuNo=921) | 국가·조회기간·조회기준일·매수결제/매도결제/순매수결제(USD), 종목코드·종목명·순위 | 결제 결과 게시 후 수동 조회 | **전체 시장 합계나 실시간 체결 데이터 아님.** [상세](./SEIBro_Overseas_Stock_Flows.md) |
| `VIX_INTRADAY` | [Cboe VIX](https://www.cboe.com/tradable_products/vix/) | 표기된 VIX 수준, 사이트 시각·지연표시 | 장중값이 꼭 필요할 때 | 공식 Cboe **일별 CSV**와 별도 |
| `UST_2Y_INTRADAY` | [토스증권 지정 페이지](https://www.tossinvest.com/indices/ROB.US2YT-RR) | 수익률 %, 원본 시각·지연 | | 토스증권 실패/실행 불가 시에만 Treasury BC_2YEAR 임시 일별; 금리 선물로 대체 금지 |
| `UST_10Y_INTRADAY` | [Treasury 공식 일별](https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics) 외 수동 장중 수익률 출처 | 원본 출처, 현물/지표형, 10Y %, 화면 지연 | 장중 추적 필요 시 | 국채 현물 수익률 vs 선물 가격 |
| `WTI_FUTURES_INTRADAY` | 공개적으로 열람 가능한 거래소/상품 페이지 | 가격 USD/bbl, 거래소·선물 월물, 지연표시 | 장중값이 필요할 때 | EIA WTI 현물 **일별**과 별도 |
| `BRENT_FUTURES_INTRADAY` | ICE 등 상품 표시 화면 | 가격 USD/bbl, 거래소·월물·지연 | 장중값이 필요할 때 | 현물 Brent 일별과 별도 |
| `EARNINGS_CONSENSUS` | 각 기업 IR 및 권한 있는 공개 금융 자료 | ticker, 회계연도/분기, forecast EPS/revenue, 애널리스트 수(명시된 경우), 날짜 | 실적 전 예상치 비교 필요 시 | SEC **회사 자체 guidance**와 분리 |
| `EARNINGS_GUIDANCE_EXCEPTION` | 기업 공식 IR PDF/실적콜 등 | metric, 범위, FY/Q, GAAP 여부, 최초 발표, 원문 링크 | 자동 parser 실패 시 | 리뷰필요 사유 기록 |
| `US_EQUITY_WITCHING_VERIFY` | OCC/OIC·Cboe·CME 공식 계약 일정 | 실제 4개 상품군별 YES/NO/UNKNOWN, ET 세션 및 근거 링크 | 주간 확인·휴장/상장/정정 시 | 미확인 시 트리플/쿼드러플 단정 금지. [분류 기준](./US_Equity_Witching_Calendar.md) |
| `EXPIRATION_EXCEPTION` | [OCC 공식](https://www.optionseducation.org/referencelibrary/expiration-calendar), [CME 공식](https://www.cmegroup.com/tools-information/calendars/expiration-calendar.html) | 상품별 명목 만기·최종거래·처리·결제일 | 휴일/특별처리 공지 시 | 달력의 일반 셋째 금요일 규칙으로 대체 금지 |
| `ECONOMIC_FORECAST` | 적법하게 공개된 컨센서스 원문 | 지표명·예상치·조사시점·단위 | 주요 발표 직전 | 공식 actual과 별개; 허위 컨센서스 생성 금지 |

**정책금리 Fed/BOJ/BoE/ECB는 공식 공개 RSS/페이지/API로 감지**하므로 전체가 수동은 아니다. RSS 파싱이 실패하거나 성명에서 정책 목표 수치 추출이 불확실한 경우 **해당 이벤트만 수동 검수**한다.

## 권장 CSV/JSONL 구조

CSV 헤더(UTC ISO 8601 표준):

```csv
series_id,instrument_type,source_url,as_of_utc,collected_at_utc,frequency,value,unit,category,quote_currency,exchange,contract,source_delay_minutes,operator,note,verification_status
```

예시(실제 관측값이 아닌 **형식 예시**):

```csv
series_id,instrument_type,source_url,as_of_utc,collected_at_utc,frequency,value,unit,category,quote_currency,exchange,contract,source_delay_minutes,operator,note,verification_status
CNN_FEAR_GREED,SENTIMENT,https://edition.cnn.com/markets/fear-and-greed,,2026-11-22T12:00:00Z,snapshot,65,index,greed,,,,,manual-user,Source had no explicit as-of,unverified
```

- 화면에 데이터 기준시각이 없으면 `as_of_utc`는 **비워 둔다**. 현재 시각으로 추정해 넣지 않는다.
- `collected_at_utc`는 실제 입력시간. 0이나 결측치를 실측치로 취급하지 않는다.
- `verification_status`: `unverified|checked|rejected`; 수동 입력은 자동 데이터와 충돌하면 별도 진실성 검증이 필요하다.
- 저작권 있는 화면/원본 내용을 통째로 복제하지 않고 숫자·최소한의 메타데이터·출처 링크만 보관(사용권 확인 필수).
- 수동 관측은 **자료를 확인한 시각 이후부터만** 백테스트에서 이용 가능. 날짜·시간이 불명확하면 PIT 전략 입력에서 제외.

## 유형화된 수동 참고 자료 (5개, v1)

기존 CSV 헤더를 유지한다. 위 5개 `typed` 항목의 `value` 셀에는 CSV quoting을 적용한 JSON 객체를 입력한다. `kind`는 series_id와 같아야 하며, `record_key`는 동일 자료의 수정본에 재사용하는 비어 있지 않은 식별자이다. 동일 키·내용은 중복 저장하지 않고 내용 변경은 개정으로 기록한다. 다른 종목/기간/자료에 같은 키를 재사용하지 않는다. JSON의 미확인 선택 필드는 명시적 `null`, 금액·수치는 Decimal 문자열, 일자는 `YYYY-MM-DD`, 시각은 timezone이 명시된 ISO 8601로 입력한다. 단위는 원본 기준이며 임의 환산하지 않는다. 모든 필드는 필수(결측 허용 필드도 null을 명시). 미등록 필드, 비유한 숫자, 잘못된 일자/시각, 근거 URL 오류는 거부한다.

| kind | `kind`, `record_key` 외 필드 | 결측/검증 |
|---|---|---|
| `EARNINGS_CONSENSUS` | `ticker`, `fiscal_year`, `fiscal_quarter`(Q1~Q4/FY), `forecast_eps`, `forecast_revenue`, `currency`, `analyst_count`, `survey_date` | EPS/매출 중 하나 이상, 매출 음수 금지; 애널리스트 수 null 가능 |
| `EARNINGS_GUIDANCE_EXCEPTION` | `ticker`, `fiscal_year`, `fiscal_quarter`, `metric`, `accounting`(GAAP/ADJUSTED/UNKNOWN), `low`, `high`, `unit`, `published_at`, `published_date`, `review_reason` | 범위 중 하나 이상, low≤high; 발표일/시각 미확인 null 가능 |
| `US_EQUITY_WITCHING_VERIFY` | `session_date_et`, `families` | EQUITY_OPTION, INDEX_OPTION, INDEX_FUTURE, SINGLE_STOCK_FUTURE 4개 키 필수. 각 값은 `state`(YES/NO/UNKNOWN), `source_id`(occ/cme/cboe_expiry, 상품군 제한), `source_url`, `evidence_ref`, `contract_ref`, `family_coverage` 객체. YES는 계약 근거 필수, NO는 명시적 전체 상품군 확인 필수, UNKNOWN은 계약 미확정. Cboe 개별 상품 자료로 전체 부재 단정 금지 |
| `EXPIRATION_EXCEPTION` | `product`, `venue`, `nominal_expiry_date`, `last_trade_date`, `last_trade_at`, `processing_date`, `processing_at`, `settlement_date`, `settlement_at`, `reason` | 최종거래/처리/결제 일자 또는 시각 하나 이상; 나머지는 null. ET 기준 일자와 시각이 함께 있으면 일치해야 함 |
| `ECONOMIC_FORECAST` | `indicator`, `reference_period`, `forecast`, `unit`, `survey_at`, `survey_date` | 조사시각 미확인 null. 공식 actual 입력 금지 |

기존 `market_cli manual-preview/manual-import/manual-review` 경로를 그대로 사용한다. `verification_status=unverified`, HTTPS 원문 문서 URL, 입력자 필수이며 자기 검수(공백 우회 포함)는 거부한다. 공급원 `manual:<series_id>`의 승인·fetch/storage 권한은 별도 관리자 확인 필요. 이 5개는 owner-only/비거래/재배포 금지이며 기존 문자열 `reported_value` 자료는 자동 승격하지 않는다. 실제 원문과 권한은 독립 검수자가 확인해야 한다. 합성 검증 성공은 운영 승인 근거가 아니다.

조회: `GET /api/v1/dashboard/authorized/manual/{series_id}?as_of=<UTC>&limit=100` (최대 200), 인증 세션 및 현재 grant 필수. 현재 grant/mapping 내 동일 키의 최신 PIT 개정이 독립 `checked` 상태인 경우에만 구조화된 상세값을 반환한다. 새 미검수/반려 개정은 이전 값을 자동 복원하지 않는다. 이전 승인 내용은 그 당시 as_of 조회로 확인한다. `available_at`은 원 관측 가용·저장·검수 시각 중 가장 늦은 시각이다. 권한 회수/회전은 과거 cutoff에도 적용한다. 검수 상태 변화는 원 관측 version을 변경하지 않고 SSE `market.refresh`를 통해 REST 재조회한다. 전용 화면은 `/data/manual-<series_id>`이며, 공식 actual/SEC guidance/확정 expiry 원장에 자동 병합하지 않는다. 수동 만기 검수 패널은 4개 상품군의 근거 상태를 보여줄 뿐 triple/quad 확정 판정을 생성하지 않는다.

## 입력·검증 흐름

1. 수집기가 자동 소스 사용 불가/정책 제한/필수 필드 누락 시 `manual_required` 이벤트 생성.
2. 해당 출처를 사람이 열어 대상 수치와 원상품 구분 확인 → `as_of`가 명시되어 있으면 기록.
3. CSV 한 행 또는 UI 수동 폼에 입력하고 `operator`, 원문 URL, 조회시각, 지연표시·단위를 기록.
4. 가능한 경우 다른 **무료 공식** 발표 자료로 교차검증하고 `checked` 처리.
5. DB에서 `provider=manual`로 별도 저장하고, 자동 데이터와 혼합 평균을 내지 않는다.

## 미지원·제약 상태

- **PizzINT:** DOUGHCON만 공개 JSON API로 수집하며 수동 수집 항목은 없다. API 실패 시 미수집으로 처리한다.

기본 시장가격은 Binance Spot BTC 및 금·은·구리·WTI·Brent 연동 영구선물이다. yfinance VIX·국채 3M/5Y/10Y/30Y는 지연 가능 지표이며 주식·ETF 지정 데이터에도 사용한다. 수동 WTI/Brent 실제 만기선물 및 현물, Yahoo 비교값은 Binance 계약과 독립 시계열이다. 토스증권 2Y 최우선, 자동 수집은 허가 전 비활성; 실패/실행 불가 시에만 Treasury BC_2YEAR 임시 일별 fallback. CNN/SEIBro/DRAM의 자동·수동 저장 및 활용 모두 권한 범위를 확인한다.
