# Scrapling fallback 순서 및 실제 적용 범위 — 2026-12-04

## 2026-12-04 사용자 변경 요청

일반 수집기: **`Fetcher.get() → DynamicFetcher.fetch() → StealthyFetcher.fetch()`**.

CNN Fear & Greed: **`DynamicFetcher.fetch() → StealthyFetcher.fetch()`** (`Fetcher.get()` 및 `AsyncFetcher.get()` 생략).

네트워크/전송 예외에서만 다음 단계로 넘어간다. HTTP 401/403/418/429/5xx, 리다이렉트, 잘못된 MIME/인코딩, 초과 크기, 데이터 검증 실패, 권한 미확인은 후속 Fetcher로 자동 전환하지 않는다. 접근 제한 우회 용도로 브라우저를 사용하지 않는다. 브라우저 단계는 Chromium sandbox, seccomp, 자원 제한 및 별도 승인된 egress가 필수다.

## 소스별 실제 코드 연결 현황

| 수집기 | 현재 구현·연결 | 남은 조건 |
|---|---|---|
| CNN Fear & Greed | **DynamicFetcher → 조건부 StealthyFetcher**로 실제 worker 경로 연결. Async/일반 Fetcher 생략 | source permission 및 CNN/browser egress 승인 필요. HTTP 418은 차단. |
| DRAMeXchange | 승인된 egress 설정에서 **Fetcher.get → DynamicFetcher → StealthyFetcher** 공통 고정 HTML 경로 연결. 승인 플래그가 없으면 기존 **IP-pinned FetcherSession** 유지 | `AUTOAXE_DRAM_EGRESS_VERIFIED=1` + `AUTOAXE_DRAM_BROWSER_EGRESS_VERIFIED=1`로 브라우저까지 허용. DOM contract 유지. |
| Toss US 2Y | **Fetcher.get 정적 검사 → DynamicFetcher.fetch 가시 화면 검사 → 조건부 StealthyFetcher.fetch**로 실제 worker 경로 연결. 동적 렌더링이 필요한 정상 HTML도 두 번째 단계 실행 | `AUTOAXE_TOSS_EGRESS_VERIFIED=1` (worker), 마지막 단계는 별도 `AUTOAXE_TOSS_STEALTH_EGRESS_VERIFIED=1`. 정상 UI와 request fence 유지. |
| PizzINT DOUGHCON | **Fetcher.get → DynamicFetcher → StealthyFetcher** 순서가 전용 backend 수집기와 고정 JSON 파서에 연결됨. 기존 IP 고정 HTTPS는 플래그가 없는 경우 그대로 유지 | `AUTOAXE_PIZZINT_IMAGE_TARGET=pizzint-collector-browser`로 격리된 locked Scrapling 0.4.15/Chromium 이미지 선택, `AUTOAXE_PIZZINT_SCRAPLING_EGRESS_VERIFIED=1`로 Fetcher 활성화, `AUTOAXE_PIZZINT_BROWSER_EGRESS_VERIFIED=1`로 browser fallback 활성화. 세 값 기본은 경량·비활성. |
| CME FedWatch | 전용 iframe/폼/세션/Native CDP browser 수집 유지, **공통 fallback 미적용** | 일반 GET이 확률 데이터가 아님. 프레임/폼 계약 및 CDP 보안 필터 보존 필요. |
| CME FedWatch archive | 검수된 history CSV·daily JSON만 승인된 egress 설정에서 **Fetcher.get → DynamicFetcher → StealthyFetcher** 공통 경로 사용. 승인 플래그가 없으면 기존 IP-pinned HTTPS 유지 | `AUTOAXE_FEDWATCH_ARCHIVE_SCRAPLING_EGRESS_VERIFIED=1` 및 `AUTOAXE_FEDWATCH_ARCHIVE_BROWSER_EGRESS_VERIFIED=1` 필요. URL/크기/MIME·404 처리 유지. |
| SEIBro | **Fetcher.get() 페이지 로더 확인 → DynamicFetcher.fetch() 가시 UI 15-scope → 조건부 StealthyFetcher.fetch()** 연결. 각 브라우저 단계는 **한 페이지에서 15개 범위를 일괄 검증**하고 전체 결과만 반환한다. GET이 HTML을 반환해도 데이터는 브라우저에서만 취득 | **2026-12-04 실사이트 정상 UI 단일 배치 15/15개, 750행 및 별도 backend normalize_daily 검증 성공**. 1년 우선, 900초 상한. HTTP 오류·펜스/스키마 실패에는 fallback 금지. 운영 격리 네트워크, `AUTOAXE_SEIBRO_BROWSER_EGRESS_VERIFIED=1` 및 출처 권한 검증 별도 필요. Stealthy는 `AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED=1`에만 허용. [실측 보고서](./SEIBRO_LIVE_15_SCOPE_20261204.md). |
| Yahoo/yfinance, Binance, MEXC, Coinbase | 제공자별 API 또는 WebSocket, **공통 fallback 미적용** | WebSocket에 HTTP Fetcher는 부적합. API별 인증·속도 제한·쿼리 무결성 유지 필요. |
| 국채·Fed/ECB/기타 공식 API·CSV·ICS | 지정 형식의 공식 API/파일 수집 유지, **공통 fallback 미적용** | 전송 방식 변경이 원본성·다운로드/배포권·자료 형식 검증을 저해할 수 있음. |

**주의:** 일반 3단계 공통 기능이 구현되었다는 것과 모든 지수 수집기에 실제 연결됐다는 것은 다르다. 고정 GET 대상 CNN·PizzINT·DRAM·FedWatch archive, 정상 UI 대상 Toss·SEIBro에 연결했다. SEIBro의 Fetcher 단계는 정적 로더 검사이고 **실제 지수 수집 단계가 아니다**. 다른 프로토콜의 기존 보안 설계와 수집 결과를 임의 교체하지 않았다.

## 변경 테스트

- `apps/scraper/tests/test_scrapling_chain.py`: 일반 3단계/CNN 2단계 순서, 이전 단계 성공 시 중단, HTTP 418 중단, 대상 URL 및 request fence, 스키마·MIME·크기 제한, 권한 재확인.
- `apps/scraper/tests/test_dram_fetcher.py`: 승인된 shared chain으로의 분기와 검증되지 않은 기존 IP 고정 실행 경로 보존.
- `apps/scraper/tests/test_toss_browser.py`: 3단계 실행/정상 HTML 렌더/인증 오류 차단/Stealthy egress 정책 검증.
- `apps/scraper/tests/test_seibro_browser.py`: GET/브라우저 순서, HTTP·UI 차단, 한 페이지 15개 scope 일괄 및 기존 화면 가시셀 검증, 수집 권한 및 브라우저 egress 분기. `apps/backend/tests/test_seibro_browser_runner.py` 및 `test_seibro_review.py`: 수집 후보 예약/검증/권한 및 격리 DB 원자적 승격.
- `apps/scraper/tests/test_fedwatch_archive.py`: 정해진 파일에 한해서 승인된 조건부 3단계 경로 호출.
- `apps/scraper/tests/test_transport.py`: CNN DynamicFetcher/browser 외부 egress 승인 양쪽 모두 필요.
- `apps/scraper/tests/test_transport.py` 및 `apps/backend/tests/test_pizzint_scrapling_dispatch.py`: PizzINT 전용 API 파서까지 단계 연결, HTTP 418 무우회, 단계별 egress 검증, backend 전용 worker의 실패 분류/전달.
- `apps/backend/src/autoaxe/application/pizzint_poll.py`: PizzINT HTTP 418 차단 회로 유지. 저장·거래 권한 변경 없음.
- `infra/compose/phase2-operational.yaml`: CNN/DRAM/Toss/FedWatch archive 브라우저 컨테이너 보안 설정과 옵트인 환경 변수를 분리. **운영 source permission 기본값은 변경하지 않음.**
- `apps/backend/tests/test_cnn_live_disposable.py`: 이전에 성공한 격리 PostgreSQL 실데이터 검증. 이번 fallback 변경의 별도 실사이트 E2E라고 해석하지 않는다.
