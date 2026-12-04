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
| PizzINT DOUGHCON | 공통 고정 JSON 경로에 **Fetcher → Dynamic → Stealthy** 단계 구현됨. **하지만 별도 backend/pizzint 경량 컨테이너에는 연결되지 않음** | 별도 이미지에 Scrapling fetchers/Chromium/egress 계약을 추가하고 운영 테스트가 필요. |
| CME FedWatch | 전용 iframe/폼/세션/Native CDP browser 수집 유지, **공통 fallback 미적용** | 일반 GET이 확률 데이터가 아님. 프레임/폼 계약 및 CDP 보안 필터 보존 필요. |
| CME FedWatch archive | 검수된 history CSV·daily JSON만 승인된 egress 설정에서 **Fetcher.get → DynamicFetcher → StealthyFetcher** 공통 경로 사용. 승인 플래그가 없으면 기존 IP-pinned HTTPS 유지 | `AUTOAXE_FEDWATCH_ARCHIVE_SCRAPLING_EGRESS_VERIFIED=1` 및 `AUTOAXE_FEDWATCH_ARCHIVE_BROWSER_EGRESS_VERIFIED=1` 필요. URL/크기/MIME·404 처리 유지. |
| SEIBro | WebSquare 폼·일괄 15-scope 전용 DynamicSession 수집 유지, **공통 fallback 미적용** | 일반 GET만으로 데이터 불가, 페이지 내 폼 조작·원자적 완결성 필요. |
| Yahoo/yfinance, Binance, MEXC, Coinbase | 제공자별 API 또는 WebSocket, **공통 fallback 미적용** | WebSocket에 HTTP Fetcher는 부적합. API별 인증·속도 제한·쿼리 무결성 유지 필요. |
| 국채·Fed/ECB/기타 공식 API·CSV·ICS | 지정 형식의 공식 API/파일 수집 유지, **공통 fallback 미적용** | 전송 방식 변경이 원본성·다운로드/배포권·자료 형식 검증을 저해할 수 있음. |

**주의:** 일반 3단계 공통 기능이 구현되었다는 것과 모든 지수 수집기에 실제 연결됐다는 것은 다르다. 고정 GET 대상 CNN·DRAM·FedWatch archive 및 정상 화면 브라우저 검사 대상 Toss에 우선 연결했다. 다른 프로토콜의 기존 보안 설계와 수집 결과를 임의 교체하지 않았다.

## 변경 테스트

- `apps/scraper/tests/test_scrapling_chain.py`: 일반 3단계/CNN 2단계 순서, 이전 단계 성공 시 중단, HTTP 418 중단, 대상 URL 및 request fence, 스키마·MIME·크기 제한, 권한 재확인.
- `apps/scraper/tests/test_dram_fetcher.py`: 승인된 shared chain으로의 분기와 검증되지 않은 기존 IP 고정 실행 경로 보존.
- `apps/scraper/tests/test_toss_browser.py`: 3단계 실행/정상 HTML 렌더/인증 오류 차단/Stealthy egress 정책 검증.
- `apps/scraper/tests/test_fedwatch_archive.py`: 정해진 파일에 한해서 승인된 조건부 3단계 경로 호출.
- `apps/scraper/tests/test_transport.py`: CNN DynamicFetcher/browser 외부 egress 승인 양쪽 모두 필요.
- `infra/compose/phase2-operational.yaml`: CNN/DRAM/Toss/FedWatch archive 브라우저 컨테이너 보안 설정과 옵트인 환경 변수를 분리. **운영 source permission 기본값은 변경하지 않음.**
- `apps/backend/tests/test_cnn_live_disposable.py`: 이전에 성공한 격리 PostgreSQL 실데이터 검증. 이번 fallback 변경의 별도 실사이트 E2E라고 해석하지 않는다.
