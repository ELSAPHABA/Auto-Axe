# CME FedWatch GitHub Archive 실사이트·DB E2E — 2026-12-05

## 실제 원본 검증

- 2026-12-05 17:12 KST, `raw.githubusercontent.com/zuowood1234/cme-fedwatch-tracker/main/data/`의 `fedwatch_history.csv`와 `daily/2026-12-05.json`을 기존 Scrapling Fetcher 경로로 각각 조회. 두 응답 HTTP 200.
- 최신 snapshot_date 2026-12-05, 8개 회의, 50개 목표금리 구간 확률. 두 파일의 정규화된 현재 금리 구간, 날짜, 모든 NOW 확률이 `equivalent()`에서 일치했다. 비교 열은 기존 파서에서 독립 검증하며 저장 대상은 NOW 분포다.
- 공식 CME 직접 iframe은 호출하지 않았다. 이 결과는 제3자 아카이브의 내용 및 형식 일치 증거이며 CME 원본과의 일치나 실시간 갱신 시각을 보증하지 않는다.

## 연속 E2E

`apps/backend/tests/test_fedwatch_archive_live_disposable.py`를 `AUTOAXE_TEST_ARCHIVE_LIVE=1`로 실행했다. 일회용 PostgreSQL 17을 provision/migrate하고 시험 전용 archive source/adapter grant(3600초)를 부여했다. 공식 CME는 승인/실행하지 않았다. 실제 scheduler 예약 → 별도 scraper venv의 실제 worker → Scrapling HTTP → mTLS broker → quarantine → 시험 검수 → promotion → DB → 인증 API를 연결했다. 최초 수집에서는 HTTP/파서/후보를 대체하지 않았다.

| 검증 | 결과 |
|---|---|
| 공식 CME 미사용 상태의 archive_needed | true |
| 스케줄러·실제 worker·mTLS | 성공 |
| 검수 전 관측값 | 0건 |
| 검수 및 승격 | 성공, 1개 관측값에 8회의·50확률 분포 저장 |
| snapshot date/event key·metadata | 원본 보존, `source_event_at=null`, `manual_checked` |
| 중복 promotion 및 즉시 재예약 | duplicate, not_due |
| 상태 보고서 checked receipt | integrity_verified=true |
| 인증된 소유자의 시장 API | HTTP 200, 전체 50개 확률 및 회의 날짜 일치 |
| 비인증/다른 사용자 | HTTP 401/403 |
| 합성 429 Retry-After 3600 | 실패 기록, scheduler blocked, 기존 관측값 1건 보존 |
| 공식 CME 직접 시계열 | 관측값 0건, 출처 분리 유지 |

실제 E2E **1 passed**. 429는 별도 주입된 장애이며 실제 GitHub 응답이 아니다. 일회용 DB만 사용했고 시험 후 제거했다. 거래/재배포 권한은 기존 아카이브 정책에 따라 비활성 상태이며 실제 주문 실행 없음.

## 회귀 및 운영 판정

- Archive scraper 28 passed, 기존 mTLS archive 회귀 1 passed / 1 skipped(직접 CME Chromium opt-in 미사용), Ruff/format 통과. Compose `--profile fedwatch-archive config --services`에서 archive scheduler, worker, broker, API 및 web 확인.
- 기존 CSV 우선/404 시 일별 JSON fallback, 7일 허용 snapshot age, 1시간 cadence, 공식 CME 회복 시 archive 예약 중단 정책을 유지했다. 수집기 본체의 변경은 필요하지 않았으며 opt-in 연속 실사이트 통합 시험과 검증 문서를 추가했다.
- 기술 통합 검증 완료. 전용 운영 egress, 기존 운영 DB, 상시 worker/scheduler 배포 및 GitHub 데이터의 상업적/거래 활용 권한은 별도이며 변경하지 않았다. 실제 운영 프로필의 egress 승인 플래그와 DB grant를 이 시험으로 대체하지 않는다.
