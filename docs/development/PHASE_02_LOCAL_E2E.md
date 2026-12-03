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
