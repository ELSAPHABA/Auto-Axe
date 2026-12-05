# CME FedWatch 두 공식 포털 실사이트 진단 — 2026-12-05

## 시험 조건

- 날짜/시각: 2026-12-05 15:52~15:53 KST.
- 실 공급자 네트워크 직접 요청, **운영 DB 쓰기·자동 수집 활성화 없음**.
- 한국어 포털: `https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html`.
- 중국어 포털: `https://www.cmegroup.cn/fed-watch/`.
- 각 포털의 공개 부모 페이지는 Scrapling `Fetcher.get()`으로 확인; 실제 iframe 확률 추출은 기존 v6 `fetch_native()`의 Chromium/CDP 네트워크 펜스 사용. 중국어 포털에만 단발 진단 프로세스의 `AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED=1` 설정. **운영 egress 승인이나 프로필 활성화가 아님**.
- 시작 횟수는 기존 `.phase0-cache/fedwatch-live.sqlite3`의 **전체 포털 공용 24시간 4회 예산**으로 예약. 실패 후 무제한 재시도나 Stealthy 우회 사용하지 않음.

## 실제 관측 결과

| 단계 | 한국어 (KO) | 중국어 (CN) |
|---|---|---|
| 공식 부모 페이지 HTTP | `200` | `200` |
| HTML 응답 크기 | `138274` bytes | `67972` bytes |
| 표시된 `iframe[src]` 총개수 | `2` | `1` |
| 검토된 QuikStrike 공개 iframe 후보 | **1** | **1** |
| 정상 공개 iframe 주소 로컬 캐시 | 저장 완료 | 저장 완료 |
| 실제 Chromium/CDP iframe 직접 추출 | **실패** | **실패** |
| 추출된 FOMC 회의별 목표금리 확률 | **없음** | **없음** |

두 부모 페이지에서 파싱한 **공개 QuikStrike iframe URL은 쿼리 값까지 완전히 동일**했다. 공통 호스트/경로는 `cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx`이며, 공개 쿼리 키는 `viewitemid`, `userid`이다. 따라서 포털은 서로 다른 **진입 경로**이지만 확인된 iframe 자체는 하나의 동일한 도구이다. 쿼리 값이나 생성된 세션 URL은 보고서에 적지 않는다.

### 실패 내역

- **KO:** `capture_ok=false`, `error_class=SourceBlocked`, `reason=FedWatch browser transport failed (Failed)`, `cause_class=Error`, `fence_checks=1`. 첫 수집 단계에서 브라우저 요청 실패가 기록되었고 실제 회의별 확률을 얻지 못함. `403/429` HTTP 응답을 받았다는 의미는 아님.
- **CN:** `capture_ok=false`, `error_class=SourceBlocked`, `reason=FedWatch native browser capture failed`, `cause_class=TimeoutError`, `fence_checks=12`. 초기 iframe 경로의 브라우저 제한시간 초과로 종료. 구체적인 내부 checkpoint는 이번 실행 버전에서 별도로 기록되지 않았으므로 원인(리디렉션, DOM 렌더링, 차단 등)을 단정하지 않음.
- **공통:** 4회 진단 시작 사용 완료(부모 진입 각각 1회 + 직접 추출 각각 1회). 캐시에 기록된 최초 시작은 `2026-12-05 15:52:20.890555 KST`이며, 독립 운영 예산과 중복 실행을 고려하지 않는 *로컬 진단 예산상의* 최초 새 슬롯은 `2026-12-06 15:52:20.890555 KST` 이후.

## 후속 개선

- `fedwatch_native.fetch_native()`에 **비민감 단계별 checkpoint, CDP 흐름 phase, 요청 횟수, 완료 회의 수**의 선택적 진단 출력 추가. 인가되지 않은 URL/세션 토큰·쿠키·본문은 출력하지 않음.
- 단발 실행 스크립트는 이후 성공 결과와 진단 메타데이터를 **포털별 별도 파일**로 저장하여 덮어쓰지 않음.
- 변경 사항은 오프라인 Chromium/TLS fixture 및 정적 테스트에서만 검증. 이번 4회 예산을 소모한 이후 **실사이트 재시도하지 않음**. 따라서 개선 후 실제 추출 성공을 주장하지 않음.

## 판정

**두 공식 부모 페이지의 접근 및 공개 iframe 탐색 성공 / 두 포털 모두 실제 CME 확률 직접 추출은 아직 실패.** 현재 어느 포털도 운영 직접 수집으로 승격할 근거가 없음. 한 포털을 다른 포털의 자동 fallback으로 연결하지 않고, 추후 각각의 정상 브라우저 흐름·DOM 및 네트워크 원인을 독립적으로 검증한다.
