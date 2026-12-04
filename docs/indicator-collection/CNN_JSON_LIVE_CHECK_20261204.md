# CNN Fear & Greed JSON 실환경 점검 — 2026-12-04

## 대상·범위

- 지정 URL: `GET https://production.dataviz.cnn.io/index/fearandgreed/graphdata`
- 구현: `apps/scraper/src/autoaxe_scraper/policy.py`, `transport.py`의 `fetch_cnn_fear_greed`/`parse_cnn_json`
- 개발 PC에서 지정 호스트에 대해 DNS 공인 주소 확인, 단일 IP 고정, TLS 호스트 인증서 검증, 리다이렉트 없음, JSON MIME 및 본문 크기 제한을 사용하는 **실제 한 번의 GET**을 실행했다.
- **실측: HTTP 418**, `ProviderHTTPError`를 발생시키며 정상 JSON 본문은 반환되지 않았다. 다른 User-Agent, 우회 경로, 프록시, 대체 IP, 재시도로 접근 제한을 회피하지 않았다.

## 원본 형식과 파서 적합성

- **2026-12-04 최신 실응답의 JSON 구조: 확인 불가.** HTTP 200 JSON이 없어 최신 점수, 원본 시각, 본문 해시, 현재 스키마의 파서 성공을 보고할 수 없다.
- 파서가 요구하는 구조: `fear_and_greed`의 `score`, `rating`, timezone-aware `timestamp`, `previous_close`, `previous_1_week`, `previous_1_month`, `previous_1_year`; 그리고 `fear_and_greed_historical` 및 9개 하위 그래프 블록의 밀리초 시간값과 `data[{x,y,rating}]`. 각각 1~400개 포인트, 점수·시각·값·rating의 엄격한 검사 및 비정상 JSON 거부.
- 제3자가 2026-05-10에 관측하여 게시한 구조 설명([분석 문서](https://github.com/qte77/analyze-stock-kpi/blob/main/docs/cnn-fg-api.md))은 위 필드와 대체로 부합한다. **다른 시점의 제3자 관측**이므로 2026-12-04의 실제 구조나 실제 응답 검증을 대신하지 않는다.

## 장애 처리·로컬 DB 검증

- HTTP 418은 HTTP 오류로 기록되며 합성된 정상 가격으로 치환하거나 HTML fallback으로 전환하지 않는다.
- `418`은 자동 접근 제한 신호일 수 있으므로 `ops.poll_circuits`에 `blocked=true`, `retry_at=NULL`, `reason='http_418'`을 남긴다. 스케줄러는 이후 수집을 자동 예약하지 않으며 수집 상태는 `blocked`로 유지한다.
- 실제 mTLS broker / Scraper worker / 임시 PostgreSQL / 검수·승격 통합 테스트와 별도 Compose·Chromium E2E에서 동일한 **HTTP 418 실패 시나리오를 합성**해 확인한다. 실제 요청은 DB lease 안에서 재실행하지 않는다.
- **실제 CNN 데이터의 신규 저장: 0건.** 실요청에서 정상 JSON을 받지 못했으므로 실데이터를 검수·저장하거나 BFF/UI에 게시하지 않았다. 실패 시 신규 관측값이 생기지 않고 기존 검수 관측 및 그래프는 보존되며, UI는 최신 정보가 아닐 수 있다는 안내를 표시한다. 로컬에 표시된 점수 32(`Fear`)는 합성 fixture이며 CNN 실측치가 아니다.

## 운영 활성화 판단

- CNN은 비문서화된 내부용 JSON 엔드포인트이며, CNN 공식 도움말은 별도 [CNN 서비스 이용약관](https://www.cnn.com/terms)을 가리킨다. [독립 약관 색인](https://edit.tosdr.org/documents/186)에는 CNN 서비스 자동 접근 제한 항목이 표시되지만, 이는 제3자 요약이며 정확한 JSON 호스트에 대한 예외나 계약 여부를 확정할 수는 없다.
- **판정: 기술적으로 원본 수집 실패, 운영 자동 수집 비활성 유지.** 저장소의 `permission_status='unverified'`, `enabled=false`, `allow_fetch=false`, `allow_storage=false` 상태를 변경하지 않는다.
- 활성화 전제: 관련 이용 조건과 이 JSON 경로의 이용 권리를 독립 확인하고, 정당한 접근 환경에서 실제 HTTP 200 JSON을 수신해 파서 검증·차트 저장·보존/재배포 범위를 재검증해야 한다. 접근 차단 우회를 활성화 수단으로 삼지 않는다.

로컬 재현 절차: [PHASE_02_LOCAL_E2E](../development/PHASE_02_LOCAL_E2E.md). 테스트는 합성 자료만 사용하며 CNN 실데이터를 자동 저장하지 않는다.
