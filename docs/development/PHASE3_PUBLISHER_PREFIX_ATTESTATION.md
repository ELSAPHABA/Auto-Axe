# Phase 3 — Publisher Run Prefix Attestation 설계 검토 (Session 83)

> **상태: DESIGN_ONLY / NOT APPROVED FOR TRUSTED SKIP.** 구현·운영 활성화 승인이나 현재 과거 증거를 생략할 수 있다는 선언이 아니다. 실제 사용 가능한 경로는 `workflow_publisher_recovery.audit`가 Genesis부터 모든 기록을 다시 검증하는 방식뿐이다.

## 문제와 변경하지 않을 계약

- Session80–82의 opt-in Publisher Run은 반드시 전체 Run Receipt/Outcome, canonical hash/previous link, Stop-first, 원본 Market Journal, 타입별 원본 해시, DRY_RUN Inbox와 Market Ack를 현재 시점의 **잠긴 Run 및 읽기 전용 Market REPEATABLE READ snapshot**에서 검사한다.
- `publisher_reference_ack`는 이벤트 **수신**만 증명한다. 실제 Run 평가, Stop(FALSE) 또는 모든 Group/collector의 과거 ready 상태를 증명하지 않는다. Outcome `uncertain`은 Stop clearance가 아니다.
- `publisher_workflow_checkpoint.processed_receipt_ordinal`은 Run-local **이미 저장·평가한** 결과에 대한 Cursor다. 이것은 과거 증거를 다시 읽지 않아도 된다는 독립 무결성 보증이 아니다.
- **임의의 `workflow.prefix_checkpoint` 테이블에 마지막 해시·순번을 저장하고 다음 감사에서 이전 1..N을 건너뛰는 방식은 금지**한다. 동일 DB의 privileged admin이 오래된 Receipt/Outcome 및 checkpoint를 함께 변경할 경우 과거 변조를 검출할 독립적인 신뢰 근거가 없다. 단순 해시 체인이나 동일 DB에 저장한 Merkle root도 이 문제를 해결하지 않는다.

## 제안: 독립적으로 확인 가능한 증거 서명

현재 구현이 아닌 **별도 보안·운영 설계 검수 항목**이다.

1. 명시적 owner/Run 권한과 lock, Market RR snapshot 하에서 Genesis부터 누락 없는 전체 Prefix를 **기존 코드로 완전히 검사**하고, 가장 마지막으로 검증된 **실제 평가 Outcome**까지만 인증한다. Pending Receipt는 절대 성공 Outcome으로 인증하지 않는다. 실패 또는 부분 성공 시 증명서 발급 금지.
2. 검증서의 도메인 구분과 canonical payload에는 `contract_version`, `consumer`, `run_id`, owner/run + enrollment hash + genesis digest, `from_ordinal`, `to_ordinal`, original Publisher start/head 및 pinned source version, 마지막 Receipt/Outcome digest, terminal Stop 여부, 각 Receipt/Outcome/Inbox/Ack/Market 원본 검사의 조합 root, 검증 시점과 별도 checkpoint 체인의 `previous_attestation_hash`를 포함한다. JSONB hash와 typed canonical hash는 **별개 필드**로 바인딩한다.
3. 해당 payload를 **DRY_RUN/Market DB 관리자 권한과 독립**된 키·서명 환경에서 인증한다. 단순 DB 저장 해시를 서명으로 오해하지 않는다. 인증된 prefix의 원본 증거는 외부 신뢰 도메인의 append-only/WORM 보관 대상과 결합해야 하며, 키/서명/검증서의 생성·회전·폐기·복구·감사 권한을 분리한다. 현재 프로젝트에는 해당 독립 서명자/WORM/키 회전 정책이 없으므로 생성·저장·신뢰 전환을 구현하지 않는다.
4. **검증서와 독립 보관 원본을 모두 현재 사용 가능한 방식으로 확인한 경우에만** 과거 일부 증거를 compact하게 검증하는 별도 계약을 검토한다. DB 손실, 키 폐기, 이전 증명서 누락, rollback/fork, digest mismatch, 원본 보관소 접근 불가, terminal Stop 이후 suffix 또는 여러 Run의 Publisher 시퀀스 혼합은 무조건 Fail-Closed다. 기존 Live/strategy/Intent로 직결하지 않는다.
5. 동일 DB만으로는 과거 임의 수정·복구 상태를 신뢰할 수 없다는 위험을 명시한 뒤, 독립 신뢰 인프라에 대한 별도 설계/승인·Threat Model 및 실측 E2E 테스트가 확보되면 마이그레이션을 별도 Session에서 검토한다. 우회 플래그 또는 자동 history rebase 금지.

## Session 83에 선택된 안전한 과도기

- 영속 Checkpoint를 새로 발급하거나 믿지 않고, `PAGE_SIZE=128`의 완전한 Genesis→tip 감사를 유지한다.
- Inbox와 Market Ack의 **이미 영속 저장된 원본을 각 128개 페이지로 조회**하며 개별 ordinal/event ID/source/version/DB JSONB 해시/receipt hash를 전부 검증한다. 기존 Journal의 typed 원본 재사용과 Observation payload 해시, Stop-first, consumed Outcome 전체 검사를 유지한다.
- 전체 **최대 1,024개**까지만 (이전 512개) 성능·권한 범위가 검증된 경우 허용하고, **1,025개부터 무조건 거부**한다. 각각의 실행에서 처음부터 모두 검사하므로 512 이전 변조도 탐지한다. 원본/Inbox/Ack 누락, timeouts 또는 unverified prefix면 아무런 cursor도 전진하지 않는다.
- CLI의 statement 5s, DRY_RUN 15s, Market 10s 제한을 증가시키지 않는다. 로컬 disposable PG17의 측정 결과만 참고하며, 이를 운영 성능 SLA라고 주장하지 않는다.

## 추후 수용 테스트(설계 제안, 미구현)

- 서명 없는 checkpoint·동일 DB 관리자 위조·서명 키 누락·만료/폐기/회전·WORM 증거 누락 모두 거부.
- 임의 과거 Receipt/Outcome·Inbox/Ack·Market 원본 수정/삭제, 이전 증명서 fork, Stop 이후 suffix, partial commit/재시도/동시 진행에서 원본과 실제 평가 결과를 정상 처리로 **launder**하지 않을 것.
- Snapshot 격리/Run lock+owner의 cross-DB 일관성 증명 및 전체 TTL/처리 부하 측정; 실제 Provider 없는 disposable PG17 증거 테스트 후 OIDC/BFF→Run 등록→Stop-only 평가의 별도 owner E2E 검증.
- 승인 전까지 `MAX_AUDIT`를 무제한으로 늘리거나 영속 checkpoint로 원본 증거를 건너뛰지 않을 것.
