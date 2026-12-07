# Phase 2 — 2026-12-07 Yahoo WebSocket 프리마켓 사전 검증

## METADATA / USER SPECIFICATION
- 2026-12-07 23:00 KST 사용자는 미국 주식 프리마켓에서 Yahoo WebSocket을 지금 검증하고 본장에 다시 검증한 후 통합하라고 요청했다. 과거의 Yahoo WS 시험 연기는 이번 명시적 개발 시험 요청으로 변경되었다. 단, 사용자 승인은 Yahoo 자체의 자동 접근 사전 허가·운영 배포·실거래 허가가 아니다.
- 작업 저장소 `/elsaphaba/Auto-Axe` / Windows. 시작 clean `main 2401b0feabeb1be3dfd7ac5b6563894f26c6ad74`, `origin/main [ahead 4]`. Phase2 `VALIDATION_PENDING`, Phase3 `IN_PROGRESS`.
- 선행 정책: `docs/development/PHASE_02_STATUS_20261206.md`, `docs/indicator-collection/VIX_HYBRID_20261206.md`, `docs/indicator-collection/YAHOO_OIL_HYBRID_20261206.md`. 12월 6일 주말 기술 시험의 45초 Yahoo TLS WS 연결과 VIX 가격 프레임 0개를 오늘 시험으로 재사용하지 않는다.

## PREMARKET CHECKS — ACTUAL
- 실제 URL 코드 확인: `wss://streamer.finance.yahoo.com/?version=2`; NVDA/QLD, ^VIX, CL=F/BZ=F의 독립 원본/검증 경로 유지. 설치된 `yfinance=1.8.0`(고정 버전 일치), `websockets=16.1.1`.
- Yahoo 서비스 약관 https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html 의 자동화 접근 사전 허가 조항 및 기존 프로젝트의 source permission, evidence, circuit 경계 확인. 현재 작업 프로세스에는 `AUTOAXE_MARKET_RUNTIME_DSN`, `AUTOAXE_YAHOO_OIL_EVIDENCE`, `AUTOAXE_VIX_HTTP_CONTRACT`, `AUTOAXE_YAHOO_HTTP_CONTRACT`가 설정되지 않았음. Yahoo의 별도 자동 접근 허가 증빙도 확인되지 않았다. 이전 일회용 grant나 개인 비영리 목적만으로 provider 허가를 만들어내지 않는다.
- `w32tm /query /status` → `0x80070426`, Windows Time Service 미시작. 실제 현재 NTP offset은 **측정하지 않았다**. 시각·미래 이벤트 검증을 완화하거나 PC 시각을 변경하지 않았다.
- **이번 2026-12-07 실제 Yahoo WebSocket 연결 0건, 구독 0건, 프레임 0건(시도하지 않음)**. 공급자 승인 요건 미충족에 따른 `BLOCKED`이며, WS handshake 실패나 프리마켓 가격 없음이라는 결론은 아니다. Yahoo HTTP, DB write, broker, order, Paper/LIVE, 배포, Push 없음.
- 관련 offline 회귀:

  ```powershell
  apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_phase2_equity.py apps/backend/tests/test_phase2_vix_refresh.py apps/backend/tests/test_vix_hybrid.py apps/backend/tests/test_oil_fallback.py apps/backend/tests/test_oil_history.py -q -m 'not integration' --tb=short
  ```

  **75 passed / 3.45s / exit 0**. 다섯 파일의 fixture/로직 검증이며 실제 Yahoo WS나 PostgreSQL 통합 성공이 아니다.
- 정규장 후속 시험 요청은 ChatGPT 자동화에 **2026-12-07 23:35 KST** 일회성 등록. 원격 Yahoo 공급자 허가·유효한 source evidence가 없으면 실제 연결을 시도하지 않고 미충족 조건을 보고하도록 명시. 등록만으로 Windows PC 연결이나 나중 실제 시험 성공을 보장하지 않는다.

## DOCKER (SESSION 76 SAFETY RULE)
- 실제 `docker ps -a`: 컨테이너 16개, 실행 중 2개(`autoaxe-seibro-egress-proxy`, `anisette`), 중지된 14개 전부 기존 서비스·타 프로젝트/재사용 자원으로 보존. 이번 시험 생성 컨테이너 0개.
- 이미지 전체 58개, dangling 0개. 검사 후 `docker image prune --force` 실행 → 회수 0B, 58→58개, dangling 0→0. `docker image prune -a` 미실행, 다른 프로젝트 이미지/컨테이너 삭제 없음.

## NEXT / UNRESOLVED
- 공급자 자체 자동 접근 허가, 이에 부합하는 비운영 source grant/evidence, Windows 시간 동기화 및 안전한 단발 수신 경로를 검증한 뒤에만 실제 프리마켓/본장 비교 시험 진행.
- 실제 수신 프레임 수·source/receive UTC 시각·지연·중복·거래량·세션·UNKNOWN/STALE와 격리 PG17/API 왕복을 실측해야 한다. 각 시장별 실제 활성 시간을 구분한다. VIX/원유 보조 데이터의 실거래 사용을 허용하지 않는다.
- Phase2 전체 `VALIDATION_PENDING` / Phase3 `IN_PROGRESS`. 이번 세션은 소스/마이그레이션을 수정하지 않았으며, 문서만 별도 로컬 커밋할 예정이다.
