# SEIBro 해외주식 매수·매도 결제 통계 수집 명세

> 상태(2026-11-28 Session26): Scrapling 0.4.15 DynamicSession + Selector 실제 공개 화면 조회 검수 및 표시 금액 보정 없는 반올림 차이 처리. 미국 15개 scope 일괄 자동 검증·영속 일일 스케줄 및 조건부 거래 권한 유지. 운영 자동 이용 권한·egress 미확인, 운영 미배포. 무료 정책 적용. §10의 실측 결과가 이전 검수 이력을 보완한다.

> **2026-12-05 추가 검증:** SEIBro 실제 공개 사이트에서 15/15 scope·750행 수집 후, 전용 내부 네트워크·HTTPS 허용목록 프록시를 통해 **별도의 PostgreSQL 검증 DB에 15개 검증 스냅샷·750행 원자적 적재 완료**. 스케줄러 1회 실행 `not_due` 및 중복 방지 확인. [실사이트/DB E2E 보고서](./SEIBRO_LOCAL_LIVE_DB_E2E_20261205.md). **기존 운영 DB에 배포하거나 상시 실행 스케줄러를 가동한 것은 아님.**

공식 [국제거래외화증권예탁결제정보](https://www.data.go.kr/data/15043445/openapi.do)는 무료 REST(JSON/XML), 공공누리 2유형, 개발/운영 자동승인 및 인증키 신청 경로를 제공한다. 제공 설명은 국가/시장/증권구분 결제 통계이며 지정 TOP50의 ISIN·순위·기간별 정확한 종목 결제금액 제공은 확인되지 않았다. 따라서 별도 통계를 TOP50 원장에 대체 저장하지 않는다. 한국예탁결제원 [공유자원포털](https://api.seibro.or.kr/pubc/pubr/cmm/CMPubrHome/viewCMPubrHome.do)에서 정확한 API 계약을 확인하거나 portal@ksd.or.kr에 문의한다. 상세 검증은 [Session 18](../../.ai-context/phases/phase-02/2026-11-28-18.md).

## 1. 원본 페이지와 확인한 범위

- **제공처:** 한국예탁결제원 증권정보포털 **SEIBro**
- **사용자 지정 원본:** [종목별내역(주식TOP50)](https://seibro.or.kr/websquare/control.jsp?w2xPath=/IPORTAL/user/ovsSec/BIP_CNTS10013V.xml&menuNo=921)
- **화면 정의:** `/IPORTAL/user/ovsSec/BIP_CNTS10013V.xml` (2026-11-23 HTTP 200, UTF-8 XML로 직접 확인)
- **메뉴 제목:** `종목별내역(주식TOP50)`
- **수집 목적:** 국내 투자자의 해외주식 매수·매도 결제 동향을 참고하는 **서학개미 수급 지표**. 그러나 **'개인투자자만'의 거래라고 단정하지 않는다**. 집계 대상은 SEIBro가 포착한 외화증권 예탁·결제 내역이며 국내 개인투자자 전체의 원시 주문·체결 데이터와 다른 통계다.
- **범위 주의:** 해당 화면은 **주식 TOP50 랭킹**이다. **전체 해외주식 시장의 전 종목 합계/국내 투자자 총 매수·매도액**이라고 이름 붙이지 않는다. 50위 밖 종목은 포함되지 않을 수 있다.

## 2. 원본 화면에서 직접 확인한 조회 옵션

| 기준 | 실제 화면 값 | Auto-Axe 기본/비고 |
|---|---|---|
| 현황구분 | `결제금액` (값 `2`), `보관금액` (값 `1`) | **결제금액**. 보관금액은 보유 잔고이므로 매매 수급 지표에서 제외 |
| 세부구분 | `매수결제` (`1`), `매도결제` (`2`), `매수+매도결제` (`3`), `순매수결제` (`4`) | 네 유형 모두 별도 조회·순위를 기록. 랭킹 기준이 다르므로 통합 시 유의 |
| 조회기간 | `1주` (`1`), `1개월` (`2`), `3개월` (`3`), `6개월` (`4`), `1년` (`5`) | 각 기간을 분리 저장. **일별 개별 결제액을 제공한다고 단정하지 않음** |
| 국가 | `전체` (`ALL`), `미국` (`US`), `홍콩` (`HK`), `중국` (`CN`), `일본` (`JP`), `베트남` (`VN`) | **미국 `US` 우선**, 필요하면 전체/타국가 추가 |
| 금액 단위 | 화면 표기 `단위 : USD` | USD, 환율 변환으로 만든 KRW 원본값으로 오인하지 않음 |
| 조회기준일 | 화면의 조회기준일 선택 | 결제 기준일을 **원본 메타데이터**로 저장, 수신시각과 분리 |

## 3. 결제금액 화면의 실제 테이블 컬럼

아래 필드명은 직접 다운로드한 **WebSquare 화면 XML의 `grid2` 컬럼 정의**에서 확인했다. 백엔드 실제 반환 스키마/숫자 값까지 테스트한 것은 아니다.

| 화면 컬럼 | XML 필드 | 권장 정규화 키 |
|---|---|---|
| 순위 | `RNUM` | `rank` |
| 국가 | `NATION_NM` | `country_name` |
| 종목코드 | `ISIN` | `isin` — 거래소 티커라고 간주하지 않음 |
| 종목명 | `KOR_SECN_NM` | `security_name` |
| 매수결제 | `SUM_FRSEC_BUY_AMT` | `buy_settlement_usd` |
| 매도결제 | `SUM_FRSEC_SELL_AMT` | `sell_settlement_usd` |
| 매수+매도결제 | `SUM_FRSEC_TOT_AMT` | `gross_settlement_usd` |
| 순매수결제 | `SUM_FRSEC_NET_BUY_AMT` | `net_buy_settlement_usd` |

**해석:** 순매수 결제금액은 일반적으로 매수 결제금액 − 매도 결제금액이다. 원본 `SUM_FRSEC_NET_BUY_AMT` 값을 우선 보존하고, 같은 종목·기간·국가의 매수/매도 값이 모두 있는 경우에만 계산 검증한다. **랭킹 외 결측 종목을 0원으로 보정하지 않는다.**

**결제와 체결의 차이:** SEIBro 화면 안내는 `결제금액`을 *결제금액이 있는 매수·매도 거래*의 금액으로 설명하며 인수·인도·계좌대체 건은 제외한다고 표기한다. 한국시간 기준 결제처리·권리처리 완료일을 조회기준일로 사용한다. 따라서 체결 당일 실시간 거래량/계좌별 수익금으로 해석하지 않는다.

## 4. 스크래핑 설계 — 구현 전 검증 사항

[Scrapling 수집 표준](../tech-stack/data-collection.md) 및 [보안 설계](../tech-stack/security.md)를 따른다. UI 동작·셀렉터·권한 검증 전 자동화 비활성, 허용 수동 fallback.

- **예정 방식: 공개 화면 스크래핑**. 실제 HTML 엔트리 `/websquare/control.jsp`는 HTTP 200으로 약 1KB **WebSquare 로더**만 반환하며 테이블 데이터는 정적 HTML에 없다. 화면 정의 XML `BIP_CNTS10013V.xml`은 2026-11-23 확인했다.
- 웹 화면을 정상적으로 렌더링하는 **Scrapling 기반 정상 브라우저 렌더링(승인 및 격리 검증 후)**로 현황구분→세부구분→조회기간/기준일→국가→조회 순서에 따라 화면 표시 테이블을 읽는 방법을 우선 설계한다. **셀렉터·전송 요청 본문·쿠키 정책은 브라우저 실제 세션에서 검증한 뒤 확정**하며, 지금은 미검증이다.
- 화면 XML에는 `submission_getImptFrcurStkSetlAmtList`라는 결제금액 관련 전송 정의가 보인다.
- `https://seibro.or.kr/robots.txt`는 확인 당시 **HTTP 200, 길이 0바이트**였다.
- 갱신 주기는 페이지 제공 시점 및 결제 데이터 반영 지연을 관측한 뒤 결정한다. **실시간/분봉 지표가 아니다.** 일정 간격으로 페이지를 재조회한다고 새 결제값이 생성되는 것은 아니다.

## 5. 수집 레코드 권장 스키마

```json
{
  "series_id": "SEIBRO_OVS_STOCK_TOP50_SETTLEMENT",
  "provider": "KSD_SEIBRO",
  "source_url": "https://seibro.or.kr/websquare/control.jsp?w2xPath=/IPORTAL/user/ovsSec/BIP_CNTS10013V.xml&menuNo=921",
  "status": "planned_scrape_permission_pending",
  "security_type": "overseas_stock",
  "country_code": "US",
  "rank_basis": "net_buy_settlement",
  "period_code": "1",
  "period_start": null,
  "period_end": null,
  "as_of_date_kst": null,
  "isin": null,
  "security_name": null,
  "rank": null,
  "buy_settlement_usd": null,
  "sell_settlement_usd": null,
  "gross_settlement_usd": null,
  "net_buy_settlement_usd": null,
  "currency": "USD",
  "retrieved_at_utc": null,
  "source_data_delay": "not_verified"
}
```

- 위 JSON의 `null`은 **실제 결제값이나 데이터가 아니라 데이터 구조 예시**다.
- `series_id`는 Auto-Axe 자체 내부 정의이며 SEIBro 공식 API 명칭이 아니다.
- `country_code + period_start + period_end + rank_basis + isin` 등을 포함한 **복합키**와 최초 관측 시각을 사용한다. 조회기간이 겹치면 합계를 합산하지 않는다.
- 조회 결과의 TOP50 매수/매도액 합계는 `top50_coverage=true`를 명시한다. **전체 시장 순매수 총액으로 표현하지 않는다.**

## 6. Auto-Axe 통합 상태

| 항목 | 상태 |
|---|---|
| 지표 수집 카탈로그 등재 | 완료 |
| 원본 페이지·조회 옵션·테이블 XML 필드 검증 | 완료 |
| 공식 자동 수집 허용 여부 | **확인 필요** |
| 실제 WebSquare 결과 데이터·HTML 셀렉터 검증 | **미완료** |
| Python 스크래퍼 작성·운영 | Scrapling Selector + 정상 Chromium 15-scope 일괄 및 일일 영속 스케줄 구현, 오프라인 Chromium/DB 검증; 실결과 및 운영 미검증 |
| 임시 수집 | SEIBro 화면에서 수동 기록 |

관련 문서: [지표별 출처](./Indicator_Data_Sources.md) · [무료 수집 카탈로그](./Free_Data_Collection.md) · [수동 기록 레지스트리](./Manual_Collection.md).

## 7. 이전 구현 점검 — Session 23 (역사적 기록)

- `seibro_browser.py`는 정상 Chromium/Playwright로 결제금액, 국가·기간·정렬 UI를 선택하고 화면 날짜·USD·표시된 50개 행을 검증한다. 숨은 API 호출 없음. 1/2는 buy_only/sell_only, 3/4는 표시값과 산술 검증 후 누락된 net/gross를 파생값으로 기록한다.
- `seibro_review_cli capture-browser` 기본 US / 1주 / 순매수(4); 86400초 source-wide 예약으로 모든 국가·기간·정렬을 각각 매일 자동 수집하지 않는다. daemon 없음. 동일 초기 결과와 일치하거나 50행 미만이면 실패할 수 있다.
- `ops.seibro_captures`, `ops.seibro_reviews`, `ops.seibro_promotions`에서 독립 검수 후 `indicators.seibro_top50_snapshots` 및 `indicators.seibro_top50_rows`에 append-only 저장. `/api/v1/dashboard/authorized/seibro`는 권한/시점별 하나의 전체 snapshot만 조회한다. DB 및 API는 automated_trading_allowed=false를 강제한다. 이번 사용자 요청은 Toss에 한정되므로 SEIBro 거래 제한은 변경하지 않는다.
- Session 13 초기 DOM/XML 확인 및 로컬 Chromium fixture/PG17 테스트 기록, Session 18 관련 31 passed 기록만 존재한다. 실사이트 TOP50 조회 결과, 실제 운영 자동 수집 권한 및 격리 egress는 미검증. 이번에는 외부 사이트 요청 없이 코드/명세를 확인했다.

## 8. Session 24 사용자 확정 개선 계약

미국(US), 조회 기간 1주/1개월/3개월/6개월/1년, 매수(1)/매도(2)/순매수(4)의 15개 조합을 하루 한 번 영속 예약 및 자동 수집한다. Scrapling 기반 정상 브라우저 표시값 추출, 안전한 요청 경계, 자동 구조/수치/순위/기간 검증, 권한 버전 및 중복 방지를 유지한다. 조회 대상의 순위 집합을 섞지 않으며 관측하지 않은 금액은 null, 파생값은 provenance로 구분한다. 공급자 승인과 독립적으로 사용자 제품 기능상 모든 검증된 SEIBro 수급 필드의 자동매매 판단 활용을 허용한다. 실제 운영 사용은 승인된 fetch/storage/trading grant 및 adapter 검증 근거, 최신 허용된 데이터와 Workflow 실행 계약을 충족해야 한다. 과거 레코드의 권한 및 출처는 소급 변경하지 않는다. 미검증 수집·결측·권한 없음은 거래 판단 UNKNOWN이며 실제 주문 승인과 별개이다.

- 브라우저는 Playwright의 일반 Chromium sandbox를 유지하고 화면에 표시된 셀만 detached HTML로 투영하여 Scrapling 0.5.1 Selector로 파싱한다. 원본 페이지 HTML, 숨은 셀, 비공개 요청 응답/JS 상태는 저장·추출하지 않는다. 동일한 결과는 조회 후 기존 행 전체 교체와 명시적인 aria-busy 완료 증거가 있을 때만 수용한다. 실사이트 해당 동작은 미확인이다.
- 0024 migration: `ops.seibro_adapter_grants`, `ops.seibro_daily_batches`, `ops.seibro_validated_promotions`. 현재 source version과 독립 adapter 승인 이후 15개 검증 결과를 하나의 트랜잭션으로 승격하고 `quality=adapter_validated`로 보존한다. 별도 수동 검수 레코드를 조작하지 않는다. 기존 단발 수동 경로는 호환 유지하며 새 독립 검수 결과도 현재 trading grant에 따라 이용 가능하다.
- `capture-daily` 단발, `run-daily` 지속 실행. 300초 DB 예약 확인, 86400초 source-wide 예약, 480초 batch launcher 제한, 브라우저 최대 400 요청/48 MiB. 일회 조회 실패 또는 일부 scope 누락 시 전체 배치 미승격, 당일 즉시 재시도 없음. 원본 결제 기준일/최초 수신·사용 가능 시각은 그대로 보존하고 동일 내용 재검증 시 `last_validated_at`만 별도 receipt에서 조회한다.
- 현재 API의 거래 허용 bool은 권한 및 검증 상태 표시이며 실제 주문 가능 여부가 아니다. 후속 Workflow는 해당 조건에 필요한 결제 기준일/수집 receipt freshness, 권한 버전, 누락 여부를 함께 검사한다. 기간 중첩 합산과 TOP50 밖 종목의 0 보간은 금지한다.
- 공급자 공식 2020-07-22 회원약관 제8/10조의 영리/제3자 이용 제한, 제14조의 투자 손실 및 적시성/정확성 면책을 재확인했다. 제14조를 자동매매 자체의 명시적 금지로 오해하지 않으나, 비회원 자동 수집 및 사용 허가를 확정하는 근거도 아니다. 공개 자료를 검토했을 뿐 실제 TOP50 데이터 요청/운영 grant는 수행하지 않았다.

## 9. Session 25 Scrapling 수집 리팩터링

Scrapling 0.4.15의 DynamicSession이 일반 Chromium을 시작하고 종료한다. 별도 직접 Playwright launch/goto 코드는 제거했다. 세션의 context에 최초 fetch 전에 기존 HTTP/WS fence를 설치하고, page_action에서 동일한 15개 scope를 순차 조회한다. 기존 visible-cell projection/Selector 검증, 브라우저 sandbox, TLS, 다운로드 차단, source-wide 일일 예약, deadline, atomic promotion, 거래 권한·신선도 계약은 유지한다. Scrapling이 page_setup/page_action 예외를 삼키는 특성이 있어 별도의 오류 및 결과 개수 검증을 추가했다. 운영 활성화 전 신규 수집 구현의 재검증 필요.

## 10. Session 26 실제 공급자 공개 UI 검수

- 개발 검수(사용자 명시 요청)로 로컬 정상 Scrapling 세션에서 실제 공개 화면의 미국/결제금액/기간/정렬/조회 버튼을 사용했다. 미공개 API를 직접 호출하거나 차단을 우회하지 않았다. 운영 권한 발급·운영 DB 적재·자동매매 실행은 하지 않았다.
- 실측: 순매수 화면의 실제 가시 열은 매수·매도·순매수(합계 열은 DOM에 있으나 가시 영역에서 제외). 2026-11-21~27의 실제 50행에서 원본 순매수−(매수−매도)가 −1 USD 6행, 0 USD 41행, +1 USD 3행이었다. 정수 표시 반올림과 일치하나 공급자의 내부 계산·반올림 방식은 미확인이다.
- 기존 정확 일치만 허용한 검증은 실제 표시값을 거부했다. 순매수 기준 browser_capture의 정수 USD에서만 ±1을 허용한다. 원본 순매수를 수정하지 않으며 숨은 합계는 읽지 않는다. 합계는 표시 매수+매도에서 파생한다. 수집기·backend 검증·0025 DB constraint가 일치하며, DB의 net_display_rounding_usd에 원본−계산 차이 및 provenance를 보존한다. 기타 기준과 수동 입력의 산술 검증 및 기존 DB 행의 의미는 그대로 유지한다.
- 실제 3개월 query POST 약 13초, 6개월 매수·매도 약 29초, 6개월 순매수 30초 초과를 관측했다. 정상 POST XHR/fetch 최대 90초 및 UI 결과 확인 105초, 최초 제어 표시 대기 30초, fence 오류 시 즉시 중단을 적용한다. 전체 예약 deadline, 400 요청 및 응답 byte budget, 무재시도·무redirect·권한/승격 계약 유지. 1년 응답 시간은 미측정.
- 실사이트 결과: 여러 개발 세션에서 1주/1개월/3개월 매수·매도·순매수 및 6개월 매수·매도 각각 50행, 11/15 scope 총 550행을 backend normalize_capture까지 검증했다. 6개월 순매수 timeout; 최종 검수는 페이지 초기 이미지 요청 socket hang up으로 중단, 1년 3종 미검증. 단일 실제 15-scope 일괄 성공·운영 권한/egress는 미확인. [Session26](../../.ai-context/phases/phase-02/2026-11-28-26.md).

## 11. 2026-12-04 SEIBro Scrapling 단계 통합

- `Fetcher.get()` 정적 GET → `DynamicFetcher.fetch()` 정상 WebSquare UI → 별도 승인 시 `StealthyFetcher.fetch()` 조건부 fallback을 적용했다. GET 성공은 로더 접근 성공일 뿐, 실제 TOP50를 생성하지 못한다. 따라서 정적 페이지 성공 이후에도 브라우저의 화면 제어가 필수다.
- Dynamic/Stealthy 양쪽 모두 기존의 **한 브라우저 페이지에서 15개 scope**, 실제 클릭·라디오/기간 값 재확인, 표시된 50개행/통화/반올림·freshness 증거, HTTP/WS 요청 펜스, 최대 400회/48 MiB 및 전체 일괄 마감시간을 유지한다. 하나라도 실패하면 전체 배치가 DB로 전달되지 않는다.
- HTTP 거부(401/403/418/429/기타 비200), 리다이렉트, 응답 스키마/페이지 값 불일치, 날짜/행 데이터 검증 실패, 리소스 제한/접근 펜스 실패에는 fallback하지 않는다. 전송 예외에 한해 브라우저 재시도가 가능하며, 마지막 Stealthy 단계는 `AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED=1`을 별도로 확인한다. Cloudflare challenge solving은 끈다.
- 실사이트의 고정 WebSquare URL을 `Fetcher.get()`으로 **단발 실측**하여 HTTP **200**, `text/html`, **1,048 bytes**, 약 **0.41초**를 확인했다. 완전한 실제 15개 범위 수집은 이번 버전에서 재검증되지 않았다. 운영용 외부 차단 네트워크 `AUTOAXE_SEIBRO_RESTRICTED_EGRESS_NETWORK`가 개발 PC에 없어 운영 container egress 증명과 실제 DB 저장 권한 활성화는 수행하지 않았다.
- 각 브라우저 이미지의 Patchright/Playwright Chromium이 서로 다른 바이너리를 요구한다는 점을 확인하고 `apps/scraper/Dockerfile`에 Patchright Chromium 설치를 추가했다. 전용 `seibro-browser` Docker 이미지 빌드 성공(약 3.92 GB). **무네트워크·read-only·seccomp·non-root** 환경에서 `DynamicFetcher` 15-scope × 50행 = **750행 모의 UI 검증 성공**, `StealthyFetcher` 순매수 기준 50행 모의 UI 검증 성공. 후자의 최초 실행은 `pids_limit=128`에서 Chromium 시작 타임아웃/스레드 생성 실패가 발생했으나, `pids_limit=256`으로 변경한 뒤 sandbox·seccomp을 유지하면서 성공했다. 이 결과는 실사이트 TOP50 자료가 아니다.
- 기존 소스/어댑터 grant, 24시간 영속 예약, 폐기형 DB 테스트, 원자적 15 scope 승격, 거래 가능 여부/UNKNOWN 규칙은 변경하지 않았다.

## 12. 2026-12-04 실제 15-scope 완전 검증 및 시간 제한 보정

- **실사이트 15/15 조회 전부 성공, 미국 결제금액 TOP50 750행, 361.7초**. 1년 3개는 각 63.6~66.2초, 6개월 3개는 29.7~30.3초였다. 모두 표시 일자가 2026-12-03에 종료하는 정상 화면 자료를 사용했고, 원본은 파일/운영 DB에 저장하지 않았다.
- 1차 시도에서는 1년 매수결제 POST가 기존 90초 상한에 도달해 12/15 성공 후 전체 실패 처리했다. 추가 단독 진단에서 일시적 GET script 전송 실패도 확인했으므로 공급자 장애를 데이터 스키마 실패·HTTP 거부와 혼동하지 않는다. 리다이렉트/HTTP 접근 제한 우회 또는 자동 재시도를 추가하지 않았다.
- 장기 POST 상한을 180초, 전체 배치 상한을 900초(컨테이너에서 허용되는 여유 상한 930초)로 보정했다. 최종 완전 실측 성공은 `Fetcher.get() → DynamicFetcher.fetch()`이며 Stealthy는 사용하지 않았다.
- 15개 실결과를 별도 백엔드의 `normalize_daily()`로 **메모리 전달하여 15개 범위·750행 검증 통과**. 운영용 배치 조회 순서를 이번 실측과 같은 1년→6개월→3개월→1개월→1주로 전환해 느린 쿼리 실패를 빠르게 감지하지만, 백엔드 반환/원자적 승격은 기존 정순 계약을 유지한다.
- 개발 PC의 일회성 실사이트 시험이며 `AUTOAXE_SEIBRO_RESTRICTED_EGRESS_NETWORK` 및 출처별 운영 권한을 승인한 것은 아니다. 24시간 운영 예약이나 운영 DB 적재는 실행하지 않았다. 상세 기록: [실사이트 15-scope 보고서](./SEIBRO_LIVE_15_SCOPE_20261204.md).
