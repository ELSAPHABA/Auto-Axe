# PizzINT DOUGHCON — Scrapling 실제 API 및 조건부 fallback 점검 (2026-12-04)

## 대상 및 정책

- 고정된 원본 URL: `https://www.pizzint.watch/api/dashboard-data` (웹페이지 HTML 금지)
- 2026-06-25 갱신된 [공식 약관](https://www.pizzint.watch/terms): 공개 API는 합리적인 호출 빈도 안에서 허용하지만 제공 API를 넘어선 스크래핑은 금지, 오락·정보·교육 목적만 허용.
- 기존 5분 예약 간격과 DB source 권한/검수·거래 금지 계약을 그대로 유지한다. 표시 데이터 원본 갱신이 더 느릴 수 있으므로 API 타임스탬프를 새 사건 시각으로 해석하지 않는다.

## 실서버 단발 확인

2026-12-04 15:59 KST, 개발 PC에서 `fetch_http_document("pizzint", browser_egress_verified=False)`를 통해 `Fetcher.get()` **한 번** 실행했다.

| 항목 | 결과 |
|---|---|
| 응답 | HTTP **200** |
| 응답 크기 | **41,760 bytes** |
| 전송 소요 | 약 **0.62초** |
| SHA-256 | `1295cd857e21e0f83cf38cec2617d395248bbccc5229d6de109cce2b5e75b76d` |
| 실제 JSON 루트 키 | `active_spikes, data, data_freshness, defcon_details, defcon_level, events, has_active_spikes, method, overall_index, success, timestamp` |
| `parse_pizzint_json()` | **통과**, DOUGHCON `5` |
| 응답의 API timestamp | `2026-12-04T05:37:17.677000+00:00` (14:37:17.677 KST) |
| 반환 후보 | `series_id, value, source_event_at, quality, automated_trading_allowed`의 5개 키 |
| DynamicFetcher·StealthyFetcher | 첫 단계 성공으로 **실행하지 않음** |
| 실서버 DB 저장 | **수행하지 않음** |

원본 응답 전체를 파일·운영 DB에 저장하지 않았다. 위 시각은 PizzINT가 제공한 API 타임스탬프로, 근본적인 데이터 생성 시각이나 새 활동 발생 시각으로 단정하지 않는다.

## 구현 경로

- `apps/scraper/src/autoaxe_scraper/transport.py`: PizzINT의 `fetch_pizzint_doughcon()`에서 별도 검증된 네트워크가 활성화된 경우 공통 `fetch_http_document("pizzint")`로 위임한 뒤 기존 순수 파서로 정규화.
- `apps/scraper/src/autoaxe_scraper/scrapling_chain.py`: `Fetcher.get → DynamicFetcher.fetch → StealthyFetcher.fetch`, 전송 예외에서만 다음 단계 실행. API URL 외부의 요청을 브라우저에서 차단.
- `apps/backend/src/autoaxe/entrypoints/pizzint_cli.py`: 별도 DB 권한 게이트, HTTP 상태/스키마/전송 실패를 기존 `poll_once`에 전달. 전체 원본은 반환하지 않음.
- `apps/backend/Dockerfile`: 잠긴 scraper 의존성을 별도 Python venv에서 설치하는 `pizzint-collector-browser` Docker target. 기본 backend 및 기본 `pizzint-collector` 이미지는 Chromium 미설치.
- `infra/compose/pizzint.yaml`, `infra/compose/phase2-operational.yaml`: 이미지 target 기본은 가벼운 `pizzint-collector`. `AUTOAXE_PIZZINT_IMAGE_TARGET=pizzint-collector-browser`를 명시적으로 선택하고 외부 egress 검증을 마친 경우에만 신규 단계 사용. 두 egress 변수 기본값은 `0`이며, 부족한 이미지에서 플래그만 켰다면 시작 시 오류를 발생시킨다.
- `apps/backend/src/autoaxe/application/pizzint_poll.py`: HTTP 418도 반복 재예약되지 않는 차단 회로로 처리.

## 판정의 한계

실서버는 첫 단계에서 HTTP 200이므로 조건부 브라우저 단계는 실사이트에서 호출할 이유가 없었다. 후속 단계 순서, 접근 제한/스키마 오류 무우회, 권한 분기, 거부 후 기존 자료 유지 여부는 자동화 fixture/DB 시험에서 따로 검증한다. 운영 DB에 신규 관측값을 적재하거나 외부 방화벽 검증을 대신하는 테스트는 아니다.

## 코드·저장 검증

- `apps/scraper/tests/test_transport.py`와 `test_scrapling_chain.py`: 실제 PizzINT 어댑터에서 공통 체인으로 연결되는 분기, `Fetcher→Dynamic` 이후 종료, HTTP 418 차단/무우회, 외부 egress 플래그가 없을 때 browser 미기동, 기존 IP-pinned HTTPS 복귀, 파서의 최소 데이터 보존.
- `apps/backend/tests/test_pizzint_scrapling_dispatch.py`: 실제 backend 전용 worker 진입점의 정상 결과 전달 및 HTTP 401/403/418/429/503·스키마·transport 실패 분류와 HTTP 418 영속 차단 회로.
- `apps/backend/tests/test_phase2_db.py::test_sessions_scraper_permissions_and_quarantine`: 실제 폐기형 PostgreSQL 17에서 PizzINT 5분 수집 예약, 1회 저장/중복 무변경, HTTP 429 cooldown·HTTP 403 차단, source 권한 취소·독립 검수/거래 금지 등을 검증하여 **1 passed**. 이는 모의 PizzINT 후보를 사용한 DB 시험이고 위 실사이트 응답을 운영 DB에 넣은 시험은 아니다.
- **별도의 실원본 격리 저장 E2E 통과**: `AUTOAXE_TEST_PIZZINT_LIVE=1`로 `apps/backend/tests/test_pizzint_live_disposable.py`를 명시적으로 활성화했다. 실제 `Fetcher.get()`에서 수신한 데이터를 child 메모리에서 5필드 후보로 정규화하고, 임시 PostgreSQL 17의 승인된 테스트 전용 source grant 아래 `poll_once`가 `market.observations` 1건을 저장했다. DB numeric 값·원본 timestamp 일치, `metadata={}`, 다음 poll의 중복 외부 요청 금지, 거래 권한 거부를 확인했다. **1 passed**, 임시 DB 자동 폐기. 이 테스트는 평상시 CI에서는 `skip`되며 운영 권한·DB를 변경하지 않는다.
- 전용 Chromium 이미지 `pizzint-collector-browser`를 실제 Docker에서 빌드하고 `--network none`, read-only filesystem, no-new-privileges, seccomp, 1 GiB 메모리 제한 하에 `scrapling==0.4.15`와 PizzINT worker import 및 Chromium sandbox 실행을 확인했다. 외부 egress 방화벽이 운영 환경에서 검증됐다는 의미는 아니다.
- 경량 `pizzint-collector`에서 Scrapling egress 플래그를 잘못 켰을 때 DB 접속 전에 startup error로 중단되는 동작과, 브라우저 이미지에서 네트워크 미연결 fixture `Fetcher` 전송 오류 → `DynamicFetcher`의 정상 응답 → 정규화 `DOUGHCON=2` 경로를 확인했다. 이때 `StealthyFetcher`는 호출되지 않았다.
