# Phase 2 운영 환경 통합

2026-11-28 Session 28. 운영 배포 구성과 격리 검증은 실제 서비스 활성화와 다르다. Phase 2는 읽기 전용 지표 조회 단계로 LIVE 주문 및 외부 MCP는 비활성이다. BEA, Census, FRED, SEC는 사용자 요청에 따라 테스트에서만 합성 응답을 사용하고 운영 수집 대상에서 제외한다.

## 구성 및 준비

`infra/compose/phase2-operational.yaml`은 기존에 마이그레이션된 PostgreSQL 17, 기존 HTTPS reverse proxy/OIDC 및 검증된 egress 네트워크에 연결한다. 자동 DB 생성, 마이그레이션, grant 부여, 모의 데이터 생성 및 외부 주문은 수행하지 않는다. 실제 DB 관리자 권한으로 백업 및 마이그레이션 head `0027_fedwatch_archive`를 먼저 확인한다(버전 테이블 `ops.alembic_version`). 런타임 role에는 관리자 권한을 부여하지 않는다. 기존 개발용 `dev.yaml`과는 별개이다.

1. `docs/examples/phase2.env.example`을 루트 `.env.phase2`에 복사한다. 실제 비밀번호/키/DSN/인증서/공급자 계약은 Git에 저장하지 않는다. 세부 발급 절차는 [PROVIDER_SETUP](PROVIDER_SETUP.md) 참조.
2. `AUTOAXE_APP_RUNTIME_DSN`은 `autoaxe_app_runtime`, `AUTOAXE_MARKET_READ_DSN`은 `autoaxe_market_read`, 수집용 DSN은 `autoaxe_market_runtime` 권한의 기존 DB로 설정한다. 사전 provision된 owner의 issuer|subject와 `indicators:read` scope가 필요하다.
3. 정확한 HTTPS issuer, public origin, client ID/redirect URI(`.../api/v1/auth/callback`), 필요 시 client secret, 32-byte base64url session key를 설정한다. 키는 `python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`로 로컬 생성 가능하다. 실제 OIDC 로그인/HTTPS 인증서 검증은 별도 수행한다.
4. app/market은 internal network로, identity/edge 및 provider egress는 서로 구별된 네트워크로 구성한다. Docker 네트워크 이름이나 internal 속성만으로 목적지 allowlist가 보장되지 않으므로 실제 호스트 방화벽, TLS/DNS/redirect 및 격리 테스트를 수행해야 한다. 외부 공개 port 또는 Docker socket을 worker에 추가하지 않는다. broker와 worker의 mTLS 파일 및 지문, Yahoo/DRAM reviewed manifest와 SHA-256, VIX 근거 등 해당 profile에 필요한 실제 증빙은 독립 검수 후 준비한다.

## 실행

루트에서 실행한다. `config`는 비밀이 포함된 확장 Compose를 출력하지 않고 구조만 확인한다. `up`은 기존 인프라의 실제 존재, runtime 설정 및 읽기 전용 DB/owner preflight를 요구한다. 프로필은 공급자 권한 및 egress 확인 후 필요한 것만 명시한다.

```powershell
Copy-Item docs/examples/phase2.env.example .env.phase2
python scripts/phase2_ops.py config
# 브라우저 수집기를 사용할 호스트에서 실행 (실제 공급자 접속 없음)
python scripts/phase2_ops.py browser-check
# 실제 설정이 완료된 경우에만
python scripts/phase2_ops.py up --confirm-existing-infra
python scripts/phase2_ops.py --profile official --profile pizzint config
python scripts/phase2_ops.py --profile official --profile pizzint up --confirm-existing-infra --confirm-egress
python scripts/phase2_ops.py --profile official --profile pizzint ps
python scripts/phase2_ops.py --profile official --profile pizzint logs
python scripts/phase2_ops.py --profile official --profile pizzint down
```

`--profile`은 반복 가능. 운영 중인 모든 profile을 포함해 상태 조회/종료한다. `down -v`는 운영에서 사용하지 않는다. `up` 성공과 collector의 데이터 수신 성공은 다르다. 권한 미확인/수집 실패/TTL 초과는 정상 데이터로 치환하지 않는다.

Session 31에서 Chromium용 allowlist seccomp 프로필을 추가했다. Toss/FedWatch 통합 시작 전에는 프로필 해시/보안 설정과 network-none browser-check를 확인한다. 별도 SEIBro 실행 전에도 같은 호스트에서 browser-check를 수행한다. 이 검사는 Chromium namespace 및 Seccomp-BPF 활성 여부를 검증하지만 실제 공급자 데이터, egress 또는 이용권을 증명하지는 않는다. [프로필 출처·보안 조건](../../infra/compose/security/README.md).

| 프로필 | 역할 |
|---|---|
| 기본 | API/BFF + Web, 기존 DB와 연결 |
| official | BLS/Fed 일정, ECB/BoE/BOJ 및 BOJ 문서; BEA/Census/FRED/SEC 제외 |
| mexc / binance-qqq | MEXC REST/WS, Binance QQQ REST |
| ratios / yahoo-treasury / treasury-fallback | 기존 5분 ratio, Yahoo 900초 국채 4종, 미 재무부 2Y 일별 원본 조회 및 source 선택 |
| binance-spot / binance-metals / oil | BTC 현물, 금·은·구리, WTI/Brent 전용 스트림 |
| vix / equity-volume / equity-daily | VIX 10초 TTL, 주식 거래량, OHLCV/지표 |
| pizzint | DOUGHCON 전용 기존 300초 수집 |
| cnn / dram / toss | 격리 worker, private mTLS broker, 영속 scheduler |
| fedwatch | 검수된 CME browser manifest로 직접 수집 |
| fedwatch-archive | CME 실패/사용 불가 시 별도 GitHub 일별 자료 수집, 최소 1시간 간격 |

FedWatch 두 경로를 함께 구성하려면 `python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive config`로 점검한다. 각각의 독립 source/adapter grant 및 실제 egress 검수가 선행되어야 한다. Archive에는 `AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_NETWORK`와 `AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED`를 사용한다. 실제 확인 후 동일 profile 인자로 `up --confirm-existing-infra --confirm-egress`를 실행한다. 후보 결과는 검수 및 승격 후에만 조회된다. [세부 수집 계약](../indicator-collection/CME_FedWatch.md).

Session 43: `python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight`는 실제 설정 파일, 필수 값, 증빙/TLS read-only mount 및 외부 네트워크 존재를 점검하고 종료한다. 서비스 시작이나 공급자/DB 호출을 하지 않는다. `config`와 달리 placeholder 설정을 거부한다. CME 초기 로그인/302 chain은 아직 자동 수집 transport로 승인되지 않았으므로 해당 경로의 운영 활성화는 추가 검수 후에만 한다. GitHub archive만 적법하게 승인된 경우에는 `--profile fedwatch-archive`로 독립 preflight를 수행할 수 있다. 단순 network 존재나 preflight 통과는 목적지 제한, 이용권 또는 실데이터 수집 증명이 아니다.

Session 44: 초기 302 처리를 지원하는 v6 후보는 구현되어 합성 TLS fixture로 검증되었다. 실제 허용된 운영 manifest의 `version: 6`만 새 경로를 선택하며, v5 이하 동작은 그대로이다. `AUTOAXE_FEDWATCH_DOM_CONTRACT`에 독립 검수한 파일을 지정하고 `AUTOAXE_FEDWATCH_DOM_SHA256`에는 실제 파일의 SHA-256을 입력한다(PowerShell `(Get-FileHash -Algorithm SHA256 -LiteralPath <실제 manifest 경로>).Hash.ToLowerInvariant()`). 세션 식별자/로그인 정보는 manifest에 넣지 않는다. v6의 임시 CDP 포트는 worker loopback 전용이며 포트 공개/host network 금지, egress 및 broker 접근 경계 독립 검증 필수. 실제 공급자 권한과 운영 환경이 없는 상태에서는 예제 값을 복사하여 승인하거나 활성화하지 않는다.

Session 45: [비활성 v6 manifest 예제](../examples/fedwatch-v6.contract.example.json)는 공개 화면에서 확인한 CSS selector 및 8개 ordered target을 포함한다. 실제 frame URL의 사용자 관련 값을 저장하지 않았으므로 독립 검수자가 허용된 공개 진입 URL, 현재 permission_version, 실제 evidence_ref, 만료일을 확인하여 Git 외부의 사본에 입력한다. 예제를 그대로 해싱해도 운영 preflight는 거부한다. preflight는 실제 파일 SHA-256 및 worker 인증서 DER 지문, 필수 TLS 파일 존재/크기까지 확인하나 TLS 신뢰, 실제 접속 및 권한 증명의 대체가 아니다.

운영 환경과 권한이 준비되면 다음 순서로 상태와 실제 수집을 분리 검증한다. 모든 명령은 기존 운영 DB만 대상으로 하며 예제 값으로 실행하지 않는다.

```powershell
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive fedwatch-status --confirm-existing-infra
# 승인/제한 egress 검수 후에만 시작
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive up --confirm-existing-infra --confirm-egress
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive fedwatch-status --confirm-existing-infra
```

`fedwatch-status`는 read-only repeatable-read transaction에서 source_permission, adapter_and_circuit_ready, fallback_needed_by_primary, latest_job, latest_checked_receipt를 보고한다. 후보가 quarantine에 있으면 독립 검수와 해시 기반 승격이 먼저 필요하다. `integrity_verified: true`는 현재 permission version의 최신 checked receipt와 실제 저장 레코드의 정합성을 뜻하며, 실측 시각/freshness, 공급자 이용권, 실제로 운영에서 수집했다는 독립 증거는 아니다. 출력에는 시장 값/DSN/토큰/검수 근거 원문이 포함되지 않는다. Archive만 설정된 경우 해당 profile만 선택한다. 실패 재현 목적으로 운영 회로, 권한, 시계 또는 데이터베이스를 조작하지 않는다.

SEIBro는 기존 신뢰 호스트의 backend 환경에서 별도 실행한다. Docker socket을 컨테이너에 노출하지 않는 설계이다. 전용 이미지 빌드/네트워크/승인 후 `python -m autoaxe.entrypoints.seibro_review_cli run-daily --execute-approved --egress-verified` (backend venv, `AUTOAXE_MARKET_RUNTIME_DSN`, `AUTOAXE_SEIBRO_RESTRICTED_EGRESS_NETWORK` 및 기존 이미지/Compose 설정 필요). 운영 예약·15 scope 원자적 승격을 유지한다. 기존 [Compose 안내](../../infra/compose/README.md) 및 SEIBro 문서를 참조한다. BTC 현물 gap 복구는 검증된 historicalTrades 경로가 준비되기 전 fail closed; 금속 복구는 10 페이지/10,000 ID 제한. spot/metals 장애 시 검수 후 재시작하며 무제한 재접속하지 않는다.

## 검수 및 남은 단계

### 실제 Keycloak/Caddy 인증 통합 (Session 51)

```powershell
uv run --project apps/backend --locked python scripts/phase2_core_smoke.py --oidc
uv run --project apps/backend --locked python scripts/phase2_core_smoke.py --oidc --fedwatch
```

첫 명령은 실제 Keycloak 26.4.7과 Caddy 2.10.2 고정 digest 이미지, 임시 PG17, 임시 CA/HTTPS 인증서와 realm/client/user를 구성한다. 실제 OIDC code/PKCE, JWT issuer/audience/nonce/서명 검증, Secure 쿠키, 상태 재사용 차단, CSRF/Origin 및 로그아웃을 검증한다. 두 번째 명령은 같은 실제 인증 세션과 FedWatch 운영 Compose 시험을 결합한다. 로컬 시험에서는 외부 DNS/공개 포트/호스트 CA 등록이 필요 없으며 공급자 응답은 합성이다. Keycloak은 disposable dev mode(내부 HTTP listener도 존재)로, 운영 배포용 realm/계정/DB/TLS 설정이 아니다.

백엔드는 기본 공개 CA 신뢰 정책을 유지한다. 사설 IdP CA가 필요한 경우 신뢰된 CA PEM 파일을 API 컨테이너에 읽기 전용으로 마운트하고 컨테이너 내부 경로를 `AUTOAXE_OIDC_CA_FILE`로 지정할 수 있다. 명시적인 Compose override가 필요하며, fixture 스크립트는 자동 생성한다. TLS 검증 생략이나 전역 프록시/CA 환경 변수 상속은 허용하지 않는다. 공개 도메인·운영 인증서 발급/갱신·실제 사용자 등록·공급자 egress 및 실데이터 승인/soak는 여전히 별도이다.

### FedWatch 실제 운영 Compose 격리 통합 (Session 50)

Docker가 실행 중이고 backend 잠금 의존성이 설치되어 있으면 다음 명령으로 별도 .env.phase2나 수동 인증서 생성 없이 전체 운영 프로필을 검증한다.

```powershell
uv run --project apps/backend --locked python scripts/phase2_core_smoke.py --fedwatch
```

실제 운영용 Compose의 API, Web, PG17, mTLS broker, CME/Archive scheduler 및 두 실제 worker 이미지를 사용한다. PG17은 새 임시 DB이며 운영 DB에 연결하지 않는다. 모든 통합 네트워크는 internal이고 공급자 egress flag는 0이다. 실제 worker entrypoint 미설정 차단 및 broker/BFF 미승인 403, 합성 TLS 429, Retry-After, archive 저장, Chromium 8회의 복구, checked promotion, 두 receipt 및 Web API, broker/scheduler/API/Web 재시작과 SSE 재접속·세션 폐기를 확인한다. PostgreSQL 자체 재시작은 이번 smoke에 포함되지 않는다.

Windows의 Docker Desktop은 Python의 보호된 임시 디렉터리 bind를 거부할 수 있어 합성 시험용 단기 TLS 키/인증서와 비활성 manifest만 고유한 Git 무시 경로 .phase0-cache 아래에 만든다. 기존 운영 인증서 ACL은 변경하지 않는다. 실제 DB 비밀번호·session은 private temp에 두며 종료 시 임시 컨테이너, 네트워크, mount 디렉터리를 정리한다. 빌드 이미지/cache는 남을 수 있다.

이는 운영 구성 통합 검증이며 외부 공급자 실제 호출, 실제 Keycloak OIDC 로그인, 공개 HTTPS edge 또는 장시간 운영 배포를 대신하지 않는다. 실운영은 앞의 별도 승인/설정 절차를 따른다.

FedWatch 로컬 통합 검증(Session 47)은 운영용 .env.phase2, OIDC 서버, 실제 API 키 없이 자동 실행할 수 있다. Docker 실행 및 backend collection-smoke 의존성만 필요하다.

```powershell
uv run --project apps/backend --locked --group collection-smoke pytest apps/backend/tests/test_scrape_broker_mtls.py -q
```

임시 PostgreSQL 17, CA 및 mTLS 인증서, broker를 생성하고 실제 archive worker가 8개 회의의 합성 CSV/JSON을 파싱하여 quarantine/검수/승격/인증 BFF 조회/세션 폐기를 수행한다. 종료 시 임시 DB 및 broker를 정리한다. 공급자 실제 자동 호출이나 실운영 승인, OIDC 로그인을 대신하지 않으며 운영 설정 파일을 만들거나 수정하지 않는다.

Session 48: 두 실제 worker의 장애→복구 전체 경로도 로컬 opt-in으로 실행 가능하다. Windows에서 scraper browser 의존성 및 pinned Chromium이 준비된 경우:

```powershell
uv sync --project apps/scraper --locked --group browser
uv run --project apps/scraper --locked --group browser playwright install chromium
$env:AUTOAXE_TEST_FEDWATCH_BROWSER_PYTHON = (Resolve-Path apps/scraper/.venv/Scripts/python.exe).Path
uv run --project apps/backend --locked --group collection-smoke pytest apps/backend/tests/test_scrape_broker_mtls.py -q -k True
Remove-Item Env:AUTOAXE_TEST_FEDWATCH_BROWSER_PYTHON
```

실제 Chromium의 합성 429 및 8회의 postback, mTLS failure/result, archive 저장, checked primary 복구와 두 receipt/API 조회를 연결한다. 기본 backend CI에서는 이 host-browser 추가 경로를 건너뛰며 기존 Linux 격리 browser regression은 유지한다. 실제 CME/GitHub 운영 호출이나 승인 검증을 대체하지 않는다.

- 네 지연 공급자의 MockTransport 및 임시 PG17 검증은 `apps/backend/tests/test_phase2_db.py` 등에서 수행한다. 가짜 키/값/권한은 실제 운영에 복사하지 않는다. 실제 API 키 준비는 이번 통합 개발의 필수 선행 조건에서 제외한다.
- `dev.yaml`에서 fixture collector→PostgreSQL→API→Web proxy를 기동하고 재시작 후 영속 레코드 확인. 실제 운영 Compose의 core도 별도의 내부 네트워크/임시 DB에서 기동했다. 실제 운영 OIDC/HTTPS/egress, 모든 profile 실제 실행 및 24~48h soak는 아직 확인하지 않았다.
- Session 32에서 최신 0026_fedwatch 마이그레이션을 적용한 별도 PG17과 임시 owner/session으로 운영 core를 다시 기동했다. Web proxy health 및 조회 200, 비인증/폐기 세션 401, 미승인 CME 403을 확인했다. 실제 OIDC 로그인 및 실제 공급자 접속 시험은 아니다. `python scripts/test_phase2_ops.py`로 17개 profile과 canonical LF seccomp digest/보안 설정을 검사한다.
- Session 33: `python scripts/phase2_core_smoke.py`로 별도 임시 PG17/내부 네트워크/운영 core HTTP 및 SSE 시험을 반복할 수 있다. ready, heartbeat, 재접속, 열린 연결 권한 폐기 resync, 후속 REST/SSE 401을 검증하며 종료 후 임시 자원을 정리한다. 실제 공급자 수집, OIDC 로그인, 실데이터 replay 부하 및 장시간 안정성을 대체하지 않는다. 운영 설정이나 공급자 키는 필요하지 않다.
- HTTP/WS 상태, 저장/검수/원본 시각, SSE reconnect 및 권한 폐기, DB/컨테이너 재시작, 지연/메모리/CPU/장시간 수집을 확인한다. 실패 원인과 재검증 증거를 세션 문서에 남긴다.
