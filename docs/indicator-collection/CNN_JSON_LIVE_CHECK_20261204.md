# CNN Fear & Greed JSON 실환경 점검 — 2026-12-04

## 대상·범위

- 지정 URL: `GET https://production.dataviz.cnn.io/index/fearandgreed/graphdata`
- 구현: `apps/scraper/src/autoaxe_scraper/policy.py`, `transport.py`의 `fetch_cnn_fear_greed`/`parse_cnn_json`
- 최초 점검은 개발 PC에서 지정 호스트의 DNS 공인 주소, 단일 IP 고정, TLS 호스트 인증서, 리다이렉트 금지 및 응답 크기 제한을 검사하는 HTTP GET이었다. **HTTP 418**로 `ProviderHTTPError`를 발생시켰다.
- 이후 Scrapling 0.4.15의 일반 `Fetcher.get()` 단발 요청도 동일 URL에서 **HTTP 418**을 반환했다. 두 경우 모두 정상 JSON을 확보하지 못했다.
- **추가 실측 (2026-12-04 12:58 KST):** Scrapling 0.4.15의 `DynamicFetcher.fetch()`로 같은 JSON URL에 **HTTP 200**, `Content-Type: application/json`, 리다이렉트 없는 응답을 수신했다. HEADLESS Chromium을 단일 실행하며 `retries=1`, `timeout=15000` ms, `google_search=False`를 사용했다. 프록시, Google 검색 Referer, Cloudflare 챌린지 해결, HTML 페이지 대체 수집은 사용하지 않았다.
- 정상 JSON을 수신했으므로 `StealthyFetcher`는 실행하지 않았다. 브라우저 방식의 한 번의 성공은 일반 HTTP transport가 항상 정상 동작한다는 증거나 운영 자동 수집 승인이 아니다.

## 원본 형식과 파서 적합성

- **DynamicFetcher로 수신한 실제 응답:** 177,957 bytes, SHA-256 `58a756fc25b2ba93b2f912dcf1a621b23698d97bed293bcc3bf880e45ed6196a`; 최종 URL은 지정 URL과 일치했다.
- 루트 객체의 11개 키: `fear_and_greed`, `fear_and_greed_historical`, `junk_bond_demand`, `market_momentum_sp125`, `market_momentum_sp500`, `market_volatility_vix`, `market_volatility_vix_50`, `put_call_options`, `safe_haven_demand`, `stock_price_breadth`, `stock_price_strength`.
- 기존 `parse_cnn_json(body)`를 **수신 바이트 그대로 호출하여 정상 파싱**했다. 종합 지수 `47.1714285714286`, 등급 `Neutral`, 원본 시각 `2026-12-03T23:59:47+00:00` (한국시간 2026-12-04 08:59:47), 정규화 `details`의 `comparisons` 및 `blocks` 확인. 이는 합성 fixture가 아닌 당일 실측 응답이다.
- 파서가 요구하는 구조: `fear_and_greed`의 `score`, `rating`, timezone-aware `timestamp`, `previous_close`, `previous_1_week`, `previous_1_month`, `previous_1_year`; 그리고 `fear_and_greed_historical` 및 9개 하위 그래프 블록의 밀리초 시간값과 `data[{x,y,rating}]`. 각각 1~400개 포인트, 점수·시각·값·rating의 엄격한 검사 및 비정상 JSON 거부.
- 제3자가 2026-05-10에 게시한 구조 설명([분석 문서](https://github.com/qte77/analyze-stock-kpi/blob/main/docs/cnn-fg-api.md))과 대체로 부합한다. 위 **2026-12-04의 실제 파서 결과**가 현재 구조 검증 근거이며 제3자 기록은 참고용이다.

## 장애 처리·로컬 DB 검증

- HTTP 418은 HTTP 오류로 기록되며 합성된 정상 가격으로 치환하거나 HTML fallback으로 전환하지 않는다.
- `418`은 자동 접근 제한 신호일 수 있으므로 `ops.poll_circuits`에 `blocked=true`, `retry_at=NULL`, `reason='http_418'`을 남긴다. 스케줄러는 이후 수집을 자동 예약하지 않으며 수집 상태는 `blocked`로 유지한다.
- 실제 mTLS broker / Scraper worker / 임시 PostgreSQL / 검수·승격 통합 테스트와 별도 Compose·Chromium E2E에서 동일한 **HTTP 418 실패 시나리오를 합성**해 확인한다. 실제 요청은 DB lease 안에서 재실행하지 않는다.
- **실제 CNN 데이터의 신규 저장: 0건.** DynamicFetcher의 정상 응답은 메모리에서 파싱·검증한 뒤 폐기했고, 원문 JSON을 파일·DB에 기록하거나 broker·worker에 넘기지 않았다. 아직 실데이터 격리 DB quarantine, 독립 검수·승격 및 API/BFF/UI 조회는 미검증이다. 저장 권한이 `unverified`이므로 합성 fixture E2E와 혼동하지 않는다. 기존 HTTP 418 실패 테스트에서는 신규 관측값이 생기지 않고 기존 검수 관측 및 그래프가 보존된다. UI는 최신 정보가 아닐 수 있다는 안내를 표시한다. 로컬에 표시된 점수 32(`Fear`)는 합성 fixture이며 CNN 실측치가 아니다.

## 운영 활성화 판단

- CNN은 비문서화된 내부용 JSON 엔드포인트이며, CNN 공식 도움말은 별도 [CNN 서비스 이용약관](https://www.cnn.com/terms)을 가리킨다. [독립 약관 색인](https://edit.tosdr.org/documents/186)에는 CNN 서비스 자동 접근 제한 항목이 표시되지만, 이는 제3자 요약이며 정확한 JSON 호스트에 대한 예외나 계약 여부를 확정할 수는 없다.
- **판정: 브라우저 기반 수동 JSON 수집 및 실제 파서 검증 성공; 일반 HTTP transport는 418 실패; 운영 자동 수집 비활성 유지.** 저장소의 `permission_status='unverified'`, `enabled=false`, `allow_fetch=false`, `allow_storage=false` 상태를 변경하지 않는다.
- 활성화 전제: 관련 이용 조건과 이 JSON 경로의 이용 권리(자동 조회·원문 저장·검수·보존·재배포)를 독립 확인하고, 허가된 환경에서 실데이터 DB quarantine/검수·승격/API/UI 검증과 반복 실행의 안정성·자원비용을 추가 확인한다. 접근 차단 우회를 활성화 수단으로 삼지 않는다.

로컬 재현 절차: [PHASE_02_LOCAL_E2E](../development/PHASE_02_LOCAL_E2E.md). 테스트는 합성 자료만 사용하며 CNN 실데이터를 자동 저장하지 않는다.
