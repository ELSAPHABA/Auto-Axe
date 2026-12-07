# Phase 2 — 2026-12-07 Yahoo WS 정규장 실제 수신 및 일회용 PG17 통합

## METADATA / USER SPECIFICATION

- 사용자 최신 요청: "이 프로젝트는 개인·비상업적, 비영리&연구 목적이고 야후가 공개한 API를 사용하기 때문에, 이용약관에 위배되지 않고 서면 허가가 필요하지 않아요. 검증을 진행해 주세요." 앞서 승인한 프리마켓 및 본장 재검증 후 통합 목표를 계속 수행. 사용자 주장·기술 시험 승인과 Yahoo 자체의 명시적 사용 허가는 별개이며 공급자 권리 상태가 법적으로 확정되었다고 주장하지 않는다. Yahoo 일반 약관의 사전 허가 문구는 `https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html` 참조. yfinance는 Yahoo 공식 승인 제품이 아님. 운영 source grant, 상용/재배포, 외부 브로커·주문, Paper/LIVE, 배포·원격 Push까지 확대하지 않는다.
- 2026-12-07, Windows/Asia-Seoul. 시작 clean `main d1c28ce4cd05ed9589e73a80fba7437c76b44c10`, origin/main보다 5 commit 앞선 상태. 기존 [23:00 프리마켓 사전점검](2026-12-07-yahoo-preopen.md)과 별개. 실수신 첫 시작은 **23:31:55 KST**, 즉 정규장 개장 23:30 이후다. 따라서 프리마켓 WS 성공으로 서술하지 않는다.
- Phase2 `VALIDATION_PENDING`, Phase3 `IN_PROGRESS`. 기술 시험 전용 통합이며 실제 운용·Yahoo 실시간 시세 entitlement·SIP 검증·데이터 재배포·거래 승인 완료가 아니다.

## ACTUAL WS OBSERVATIONS — NO RAW PROVIDER PAYLOAD PERSISTENCE

1. `23:31:55–23:32:31 KST`: 실제 `wss://streamer.finance.yahoo.com/?version=2` 한 연결, 5심볼 구독, 고정 `_FixedConnect`, redirect/proxy/압축/HTTP fallback 및 자동 재시도 없음, **35초 bounded**, protobuf 디코딩. 총 **111 frames**, 연결·구독·종료 성공. `NVDA` 73 frames, 공급자 시각 30개, 호스트 수신과 원본 시각 차이 min/median/max **0.108/1.333/2.569s**; `QLD` 36 frames, 시각 18개, **0.212/1.354/6.290s**; `^VIX` 2 frames, **902.249/902.272/902.294s**(약 15분 오래된 원본); `CL=F` 0, `BZ=F` 0. 미래 원본 시각 0. 이 차이는 NTP 정밀 교정 결과가 아닌 호스트 기준 측정이다.
2. `23:33:26–23:33:49 KST`: `NVDA` 41, `QLD` 23 실제 protobuf 가격·time·market_hours·day_volume 필드 존재, 0이 아닌 누적 거래량. 기존 `EquitySampler`에 직접 전달 시 stringified market-hours 테스트 입력에서 `NVDA` 22 accepted/19 rejected, `QLD` 9/14. *같은 timestamp지만 값이 변하는* Yahoo cumulative day_volume 관측. 이 일부 거절은 엄격한 기존 `event_at <= previous` 경계로 발생했다.
3. `23:35:17–23:35:37 KST`: **실제 제품 `equity_yahoo.listen_volume()`**은 `NVDA` 32 및 `QLD` 19 메시지를 디코딩했지만 `EquitySampler.observe`가 전부 거부, 두 종목 `no_data`. 원인 재현: yfinance 1.8.0의 `MessageToDict(pricing_pb2.PricingData)`에서 `day_volume`/`time`은 string, **`market_hours`는 int (`1`)**. 기존 sampler는 문자열 외의 market-hours를 전부 거부. 같은 callback 동안 Windows asyncio Proactor pipe shutdown에 `WinError 10022`가 stderr에 나타났지만 수집 실패의 원인은 아니며 그 별도 오류의 OS 원인 미확정.
4. 수정: `domain/equity_samples.py`는 유효한 비음수 정수 market-hours를 **불투명한 코드 문자열**로 정규화(1을 `REGULAR`라고 추측하지 않음), 비정상 bool/음수 거부. `domain/volume.py`는 **같은 공급자 timestamp, 같은 market-hours, 증가하는 누적 거래량**에 한해서 최신 값을 허용; 감소·중복·역순·동일 타임스탬프의 시장 상태 변경은 거부. 타임스탬프/시각/품질 완화 없음. `test_phase2_equity.py` 회귀 2건 추가.
5. `23:37:05–23:37:23 KST`: 변경된 제품 `listen_volume → sample_stream → volume_candidate` **18초 실제 수신**. 각 종목 18개 로컬 1Hz 샘플: NVDA `VALID 16`, 초기 `NO_DATA 2`; QLD `VALID 11`, `STALE 5`, 초기 `NO_DATA 2`; 각 16개 샘플에 실제 누적 거래량. 원본 시각 age NVDA 1.257–1.273s, QLD 1.261–12.257s. QLD 오래된 관측은 정상 stale 처리. Windows Proactor shutdown 경고 재발, 외부 수신은 종료/exit0.

## GENUINE POSTGRESQL 17 E2E — DISPOSABLE ONLY

- 신규 `apps/backend/tests/test_yahoo_equity_disposable_db.py`: 기존 `PostgresContainer` 고정 postgres17 digest, 진짜 Alembic/provision/market runtime 역할과 신규 **해당 폐기 DB 전용 합성 허가**. 이 권한은 운영 승인이나 Yahoo 이용권 근거가 아니다. source 데이터 외부 배포·자동거래 금지. 테스트가 끝나면 임시 DB/전용 컨테이너가 파기된다.
- 기본 **오프라인 합성**: `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_yahoo_equity_disposable_db.py -q -m integration -s --tb=short` → **1 passed / 18.21s / 1 existing testcontainers deprecation warning / exit0**, `NVDA 3 + QLD 3 = 6` durable observations. 동시간 누적 거래량 100→125 갱신, 개별 source_events/metadata/품질/중복 검증.
- 명시적 실제 WS 통합: PowerShell에서 `$env:AUTOAXE_TEST_YAHOO_WS_LIVE='1'`를 *시험 명령 한 번에만* 설정해 같은 pytest 실행하고 `finally`에서 변수를 제거 → **1 passed / 27.29s / 1 warning / exit0**, 실제 Yahoo WS에서 받은 `NVDA 14 + QLD 14 = 28`개 관측을 폐기 PostgreSQL17에 저장 및 source_events 개수/개별 series/품질/시각 검증. 실제 주문·브로커·운영 DB/IdP·외부 공개/원격 Push 없음. 데이터 원본 전문·DSN·비밀은 로그나 Git에 남기지 않음.
- `^VIX`의 902초 원본 지연은 10초 TTL 기준 STALE이며 실제 장중 무지연 지수라고 주장하지 않는다. WTI/Brent은 해당 짧은 구독에서 0 frame으로 **미검증**. 이 둘을 오류/미지원이라고 단정하지 않는다. HTTP daily/fundamentals는 여전히 별도 권한·안전 계약 검증 전 fail closed.

## VERIFICATION

- 기존 변경 5개 파일 focused test: **77 passed/2.22s/exit0**, Ruff check/format 3 files, mypy `178 source files` 성공.
- 전체 backend 비통합 초기 재검증: **658 passed / 59 deselected / 2 warnings / 20.86s / exit0** (신규 PG17 테스트 파일 추가 직전). **최종 current-tree 전체 재실행:** `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests -q -m 'not integration' --tb=short` → **658 passed / 60 deselected / 2 pre-existing dependency warnings / 34.69s / exit0**. 전체 통합시험 60개 성공이나 hosted CI 성공으로 주장하지 않는다.
- 최종 전체 정적 검증: Ruff `check apps/backend/src apps/backend/tests apps/backend/migrations` → All checks passed; `ruff format --check` → **374 files already formatted**; mypy `--config-file apps/backend/pyproject.toml apps/backend/src` → **178 source files no issues**; `PYTHONPATH=apps/backend/src python -m autoaxe.adapters.schema --check` → **contract schemas checked**; `git diff --check` 성공(Windows `core.autocrlf`로 인한 LF/CRLF 안내 메시지 5개만 존재). 모두 exit0.
- 실제 VIX/원유 전용 WebSocket → 운영 BFF/E2E, 실제 보관·원본 이용권, 주문/자동매매, 데이터 지연 무보증 및 NTP 편차 등은 미검증. Windows Time Service 앞선 23:00 사전점검에서 `0x80070426` 미시작, NTP 오프셋을 새로 측정하지 않음.

## DOCKER / GIT / NEXT

- Session76 규칙 따라 실제 `docker ps -a`: **16개 기존 컨테이너**, 2 실행(`autoaxe-seibro-egress-proxy`, `anisette`), 14 중지 모두 기존 서비스/다른 프로젝트·재사용 자원. 이 세션의 PG17 Testcontainers 작업 후 추가 테스트 컨테이너 없음. `docker image prune --force` → **0B**, 58→58 이미지, dangling 0→0. `docker image prune -a` 미실행, 기존 컨테이너·볼륨·이미지 제거 없음.
- 신규 파일: 해당 Phase 로그, test_yahoo_equity_disposable_db.py; 변경: domain/equity_samples.py, domain/volume.py, test_phase2_equity.py 및 Phase2 문서/CONTEXT. 의도한 파일만 로컬 커밋; 최종 SHA·clean 상태는 Git으로 검증. 원격 Push/운영 배포 없음.
- NEXT: 추가 현장 VIX WS 지연/명시 시세 세션 검증, 원유 계약 심볼·세션 별 진짜 프레임, Windows/Linux 시간 동기화·SIP 지연 출처, 장기간 reconnect/429/permission revoke, Owner-authenticated UI/API E2E 및 운영 source approval. 현 테스트는 Yahoo 사용권 심사를 통과한 것과 동치 아님. Phase2 전체 `VALIDATION_PENDING` 유지.
