# Phase 2 통합 진행 기록 및 잔여 검증 목록 — 2026-12-06 KST

**2026-12-12 최신 검수:** [P2-R15 최종 검수 및 잔여 게이트](PHASE_02_FINAL_REVIEW_20261212.md)를 우선 참조한다. R14 승인 단축 검증은 통과했으며 R15 검수 수행 완료, Phase2 전체 exit는 `VALIDATION_PENDING`. 본 12/6 문서는 당시 증거와 후속 기록을 보존한다.

> **판정: 구현·격리 통합 검증은 상당 부분 진행, 전체 Phase 2 exit는 `VALIDATION_PENDING` / 운영 활성화는 공급자별 별도 승인 필요.**
> 본 문서는 2026-12-06의 작성 시작 기준 저장소 `main` HEAD `02adb81`과 그 뒤 작업 트리에 남아 있던 **CME v6 후속 변경(본 문서와 함께 커밋)**을 함께 검토해 작성한 통합 상태표이다. 특정 소스의 **실사이트 HTTP/WS 수신**, **로컬 격리 PostgreSQL E2E**, **운영 배포**, **데이터 사용 허가**, **실거래 권한**을 서로 다른 단계로 취급한다.

**2026-12-08 FedWatch 수집 경로 확정:** 사용자 요청으로 한국어 공식 포털 수집 경로를 제거하고 **CN `https://www.cmegroup.cn/fed-watch/` 단일 직접 수집**으로 구성. 현행 고정 URL, 검수 manifest, 운영 preflight, 진단 CLI 및 UI 링크 모두 CN만 사용한다. 이전 KO/CN 포털 비교·실측은 과거 조사 이력이며 운영 경로가 아니다. 중국어 별도 egress 확인과 archive 별도 fallback, 공급자 승인·운영 DB gate는 유지한다.

**2026-12-08 실제 CME CN 데이터→DB 통합 업데이트:** 기존 실사이트 8/8 회의·48 확률 구간은 SHA 고정한 채 mTLS 브로커·lease/quarantine·별도 검수·PG17 관측값·Owner 인증 API에서 실제 통합 검증 성공. 독립된 `fedwatch_import` 한정 명령으로 같은 수집물을 허용된 운영 환경에 검수 대기 상태로 제출할 수 있게 했지만, **현재 운영 .env/Market DSN/mTLS·공급자 운영 권한이 연결되지 않아 실제 운영 DB INSERT는 하지 못함**. 테스트용 승인만 격리 DB에 존재, 원본 실사이트 재호출 안 함, 24h·미래회의 제한. [증빙](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-real-capture-db-integration.md). `VALIDATION_PENDING` 유지.

**2026-12-08 CME FedWatch 직접 수집 최신 검증:** 사용자 요청에 따라 CN 공식 포털 Headless Chromium **1회만** 실사이트 진단 실행, 과거 3회의 부분 실패를 넘어 **8/8 회의 전체 추출·JSON/CSV 48개 행 성공**, 171 browser requests, `complete`·exit0. 이 테스트는 `manual_review_required`·`source_event_at=null`·비거래 유지, 운영 DB/권한·자동 스케줄러·공식 egress와 합법적 운영 승인/재배포 검증은 별도. 24h 진단 예산 1/4 사용. [근거 및 출력 파일 SHA](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-cn-live-once.md). 아래의 2026-12-06 이전 FedWatch 미성공 판정은 당시 기록으로만 해석한다.

**2026-12-08 최신 변경:** 사용자 명시 승인으로 WTI `CL=F` 및 Brent `BZ=F`의 Yahoo **WebSocket 대체 소스를 폐지**하고 Yahoo **Chart HTTP-only**로 전환. Binance 실제 개별 연결 장애 시에만 HTTP 조회, source 승인+digest-pinned URL 검증, 300초 예약/공유 circuit/비거래 source 품질 유지. 과거 WS series는 이력만 보존. 로컬 유닛·폐기 PG17/Owner API 통합 완료, 실제 운영 자동 failover 및 소스 권한·외부 배포는 미확인. 아래 12/6·12/7의 WS 관련 표/기록은 역사적 관측이며 새 운영 설계가 우선. [검증 로그](../../.ai-context/phases/phase-02/2026-12-08-yahoo-oil-http-only.md).

**2026-12-07 Yahoo 후속 검증:** 아래의 12월 6일 표는 당시 스냅샷이다. 12월 7일 23:31 KST 이후 실제 Yahoo WS **111프레임(NVDA73, QLD36, VIX2, 원유2종0)**을 수신했다. `market_hours` 정수 protobuf 필드 처리 문제를 수정한 후 NVDA/QLD 실제 WS→폐기 PostgreSQL 17 **28 관측값 저장 성공**. VIX 원본 시각은 수신보다 약 **902초 이전**이었으며 live quote 신선도 미충족, 원유 두 종목은 프레임이 없어 아직 미검증. [실제 테스트·버그 수정·재현 로그](../../.ai-context/phases/phase-02/2026-12-07-yahoo-ws-live.md). 소스 이용권·운영 인증/배포·자동 거래와 전체 Phase2 종료는 별도다.

**23:48 KST 후속 독립 진단:** Yahoo 공식 Cboe Indices **15분 지연** 정책과 실제 VIX WS **4프레임·901.234~902.360초 지연** 일치. 호스트 시각 offset ~0.55초. WTI `CL=F`와 Brent `BZ=F`는 개별 정상 WS 구독 55초씩 각각 **0프레임**, 동시 NVDA 대조 **95프레임**; 원유 WS 지원은 여전히 확인되지 않았으며 명시적 거부·영구 미지원 확정은 아니다. [증거와 안전 fallback 회귀](../../.ai-context/phases/phase-02/2026-12-07-yahoo-vix-oil-ws-probe.md).

## 1. 해석 기준 및 근거 위치

- 상위 수용 기준: [PHASE_PLAN.md §5](PHASE_PLAN.md#5-phase-2--전체-지표-및-대시보드)의 P2.1~P2.8 및 [원래 구현·이력 문서](PHASE_02_IMPLEMENTATION.md), [로컬 E2E](PHASE_02_LOCAL_E2E.md), [운영 가이드](../user-guide/PHASE2_OPERATIONS.md), [공급자 수집 정책](../indicator-collection/Indicator_Data_Sources.md).
- **구현됨**은 코드가 있음을 뜻하고, **Fixture**는 합성 네트워크/DB 입력 또는 테스트용 권한을 뜻한다. **실원본 검증**은 특정 일시의 공개 응답을 실제 수신한 증거다. **격리 E2E**는 일회용 DB/컨테이너/시험 전용 승격이 연결됨을 뜻한다. **운영 검증**은 실제 운영 인스턴스의 source/adapter grant, 전용 egress, IdP/보안, 계속 실행/복구까지 통과해야 한다.
- 각 수집기는 `source_event_at`, `received_at`, 조회일, 제공자 업데이트·체결 시각, TTL/품질을 구별한다. `quality=unknown`, `manual_review_required`, `stale`를 테스트 성공이라는 이유로 `valid`로 승격하지 않는다. 합성 HTTP 401/403/418/429는 실제 공급자의 해당 응답으로 표현하지 않는다.
- 모든 실측 수치·계약 가격은 **기록된 당시의 관측값**이다. 현재 시세나 계속 동작한다는 보증이 아니다. 재현용 옵션과 example manifest는 별도 실제 승인 없이 운영 호출을 허용하지 않는다.
- 2026-11-27~29의 48개 Phase 2 세션 기록은 `.ai-context/phases/phase-02/`를 원본으로 보존한다. 11월 29일 Session 47~51에는 FedWatch broker/격리 E2E, disposable Core·OIDC/Caddy 실물 통합 등의 증거가 있다. 12월 3~6일 작업은 이 문서의 공급자별 원본 링크와 Git 커밋으로 연결한다.

## 2. P2.1~P2.8 현황: 수행 / 남은 게이트

| 단계 | 현재 구현 및 확인된 범위 | 종료 전 남은 필수 항목 |
|---|---|---|
| **P2.1 BFF·인증** | Keycloak OIDC Code+PKCE, nonce/state, PostgreSQL 해시 세션, CSRF/Origin·권한·철회, Caddy edge와 TLS 분리. 11/29 Session 51은 **실제 폐기형 Keycloak/Caddy/HTTPS**에서 로그인·세션·HTTP/SSE·철회·재접속 테스트 통과. [Session51](../../.ai-context/phases/phase-02/2026-11-29-51.md) | 시험용 H2/임시 CA가 아닌 실제 운영 realm·client, secrets, 인증서·DNS/Ingress, RBAC 운영·교체 테스트, 배포 부하/지속성 |
| **P2.2 주식·ETF·VIX** | NVDA/QLD 볼륨 샘플러(로컬 1Hz), valuation null/재무 필드, 조정/확정봉 SMA·EMA·HIGH/LOW, Yahoo/yfinance 품질 분리. VIX는 2026/27 Cboe 달력에 따른 WS 우선/History fallback 및 격리 시험. [VIX](../indicator-collection/VIX_HYBRID_20261206.md) | Yahoo 현물/재무/장중 WS 원본 시각·진정한 1Hz/SIP·휴장 전환, 장중 `^VIX` 실프레임, 분봉/일봉/조정 정합성, 차트 데이터 완결성 |
| **P2.3 지수·거시·정책** | MEXC NAS100 REST+Protobuf, Binance QQQ REST, Nasdaq 원자산·상품 구분. 공식 Treasury 3M/2Y/5Y/10Y/30Y 실제 XML→격리 PG17/API E2E; Yahoo NQ=F 지연, 기타 중앙은행·BEA/Census/BLS/FRED 계약/파서·작업 경계. [MEXC](../indicator-collection/MEXC_NAS100_LIVE_20261206.md), [QQQ](../indicator-collection/BINANCE_QQQ_LIVE_20261206.md), [Treasury](../indicator-collection/TREASURY_LIVE_DB_E2E_20261205.md) | 지속 시장 운영, 상품별 세션/지연·데이터 약관 검수, 실제 API 키·공식 발표 시각/수정·PIT, 유료 CME 지수와의 혼동 금지. 2년 Toss/일별 Treasury 명확히 구별 |
| **P2.4 공시·일정·만기** | 공시/경제 calendar 이벤트·revision·first_seen/PIT, SEC Atom 후보, 가이던스 범위·회계 기준, 미국 표준 분기 만기 규칙과 검수 거래일에 따른 보정, 4종 상품 YES/NO/UNKNOWN | 실원본 8-K Exhibit·IR 전수 파싱/운영 검수, 거래소/OCC/CME/Cboe/Options 별 실제 계약·시간·휴장 확인, 사용자 데이터 라이선스 |
| **P2.5 격리 수집·권한** | 별도 scraper, mTLS broker/worker, source+adapter grant, 원본 후보 quarantine·독립 검수/승격, lease/fencing/nonce/승격 멱등성, private network/egress/profile, source별 circuit. CN FedWatch는 v6 일반 Chromium으로 DOM 탐색(아래 §4). [운영](../user-guide/PHASE2_OPERATIONS.md) | 실운영 사설 DNS/egress/브라우저 subresource 격리 및 TLS 자격증명 로테이션, 장기 scheduler·복구, 소스별 이용 조건·수집 주기, 보안과 실제 공급자 일치 증거 |
| **P2.6 심리·산업·공급자** | CNN 고정 JSON, PizzINT API, SEIBro 15-scope, Toss 2Y, DRAM 2종, CME 직접+archive 분리. 일부 실제 사이트→격리 DB→인증 API까지 검증. 구체적 차이는 §3~§4. | 각 원본 데이터 권한·기한, 실제 운영 권한과 독립 승인, 24시간/다일 수집·장애·재기동, CME 공식 직접 수집 완결, DRAM 원본 단위 증명 |
| **P2.7 Dashboard** | React Router/Query/Zustand, dark layout, 카드/상세/품질·출처/차트, 롱숏 비율, BTC Spot·Futures 구분. 최근 NAS100 REST/Protobuf 및 QQQ 별도 카드, 인증 API source selection 표시 | 전체 원본에 대한 실제 차트·거래량·기술지표 연결, 모바일/접근성·렌더링 성능·시각 회귀, 미수집/지연/UNKNOWN 표시의 실제 화면 확인 |
| **P2.8 실시간 화면** | DB snapshot/SSE ready-buffer-replay-gap-resync/heartbeat, 권한 폐기/재연결, disposable PostgreSQL/HTTPS 경계 및 UI fixture E2E | 실제 장시간 SSE/다중 세션, source별 갱신과 대시보드 동기화, overflow/backpressure/복구 부하, 운영 권한·비밀 관리 |

> 위 표는 초기 구현 문서에 남아 있는 **과거 상태표를 최신 상태로 덮어 쓰는 해석**이다. 예컨대 초기 문서의 “mTLS 503”, “SSE fixture-only”, “Phase 3 미착수”는 당시 이력이고 현재 사실이 아니다. Phase 3은 별도 [IN_PROGRESS 기록](PHASE_03_IMPLEMENTATION.md) 참조.

## 3. 수집 대상별 실측·격리 E2E·남은 일 (2026-12-03~06)

| 소스/범위 | 실제 확인된 진전과 검증 단계 | **남은 범위** / 원본 기록 |
|---|---|---|
| **Binance Spot BTCUSDT** | 실제 WS 메시지, raw trade ID 기반 recent/historical REST gap 복구, Linux non-root→일회용 PG17→인증 API, 정상 종료·재기동 **44→95건, gap/중복 0**. 최초 Windows 시각 오류는 동기화 후 별도 검증. | 장기 WS·EC2 chrony/egress/RDS·운영 grant 검증. [Spot](../indicator-collection/BINANCE_SPOT_LIVE_DB_20261205.md) · `9baf96e`, `72ea477` |
| **Binance 금·은·구리 연동 영구선물** | 별도 세 계약 실제 WS→Linux PG17→인증 API 및 체크포인트 복구, 최종 **67건**, 중간 REST 누락 복구 **10건**(금 7, 은 3; 구리는 미발생). 현물 금속/COMEX와 다름. | 24h 부하·운영 네트워크/권한, 강제 장애·긴 gap. [Metals](../indicator-collection/BINANCE_METALS_LIVE_DB_20261205.md) · `fb57424` |
| **Binance CLUSDT/BZUSDT 원유** | 둘은 독립 USDT 영구선물 스냅샷 수집(완전 trade ledger 아님). 실제 Linux WebSocket→PG17→인증 API, 원본 이벤트 timestamp·종료 처리 검증. | 실제 Yahoo fallback 및 자연스러운 세션 전환, 24h 운전·운영 인프라. [Oil](../indicator-collection/BINANCE_OIL_LIVE_DB_20261205.md) · `3df73fe` |
| **Binance 6종 × 롱/숏 4종 = 24 series** | 실제 `/futures/data/` REST **24/24 HTTP 200** 및 **48개** 정규화 관측; Linux scheduler/PG17/API·재기동/circuit. 18 healthy, **6 taker stale** — TTL을 임의 확장하지 않음. Position/Account/Taker 의미 분리. | 공급자 publication lag·운영 5분 cadence·실데이터 장기 추세; 계정 비율의 실시간 WS를 발명하지 않음. [Ratios](../indicator-collection/BINANCE_RATIOS_LIVE_DB_20261205.md) · `551c70d` |
| **Binance QQQUSDT** | QQQ ETF 연동 USDT 영구선물 REST 300초 수집기, 실제 exchangeInfo+ticker, 별도 WS `aggTrade` **14건은 진단만**, Linux/DB·대시보드 카드 검증. ETF 현물/NDX/CME NQ 아님. | WS ledger 운영 수집은 미구현; 실제 EC2/RDS/권한·지속 스케줄 확인. [QQQ](../indicator-collection/BINANCE_QQQ_LIVE_20261206.md) · `ecc411b` |
| **MEXC NAS100_USDT** | 전용 REST 및 **Protobuf WS**(12/01 전환 대응) 실수신, 실제 PostgreSQL + 인증 조회, Linux 종료/재시작 검증, REST·WS 카드 분리. CME NQ의 원시 실시간 지수로 해석 금지. | source session/live_verified 계속 미확정, 장기 갱신·권한/EC2 운영 검증. [NAS100](../indicator-collection/MEXC_NAS100_LIVE_20261206.md) · `2c90c70`, `0be83ad` |
| **미국 Treasury 공식 5만기** | 공식 월별 yield XML 실수신, **5종 × 3일 = 15건**, 일회용 PG17·별도 권한·인증 API. 2Y의 일별 fallback과 Toss의 15분 표시값은 혼합하지 않음; 원본 정확 시간 미제공 시 null. | 운영 전용 egress/지속 daemon, 월초 데이터 미발행 시의 경계·source permission. [Treasury](../indicator-collection/TREASURY_LIVE_DB_E2E_20261205.md) · `30451e5` |
| **Toss 미국 2년물** | 실제 공개 UI에서 **4.80%** 추출, 표준 GTM iframe 및 browser request-fence 보정; 실원본 후보를 **추후 오프라인 재생**하여 mTLS broker→PG17→독립 검수→인증 API E2E. 원본 시각 null 유지; 테스트용 거래 권한은 운영 grant가 아님. | 실제 수집과 DB 재생을 **동일 실시간 E2E로 오기 금지**, 승인된 운영 격리와 장기 주기 필요. [Toss](../indicator-collection/TOSS_2Y_LIVE_DB_E2E_20261205.md) · `8493ea8`, `3616e95` |
| **SEIBro 미국 TOP50** | WebSquare 가시 UI **15/15 scope, 750/750행**; 별도 제한 CONNECT egress→일회용 PG17에 15개 스냅샷/750행, 일일 재예약 not_due, 조회 기준 구분. | 운영 grant/스케줄러와 보안 네트워크·장기 수집 및 제공자 이용권. [실사이트](../indicator-collection/SEIBRO_LIVE_15_SCOPE_20261204.md), [DB](../indicator-collection/SEIBRO_LOCAL_LIVE_DB_E2E_20261205.md) · `446a4f3` |
| **DRAMeXchange DDR5 UDIMM/RDIMM Module** | 공개 HTML 실제 두 행/원본 갱신시각(11/23 GMT+8) 파서, 최초 quarantine-only. 이후 **사용자 구성 USD/module**(실원본 단위 증거 아님) 매핑 v2, 독립 검수·승격·PG17/API 격리 E2E; 자동거래 금지. | 원본 단위/권한, 새 갱신 시각·반복 일일 운영 검증. [원본 격리](../indicator-collection/DRAM_LIVE_QUARANTINE_20261205.md), [USD 설정](../indicator-collection/DRAM_USD_PROMOTION_20261206.md) · `5719988`, `fbf71c3` |
| **CNN Fear & Greed** | 지정 `production.dataviz.cnn.io/index/fearandgreed/graphdata` **JSON만**. 정적 HTTP는 실제 **418**, DynamicFetcher는 **200**, 실제 JSON→parser→독립 시험 승인→PG17 관측 1건/그래프 2,524건→인증 API. 418 circuit은 격리 시험에서 **주입**. | 실제 운영 egress/source grant·연속 수집·차단 정책. 현재 CNN은 DynamicFetcher→전송 실패에 한한 Stealthy; HTTP 418 우회 금지. [CNN](../indicator-collection/CNN_JSON_LIVE_CHECK_20261204.md) · `2222243`, `d633ea0` |
| **PizzINT DOUGHCON** | 공개 `/api/dashboard-data`의 지정 JSON만, 실제 `Fetcher.get` **200**/DOUGHCON 5/타임스탬프, 기존 DB/전용 5분 스케줄 구조. Scrapling GET→조건부 Dynamic→조건부 Stealthy 분기 구현, 성공 시 후속 단계 미호출. | 운영 DB·브라우저 egress/전용 이미지 허가, 장기 운영/약관 검수. 정보/교육용, 거래 판단 금지. [PizzINT](../indicator-collection/PIZZINT_SCRAPLING_LIVE_CHECK_20261204.md) |
| **Yahoo `^VIX`** | Calendar-aware WS 우선·History Chart fallback, Cboe 2026/27 세션/휴장/DST, 실제 휴장 Chart→Linux 일회용 DB/API 검증. Quote Summary의 실제 **401**을 확인하여 해당 fallback 제거. | 실제 **장중 WS 체결/지연·전환/다일 운전** 미확인, 공급원 권한/운영 격리 필요. [VIX](../indicator-collection/VIX_HYBRID_20261206.md) · `595c7c9` |
| **Yahoo WTI/Brent `CL=F`/`BZ=F`** | **2026-12-08 현재 Chart HTTP-only**. Binance 실제 연결 장애 후에만 원본 USD/bbl·비거래·STALE/UNKNOWN 보조 시세. 실제 과거 Chart 응답 2종, 별도 History series, 격리 PG17 검증. | 실제 운영 장애 자동 전환/공급자 승인 및 지연·상품 월/정산 검증. Yahoo oil WS는 폐지. [Oil hybrid](../indicator-collection/YAHOO_OIL_HYBRID_20261206.md) · [최신 로그](../../.ai-context/phases/phase-02/2026-12-08-yahoo-oil-http-only.md) |
| **CME FedWatch 공식 직접 수집** | 12/05 KO/CN 공개 부모·QuikStrike iframe 발견. 12/06 CN 실제 브라우저에서 위젯 렌더링/표시 확률표 성공, **3회 처리 후 4번째 회의 갱신 판정 실패**. 미완결 전부 저장 거부. 이후 v6 개선은 **오프라인만 검증**(§4). | 날짜·탭 갱신의 **전 회의 실측**, 공급자 이용 조건/운영 egress 검증, 실사이트 DB/E2E 미완료. [포털 결과](../indicator-collection/CME_LIVE_DUAL_PORTAL_20261205.md), [v6 작업](../indicator-collection/CME_NATIVE_BROWSER_20261206.md) |
| **CME 제3자 GitHub Archive** | 12/05 실제 history CSV·daily JSON HTTP 200, **8회의·50구간 확률 일치**, archive→mTLS worker→PG17 quarantine→독립 승격→BFF 200; 실패 시 합성 429. 공식 직접 수집과 원장 분리. | 공식 CME 직접 원본 일치·재배포/거래 권한과 실제 운영 지속 수집 미입증. [Archive E2E](../indicator-collection/CME_ARCHIVE_LIVE_DB_E2E_20261205.md) · `164e506` |
| **그 밖의 공개/공식 지표** | BOJ·BoE·ECB·FRED/BEA/Census/BLS, SEC/일정 및 Yahoo 일부 일반 시세는 개별 파서·승인형 시계열/fixture 및 부분 실제 조회 기록. [지표 전체](../indicator-collection/Indicator_Data_Sources.md), [프로바이더 설정](../user-guide/PROVIDER_SETUP.md) | 별도 실원본 키·사용 허가·정확 발표/수정시각·등록/운영 grant·장기 검증. 이 표의 실측 완료 소스와 동일한 검증 수준으로 간주하지 않음 |

**Scrapling 선택 정책:** 일반 고정 GET은 Fetcher→전송 오류일 때 Dynamic→전송 오류일 때 Stealthy, CNN만 Dynamic→조건부 Stealthy. Toss/SEIBro의 정적 단계는 화면 데이터 취득이 아닌 로더 확인. 권한 없는 전송 전환/HTTP 거부·스키마·리디렉션 오류 우회 없음. 전용 프로토콜(WS, API, CME 양방향 iframe 등)에 공통 체인을 무조건 적용하지 않는다. [정확한 소스별 매트릭스](../indicator-collection/SCRAPLING_FALLBACK_SCOPE_20261204.md).

## 4. CME FedWatch v6: 기존 작업 트리 변경과 이번 커밋 범위

### 4.1 변경 전 상태와 요구사항 변경

1. 과거 직접 Chromium v6에서는 CDP Guard/경로·리소스 네트워크 차단과 500개 요청 상한이 있었음. 12/05 실측에서 **66 요청 시도 중 57개 로컬 차단**, QuikStrike 확률표 미출현/180초 초과. HTTP 403/429를 직접 관찰한 것은 아님.
2. 공개 참고 프로젝트 `zuowood1234/cme-fedwatch-tracker`와 동작 비교 후, **동일 User-Agent(Mac/Chrome 131)** 및 Playwright Chromium **기본 sandbox 설정**, 1920×1080 컨텍스트, 브라우저 본연의 redirect/session/cookie 사용. CDP Guard·앱 레벨 route/POST/subresource intercept, 자체 DNS host-resolver 조작, 500/550회 브라우저 요청 상한 제거. **외부 운영 egress 방화벽·권한 자체를 제거한 것이 아니며**, 정상 Chromium을 사설망 전체에 무제한 연결해 운영하지 않는다.
3. 공개 부모 `DOMContentLoaded` 최대 60초, 모든 Frame 5초 주기 검사, `EASE`·본문 500자 초과·회의 링크 조건, 렌더링 상한 180초. Frame 탐색은 전체를 수행하지만 파싱하기 전 QuikStrike 출처 검증을 유지. 동적 회의 링크(1~24)·기본 **headless**·기존 `nth(index)` DOM 클릭을 유지. **Headed로 자동 변경하지 않는다.**
4. `Target Rate (bps)` 헤더만으로 가시 확률표를 찾도록 완화(별도 `PROBABILITY` 헤더 필수 아님), 중국어·영어·숫자 날짜, 현재 NOW 분포 필수 합계·연속 구간 검증. 1 DAY/1 WEEK/1 MONTH·계약·가격·요약 보존. 모든 회의가 통과한 경우에만 로컬 tracker 형식 일별 JSON/동일 날짜 중복 제거 history CSV 생성. 운영 브로커 DB/검수·거래 권한은 그대로 유지.
5. 이후 요청대로 탭 대기 **12초→30초**. 회의 완료 판정은 실제로 표시된 `Meeting Date` 정보 또는 **가시** `#date`의 날짜에서만 취득하며, 둘 다 있으면 일치 필수. 대상 탭 라벨을 화면 날짜 대신 사용하는 fallback 제거. `N>1`에서 **30초 내 갱신 미확인** 시 `N−1` 탭을 강제로 클릭해 복귀 시도한 후 `N`을 **1회만 다시 클릭**. 앞 탭 복귀가 단순 시간 초과여도 `N` 재시도 수행; 공급자 명시적 오류/다른 SchemaChanged는 재시도하지 않음. 복귀 데이터 중복 추가 없음; `N=1` 복귀 불가. 실패 1회에 원래 시도+되돌리기+재시도를 합쳐 **최대 약 90초**의 회의 대기가 생길 수 있으나, 전체 worker/deadline 제한은 그대로 적용한다. **탭 인덱스→날짜 재탐색, 로딩 요소 scope 변경, iframe 재발견은 사용자 지시에 따라 미적용.**

### 4.2 단 한 번의 최종 CN 실사이트 시도 (후속 개선 적용 *전*)

| 진단값 | 실제 관찰 |
|---|---|
| 실행 시점 | **2026-12-06 09:52:35.844126 UTC** / 18:52:35 KST, CN, headless |
| 시작 정책 | 24h rolling 최대 4회 중 **당시 4/4** 사용, 자동 재시도 없음; 당시 남은 0회는 **시점 한정 값** |
| 브라우저 | 요청 163건, 자체 인터셉션 0, 부모 및 QuikStrike 화면 진입 |
| 렌더링 | `EASE=1`, 확률표 표시 `probability_table_visible=1` |
| 루프 | `completed_meetings=3` 뒤 **4번째 회의** 갱신 시도에서 `SchemaChanged: FedWatch selected meeting did not update` |
| requestfailed | `other:media:ERR_ABORTED=2`, `other:script:ERR_NAME_NOT_RESOLVED=2`, 기타 script 실패 4; 실패 원인으로 확정되지 않음 |
| checkpoint | `meeting_extraction`, `flow_phase=ready`; 완결 JSON/CSV 및 운영 DB 작성 **없음** |

**정확성 경고:** 그 당시의 구 파서에는 화면 날짜가 없으면 탭 라벨을 대신 사용하는 경로가 있었기 때문에, `completed_meetings=3`은 **3개 루프가 완료됐다는 뜻**이지 3개의 서로 다른 실제 화면 날짜가 독립적으로 확인됐다는 뜻은 아니다. Postback 실패·시간 초과·페이지 날짜 식별 실패 중 어느 것이 4번째의 원인인지는 판명되지 않았다. 30초/날짜 분리/복귀 재시도는 **이 실사이트 시도 뒤**에 적용했으며 새 실측 증거가 없다.

### 4.3 수정 파일·오프라인 검증

| 파일 | 변경된 계약 |
|---|---|
| `apps/scraper/src/autoaxe_scraper/fedwatch_native.py` | 기본 Chromium·프레임/링크 탐색·브라우저 진단, 30초 날짜 검증 및 단일 N−1→N 복구 |
| `apps/scraper/src/autoaxe_scraper/fedwatch_reference.py` **신규** | 공개 참고 형식에 독립적으로 맞춘 보조 parser/실제 표시 날짜/분포·요약 검증/일별 JSON·CSV |
| `apps/scraper/src/autoaxe_scraper/fedwatch_browser.py` | v6 분기에서만 기존 Fence 사전 DNS 검사 대신 Native Chromium 진입. v5 이하 정책 유지 |
| `apps/scraper/src/autoaxe_scraper/reviewed_dom.py` | v6에만 `meeting_date_format=auto`, 빈 `meeting_targets` 동적 탐색 허용 |
| `apps/scraper/tests/test_fedwatch_native.py` | 가상 HTTPS browser, 리다이렉트/쿠키·동적 회의·가상 오류, rollback 성공/실패·N−1 시간 초과 후 N 시도·화면 날짜 누락 |
| `apps/scraper/tests/test_fedwatch_reference.py` **신규** | 영/중 날짜·분포/비교·요약·검수·JSON/CSV, 탭 라벨 fallback 금지 및 표시 날짜 충돌 |
| `scripts/fedwatch_live_capture.py` | 단발 옵트인, 선택 `--headed`, 진단 카운트, 완결 성공 시 **로컬** daily/CSV; 자동 재시도·운영 쓰기 없음 |
| `docs/examples/fedwatch-v6.contract.example.json` | v6 느슨한 selector/동적 meeting 샘플. 빈 `frame_url`/승인 없는 예제는 운영 manifest 아님 |
| `docs/indicator-collection/CME_FedWatch.md`, `CME_NATIVE_BROWSER_20261206.md` **신규** | 사용자 결정·과거/이번 실측·기술/보안 경계·재현 및 미완료 기록 |

**현재 로컬 검증 기록:** CME 파서+브라우저 오프라인 **36 passed** (추가 N−1 시간 초과 예외 테스트 직전), 그 후 전체 scraper **288 passed / 2 skipped**. 이후 1초로 축소한 **테스트 전용** POST/DOM 타이밍이 전체 실행에서 불안정해 CME scoped rerun **36 passed / 1 failed**(`retry_once`에서 회의 2로 돌아가는 추가 POST) 발생했다. Fixture의 복구 테스트 대기만 **3초**로 늘린 다음 재시도 관련 **4 passed / 16 deselected**, 이어서 **최신 CME 전체 37 passed (106.14초)**를 다시 확인했다. **운영 30초 설정 불변**. 최신 Ruff 성공, mypy **18 scraper source files** 성공, `git diff --check` 성공. 288개 전체 scraper 실행은 마지막 테스트 전용 대기 수정 이전 증거이며 최종 수정 후 재실행 범위는 CME 37개다. Playwright teardown `TargetClosedError`/pending task 경고와 Python lxml deprecation warning은 남아 있다. 이 테스트들은 **실 CME endpoint를 호출하지 않는 loopback/fixture**다.

## 5. 단계별 수용 증거와 남은 위험

| 검증 수준 | 현재 사실 | 아직 증명하지 못한 것 |
|---|---|---|
| 계약·정적/파서 테스트 | Phase1/2 registry, source-specific 타입·품질·차단 로직과 최근 CME fixture 테스트 다수 통과 | 공급자의 임의 실변경, 실제 사용 허가 |
| 실제 외부 데이터 수신 | §3 목록의 각 소스는 해당 기록에 명시된 날짜·범위에서 실제 수신 증거 확보 | 장시간 안정성, 실제 사용자 권한의 수집/재배포 허용, 모든 종목/세션 커버리지 |
| 실제 원본→격리 DB/API | Binance Spot/Metals/Oil/Ratios, MEXC, QQQ, Treasury, CNN, SEIBro, DRAM, archive 등 **각각의 보고서에 한정된** 방식으로 검증. Toss는 **실원본 후보 offline replay**, CME 직접은 **미완료** | 하나의 운영 PostgreSQL에 모든 provider를 상시 함께 활성화한 검증 |
| 인증·보안·배포 | 일회용 Keycloak·Caddy·HTTPS, mTLS broker·PG17, 일부 source별 제한 egress와 Docker Linux 검증 | 최종 EC2/RDS/Keycloak/Caddy·공용/private DNS, secret/CA rotation, 운영 권한·백업·대규모 접속 |
| 사용자 화면 | fixture/API 기반 카드·상세/로그인·SSE E2E 및 새 지수 카드 검증 | 모든 source의 실제 End-to-End 대시보드 시각화·성능/장시간 SSE |
| 거래·재배포 | Source/adapter permission, 세션 권한·거래/저장/재배포 분리와 DRY_RUN/의도적 차단 유지 | 실제 주문 SDK, 실계좌, 외부 MCP 및 제3자 재배포는 **이번 Phase 2 수용 대상 아님** |

## 6. 우선 남겨야 할 작업 (Phase 3 선행과 독립 가능)

1. **CME 직접 공식 분포**: 현재 보존된 24h 예약 이력을 확인하고 별도 명시적 승인 아래에서만 재실측. 날짜 표시, 재시도, 모든 회의 구분, 최종 완결 데이터와 postback의 실제 대응 확인. 새 코드의 **정확한 화면 날짜가 없는 실제 레이아웃**은 실패할 수 있으므로 첫 실측 성공을 전제하지 말 것. Archive는 공식의 실데이터 성공 증거로 대체 불가.
2. **거래 시간·시각**: EC2 chrony/NTP와 거래소 원본 시각의 편차, `^VIX` 장중 WS와 Yahoo WTI/Brent 실제 선택 전환, provider 휴장·수집 없음·TTL/UNKNOWN, DRAM 실제 단위·갱신 시간.
3. **공식/승인형 공급자별 권한**: CNN·SEIBro·Toss·DRAM·PizzINT·CME·Yahoo·Binance/MEXC·Treasury 및 경제/SEC source/adapter grant, 저장/개인 활용/재배포 사용 조건을 **각각** 검토하고 기록. 테스트용 임시 grants는 운영에서 재사용 금지.
4. **실운영 Core 보안**: 폐기형이 아닌 실제 OIDC realm·HTTPS/mTLS·secret provisioning/rotation, DNS private-IP/redirect/subresource egress, 실제 host·DB/role·migration·시계, 인증/SSE/lease revoke/복구.
5. **운영 soak 및 UI**: 전체 source 스케줄러 충돌/재기동/429·403/서킷/중복 예약·장기 데이터 적재, 실제 데이터 연결 캔들·거래량·SMA/EMA·동적 카드, SSE 다중 사용자/부하/모바일 시각 검수.
6. **검증 이력 불변성**: 날짜별 source/time, HTTP·WS/fixture 구분, 제공자 오류와 합성 주입, 원본 검수 상태, 일회용 DB 및 운영 DB 분리 유지. 다음 상태 업데이트에서는 새로운 실제 증거가 있을 때만 `VALIDATION_PENDING`을 바꿀 것.

**Phase 3 우선 개발은 가능하다.** 그러나 이는 Phase 2의 공급자/운영 검증을 자동 완료로 변경하지 않는다. [Phase 3 진행 기록](PHASE_03_IMPLEMENTATION.md)의 DRY_RUN/intent-only/주문 차단과 별개이다.

## 7. 추적·재현 링크

- [Phase 2 과거 실행 기록](PHASE_02_IMPLEMENTATION.md), [로컬 Browser/DB E2E](PHASE_02_LOCAL_E2E.md), [상용 운영 절차(권한 선행)](../user-guide/PHASE2_OPERATIONS.md), [문제별 기록](../troubleshooting/phase-02.md).
- [2026-12-04 Scrapling 적용 매트릭스](../indicator-collection/SCRAPLING_FALLBACK_SCOPE_20261204.md), [CNN](../indicator-collection/CNN_JSON_LIVE_CHECK_20261204.md), [SEIBro](../indicator-collection/SEIBRO_LIVE_15_SCOPE_20261204.md), [PizzINT](../indicator-collection/PIZZINT_SCRAPLING_LIVE_CHECK_20261204.md).
- [2026-12-05 공급자 원본/격리 DB 기록 목록](../indicator-collection/README.md): Binance Spot·금속·원유·롱숏, Treasury, Toss, DRAM, CME archive, SEIBro, CME 공식 포털.
- [2026-12-06 공급자 기록](../indicator-collection/MEXC_NAS100_LIVE_20261206.md), [QQQ](../indicator-collection/BINANCE_QQQ_LIVE_20261206.md), [VIX](../indicator-collection/VIX_HYBRID_20261206.md), [Yahoo Oil](../indicator-collection/YAHOO_OIL_HYBRID_20261206.md), [DRAM USD](../indicator-collection/DRAM_USD_PROMOTION_20261206.md), [CME v6](../indicator-collection/CME_NATIVE_BROWSER_20261206.md).
- 별도 실제 실행이 필요하면 직접 `--execute`를 시행하기 전에 provider별 grant/egress/24h 예산을 확인한다. 이 통합 기록 작성·검증 자체는 **외부 실사이트를 호출하지 않는다**.
