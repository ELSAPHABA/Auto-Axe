# 미국 주식 파생상품 트리플·쿼드러플 위칭 캘린더

> R15 원장 대조: independently pinned reviewed bundle의 오프라인 완비 검사와 명시적 read-only `--compare-ledger`를 구분한다. 과거 cutoff와 현재 DB cutoff에서 exact contract의 현재 권한으로 보이는 checked revision 집합/시각/권한 및 reviewed product calendar가 모두 일치해야 한다. 미래 검증시각 및 공백뿐인 grant evidence는 writer/read/SSE에서 거부한다. 실제 출처 권리·원본 진위·전체 계약 목록 인증 또는 자동 승격이 아니다. [절차](../user-guide/PHASE2_OPERATIONS.md), [작업 기록](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-ledger-admission.md).

> 2026-12-15 R15: 동일 exact source/family/contract의 현재 PIT independently checked 근거 간 세션/명목 만기/last-trade/processing/settlement/basis 충돌 시 확정 분류 PENDING/UNKNOWN, 관련 DTE 억제. 기존 calendar 예상 일정과 actual 계약 근거 분리. 검수 개정으로 해소, 과거 PIT 유지. [실제 PG synthetic 검증](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-expiry-runtime-conflict-fence.md); 실제 거래소 원본·권리 미충족.

> 2026-11-27 사용자 변경: 규칙 기반 표준 분기 만기 예상 일정이 기본. 공식 거래일 캘린더로 휴장일 자동 보정하며, 실제 계약별 만기 근거는 별도 검수한다. 직접 OCC/CME/Cboe 자동 취득은 기본 예상 일정의 선행 조건이 아니다.

## 0. 기본 예상 일정 (구현)

- 3·6·9·12월 셋째 금요일을 명목 후보로 생성하고, 검수된 NYSE Arca 주식시장 정규 거래일 캘린더에서 직전 열린 세션까지 역순 보정한다. 연속 휴장도 처리하며 조기 폐장은 열린 거래일이다. 예: 2027-06-18 Juneteenth 대체 휴장 → 2027-06-17.
- 달력일 DTE 및 미국 주식시장 거래일 DTE는 America/New_York 날짜 기준이다. 목표 당일 0, 오늘 제외/목표일 포함. 지난 만기의 DTE는 null. 확인된 거래일 범위 밖이나 누락된 구간에는 값을 추정하지 않는다. 현재 NYSE Arca 캘린더는 2028년까지이며, 이후 기존 검수 manifest로 확장한다.
- `GET /api/v1/dashboard/expiry-calendar`는 기본적으로 휴장일 보정 후 다음 예상 만기를 자동 선택한다. `candidate_date=YYYY-MM-DD`로 명목 분기 후보를 지정할 수도 있다. 별도 `projection`에 명목/예상일, 두 DTE, 달력/규칙 버전 반환. 60초 프런트 조회로 갱신.
- 주식시장 거래일 DTE는 실제 선물/옵션 상품별 거래 세션 DTE가 아니다. 실제 계약의 휴장 예외, 정산/최종 거래, 활성 계약, 세 마녀/네 마녀 성립은 아래 공식 검수 경로에만 의존한다. 추정값은 기존 확정 근거 테이블이나 trading gate에 승격하지 않는다.

## 1. 구분 및 이벤트 정의

| 상품군 (product_family) | Triple Witching (세 마녀의 날) | Quadruple Witching (네 마녀의 날) |
|---|---|---|
| 개별주식 옵션 (`EQUITY_OPTION`) | 포함 | 포함 |
| 주가지수 옵션 (`INDEX_OPTION`) | 포함 | 포함 |
| 주가지수 선물 (`INDEX_FUTURE`) | 포함 | 포함 |
| 개별주식 선물 (`SINGLE_STOCK_FUTURE`) | 미포함 | 포함 |

미국 주식시장 기준 3·6·9·12월 셋째 금요일이 통상적인 분기 동시 만기 후보일이다. 상품별 휴장·만기·정산 규칙이 다르므로 공식 일정으로 확인한다. 월말 분기 옵션(EOQ)이나 매주/매일 옵션 만기, 개별 선물 롤오버일은 분기 동시 만기와 동일한 이벤트로 간주하지 않는다.

**현행 시장 구조 (중요):** OneChicago의 증권거래소 등록 철회는 2020-09-30 효력 발생. 이후 미국 개별주식 선물 시장의 공백 때문에 분기 동시 만기를 트리플 위칭이라고 부르던 기간이 있었으나, CME가 2026-07-27 개별주식 선물을 재도입했다. CME의 현재 상품 페이지에서 55개 미국 주식 대상 상품 및 분기별 계약을 확인할 수 있다. 통상 최종거래는 만기월 셋째 금요일 16:00 ET, 현금결제는 기초주식 공식 종가 기준이다. 따라서 **2026년 하반기 이후에도 실제 4개 상품군의 동시 만기 가능**; '2020년 이후 쿼드러플 위칭 없음'이라는 고정 규칙 금지. 상장·폐지 및 실제 계약 일정을 확인해 판정한다.

## 2. 무료 공식 출처

| 상품군 | 우선 출처 | 확인 대상 |
|---|---|---|
| 주식/ETF 옵션 | [OCC/OIC 만기 달력](https://www.optionseducation.org/referencelibrary/expiration-calendar), [Cboe 옵션 거래시간 및 휴장](https://www.cboe.com/about/hours/us-options) | 표준 월간 옵션 만기, 휴장 및 계약별 예외 |
| 지수 옵션 | OCC/OIC, Cboe 상품 사양 및 [정산값](https://www.cboe.com/index_settlement_values) | 지수별 만기·AM/PM 정산 |
| 주가지수 선물 | [CME 주가지수 롤·만기일](https://www.cmegroup.com/trading/equity-index/rolldates.html), [CME 최종정산 절차](https://www.cmegroup.com/trading/equity-index/settlement.html) | NQ/ES 등 실제 계약 만기 (롤 날짜와 구분) |
| 개별주식 선물 | [CME Single Stock futures 상품 및 계약 명세](https://www.cmegroup.com/markets/equities/single-stock-futures), [CME SSF FAQ](https://www.cmegroup.com/articles/faqs/faq-single-stock-futures.html), [CME 만기 캘린더](https://www.cmegroup.com/tools-information/calendars/expiration-calendar.html) | 실제 상장된 분기 계약, 마지막 거래일, 정산일, 휴장 조정 |

시장 구조의 출처: [SEC OneChicago 등록 철회 공지](https://www.sec.gov/rules-regulations/2020/12/onechicago-llcs-notice-withdrawal-registration-national-securities-exchange-solely-purposes-trading), [CME 2026-06-30 출시 발표](https://www.cmegroup.com/media-room/press-releases/2026/6/30/cme_group_to_launchsinglestockfuturesonjuly27.html), [CME 현행 상품 페이지](https://www.cmegroup.com/markets/equities/single-stock-futures).

공식 공개 일정은 무료 열람 범위에서 이용. 자동 파싱은 각 사이트의 약관/허용 범위 확인 후 사용하고, 불가하면 공식 자료를 수동 입력한다. **CME 실시간 거래 데이터 라이선스 및 유료 피드 불필요**: 일정 이벤트 수집이 목적이다. yfinance 옵션 체인 만기 목록은 개별 종목 보조 검증용 후보이며, 시장 전체 위칭 유형의 단독 확정 출처가 아니다. Binance/MEXC 영구선물 및 암호화폐 옵션은 미국 주식 위칭 판정에서 제외한다.

## 3. 이벤트 분류 파이프라인

1. 매년 3·6·9·12월 셋째 금요일 후보일 생성. 휴장 여부와 각 계약의 실제 만기일은 공식 캘린더·상품 사양·정정 공지로 별도 확인한다.
2. 미국 동부시간(`America/New_York`)의 실제 만기 세션(`effective_session_date`)을 상품군별로 정규화하고, 명목 만기일/최종 거래일/처리일/정산 시각을 각각 보존한다. 동일 세션에 속해도 AM과 PM 정산이 서로 다를 수 있다.
3. 분기 표준 만기 대상의 실제 활성 계약 존재 및 같은 세션 만기 여부를 확인하고, 상품군별 `YES/NO/UNKNOWN`으로 기록한다. 데이터 미수집은 `NO`가 아니다. 개별주식 옵션과 ETF 옵션을 별개의 '마녀'로 세지 않으며, 지수선물 옵션을 별도로 더하지 않는다.
4. 기본 3개 상품군 모두 `YES`이고 개별주식 선물 `NO`이면 `TRIPLE_WITCHING`; 네 상품군 모두 `YES`이면 `QUADRUPLE_WITCHING`. 미확인 상품군 때문에 분류가 확정되지 않으면 `PENDING_VERIFICATION`, 3개 미만이 확정된 경우 `NONE`(단, 미확인으로 결과가 달라질 수 있으면 보류). 4종 동시 만기는 **한 건의 QUADRUPLE 이벤트**로 기록하며 TRIPLE 이벤트를 중복 생성하지 않는다.
5. 시장 보도에서 관행적으로 같은 분기 만기일을 triple/quad라고 부를 수 있으므로 원문 명칭은 `reported_label`에 보존하되 공식 계약 근거에 따른 `event_type`과 분리한다.
6. 미국 휴장/예외 변경 시 기존 레코드 수정 이력을 남긴다. 주간 정기 갱신 및 변경 공지 확인; 해당 주에는 일별 확인 권장.

### 판정 예시 (구현 참고용, 실제 만기일 확정 목록 아님)

```python
from datetime import date, timedelta

FAMILIES = (
    "EQUITY_OPTION", "INDEX_OPTION", "INDEX_FUTURE",
    "SINGLE_STOCK_FUTURE",
)

def third_friday(year, month):
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)

def classify_witching(status):
    # status: each family -> True (confirmed), False (confirmed absent), None
    core = [status.get(key) for key in FAMILIES[:3]]
    ssf = status.get(FAMILIES[3])
    if any(v is False for v in core):
        return "NONE"
    if any(v is None for v in core) or ssf is None:
        return "PENDING_VERIFICATION"
    return "QUADRUPLE_WITCHING" if ssf is True else "TRIPLE_WITCHING"

assert classify_witching(dict(zip(FAMILIES, [True, True, True, False]))) == "TRIPLE_WITCHING"
assert classify_witching(dict(zip(FAMILIES, [True, True, True, True]))) == "QUADRUPLE_WITCHING"
assert classify_witching(dict(zip(FAMILIES, [True, True, True, None]))) == "PENDING_VERIFICATION"
```

셋째 금요일 함수는 후보 날짜 생성용이다. 휴장 전일로 무조건 이동시키지 않고 공식 계약 명세로 실제 날짜를 확정한다. 예: 2026-06-19 Juneteenth의 명목 만기·처리일 차이는 [OCC 공지 56694](https://infomemo.theocc.com/infomemos?number=56694) 참조.

## 4. 저장 필드 및 분석 피처

기존 `event_calendar` 기반 계약별 원자료에서 파생 위칭 이벤트를 생성한다.

| 필드 | 정의 |
|---|---|
| `market` | `US_EQUITY` |
| `event_type` | `TRIPLE_WITCHING` / `QUADRUPLE_WITCHING` / `PENDING_VERIFICATION` / `NONE` |
| `candidate_date` | 분기 셋째 금요일 후보 |
| `effective_session_date` | 검증된 미국 동부시간 세션 날짜 |
| `family_status` | 4개 상품군 YES/NO/UNKNOWN |
| `contract_refs` | 실제 계약·상품군 및 원본 이벤트 식별자 목록 |
| `source_urls`, `verified_at_utc`, `revision` | 원본 출처, 확인 시각, 변경 이력 |
| `expiry_date`, `last_trade_at`, `processing_at`, `settlement_at`, `am_pm` | 계약별 원본 레코드에 보존; 위칭 이벤트에 단일 정산 시각을 강제하지 않음 |
| `reported_label` | 외부 관행적 명칭(선택) |

별도 분석 지표:

- `IS_TRIPLE_WITCHING_DAY`, `IS_QUADRUPLE_WITCHING_DAY`: 상호 배타적 0/1. 미확인 분류는 null.
- `IS_WITCHING_DAY`: 확정된 두 유형 공통 플래그.
- `DTE_TRIPLE_WITCHING`, `DTE_QUADRUPLE_WITCHING`: 다음 **각 유형의 확인된 이벤트**까지 달력일 수(ET 기준). 없으면 null; 예정 후보는 별도 표시.
- `TRADING_DAYS_TO_WITCHING`: 미국 거래소 세션 달력으로 계산하는 별도 거래일 수. 이벤트 당일 0.
- 과거 백테스트에서는 당시 확인 가능했던 캘린더 버전만 사용하고, 거래량/변동성 변화가 위칭 자체 때문에 항상 발생한다고 가정하지 않는다.

현재 상태: 기본 분기 예상 일정/휴장일 보정/DTE/API/UI 및 기존 공식 계약 검수 저장·조회 경로 구현. 실제 계약 전수 검증 및 운영 공급자 연결은 별도. [Session 14](../../.ai-context/phases/phase-02/2026-11-27-14.md) 참조.

2026-12-15 재감사(공개 문서 열람, 운영 수집 아님): [CME SSF 상품](https://www.cmegroup.com/markets/equities/single-stock-futures), [SSF FAQ](https://www.cmegroup.com/articles/faqs/faq-single-stock-futures.html)의 현금결제/기초주식 종가 및 분기 계약, [Cboe SPX](https://www.cboe.com/tradable-products/sp-500/spx-options/spx-specifications/)의 표준 AM 상품 직전 영업일 최종거래와 SPXW PM 상품 당일 최종거래, [OCC equity options](https://www.theocc.com/clearance-and-settlement/clearing/equity-options-product-specifications)의 월간 셋째 금요일/실물 인도 T+1, [Binance Options exchangeInfo](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-options/api/rest-api/market-data)의 expiryDate/status/settleAsset를 코드 계약과 대조했다. 기존 명목 만기·최종거래·처리·정산 분리와 미국 위칭/암호화폐 상품 분리가 맞으며 자동 실계약/시간 추정은 추가하지 않는다. CME SSF 현행 daily bulletin(현재 URL은 가변, 예비본/확정본의 날짜 불일치 주의)에서 분기 계약이 존재한다는 공개 증거는 확인했으나 날짜별 공식 고정본, source 권리, 실제 계약/session/정산 근거 및 독립 review 없이 특정 후보의 YES/NO나 위칭 상태를 게시하지 않는다. [상세 감사](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-audit-revisions.md).

동일일 후속: 공식 [Cboe Hours & Holidays](https://www.cboe.com/about/hours/us-options)에서 연결한 [2026 Options Expiration Calendar](https://cdn.cboe.com/resources/options/Cboe2026OPTIONSCalendar.pdf) 1페이지 WF-242411의 색상 범례와 12월 날짜를 직접 대조했다. 12/17 표준 AM 지수 옵션 최종거래, 12/18 표준 만기; 일반 안내로서 변경 가능하며 활성 계약 전수 목록은 아니다. [CME 미국 지수 분기 표](https://www.cmegroup.com/trading/equity-index/rolldates.html)는 2026-12-18 만기와 12-14 roll을 분리한다. CME NVIDIA 단일주식선물 상품 명세/기존 공시와 공식 페이지의 SNVDAZ6 표기는 개별 계약 검수 후보이나 현재 날짜 고정 원본 및 정확한 session/settlement/권리·독립 검수는 별도. OCC AAPL series 및 CME YM calendar 검색 표시는 full page에서 독립 재확인되지 않았다. 이 자료로 자동 YES/NO를 저장하거나 상품별 거래 세션 달력을 추정하지 않는다. [세부 공개 자료 감사](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md).
