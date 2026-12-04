# Scrapling 순차 fallback 적용 범위 및 호환성 검토 — 2026-12-04

## 요청된 공통 순서

일반적인 3단계 요구 순서는 `Fetcher.get() → AsyncFetcher.get() → StealthyFetcher.fetch()`다. **CNN Fear & Greed는 예외로 `AsyncFetcher.get() → StealthyFetcher.fetch()`만 사용하며 `Fetcher.get()`은 건너뛴다.** 현재 공통 단계 구현이 실제로 연결된 대상은 CNN뿐이다.

네트워크/transport 예외에서만 다음 단계로 넘어간다. 반환된 HTTP 401/403/418/429/5xx 응답이나 리다이렉트, 잘못된 content-type, 권한·스키마 실패는 retry 대상이 아니다. 자동화 접근 차단에 대한 우회 조치로 `StealthyFetcher`를 사용하지 않는다. `StealthyFetcher`는 브라우저 실행을 요구하므로 별도 Chromium 이미지, seccomp, 리소스 제한, 허가된 egress 확인이 필수다.

## 현재 어댑터별 상태

| 수집기 | 기술 프로토콜 | 공통 3단계 적용 여부 | 이유 / 추후 검토 |
|---|---|---|---|
| CNN Fear & Greed | 고정 JSON GET | **AsyncFetcher → 조건부 StealthyFetcher**, 운영 비활성 | Fetcher.get 생략; HTTP 418에서 추가 단계로 전환하지 않음; 실측 성공 사례는 별도 `DynamicFetcher` 진단이며 AsyncFetcher의 실사이트 성공을 뜻하지 않음; 소스 사용권 미확인 |
| PizzINT DOUGHCON | 고정 공개 JSON GET | 미적용 | 독립 경량 backend 이미지의 DNS/IP-pinned HTTPS reader. Scrapling 및 브라우저 도입 시 Docker 이미지와 정책/용량 영향 재검토 |
| DRAMeXchange | 고정 HTML GET | 미적용 | `FetcherSession`의 `CurlOpt.RESOLVE` 및 TLS pin, 엄격한 DOM 계약; 일반 Fetcher 편의 API로 대체하면 네트워크 보안 보증 감소 |
| Toss 2Y | HTML + JS 렌더 | 미적용 | 이미 `Fetcher.get()` 정적 probe 후, 정상 렌더가 필요할 때만 제한된 `DynamicSession` 사용. 특수한 요청/DOM 가시성 검증 필요 |
| CME FedWatch | 다단계 iframe/폼 | 미적용 | 일반 GET 응답만으로 확률 확인 불가. 전용 browser request fence, 세션·폼·postback 계약 존재 |
| CME FedWatch archive | 특정 고정 파일 GET | 미적용 | 아카이브 manifest, 세부 파일명/형식 승인 및 제한된 외부 파일 fetch 필요 |
| SEIBro | WebSquare 화면·폼 | 미적용 | 인증·검수된 화면만 수집, 다중 폼 흐름, 독립 browser egress 필수 |
| Yahoo/yfinance, Binance, MEXC, Coinbase | REST 또는 WebSocket | 미적용 | WebSocket에는 HTTP Fetcher를 적용할 수 없음. API는 각 공급자별 계약·rate-limit·상태 처리 유지 |
| 국채·Fed/ECB/기타 공식 API·CSV·ICS | 공식 API/파일 | 미적용 | MIME/인증/다운로드/캐시 정책이 달라서 HTTP GET 단순 교체 전에 소스별 보안·정합성 테스트 필요 |

이 표는 전체 수집기에 이미 3단계가 적용되었다는 의미가 아니다. 정해진 '소스 하나씩' 검증 원칙에 따라 CNN을 우선 구현·검증했다. 다른 소스도 우선순위에 따라 각 독립 테스트를 통과한 뒤 적용한다.

## 재현 및 안전성 테스트

- `apps/scraper/tests/test_scrapling_chain.py`: CNN에서 Fetcher.get 생략, AsyncFetcher 우선 및 전송 오류 시 조건부 StealthyFetcher, 성공 시 조기 종료, 권한 갱신 전 차단, HTTP 418/429·MIME/리다이렉트·크기 초과 무우회.
- `apps/backend/tests/test_cnn_live_disposable.py`: 명시적 opt-in 실원본 `DynamicFetcher`, 임시 PostgreSQL 17, worker/mTLS/broker, 독립 시험 검수·승격, 그래프 저장, BFF 401/200, 418 장애 후 기존 관측 유지. 임시 DB 자동 폐기.
- `infra/compose/phase2-operational.yaml`: CNN은 별도 Chromium 이미지와 격리 네트워크 및 명시적 검증 플래그를 요구한다. 플래그 기본값 `0`; 자동 수집 권한과 무관하게 단독으로 활성화할 수 없음.
