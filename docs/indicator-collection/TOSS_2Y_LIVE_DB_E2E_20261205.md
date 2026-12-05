# Toss 미국 국채 2년물 실사이트·격리 DB E2E — 2026-12-05

## 대상 및 실측

- 공식 공개 페이지: `https://www.tossinvest.com/indices/ROB.US2YT-RR`.
- 기존 `Fetcher.get` → `DynamicFetcher.fetch` → 조건부 `StealthyFetcher.fetch` 경로. 브라우저는 가시 DOM의 미국 채권 목록에서 정확한 `미국 국채 2년` 행을 선택한다. 숨겨진 API 직접 호출이나 접근 제한 우회는 하지 않았다.
- 16:50 KST 첫 실측: HTTP 200, 정적 HTML iframe 검사에서 중단. 구조 확인 결과 공개 HTML 23,424 bytes, GTM `https://www.googletagmanager.com/ns.html` iframe 1개, meta refresh 및 검사한 challenge marker 없음.
- GTM의 noscript iframe만 정상 앱 shell로 인식하도록 보정. iframe의 네트워크 접근은 기존 host fence가 차단한다. 다른 iframe 및 challenge 검사는 유지한다.
- 16:51–16:52 KST 두 번째 수집: HTTP 200, DynamicFetcher 실행 후 기존 전체 요청 수 300 상한에 걸려 중단. 차단된 요청과 실제 upstream 전송 요청을 분리: 최대 1,500개 browser route 시도, 최대 300개 upstream 요청(정적 probe 예약 포함), 기존 body 크기 제한 유지. 실제 공급자 접근 거부 후 우회한 것이 아니다.
- 수정 경로로 실제 표시 수익률 **4.80%** 추출 성공. `series_id=UST_2Y_TOSS`, `source_event_at=null`, `quality=manual_review_required`, `automated_trading_allowed=false` 후보를 백엔드 스키마가 승인했다. 이는 현재 시점의 공급자 표시값이며 원본 시세 생성 시각은 확인되지 않았다.

## 실제 후보 재사용 격리 E2E

`apps/backend/tests/test_toss_live_disposable.py`의 최초 live opt-in 실행은 실제 후보 확보 후 backend venv에 Playwright가 없어 중단됐다. 의존성을 설치하거나 공급자를 다시 호출하지 않고, 실제 출력의 후보 JSON을 로컬 ignored cache에 옮겨 명시적 offline replay로 시험을 완료했다. 브라우저 I/O 경계만 대체하고 실제 worker, mTLS broker, PostgreSQL 17, 검수 및 dashboard API를 실행했다.

| 검증 | 결과 |
|---|---|
| 일회용 PostgreSQL provision 및 migration | 성공 |
| 임시 source/adapter grant, 900초 scheduler | 예약 성공 |
| worker → mTLS broker → quarantine | 성공, 검수 전 관측 0건 |
| 별도 시험 reviewer → promotion | 성공, 관측 1건, 값 4.80% |
| 중복 promotion 및 schedule_due | `duplicate`, `not_due` |
| 저장 metadata | `manual_checked`, source_event_at null, source_time_verified false |
| 시험용 거래 grant 적용 | automated_trading_allowed true 확인, 실제 주문 없음 |
| 인증 API `/api/v1/dashboard/authorized/snapshot` | 200, 저장값 일치, two_year_selected=UST_2Y_TOSS |
| 비인증 API | 401 |
| 다음 작업에서 합성 429 / Retry-After 900 | 실패 기록, scheduler blocked, 관측 1건 유지, Toss 우선 선택 해제 |

Replay test **1 passed**. 폐기형 DB는 종료 후 제거했다. 429는 실제 공급자 응답이 아닌 주입된 장애다. 최초 실데이터 캡처와 DB replay는 별도 실행이며 원본 HTML은 저장하지 않았다. 실데이터의 Treasury fallback 수치까지 수집한 시험은 아니다.

## 회귀 및 판정

- Toss scraper: **32 passed, 1 skipped** (명시적 loopback HTTP opt-in 미사용), mypy 통과. 기존 Playwright 종료 경고는 남아 있다.
- 기술적 실데이터 캡처 및 후보 기반 DB/BFF 통합, 예약/중복/장애 처리 검증 완료. 운영 전용 egress 방화벽, 실제 운영 DB 및 상시 worker/scheduler 배포는 미검증이다. 운영 권한을 변경하거나 거래를 실행하지 않았다.
- 재현: 실제 외부 조회를 명시적으로 허용한 경우 `AUTOAXE_TEST_TOSS_LIVE=1`에서 backend pytest의 `test_toss_live_disposable` 실행. 이미 확보한 후보는 `AUTOAXE_TEST_TOSS_REPLAY_PATH`로 지정하고 `-k candidate_replay`로 실행한다. 기본 CI는 두 시험 모두 skip하며, replay는 새 외부 수집 증거가 아니다.
