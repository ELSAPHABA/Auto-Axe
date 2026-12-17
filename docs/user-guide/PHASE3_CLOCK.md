# Phase 3 — DRY_RUN 독립 시계 Worker

이 기능은 **합성 DRY_RUN의 거래일 리셋 및 갱신 만료만** 수행한다. 외부 시장 데이터 조회, 공급자 갱신, 조건 달성 횟수 증가, 주문 Intent 생성 및 실제 주문 제출은 하지 않는다. 독립 worker 없이 수동 합성 재생을 계속 사용할 수 있다.

## Session 93 — 두 Owner Run의 복구 절차가 다른 OS 프로세스에서 동시에 실행될 때

Session91–92는 하나의 복구 절차를 다른 Run에 순차적으로 호출했습니다. Session93에서는 이 절차 전체를 **두 개의 서로 다른 Python OS 프로세스에서 동시에 실행**해, 이미 커밋된 글로벌 Publisher 원본/Inbox/Ack가 중복 처리되거나 다른 Run의 Stop·Completion이 서로 덮이는지 실제 폐기 PostgreSQL17로 확인했습니다. 새 테스트 전용 프로세스는 실제 Owner 검증 및 여덟 단계의 원래 코드를 사용하지만, 소스 수집과 주문은 전혀 실행하지 않습니다.

검증 과정에서는 별도의 테스트 프로세스가 글로벌 DRY_RUN Inbox의 미커밋 트랜잭션 잠금을 보유한 상황에서 두 복구 프로세스를 실행했습니다. PostgreSQL 서버의 **`pg_stat_activity.wait_event_type='Lock'`** 로 두 프로세스가 각각 기다리고 있음을 확인한 후 **잠금을 가진 테스트 프로세스만 종료**했습니다. 이후 둘 모두 원래 복구 계약에 따라 정상 종료했습니다. 글로벌 Journal/Inbox/Ack는 각 6건만 존재하고, Run A·B는 서로 다른 canonical Receipt 해시와 각각 1건의 Stop·Completion을 갖습니다. 주문 시도는 **0건**입니다.

이 시험은 **두 개의 수동 호출을 동시에 해도 DB 불변식을 유지한다는 검증**이며, 복구 프로세스를 자동으로 부활시키는 Supervisor, 반복 Scheduler, 다중 호스트 장애 조치, 실제 Yahoo WebSocket/브로커 운영 환경이 활성화됐다는 의미가 아닙니다. 개발·테스트용 `AUTOAXE_DISPOSABLE_DB=true` 제한과 별도 Owner Run 승인 요구는 그대로입니다. 상세 재현·검증: [Session93](../../.ai-context/phases/phase-03/2026-12-07-93.md).

## Session 92 — 32건을 초과한 Publisher 참조 적체의 제한적 재개

Session91의 수동 DRY_RUN Publisher 복구 절차는 글로벌 Inbox와 Market Ack를 각각 최대 32건씩 처리했습니다. Session92부터는 **명시적으로 허용한 경우에만** Inbox/Ack의 **한 번의 시도당** 32건짜리 페이지를 최대 4개(시도당 최대 128개 참조)까지 처리할 수 있습니다. 기본값은 기존과 동일하게 1페이지입니다. `--max-attempts 2`를 함께 지정하면 PostgreSQL 일시 오류 시 동일 단계 전체가 한 번 더 시도될 수 있으므로, **한 번의 수동 호출에서 단계별 누적 처리량 상한은 `32 × 페이지 수 × 시도 횟수`**입니다. **개별 Inbox 페이지는 DRY_RUN에서**, 해당 원본의 **Ack 페이지는 별도 MARKET DB에서** 독립적으로 커밋합니다.

```powershell
# 이미 생성된 폐기 Testcontainers DB에 대한 DRY_RUN 개발 테스트 전용.
# APP/DRY_RUN/MARKET_READ/MARKET_RUNTIME DSN 및 Owner env가 있어야 함.
$env:AUTOAXE_DISPOSABLE_DB = "true"
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_publisher_recovery_once --once --run-id <synthetic-authorized-run-id> --max-attempts 2 --max-reference-pages 2
```

페이지 한도에 도달했는데 원본이 남아 있으면 **Run별 Receipt·Stop·Completion을 실행하지 않고 종료합니다.** 이미 성공한 Inbox/Ack 페이지는 DB에 남아 있고, 다음 **별도 수동 호출**에서 중복 없이 이어받습니다. 실제 폐기 PostgreSQL17 시험에서는 Journal 40건 가운데 첫 호출에 Inbox32/Ack0에서 중단됐고, 다음 2페이지 호출에서 Inbox 32→40, Ack 0→32→40을 검증했습니다. Run의 고유 Stop/Completion 및 원장 해시는 각각 한 번만 저장됐습니다.

**주의:** 원본 참조를 40건 받았다고 해서 해당 Run이 과거 40개 시점의 주식·경제지표 상태를 실제로 관측했다는 뜻이 아닙니다. Run의 Publisher-fenced Genesis 이후 관측되지 않은 이벤트를 건너뛰거나 이를 근거로 역사적 Stop을 생성하지 않습니다. 이 시험은 Genesis **전** 참조 적체와 **후** 하나의 현재 crossing만 사용했습니다. 이 제한을 충족하지 않으면 원장 검증이 중지됩니다. 자동 Supervisor, 운영 DB용 반복 수집, 실제 Provider WebSocket, 브로커 호출과 실거래를 활성화하지 않습니다. [Session92 구현·증거](../../.ai-context/phases/phase-03/2026-12-07-92.md).

## Session 91 — 제한된 수동 Publisher DRY_RUN 복구 호출자

Session91은 앞서 개별적으로 검증한 Inbox·Market Ack·Run별 Receipt·Stop·Completion 경계를 **한 번만 명시적으로 실행**하는 로컬 개발용 복구 절차로 묶었습니다. 실제 외부 수집이나 시장 데이터 폴링이 아니라 **이미 커밋된 Journal 원본**만 사용합니다. 입력된 Owner의 Publisher-fenced Run이 read-only 감사에 실패하면 글로벌 Inbox나 Ack를 건드리기 전에 중단합니다.

처리 순서는 `Owner 감사 → DRY_RUN Inbox 수신 → 별도 MARKET Ack → Run별 Receipt 포착 → Stop-only 평가 → Run 원장 감사 → Completion 체크포인트 → 최종 감사`입니다. DB 연결 유실/잠금 타임아웃 같은 제한된 PostgreSQL 일시 오류는 동일 단계에 대해 **최대 2회**만 재시도하며, 이전 단계의 성공 결과를 임의로 재실행하지 않습니다. 원장 위조·소스 불일치·미등록 Run·권한 오류·예상치 못한 오류는 즉시 종료합니다. Ack 응답이 COMMIT 직후 소실된 통합시험에서는 실제 Ack 기록이 중복되지 않았고 Stop/Completion도 Run별 1회만 남았습니다.

실행은 테스트/개발용 **폐기 PostgreSQL DB에서만** 다음처럼 명시적으로 허용됩니다. 실제 개인 운영 DB용 명령이 아니며 `AUTOAXE_DISPOSABLE_DB=true`는 개발 테스트 환경에서만 설정해야 합니다.

```powershell
$env:AUTOAXE_DISPOSABLE_DB = "true"
# 이 테스트에 한정된 APP/DRY_RUN/MARKET_READ/MARKET_RUNTIME DSN
# 및 AUTOAXE_OWNER_SUBJECT_REF가 별도로 설정되어 있어야 합니다.
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_publisher_recovery_once --once --run-id <synthetic-authorized-run-id> --max-attempts 2
```

이 명령은 **연속 Worker/Supervisor가 아니며**, 리모트 Push, 운영 배포, WebSocket 시작, 주문 Intent 평가, 실제 브로커 주문 또는 신규 Run 등록을 수행하지 않습니다. Publisher 원본 backlog가 한 번의 배치를 넘으면 다음 Run capture는 진행하지 않고 종료하므로, 별도의 명시적 호출이 필요합니다. [Session91 테스트/개발 로그](../../.ai-context/phases/phase-03/2026-12-07-91.md).

## Session 90 — Python 프로세스가 살아 있는 동안 PostgreSQL 쓰기 연결이 종료된 경우

Session86은 작업자 OS 프로세스 자체가 사라진 경우였지만, Session90은 **PostgreSQL 서버가 해당 작업자의 미커밋 쓰기 세션만 종료하는 상황**을 구분했습니다. 기존 Python 프로세스가 여전히 실행 중이더라도 서버가 해당 트랜잭션을 롤백하고 Row Lock을 해제하면, 독립된 새 Python 작업자는 원본 Journal/Inbox/Ack/Run별 Receipt·Outcome·Completion을 처음부터 검증하고 누락된 기록을 정당하게 진행할 수 있습니다.

폐기 PostgreSQL17 테스트에서는 글로벌 Inbox 수신, 별도 Market Ack, Run-local Receipt, Stop Outcome과 마지막 Completion이라는 다섯 지점에서 실제 SQL 쓰기 이후 COMMIT 전에 해당 서버 DB 백엔드를 종료했습니다. 테스트용 관리자는 **그 테스트 DB의 정확한 단일 쓰기 연결**만 선택하고, 백엔드 종료 요청 수락과 실제 연결 소멸을 **서로 구분해** 확인합니다. 원래 Python 프로세스가 살아 있는 중에도 DB의 미커밋 기록이 사라지고 새 작업자가 exactly-once 원장/커서 검증을 통과해야 합니다. 동일 Publisher 원본에 대해서도 서로 다른 Run의 Receipt/Stop/Completion은 별도이며, Action attempts는 0입니다.

이는 시스템 운영자가 PostgreSQL 연결을 종료해야 한다는 절차를 권장하거나 원래 Python 작업자의 **자동 DB 재연결 기능을 구현했다는 뜻이 아닙니다**. 부모 프로세스가 폐기 DB의 테스트 연결을 선택적으로 종료하고 별도 작업자를 명시적으로 띄우는 검증에 한정됩니다. 실제 WebSocket 원본 확보, Keycloak 브라우저 로그인, 운영 Supervisor·고가용성·브로커 주문은 검증하지 않았습니다. [Session90 상세 증거](../../.ai-context/phases/phase-03/2026-12-07-90.md).

## Session 89 — DB 잠금 대기 타임아웃 이후 안전한 재시도

Session88에서는 첫 미커밋 프로세스를 종료하면 기다리던 두 번째 프로세스가 계속 진행되는지 확인했습니다. Session89에서는 첫 번째 잠금 보유자를 살아 있게 유지한 채 **두 번째 프로세스의 PostgreSQL 잠금 대기 자체가 타임아웃**되는 경우를 다뤘습니다. 테스트에서 `Lock` 대기와 `LockNotAvailable` 오류를 모두 실제 데이터베이스를 통해 확인하며, 타임아웃된 시도는 Inbox/Ack/Run-local Receipt/Stop/Completion의 커서와 해시를 전진시켜서는 안 됩니다. 이때 첫 번째 보유자의 미커밋 SQL도 다른 DB 연결에서 완결된 상태로 보이지 않아야 합니다.

실패한 프로세스를 억지로 계속 진행시키는 것이 아니라, 먼저 원장의 불변 상태를 확인하고 실패한 잠금 보유자를 적법한 테스트 환경에서 종료한 뒤 **완전히 새로운 프로세스로 명시적 재시도**합니다. 재시도는 기존 Publisher Journal/Inbox/Ack/Run별 원본 해시의 모든 검증을 통과해야 하며, 같은 작업의 반복 재시도로 별도 Stop·Outcome·Completion을 만들 수 없습니다. 동일 Publisher 원본을 가리키는 다른 Run은 별개의 Run 잠금/해시/커서로 진행합니다.

이 시험의 2.5초 `lock_timeout`은 **폐기 PG17에 연결한 경쟁 테스트 자식 한 개에만 적용**한 값으로, 제품의 정식 설정이나 운영용 권장 수치가 아닙니다. 앱의 원래 timeout·실제 외부 Yahoo WebSocket·브로커·실서비스 자동 복구 동작은 변경하거나 검증하지 않았습니다. [Session89 증거와 제한](../../.ai-context/phases/phase-03/2026-12-07-89.md).

## Session 88 — 여러 OS 프로세스의 잠금 경합 및 강제 종료 후 복구

Session86/87이 단일 프로세스의 커밋 전후 강제 종료를 구분했다면, Session88은 **독립 Python 프로세스 2개 이상이 동일 PostgreSQL 잠금에 경합하는 순간**의 복구를 검증합니다. 실제 데이터베이스가 두 번째 프로세스를 `Lock` 대기 상태라고 보고했는지 확인한 후, 첫 미커밋 프로세스를 강제 종료합니다. 그 뒤 기다리던 경쟁자는 저장된 Publisher Journal/Inbox/Ack 및 Run별 Receipt/Outcome을 다시 검증해 전진해야 합니다. **단순 프로세스 실행 순서를 동시성 증거로 취급하지 않습니다.**

글로벌 Inbox와 Market Ack는 각각 별도 DB 커밋 경계이므로, 한쪽의 성공만으로 Stop 평가/완료를 추정해서는 안 됩니다. Run별 Receipt·Stop·Completion은 같은 Run을 두 프로세스가 다루더라도 기록을 한 번만 남기고, **서로 다른 Owner Run은 별도의 Run 잠금**으로 독립 진행할 수 있어야 합니다. 실제 폐기 PostgreSQL 17 통합시험에서 다섯 경계를 검증했으며 신규 시험 1건이 통과했습니다. 단일 Run과 글로벌 Consumer의 잠금 직렬화는 운영용 자동 supervisor나 모든 시장 이벤트의 수신 보장을 뜻하지 않습니다. 이번 Session88은 Phase2 Yahoo WebSocket 수집이나 실거래를 수행하지 않았습니다. [Session88 세부 증거](../../.ai-context/phases/phase-03/2026-12-07-88.md).

## Session 87 — 커밋 후 응답을 받지 못한 Publisher 작업의 재실행

Session86은 OS 프로세스가 커밋 **전**에 종료되면 해당 트랜잭션이 모두 롤백되는지를 확인했습니다. Session87에서는 반대로 **커밋 성공 이후, 결과를 응답하기 직전** 프로세스를 종료했습니다. Inbox/receive checkpoint, Market Ack/ack checkpoint, 각 Run의 Receipt, Stop Outcome·terminal, Completion/cursor를 독립된 PostgreSQL 연결로 커밋 사실부터 확인한 뒤에만 시험용 프로세스를 종료합니다. 그런 다음 새로운 Python 프로세스를 실행합니다.

재시작 시 가장 중요한 것은 이전 호출의 성공 여부를 반환값만으로 추측하지 않는 것입니다. **원본 Journal 및 별도 DB에 실제 커밋된 Inbox/Ack, Run-local Receipt/Outcome/Completion을 검증한 다음** 누락된 부분만 다시 처리해야 합니다. Inbox를 커밋했더라도 Ack가 없다면 참조 수신 상태까지만 성공한 것이며, Stop을 처리 완료했다고 판단해서는 안 됩니다. 반대로 Ack까지 이미 커밋했다면 재호출하여 같은 Ack를 두 번 생성해서는 안 됩니다. 위조한 공통 Inbox 증거는 재시작 이후에도 Stop 이전에 Fail-Closed됩니다. 두 DRY_RUN의 기록은 각각 독립적이고, Action attempt는 0입니다.

이것은 **폐기 PostgreSQL 17의 프로세스 종료/재시작 검증**이며, 서비스 감독자·무중단 운영·시장 WebSocket 자동 수집·실제 원본 데이터의 완전성이나 외부 거래 전송을 검증한 것은 아닙니다. 사용자가 Phase2 Yahoo WebSocket 실측을 밤으로 연기했으므로 Session87에서는 실행하지 않았습니다. [Session87 상세 결과](../../.ai-context/phases/phase-03/2026-12-07-87.md).

## Session 86 — 실제 OS 자식 프로세스 종료 후 Publisher 복구 시험

Session85는 새 DB 연결을 통한 롤백·재시도까지만 확인했습니다. Session86에서는 **별도 OS Python 프로세스**에서 실제 DRY_RUN/Market SQL을 기록한 뒤 COMMIT 직전에 해당 테스트 프로세스를 강제 종료하고, 새 프로세스에서 재실행했습니다. 검증 경계는 (1) 글로벌 Inbox, (2) 분리된 Market Ack, (3) Run-local Receipt, (4) Stop-first Outcome·terminal, (5) Completion·cursor입니다. 두 독립 Run은 같은 Market 원본을 참조하더라도 Run별 하나의 Receipt/Stop/완료 증거만 만들고, 주문 실행 시도는 0건입니다. 글로벌 Publisher Journal에는 seed/기준가 등 여섯 이벤트가 존재하므로 전체 Inbox/Ack 수와 Run별 Receipt 수를 혼동하지 않아야 합니다.

Windows venv Python 리다이렉터를 고려해 테스트에서 **해당 자식 프로세스 트리만 taskkill /T /F로 종료**합니다. 이것을 운영용 일반 종료 명령으로 사용하거나 Phase3 서비스 자동 복구가 구축됐다고 판단하면 안 됩니다. 테스트 부모 프로세스만 재시작 컨트롤러를 흉내 낸 것이며, 실제 systemd/Compose supervisor·장기 상시 스케줄러, 운영 OIDC/HTTPS, 실측 시장 데이터·Yahoo WebSocket 및 브로커 검증은 미완료입니다. 사용자가 Phase2 WebSocket 테스트는 밤으로 미루라고 지시하여 Session86에서는 외부 수집을 수행하지 않았습니다. [Session86 실측과 범위](../../.ai-context/phases/phase-03/2026-12-07-86.md).

## Session 85 — 복수 Run의 Publisher 수신·Stop 평가·처리 완료 재시도

같은 Publisher Journal 이벤트를 **두 Run이 수신하더라도 처리 완료는 각 Run별로 따로** 기록됩니다. Market의 단일 Inbox/Ack 원장에 한 번 저장되었다는 사실만으로 두 Run의 Stop이 평가되거나 완료되었다고 보지 않습니다. 각 Run에 고정된 Genesis/Receipt→Outcome→Completion 원본 해시와 일련번호를 검증해야 합니다.

폐기 PostgreSQL17에서 명시적인 DB 수신/후속 Ack, Run별 Receipt 캡처, Stop-only 평가, Completion 대사의 **각 커밋 직전 실패**를 주입했습니다. 실패한 트랜잭션은 커서/터미널 증거를 남기지 않으며, 새 DB 연결에서 재시도할 때 저장된 원본과 Run-local 증거를 다시 검증합니다. 같은 Run에 대한 두 개의 경쟁 호출도 중복 Receipt/Outcome/완료 기록을 만들지 않는지 테스트했습니다. 공통 Inbox 원본 해시를 위조하면 양쪽 모두 Stop을 진행하지 않습니다. [Session85 테스트·결과](../../.ai-context/phases/phase-03/2026-12-07-85.md).

이 내용은 **검증용 합성 DRY_RUN의 재연결 결과**이지 자동 재시작 관리, 원본 공급자 데이터의 완전성, Keycloak/OIDC 로그인, HTTPS 브라우저 실행이나 실제 거래 사용 지침이 아닙니다. 장애 시 단순 Ack만 보고 평가를 완료 처리하거나 누락된 원본을 생성·건너뛰면 안 됩니다. 새로운 자동 Worker·원격 배포는 추가되지 않았습니다.

## Session 84 — Owner 승인부터 Publisher Stop-first까지 연결 검증

격리 PostgreSQL17에서는 기존 Owner 세션·CSRF 검증과 `/api/v1/strategy/dry-runs` 등록, `/mixed-sequence/seed`, `--publisher-fenced-enroll`, `--capture-next-publisher-event`, `--interrupt-only`를 **실제 지원되는 코드 경로로 연결**했습니다. DRY_RUN에 생성된 Receipt는 `event_origin`과 원본 Journal/Inbox/Ack에 바인딩되고, Stop-only는 저장된 첫 Receipt만 순서대로 평가합니다. 저장된 Inbox 해시가 변조되면 별도 감사가 먼저 거부하여 Stop/Outcome/Intent가 추가되지 않습니다. 정상 복구 후 Stop은 한 번만 기록되며 Session76의 처리 완료 대사가 `stopped`를 증명합니다. **Action attempt 0**, 실제 거래 0입니다.

이 검증은 **폐기 DB에만 사용한 합성 NY 장중 시계·가격 데이터와 서버가 발급한 테스트 세션**으로 실행되었습니다. 실제 OIDC/Keycloak 로그인 절차, HTTPS 브라우저, 외부 가격 데이터 공급자 및 운영 스케줄러 배포는 해당 테스트에 포함되지 않았습니다. 새 운영 기능을 켜는 절차가 아닌 로컬 회귀 검증이며, 별도 승인 없는 LIVE/주문 실행은 불가능합니다. [Session84 검증 기록](../../.ai-context/phases/phase-03/2026-12-07-84.md).

## Session 83 — Publisher 복구 전체 검증 최대 1,024개

Session83부터 **등록된 Run의 전체 Publisher Receipt를 128개 단위로 다시 검증하는 최대 수가 512개에서 1,024개로 확대**됩니다. `--audit-publisher-recovery --once` 및 기존 Publisher 캡처·Stop-only 검증 명령은 그대로 사용합니다. 실제 저장된 Market Journal 원본, Inbox/Ack, 모든 과거 Receipt 해시/시간/이벤트 순번/원본 typed+DB 해시, 평가된 Outcome 및 Stop-first를 초기 Genesis부터 **하나도 건너뛰지 않고** 확인합니다.

1,024개가 이미 저장된 Run에서 **1,025번째 Receipt 신규 수집은 사전 거부**합니다. 이후에도 저장된 1,024개를 읽기 전용 감사하거나 Stop-only로 처리할 수 있습니다. 1,025개 이상 기록·원본 변조·타임아웃 시 Fail-Closed입니다. 로컬 폐기 PG17에서 합성 513개, 1,024개 범위도 기본 DB timeout 이내에 통과했지만 운영 서비스 성능을 보장하지는 않습니다. 기존 `publisher_workflow_checkpoint`는 **저장된 Outcome 처리 위치**이지 변조 방지 독립 서명이 아닙니다. 따라서 이전 기록을 생략하는 영속 Checkpoint는 **미구현**이며, [독립 서명·외부 불변 증거 보관 설계](../development/PHASE3_PUBLISHER_PREFIX_ATTESTATION.md)만 검토 중입니다. [Session83 세부 결과](../../.ai-context/phases/phase-03/2026-12-07-83.md).

## Session 82 — Publisher 전체 복구 감사 성능·기본 DB 제한

Publisher Genesis Anchor가 있는 Run의 `--audit-publisher-recovery --once`, `--capture-next-publisher-event --once`, `--interrupt-only --once`는 **최대 512 Receipt, 128개 페이지 전체 검증**을 그대로 수행합니다. Journal이 이미 읽고 검증한 원본 Event를 다시 조회하지 않도록 변경했지만, 원본 typed/DB 해시·Inbox/Ack·Stop-first·과거 Outcome 무결성 검증은 생략하지 않습니다. 기존 CLI의 statement **5초**, DRY_RUN 트랜잭션 **15초**, Market 트랜잭션 **10초** 제한은 유지됩니다. 로컬 disposable PostgreSQL17의 합성 129 Receipt 감사에서는 변경 전 1.451초, 변경 후 0.941초를 각각 측정했고, 512 Receipt 전체 감사는 **5.742초**에 통과했습니다. 이는 실사용 성능 보장이나 클라우드 SLA가 아닙니다. [Session82 측정·검증 기록](../../.ai-context/phases/phase-03/2026-12-07-82.md).

## Session 81 — Publisher 복구 감사 128개 페이지 분할, 총 512개

기존 `--audit-publisher-recovery --once` 명령과 `--capture-next-publisher-event --once`, `--interrupt-only --once`는 동일한 검증된 Genesis Anchor를 사용합니다. Session81부터는 등록된 Receipt가 128개를 넘더라도 **128개씩 순서대로 나누어 모두** 검증합니다. 새 최대 범위는 **Run당 512개 Receipt**입니다. 이전 페이지의 마지막 Receipt 해시와 시간, Stop 여부가 다음 페이지에서 계속 검증되며, 앞부분이 변조된 경우 뒷부분이 정상이어도 감사 전체가 거부됩니다. Session76 처리 완료 대사 명령도 **이미 저장된 이전 모든 Receipt/Outcome의 전수 감사가 성공해야만** 다음 완료 커서를 전진시킬 수 있습니다.

명령과 환경변수는 Session80과 동일하며, 운영 배포/자동 실행은 추가되지 않았습니다. **512개 초과, DB timeout, 원본/Receipt 누락 시 Fail-Closed**입니다. 129개 실제 PostgreSQL 통합 테스트는 테스트 전용 긴 DB timeout을 사용했으므로, 실사용 환경에서 15초 이내의 처리 속도가 보장된 것은 아닙니다. [Session81 테스트 및 잔여 제약](../../.ai-context/phases/phase-03/2026-12-07-81.md).

## Session 80 — Publisher Run 전체 Receipt 복구 감사 (읽기 전용)

Publisher Anchor를 등록한 private DRY_RUN Run은 이제 원본을 새로 수집하거나 기존 Stop Receipt를 평가하기 **전에**, 등록 이후 저장된 모든 Receipt/Outcome을 오래된 순서부터 재검사합니다. 별도 명시 명령도 제공합니다.

```powershell
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_mixed_clock_cli <RUN_ID> --audit-publisher-recovery --once
```

기존 owner OIDC/import/Run 권한 및 `AUTOAXE_APP_RUNTIME_DSN`, `AUTOAXE_DRY_RUN_RUNTIME_DSN`, `AUTOAXE_MARKET_READ_DSN`, `AUTOAXE_OWNER_SUBJECT_REF`이 필요합니다. 원본 `0071` Anchor가 존재해야 하며 terminal Stop된 Run도 **읽기 전용 감사**는 가능합니다. 결과는 저장된 `receipts`, 이미 평가된 `outcomes`, `terminal` 상태를 알려주며 커서·Receipt·Outcome·Intent를 새로 생성하지 않습니다. 빈 Run은 Inbox/Ack가 아직 초기화되지 않았더라도 `0/0` 증거로 확인할 수 있습니다. 단, 이 결과는 현재 시장/Stop 승인이나 과거 상태 재생이 아닙니다.

Session80 당시에는 감사가 **최대 128개 Receipt**까지만 가능했으나, **현재는 Session81의 128개 단위 분할·총 512개 상한**이 적용됩니다. 이후 상한 초과는 `Conflict`로 차단합니다. 일시적으로 수집이 오래 밀렸거나 다른 원본이 사이에 발행되면 자동 건너뛰기·재등록·역산을 하지 않습니다. 그리고 Market Publisher Journal/Inbox/Ack의 PostgreSQL JSONB 해시와 현재 ScalarRef의 typed canonical 해시는 **서로 다른 해시 기준**이므로 직접 비교하지 않고 각자 검증된 원본에 결합됩니다. [Session80의 자세한 범위와 검증](../../.ai-context/phases/phase-03/2026-12-07-80.md).

## Session 79 — Publisher로 등록한 Run의 수집·평가 경로 제한

Session78의 `--publisher-fenced-enroll`로 등록한 **Publisher Anchor 보유 Run**은 이제 수집 경로를 변경할 수 없습니다. 원본을 기록할 때는 `--capture-next-publisher-event --once`만 허용합니다. `--capture-interrupt`, `--capture-next-market-event`, Market vector, Group/Mixed, 일반 `--evaluate` 및 시계/자동 Worker 옵션은 이 Run에서 거부됩니다. 이 차단은 현재 Market 스냅샷을 취득하기 전에 적용됩니다. 구형 *미등록 Anchor* Run은 기존 명시적 옵션을 그대로 사용하지만, Anchor 없이 Publisher-capture를 사칭할 수는 없습니다.

```powershell
# 이전 절차대로 fresh Run 등록 + 명시적 Publisher Capture / reference Ack 후
# 저장된 Receipt의 Stop-first 순서 평가만 별도로 수행:
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_mixed_clock_cli <NEW_RUN_ID> --interrupt-only --once
# 실제로 저장된 Outcome에 대해서만 Run-local 처리 완료 증거 대사:
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_publisher_processing_cli --once --run-id <NEW_RUN_ID>
```

이 `--interrupt-only`는 **이미 저장된** Receipt를 Run 순서대로 평가할 뿐, 별도의 현재 Market Quote를 새로운 부정(Stop FALSE) 증거로 취급하지 않습니다. 첫 TRUE Stop에서 중단하고 UNKNOWN은 주문 승인 조건이 아닙니다. 일반 Action-Mixed 자동 실행/Intent 생성 기능을 Publisher-armed Run에 적용하려면 아직 별도의 검증 및 설계가 필요합니다. Session79 구현은 DRY_RUN 증거 보강이며 운영 Poller/실주문 활성화가 아닙니다. [기술 검증](../../.ai-context/phases/phase-03/2026-12-07-79.md).

## Session 78 — Publisher Fence를 위한 최초 Run 등록 경계

Session 77의 Publisher-fenced 수집은 **신규 등록 시점에 검증된 Journal 시작 순번이 없으면 첫 이벤트 이전의 누락을 증명할 수 없습니다**. 이에 따라 Session78 `0071_publisher_capture_anchor`에서 변경된 새 절차는 **기존 Run을 뒤늦게 등록하는 것이 아니라**, 아래와 같이 신규 Action-Mixed Run의 첫 등록과 동시에 Publisher 경계를 영속 저장하는 것입니다. 시리즈 1개와 고정 Group 구성, 현재 완전한 ready·권한·출처 증거가 필요합니다.

```powershell
# 이미 seed를 기록했지만 아직 enrolled 되지 않은 새로운 private DRY_RUN
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_mixed_clock_cli <NEW_RUN_ID> --enroll --once --refresh-scope ratios --dry-run-intents --publisher-fenced-enroll
```

기존 Action-Mixed의 owner/Run 권한 확인 및 최초 독립 Stop 평가와 **같은 DRY_RUN 트랜잭션**, **같은 Market REPEATABLE READ snapshot**에서만 `workflow.publisher_capture_anchors`에 시작 head, source 원본 ID/버전/해시, enrollment 해시가 저장됩니다. 이미 등록된 Run, 원본 이전 단계가 누락된 Run, 다른 Source/Group이 변경된 Run은 자동 복구하거나 rebase하지 않고 거부합니다. 이후 `--capture-next-publisher-event --once`는 **첫 이벤트부터** 반드시 이 head의 바로 다음 순번이면서 seed source의 +1 버전이어야 합니다. 어떤 intervening Publisher 이벤트도 건너뛰지 않습니다. Session75의 `reference_inbox/Ack`는 별도 COMMIT 선행, Session76의 처리 완료 Checkpoint는 실제 Outcome 소비가 끝난 뒤에만 가능합니다. 임의 LIVE/실거래/운영 스케줄러 활성화는 하지 않습니다.

## Session 77 — Publisher 원본과 연결된 단일 Scalar Receipt 수집 (명시적 1회)

기존 `workflow_mixed_clock_cli`에 `--capture-next-publisher-event --once`가 추가됐다. 등록된 private Action-Mixed Run 하나에서 **현재 Market 스냅샷이 완전히 ready인 단일 Scalar +1 원본**만 대상으로 한다. Session75의 DRY_RUN reference Inbox와 Market Ack가 이미 독립 COMMIT된 원본이고 Journal hash·버전·연속성까지 증명될 때에만 원래 `0063` Interrupt Receipt를 추가한다. 아직 Ack가 없거나 더 최근 Publisher 이벤트가 먼저 존재하면 호출은 Fail-Closed한다. Run의 선행 Receipt 이후 intervening Publisher 이벤트를 건너뛰지 않는다.

```powershell
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_mixed_clock_cli <기존_RUN_ID> --capture-next-publisher-event --once
```

기존 `AUTOAXE_APP_RUNTIME_DSN`, `AUTOAXE_DRY_RUN_RUNTIME_DSN`, `AUTOAXE_MARKET_READ_DSN`, `AUTOAXE_OWNER_SUBJECT_REF` 및 최신 0071까지의 schema가 설치된 **승인된 격리 fixture** 환경이 필요하다. **Session78부터는 위의 신규 Run 원본 시작 경계 등록이 선행되지 않으면 첫 캡처를 차단한다.** 이는 새 자동 스케줄러/운영 Worker가 아니며 주문이나 Stop 결과를 계산하지 않는다. 캡처된 Receipt를 **기존 Action-Mixed Run**이 따로 평가한 뒤 영속 Outcome을 만들고, Session76의 독립 reconciliation CLI가 실제 처리 완료를 검증하는 순서다. 이전 시점의 상태나 누락 이벤트를 만들어 채우지 않는다. 병렬 Run 전체가 소진됐다는 전역 처리 보장도 없다. 운영 연결은 별도 승인 필요. [Session77 세부 검증](../../.ai-context/phases/phase-03/2026-12-07-77.md).

## 로컬 재현

Docker가 실행 중이고 기존 backend venv가 준비된 저장소 루트의 PowerShell에서 다음을 실행한다. 테스트가 자체 disposable PG17과 임시 역할/세션을 생성하고 제거하므로 운영용 환경 파일 또는 비밀값을 작성할 필요가 없다.

```powershell
apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_workflow_clock.py apps/backend/tests/test_workflow_clock_db.py apps/backend/tests/test_workflow_upgrade.py -q
```

실제 인증 BFF의 Workflow 페이지에서 저장된 정의로 새 합성 실행을 시작하고 "시계 Worker 활성화"를 명시적으로 선택한다. 기존 과거 재생 실행은 등록할 수 없다(등록 시 기존 평가시각이 DB UTC 기준 최근 5분 이내여야 한다). 이후 수동 합성 입력도 동일한 시간 범위와 현재 권한, 거래 세션 및 기한 검사를 통과해야 한다. 등록 직후 최초 시계 이벤트가 처리되기 전에는 평가를 거부한다. 자동 복귀는 없으며 수동 재생을 다시 사용하려면 Stop 후 별도 run을 시작한다.

시계 상태는 "시계 및 실행 상태 조회"에서 확인한다. `active`는 DB 등록 상태이지 Worker 프로세스가 살아있다는 보장이 아니다. `due_now=true`면 기한 처리 대기 중이므로 신규 평가를 차단한다. `failed` 또는 권한 변경 시 새 입력을 차단하며 자동 재등록하지 않는다. Stop은 기존 pending 및 임대를 무효화한다. 최초/마감/만료 이벤트는 평가 이력에 `clock:` prefix의 내부 event ID와 clock_only/clock_reset/clock_refresh_expired 결과로 기록된다. 수동 평가 API에서 이 ID namespace를 사용할 수 없다.

## 명시적 기존 인프라 통합 (선택)

아래는 운영 환경 변경 명령이 아니라 별도로 승인된 격리 fixture 환경에 적용하는 절차이다. Phase 2 배포에는 자동 포함되지 않는다.

- PostgreSQL 17의 app/dry-run/market DB가 최신 0036까지 별도 migration 역할로 갱신되어 있어야 한다. 기존 DB에 disposable bootstrap을 실행하지 않는다. 실제 적용 전에 백업 및 migration review가 필요하다. 기존 API/Worker를 종료한 뒤 migration과 새 버전 배포를 수행하며 이전 writer와 혼용하지 않는다.
- 기존 BFF OIDC/HTTPS 및 role/scope 구성을 유지한다. app runtime과 dry-run runtime의 서로 다른 DSN을 사용하며 admin, 시장 writer, 증권사 자격증명을 Worker에 전달하지 않는다. 두 DB의 private network 및 외부 egress 차단은 운영자가 독립적으로 검증해야 한다. Compose overlay 자체는 외부 네트워크의 방화벽이나 ACL을 생성하지 않는다.
- `docs/examples/phase3.env.example`을 별도 승인된 fixture 전용 설정의 참고로 사용한다. 값이 비어 있는 예제는 의도적으로 실행되지 않는다. `.env.phase3`는 Git에서 제외한다.

```powershell
docker compose --env-file .env.phase3 -f infra/compose/authorized-bff.yaml -f infra/compose/phase3-clock.yaml --profile workflow-clock config --quiet
```

검증된 환경에서 기존 BFF를 별도 승인 절차로 배포한 뒤, 같은 compose 파일 조합으로 `up -d --build workflow-clock`을 실행할 수 있다. worker의 포트는 공개하지 않는다. 단발 poll은 동일한 app/dry-run runtime DSN을 가진 환경에서 아래 명령으로 수행한다.

```powershell
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_clock_cli --once
```

`idle`은 현재 due 작업이 없다는 의미, `active`는 tick 완료, `failed`는 영속화된 실패, `lease_lost`는 만료/Stop/다른 Worker에 의한 임대 무효화를 의미한다. `--once` 성공 종료는 poll 수행 결과이며 모든 등록 run의 정상 상태를 보장하지 않는다. daemon 기본 polling 2초, lease 30초. DB clock을 기준으로 claim 후 별도 transaction에서 fencing과 권한을 재확인한다. 재시작 후 만료된 임대를 재획득한다. 외부 provider RefreshCoordinator 또는 시장 이벤트 Worker는 아직 별도 구현이 필요하다.

## 합성 이벤트 Inbox (Session 05)

수동 합성 replay run에서 "합성 평가 대기열 등록" 또는 pending generation의 "갱신 대기열 완료"를 사용한다. 등록은 평가 완료가 아니며, 별도 inbox worker가 처리한다. 동일 event ID와 payload는 기존 receipt를 반환한다. 서로 다른 payload, 역순 시각, 다른 owner, 직접 ACK, 이미 예약된 event의 직접 평가를 거부한다. 최대 open 100건/run, 전체 10000건/run; per-run FIFO. `queued/leased/committed/rejected/canceled` 상태와 evaluation_seq/사유는 API/화면에서 확인한다. Worker 처리 완료 후 "시계 및 실행 상태 조회"를 눌러 고정 정의와 최신 평가를 읽는다. Stop은 미처리 queue를 취소한다. wall-clock run에 역사적 inbox를 섞지 않는다.

```powershell
apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_workflow_inbox_db.py apps/backend/tests/test_workflow_switch.py apps/backend/tests/test_workflow_loop.py -q
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.workflow_inbox_cli --once
docker compose --env-file .env.phase3 -f infra/compose/authorized-bff.yaml -f infra/compose/phase3-clock.yaml --profile workflow-inbox config --quiet
```

마지막 두 명령은 별도 승인된 기존 fixture runtime DSN/네트워크에서만 사용한다. 테스트 자체는 임시 DB를 생성하므로 환경 파일이 필요 없다. 동일 overlay의 `workflow-inbox` 서비스는 명시 profile에서만 사용한다. daemon recent poll은 활성 수의 근거 중 하나이며 외부 시장 감시를 의미하지 않는다. 메인/Workflow 목록은 서버 집계 기반 5초 REST poll, 오류/철회 시 수치 표시를 제거한다. 수동/예약/완료된 개별 job 및 중단 run은 활성 수에 가산하지 않는다. 실제 시장 데이터 권한 및 provider 연동은 별도 단계다.

## v1 초안 변환 및 참조 대사 (Session 06)

- Workflow JSON에 기존 v1 원본을 넣고 "v1 → v2 신규 초안 변환"의 지표 매핑에 `[{"indicator_id":"VIX","series_id":"fixture-vix","unit":"index"}]`와 같이 모든 지표를 명시한다. 이는 합성 입력의 ID/단위 지정이지 실제 시장 공급자 권한이 아니다. 변환 검토에서 기존 및 신규 해시를 확인하고 초안을 열어 별도 저장한다. 기존 정의나 실행은 수정되지 않는다.
- "실행 예약 조회"의 reserved는 import/ack 미완료 상태다. 예약 복구는 동일한 고정 payload만 사용한다. 참조 해제는 mode 행이 없는 예약 또는 Stop 감사와 모든 열린 작업 부재를 검증한 imported run에만 허용한다. abandoned/released ID는 재사용하지 않는다. released 실행은 이력 조회만 가능하다.
- "참조 및 버전 조회"에서 최신/과거/보관된 버전과 노드별 incoming/outgoing 및 등록 초안 참조를 확인한다. 과거 버전을 보관하려면 해당 버전의 예약 해제 및 참조하는 부모 버전/열린 서버 초안 정리가 먼저 필요하다. 보관 시 새 실행·참조는 차단되고 역사 원장과 고정 해시는 보존된다. 전체 Workflow/그룹 보관에도 현재 참조의 서버 검사가 적용된다. 등록되지 않은 로컬 초안은 참조 registry에 포함되지 않는다.

```powershell
apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_workflow_migration.py apps/backend/tests/test_workflow_db.py apps/backend/tests/test_workflow_upgrade.py -q
```

## SSE 및 시장 입력 미리보기 (Session 07)

- 개요 /dry-runs-stream 및 실행별 /dry-runs/{run_id}/stream에서 SSE 연결, 서버 확인 시각, 평가 순번, raw/effective 결과, hit/required hits, 선택 port, reset/expiry를 조회한다. 권한 변경·단절·순번 오류 시 이전 수치를 제거하며 REST 대체 조회는 별도 상태로 표시한다. 재접속은 전체 snapshot부터 시작한다. 스트림 순번은 평가 원장의 영속 순번이 아니다. 중간 이력은 "이력 조회"를 사용한다.
- GET /api/v1/strategy/dry-runs/{run_id}/market-preview (API only)는 configured owner의 지표/Workflow 읽기 권한 및 별도 market read DSN이 필요하다. 고정 정의의 scalar 입력 준비 상태와 승인/출처/시각/ID를 조회한다. ready는 읽기 전용 preview이며 실제 평가 허용이 아니다. source 권한/TTL/health 불확실 및 group baseline·intent price mapping 미지원은 차단 또는 unsupported로 표시한다. 공급자 호출/데이터 복제/주문 생성 없음.
- 재현: `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_workflow_stream.py apps/backend/tests/test_workflow_db.py -q`. 테스트의 권한·데이터는 폐기 DB에만 생성된다.

## 시장 원장 capture 및 과거 조건 검증 (Session 08)

- POST /api/v1/strategy/dry-runs/{run_id}/market-captures/{request_id}는 configured owner와 workflows:run/read, indicators:read 및 CSRF를 요구한다. 동일 request ID와 동일 refresh 옵션은 기존 receipt를 반환한다. 다른 옵션으로 재사용하거나 다른 open 요청은 거부하며 5초 DB admission interval과 30초 deadline이 적용된다.
- GET 동일 경로에서 queued/leased/captured/rejected/canceled 및 immutable reference manifest를 조회한다. captured는 요청 처리 완료이며 모든 입력 ready를 의미하지 않는다. 시장 스칼라 값은 mode DB에 저장하지 않는다.
- GET 동일 경로 + /check는 complete capture의 exact observation ID/revision 및 현재 source 권한을 확인하고 원래 snapshot hash를 검증한다. 상태 없는 level indicator/logic/branch/condition-only graph만 지원한다. 원래 as-of의 historical check이며 상태·Intent·실행 평가 순번을 바꾸지 않는다. 현재 신호로 사용하지 않는다.
- 기존 별도 DB/내부 네트워크에만 명시적으로 `workflow-market-capture` Compose profile 또는 `python -m autoaxe.entrypoints.workflow_capture_cli --once`를 사용한다. app/dry-run runtime DSN, market read DSN, configured owner가 필요하다. 외부 수집 권한이나 provider transport는 사용하지 않는다.
- 재현: `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_workflow_db.py apps/backend/tests/test_workflow_committed_check.py apps/backend/tests/test_workflow_upgrade.py -q`. 폐기 PG17에서만 실행한다.

## 기존 승인 폴링 갱신 연동 (Session 09)

- 실행 상세의 "시장 스냅샷 및 갱신 요청"을 열어 읽기 전용 스냅샷을 요청하고 동일 ID로 상태를 조회한다. 새 갱신 요청은 새 ID와 명시적 확인을 요구한다. 조회 오류 시 기존 결과가 제거된다. 자동 POST 재시도는 없다.
- POST 동일 경로에 `?refresh=true`를 명시해야 갱신을 허용한다. 운영 worker도 `--dispatch-approved --poll-scope yahoo-treasury`처럼 별도로 지정한 승인 scope 및 market runtime DSN이 있어야 한다. 기본 `refresh=false`는 갱신 worker가 활성화되어 있어도 Job을 생성하지 않는다. 기본 read-only worker가 refresh 요청을 받으면 dispatch_not_configured로 거부한다.
- 선택적 `infra/compose/phase3-market-refresh.yaml` overlay는 기존 authorized-bff + phase3-clock overlay에 추가하며 기존 capture service의 command와 별도 시장 runtime DSN을 지정한다. `AUTOAXE_WORKFLOW_POLL_SCOPE`는 ratios, yahoo-treasury, treasury-fallback 중 검수·승인된 범위만 사용한다. 이 overlay는 실제 provider 활성화 명령이 아니며 승인된 별도 polling worker가 있어야 처리된다. 두 capture 모드를 동시에 기동하지 않는다. DB-only capture worker에 provider credential/egress network를 추가하지 않는다.
- 기존 Job, cadence, source circuit을 공유하므로 수집 주기를 단축하지 않는다. polling daemon의 `--interval`은 queue 확인 주기(기본 60초, 1~60초 허용)이지 provider quota 또는 TTL이 아니다. 30초 capture deadline 안에 Job이 끝나지 않으면 요청이 거부될 수 있다. Stop·권한 변경은 새 capture/dispatch를 차단한다. 다른 요청과 공유된 polling Job은 임의 취소하지 않는다. admission receipt의 job ID는 외부 호출 성공을 보장하지 않는다.
- 이번 범위는 명시 capture 요청의 coordinator이다. 조건 달성 자동 trigger/실행 갱신 재평가 및 전용 WS/기타 수집기 연동은 후속 범위다. 실제 권한 변경·provider 통신 없이 폐기 DB에서 시험한다.

## 상태형 조건 sequence 및 1회 자동 갱신 (Session 10)

- "시장 스냅샷 및 갱신 요청"에서 확정 스냅샷을 순서대로 선택하여 "상태형 조건 평가 추가"를 누른다. POST /api/v1/strategy/dry-runs/{run_id}/market-captures/{request_id}/sequence; GET 같은 경로로 결과 및 generation 상태 조회. 승인된 owner의 workflows:read/run 및 indicators:read, POST에는 CSRF가 필요하다.
- level/cross/change/reversal, latch, sequence, logic, branch/switch, wait/timeout/cooldown, 조건용 하위 workflow를 지원한다. 그룹·intent·stop·controlled loop graph는 이 경로에서 거부한다. 실행 DB에 시장 원본 값과 memory 값을 저장하지 않고 원본 capture 참조·결과 hash만 기록한다. 동일 request ID 재시도는 원래 ordinal 및 현재 generation 상태를 반환한다. 다른 auto_refresh 옵션은 충돌이다.
- 최대 32개 capture/1024 point이며 capture의 앞선 기록을 생략하거나 as-of를 역행할 수 없다. 불완전한 확정 capture는 UNKNOWN을 재생한다. rejected/canceled gap 이후에는 동일 sequence append를 차단하므로 새 run으로 시작해야 한다. 기존 원본의 보존 기간 종료·권한 변경·해시 불일치는 replay를 차단한다. 이력 조회는 수동이며 실제 wall-clock/시장 event stream이 아니다.
- "조건 달성 시 1회 자동 갱신" 또는 POST `?auto_refresh=true`는 최신 15초 이내 capture의 새 유효 root graph indicator 달성에서 나머지 series의 generation을 만든다. 별도 승인된 polling worker 설정이 필요하고 기존 source 권한/cadence/circuit을 그대로 준수한다. 재평가의 결과는 추가 generation을 생성하지 않는다. 후속 ID는 조회 전용이며 별도 POST로 생성하거나 평가할 수 없다.
- generation의 queued/leased/applied/rejected/canceled를 조회하고 "후속 스냅샷 ID 선택" 후 상태형 평가를 조회한다. applied는 후속 평가가 완료됐다는 뜻이며 TRUE 또는 주문 성공이 아니다. 실패/미설정/차단은 주문 및 후속 평가를 허용하지 않는다. 실제 실행 원장의 평가 순번/Intent와 별개이며 자동 거래·실시간 운용 신호가 아니다.
- 재현: `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_workflow_db.py apps/backend/tests/test_workflow_committed_sequence.py apps/backend/tests/test_workflow_committed_check.py apps/backend/tests/test_workflow_upgrade.py -q`.

## 확정 일봉 그룹 비교 및 서버 초안 (Session 11)

- 그룹 화면의 시장 원장 일봉 그룹 비교에서 저장된 그룹과 기준/비교 거래일을 선택한다. XNAS:NVDA:equity, ARCX:QLD:etf만 명시적으로 지원한다. 기존 XNYS에 QLD를 잘못 매핑하지 않는다. GET /api/v1/strategy/groups/{group_id}/daily-market-preview?version=1&current_session=2026-11-25&baseline_session=2026-11-24. configured owner, groups:read/indicators:read 및 source storage/trading grant가 필요하다. 실제 수집을 요청하지 않는다.
- 공급자 조정 종가와 확인된 session close를 사용한다. source_event_at을 추정하지 않으며, 현재 조회 시점에 이미 수신/저장된 최신 revision을 확인한다. 누락, 휴장, 불명 조정 세대, 최신 invalidation 및 권한 변경은 UNKNOWN. 전체 coverage 미충족 시 평균 등 그룹 집계는 null이다. 일봉 비교 기간은 최대 366일이며 자동 기준일 선택 및 실제 장중 가격은 미지원. 시장 가격을 원장에 복제하거나 fixture input으로 변환하지 않는다.
- Workflow 편집기의 "서버 초안 등록"으로 유효한 그래프를 실행 버전과 별도로 저장하고, "서버 초안 조회"로 다른 브라우저에서도 같은 owner의 초안을 열 수 있다. 초안 등록/갱신은 workflows:write 및 CSRF, 조회는 workflows:read를 요구한다. 등록된 초안은 실행 불허이며 실제 버전 저장은 별도 작업이다.
- GET /api/v1/strategy/workflow-drafts 및 GET/PUT/DELETE /workflow-drafts/{draft_id}. PUT에는 expected_revision, base_version, definition(workflow_version=base_version+1)을 지정한다. DELETE에는 expected_revision query와 명시 확인이 필요하다. 열린 초안의 현재 revision은 group/child/base 참조를 보호한다. revision 변경·닫기는 이전 기록을 삭제하지 않는다. 등록되지 않은 브라우저 변경은 보호하지 않는다.

## 확정 시장 이벤트 reference ingress (Session 14, CLI 전용)

- migration 0038을 app/market/DRY_RUN 등 모든 DB에 적용한 뒤 같은 버전의 API/worker를 사용한다. configured owner, app/dry-run runtime DSN 및 market read DSN 필요. 새 scalar condition-only DRY_RUN의 run ID를 사용한다. source storage/trading grant를 임의 활성화하지 않는다.
- 명시 등록: `python -m autoaxe.entrypoints.workflow_market_ingress_cli <run_id> --enroll`. 등록은 현 market series version을 기준점으로 고정하고 종료한다. 이전 이벤트를 자동 재생하지 않는다. 동일 등록 재시도는 기준점을 유지한다.
- 1회 수신: `python -m autoaxe.entrypoints.workflow_market_ingress_cli <run_id> --once`. 명시 반복 수신은 `--interval 5` (1~60초)이며 외부 수집 주기와 관계없다. 실제 운용 기동은 별도 판단. 기존 Compose profile 자동 활성화 없음.
- DRY_RUN의 `workflow.market_ingress_runs`, `workflow.market_ingress_series`, `workflow.market_ingress_refs`에서 권한 있는 read role로 상태/기준 버전/최종 수신 버전/참조 상태를 조회할 수 있다. scalar/metadata는 복제하지 않는다. ready는 수신 시점의 reference 검증 결과이지 주문/실행 허용이 아니다. stale/late/미확인 품질은 unknown, gap/권한 변경/무결성 오류는 blocked. Stop 후 신규 수신 불허, blocked 상태에서 기준점 덮어쓰기로 재개하지 않는다.
- 이 worker는 provider 호출, Job 생성, 시장 원장 ack/수정, 평가 상태 변경, Intent 생성·실제 주문을 수행하지 않는다. 기존 capture/sequence 및 합성 실행과 분리된 ingress 준비 단계. 원본 권한/TTL/health는 실제 후속 평가에서 별도 재검증해야 한다.
- 검증: `uv run --project apps/backend --locked pytest apps/backend/tests/test_workflow_market_ingress.py -q`. 폐기 DB와 합성 원장 후보만 사용한다.

## 시장 이벤트 조건 소비 (Session 15)

- 0039 migration 적용 후 동일 버전의 API/worker 사용. 새 condition-only run에서 --enroll 후 기존 ingress CLI 수신을 실행하고 별도 명시 `python -m autoaxe.entrypoints.workflow_market_ingress_cli <run_id> --evaluate --once`로 수신 참조를 평가한다. 반복 소비는 --evaluate --interval 5. 등록 및 평가 옵션은 동시에 사용하지 않는다. 운영 자동 기동 없음.
- 기존 fixture eval_seq와 독립적인 workflow.market_ingress_evaluations의 ordinal/as_of/frame/projection/result_hash를 권한 있는 read role로 확인한다. 수치나 상태 메모리를 저장하지 않으며 재시작 시 immutable original refs를 통해 이전 상태를 복원한다. ready는 평가 당시 증거이며 현재 주문 신호가 아니다. waiting_ingress면 먼저 수신을 완료하고 다시 평가. 새 event 없이 idle이면 새 frame/clock 평가 없음. 복수 미처리 event가 동일 series에 있으면 해당 series UNKNOWN, 새 같은 series event 이전까지 임의 승격하지 않음.
- 하나의 run에 기존 fixture/clock/inbox/capture/sequence append를 섞지 않는다. 최대 32 frames/32 신규 refs per frame, 초과 및 권한/무결성 오류 blocked. 독립 clock/expiry, 장기 checkpoint rotation, BFF/SSE와 주문 의도·group/price/refresh 연동은 후속. provider/외부 주문 없음.

## 시장 조건 독립 Clock (Session 16)

- 0040 적용 후 기존 ingress 수신 및 --evaluate worker와 별개로 `python -m autoaxe.entrypoints.workflow_market_ingress_cli <run_id> --clock --once` (반복은 --clock --interval 5). 같은 run 및 권한/DB DSN 필요, 명시 구동만 가능. --enroll/--evaluate/--clock 동시 옵션 불가. 기존 fixture clock과 혼용하지 않는다.
- 첫 committed event frame 이후 clock은 실제 DB 시각에서 due deadline/거래일 경계/ready 손실만 기록한다. ingress lag 중에도 clock 전이 가능하며 cursor를 전진시키지 않는다. 시장 수신/평가는 기존 worker가 별도 처리한다. clock의 projection은 UNKNOWN/UNEVALUATED 및 source_quality_ok=false, 현재 거래 신호가 아님. wait/timeout/cooldown 기한은 다음 유효 event에서 조건 재평가 필요. session/epoch 경계 또는 연속성 단절에서 이전 ready 입력과 wait를 무효화한다.
- event frame 32개 + clock frame 32개 (총 최대 64), 새 event refs 32개/frame, 초과 blocked. 불변 record와 replay hash 보존, 기존 frame에는 kind가 없다. 독립 worker health/장기 checkpoint rotation 및 BFF/SSE monitor는 후속. 독립 만료 효과를 위해 clock worker를 별도로 실행해야 하며 운영 자동 배포/공급자 호출/주문 생성 없음.

## 확정 시장 모니터링 (Session 17)

- 0041 migration 및 동일 버전 API/worker/web 사용. 기존 DRY_RUN 목록에서 committed run을 선택하거나 실행 ID로 조회한다. market 등록 실행은 COMMITTED/COMMITTED_BLOCKED 또는 STOPPED로 별도 표기하고 합성 활성 수 집계에는 포함하지 않는다. 기존 합성 입력/스냅샷은 committed run 상세에서 숨기며 Stop은 유지.
- owner 및 workflows:read/indicators:read 세션의 REST live-view 및 SSE에서 마지막 market/clock 평가의 ordinal/as_of/조건 raw/effective/hit/reason, 각 series의 baseline/received/evaluated/last ingress poll head와 대기량을 읽을 수 있다. 입력 수치/market raw 복제 없음. 과거 평가 결과는 현재 신호/주문 가능성을 뜻하지 않는다.
- 최근 성공 poll 확인은 active run 및 서버 기준 120초 이내다. 1회 실행도 해당하며 프로세스 생존 보장 아님. blocked/stopped/권한 변경 및 stale poll을 확인한다. head는 마지막 성공 ingress snapshot으로 현재 시장 원장과 다를 수 있다. 새 입력/Clock 처리에는 기존 명시 CLI가 필요하고 자동 기동/health barrier 없음.

## 거래주기 Reset Checkpoint 및 감사 (Session 18)

- 0042 migration 이후 동일 버전 worker/API를 사용한다. 실제 pinned calendar epoch reset을 --clock worker가 수행할 때 빈 evaluator 상태 검증 후 anchor가 생성된다. 기존 원장/참조는 삭제하지 않으며 전체 순번은 계속 증가한다.
- event32 + clock32 + 실제 reset 예약1 per segment, 전체 ordinal65536 / refs10000. waiting_checkpoint이면 --clock worker/거래주기 경계를 확인한다. 강제 reset이나 cursor 변경 금지. 다음 정상 reset까지 평가 보류; backlog >32 또는 무결성 실패는 blocked. 기존 blocked run 자동 재활성화 없음. 같은 epoch 내부 고빈도 장기 실행은 아직 미지원.
- 권한 있는 DRY_RUN read role로 `SELECT ordinal,anchor_hash FROM workflow.market_ingress_anchors WHERE run_id = <bound run ID> ORDER BY ordinal` 조회. 각 anchor 순번에 대해 `python -m autoaxe.entrypoints.workflow_market_ingress_cli <run_id> --audit-through <ordinal>` 명시 실행. active enrollment/현재 grant와 writable import 필요. audited는 해당 완료 구간의 원본 replay 성공, audit_not_found는 해당 anchor 없음, blocked는 검증 실패. 성공 시 새 평가/poll 없음. 정상 worker는 최근 anchor/suffix 검증만 하므로 과거 전체 원본 감사와 다르다. 모든 완료 구간은 순서대로 개별 감사; 데이터 retention 및 운영 부하 검증은 후속.

## Intra-epoch 상태 Checkpoint (Session 19)

- 0043 이후 동일 버전 worker/API 사용. 기존 0042 reset anchor를 유지하며 32 frame마다 state anchor 자동 생성, 실제 epoch reset 우선. 동일 거래주기에서도 reset 없이 계속 평가 가능. 기존 긴 suffix는 verified replay 후 checkpointed(새 frame 없음), 다음 poll 재개. waiting_checkpoint는 실제 clock reset 필요 등의 경우 남는다.
- scalar condition-only state의 제어 정보/child invocation 및 원본 참조만 저장. 원본 수치 직접 복제 없음. 복구 시 원본 누락/권한 변경/해시 불일치 또는 지원 한도 초과는 blocked. 최신 anchor의 참조는 과거 frame이어도 유지 필요. 최대 128 distinct refs, 900 value links, 전체 ordinal65536/refs10000 및 calendar 한도 유지. 강제 reset/수동 anchor 수정 금지.
- --audit-through는 reset 및 state anchor 모두 지원. 과거 전체 원본 감사와 최신 suffix 복구를 구분. 실제 장기 운영/부하/retention 및 health barrier 미검증.

## Worker Health & Readiness (Session 20)

- 0044 migration 이후 명시 ingress worker, --clock worker, --evaluate worker 순서로 시작. 정상 ingress/clock poll이 각각 120초 이내여야 하고 ingress recovery 이후 clock poll이 정상 완료되어야 한다. 과거 migration poll은 최초 새 poll 필요. 정상 재시작 외 수동 상태 수정 금지.
- waiting_ingress_poll / waiting_clock_poll / waiting_clock_recovery / waiting_ingress_snapshot은 새로운 시장 평가 보류, 기존 waiting_ingress는 시장 head 미수신. 모니터의 event poll result로 구분한다. 최근 poll은 process uptime/현재 source/주문 가능성의 보장이 아니다.
- clock은 이 admission과 별개로 만료/reset/ready invalidation을 처리하며, 기존 ready 값은 새로운 관측 없이 승격하지 않는다. 기존 원본 권한/TTL/health/Stop 및 checkpoint 검증 유지. 운영 자동 기동 및 실제 order barrier는 후속.

## 장중 가격·그룹 읽기 전용 Preview (Session 21)

- 0045 이후 owner의 groups:read 및 indicators:read 세션으로 `GET /api/v1/strategy/groups/{group_id}/intraday-market-preview?version=1&reference_at=<UTC timestamp>` 호출. 현재 snapshot과 동일 정규장에 속한 기준 시각을 지정한다. 현재 NVDA(XNAS)/QLD(ARCX) 명시 mapping, unadjusted USD, TTL10초 및 종목간 skew5초, strict coverage만 지원. 결과의 execution_allowed는 항상 false.
- source registry yfinance_equity_price는 기본 미승인/disabled, 기존 yfinance 승인과 별개이며 실제 provider 호출/transport/scheduling 없음. 거래 및 재배포 권한은 코드에서 차단한다. 별도 승인 및 원본 전달·권한 검증 없이 운영 활성화 금지.
- UNKNOWN은 source_permission_denied, outside_same_regular_session, collector_health_unverified, missing_or_unverified_price_pair, observation_skew 등 excluded reason과 함께 표시된다. 늦게 도착한 정정 baseline/invalidated revision은 이전 값으로 fallback하지 않는다. 0% 대체, 일봉/거래량/파생상품 대체, 수동 원장 수정 금지. UI 및 committed condition/Intent 연결은 후속.

## 확정 장중 그룹 조건 Sequence (Session 22)

- 0046 이후 단일 group version/checksum 및 동일 GroupPolicy checksum을 pin한 condition-only graph, XNYS reviewed calendar, strict unadjusted, max_age_seconds=10, max_skew_seconds=5, session_id=reference_at의 New York 날짜(YYYY-MM-DD), 같은 정규장 기준가. 지원 node: group_condition(단 return speed 제외), group_member_condition, logic, latch, condition_result. 비교 그룹/하위 Workflow/Intent/자동 worker 및 독립 Clock은 아직 미지원.
- fresh DRY_RUN import에 owner workflows:run/read, groups:read, indicators:read 및 CSRF로 `POST /api/v1/strategy/dry-runs/{run_id}/group-sequence/{request_id}` + GroupPolicy JSON. as_of는 서버 시각으로 대체. 동일 request ID 재조회는 기존 결과, 새 ID에 동일 pair면 409. GET 같은 경로는 원본 참조/해시 재생. max32 frames, source permission 변경 및 Stop 후 append 금지, 실행 불허. UI는 미연결이며 fixture 입력은 서버 guard로 차단.
- 전체 원장에는 원본 값/수익률/상태를 복제하지 않는다. 원본 권한·정합성 미충족이면 거절 또는 UNKNOWN, gap에 이전 조건 상태 초기화. 0045 source trading hard deny 유지. 공급자 호출/운영 활성화 없음. 장기 checkpoint, 독립 clock/readiness와 자동 수신은 후속.

## 그룹 상태 Checkpoint (Session 23)

- 0047 이후 기존 32-frame 전체 상한 대신 32 frame마다 immutable state anchor, 전체 65536 frame. 기존 0046 원장은 다음 append에서 검증 후 seal. 기존 frame/hash는 변경하지 않는다. 최대 128 distinct ready frames/900 value links. 같은 session 내 장기 평가 가능, 실제 운영 검증 아님.
- GET group-sequence/{request_id}는 대상 이전 anchor 및 suffix 재생. anchor 순번 request_id GET은 해당 완료 구간의 원본 replay/anchor 비교를 수행한다. 최신 복원은 모든 과거 원본 감사를 대체하지 않는다. 원본 retention 및 current permission 유지 필요. 독립 Clock/Worker/UI는 후속.

## 그룹 독립 Clock (Session 24)

- 기존 0047 worker/API 버전 일치 필요. group-sequence 최초 평가 이후 `python -m autoaxe.entrypoints.workflow_group_clock_cli <run_id> --once` 또는 `--interval 5`로 명시 실행. 기존 APP_RUNTIME/DRY_RUN_RUNTIME/MARKET_READ DSN 및 configured owner 환경변수 사용. clocked/idle/stopped 결과.
- Clock은 새 관측을 평가하지 않는다. 마지막 pair의 현재 유효성/identity 상실 시 group/member/latch continuity를 무효화하고, latch deadline 및 정규장 reset을 처리한다. history의 clock frame은 pairs={}이고 execution_allowed=false. 기존 GroupPolicy reference_at은 변경하지 않는다. source 권한/원본 검증 실패 시 중단; 수동 원장 변경 금지.
- Session 100의 제한된 예외: 관리형 Clock이 최근에 정상 동작했고 마지막 원장이 ready이며, 같은 활성 세션에서 이전 그룹 원본의 TTL만 만료된 경우, 모든 만료 원본의 신선한 연속 교체(버전 +1, 새 원본 ID, 고정 기준가·권한·매핑·달력 불변, 이전 평가 때는 아직 조회 불가(가용·저장 시각 중 늦은 값 기준), 고정 TTL·skew 충족)가 증명되고 처리해야 할 시간 만료나 대기 Refresh가 없으면 Clock은 프레임을 만들지 않는다. 그룹에서는 평균 수익률과 구성원 조건으로 한정한다. 다음 일반 평가가 새 관측을 받아 상태 연속성을 판단하며 Clock이 조건을 갱신하거나 달성을 추가하지 않는다.
- Session 101의 제한된 추가 동작: 단일 그룹(평균 수익률·구성원 조건)에서는 같은 활성 장의 실제 래치 만료와 검증된 연속 시세 교체가 겹쳐도, 만료된 래치만 정리한다. Clock은 교체 시세 자체를 평가하지 않고 증거 참조만 남긴다. 다음 일반 평가 전에 동일한 시세가 여전히 유효하고 추가 만료나 대기 Refresh가 없다면 새 Clock 요청은 idle이 될 수 있다. 근거가 달라지거나 약해지면 기존 차단을 유지한다. Mixed의 실제 만료, Action, 장 경계, LIVE 동작에는 적용되지 않는다.
- 자동 기동/heartbeat/readiness 및 market evaluation worker/UI는 아직 미지원. 실제 provider 호출/주문 실행 없음.

## 관리형 그룹 자동 평가 (Session 25)

- 0048 이후 먼저 기존 owner POST로 group sequence seed를 작성하고 `python -m autoaxe.entrypoints.workflow_group_clock_cli <run_id> --enroll` 명시 등록. 등록된 run의 auth_version 및 policy hash 고정, 신규 manual append 불가. 기존 GET audit 지원.
- 별도 process로 동일 CLI `--interval 5` (clock) 및 `--evaluate --interval 5` (event) 실행. --once 가능. clock poll 120초 이내 정상이고 recovery 완료 후 자동 평가 가능. waiting_clock_poll 또는 waiting_clock_recovery는 진행 보류. 정상 복구 frame/poll은 동일 transaction. DB-only, source fetch/transport 및 order 실행 없음.
- 최신 pair 비교, series head, TTL/health/skew/coverage 및 current permission 검증. 중간 version gap이면 기존 memory reset, 누락된 crossing 추정하지 않음. 동일 pair/반복 UNKNOWN은 idle. 다음 거래일 기준가 자동 변경 없음. UI/자동 기동 및 운영 부하 검증은 후속.

## 그룹 실행 모니터링 (Session 26)

- Workflow 실행 목록에서 COMMITTED 그룹 실행 선택. REST live-view/SSE로 그룹 평가 순번, checkpoint, manual/managed/waiting_clock_poll/stopped/authority_changed 및 최근 정상 clock/event poll을 표시. 기존 합성 실행 집계에 포함하지 않는다. scope 부족 시 확정 lane만 표시. 합성 입력/clock/capture 버튼 숨김, Stop 유지.
- `원본 검증 및 상세 조건 조회` 버튼은 해당 frame의 원본과 현재 source 권한을 재검증하는 GET 요청. 과거 raw/effective/hit/reason만 표시하며 가격·수익률은 표시하지 않는다. 새 frame, 권한 버전 변경, stream disconnect 또는 조회 실패 시 기존 상세 제거. 같은 frame에서 source permission만 바뀌면 상세 재조회 필요. 120초 최근 poll은 가동/현재 신호/실행 권한 보장이 아니다.

## 장중 그룹 비교 화면 (Session 27)

- 그룹 화면에서 저장된 버전을 선택한 뒤 시장 원장 장중 그룹 비교의 기준 시각에 ISO 8601 UTC(Z) 또는 명시적 오프셋을 입력하고 `확정 장중 가격 조회` 클릭. 서버가 동일 정규장/권한/TTL/skew/coverage를 판단한다. 실제 source 승인 전 UNKNOWN 가능. 원본 가격/수익률/refs 및 제외 사유를 표시하고 요청 실패/불일치/입력 변경 시 이전 결과 제거. 일봉/거래량 대체나 자동 조회/실행 없음.

## 스칼라·복수 그룹 혼합 조건 Preview (Session 28)

- pinned condition-only Workflow를 DRY_RUN에 import하고 owner workflows:read/groups:read/indicators:read 및 CSRF로 `POST /api/v1/strategy/dry-runs/{run_id}/mixed-market-preview`. body는 `{"policies":[{"group_id":"...","version":1,"policy":{...}}]}` 형식(모든 pinned 그룹의 실제 GroupPolicy). as_of는 서버 시각, 정책 checksum 일치 필수. 최대 8 groups/64 total members/32 scalar dependencies.
- 동일 repeatable read Market DB snapshot에서 scalar 및 group references 검증, relative reference/session/adjustment와 current/baseline skew 검사. 하나라도 불완전하면 전체 UNKNOWN. 기존 fixture/group/scalar 원장에 기록하지 않고 매번 fresh evaluation을 반환한다. 과거 stateful crossing/latch를 증명하는 API가 아니며 `execution_allowed=false`. UI/자동 worker/장기 mixed 원장 및 실제 공급원 수집은 후속.

## 혼합 참조 원장 (Session 29)

- 0049 이후 owner `POST /api/v1/strategy/dry-runs/{run_id}/mixed-sequence/{request_id}` 및 동일 경로 GET. POST body는 mixed preview와 동일한 pinned policies, workflows:run 및 CSRF 추가. 기존 fixture/clock/capture/scalar/group 실행과 혼용 금지. 최대 32 frames; 현재 권한 및 원본/해시 검증 후 전체 상태 재생. 새 ID의 동일 관측 거절, gap UNKNOWN 및 version skip 상태 초기화. Stop 이후 append 불가. 실행 불허, 실제 원본 가격/수익률 및 numeric state 복제 없음. 자동 worker/독립 clock/checkpoint/상세 UI는 후속.

## 혼합 상태 Checkpoint (Session 30)

- 0050 이후 혼합 원장 최대 65536 frames, 매 32 frames 자동 immutable anchor 저장. 기존 0049 frame/hash 유지. 최대 128 distinct evidence frames/900 value links. 스칼라·그룹·종목별·상대 비교 numeric state는 원본 참조만으로 복원한다.
- 동일 GET API는 target 직전 anchor 및 suffix를 재생하며 anchor 순번의 request_id GET은 완료 구간 전체 원본 재생 및 anchor 비교를 수행한다. 최신 상태 복원이 모든 과거 원본 감사를 대체하지 않는다. current source permission 및 original retention 필요. 독립 Clock/Worker/UI는 아직 후속.

## 혼합 독립 Clock (Session 31)

- 0050 이후 기존 mixed-sequence seed가 있는 run에 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --once` 또는 `--interval 5` 명시 실행. 기존 APP_RUNTIME/DRY_RUN_RUNTIME/MARKET_READ DSN 및 configured owner 환경변수 사용. clocked/idle/stopped 결과.
- 마지막 정책을 사용해 원본 identity/품질/TTL/정규장 경계 확인. 새 가격을 평가하지 않고 이전 입력을 무효화할 수 있다. latch expiry, wait continuity 및 wait/timeout/cooldown deadline, epoch reset 처리. clock frame은 zero refs/실행 불허이며 기존 GET으로 재생 가능. 기준가 자동 변경/공급원 호출/주문 없음. 자동 event worker/readiness/UI는 후속.
- Mixed에도 Session 100의 제한된 idle 예외를 적용한다. 조건 전용 Run에서 scalar 참조가 그대로이고 신선하며, 관련 그룹 지표가 실제로 정의되고 비교 그룹의 시각·기준가가 호환되는 경우만 해당한다. Action 모드, 비교/지표 미확정, GROUP_RETURN_SPEED 조건, 현재 입력 누락·정정, 이전 Clock 또는 unknown, 만료·경계·대기 Refresh는 기존 처리를 유지한다. idle은 마지막 저장 평가를 다시 유효한 현재 결과로 바꾸지 않는다. 저장된 invalidate=true의 재생 의미는 바뀌지 않는다.
- Session 102의 Mixed 만료 예외: 같은 활성 장의 조건 전용 Run에 실제 래치 만료가 발생했을 때, 기존 scalar 참조가 바뀌지 않고 신선하며 모든 그룹의 연속 교체 원본이 검증되는 경우에만 적용한다. 하위 Workflow의 래치도 같은 기준으로 만료되며, 해당 만료에 의존하는 대기 시간은 초기화된다. 단독 타이머, 활성화 조건이 있는 Workflow, 만료 경로와 무관한 활성 Wait, 대기 Refresh, Action, 정정·누락·장 경계는 이 예외에 포함되지 않는다. Clock 결과로 새 시세나 달성은 기록되지 않으며, 실제 시세 평가는 뒤따르는 일반 평가가 담당한다.
- Session 103의 Mixed Refresh: 새 generation은 새 일반 평가의 승인 조건을 충족해야 하며, 이전 Clock의 교체 증거는 Refresh용 witness나 새 시세 평가가 아니다. 대기 세대의 DRY_RUN DB 기한에 도달한 판정은 시세 단절이 동시에 관측돼도 deadline으로 기록한다. 기한 전의 입력 단절과 Stop 불확실성은 계속 차단한다.

## 관리형 혼합 조건 자동 평가 (Session 32)

- 0051 이후 기존 mixed-sequence seed를 생성한 뒤 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --enroll` 명시 등록. 정책 checksum 및 auth_version 고정, 신규 manual append 차단.
- 별도 process에서 동일 CLI `--interval 5` (clock) 및 `--evaluate --interval 5` (event) 실행. --once 지원. 최근 120초 내 정상 clock poll 및 due time transition 처리 필요. waiting_clock_poll/waiting_clock_recovery는 평가 보류. DB poll 및 frame 같은 transaction; clock은 새로운 시장 조건을 달성시키지 않는다.
- 기존 source refs 및 current permission/head/TTL/skew/coverage 검증, version gap/이전 TTL 만료/baseline 변경 시 상태 초기화. 누락된 중간 조건 달성을 추정하지 않는다. 자동 실행 등록은 실제 provider 수집/주문/운영 배포가 아니며 다음 거래일 기준가 자동 변경 없음. mixed monitor UI는 후속.

## 혼합 실행 모니터링 (Session 33)

- Workflow 실행 목록에서 혼합 COMMITTED 실행 선택. REST/SSE의 확정 혼합 조건 모니터링에서 평가 순번, Checkpoint, 등록 상태 및 최근 clock/event poll을 확인한다. 합성 입력은 숨기고 Stop은 유지.
- 원본 검증 및 상세 조건 조회 버튼은 mixed-sequence GET으로 원본 참조/해시와 현재 권한을 확인한다. 과거 판정만 표시, 현재 가격/실행 신호 아님. 새 frame/권한 버전/연결 변경 또는 조회 실패 시 상세 제거. 같은 frame의 source permission 변경은 재조회 필요. 120초 poll은 프로세스 가동 보장 아님.

## 혼합 하위 Workflow (Session 34)

- 기존 WorkflowCondition의 workflow_id/version/approval_hash로 condition-only child를 고정한다. mixed preview/sequence의 policies에는 전체 하위 tree가 참조하는 모든 그룹을 포함한다. child별로 필요한 입력만 전달하고 같은 정의를 여러 호출 노드에서 사용해도 메모리는 분리한다.
- 독립 Clock 및 자동 Worker는 동일 mixed run에서 기존 방식으로 동작하며 child timer/latch와 입력 무효화도 처리한다. Checkpoint는 하위 호출 경로를 포함한 원본 참조로 상태를 복원한다. 전체 subtree 입력 품질 검사(비활성 분기 포함)는 보수적이며, 주문/controlled loop/return speed 및 active-path refresh는 아직 지원하지 않는다.

## 확정 그룹 수익률 변화속도 (Session 35)

- GroupCondition에서 GROUP_RETURN_SPEED 선택. group-sequence 또는 mixed-sequence에서 연속된 유효 확정 price-pair 관측 두 개가 있어야 계산한다. 단위 %p/min, 실제 source timestamp 경과시간 사용. 동일 group/version/policy/baseline/정규장 및 TTL/연속 버전 필수.
- 첫 평가/입력 gap/clock/정정/stale은 UNKNOWN. 동일 pair의 scalar-only 재평가는 원본 속도 참조 유지(새 경과시간으로 계산하지 않음). 이전 pair refs와 checkpoint로 과거 결과 재검증. fresh mixed preview는 speed를 확정할 수 없다. 실행 불허 및 공급원 자동 호출 없음.

## 스칼라 활성 경로 즉시 갱신 (Session 36)

- 기존 scalar market capture sequence의 auto_refresh=true에서 신규 유효 TRUE가 발생하면 활성 연결 조건의 관련 series만 후속 갱신 대상으로 기록한다. 하위 Workflow 호출별 상태 및 실제 선택 branch/switch를 반영한다. 미선택·연결되지 않은 series는 갱신 대상이 아니다.
- 기존 명시 poll scope, source 권한, cadence, deadline 및 Stop을 준수하고 성공한 갱신 후 전체 committed snapshot을 한 번 재평가한다. 후속 응답으로 무한 generation을 만들지 않는다. mixed/group/ingress 자동 refresh 및 committed 주문 의도는 별도 후속 구현 대상이다.

## 혼합 Worker 즉시 갱신 (Session 37)

- 0052 이후 새 mixed seed run에 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --enroll --refresh-scope yahoo-treasury`로 명시 등록. 별도 clock은 기존대로, event worker는 동일 scope의 `--evaluate --refresh-scope yahoo-treasury --interval 5` 및 AUTOAXE_MARKET_RUNTIME_DSN 설정. scope 없는 기존 등록은 변경되지 않는다.
- 관련 활성 경로의 신규 source achievement를 원본 refs/호출 경로/epoch로 dedupe하고 pending 중 event worker는 waiting_refresh로 보류. 기존 권한과 cadence 및 수집 job을 재사용하며 실제 외부 호출은 이 Worker가 하지 않는다. 성공 후 단일 최신 committed snapshot 재평가, 원본 시각 유지 및 no-chain. 실패/기한 초과/연속성 손실은 UNKNOWN, Stop/reset은 취소.
- Group price transport는 미승인으로 해당 갱신 대상이 포함되면 차단된다. Standalone group/ingress refresh, committed Intent 및 독립 activation은 미완료. 기존 source scope 승인이나 운영 배포를 의미하지 않는다.

## 혼합 DRY_RUN 주문 의도 (Session 38)

- 0053 이후 root Intent/Stop이 포함된 mixed graph는 조건 projection으로 seed하고, 새 run에 기존 명시 scope와 --dry-run-intents를 함께 사용해 등록한다. Event worker도 같은 scope와 --dry-run-intents를 사용한다. 독립 Clock은 기존 명령 그대로. 하위 Workflow는 condition-only, Stop ancestor는 stateless level만 지원.
- 관련 신규 조건 달성 및 action TRUE에서 activation/ordinal0, 성공한 refresh 이후 확정 스냅샷/독립 Risk Gate. 원본 가격/수익률을 mode DB에 복제하지 않음. 명시 원본 상세 조회에서 과거 awaiting_refresh/intent/rejected와 이유를 확인한다. 현재 신호 또는 실제 주문 허가 아님.
- 현재 NVDA/QLD regular price는 preview-only로 trading gate가 거부하므로 실제 정책에서는 Intent가 생성되지 않는다. 권한 확대나 실거래 호출을 하지 않는다. Stop은 pending action을 취소하고 별도 감사 기록으로 보존한다. 실행 scope 및 stateful Stop 등 제한은 Session 38 기록 참조.

## 독립 Interrupt 관측 Worker (Session 66)

- 기존 action-enabled mixed 등록 및 0060 enrollment proof가 있는 run에 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --interrupt-only --once` 또는 `--interrupt-only --interval 1` 명시 실행. 기존 app/dry-run runtime 및 market read DSN, configured owner 환경변수 필요. 별도 시장 runtime DSN 불필요. 일반 Clock/Event worker와 동일 run lock을 사용한다.
- observed는 관측 poll 완료이며 모든 경로가 ready/FALSE라는 뜻이 아니다. 현재 검증된 TRUE는 stopped 및 기존 pending 작업 취소; 이미 stopped run은 재개되지 않는다. 일반 Clock readiness, 정상 평가 프레임, 신규 Refresh/Action 생성 없이 독립 원장만 진행한다.
- 실제 관측되지 않은 중간 원본을 복원하지 않고 기존 gap/unknown 차단을 유지한다. 별도 observer는 일반 Clock/Event worker를 대체하지 않으며 실제 공급원 호출/거래 허가/자동 서비스 설치를 의미하지 않는다.

## 독립 Interrupt 원본 수신 대기열 (Session 67)

- 0063 이후 immutable enrollment proof가 있는 action-enabled mixed run에 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --capture-interrupt --once` 명시 실행. received_interrupt는 현재 검증된 참조 스냅샷의 수신만 뜻하며 Stop 평가 결과가 아니다. 별도 dispatch DSN 불필요.
- `--interrupt-only --once` 또는 기존 Clock/Event worker가 대기열을 먼저 소비한다. 첫 검증된 TRUE에서 즉시 종료하고 이후 수신 원본은 미처리로 보존한다. 수신 전용 명령은 반드시 평가 소비 Worker와 함께 사용해야 하며 소비를 대체하지 않는다.
- 최대 미처리 32개/실행별 누적 65536개; 용량 초과/시각 충돌/원본 검증 실패는 차단한다. 동일 시각의 동일 원본 재시도는 중복 수신하지 않는다. 실제 관측하지 않은 중간 원본 및 모든 시장 이벤트의 전역 순서를 보장하지 않는다. 자동 배포 또는 실거래 권한 변경 없음.

## 단일 검증 Market Outbox 이벤트 → Interrupt FIFO (Session 68)

- 기존 0063 기반 신규 action-enabled Mixed Run에 단 하나의 scalar 의존성이 있고 등록 seed가 ready/원본 참조 고정된 경우에만 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --capture-next-market-event --once`로 현재 market DB에 커밋된 *바로 다음* outbox 원본을 명시 수신한다. `--capture-next-market-event --interval 5`는 같은 작업을 반복 확인하는 선택 옵션이며 외부 공급자 수집 주기가 아니다. 자동 Compose 서비스 추가 없음.
- 등록 시각 전의 이벤트를 소급 수신하지 않는다. Seed의 scalar series_version에서 시작해 직전 event-origin Receipt 대비 현재 head가 정확히 +1인 경우에만 immutable outbox event ID와 현재 검증된 ScalarRef가 일치하는지 확인한다. 동일 버전 재실행은 `idle`로 중복 수신하지 않는다. 현재 head가 2개 이상 앞섰거나 원본 불명/비준비/permission·mapping·hash·health 문제가 있으면 Conflict로 실패한다. 최신 값을 누락된 중간 과거 데이터인 것처럼 저장하지 않는다.
- Receipt JSON에 선택적 `event_origin`(원본 ID/버전/승인/시간/해시를 포함한 ScalarRef)만 덧붙이며 숫자 시장 원본은 저장하지 않는다. 기존 Session67 수동 receipt는 필드가 없고 원래 해시가 유지된다. 수동 receipt와 event-origin receipt는 같은 자동 이벤트 스트림으로 혼용할 수 없다.
- 이 명령은 원본을 Capture만 하고 Stop을 평가하지 않는다. `--interrupt-only --once` 또는 기존 Action Mixed worker가 FIFO 순서대로 소비하고 첫 proven Stop에서 종료한다. 후속 suffix는 미소비로 보존한다. 동일 run lock, 현재 source storage/trading gate, immutable enrollment proof, read-only repeatable-read market snapshot을 재사용한다. 실제 주문/신규 수집 Job/원격 공급자 접속 없음.
- **범위 한계:** 단일 scalar 현재-head 이벤트만 입증한다. `as_of`는 DB 관측 시각이며 원래 event 발생 시각이 아니다. DB 간 원자 커밋·전역 이벤트 순서·과거 health 복원·중간 이벤트의 완전한 lossless 수신을 주장하지 않는다. Group 변화, 여러 scalar/provider, 동시에 들어오는 이벤트는 후속 범위다. Gap 후 기준점을 임의 변경하거나 backfill하지 않는다.
- 단위 테스트 `test_workflow_interrupt_market_event.py`, 격리 PG17 `test_workflow_group_sequence.py`의 Session68 시나리오가 검증 근거다. 운영 배포·권한 활성화는 별도 승인 사항이다.

## 다중 스칼라의 순차 검증 Market 이벤트 → Interrupt FIFO (Session 69)

- **명시적 선택 명령:** immutable enrollment proof를 갖는 신규 Action Mixed Run에 서로 다른 scalar 의존성이 2~32개이고 모든 seed scalar 원본이 ready일 때만 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --capture-next-market-vector --once` 사용. 선택적 반복 `--capture-next-market-vector --interval 5`는 기존 DB outbox를 검사하는 주기이지 provider의 실제 수집 주기가 아니다. `--capture-next-market-event`(Session68 단일 scalar)와 `--capture-interrupt`(명시 스냅샷)는 변경되지 않는다.
- 같은 read-only repeatable-read market snapshot에서 모든 의존성의 현재 source head를 **전수 확인**한다. 등록 seed 또는 직전 event-origin Receipt와 비교하여 **정확히 한 source만 +1**, 나머지는 이전과 동일하고 해당 source의 실제 outbox event ID 및 현재 ready observation ID/revision/권한/매핑/해시를 일치 검증한 경우에만 append한다. 그룹이 있는 Mixed 그래프에서는 group pair 원본·권한이 앞선 원본과 같아야 한다. 이 Receipt는 변경 source의 선택적 `event_origin`과 전체 verified scalar/group 참조 스냅샷을 보존한다. 별도 migration·시장 숫자 값 복사 없음.
- 모든 scalar head가 그대로면 `idle`(새 scalar 사건이 없다는 뜻만 있으며 Group/원본 품질 전체의 정상 증거는 아님), 재시도는 중복 Receipt 없음. 어느 한 시리즈에서 2개 이상 버전이 진행됐거나 원본 결손/권한 불명, 동일 snapshot에 둘 이상 소스가 함께 전진, 이전 수동/단일 source Receipt와 혼용, 신규 scalar 이벤트 수신 시 그룹 원본 변화 또는 다른 시리즈의 예상 밖 변경이면 오류로 **실패한 수신 전체를 rollback**한다. 서로 다른 공급원의 event time이나 전역 commit order를 자의로 정렬하지 않는다.
- 수신은 Stop 평가가 아니다. 기존 `--interrupt-only` 또는 등록된 Mixed worker가 관측 Receipt의 FIFO 순서로 평가하며 첫 번째 증명된 Stop에서 종료하고 이후 suffix는 미소비로 남긴다. DB 관측 `as_of`는 원래 공급자 사건 시각과 다르다. 한 스냅샷 안에서 여러 source가 동시에 전진한 경우, 그 사이의 가능한 Stop을 알 수 없으므로 두 값을 하나의 성공 이벤트로 합성하지 않는다.
- Session69 범위는 **직렬 관측된 다중 scalar 원본**까지다. Group 자체의 새 원본 이벤트, 동시 다중 source의 올바른 도착 순서, 놓친 중간 관측의 무손실 복원, outbox와 DRY_RUN 간 원자 분산 트랜잭션, 실제 source transport·운영 부하·실거래는 여전히 미지원이다. 출처별 승인/건강/저장·trading gate가 없는 경우 임의로 허가하거나 사용하지 않는다. 새 자동 서비스/권한은 설치·배포하지 않았다.
- 테스트: `apps/backend/tests/test_workflow_interrupt_market_event.py`(출처 버전·동시성·혼합 lane·그룹 불변성) 및 폐기 PostgreSQL17 `apps/backend/tests/test_workflow_group_sequence.py`(두 스칼라 교대 event, 중복, Stop 및 미소비 suffix, 동시 전진/결손 rollback). [Session69 기록](../../.ai-context/phases/phase-03/2026-12-06-69.md)에서 실제 검증 결과를 확인한다.

## 단일 Group 구성 가격 원본 이벤트 → Interrupt FIFO (Session 70)

- **명시적 수신:** 0063+ immutable enrollment proof가 있는 Action Mixed Run 중 scalar 의존성이 없고 Group 참조가 정확히 1개이며 등록 seed Group의 정규장 가격 pair가 전부 ready일 때만 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --capture-next-group-event --once`를 사용한다. `--capture-next-group-event --interval 5`는 내부 outbox 관측 주기이지 외부 수집 주기가 아니다.
- 같은 read-only repeatable-read market snapshot에서 고정 Group의 모든 구성 종목 정규장 가격 시리즈 head를 전수 확인한다. 직전 Receipt 또는 enrollment seed 대비 오직 1개 구성 가격의 version만 +1, 나머지 구성 가격·기준가·Group checksum·정책 checksum·source permission 및 mapping은 변경 없어야 한다. 실제 outbox event ID와 관측 원본, 건강·품질·가격 payload를 검증한 뒤 immutable 참조만 기록한다.
- Receipt JSON의 선택적 `group_event_origin`에는 group checksum, 멤버 ID, 해당 price PriceRef, 원본 outbox event ID 및 envelope SHA-256만 저장한다. 숫자 가격은 DRY_RUN DB에 복제하지 않는다. 기존 0063 receipt/outcome 테이블을 재사용하고 67~69 Receipt JSON/hash는 변하지 않는다. 과거 Receipt 복원에서도 실제 원본 outbox event 및 그 해시·동일 원본 ID/revision/version을 재검증한다.
- 구성 종목 둘 이상이 동일 관측 스냅샷에서 전진하거나, 한 종목이 +2 이상, stale·invalid·결손, 기준가·그룹/권한 변경, 수동·scalar Receipt와 producer 혼용 시 Fail-Closed 및 실패한 capture 전체 rollback. 원본 Group에 별도 이벤트 스트림이 있다고 가정하거나 관측하지 않은 과거 Group 값을 합성하지 않는다. 변경 가격 시리즈가 없으면 `idle`을 반환하되 이는 Group/공급자 건강의 전체 정상 증거가 아니다.
- 수신 명령은 Stop 평가/Intent/Refresh를 실행하지 않는다. `--interrupt-only --once` 또는 기존 Mixed worker가 실제 수신된 FIFO 순서대로 Stop을 평가해 최초 proven Stop에서 종료하고 이후 Receipt를 미소비 상태로 남긴다. 실주문·외부 provider 접속·미승인 Group transport·새 Compose 자동 서비스 및 운영 DB 배포 없음.
- **남은 범위:** 여러 Group 또는 Group+Scalar Mixed 동시 이벤트, 동일 snapshot 내 복수 구성 가격 이벤트의 실제 선후 순서, 과거 lossless backfill, DB 간 원자 커밋, 운영 부하·장기 안정성은 미완료. 단위 검증 `test_workflow_interrupt_group_event.py`, 폐기 PG17 `test_workflow_group_sequence.py`, [Session70 기록](../../.ai-context/phases/phase-03/2026-12-06-70.md)을 참조한다.

## Scalar + Group 혼합 원본 이벤트 → 독립 Interrupt FIFO (Session 71)

- **명시적 명령:** 검증된 Action-enabled Mixed Run에 ready scalar 의존성이 1개 이상 있고, 승인·정책·원본이 고정된 ready Group이 정확히 1개일 때만 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --capture-next-mixed-event --once` 실행. Group 구성원과 scalar를 합쳐 원본 시리즈 수 최대 32개, 동일 series ID 중복 금지. `--interval 5`는 기존 내부 outbox 검사 주기이며 외부 공급자 수집/실행 승인 의미가 아니다.
- 고정된 하나의 market read-only repeatable-read snapshot에서 **모든 scalar 및 Group 구성원 가격 series head를 검사**한다. 등록 seed 또는 이전 혼합 Receipt에 비해 정확히 **한 원본만 +1**이고 다른 원본·Group 기준가·권한·매핑·policy reference가 동일하면 기존 수집 원본 참조 및 현재 ready proof를 확인한다. Scalar 이벤트는 기존 ScalarRef/immutable outbox ID, Group 가격 이벤트는 기존 PriceRef/immutable outbox event ID/envelope SHA-256과 Group 원본 pair 검증을 그대로 재사용한다.
- 선택적 `mixed_event_witness: true` 및 **한 이벤트에 하나만** 존재하는 `event_origin` 또는 `group_event_origin`을 기존 0063 Receipt JSON에 기록한다. 스칼라와 Group의 **전체 검증된 참조 스냅샷**을 같은 Receipt에 고정하되 시장 숫자/원본 가격을 DRY_RUN DB로 복제하지 않는다. 새 생산자와 Session67~70 수신 lane을 혼용할 수 없고 구 Receipt JSON/hash는 변경되지 않는다. 신규 migration·API endpoint 없음.
- 새 원본이 전혀 없으면 `idle`이며 이벤트 중복 기록은 하지 않는다. 두 개 이상 scalar/group-member 원본이 한 snapshot에서 전진하면 **원본 간 선후 관계를 입증할 수 없어 전체 수신을 차단**한다. 한 시리즈의 +2 이상·원본 누락·권한/quality/Group baseline/정책 변경·다른 소스 참조 drift·다른 producer receipt 혼용은 실패한 capture를 rollback한다. 공급자의 이벤트 시각을 임의로 섞어 global order나 중간 Stop을 생성하지 않는다.
- 수신은 Stop을 평가하지 않는다. 기존 `--interrupt-only --once` 또는 등록된 Mixed worker가 Receipt의 **증명된 관측 FIFO 순서**로 소비하고 최초 proven Stop에서 종료하며 이후 receipt suffix는 미소비로 보존한다. 실제 provider 연락·실주문·새 수집 transport/자동 서비스·운영 DB 배포를 하지 않는다.
- **범위 한계:** 한 개의 pinned Group과 scalar 혼합의 직렬 단일 이벤트 관측에 한정한다. 여러 Group 동시 업데이트, 동일 snapshot의 복수 시장 이벤트에 대한 전역 발생 순서, 잃어버린 중간 이벤트의 lossless 복원, provider/global clock 또는 DB 간 원자 커밋, 운영 장기 경합 검증은 별도 과제. 단위 `test_workflow_interrupt_mixed_event.py`, 별도 폐기 PostgreSQL 17 `test_workflow_interrupt_mixed_db.py`, 기존 Group 회귀 `test_workflow_group_sequence.py`, [Session71](../../.ai-context/phases/phase-03/2026-12-06-71.md) 기록 참조.

## 복수 Group 공유 원본·병렬 Worker 안전 수신 (Session 72)

- **명시적 실행:** 신규 0063+ enrolled Action Mixed Run에서 정책·버전·권한이 고정된 ready Group이 2~8개이고 scalar 의존성이 0개 이상인 경우에만 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --capture-next-multi-group-event --once` 사용. 유일한 source series ID 기준 Group 가격 + scalar 총합 최대 32개. 기존 --capture-next-group-event(1 Group), --capture-next-mixed-event(1 Group+scalar)와 producer lane을 혼용하지 않는다.
- 동일 가격 series가 두 Group에 포함되어도 원본은 **독립 이벤트 2개가 아닌 하나**로 계산한다. Group마다 현재 PriceRef는 동일해야 한다. 동일 read-only repeatable-read market DB 스냅샷에서 **유일 원본 전체**의 head를 확인해 정확히 한 source만 등록 seed/이전 Session72 Receipt보다 버전 +1이고 나머지는 그대로면 수신한다. 공유 가격이 전진한 경우 그 값을 사용하는 **모든 Group의 current PriceRef가 같은 원본으로 함께 전진**해야 한다. 변경되지 않은 Group pair·baseline·정책 체크섬/기준시각·permission 및 모든 scalar도 원본 고정 상태여야 한다.
- 선택적 `multi_group_event_witness: true` 및 단 하나의 `event_origin` 또는 `group_event_origin`을 기존 0063 Receipt에 저장한다. `group_event_origin`은 원본 가격 시리즈의 대표 Group/member 참조이며, 원본 시장 event ID/envelope SHA-256과 **전체 2~8개 Group의 검증된 snapshot**으로 결합된다. 기존 Receipt JSON/hash, 수량·가격 데이터 분리, 권한·원본 Replay/Stop-first FIFO와 뒤쪽 미소비 suffix 정책은 변경하지 않는다. 자동 DB migration이나 공개 API 추가 없음.
- 가격 시리즈 중복 자체는 허용하되 그 current가 서로 다르거나 Scalar와 Group 사이에서 같은 source ID가 중복되면 Fail-Closed. Group 체크섬 중복, source version gap/regression, 여러 **서로 다른** source가 한 스냅샷에서 전진, outbox 결손·원본해시/권한/quality/매핑/기준가 불일치 시 전체 capture rollback. 서로 다른 provider commit/event 시각을 근거 없이 정렬하거나 누락된 중간 이벤트를 복원하지 않는다. 원본 head의 변화가 없을 때 `idle`은 건강/무손실의 보증이 아니다.
- 병렬 수신 Worker는 기존 DRY_RUN `workflow.runs ... FOR UPDATE` row lock을 사용한다. 재시도 Worker가 같은 원본을 다시 본 경우 이미 저장된 Receipt 뒤에서는 `idle`로 끝난다. 수신과 Stop 소비를 분리하며 `--interrupt-only` 또는 기존 Mixed worker가 첫 proven Stop을 처리하고 뒤의 Receipt는 남겨 둔다.
- **검증 한계:** 폐기 PostgreSQL17의 합성 원본과 Worker 경합으로 검증한다. 다른 공급자의 사건 전역 순서, 외부 공급자 실시간 전달·영구 구독, lossless history backfill, 장애 중 완전 무손실·분산 DB atomicity, 운영 부하/실거래/실제 배포는 별도로 검증해야 한다. [Session72 원장](../../.ai-context/phases/phase-03/2026-12-06-72.md), `test_workflow_interrupt_multi_group_event.py`, `test_workflow_interrupt_multi_group_db.py` 참조.

## 재시작 시 복수 Group Receipt·Outbox 복구 감사 (Session 73)

- **명시적 감사:** 활성 상태의 신규 Session72 전용 producer Run(2~8 ready Group, optional scalar, immutable enrollment proof)에 한하여 `python -m autoaxe.entrypoints.workflow_mixed_clock_cli <run_id> --audit-multi-group-recovery --once`를 사용한다. 기존 설정된 owner, app/dry-run runtime DSN, market read DSN 및 Action Mixed 권한이 필요하다. 성공 시 `receipt_chain_verified`가 표시된다. 이 명령은 **읽기 전용 원본 검사**로, Receipt/Outcome 추가·커서 소비·Stop 평가·Intent 생성·공급자 호출을 하지 않는다.
- 복구 감사는 0063 Receipt 원장 전체(한 번에 최대 **256개**, 초과 시 Fail-Closed)를 immutable enrollment seed와 비교해 ordinal·시간·previous_hash 연결, 생산자 lane, full scalar/Group 가격 참조, 공유 PriceRef 일치성, 한 Receipt마다 하나의 원본 +1 전진, event ID 중복, 실제 시장 `market.observation.recorded` outbox 원본·envelope hash를 검증한다. 소비된 prefix의 Outcome 체인과 종료 증거를 검증하며 미소비 suffix의 Outcome이 없음을 확인한다. 기존 DRY_RUN run-row `FOR UPDATE` 단일 writer와 시장 `REPEATABLE READ READ ONLY` 스냅샷을 유지한다.
- 감사 마지막에는 **현재 head**가 마지막 Receipt/seed보다 같은 버전 또는 한 소스에서만 +1인지를 확인한다. 둘 이상 서로 다른 원본이 전진하거나 한 소스가 +2 이상, outbox 미존재, 체인/Outcome/원본 해시 불일치, Group·권한 drift, 256개 초과, 다른 producer Receipt 혼입은 실패한다. 성공 후에도 원본 이벤트가 자동 수신되지는 않으며 기존 `--capture-next-multi-group-event --once`를 별도로 실행해야 한다.
- **증명 범위:** 원본 시장 Outbox의 `aggregate_version`은 **시리즈별 버전**이다. `ops.outbox.created_at`, envelope `committed_at` 등은 서로 다른 DB 트랜잭션의 확정된 **전역 커밋 순번을 제공하지 않는다**. 따라서 감사 성공은 *관측한 Receipt 체인의 내부 일관성 및 현재 head와의 버전 경계* 확인일 뿐, 중단 중 발생한 미관측 상태·잠재적 중간 Stop의 무손실 복구, 공급자 간 전역 순서, cross-DB atomicity 또는 실시간 운영 보장을 뜻하지 않는다. Head gap 발견 시 기준점을 임의 갱신하지 말고 중단 원인을 조사한 후 **새 승인/등록 Run** 여부를 별도로 판단한다.
- 검증·제한 사항은 [Session73 원장](../../.ai-context/phases/phase-03/2026-12-06-73.md), `test_workflow_interrupt_recovery.py`, 폐기 PostgreSQL17 `test_workflow_interrupt_multi_group_db.py`를 참조한다. 이미 중지된 Run의 CLI는 기존대로 `stopped`를 반환하며 사후 감사를 성공으로 표시하지 않는다. 새 서비스 자동 배포·시장 transport 활성화·실주문 없음.

## 신규 Market Publisher Journal — DB 트랜잭션 발행 순번 (Session 74)

- 신규 마이그레이션 **0068**은 Market DB 내부의 `market.observation.recorded` Outbox INSERT에 트리거를 추가한다. 동일 Market DB의 별도 시리즈라도 트리거가 트랜잭션성 단일 카운터 행을 UPDATE하여 잠근 후 `market.publisher_journal`에 연속된 `ordinal`, 원본 `event_id`/series/version, 저장 당시 Outbox envelope의 SHA-256을 기록한다. **롤백 시 카운터와 Journal도 함께 롤백**되어 번호 구멍을 남기지 않는다. 후행 발행 트랜잭션은 선행 커밋/롤백 전에 후속 순번을 확정하지 못한다.
- Journal은 **마이그레이션 이후 참여한 동일 DB의 커밋된 Outbox 이벤트에 한정**한다. 0068 이전 Outbox는 소급 배정하지 않는다. 서로 다른 공급자 자체의 실제 발생 시각/도착 순서, 서로 다른 DB의 커밋 순서, 관측하지 못한 역사적 건강/시장 상태가 증명되는 것이 아니다. 하나의 트랜잭션에 이벤트를 여러 개 기록하면 순번은 구분되지만 두 이벤트는 동시에 보이므로 중간에 별도 커밋된 시장 상태가 존재하지 않는다.
- 원본 전용 Market READ 계정은 `market.publisher_journal_events` 읽기 전용 뷰와 `market.publisher_commit_counter`만 조회할 수 있다. 내부 `market_publisher_journal.read_committed(market, after=N, limit=100)`는 최대 256개 단위로 **연속 순번·event ID·원본 series/version·현재 envelope 해시**를 검증한다. 원본 시장 가격/value나 운영 계정 비밀을 복제하지 않으며 저널 INSERT/UPDATE/DELETE 권한은 제공하지 않는다.
- **중요한 미지원 범위:** Session74는 발행측 순번과 읽기 전용 증거만 구축한다. 실제 DRY_RUN Receipt/Inbox의 중간 상태를 복원·배달하거나 별도 DB와 원자 커밋하는 소비자/ack/checkpoint 경로는 아직 연결하지 않았다. 따라서 기존 Session68~73의 `--capture-next-...`·`--audit-multi-group-recovery`는 Journal 순번을 근거로 동시 변경을 성공 처리하지 않으며 **기존 Fail-Closed를 유지**한다. 전송·확인·복구 계약은 후속 단계에서 별도 승인/검증 필요. 운영 DB migration 실행, 실데이터 공급자 호출, Compose 배포, 실주문 없음.
- [Session74 세션 원장](../../.ai-context/phases/phase-03/2026-12-06-74.md), [Publisher Journal PG17](../../apps/backend/tests/test_market_publisher_journal.py) 테스트 참조.

## Publisher Journal 참조 전달·Durable Inbox·Ack (Session 75)

- **명시적 일회성 개발/운영자 명령:** `python -m autoaxe.entrypoints.workflow_publisher_delivery_cli --once --limit 32`. 비공개 `AUTOAXE_OWNER_SUBJECT_REF`, `AUTOAXE_MARKET_READ_DSN`, `AUTOAXE_DRY_RUN_RUNTIME_DSN`, `AUTOAXE_MARKET_RUNTIME_DSN` 필요. limit 1~128, 기존 시장 DB·DRY_RUN DB의 Session74/75 마이그레이션이 모두 선행돼야 한다. 자동 크론·웹 API·Compose 서비스는 등록하지 않음.
- **1단계 — 영속 수신:** Market 읽기 전용 `REPEATABLE READ` snapshot에서 0068 Publisher Journal의 연속된 ordinal과 Outbox 원본 해시를 확인한다. 별도 DRY_RUN 트랜잭션에서 고정 소비자 `phase3-market-observation-reference`의 `workflow.publisher_reference_inbox`에 **원본 event ID/시리즈/버전/해시만** 기록하고 `workflow.publisher_reference_checkpoint`를 같은 COMMIT으로 전진시킨다. 원본 가격·숫자 payload/거래 권한을 DRY_RUN으로 복사하지 않는다. 소비자 checkpoint 행을 `FOR UPDATE` 잠가 병렬 호출의 중복 수신을 방지하며, 롤백하면 Inbox/checkpoint가 함께 되돌아간다.
- **2단계 — 사후 Ack:** 첫 트랜잭션이 정상 COMMIT된 **뒤 새 DRY_RUN 연결**에서 영속 Inbox 원장을 읽는다. 별도 Market 쓰기 트랜잭션이 실제 원본 Journal ID/hash와 소비자 `receipt_hash`를 대조해 `market.publisher_reference_acks`와 `market.publisher_reference_ack_checkpoint`를 같은 COMMIT으로 전진시킨다. Ack는 **DRY_RUN Inbox에 원본 참조를 영속 수신했다는 의미만** 있으며, 전략 평가·조건 충족·Stop 소비·DRY_RUN Intent 생성이나 실주문이 완료됐다는 뜻이 아니다.
- 소비자 COMMIT 뒤 Market Ack 전 장애가 나면 다음 명시 실행에서 기존 Inbox cursor의 미확인 prefix만 Ack한다. Ack COMMIT 후 호출자 응답 실패는 재실행 시 중복 기록 없이 넘어간다. 원본 Outbox 결손·비연속 Journal, 소비자 Inbox 누락/변조, Ack 원장 불일치·앞선 cursor·중복 event ID는 **Fail-Closed**한다. 별도 DB 사이의 원자성은 보장하지 않으며 실패/불확실한 구간은 자동 건너뛰지 않는다.
- **미지원 범위:** 현재 이 파이프라인은 reference-only 복제용 내구성 경계다. Session68~73 실제 Action Mixed Run/Interrupt FIFO의 평가·Stop/Refresh와 **연결하지 않았다**. 공급자 발생 전역 순서·과거 미관측 상태의 복원, DB 간 단일 atomic commit, 0068 이전 Outbox의 소급 전달, 장기 운영 HA·실제 공급자 검증, 실거래·운영 배포는 포함하지 않는다. [Session75](../../.ai-context/phases/phase-03/2026-12-07-75.md) 및 `test_workflow_publisher_delivery_db.py` 참조.

## 수신 Ack와 분리된 Workflow 소비 완료 증거 (Session 76)

- **명시적 일회성 검증 명령:** `python -m autoaxe.entrypoints.workflow_publisher_processing_cli --once --run-id <기존_Run_ID> --limit 16`. 기존 `AUTOAXE_OWNER_SUBJECT_REF`, `AUTOAXE_MARKET_READ_DSN`, `AUTOAXE_DRY_RUN_RUNTIME_DSN` 필요. limit 1~32, 자동 실행/외부 전송·주문 없음. **0070 마이그레이션은 disposable 환경에서만 검증한 개발 변경이며, 운영 DB에는 별도 승인 없이 적용하지 않는다.**
- `workflow.publisher_workflow_checkpoint.processed_receipt_ordinal`은 **해당 Run의 Interrupt Receipt 순번**을 나타낸다. Session75의 `received_ordinal` 및 Market `acknowledged_ordinal`은 어디까지나 원본 *참조 수신* 순번이며 이 처리 완료 증거를 대신하지 않는다. 둘을 전역 하나의 처리 체크포인트라고 표시하지 않는다.
- 이미 저장된 `committed_interrupt_enrollments`, 연속된 `committed_interrupt_receipts`, 각 Receipt와 정확히 결합된 `committed_interrupt_receipt_outcomes`가 있어야 한다. 해당 Receipt에 *하나*의 명시적 Publisher 원본 이벤트가 지정되어 있고, DRY_RUN Inbox/Market Ack 및 Market 원본 Journal ID·series/version·해시가 일치해야 한다. Stop 완료 결과는 기존 terminal 원장까지 검증한다. 일치하면 동일 DRY_RUN 트랜잭션에서 `workflow.publisher_workflow_completions`와 Run-local Checkpoint를 갱신한다.
- Outcome이 아직 없거나 과거 시점의 전체 준비 상태/원본 이벤트가 증명되지 않으면 처리 완료로 표시하지 않는다. 원본이 없는 오래된 Cadence/Legacy Receipt, 여러 독립 Source의 순서를 복원하지 못한 구간은 자동 건너뛰거나 `processed`로 올리지 않는다. 후행 Receipt를 처리하려고 앞의 미완료 Receipt를 건너뛰지 않으며 기존 Stop-first FIFO도 변경하지 않는다.
- 이 명령은 **기존 Workflow 엔진이 실제로 기록해 둔 Outcome을 사후 대조하는 검증기**다. 과거 전략을 다시 실행하지 않고, 처리되지 않은 원본을 새로 처리하지 않으며, `uncertain`은 UNKNOWN 판정의 기록이지 Stop=FALSE의 증거가 아니다. 현재 Workflow 실행 경로와 Publisher Inbox 사이에 **자동 소비 Worker는 없다**. 과거의 관측되지 않은 시장 건강 상태를 만들어내거나, 원본 Publisher Ack 이후 모든 Run이 처리 완료됐다고 추론해서는 안 된다.
- Session76부터 **매 Session 종료 시 불필요한 Docker 이미지 정리**: 활성/중지 컨테이너와 기존 재사용 이미지를 먼저 확인하고, 이번 세션에서 만든 필요 없는 테스트 이미지를 제거한 뒤 안전한 dangling-image prune 수행. 다른 앱·서비스 컨테이너가 쓰는 이미지는 삭제하지 않음. [Session76 기록](../../.ai-context/phases/phase-03/2026-12-07-76.md)에 결과 보존.

## 독립 Market Ingress 즉시 갱신 (Session 39)

- 0054 이후 신규 run에 `python -m autoaxe.entrypoints.workflow_market_ingress_cli <run_id> --enroll --refresh-scope yahoo-treasury`로 명시 등록. Ingress와 Clock 명령은 기존대로; event worker에 `--evaluate --refresh-scope yahoo-treasury` 및 AUTOAXE_MARKET_RUNTIME_DSN 설정. 기존 scope 없는 등록은 변경할 수 없고 새 run이 필요하다.
- 새 유효 조건의 관련 활성 스칼라 의존성만 기존 승인된 poll queue에 요청. Pending 동안 receipt는 계속 수신하며 event는 waiting_refresh. 완료 후 원본 참조/순번의 한 번의 후속 평가; 기존 cadence와 freshness 유지. 실패/만료/불완전/coalesced 입력/중간 Clock 전이는 UNKNOWN; Stop/reset/block 시 취소. Readiness/ingress 불가 시 검증 가능한 참조 확보 전까지 평가 보류.
- Scope는 공급원 이용권이나 transport 활성화 승인 자체가 아니다. Ingress는 조건 전용이며 그룹 price transport/실거래를 호출하지 않는다. Dedicated refresh monitor UI는 별도 후속 대상이다.

## 독립 Group 갱신 감사 및 공통 상태 (Session 40)

- 0055 이후 새 group sequence seed run에 `python -m autoaxe.entrypoints.workflow_group_clock_cli <run_id> --enroll --refresh-audit`로 명시 등록. Event worker에 같은 `--evaluate --refresh-audit`, 독립 Clock 명령은 기존대로. 기존 등록은 변경 불가.
- 신규 유효 그룹 조건 달성에서 고정 그룹 전체 가격 참조를 대상으로 generation을 기록한다. 현재 승인된 regular-price transport가 없으므로 수집 Job 생성 없이 unsupported_group_transport로 단일 UNKNOWN 후속 기록. Stop/reset은 pending 취소. 실제 갱신 성공이나 거래 허가가 아니다.
- Refresh 후보는 직전 평가 시각과 현재 평가 시각의 간격뿐 아니라, 직전 그룹 각 원본의 source_event_at이 현재 평가 시각에서 직전 정책과 원본 TTL 이내인지 확인한다. 정확한 TTL 경계는 기존 허용, 초과는 새 generation 차단이다. 기존 pending이 있는 같은 epoch에서 별도 hard Clock 프레임이 기록되면, 다음 일반 평가가 그 generation을 한 번만 거절한다. 실제 epoch reset/Stop 취소와는 구분한다.
- Ingress/Group/Mixed 확정 조건 모니터의 갱신 세대 감사에 pending/applied/rejected/canceled, 시작/후속 평가 순번, 대상 개수, 기한, 차단 사유 표시. 기한 경과는 최종 결과가 커밋되기 전까지 pending 상태로 표시. 원본 상세 조회에서 그룹 거절 확인 가능. 현재 권한/시장 신호 및 실행 허가를 뜻하지 않는다.

## 복합 조건·독립 다음 세대 및 경로 감사 (Session 41)

- 기존 명시 opt-in scope는 유지한다. 동일 epoch의 활성 경로에서 새 원본 advance로 복합 조건이 TRUE로 바뀌면 관련 dependency를 갱신한다. Mixed/Ingress 성공 후속 평가에서 이전 요청 대상의 응답은 제외하고 독립 신규 원본 달성만 다음 세대를 생성한다. 실패·만료·gap은 보수적 UNKNOWN/차단을 유지하며 모든 중간 관측의 lossless 병합은 아니다.
- 0056 이후 mixed action 명시 등록의 관련 TRUE root Intent에 갱신 대상이 없더라도 empty-target generation을 기록할 수 있다. 수집 Job은 생성하지 않으며 별도 후속 확정 snapshot 및 독립 risk/permission/Stop gate를 유지한다.
- Scalar capture/group/mixed 상세 원본 재생은 root 및 실제 평가된 하위 호출별 고정 Workflow 버전·epoch·조건 결과·선택/미선택/미평가 경로를 표시한다. 가격·지표 원본 값은 노출하지 않는다. 합성 편집 캔버스는 저장된 정의와 일치하는 마지막 합성 평가만 강조한다. 감사 UI는 실시간 시세나 거래 허가가 아니다.

## 이전 혼합 평가 조회 (Session 125)

- 확정 혼합 평가가 두 건 이상 있는 실행에서 **혼합 평가 목록 조회**를 누르면 해당 실행의 평가 번호·평가 기준 시각·유형을 최근순으로 읽습니다. **더 이전 평가**로 이전 페이지를 볼 수 있습니다. 목록 열기나 페이지 이동은 평가를 실행하거나 원본을 재생하지 않습니다.
- **과거 혼합 평가**에서 한 건을 선택한 뒤 **원본 검증 및 상세 조건 조회**를 눌러야 기존 정확 조회 경로가 그 기록을 검증합니다. 최신 평가 표시는 그대로 유지되며, **최신 평가로 돌아가기**로 과거 선택을 해제합니다. 기록은 당시 실행의 부모·직접 자식 버전에 고정됩니다. 새 평가나 주문을 요청하지 않습니다.
- 소유자·읽기 권한 및 현재 데이터 접근 권한이 필요합니다. 과거 기록이 없거나 권한·연결이 바뀌어 검증되지 않으면 이전 상세 결과를 계속 표시하지 않습니다. 보관/예약 해제된 실행의 쓰기 금지는 그대로입니다.

## 이전 그룹 평가 조회 (Session 126)

- 확정 그룹 평가가 두 건 이상이면 **그룹 평가 목록 조회**에서 해당 실행의 평가 번호·기준 시각·유형을 최근순으로 봅니다. **더 이전 평가**로 앞선 페이지를 엽니다. 목록을 보거나 이동할 때 그룹을 다시 평가하지 않습니다.
- **과거 그룹 평가**에서 한 건을 고른 뒤 **원본 검증 및 상세 조건 조회**를 눌러야 선택한 기록을 검증해 읽습니다. **최신 평가로 돌아가기**는 이전 선택만 해제합니다. 시간 전용이나 기록된 거절 상태는 당시 기록 그대로이며, 실패한 갱신이 다시 실행되지는 않습니다.
- 소유자·읽기 권한과 현재 그룹 구성원 데이터 접근 권한이 필요합니다. 권한이 사라지거나 기록이 일치하지 않으면 검증되지 않은 상세를 계속 표시하지 않습니다. 보관·해제된 실행의 쓰기 금지는 그대로입니다.

## 이전 시장 평가 조회 (Session 127)

- 확정 시장 평가가 두 건 이상이면 **시장 평가 목록 조회**에서 해당 실행의 평가 번호·기준 시각·시장/시계 유형을 최근순으로 봅니다. **더 이전 평가**로 앞선 페이지를 엽니다. 목록을 읽어도 새 평가를 시작하거나 원본 데이터를 다시 가져오지 않습니다.
- **과거 시장 평가**에서 한 건을 고른 뒤 **원본 검증 및 상세 조건 조회**를 눌러야 선택한 기록을 검증합니다. 상세는 해당 실행에 고정된 Workflow 버전과 실제 기록된 경로를 표시합니다. 시계 전용 평가는 평가하지 않은 경로를 별도로 표시합니다. **최신 평가로 돌아가기**는 과거 선택만 해제합니다.
- 목록은 저장된 평가의 위치 정보일 뿐 원본 보존이나 재생 성공을 보증하지 않습니다. 소유자·현재 읽기 권한이 필요하며, 현재 소스 권한과 매핑은 실행 등록 당시와 같아야 합니다. 원본이 없거나 권한이 바뀌면 검증되지 않은 과거 상세를 숨기며, 최신 결과를 대신 보여 주지 않습니다. 보관·예약 해제된 실행의 쓰기 금지는 그대로입니다.

## 편집기 기본 템플릿으로 새 초안 열기 (Session 128)

- **Workflow 템플릿 → 기본 템플릿**에서 **두 합성 조건 AND** 또는 **합성 조건 래치**를 고릅니다. 첫 예시는 두 테스트 입력을 AND로 연결하고, 둘째 예시는 합성 조건을 두 번 달성한 뒤 결과를 60초 유지하는 예시입니다. 실제 시장 데이터나 매매 전략의 기본값이 아닙니다.
- **템플릿으로 새 초안 열기**를 누르면 현재 편집기를 바꿀지 묻습니다. 취소하면 편집 내용과 실행·초안 선택이 그대로 남습니다. 확인하면 새 ID와 버전 1의 저장되지 않은 합성 DRY_RUN 초안을 엽니다. 이미 저장된 Workflow와 서버 초안은 바뀌지 않습니다.
- 선택하거나 열기만 해서는 저장, 승인 또는 실행하지 않습니다. 새 초안에는 이전 Workflow의 참조·실행·검증 결과를 가져오지 않습니다. 사용자 템플릿의 서버 저장·공유나 투자 전략 파라미터는 이 기능에 포함되지 않습니다.

## 선택 노드 정렬 (Session 129)

- 캔버스에서 Ctrl/Shift로 노드를 두 개 이상 고른 뒤 **왼쪽 정렬** 또는 **위쪽 정렬**을 누릅니다. 각각 선택된 노드 중 가장 왼쪽의 x 좌표나 가장 위쪽의 y 좌표에 맞춥니다. 선택하지 않은 노드와 다른 축의 위치는 바뀌지 않습니다.
- 정렬은 격자 스냅과 별개입니다. 실제로 움직인 정렬은 한 번의 실행 취소로 되돌릴 수 있고 다시 실행할 수 있습니다. 이미 같은 위치에 정렬돼 있으면 실행 취소나 다시 실행 기록을 건드리지 않습니다. 두 방향을 모두 맞추면 노드가 겹칠 수 있으며 간격을 자동으로 벌리지는 않습니다.
- 정렬은 현재 편집기의 배치만 바꿉니다. 설정·연결·승인 해시와 실행 상태는 그대로이며 자동 저장이나 실행이 발생하지 않습니다. 저장된 버전과 서버 초안에는 별도로 저장하기 전까지 반영되지 않습니다.

## 저장하지 않고 Workflow 구조 검증 (Session 130)

- 편집기에서 **검증**을 누르면 현재 캔버스에 적용된 초안의 노드·설정·연결 구조를 검사합니다. 설정 입력칸에만 적고 적용하지 않은 변경은 검사에 포함되지 않습니다. 필수 입력 연결 수가 맞지 않으면 연결을 확인하라는 안내가 표시됩니다.
- 통과는 구조만 맞는다는 뜻입니다. 참조한 그룹이나 하위 Workflow의 현재 권한·상태, 버전 저장 가능 여부, 실행 결과나 주문 허가는 확인하지 않습니다. 이 버튼은 버전을 저장하거나 초안을 등록하거나 실행하지 않습니다.
- 편집하거나 다른 버전·초안·실행을 선택하면 이전 검증 표시가 지워집니다. 새로 확인하려면 **검증**을 다시 누르세요.

## 저장된 Workflow 버전 비교 (Session 131)

- 저장된 Workflow를 선택하고 **Workflow 참조 및 버전**에서 **참조 및 버전 조회**를 누른 뒤, **저장 버전 비교**의 기준 버전과 비교할 버전을 고르고 **두 버전 비교**를 누릅니다. 보관되지 않은 서로 다른 저장 버전 두 개를 선택할 수 있습니다. 미저장 편집 내용이나 서버 초안은 비교 대상이 아니며, 선택한 버전을 최신 버전으로 대체하지 않습니다.
- 결과는 실행 정의(노드·연결·설정), 메타데이터(이름), 배치 변경을 나눠 보여줍니다. 분류별로 최대 20건을 표시하고 20건을 넘으면 전체 건수도 안내합니다. 승인 해시는 버전 번호 자체에도 영향을 받으므로 실행 정의 변경이 없어도 달라질 수 있습니다. 비교는 실행 승인이나 저장·평가를 수행하지 않습니다.
- 비교 중 버전 또는 Workflow를 바꾸거나 목록을 새로 읽으면 이전 결과를 지웁니다. 권한이나 보관 상태가 바뀌어 읽지 못하면 결과 대신 안내를 표시합니다. 이미 편집 중인 캔버스와 서버의 저장 버전은 그대로입니다.

## 전체 Workflow 보관 가능 여부 확인 (Session 132)

- 저장한 Workflow에서 **Workflow 참조 및 버전 → 참조 및 버전 조회**를 누릅니다. 현재 선택한 버전이 최신 저장 버전과 일치하고, 서버가 전체 Workflow에 보관 제한이 없다고 확인하면 **보관** 버튼이 활성화됩니다. 버전 행의 개별 보관과 전체 Workflow 보관은 별개입니다.
- 목록에 없는 오래된 버전도 해제되지 않은 실행 예약, 다른 Workflow, 열린 등록 초안에 고정돼 있으면 전체 보관을 막습니다. **보관 잠금**이 표시되면 참조 목록과 실행 예약 대사를 확인하세요. 목록의 항목 수는 전체 참조 수가 아닙니다.
- 조회 이후 참조가 생기면 보관 요청은 서버에서 다시 차단됩니다. 이때 화면은 보관 요청을 자동 재시도하지 않고 상태만 다시 읽습니다. 진행 중인 미저장 편집은 그대로 남습니다.

## 고정된 하위 Workflow 그래프 보기 (Session 133)

- 부모 편집기에서 Workflow Condition 노드를 고릅니다. 노드에 하위 Workflow 참조를 적용한 뒤 **고정 하위 Workflow → 하위 그래프 조회**를 누르면, 참조에 지정된 ID·버전·승인 해시와 일치하는 저장본만 표시합니다. 설정란에 입력했지만 적용하지 않은 값은 조회 대상이 아닙니다.
- 노드 ID와 유형, 연결의 출발·도착 노드 및 포트를 읽기 전용으로 보여줍니다. 각 목록은 최대 20개를 표시하고, 생략이 있으면 전체 수를 안내합니다. 하위 Workflow의 설정 값은 화면에 표시하지 않으며, 그 자식까지 자동으로 조회하지 않습니다.
- 지정 버전을 읽을 수 없거나 참조와 일치하지 않으면 최신 버전으로 바꾸지 않고 안내를 표시합니다. 노드나 적용된 참조를 바꾸면 이전 결과는 지워집니다. 부모 초안, 실행 취소 기록, 저장본 및 실행 상태를 바꾸지 않습니다.

## 저장된 Workflow를 참조 노드로 추가 (Session 134)

1. 부모 Workflow 편집기의 캔버스 옆 **저장 Workflow 삽입**에서 **삽입할 Workflow**를 고릅니다. 원하는 Workflow가 없으면 기존 검색으로 소유한 목록을 다시 조회하세요.
2. **삽입 후보 버전 조회**에서 보관되지 않은 버전을 고르고 **삽입 버전 확인**을 누릅니다. ID·버전·승인 해시가 일치하는 저장본만 확인됩니다. 최신 버전으로 자동 변경하지 않습니다.
3. **저장 Workflow를 캔버스로 끌기**를 드래그하거나 키보드로 **고정 WorkflowCondition 추가**를 누릅니다. 현재 부모 초안에 참조 노드 하나만 추가되고, 하위 그래프나 연결을 복사하지 않습니다. 한 번의 실행 취소로 되돌릴 수 있으며 자동 저장·실행은 없습니다.

확인은 조회 당시의 저장 버전을 확인하는 절차입니다. 참조의 최종 유효성은 저장할 때 기존 서버 검사가 다시 판단합니다. 선택 또는 목록이 바뀌면 이전 확인 결과를 재사용하지 않습니다.

## 캔버스에서 적용된 하위 Workflow 참조 확인 (Session 135)

- Workflow Condition 카드의 **적용된 Workflow 참조** 표시에서 현재 캔버스에 적용된 고정 버전과 Workflow ID를 확인할 수 있습니다. 설정란에 새 참조를 입력해도 적용하기 전까지는 카드가 바뀌지 않습니다. 실행 취소·다시 실행을 하면 복원된 참조를 표시합니다.
- 참조가 비어 있거나 올바른 형식으로 고정되지 않았다면 **고정 참조 미완성**으로 표시합니다. 최신 버전으로 바꾸지 않습니다. 카드가 표시하는 평가 상태와 참조 정보는 별개이며, 버전 표시가 저장 또는 실행 가능 여부를 승인하는 것은 아닙니다.
- 이 표시는 추가 조회나 저장을 하지 않습니다. 현재 범위에서는 하위 Workflow의 이름이나 내부 조건 달성 횟수를 추정해 표시하지 않습니다. 하위 그래프는 이전과 같이 노드를 선택한 뒤 명시적으로 조회할 수 있습니다.

## 확인한 하위 Workflow 이름 표시 (Session 136)

- Workflow Condition 카드는 평소처럼 적용된 참조의 ID와 고정 버전을 표시합니다. 해당 노드의 **하위 그래프 조회**가 성공해 ID·버전·승인 해시가 적용된 참조와 일치하면, 조회한 저장본의 이름을 한 줄 더 표시합니다. 목록에 보이는 최신 버전의 이름으로 대체하지 않습니다.
- 다른 노드를 선택하거나 저장된 부모 Workflow를 다시 열거나 참조를 적용해 바꾸면 이름을 지웁니다. 다시 조회하는 동안이나 권한 오류가 난 경우에는 ID와 고정 버전만 보입니다. 참조는 그대로 두고 부모 이름이나 배치만 편집하면 확인된 이름을 유지합니다.
- 이름은 해당 편집기에서만 잠시 보여줍니다. 초안이나 JSON에 저장되지 않으며, 추가 자동 조회나 실행 요청도 발생하지 않습니다.

## 과거 Mixed 평가에서 직접 하위 호출의 감사 노드 집계 보기 (Session 137)

- **혼합 평가 목록 조회**에서 과거의 시장 입력 평가 한 건을 선택하고 **원본 검증 및 상세 조건 조회**를 누릅니다. 저장된 실행·평가와 고정 Workflow 참조가 일치하는 상세에서, 직접 호출된 하위 Workflow의 경로를 열면 **직접 호출 감사 노드 집계**가 표시될 수 있습니다.
- `유효 TRUE N / 감사 노드 M`은 그 호출에 기록된 노드 결과 M개 중 유효 결과가 TRUE인 N개를 뜻합니다. FALSE·UNKNOWN·SKIPPED·UNEVALUATED도 노드 결과로 기록돼 있으면 분모에 포함합니다. 노드 종류를 구분하지 않으므로 업무 조건만의 충족 개수나 현재 신호는 아닙니다.
- 최신 평가 기본 화면, 시계 전용 기록, 부모 경로, 한 단계 더 깊은 호출 또는 감사 결과가 없는 경우에는 집계를 표시하지 않습니다. 기록이 확인된 `0/M`과 기록 없음은 다릅니다. 집계를 보기 위해 새 조회나 실행이 추가로 발생하지 않습니다.


## 캔버스 분기선의 방향과 평가 상태 읽기 (Session 138)

- 연결선 끝의 화살표가 출력에서 입력으로 이어지는 방향을 보여줍니다. TRUE·FALSE·UNKNOWN 및 Switch 분기선에는 이름 옆에 `평가 경로`, `미선택 · SKIPPED`, `미평가 · UNEVALUATED`를 표시합니다. UNKNOWN 포트를 거친 경로도 실제로 평가된 경우에는 `평가 경로`로 보일 수 있습니다.
- 현재 캔버스와 정확히 일치하는 합성 평가가 있는 경우에만 평가 상태를 보여줍니다. 평가를 아직 읽지 않았거나, 그래프의 의미를 편집했거나, 실행이 중단됐거나, 다른 저장본의 응답이 늦게 도착한 경우 이전 상태를 표시하지 않습니다. 배치만 바꾸는 것은 그래프의 의미를 변경하지 않습니다.
- 이 표시는 화면의 기존 합성 평가 결과를 읽기 쉽게 보여주는 것으로, 과거 경로 감사나 현재 거래 신호가 아닙니다. 새로운 조회·저장·실행을 추가하지 않으며 주문 가능 여부를 뜻하지 않습니다.


## 캔버스에서 키보드로 선택 노드 복사·붙여넣기 (Session 139)

- Workflow 캔버스 또는 캔버스 안의 노드에 포커스를 두고, 복사할 노드를 선택한 뒤 `Ctrl+C`(또는 `⌘C`)를 누릅니다. 같은 캔버스에서 `Ctrl+V`(또는 `⌘V`)를 누르면 선택한 노드와 그 사이의 연결만 붙여넣습니다. 기존 **선택 복사**·**붙여넣기** 버튼과 동작이 같습니다.
- 새 노드와 연결에는 새 ID가 부여됩니다. 선택 밖으로 나가는 연결은 생기지 않으며, 적용된 설정은 그대로 복사됩니다. 한 번의 **실행 취소**로 방금 붙인 노드와 연결을 함께 없앨 수 있습니다.
- 복사 내용은 이 편집기에서만 잠시 유지되고, 다른 저장본을 열거나 같은 저장본을 다시 열면 지워집니다. 시스템 클립보드는 읽거나 쓰지 않습니다. 입력란이나 선택한 일반 텍스트에는 브라우저의 기본 단축키를 유지합니다. 붙여넣기는 로컬 편집이며 저장·검증·실행을 자동으로 하지 않습니다.


## 캔버스에서 키보드로 실행 취소·다시 실행 (Session 140)

- Workflow 캔버스나 그 안의 노드·연결선에 포커스를 둔 뒤, `Ctrl+Z` 또는 `⌘Z`로 마지막 캔버스 편집을 취소합니다. `Ctrl+Shift+Z`, `⌘Shift+Z` 또는 `Ctrl+Y`로 다시 실행합니다. 도구 모음의 **실행 취소**·**다시 실행**과 같은 기록을 사용합니다.
- 키보드로 실행을 취소하거나 다시 실행하면서 포커스된 노드나 연결선이 사라지면, 포커스가 캔버스로 돌아갑니다. 따라서 키보드에서 손을 떼지 않고 반대 동작을 이어서 할 수 있습니다. 입력란, 일반 텍스트 선택, 캔버스 밖의 기본 단축키에는 개입하지 않습니다.
- 되돌릴 편집이 없거나 드래그 중이거나 편집기가 다른 작업을 처리 중이면 단축키가 편집 기록을 바꾸지 않습니다. 실행을 취소한 뒤 새 편집을 하면 그 이후의 다시 실행 기록이 지워집니다. 저장본을 다시 열면 기록을 초기화합니다. 이 동작은 로컬 초안에만 적용되며 저장이나 실행을 자동으로 하지 않습니다.


## 드래그 없이 Workflow 포트 연결하기 (Session 141)

- Workflow 편집기에서 **포트 연결**을 열고 시작 노드·출력 포트·대상 노드·입력 포트를 차례로 선택합니다. 키보드 Tab과 방향키만으로 선택할 수 있고, **연결 추가**를 눌러야 선이 생깁니다. 기존 드래그 연결도 그대로 사용할 수 있습니다.
- 중복·순환 연결이나 이미 연결된 단일 입력은 기존 연결 규칙에 따라 거절됩니다. 저장본을 다시 열거나 선택한 노드·포트가 유효하지 않게 되면 해당 선택으로 연결할 수 없습니다.
- 연결은 현재 로컬 초안에만 추가되며 한 번에 실행 취소할 수 있습니다. 연결이 추가됐다는 표시가 전체 Workflow의 검증·저장·실행을 뜻하지는 않습니다.


## 연결선 대신 목록에서 포트 연결 하나 분리하기 (Session 142)

- Workflow 편집기의 **포트 연결**에서 **삭제할 연결** 목록을 엽니다. 연결선에 포커스를 둘 필요 없이 출발 노드·출력 포트, 도착 노드·입력 포트와 연결 ID를 확인해 원하는 항목을 고릅니다. 같은 두 노드를 잇는 연결도 포트와 ID로 구분됩니다.
- **선택한 연결 삭제**를 누르면 그 연결만 현재 초안에서 제거됩니다. 노드를 선택한 상태라도 선택한 노드나 다른 연결은 지워지지 않습니다. **실행 취소** 한 번으로 같은 ID의 연결을 복원할 수 있습니다.
- 저장본을 다시 열거나 선택했던 연결이 현재 초안에서 바뀌면 다시 선택해야 합니다. 이 동작은 로컬 편집이며 서버의 저장본을 삭제하거나 자동으로 저장·실행하지 않습니다.


## 캔버스에 표시된 합성 평가가 언제 이루어졌는지 확인하기 (Session 143)

- Workflow 캔버스에서 **마지막 합성 평가** 옆의 평가 순번과 시각을 확인합니다. 현재 캔버스와 정확히 일치하는 DRY_RUN 합성 결과만 표시합니다. 표시되는 시각은 서버에 기록된 평가 시각이며, 데이터 수집 시각·실시간 연결 확인 시각·현재 시각이 아닙니다.
- 확실히 일치하는 평가가 없으면 **미평가**로 표시되고, 이전 평가의 순번이나 시각을 대신 보여주지 않습니다. 일치하는 평가가 있어도 시각을 확인할 수 없다면 **시각 확인 불가**로 표시합니다.
- 그래프의 의미를 바꾸면 이전 표시가 사라지고, 실행 취소로 다시 같은 정의가 되면 확인된 평가를 다시 볼 수 있습니다. 배치만 바꾸거나 같은 대상의 새 조회를 기다리는 동안에는 이미 확인된 마지막 평가가 남을 수 있습니다. 이 표시를 위해 새 조회나 실행을 하지 않습니다.


## 실행 모니터에서 상태 기준 시각과 연결 확인 시각 구분하기 (Session 144)

- 실행 목록과 상세 모니터에는 **상태 스냅샷 수신 기준**과 **서버 확인** 시각이 따로 표시됩니다. 상태 시각은 화면에 표시 중인 상태 본문에 서버가 붙인 시각입니다. 서버 확인은 가장 최근에 확인한 서버 통신의 시각입니다.
- 서버가 상태를 변경하지 않고 연결 확인 신호만 보내면 서버 확인 시각만 바뀝니다. 새 상태 본문이나 기존 REST 대체 조회 결과를 받으면 상태 시각이 갱신됩니다. 어느 시각도 새 평가가 실행됐다는 뜻은 아닙니다. 평가 시각은 기존 평가 항목에서 따로 확인합니다.
- 연결 끊김, 권한 거절 또는 조회 대상 변경 후에는 이전 상태를 새로 확인한 것처럼 표시하지 않습니다. 같은 실행과 고정 버전의 유효한 새 응답을 받은 뒤에만 다시 표시합니다.


## 현재 원본 조건과 달성 후 유지 상태 구분하기 (Session 145)

- 정확히 일치하는 고정 버전의 합성 실행을 볼 때, 래치의 현재 원본 조건이 FALSE인데 평가 결과가 이전 달성을 유지하고 있다면 상세에 **달성 후 유지**가 표시됩니다. 기존 원본/유효 결과는 계속 함께 표시됩니다.
- 현재 원본 조건을 확인할 수 없는 UNKNOWN 상태에서도 평가기가 이전 달성을 유지한다는 증거가 있으면 **달성 후 유지 · 원본 확인 불가**로 표시됩니다. 이는 현재 원본 조건이 참이라는 뜻이 아닙니다.
- 평가 결과나 고정 실행이 일치하지 않거나 실행이 중단되면 이 설명을 표시하지 않습니다. 과거 이력·시장 확정 평가의 별도 경로를 바꾸지 않으며, 추가 조회·실행이나 실주문 가능 여부를 뜻하지 않습니다.


## 실행 목록에서 각 실행의 기록된 평가 시각 보기 (Session 146)

- **DRY_RUN 실행 모니터링** 목록의 각 행에서 그 실행 상태에 기록된 합성 평가 시각을 확인할 수 있습니다. 같은 Workflow의 다른 실행이나, 목록 전체의 스냅샷·서버 확인 시각을 대신 사용하지 않습니다. 중단된 실행이라도 그 실행에 남아 있는 평가 기록은 볼 수 있습니다.
- 아직 기록이 없는 실행과 평가 순번은 있지만 시각을 확인할 수 없는 실행을 구분합니다. 확인할 수 없는 시각은 다른 시간으로 채우지 않습니다.
- 이 시각은 실행 상태의 합성 평가 기록입니다. 확정 평가 이력의 최신 시각이나 원본 데이터의 시각, 현재 조건 충족 여부를 뜻하지 않습니다. 목록 표시를 위해 상세를 미리 조회하거나 실행을 시작하지 않습니다.


## 대시보드에서 활성 Workflow 목록 열기 (Session 147)

- 상단의 **활성 Workflow**를 누르면 DRY_RUN 실행 모니터에서 **활성 실행만** 보입니다. 서버가 RUNNING·MONITORING·WAITING으로 분류한 실행만 모아서 페이지를 나눕니다. 앞쪽에 중단되거나 수동 대기 중인 실행이 있어도 그 행들이 활성 목록의 자리를 차지하지 않습니다.
- **전체 실행**으로 바꾸면 중단, 수동, 그 밖의 상태를 포함한 기존 목록이 보입니다. 보기 방식을 바꾸면 해당 목록의 첫 페이지에서 다시 시작합니다.
- 활성 **정의** 수는 같은 Workflow의 복수 실행을 한 번만 세고, 활성 **실행** 수는 실행마다 셉니다. 그래서 하나의 정의에 해당하는 실행이 목록에 여러 행으로 나올 수 있습니다. 목록을 열거나 필터를 바꿔도 실행을 시작하거나 변경하지 않습니다.


## 실행 목록에서 현재 열어 둔 상세 확인하기 (Session 148)

- 실행 목록에서 행을 선택해 상세를 정상적으로 열면 그 행에 **열린 실행**이 표시됩니다. 같은 Workflow와 버전을 공유하는 여러 실행 중에서도 실제로 열린 실행 ID에만 붙습니다.
- 새 행을 열고 있는 동안에는 미리 표시하지 않습니다. 조회에 실패하거나 조회 중 다른 초안을 열거나 편집했다면 이전 응답으로 새 편집기를 덮거나 표시하지 않습니다. 실행 ID 입력란의 텍스트를 바꾸는 것만으로 열린 실행이 바뀌지는 않습니다.
- 전체/활성 목록이나 페이지를 전환해도 같은 상세가 열려 있고 정확한 행이 보이면 그 행에 다시 표시됩니다. 중단된 실행의 이력도 열어 볼 수 있으므로, **열린 실행**은 활성 실행이나 실행 승인이라는 뜻이 아닙니다.


## 중단된 실행의 서버 기록 사유 확인하기 (Session 149)

- 고정 버전과 일치하는 **실시간 실행 상태**의 중단된 실행에서는 서버가 기록한 중단 사유를 볼 수 있습니다. **명시적 중단 요청**은 Stop 요청 경로로 중단됐다는 뜻이고, **중단 조건 충족**은 평가에서 Stop 조건이 유효 TRUE로 판정됐다는 뜻입니다.
- 중단 사실은 확인했지만 저장된 사유가 없거나 분류할 수 없으면 **확인 불가**로 표시합니다. 실행 자체나 고정 버전의 일치를 확인하지 못한 경우에는 사유를 표시하지 않습니다. 클릭한 버튼이나 연결 상태만으로 중단 사유를 추정하지 않습니다.
- 이 표시는 기존 서버 기록을 읽는 기능입니다. 실행을 다시 시작하거나 기존 주문을 취소하거나 보유 포지션을 정리하지 않습니다.


## 검증된 과거 Mixed 평가의 하위 조건식 집계 보기 (Session 150)

- 과거 Mixed 평가 목록에서 시장 입력 평가를 명시적으로 선택하고 **원본 검증 및 상세 조건 조회**를 누릅니다. 검증된 직접 하위 Workflow 경로를 열면 당시 고정된 정의의 **조건식 충족 N / 평가 조건식 M**을 볼 수 있습니다.
- 기존 **감사 노드 집계**와는 다른 수치입니다. AND/OR나 래치로 묶인 조건은 바깥 조건식 하나로, 독립 조건은 별도 항목으로 셉니다. 이때 유효 결과가 TRUE인 조건식만 분자에 포함합니다. 확인된 0/M과 확인할 수 없어 표시하지 않는 경우는 다릅니다.
- 최신 기본 화면, 시계 전용 평가, 부모 경로, 두 단계 이상 깊은 호출 또는 과거 고정 정의와 평가 증거가 불완전한 경우에는 집계를 표시하지 않습니다. 최신 하위 버전으로 바꾸거나 추가 조회·실행을 하지 않으며, 현재 거래 가능 여부를 뜻하지 않습니다.

## 보관 잠금의 내 실행 예약 확인 (Session 151)

- 저장한 Workflow에서 **Workflow 참조 및 버전 → 참조 및 버전 조회**를 누릅니다. 최신 저장 버전에 **보관 잠금**이 확인되면 **내 미해제 실행 예약 조회**를 누를 수 있습니다. 선택한 Workflow를 직접 참조하는 본인 예약만, 버전 목록에 없는 오래된 버전까지 포함해 조회합니다.
- 예약 ID, 당시 Workflow 버전, 예약 상태를 읽기 전용으로 표시합니다. 다른 Workflow와 이미 해제된 예약은 포함하지 않습니다. 페이지가 더 있으면 다음 페이지를 명시적으로 조회합니다.
- 내 실행 예약이 없어도 다른 Workflow나 초안 등으로 인해 보관이 막힐 수 있습니다. 이 화면은 잠금을 해제하지 않으며 보관·실행·복구·예약 해제를 수행하지 않습니다. 필요한 경우 기존 **실행 예약 대사**에서 별도로 확인하세요.

## 실행 ID를 직접 조회하는 동안 편집을 이어가기 (Session 152)

- **실행 ID → 실행 조회**로 해당 실행의 고정 저장본과 상세를 열 수 있습니다. 조회가 끝나기 전에 다른 Workflow나 새 편집기를 열거나, Workflow를 수정하거나, 실행 ID를 다시 입력하면 먼저 요청한 결과는 새 화면에 적용되지 않습니다. ID를 바꿨다가 원래 값으로 되돌렸을 때도 다시 **실행 조회**를 누르세요.
- 지난 요청에서 오류가 나도 바뀐 편집기에 표시하지 않습니다. 현재 요청에서 발생한 오류는 계속 표시합니다. 수동 조회는 실행 목록의 특정 행을 연 것으로 표시하지 않으며, 실행을 시작하거나 저장하지 않습니다.

## 합성 지표의 마지막 관측값과 비교 기준 (Session 153)

- 일반 합성 실행의 **실시간 실행 상태**에서 단순 수준 비교 지표를 보면 **마지막 합성 평가 관측값**과 **고정 비교 기준**을 확인할 수 있습니다. 예를 들어 `0 index`를 그 실행의 고정 저장본 기준인 `≥ 10 index`와 비교한 것이고, 현재 시세나 새 실시간 신호를 뜻하지 않습니다.
- 지표 단위와 소수 문자열은 저장된 평가 그대로 표시합니다. 값을 다시 계산하지 않습니다. 관측값 없음·평가 불명, 반복 관측으로 이전 판정을 사용한 경우, 교차·반전·변화율·범위 비교, 시계 전용이나 중단·이미 보관된 실행, 확정 원장 경로에서는 이 표시가 나오지 않습니다.

## 현재 실행 상태를 다시 읽는 동안 편집하기 (Session 156)

- **시계 및 실행 상태 조회**는 현재 실행과 그 실행에 고정된 저장본의 상태만 갱신합니다. 같은 화면에서 작성하던 초안, 실행 ID 입력란과 실행 취소 기록은 그대로 둡니다.
- 조회 중 다른 Workflow나 새 편집기를 열면 이전 결과나 오류는 새 화면에 붙지 않습니다. 현재 요청의 응답이 다른 저장 버전이라면 화면을 바꾸지 않고 확인할 수 없다고 안내합니다. **실행 조회**로 의도적으로 다른 실행을 여는 동작과는 별개입니다.
