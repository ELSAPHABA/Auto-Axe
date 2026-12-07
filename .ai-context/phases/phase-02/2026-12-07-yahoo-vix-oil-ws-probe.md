# Phase 2 — 2026-12-07 Yahoo ^VIX 지연·원유 WS 지원 실측 (정규장)

## METADATA / USER REQUEST

- 사용자: "VIX의 약 902초 시각 차이 조사, 원유 선물 WebSocket 지원 확인을 진행해 주세요." 직전 [실제 주식 WS→PG17 검증](2026-12-07-yahoo-ws-live.md) 후속. 현재 프로젝트는 개인·비상업적·비영리 연구용이라는 사용자 정책을 유지하되, 기술적 연결 허용과 Yahoo 데이터 이용권·운영 승인 여부는 별개.
- 시작 checkout clean local `main fad3797b0d171d2df0ccb8a51f0ee264106abae1` (origin/main보다 6 commit 앞섬). Asia/Seoul; 첫 시험 전 2026-12-07 23:47 KST, 실제 시험 **23:48:52–23:49:49 KST**, 미국 정규장/원유 정상 거래시간 구간. Phase2 `VALIDATION_PENDING`, Phase3 `IN_PROGRESS`.
- 범위: Yahoo `wss://streamer.finance.yahoo.com/?version=2`의 **^VIX, CL=F, BZ=F 별도 WebSocket**, NVDA 대조군. 고정 `yfinance 1.8.0`, `websockets 16.1.1`; 원본 payload/가격/DB 저장 없이 통계만 수집. 공급자 재접속, 프록시, HTTP 우회, OS 시간 변경, 실거래/브로커, 운영 활성화, 원격 Push 없음.

## VERIFIED EXTERNAL DELAY POLICY

- Yahoo Finance 공식 제공자·지연 안내: https://help.yahoo.com/kb/finance/article-exchanges-data-delays-sln2310.html 및 https://help.yahoo.com/kb/yahoo-finance-plus/partnerships-sln2310.html 의 **United States / Cboe Indices / 15 min / ICE Data Services**. 이는 `^VIX`에 관측된 약 900초의 공급자 시세 지연과 합치. Yahoo WebSocket 주소가 "live"라는 이유만으로 모든 지수가 실시간인 것은 아니다.
- Cboe 실시간 지수는 별도 Cboe Global Indices Feed 상품으로 제공: https://www.cboe.com/data/global-indices-feed/ . Yahoo 지연 Quote와 Cboe 공식 실시간 Feed를 동일시하거나 공식 사이트의 자동 추출 금지 고지를 우회하지 않는다.
- Yahoo 페이지 `BZ=F` 자체는 NY Mercantile "Delayed Quote • USD"로 표시됨: https://finance.yahoo.com/quote/BZ%3DF/ . 심볼의 Yahoo Finance **웹페이지 존재**는 streamer WebSocket의 종목별 메시지 지원 보장이 아니다. Yahoo 일반 CME 선물 지연 안내도 참조하되 실제 WS 0건으로 지연 값을 추정하지 않는다.

## OBSERVED HOST CLOCK

- `w32tm /query /status` → Windows Time Service not started (`0x80070426`).
- `w32tm /stripchart /computer:time.windows.com /dataonly /samples:3`는 시스템 시각을 바꾸지 않는 읽기 전용 확인: `+0.5600106s`, `+0.5574606s`, `+0.5461645s` (23:47:48–52 KST). 오프셋 절댓값 약 0.55초로 Yahoo `^VIX` **901–902초** 지연을 설명할 수 없다. 이는 한 서버와의 간이 비교이지 교정 완료나 모든 시각 정확도 보증이 아니다.

## REAL WS, ONE-SHOT BOUNDED TEST

- 재현 가능한 독립 도구: `scripts/phase2_yahoo_ws_probe.py`. 명시적 `--allow-live-yahoo`, 1–4개 허용 종목 allowlist, `--seconds 1..60`, 라이브 호출 전 pinned yfinance1.8.0 검사. per-symbol **한 독립 연결**, TLS WebSocket, no redirects/proxies/compression/retries/HTTP, <=64kB/frame, max_queue8, bounded handshake/recv/heartbeat. stdout에는 종목·개수·비밀 없는 timestamp·시각 차이·시장코드·데이터형 및 실패 유형만 출력. 원본 가격·payload/비밀 저장 없음. 이번 실행:

```powershell
apps/backend/.venv/Scripts/python.exe scripts/phase2_yahoo_ws_probe.py --allow-live-yahoo --symbols '^VIX' 'CL=F' 'BZ=F' 'NVDA' --seconds 55
```

| 구독 | 연결 | 실제 frames | 유효 protobuf | 고유 provider 시각 | source→receipt 연령 |
|---|---|---:|---:|---:|---|
| `^VIX` | completed | **4** | 4 | **4** | **901.234/901.601/902.360 s** (min/median/max) |
| `CL=F` | completed | **0** | 0 | 0 | N/A |
| `BZ=F` | completed | **0** | 0 | 0 | N/A |
| `NVDA` (control) | completed | **95** | 95 | **54** | **0.158/0.636/1.830 s** (min/median/max) |

- `^VIX` 수신 프레임의 첫 provider 시각 `2026-12-07T14:34:01Z`, 마지막 `14:34:46Z` = 45초 증가, 15초 단위의 유효 업데이트. 네 프레임 모두 `market_hours` code `1`, 동일 가격/공식 지수인지의 교차 검증 없이 정확한 원본 시각만 확인. 수신 시작 `14:48:52.603Z`~끝 `14:49:48.848Z` 대비 지속적 약 15분 지연. 이는 단순히 마지막 오래된 Quote를 반복 보내는 freeze 현상이 아니다.
- `CL=F`와 `BZ=F`는 **각자 정상 완료된 독립 구독 55초 동안 0 frames**. 같은 날 23:31 KST의 5종 동시 구독 35초에서도 각 0. NVDA 대조군 95프레임 성공으로 로컬 WS 연결/디코더 전체 실패는 배제. 그러나 조용한 소켓은 심볼 명시적 거부도, 영구적 미지원 확정도 아니다. 해당 구간에서 Yahoo streamer 원유 시세의 **실제 제공이 확인되지 않았다**는 판정만 가능하다.
- 종료 시 Windows asyncio Proactor `WinError 10022` 비치명 소켓 종료 callback 로그 재발, 자체 오류 원인 미확정. 프로브 CLI exit0, 네 세션 모두 `completed`, handshake HTTP error 없음. 오류를 Yahoo 시세 지연이나 심볼 미수신의 원인으로 단정하지 않는다.

## APPLICATION IMPACT / TESTS

- VIX의 기존 **10초 원본 TTL**은 유지해야 하며, 15분 뒤늦게 유통되는 `^VIX`는 `VIX_YAHOO_WS`가 프레임을 받아도 **Quality.STALE**, 활성 조건 평가용 정상 fresh가 아님. `apps/backend/tests/test_phase2_vix_refresh.py`에 902초 지연을 정상 fresh로 오분류하지 않는 테스트 추가. 15분을 TTL10으로 연장하거나 받은 시간을 source timestamp로 위조하지 않는다.
- 원유 fallback은 `apps/backend/src/autoaxe/application/oil_fallback.py`의 `_consume`가 WS **0 frame**이면 `quiet_bounded_session` 건강 상태를 기록하고 selection을 None으로 처리. 명시 승인된 `history_contract`가 있는 경우에만 `chart_fallback`으로 전환함. **실제 WS에서 WTI/Brent 시세가 수신됐다는 거짓 확정은 금지**. `test_oil_fallback.py`에 WTI/Brent별 **합성 primary 연결 실패 → 조용한 Yahoo WS → 별도 승인된 Chart History 저장**, WS 유효 Quote 0 보장 회귀 추가. 이것은 합성 fallback 경계 검증이며 실제 Yahoo HTTP 수집/DB 적재가 아니다.
- 기존 Yahoo History HTTP 경로의 별도 승인 manifest·SHA256·source circuit·5분 reservation·비거래 속성, 주 소스 Binance 우선, 주가 및 VIX와 원유 USD/bbl의 instrument 구분은 변경하지 않음. 원유 streamer WS 긍정 확인 전까지 운영상 **실제 확보된 백업 가격으로 간주 불가**.
- 실행 검증: `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_phase2_vix_refresh.py apps/backend/tests/test_oil_fallback.py -q --tb=short` → **29 passed / 2.34s**. probe 사전 스크립트 Ruff check/format 통과, `--allow-live-yahoo` 누락, 허용되지 않은 종목, 61초 지정은 모두 **exit 2**, 네트워크 전 차단.
- 전체 수정 트리 회귀: `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests -q -m 'not integration' --tb=short` → **661 passed / 60 deselected / 2 dependency warnings / 35.82s / exit 0**. Ruff check source/tests/migrations/new probe 통과, Ruff format **375 files already formatted**, mypy **178 source files**, schema `contract schemas checked`, probe `py_compile` 성공. `60 deselected`는 미실행 통합시험으로, 실제 VIX/원유 PostgreSQL E2E 통과를 의미하지 않음.

## DOCKER / GIT EXIT

- Session 76 안전 점검: `docker ps -a` **16개** 기존 컨테이너(2 실행 `autoaxe-seibro-egress-proxy`/`anisette`, 14 중지); 14개는 DockVue, Auto-Axe 기존 개발 PG 및 사용자 다른 프로젝트/재사용 리소스로 모두 보존. `docker image ls -q` 고유 이미지 **58개**, dangling **0개**. 이 세션은 테스트용 Docker 컨테이너/이미지를 새로 만들지 않음. 전수 조사 후 `docker image prune --force` → **0B**, 이후 컨테이너16(실행2), 이미지58, dangling0 유지. `docker image prune -a`, 기존 컨테이너/볼륨/이미지 삭제 없음.
- 변경: 무저장·명시 허용형 독립 WS 진단 스크립트, VIX TTL·원유 quiet→approved History 합성 회귀 3건, Phase2 문서/기술 인계. 이 세션에서 운영 수집기/시장 DB·권한·거래·브로커·원격 Push 변경 없음. 정확한 최종 로컬 commit과 clean 상태는 Git으로 검증.

## REMAINING / NEXT

- ^VIX 실시간 10초 TTL을 필수로 유지한다면 Yahoo 지연 Index 시세는 **그 요건을 충족시킬 수 없음**. 별도 사용권·지연이 검증된 지수 피드 등 원본 후보가 있어야 하며 공식 Cboe 사이트 자동 추출은 해당 사이트의 안내를 존중한다. 장기간 지연·소스 정책 변화 및 운영 OIDC/API는 별도.
- CL=F/BZ=F는 과거 Yahoo Chart HTTP 응답 성공(휴장 2026-12-06)과 이번 **정규장 독립 WS 0**을 구별. 심볼 unsupported 확정이나 임의 우회·확장 구독은 하지 않음. 유료 CME 시장 데이터와 동일시하지 않음.
- 이후 재현/확대는 해당 대상의 증거와 운영 승인·실제 네트워크 사용 조건 확인 하에 별도. 자동 거래 금지. 전체 Phase2 `VALIDATION_PENDING`.
