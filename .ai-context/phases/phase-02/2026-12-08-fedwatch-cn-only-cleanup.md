# Phase 2 — CME FedWatch 중국어 포털 단일화

## METADATA / 사용자 확정 정책

- Asia/Seoul 2026-12-08, `Auto-Axe` Phase2 `VALIDATION_PENDING`, `main` 진입 HEAD `93e4b213055a12d17d70282b7b89d911d6e6b19e` / `origin/main` 동기화, 진입 작업 트리 clean.
- **사용자 요청:** 한국어 공식 포털 직접 수집을 폐기·제거하고 **중국어 공식 포털만으로 구성 및 청소**. 이전 단발 시험의 커밋은 사용자가 취소했으며, 이 작업은 그 시험의 결과를 재기록·재커밋하지 않음.
- 직접 수집 공식 부모는 오직 `https://www.cmegroup.cn/fed-watch/`. 별도 `cme_fedwatch_archive` 백업, 작업 예산·브로커 검수·비거래 및 운영 권한 gate는 유지. 새 CME live HTTP/Chromium 호출, 실운영 DB, 원격 Push 없음.

## 변경 범위

1. `apps/scraper/src/autoaxe_scraper/policy.py`의 canonical `cme_fedwatch` URL을 CN으로 고정. `reviewed_dom.load_contract`은 source URL을 단일 고정값과 정확하게 비교하고 CN 부모 출처로 고정. `fedwatch_browser.Fence/fetch_rendered`는 다른 부모 URL을 차단하고, 공통 egress 플래그와 **독립 CN egress 승인**을 반드시 요구. 직접 호출 가능한 `fedwatch_native.fetch_native`에도 CN 단일 부모 검증을 넣음.
2. `apps/backend/src/autoaxe/domain/fedwatch.py` 출처 URL, `scripts/phase2_ops.py` 운영 manifest 검증, `docs/examples/fedwatch-v6.contract.example.json`, `apps/web/src/dashboard.tsx` 원본 링크 모두 동일 CN 주소로 통일.
3. `scripts/fedwatch_live_probe.py` 및 `scripts/fedwatch_live_capture.py`의 포털 선택 `--portal`, 이전 언어 분기와 KO 캐시 파일 선택 제거. 유효 단발 프로그램은 무조건 CN 공개 iframe 캐시와 CN local diagnostic 결과만 사용한다. 수집 예약 `.phase0-cache/fedwatch-live.sqlite3` 예산/24h limit는 변경하지 않음.
4. `scripts/test_phase2_ops.py`, `apps/scraper/tests/test_fedwatch_native.py`, `test_fedwatch.py`에서 CN만 허용·KO 계약 거부·필수 CN egress 플래그·기존 v6 iframe 클릭/이동·Quarantine을 검증하도록 테스트 보정. 기존 브라우저 보안 완화/추가 fallback 없음.
5. `docs/indicator-collection/CME_FedWatch.md`, `docs/user-guide/PHASE2_OPERATIONS.md`, `docs/development/PHASE_02_STATUS_20261206.md`, `.ai-context/CONTEXT.md`, env example에 새 단일 포털 정책 반영. 오래된 포털 비교 문서는 **이력 기록으로만** 보존하며 현행 설정/실행 설명과 분리한다.

## 로컬 파일 청소 및 안전성

- Git 무시된 오래된 KO 공개 진입 캐시, KO 진단 캐시 2개 및 마지막 KO 출처였던 `fedwatch-live-contract.json`을 정확한 경로/출처 확인 후 제거. 이전 중국어 정상 수집물, 중국어 공개 진입 캐시, `fedwatch-reference` daily/CSV 및 **공유된 24h 요청 횟수 SQLite는 유지**(시도 횟수 부정확한 초기화 금지).
- 기존 CN 성공 실측 SHA256 보존: normalized `239897b68c62d121b453dec0ff1358e9172c6629fc725f94710f4e63f2d2d85a`, CN audit `57d9b2968664ab9787c0f5367cbb6eb6b7724910ceb331d5bba231915f5d89d8`, daily JSON `97e031bcecce62e0549a1924e3b9302eb59eca3e57edd738739853c110617d34`, history CSV `416511658b95a275d705469ce6232213f7f4ea04c50018e6cd1e2a52be1057e6`.
- 명시적 오프라인 차단 점검: `scripts/fedwatch_live_capture.py --execute --portal ko`와 `scripts/fedwatch_live_probe.py --execute --portal ko` 모두 **argparse exit2**(미지원 옵션), 외부 네트워크/예약 부작용 없음. 최근 24h 시작 슬롯 수 **2/4 유지**, 쿼터 DB 절대 초기화 안 함.

## 검증 및 남은 범위

- 운영 Compose/파일/계약 검사: `apps/backend/.venv/Scripts/python.exe scripts/test_phase2_ops.py` → **5 tests OK**. 미확인 CN egress 및 이전 KO manifest 거부 확인.
- FedWatch 전용 파서·legacy/실제 loopback Chromium·v6 회의탭·참조 snapshot·해시 반입: `apps/scraper/.venv/Scripts/python.exe -m pytest apps/scraper/tests/test_fedwatch.py apps/scraper/tests/test_fedwatch_native.py apps/scraper/tests/test_fedwatch_reference.py apps/scraper/tests/test_fedwatch_import.py -q --tb=short` → **86 passed**, 기존 lxml deprecated 16 warnings와 Playwright 종료 시 비치명 `TargetClosedError` 관측, **exit0 / 230.04 s**. 브라우저는 합성 loopback fixture로만 접근.
- 스크래퍼 Ruff check/format 37개 파일/mypy 19개 source files → 모두 통과. 웹 TS typecheck, Vitest 41 tests (10 test files) 통과. UI Prettier는 LF 정규화 후 현재 파일 **check 통과**, Git diff 상 URL 한 줄만 수정.
- 전체 backend 비통합 `pytest apps/backend/tests -q -m 'not integration' --tb=short` → **672 passed, 61 deselected, 2 dependency deprecation warnings / 43.83s**, Ruff check/format **375개 파일**, mypy **178개 파일**, `python -m autoaxe.adapters.schema --check` **contract schemas checked**, 모두 exit0.
- 기존 CN 실제 8회의/48구간(로컬 해시 고정)을 사용한 loopback mTLS→폐기 PG17→독립 검수→원장→Owner API `AUTOAXE_TEST_FEDWATCH_CAPTURE_IMPORT=1 pytest apps/backend/tests/test_fedwatch_real_capture_disposable.py -q -m integration -s` → **1 passed / 28.92s**, 2개 선행 의존성 deprecation warnings, 운영 DB 쓰기 없음.
- `pnpm --dir apps/web test` → **10 test files, 41 tests passed**. `pnpm --dir apps/web build` → **exit0** / 718 modules, 기존 빌드 청크 500 kB 경고(성공 여부 영향 없음). `pnpm --dir apps/web exec prettier --check src/dashboard.tsx` → 통과.
- Session76 Docker 보호: 작업 종료 시 **기존 컨테이너 16개(2 실행/14 중지), 이미지 58개, dangling 0개** 전수 확인. 중지된 기존 Auto-Axe PostgreSQL 및 Dockvue·타 프로젝트 컨테이너 포함 모두 보존. `docker image prune --force` → **0B**, 재확인 컨테이너16/실행2/이미지58/dangling0. 새로운 테스트 PG17 컨테이너는 테스트 종료 시 자동 처분, orphan 없음.
- `git diff --check` 성공(Windows Git LF→CRLF 전환 예정 정보성 경고 외 오류 없음). 최종 Git commit/remote 상태는 저장된 결과에서 별도 확인하고 보고.
- 공급자 자동접근 이용 조건 및 실운영 제한 egress, 실제 DB·Owner OIDC/mTLS는 **미배포·미검증**. 기술 시험/코드 정리만으로 사용 허가·LIVE 거래 허가를 생성하지 않는다. Phase2 `VALIDATION_PENDING` 유지.
