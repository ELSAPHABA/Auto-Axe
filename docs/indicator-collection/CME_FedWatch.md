# CME FedWatch — 미국 금리 인상 확률

## 2026-12-08 실수집 데이터 → 운영형 DB 경로 통합 검증

12월 8일 00:57 KST에 공식 CN 포털에서 실수집한 정확한 `US_FED_RATE_PROBABILITY` 후보(8회의·금리구간 48개)를 **원본 SHA256 고정**한 상태로, 임시 PostgreSQL 17에서 **실제 mTLS 브로커 → 일정/리스 확인 → 격리 보관 → 별도 검수 → 관측값 원장 승격 → Owner 인증 API**로 전송했다. 저장 1건, 재승격 `duplicate`, 원본 후보 전체 확률/회의 날짜 보존 및 일반 사용자 401·비Owner 403을 확인했다. **CME 사이트를 다시 호출하지 않았으며, 임시 DB용 공급자 허가는 운영 허가가 아니다.**

사용자가 요청한 **실제 운영 DB 쓰기는 아직 미완료**: 로컬에 `.env.phase2`가 없고 `AUTOAXE_SCRAPE_BROKER_MARKET_DSN`·`AUTOAXE_MARKET_READ_DSN`·`AUTOAXE_APP_RUNTIME_DSN`이 설정되지 않았다. `scripts/phase2_ops.py ... preflight`는 `operational environment file missing`으로 거부했고 운영 `fedwatch-status`도 연결 불가. 해당 상태에서 가짜 운영 허가를 만들거나 기존 중지된 서비스/다른 프로젝트 DB를 사용하지 않는다. 운영 성공은 **기존 운영 DB, 제한된 egress/mTLS, provider source/adapter 승인, 독립 검수자**가 준비된 뒤에만 주장할 수 있다.

동일 실수집물의 **단발 운영 반입 준비용** `autoaxe_scraper.fedwatch_import` 모듈은 원본 결과·진단·일별 JSON 3종의 SHA-256, 원본 8회의/48행, 성공 진단, 24시간 이내 수집시각, 다가오는 회의 여부를 확인한다. `--preflight`는 외부/DB 무호출, `--execute`는 원본 SHA 수동 확인과 기존 mTLS 브로커의 **승인된 scheduled claim**이 모두 있어야 `quarantined`로 보낼 수 있다. **데이터를 자동 승격하거나 검수를 생성하지 않고, 원본 소스 시각은 null 그대로 보존**. 기존 broker 예약 모델상 단발 반입에도 FedWatch 24시간 수집 시작 예산을 1회 사용한다. 수집 원시 시각은 Git 무시 audit/JSON에 보존하며, 브로커 제출시각 `received_at`은 *재반입 시각*이므로 실제 스크래핑 시각과 동일하다고 표시하지 않는다. 이 과거 스냅샷은 24시간이 지난 뒤/회의가 과거가 된 뒤 재반입하지 않고, 그 경우 승인된 새 수집으로 갱신한다. [상세 검증/운영 미완료 항목](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-real-capture-db-integration.md).

## 2026-12-08 단발 중국어 공식 포털 실사이트 재시험 성공

사용자 승인에 따른 중국어 포털 `https://www.cmegroup.cn/fed-watch/` **1회 단발 실제 Chromium 추출**에서 기존 2026-12-06의 3번째 회의 후 중단과 달리 **회의 8/8개 전체 추출 성공**(`capture_ok=true`, exit0). 브라우저 요청 171건, `diagnostic_checkpoint=complete`, EASE 및 Target Rate 표 표시, 정상화된 8회의 NOW 확률 합계 각 99.9~100.0%, 48개 금리 구간 및 snapshot CSV 48행. 실제 표시한 기준 `7 Dec 2026 09:45:59 CT`, 현지 진단 2026-12-08 00:57 KST. 데이터 `source_event_at=null`, `quality=manual_review_required`, `automated_trading_allowed=false` 그대로. Git 무시 캐시에 결과를 보존하고 **운영 DB/승인·스케줄러/실거래/원격 배포 변경 없음**. 24시간 진단 예산 1/4 사용, 재시도·한국어 포털 추가 테스트 없음. 실제 브라우저 부가 리소스 외부 egress는 생산 환경에서 별도 격리 확인 필요. [실행 명령·출력 SHA256·진단·검증 범위](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-cn-live-once.md). 아래 2026-12-06 이전의 **"아직 최신 수집 실패/재시험하지 않음" 문구는 당시 기록**이며 이 새 결과로 수정된 것이다.

## 데이터 범위

원본 페이지: [CME FedWatch 한국어 화면](https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html) / Target Rate - Probabilities.

- 기본 지표: `US_FED_RATE_PROBABILITY`, source `cme_fedwatch`, 단위 `percent`, 주기 `snapshot`.
- 표시값: 현재 정책금리 목표 범위보다 높은 금리 구간에 속하는, 다음 표시 FOMC 회의의 확률을 합산한 수치.
- 상세값: 현재 목표금리 하단·상단(bps), 표시된 회의별 날짜 및 각 목표금리 구간 확률.
- 각 회의의 확률은 현재 금리 수준을 기준으로 한 분포이며 해당 회의에서만 인상될 확률과 같지 않다.
- 회의 날짜, 원본 측정시각, 결측값을 추정 생성하지 않는다. 원본 시각을 확정할 수 없으면 `source_event_at=null`을 사용한다.

## 데이터 수집 구조

`apps/scraper`의 Scrapling/Chromium 브라우저 모듈과 `apps/backend`의 mTLS broker, 검수형 데이터 저장소 및 읽기 전용 BFF를 사용한다. 공개 부모 페이지, QuikStrike iframe 및 표시된 회의 탭을 순서대로 검사한다.

- v6 브라우저 흐름: 페이지 진입, 브라우저 자체의 리디렉션/세션 전환, 같은 화면 내 회의별 postback. 임의의 인증 제출이나 세션 재사용은 하지 않는다.
- v6 검토 계약: `docs/examples/fedwatch-v6.contract.example.json`. 검토한 공개 부모·iframe 출처와 권한은 유지하지만, 회의 목록·테이블 CSS 클래스는 실행 중 표시 DOM에서 찾는다. `meeting_targets`의 빈 배열은 v6에서 동적 회의 탐색을 의미하며 `meeting_date_format=auto`는 중국어·영어·숫자 날짜 지원을 뜻한다. 기존 v5 이하의 계약 규칙은 변경하지 않았다.
- 파서: 중복·역순 회의, 날짜 불일치, 숨겨진 값, 열 수 변경, 합계/구간 오차, 예기치 않은 이동은 전체 후보를 거부한다.
- 운영 실행은 옵트인 `fedwatch` Compose profile을 사용하며, 실제 브라우저 수집은 별도 운영 설정과 네트워크 검증을 요구한다.
- 모든 공급자 요청은 명시적 요청 예산 및 스케줄 제어하에 수행되어야 하며, 여러 회의 탭을 순회하는 브라우저 흐름의 전체 HTTP 요청을 하나의 요청으로 간주하지 않는다.
- 직접 수집에는 최소 예약 간격과 최근 24시간의 시작 횟수 제한을 적용한다. 시작 시점을 DB에 원자적으로 기록하며 실패·재시작·재시도도 횟수에 포함된다. 브라우저의 요청 수는 진단 목적으로만 관찰하며 별도 HTTP 요청 횟수 상한은 없다. 전체 작업 제한시간과 시작 예산은 유지한다.
- `fedwatch-status`의 `capture_window_24h`에서 현재 사용량과 다음 가능 시각을 조회한다.
- 운영 DB를 사용하지 않는 단발 진입 점검은 `scripts/fedwatch_live_probe.py --execute`, Chromium 진단은 `scripts/fedwatch_live_capture.py --execute`를 사용한다. 두 명령은 Git에서 무시되는 로컬 캐시에 시행 횟수를 기록한다. 운영 수집과 동시에 실행할 경우 전체 요청 예산을 별도로 조율한다.

### 공식 중국어 포털 — 별도로 승인하는 진입 경로

공개 참고 구현 [zuowood1234/cme-fedwatch-tracker](https://github.com/zuowood1234/cme-fedwatch-tracker) (README에 MIT 표기, 별도 LICENSE 파일 미확인)은 `https://www.cmegroup.cn/fed-watch/`를 부모 페이지로 사용하며, QuikStrike의 **실제 DOM**과 회의 탭별 postback을 확인한 뒤 일별 JSON 및 누적 CSV를 기록한다. Auto-Axe는 동일한 사이트를 별도로 선택할 수 있도록 지원하지만, **한국어 사이트가 403/429 또는 네트워크 오류를 반환했을 때 자동으로 전환하지 않는다.** 두 포털은 서로 다른 egress·이용 조건 검토가 필요하다.

- 기본 계약은 여전히 한국어 부모 URL이다. 중국어 포털을 쓰려면 검토·서명한 DOM manifest의 `source_url`을 `https://www.cmegroup.cn/fed-watch/`로 명시하고, 그 포털에서 **독립적으로 관찰한 공개** `frame_url`과 선택자·회의 탭 대상을 사용해야 한다. 다른 URL, 임의 세션 ID, 이전 브라우저 세션을 가져와 사용하는 것은 허용하지 않는다.
- 네트워크/권한 검증이 끝난 환경에서만 기존 `AUTOAXE_FEDWATCH_EGRESS_VERIFIED=1`에 더하여 `AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED=1`을 명시한다. 두 값은 단순히 환경 변수로 우회하도록 안내하는 것이 아니라, **실제 네트워크 경계와 공급자 이용 조건에 대한 운영 검증을 전제로 하는 별도 허가**다. 기본값은 둘 다 비활성 상태다.
- 단발 공개 진입 탐색: `python scripts/fedwatch_live_probe.py --portal cn --fetcher dynamic --execute`. 이 단계의 Scrapling `DynamicFetcher`는 공개 부모 페이지만 열어 iframe `src`를 검사하며, iframe 내 데이터 요청·폼 제출은 차단한다. 결과는 무시되는 로컬 캐시의 `fedwatch-cn-public-entry.txt`에만 저장한다.
- 단발 v6 Chromium 검증: `python scripts/fedwatch_live_capture.py --portal cn --execute`. 참조 구현과 같은 일반 Chromium의 실제 frame/DOM을 탐색한다. `--headed`를 추가하면 실제 디스플레이(또는 Linux Xvfb)가 있는 환경에서 headed 모드로 실행한다. 기본값은 기존 headless이다.
- **2026-12-06 변경:** v6에서 별도 CDP Guard, DNS host-resolver 규칙, Playwright route 인터셉션, 요청별 리소스/POST 필터, 강제 세션 URL 전환 검사와 브라우저 요청 횟수 상한을 제거했다. 참조 저장소의 User-Agent 문자열과 Playwright 기본 Chromium sandbox 설정, Chromium 컨텍스트(1920×1080), 부모 DOMContentLoaded 최대 60초, 5초마다 프레임 탐색, `EASE`가 포함된 본문 500자 초과 조건, 렌더링 최대 180초, 회의 탭 갱신 최대 **30초**를 사용한다.
- 외부 리소스는 브라우저의 기본 정책으로 로딩된다. 일반 리소스의 HTTP 상태 감시·집계 및 해당 오류에 따른 수집 중단을 제거했다. 핵심 부모/QuikStrike 문서의 명시적 HTTP 오류만 중단 및 Retry-After 처리 대상으로 유지하며, TLS 검증·운영 egress 경계 및 권한은 유지한다. 외부 문서 전환은 실제 DOM 출처 검증으로 실패 처리한다.
- FOMC 회의 링크를 실제 DOM의 `lbMeeting`에서 동적으로 찾고 JavaScript DOM click 및 로딩 표시/날짜 변화로 전환을 판단한다. 중국어·영어·숫자 날짜를 파싱한다. 모든 Frame의 표시 본문을 순회하여 `EASE`·500자 초과 및 회의 링크가 있는 실제 위젯을 탐색하되, 추출된 데이터의 QuikStrike 출처는 확인한다. CSS 클래스 또는 `PROBABILITY` 헤더의 위치가 바뀌어도 `Target Rate (bps)`가 포함된 `table`을 찾아 DOM 파싱하며, 표시 본문 정규식 파싱은 실패 시 대체 수단으로 사용한다. `NOW`와 함께 `1 DAY`, `1 WEEK`, `1 MONTH`, 선물 계약·가격·요약값을 읽어 로컬 스냅샷에 보존한다.
- 회의 갱신 완료는 실제 화면에서 확인한 날짜(`Meeting Date` 표 또는 표시된 날짜 요소)와 선택 대상 탭의 날짜가 일치해야 인정한다. 화면 날짜를 얻지 못하면 탭 라벨로 대체하지 않는다. N번째 회의 갱신이 30초 안에 확인되지 않으면 N−1번째 회의 로딩을 강제로 시도한 뒤 N번째 회의를 **한 번만** 다시 시도한다. N−1 회의가 시간 초과되어도 N 재시도는 수행하지만, 공급자의 명시적인 오류나 구조적 오류는 재시도하지 않는다. N=1에는 이전 회의가 없으므로 되돌리기 재시도를 하지 않으며, 되돌린 회의는 결과에 중복 추가하지 않는다. 다른 탭 선택·로딩 표시·Frame 재탐색 정책은 변경하지 않았다.
- 백엔드 브로커 후보는 기존과 동일하게 모든 회의의 검증된 `NOW` 확률 및 목표금리 구간만 포함한다. 전체 비교 열은 별도 직접 수집 진단에서만 `--output-dir`(기본 Git 무시 캐시)에 `daily/YYYY-MM-DD.json`과 `fedwatch_history.csv`로 기록한다. 같은 날 재실행 시 CSV 중복 행이 발생하지 않도록 해당 날짜의 행을 교체한다. 비교 열 결측을 0으로 보정하지 않고 부분 수집은 저장하지 않는다. 운영 DB·CSV 자동 동기화 및 외부 재배포는 활성화하지 않는다.
- 수집 프로세스 최대 720초, CME 작업 기한 최대 15분, 브로커 리스 heartbeat 10초 및 24시간 최대 4회 시작 예산은 유지한다. **일반 Chromium 렌더링은 2026-12-06 CN 실사이트에서 부분 시험했지만, 이후 30초 대기·표시 날짜 확인·단일 되돌리기 재시도 개선은 실사이트에서 재시험하지 않았다.** 이전 이력은 [2026-12-05 명세](./CME_RELAXED_BROWSER_20261205.md), [2026-12-06 실측 및 v6 변경 기록](./CME_NATIVE_BROWSER_20261206.md)을 참조한다.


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
