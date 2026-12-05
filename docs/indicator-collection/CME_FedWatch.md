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

### 공식 중국어 포털 — 별도로 승인하는 진입 경로

공개 참고 구현 [zuowood1234/cme-fedwatch-tracker](https://github.com/zuowood1234/cme-fedwatch-tracker) (MIT)은 `https://www.cmegroup.cn/fed-watch/`를 부모 페이지로 사용하며, QuikStrike의 **실제 DOM**과 회의 탭별 postback을 확인한 뒤 일별 JSON 및 누적 CSV를 기록한다. Auto-Axe는 동일한 사이트를 별도로 선택할 수 있도록 지원하지만, **한국어 사이트가 403/429 또는 네트워크 오류를 반환했을 때 자동으로 전환하지 않는다.** 두 포털은 서로 다른 egress·이용 조건 검토가 필요하다.

- 기본 계약은 여전히 한국어 부모 URL이다. 중국어 포털을 쓰려면 검토·서명한 DOM manifest의 `source_url`을 `https://www.cmegroup.cn/fed-watch/`로 명시하고, 그 포털에서 **독립적으로 관찰한 공개** `frame_url`과 선택자·회의 탭 대상을 사용해야 한다. 다른 URL, 임의 세션 ID, 이전 브라우저 세션을 가져와 사용하는 것은 허용하지 않는다.
- 네트워크/권한 검증이 끝난 환경에서만 기존 `AUTOAXE_FEDWATCH_EGRESS_VERIFIED=1`에 더하여 `AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED=1`을 명시한다. 두 값은 단순히 환경 변수로 우회하도록 안내하는 것이 아니라, **실제 네트워크 경계와 공급자 이용 조건에 대한 운영 검증을 전제로 하는 별도 허가**다. 기본값은 둘 다 비활성 상태다.
- 단발 공개 진입 탐색: `python scripts/fedwatch_live_probe.py --portal cn --fetcher dynamic --execute`. 이 단계의 Scrapling `DynamicFetcher`는 공개 부모 페이지만 열어 iframe `src`를 검사하며, iframe 내 데이터 요청·폼 제출은 차단한다. 결과는 무시되는 로컬 캐시의 `fedwatch-cn-public-entry.txt`에만 저장한다.
- 공개 iframe이 독립적으로 검토된 후 단발 v6 Chromium 검증: `python scripts/fedwatch_live_capture.py --portal cn --execute`. 기존 v6 CDP request fence를 사용하고 모든 회의/확률 검증을 통과해야 결과를 후보로 인정한다. 자동 수집 활성화·DB 승격을 수행하지 않는다. 두 진단은 요청 시작 예산을 공유한다.
- **2026-12-05 후속 브라우저 개선(실사이트 재검증 전):** Headless Chromium을 유지하면서 부모 페이지 `domcontentloaded` 최대 30초, iframe 세션·본문·확률표 렌더링을 하나의 180초 상한 내에서 최대 30초 단위로 대기한다. 동일 공급자 도메인의 일반 GET 리소스(XHR/Fetch/이미지/폰트 포함) 및 QuikStrike `/User/` 경로의 브라우저 생성 XHR/Fetch POST를 제한적으로 허용한다. 인증 우회·무제한 도메인·검증되지 않은 문서 전환은 허용하지 않는다.
- 화면 진입 후 본문 `EASE` 표식과 확률표의 가시성을 별도로 검사하여 민감정보 없는 진단 플래그로 기록한다. `EASE` 표식은 UI 변경에 따라 없을 수 있으므로 성공의 유일한 조건이 아니다. **모든 검토된 회의 탭과 확률 합계·날짜·원본 출처 검증이 통과해야만 수집 성공**이다. iframe/CDP 소유권 검증은 렌더링 이후에도 적용한다.
- 지연 실행과 실제 운영 상한을 일치시켰다: 수집 프로세스 최대 720초, CME 작업 기한 최대 15분, 무요청 렌더링 중 브로커 리스 유지 heartbeat 10초. *수집 시작 24시간 4회 예산, 도메인 고정, HTTP 401/403/429 중단 및 운영 옵트인*은 그대로 유지한다. [수정/검증 명세](./CME_RELAXED_BROWSER_20261205.md).
- 참고 구현은 헤드풀/Xvfb 환경과 대기 루프를 사용한다. Auto-Axe는 외부 환경에 대한 headful 전환, 장시간 무조건 대기, 브라우저 신원 변조, 리디렉션 추측 등을 자동으로 적용하지 않는다. 실제 중국어 포털의 렌더링 성공은 아직 검증되지 않았다.

## 보조 아카이브

`cme_fedwatch_archive` / `US_FED_RATE_PROBABILITY_ARCHIVE`는 [별도 공개 아카이브](https://github.com/zuowood1234/cme-fedwatch-tracker)의 `data/fedwatch_history.csv`를 기본 대체 데이터로 사용한다. CSV가 존재하지 않을 때만 `data/daily/YYYY-MM-DD.json`을 검사한다. 원본 직접 수집과 섞지 않고 서로 다른 출처로 저장한다.

- 가장 최근 CSV `snapshot_date`의 회의 날짜·목표 구간·확률을 검증한다. 소수점 반올림에 따른 제한적인 합계 차이는 허용하되 원본 확률을 임의 보정하지 않는다.
- 참고 구현의 실제 `2026-12-04` JSON/CSV를 읽어 형식을 확인했다. `NOW` 외 1일·1주·1개월 비교 분포가 완전히 공개된 경우 각 분포의 합계와 누락 여부를 독립적으로 검사한다. CSV 최고 확률 표시와 회의 메타데이터의 일관성, JSON 요약(EASE/NO CHANGE/HIKE)과 상세 분포의 일치 여부도 검사한다. 비교값은 별도 시점의 원본 데이터로 간주하지 않고 현재 카드 값에 섞지 않는다.
- 참고 구현의 `current_target`/`current_target_rate` 문자열에는 다른 숫자가 붙어 있는 사례가 있어 해당 값을 신뢰하지 않는다. 각 구간의 표시된 `(Current)` 마커에서만 현재 금리 범위를 결정한다. 결측 비교 확률을 `0`으로 간주하거나, 회의 탭 일부 실패를 정상 결과로 승격하지 않는다.
- 일부 과거 JSON에서 먼 미래 회의의 1개월 전 비교 열은 전부 `0`으로 게시되어 있다. 이 경우 유효한 0% 분포로 취급하지 않고 비교값 미제공으로 분류한다. 반면 현재 `NOW` 분포의 합계 검증은 필수다.
- 최대 7일의 UTC snapshot date만 현재 카드 후보로 취급한다. 이보다 오래된 값은 과거 자료로 표시한다.
- 직접 수집 실패 또는 중단 시 보조 소스의 별도 스케줄러가 CSV를 수집한다. 검수된 데이터만 표시하며, 최신 직접 관측값을 더 오래된 아카이브로 덮어쓰지 않는다.
- 스케줄러 상태, 예기치 않은 요청 실패, 429/Retry-After와 circuit 상태를 보존한다.
- 표시와 저장은 개인용 읽기 전용으로 제한한다. 자동 주문 판단이나 외부 재배포에는 사용하지 않는다.

2026-12-05 추가 검증: 실제 최신 CSV/JSON에서 8개 회의·50개 확률의 일치 확인. 실제 Scrapling worker부터 mTLS broker, 일회용 PG17, 검수·승격, 인증 API, 중복 방지 및 합성 429 장애 처리까지 연속 E2E를 통과했다. 직접 CME는 호출하지 않았으며 상시 운영 배포는 별도다. [실측/DB E2E 기록](./CME_ARCHIVE_LIVE_DB_E2E_20261205.md).

## 확인

2026-12-05 실제 공식 포털 비교에서는 **한국어·중국어 부모 페이지 HTTP 200 및 공개 QuikStrike iframe 1개씩 확인**에 성공했지만, **최신 회의별 확률값 직접 추출은 두 포털 모두 실패**했다. 한국어 Chromium 네트워크 실패와 중국어 Chromium 타임아웃이 관측되었고, HTTP 403/429로 단정할 근거는 없다. 24시간 4회 단발 진단 예산이 소모되어 해당 창 안에서는 재시도하지 않았다. 단계별 진단 개선은 후속 오프라인 테스트 대상이다. [2026-12-05 실사이트 진단 기록](./CME_LIVE_DUAL_PORTAL_20261205.md).

`apps/scraper/tests/test_fedwatch.py`, `test_fedwatch_native.py`, `test_fedwatch_archive.py` 및 backend의 격리 integration 테스트로 파서·복구·영속성·세션을 검사한다. 합성 fixture 및 임시 서비스 검증은 실제 외부 서비스 수집 성공의 증거가 아니다.

`python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight`로 설정과 격리된 네트워크를 확인하고, `fedwatch-status`에서 읽기 전용 상태를 조회한다.
