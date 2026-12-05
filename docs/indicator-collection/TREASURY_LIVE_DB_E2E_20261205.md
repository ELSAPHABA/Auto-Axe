# 미국 재무부 공식 5개 만기 실사이트·DB E2E — 2026-12-05

## 실제 원본 검증

- 공급원: `https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml`, `data=daily_treasury_yield_curve`, `field_tdr_date_value_month=202612`.
- 공식 월별 XML 2026-12-01, 02, 03의 3개 관측일 × 5개 만기 = 15개 정규화 후보 확보. 최종 E2E에서도 동일한 날짜와 값 확인.
- 최신 관측일 2026-12-03: 3개월 `BC_3MONTH` 4.34%, 2년 `BC_2YEAR` 4.86%, 5년 `BC_5YEAR` 4.92%, 10년 `BC_10YEAR` 5.08%, 30년 `BC_30YEAR` 5.42%.
- 공식 일별 par yield이며 장중 Yahoo/Toss 지표와 분리한다. 정확한 원본 시각을 제공하지 않아 `source_event_at=null`, 관측일 `observation_date` 및 퍼센트 단위를 보존한다. 원본 품질을 실시간 `valid`로 과장하지 않는다.

## 통합 변경

- 기존 5개 파서/카탈로그 중 운영 CLI에는 2년물만 연결되어 있었다. `treasury-official` CLI scope와 Compose 프로필, `phase2_ops.py` 프로필을 추가했다. `treasury-fallback`의 기존 2년물 전용 의미는 변경하지 않는다. 평소에는 두 프로필을 함께 기동할 필요가 없다.
- 기존 일별 시계열 3,600초 cadence 유지. 한 번의 공식 5종 poll cycle에서 월과 현재 permission version 기준으로 정규화된 응답을 메모리 공유한다. 각 시계열의 fetch/storage 승인 재검사와 워커 저장 fence는 유지한다. 다음 cycle에는 새 캐시를 사용한다.
- 별개 시계열별 작업/트랜잭션으로 저장한다. 5개 만기의 원자적 단일 DB 트랜잭션을 구현한 것은 아니다.

## 실제 외부 응답 연속 E2E

명시적 `AUTOAXE_TEST_TREASURY_LIVE=1`로 `apps/backend/tests/test_treasury_live_disposable.py` 실행. 일회용 PG17을 provision/migrate하고 시험 전용 source grant를 부여한 뒤 실제 `poll_once` → scheduler → worker → ProviderTransport HTTP → parser → DB를 연결했다. transport 관찰용 wrapper는 실제 HTTP와 후보를 대체하지 않는다.

| 검증 | 결과 |
|---|---|
| 신규 예약/처리 | 5/5 |
| 실제 E2E 월별 XML 조회 | 1회 |
| DB 저장 | 15건, 5종 × 3일; 실제 후보의 값/관측일/metadata와 일치 |
| collector health | 5종 healthy |
| Toss 미사용 상태의 source selection | UST_2Y_TREASURY |
| 인증 dashboard snapshot | HTTP 200, 5종 최신값 일치, 2Y source selection 확인 |
| 비인증 dashboard | HTTP 401 |
| 즉시 반복 poll | 예약 0, 처리 0, 추가 외부 조회 없음 |
| 가상 다음 시간 슬롯의 실제 후보 replay | 5종 처리, 추가 적재 0, 5종 no_update |
| 가상 다음 슬롯의 2Y HTTP 429/Retry-After 900 | 공급원 cooldown 기록, 추가 예약 차단, 15건 보존, 2Y 선택 해제 |

실측 E2E와 scope/cadence 테스트 **2 passed**. 합성 429 및 시간 슬롯 replay는 실제 공급자 장애나 실제 한 시간 경과를 의미하지 않는다. 시험 grant는 폐기형 DB 전용이며 실제 주문 실행 없음. DB는 시험 종료 후 제거했다.

## 회귀 및 운영 상태

- Provider/transport 및 scope 회귀 시험 42 passed, live opt-in 1 skipped (일반 실행). Backend mypy 166 source files 통과, 변경 Python 파일 Ruff 및 format 검사 통과. Compose `--profile treasury-official config --services` 성공.
- 실제 외부 조회·스케줄러·DB·API 기술 E2E 완료. 전용 운영 egress와 기존 운영 DB, 상시 데몬 기동은 확인하지 않았고 변경하지 않았다. 새 profile은 기존 권한/환경 설정을 요구한다.
- 월초 공식 월별 피드에 데이터가 아직 없는 경우 이전 달 자동 조회는 기존 구현대로 수행하지 않는다. 이전 관측값을 새 데이터로 만들지 않으며 이 경계 조건의 실측은 별도 필요하다.
