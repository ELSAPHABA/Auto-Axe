# CME FedWatch — 미국 금리 인상 확률

## 데이터 범위

원본 페이지: [CME FedWatch 한국어 화면](https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html) / Target Rate - Probabilities.

- 기본 지표: `US_FED_RATE_PROBABILITY`, source `cme_fedwatch`, 단위 `percent`, 주기 `snapshot`.
- 표시값: 현재 정책금리 목표 범위보다 높은 금리 구간에 속하는, 다음 표시 FOMC 회의의 확률을 합산한 수치.
- 상세값: 현재 목표금리 하단·상단(bps), 표시된 회의별 날짜 및 각 목표금리 구간 확률.
- 각 회의의 확률은 현재 금리 수준을 기준으로 한 분포이며 해당 회의에서만 인상될 확률과 같지 않다.
- 회의 날짜, 원본 측정시각, 결측값을 추정 생성하지 않는다. 원본 시각을 확정할 수 없으면 `source_event_at=null`을 사용한다.

## 데이터 수집 구조

`apps/scraper`의 Scrapling/Chromium 브라우저 모듈과 `apps/backend`의 mTLS broker, 검수형 데이터 저장소 및 읽기 전용 BFF를 사용한다. 공개 부모 페이지, QuikStrike iframe 및 표시된 회의 탭을 순서대로 검사한다.

- v6 브라우저 흐름: 페이지 진입, 브라우저 자체의 제한된 리디렉션/세션 전환, 같은 화면 내 회의별 postback. 임의의 인증 제출이나 세션 재사용은 하지 않는다.
- DOM 계약: `docs/examples/fedwatch-v6.contract.example.json`. `iframe/root/table/meeting_tabs/meeting_date` selector와 일치하는 표시값만 파싱한다.
- 파서: 중복·역순 회의, 날짜 불일치, 숨겨진 값, 열 수 변경, 합계/구간 오차, 예기치 않은 이동은 전체 후보를 거부한다.
- 운영 실행은 옵트인 `fedwatch` Compose profile을 사용하며, 실제 브라우저 수집은 별도 운영 설정과 네트워크 검증을 요구한다.
- 모든 공급자 요청은 명시적 요청 예산 및 스케줄 제어하에 수행되어야 하며, 여러 회의 탭을 순회하는 브라우저 흐름의 전체 HTTP 요청을 하나의 요청으로 간주하지 않는다.
- 직접 수집에는 최소 예약 간격과 최근 24시간의 시작 횟수 제한을 적용한다. 시작 시점을 DB에 원자적으로 기록하며 실패·재시작·재시도도 횟수에 포함된다. 브라우저 내부 HTTP 요청은 별도로 계수하고 제한한다.
- `fedwatch-status`의 `capture_window_24h`에서 현재 사용량과 다음 가능 시각을 조회한다.
- 운영 DB를 사용하지 않는 단발 진입 점검은 `scripts/fedwatch_live_probe.py --execute`, Chromium 진단은 `scripts/fedwatch_live_capture.py --execute`를 사용한다. 두 명령은 Git에서 무시되는 로컬 캐시에 시행 횟수를 기록한다. 운영 수집과 동시에 실행할 경우 전체 요청 예산을 별도로 조율한다.

## 보조 아카이브

`cme_fedwatch_archive` / `US_FED_RATE_PROBABILITY_ARCHIVE`는 [별도 공개 아카이브](https://github.com/zuowood1234/cme-fedwatch-tracker)의 `data/fedwatch_history.csv`를 기본 대체 데이터로 사용한다. CSV가 존재하지 않을 때만 `data/daily/YYYY-MM-DD.json`을 검사한다. 원본 직접 수집과 섞지 않고 서로 다른 출처로 저장한다.

- 가장 최근 CSV `snapshot_date`의 회의 날짜·목표 구간·확률을 검증한다. 소수점 반올림에 따른 제한적인 합계 차이는 허용하되 원본 확률을 임의 보정하지 않는다.
- 최대 7일의 UTC snapshot date만 현재 카드 후보로 취급한다. 이보다 오래된 값은 과거 자료로 표시한다.
- 직접 수집 실패 또는 중단 시 보조 소스의 별도 스케줄러가 CSV를 수집한다. 검수된 데이터만 표시하며, 최신 직접 관측값을 더 오래된 아카이브로 덮어쓰지 않는다.
- 스케줄러 상태, 예기치 않은 요청 실패, 429/Retry-After와 circuit 상태를 보존한다.
- 표시와 저장은 개인용 읽기 전용으로 제한한다. 자동 주문 판단이나 외부 재배포에는 사용하지 않는다.

## 확인

`apps/scraper/tests/test_fedwatch.py`, `test_fedwatch_native.py`, `test_fedwatch_archive.py` 및 backend의 격리 integration 테스트로 파서·복구·영속성·세션을 검사한다. 합성 fixture 및 임시 서비스 검증은 실제 외부 서비스 수집 성공의 증거가 아니다.

`python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight`로 설정과 격리된 네트워크를 확인하고, `fedwatch-status`에서 읽기 전용 상태를 조회한다.
