# CNN Fear & Greed JSON 실환경 점검 — 2026-12-04

## 대상·범위

- 지정 URL: `GET https://production.dataviz.cnn.io/index/fearandgreed/graphdata`
- 구현: `apps/scraper/src/autoaxe_scraper/policy.py`, `transport.py`의 `fetch_cnn_fear_greed`/`parse_cnn_json`
- 최초 점검은 개발 PC에서 지정 호스트의 DNS 공인 주소, 단일 IP 고정, TLS 호스트 인증서, 리다이렉트 금지 및 응답 크기 제한을 검사하는 HTTP GET이었다. **HTTP 418**로 `ProviderHTTPError`를 발생시켰다.
- 이후 Scrapling 0.4.15의 일반 `Fetcher.get()` 단발 요청도 동일 URL에서 **HTTP 418**을 반환했다. 두 경우 모두 정상 JSON을 확보하지 못했다.
- **추가 실측 (2026-12-04 12:58 KST):** Scrapling 0.4.15의 `DynamicFetcher.fetch()`로 같은 JSON URL에 **HTTP 200**, `Content-Type: application/json`, 리다이렉트 없는 응답을 수신했다. HEADLESS Chromium을 단일 실행하며 `retries=1`, `timeout=15000` ms, `google_search=False`를 사용했다. 프록시, Google 검색 Referer, Cloudflare 챌린지 해결, HTML 페이지 대체 수집은 사용하지 않았다.
- 정상 JSON을 수신했으므로 `StealthyFetcher`는 실행하지 않았다. 브라우저 방식의 한 번의 성공은 일반 HTTP transport가 항상 정상 동작한다는 증거나 운영 자동 수집 승인이 아니다.
- **추가 실측 (2026-12-04 14:55 KST):** 같은 JSON URL로 `DynamicFetcher` 단일 요청을 다시 실행하여 HTTP 200, `application/json`, 178,024 bytes, SHA-256 `2a927bdfe66a78b1563c6ba3a056e387a30abc0534027b11e845050a5880febf`를 확인했다. 별도 DB 기술 E2E에서는 한 차례 추가 수신했다. HTTP 일반 Fetcher의 기존 418 차단 사실은 유지한다.

## 원본 형식과 파서 적합성

- **DynamicFetcher로 수신한 실제 응답:** 177,957 bytes, SHA-256 `58a756fc25b2ba93b2f912dcf1a621b23698d97bed293bcc3bf880e45ed6196a`; 최종 URL은 지정 URL과 일치했다.
- 루트 객체의 11개 키: `fear_and_greed`, `fear_and_greed_historical`, `junk_bond_demand`, `market_momentum_sp125`, `market_momentum_sp500`, `market_volatility_vix`, `market_volatility_vix_50`, `put_call_options`, `safe_haven_demand`, `stock_price_breadth`, `stock_price_strength`.
- 기존 `parse_cnn_json(body)`를 **수신 바이트 그대로 호출하여 정상 파싱**했다. 종합 지수 `47.1714285714286`, 등급 `Neutral`, 원본 시각 `2026-12-03T23:59:47+00:00` (한국시간 2026-12-04 08:59:47), 정규화 `details`의 `comparisons` 및 `blocks` 확인. 이는 합성 fixture가 아닌 당일 실측 응답이다.
- 파서가 요구하는 구조: `fear_and_greed`의 `score`, `rating`, timezone-aware `timestamp`, `previous_close`, `previous_1_week`, `previous_1_month`, `previous_1_year`; 그리고 `fear_and_greed_historical` 및 9개 하위 그래프 블록의 밀리초 시간값과 `data[{x,y,rating}]`. 각각 1~400개 포인트, 점수·시각·값·rating의 엄격한 검사 및 비정상 JSON 거부.
- 제3자가 2026-05-10에 게시한 구조 설명([분석 문서](https://github.com/qte77/analyze-stock-kpi/blob/main/docs/cnn-fg-api.md))과 대체로 부합한다. 위 **2026-12-04의 실제 파서 결과**가 현재 구조 검증 근거이며 제3자 기록은 참고용이다.
- **14:55 실원본 상세:** `score=47.1142857142857`, `rating=Neutral`, `timestamp=2026-12-04T01:00:00+00:00`(10:00 KST). 원본 최상위 키 11개와 종합 필드 7개, 하위 그래프 10개가 확인됐다. 하위 그래프에 `data[{x,y,rating}]` 총 2,515점, 정규화 payload 163,222 bytes. 각 그래프에는 `timestamp`, `data`, `score`, `rating` 필드가 존재했다. 점수형 오류를 주입하면 기존 파서가 `SourceBlocked`로 거부한다.

## 장애 처리·로컬 DB 검증

- HTTP 418은 HTTP 오류로 기록되며 합성된 정상 가격으로 치환하거나 HTML fallback으로 전환하지 않는다.
- `418`은 자동 접근 제한 신호일 수 있으므로 `ops.poll_circuits`에 `blocked=true`, `retry_at=NULL`, `reason='http_418'`을 남긴다. 스케줄러는 이후 수집을 자동 예약하지 않으며 수집 상태는 `blocked`로 유지한다.
- 실제 mTLS broker / Scraper worker / 임시 PostgreSQL / 검수·승격 통합 테스트와 별도 Compose·Chromium E2E에서 동일한 **HTTP 418 실패 시나리오를 합성**해 확인한다. 실제 요청은 DB lease 안에서 재실행하지 않는다.
- **2026-12-04 추가 격리 실데이터 E2E 성공:** `apps/backend/tests/test_cnn_live_disposable.py`에 명시적 opt-in 테스트를 만들고 실제 `DynamicFetcher` 원문을 파일 저장 없이 프로세스 간 메모리로 전달했다. 새 PostgreSQL 17 Testcontainers 인스턴스(운영 DB가 아님)에서 임시 테스트 전용 승인 버전/adapter grant를 만들고, 실제 worker → mTLS broker → quarantine → 별도 시험 검수 → promotion을 수행했다. 저장 결과: `market.observations` 1건, `indicators.cnn_graph_points` 2,524건. 승인된 테스트 세션으로 CNN BFF HTTP 200/실점수·등급 일치, 비로그인 HTTP 401 확인. 실제 응답에서는 두 보조 블록에도 점수 필드가 존재하여 그래프 키가 합성 fixture의 17종보다 많은 **19종**이다.
- **실데이터 기반 장애 후 검증:** 같은 임시 DB에서 다음 작업에 `HTTP 418` 실패를 주입하자 `ops.poll_circuits`의 `blocked=true`, `retry_at=NULL`, `reason=http_418`이 유지됐고 자동 재예약이 중단됐다. 저장된 관측 1건과 그래프 2,524건, 인증된 API의 마지막 검수값을 그대로 보존했다. 테스트 컨테이너는 완료 후 폐기됐다. 여기서 418은 작업 경로로 *주입한* 실패이며 추가 실사이트 요청의 응답을 의미하지 않는다.
- **운영 DB에 실제 CNN 신규 저장: 0건.** 이 테스트에서 `approved`로 설정한 것은 자동 폐기되는 임시 DB뿐이며, CNN의 자동 수집·저장·배포 이용 권한을 의미하지 않는다. 화면에 별도로 보일 수 있는 점수 32(`Fear`)는 기존 합성 fixture다.

## Scrapling 순차 fallback 구현 범위

- **최신 요청(2026-12-04): CNN 기본 순서를 `DynamicFetcher.fetch() → StealthyFetcher.fetch()`로 변경했다.** `Fetcher.get()`과 `AsyncFetcher.get()`은 CNN 운영 수집 경로에서 실행하지 않는다. `apps/scraper/src/autoaxe_scraper/scrapling_chain.py`에 일반 고정 GET용 `Fetcher.get() → DynamicFetcher.fetch() → StealthyFetcher.fetch()`도 구현했다. DRAM은 별도 검증된 egress일 때 새 HTTP 단계 실행기로 전환되고, Toss는 원래의 정적 probe 다음에 `DynamicFetcher`/조건부 `StealthyFetcher`를 사용한다.
- **실제 수정된 코드 재검증 (2026-12-04 15:39 KST):** `scrapling_chain._dynamic_get()`를 동일 CNN JSON URL에 직접 호출하여 HTTP 200, **178,024 bytes**, `parse_cnn_json` 통과, 지수 **47.1142857142857 (Neutral)**, `2026-12-04T01:00:00+00:00`, 그래프 10블록, 2.08초를 확인했다. StealthyFetcher 호출 없이 성공했다. 실원본은 파일·운영 DB에 저장하지 않았다. 운영 worker의 broker·권한 연계를 함께 재실행한 E2E는 아니다.
- HTTP `401/403/418/429`를 포함한 실제 HTTP 오류, 리다이렉트, MIME/인코딩 불일치, 과대 응답, 파서 스키마 오류 및 권한 취소는 **터미널 차단**이며 다른 Fetcher로 우회하지 않는다. CNN 기본 DynamicFetcher가 HTTP 418을 반환해도 StealthyFetcher로 전환하지 않는다. 이전 `Fetcher.get()` 및 `AsyncFetcher.get()` HTTP 418 실측은 역사적 진단 결과다.
- 운영 CNN 수집기는 `AUTOAXE_CNN_EGRESS_VERIFIED=1` **및** `AUTOAXE_CNN_BROWSER_EGRESS_VERIFIED=1`이 모두 있어야 DynamicFetcher부터 시작할 수 있다. StealthyFetcher는 DynamicFetcher의 전송 예외에서만 사용한다. 두 변수 모두 운영 Compose 기본값은 `0`. 기존 source permission은 여전히 별도로 확인한다.
- 외부 차단과 관계없이 HTTP 수집기/브라우저의 안전성을 유지하기 위해 URL 고정, DNS 공인 주소 검사, 리다이렉트 금지, HTTP body 크기 제한, 브라우저 내 미승인 요청 차단 및 외부 egress 검증을 요구한다. Scrapling 편의 API는 기존 PinnedHTTPS처럼 numeric-IP curl pin을 제공하지 않으므로 **외부 network egress 검사 없이는 운영 활성화 금지**다.
- 이 공통 단계 실행기는 임의 URL을 요청하지 않으며, 모든 프로토콜 수집기에 자동으로 연결된 것은 아니다. PizzINT의 별도 경량 컨테이너, FedWatch/SEIBro의 복잡한 브라우저 흐름, 공공 API/WebSocket 수집기는 별도 검토 없이 보안 절차를 교체하지 않았다. DRAM은 명시적 승인 플래그가 없을 때 기존 IP-pinned FetcherSession을 유지한다. 나머지 적용 상태는 [수집기별 검토표](./SCRAPLING_FALLBACK_SCOPE_20261204.md)를 따른다.

## 운영 활성화 판단

- CNN은 비문서화된 내부용 JSON 엔드포인트이며, CNN 공식 도움말은 별도 [CNN 서비스 이용약관](https://www.cnn.com/terms)을 가리킨다. [독립 약관 색인](https://edit.tosdr.org/documents/186)에는 CNN 서비스 자동 접근 제한 항목이 표시되지만, 이는 제3자 요약이며 정확한 JSON 호스트에 대한 예외나 계약 여부를 확정할 수는 없다.
- **판정: 수정된 DynamicFetcher 경로의 수동 실데이터 직접 수집·파싱 성공.** 이전 임시 DB 저장/승격·BFF E2E는 별도 검증으로 유지하며 **운영 자동 수집은 비활성**이다. 저장소의 `permission_status='unverified'`, `enabled=false`, `allow_fetch=false`, `allow_storage=false` 상태를 변경하지 않는다.
- 활성화 전제: 관련 이용 조건과 이 JSON 경로의 이용 권리(자동 조회·원문 저장·검수·보존·재배포)를 독립 확인하고, 실제 외부 egress를 별도 검증하며, 허가된 자동 수집 경로의 반복 동작과 자원비용·장기 안정성을 검증한다. 임시 DB에서 완료한 저장/서빙 기술 검증을 운영 권한으로 승계하지 않는다.

합성 로컬 테스트: [PHASE_02_LOCAL_E2E](../development/PHASE_02_LOCAL_E2E.md). 선택적 실데이터 검증: Docker/Testcontainers 및 각 Python venv가 설치된 개발 PC에서 명시적으로 `AUTOAXE_TEST_CNN_LIVE=1` 설정 후 `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_cnn_live_disposable.py -q -s` 실행. 원본 JSON을 디스크에 저장하지 않으며 원본 확인·격리 테스트 DB 생성·테스트 DB 폐기까지 수행한다. CI 기본 실행은 외부 수집 없이 skip한다.
