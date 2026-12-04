# Phase 2 로컬 통합 테스트

이 테스트는 실제 외부 데이터 소스에 접속하지 않는 전용 fixture 구성이다. 기존 운영 인프라 및 실사용자 계정과 분리되며, Docker PostgreSQL·API·Web에서 더미 FedWatch 데이터의 전체 흐름을 검증한다.

프로젝트 루트에서 실행한다.

```powershell
python scripts/init_dev_env.py
docker compose --env-file .env.phase0 -f infra/compose/dev.yaml -f infra/compose/phase2-local-e2e.yaml up -d --build --wait postgres migrate api web
docker compose --env-file .env.phase0 -f infra/compose/dev.yaml -f infra/compose/phase2-local-e2e.yaml --profile phase2-e2e run --rm --no-deps phase2-e2e
python scripts/phase2_local_browser_e2e.py
```

결과로 더미 직접 수집 `7%`의 스케줄·검수·저장, 실패 상태 모의, CSV 형태의 더미 fallback `12%`의 검수·저장, 비로그인 `401`과 로그인 후 `200` API 조회, 브라우저 카드의 `12%` 및 회의 선택 항목을 확인한다. 브라우저 검증용 임시 세션 파일은 성공 후 삭제하며 스크린샷은 Git에서 무시되는 `.phase0-cache/`에 남긴다.

웹은 개발 PC의 `http://127.0.0.1:18174`에서만 접근 가능하다. 운영용 OIDC·네트워크·mTLS 자격 증명이나 외부 수집기를 활성화하지 않는다. 이 결과는 실제 서비스 운영 준비 완료를 의미하지 않는다.

테스트 환경을 정리할 때는 다음 명령으로 컨테이너를 종료할 수 있다. `-v` 옵션은 사용하지 않아 로컬 fixture 데이터 볼륨은 보존한다.

```powershell
docker compose --env-file .env.phase0 -f infra/compose/dev.yaml -f infra/compose/phase2-local-e2e.yaml down
```

## 데이터 소스 1: CNN Fear & Greed

CNN의 지정 JSON 파서와 영속 스케줄·lease·격리 결과·독립 검수·차트 저장·인증 API·Chromium 대시보드를 별도로 시험한다. 외부 CNN 사이트에는 접속하지 않고, 종합 점수 32(`Fear`), 비교값 40.5, 17종 그래프 키·27개 포인트의 합성 데이터만 사용한다.

```powershell
docker compose --env-file .env.phase0 -f infra/compose/dev.yaml -f infra/compose/phase2-local-e2e.yaml up -d --build --wait postgres migrate api web
docker compose --env-file .env.phase0 -f infra/compose/dev.yaml -f infra/compose/phase2-local-e2e.yaml --profile cnn-e2e run --rm --no-deps cnn-e2e
apps/scraper/.venv/Scripts/python.exe scripts/phase2_cnn_local_browser_e2e.py
apps/scraper/.venv/Scripts/python.exe -m pytest apps/scraper/tests/test_worker.py apps/scraper/tests/test_transport.py -q
apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_scrape_broker_mtls.py -q -k test_cnn_worker_mtls_to_reviewed_graphs_and_bff
```

첫 번째 Compose 테스트는 실제 DB 도메인 함수와 Scraper의 JSON 정규화 함수를 사용하며, 원본 수집 소켓을 합성 자료로 대체한다. mTLS 브로커 및 실제 Scraper worker를 포함하는 검증은 별도 임시 PostgreSQL17 테스트 컨테이너에서 실행한다. 로그인되지 않은 API 401, 테스트 세션을 통한 BFF/그래프 API 200, UI 세부 지표와 정규화 점수 전환, HTTP 429와 Retry-After 900초에 따른 DB circuit 차단을 확인한다. 실제 URL에서 관측된 HTTP 418도 재현해 영속 차단, 원인 표시 보존, 기존 검수 데이터 보존 및 UI의 과거 값 안내를 검증한다. 임시 브라우저 세션 파일은 성공 여부와 무관하게 제거한다. 스크린샷은 `.phase0-cache/`에 저장되며 Git에서 무시된다.

실제 CNN 수집 권한·운영용 OIDC/egress 구성·실원본 파싱·장기 안정성은 이 합성 E2E 테스트만으로 확인되지 않는다. 다만 별도 2026-12-04 수동 진단에서 `DynamicFetcher`로 CNN JSON HTTP 200 원문을 메모리에서 수신하고 기존 `parse_cnn_json`의 실원본 호환성을 확인했다. 또 명시적 opt-in Testcontainers 기반 실원본 E2E를 추가하여 임시 PostgreSQL 관측 1건·그래프 2,524건·BFF 19종 그래프 확인, HTTP 418 실패 후 기존 데이터 보존을 확인했다([실측 기록](../indicator-collection/CNN_JSON_LIVE_CHECK_20261204.md)). 이 실데이터 검증용 DB는 테스트 종료 후 폐기되며 운영 DB 저장 및 정식 사용 권한 승인과 구분한다.
