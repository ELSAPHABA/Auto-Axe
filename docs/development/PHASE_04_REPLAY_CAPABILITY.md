# Phase 4: Workflow 조건 재생 지원 범위

이 문서는 [Phase 4 계획 P4.7][plan]의 일부인 노드 누락 점검이다. 기준은 Session 27 종료 커밋 `d37112aa3afa174cf367edad79c2385cb9a629e5`의 [Graph v2 계약][schema], [서버 Graph 검증][graph] 및 [조건 재생 구현][replay-allowlist]이다. S28에서 범위를 대조했고 S29~34에서 Latch·Wait, Timeout, Cooldown, Switch, Branch·Join, Fork의 합성 동작 증거를 추가했다. 허용 목록과 백테스트 실행 범위는 변경하지 않았다.

## 조회 기준

- 인벤토리는 Graph v2의 `properties.nodes.items.discriminator.mapping`에 정의된 `node_type` 19개다. 이는 [승인된 기능 카탈로그][catalog] 전체와 같지 않다. 시작 이벤트·데이터 공급자·위험 정책·작업과 화면처럼 노드 종류가 아닌 기능도 별도로 매핑해야 한다. 예를 들어 Clock과 Refresh는 이 Graph v2의 `node_type`이 아니다.
- `ADMITTED` 12개는 해당 종류만으로는 이 재생 입장 검사에서 거절하지 않는다는 뜻이다. 유효한 포트·입력 수·종료 노드·비순환 그래프, 고정 시계열 등 다른 조건은 그대로 적용한다. S28의 공통 시험에 더해, 현재 허용 12개 모두에서 적어도 한 가지 합성 경로의 노드별 출력 또는 상태를 직접 검증했다. 이 수는 종류별 좁은 증거가 하나 이상 있다는 뜻이지, 모든 설정·조합·경계나 승인된 기능 우선순위 P0~P2 전체를 검증했다는 뜻이 아니다.
- `BLOCKED` 7개는 Graph v2에서 표현할 수 있지만 조건 재생에는 넣을 수 없다. 다른 조건이 정상인 Graph라도 하나라도 포함하면 `ValueError`(`replay requires a scalar condition-only graph`)로 평가 전에 전체 요청을 거부한다. 노드를 빼거나, `UNKNOWN`으로 바꿔 진행하거나, 실제 서비스로 대신 보내지 않는다.
- [공통 입장 검사][prepare]는 `replay_workflow_conditions`, `build_workflow_replay_checkpoint`, `resume_workflow_replay_conditions`에 함께 적용된다. Graph 모델 자체는 `DRY_RUN`과 `fixture_only=True`만 받는다. 이 모델 표기는 운영 Workflow 활성화나 주문 의도 생성을 허용한다는 뜻이 아니다.

## Graph v2 종류별 대조

| `node_type` | 입장 | 재생 증거 및 제한 |
|---|---|---|
| `branch` | ADMITTED | [S33][s33-branch-join]에서 한 합성 시계열의 TRUE·FALSE는 각각 자기 Wait 경로만 선택한다. 원본 조건이 UNKNOWN이면 두 Wait 경로는 `SKIPPED`이고, Join 밖의 UNKNOWN 진단만 선택된다. 진단 노드의 TRUE는 선택 표시이며 Branch의 결과는 UNKNOWN이다. 다른 분기 그래프 전체를 검증한 것은 아니다 (FR-526). |
| `condition_result` | ADMITTED | [S16][s16-level]에서 같은 종료 노드가 공개 전 UNKNOWN, 공개~TTL 경계 TRUE, 만료 후 UNKNOWN을 반환했다. [S17][s17-sequence]도 이어서 재생한 출력이 전체 재생과 같음을 보여준다. 다른 Workflow에서 이 노드를 호출하는 검증은 아니다 (FR-527). |
| `controlled_loop` | BLOCKED | 참조 조건과 반복 시점·횟수 상태는 현재 단일 테이프 재생에 제공하지 않는다. 정상 Graph에서도 차단한다 (FR-511). |
| `cooldown` | ADMITTED | [S31][s31-cooldown]에서 최초 TRUE가 3초 쿨다운을 시작했다. 확인된 FALSE 뒤의 TRUE가 기간 안에 채택되면 억제되고, 그 TRUE가 계속되면 만료 시각에도 통과하지 않는다. 같은 조건에서 TRUE가 만료 시각 또는 그 뒤에 처음 채택되면 한 번 통과하고 새 기간을 시작한다. 단일 활성 합성 경로의 결과이며 주문 중복 방지나 운영 타이머의 증거가 아니다 (FR-511). |
| `fork` | ADMITTED | [S34][s34-fork-join]에서 한 지정 조건의 동일한 값과 참조가 한 가상 평가 안에서 1초·3초 Wait 두 노드로 전달됐다. 두 Wait는 각자의 시간을 판정했다. 논리 경로를 나누는 검증이며 Worker 병렬 실행이나 운영 작업 동시성의 증거는 아니다 (FR-526). 일반 Workflow의 [Fork/Join DB 테스트][core-fork-join]와 구별한다. |
| `group_comparison` | BLOCKED | 두 그룹의 고정 버전과 동일한 시점·가격 정합성을 평가할 재생 입력이 없다 (FR-523~525). |
| `group_condition` | BLOCKED | 그룹 정의·집계·출처 참조·품질 정책이 포함된 재생 입력이 없다 (FR-523~525). |
| `group_member_condition` | BLOCKED | 구성종목별 시점 증거와 집계 정족수를 검증할 재생 입력이 없다 (FR-524~525). |
| `indicator` | ADMITTED | [S01 순수 시점 시험][s01-pit], [S16][s16-level]의 지정 시계열 수준 비교·TTL·워터마크, [지연 공개 후 crossing][s16-cross]과 [변화율][s16-pct] 확인. 단일 합성 시계열 동작이며 가격·뉴스·기술지표 전체를 검증하지 않았다 (FR-506~509, FR-512~513). |
| `intent` | BLOCKED | 주문 의도 생성을 재생 범위에서 제외한다. 외부 주문뿐 아니라 내부 의도도 생성하지 않는다 (FR-510, FR-515~516). |
| `join` | ADMITTED | [S33][s33-branch-join]의 ALL은 미선택 쪽을 거짓으로 세지 않고 선택된 Wait을 따른다. 둘 다 미선택이면 결과도 `SKIPPED`다. [S34][s34-fork-join]에서 두 Wait가 모두 활성일 때, 1초 경계에는 ANY만 TRUE이고 정확히 3초에는 ALL도 TRUE다. 모든 입력 조합이나 운영 합류의 증거는 아니다 (FR-526). |
| `latch` | ADMITTED | [S29][s29-latch-wait] 단일 지정 시계열에서 첫 참을 반복 제공해도 한 번만 집계하고, 확인된 거짓으로 재무장한다. 두 번째 참은 공개됐어도 가용해지기 전에는 집계하지 않으며, 가용 시각에 래치가 달성된다. 합성 상대 만료만 확인했으며 절대/영업일 만료와 리셋 조합은 미검증 (FR-531~532). |
| `logic` | ADMITTED | [S17][s17-logic]의 동일 시계열 조건과 Sequence를 결합한 AND 한 경로를 검증했다. OR·NOT·N-of-M과 모든 입력 조합은 아님 (FR-503~504, FR-511). |
| `sequence` | ADMITTED | [S17][s17-sequence]에서 같은 시계열의 두 조건이 단계를 순서대로 진행하며, 네 분할 지점에서 재개 후 전체 재생과 같은 상태·출력을 보였다. 일반 실행 분기나 주문 단계까지 검증한 것은 아니다 (FR-502). |
| `stop` | BLOCKED | 독립 Stop은 현재 조건 결과와 별개인 실행 상태 변경이라 제외한다. 운영 중단이나 자동 청산을 재현하지 않는다 (FR-505). |
| `switch` | ADMITTED | [S32][s32-switch]의 고정 2케이스에서 둘 다 TRUE면 `case_1`, 앞선 케이스가 UNKNOWN이고 두 번째가 TRUE면 `unknown`만 선택한다. 첫 케이스 FALSE·둘째 TRUE면 `case_2`, 둘 다 FALSE면 `default`다. `unknown`으로 연결된 진단 노드의 TRUE는 경로 선택 표시이며 Switch의 결과는 UNKNOWN을 유지한다. 다른 케이스 수·그래프·운영 분기는 검증하지 않았다 (FR-526). |
| `timeout` | ADMITTED | [S30][s30-timeout]에서 계속 활성인 Timeout은 첫 가상 평가 시각에 기산한다. 초기 입력이 FALSE이거나 채택할 관측이 없어 UNKNOWN이어도 같다. 처음 채택된 TRUE는 3초 경계 1µs 전에는 통과하지만 정확히 3초부터는 처음 채택됐더라도 유효 결과가 UNKNOWN이다. 선택 변경·재진입과 세션 리셋은 미검증 (FR-511). |
| `wait` | ADMITTED | [S29][s29-latch-wait]에서 래치 달성 후 2초 경계 1µs 전에는 FALSE, 정확히 2초에는 TRUE다. 원시 조건이 FALSE로 바뀌어도 유지된 래치가 Wait을 이어가며, 달성 후 정확히 6초가 되는 상대 만료 경계에서 Wait이 해제된다. [S33][s33-branch-join]에서는 Branch에서 벗어난 Wait의 상태가 제거되며, 같은 경로에 재진입하면 가용해진 관측을 처음 평가한 가상 시각부터 다시 센다. 그 밖의 활성 경로와 거래 세션 경계는 미검증 (FR-511). |
| `workflow_condition` | BLOCKED | 핀된 하위 Workflow 정의·버전·호출 경로별 상태를 제공하거나 조회하지 않는다. `condition_result`가 허용된다고 하위 호출을 허용하는 것은 아니다 (FR-527~528). |

세션 기준에서 저장된 Graph v2 JSON과 서버 모델의 19개 키가 일치함을 별도로 대조했다. 기존 [CI 계약 생성 점검][schema-ci]은 저장된 계약과 코드에서 생성한 계약의 차이를 검사한다. [S28 모델 분할 회귀][s28-partition]는 런타임 모델과 허용 목록이 12개 허용·7개 차단으로 빠짐없이 분할되는지 검사한다. [거부 시험][s28-blocked]은 [S16의 세 종류 거부 시험][s16-reject]을 7개 전체와 세 진입점으로 확대했다. 유효한 Graph 종류 7개와 진입점 3개의 조합 21개 모두에서 평가기가 한 번도 호출되지 않았다. [공통 합성 시험][s28-allowed]은 12종이 들어간 한 Graph를 세 평가 시각에 재생했으며, 첫 시각 후 재개한 결과가 연속 재생 뒤 구간과 같고 Refresh·의도·하위 호출·중단 상태가 없음을 검사했다. 이 시험은 각 노드의 모든 출력과 경계 규칙을 확인하지는 않는다.

[S29 경계 시험][s29-latch-wait]은 합성 개정 5개를 13개 가상 평가 시각에서 재생했다. [미래 증거 대조][s29-prefix]에서는 두 번째 참의 행을 삭제하거나 더 낮은 값으로 바꿔도 가용 시각 전에는 앞 구간 재생과 체크포인트가 동일했다. 가용해진 뒤에는 낮은 값도 실제 관측으로 채택되지만 거짓이므로 두 번째 히트가 되지 않는다. [재개 대조][s29-resume]는 첫 히트 직전부터 만료 1µs 전까지 여덟 분할 지점에서 재개 결과가 연속 재생과 동일함을 확인했다. 입력 순서를 뒤집고 같은 시각을 다른 UTC 오프셋으로 제공해도 같았으며 Refresh·의도·하위 호출·중단 상태는 생기지 않았다. 이 근거는 메모리 내 단일 시계열에 한정된다.

[S30 경계 시험][s30-timeout]은 네 가지 합성 입력 조합을 아홉 가상 평가 시각에서 재생했다. 첫 관측의 존재 여부와 지연된 TRUE의 가용 시각만 바꿨다. 제한 시각에 원시 TRUE와 관측 참조는 실제 채택되지만 Timeout과 종료 결과는 UNKNOWN이다. 이후 같은 관측을 제공하거나 새 FALSE·TRUE가 채택되어도 처음 시각을 다시 설정하지 않는다. [재개 대조][s30-resume]는 조합당 여섯 분할 지점(총 24개)에서 체크포인트 재개와 연속 상태가 같음을 확인했다. 경계 1µs 전 체크포인트에는 그때 가용해진 행만 포함됐다. 이 검증은 가상 시계에서 조건 결과를 계산한 것이고, 운영 Clock·Refresh 요청 만료·작업 취소나 제한 시간은 검증하지 않았다.

[S31 경계 시험][s31-cooldown]은 FALSE가 관측된 뒤 새 TRUE의 가용 시각을 만료 1µs 전·정확한 만료·만료 1µs 후로 옮겨, 각 경우 12개 가상 평가 시각을 확인했다. 일찍 채택돼 억제된 TRUE를 만료 때 재발생시키지 않았고, 경계 또는 직후 처음 채택된 새 TRUE는 한 번만 유효했다. 이후 별도로 확인된 FALSE 다음의 TRUE는 세 경우 모두 다시 한 번 통과했다. [동일 원본 시각 수정 대조][s31-correction]에서는 새 개정이 만료 시각에 프레임으로 제공됐지만 기존 워터마크로 인해 채택되지 않았다. 결과는 UNKNOWN이고 쿨다운 시작 시각은 그대로였다. [재개 대조][s31-resume]는 세 가용 시각마다 여섯 분할 지점(총 18개)에서 같은 전체 상태를 확인했다. 이 증거는 계속 활성인 경로에 한정되며, UNKNOWN 뒤의 재무장 정책·선택 변경·운영 주문 중복 방지는 확인하지 않았다.

[S32 우선순위 시험][s32-switch]은 같은 지정 시계열의 합성 개정 네 개를 13개 시각에서 재생했다. 케이스 1은 10 이상·신선도 3초, 케이스 2는 5 이상·20초다. 첫 관측의 3초 경계에서는 두 케이스가 여전히 TRUE이지만, 1µs 뒤에는 케이스 1의 참조만 신선도에서 제외됐다. 케이스 2가 TRUE여도 이때 `unknown` 외의 세 진단 노드는 `SKIPPED`였다. 뒤늦게 가용해진 값 10은 정확한 임계값에서 케이스 1로 돌아갔다. 이 관측도 가용 시각이 아니라 공개 시각부터 신선도를 잰다. 연결과 테이프의 배열 순서를 뒤집어도 평가·상태는 같았으나, 서로 다르게 작성된 Graph의 체크포인트 바이트까지 호환된다는 검증은 아니다. [미래 증거 대조][s32-prefix]는 지연 개정 두 건을 각각 빼거나 값을 바꿔도 가용 전 구간과 체크포인트가 같고, 가용 뒤에는 값 차이에 따라 경로가 달라짐을 확인했다. [재개 대조][s32-resume]는 같은 Graph의 여덟 분할 지점에서 가상 시계의 뒤 구간과 상태를 그대로 재현했다. 실제 실행 분기나 주문 부작용을 검증한 것은 아니다.

[S33 경로 시험][s33-branch-join]은 단일 지정 시계열의 합성 개정 세 개를 13개 시각에서 재생했다. 최초 TRUE 경로는 1초 만에 미선택되어 대기 상태가 사라졌다. 뒤이어 선택된 FALSE 경로는 자기 2초가 끝난 평가에서만 Join을 통과했다. 이때 주 결과 TRUE는 FALSE 경로의 Wait가 끝났다는 뜻이며, 원본 Branch의 FALSE를 TRUE로 바꾼 것이 아니다. 재진입용 TRUE는 기준 시각에서 4초 뒤 공개됐지만 4.2초에야 채택됐다. TRUE 경로의 Wait는 4.2초부터 새로 시작해 6.2초 1µs 전에는 미완료, 정확히 6.2초에 완료됐다. [신선도 공백 대조][s33-prefix]는 이전 관측이 만료되고 새 관측이 아직 미가용인 평가 시각을 추가했다. 두 Wait가 모두 미선택되어 상태가 사라졌고, 지연 행을 빼거나 값만 바꿔도 가용 전 구간과 체크포인트는 같았다. 값이 낮은 대조 입력이 채택된 뒤에는 FALSE 경로도 이전 완료 상태를 쓰지 않고 처음부터 대기했다. [재개 대조][s33-resume]는 아홉 분할 지점에서 같은 가상 평가 상태가 복구됐는지 확인했다. Join(ANY), Fork, 실제 실행 분기나 주문은 범위에 포함하지 않았다.

[S34 Fork·합류 시험][s34-fork-join]은 합성 개정 세 개와 14개 가상 평가 시각을 사용했다. 원본 관측이 없을 때는 두 Wait와 합류가 모두 UNKNOWN이다. 같은 TRUE가 두 Wait를 시작하면, 1초 경계 1µs 전에는 둘 다 미완료, 정확히 1초에는 ANY만 TRUE, 정확히 3초에는 ALL도 TRUE였다. 합류에 기록되는 공통 입력 참조는 한 번만 남았다. 관측된 FALSE에서는 두 경로 모두 활성인 채 대기 시작 시각이 비워졌다(`SKIPPED`가 아님). 뒤이은 참은 기준 시각에서 6초에 공개돼 7.2초에 채택됐으며, 두 Wait 모두 7.2초를 새 기준으로 삼았다. [지연 입력 대조][s34-prefix]는 그 행을 빼거나 낮은 값으로 바꿔도 가용 전 재생과 체크포인트가 같고, 가용 뒤 낮은 값은 두 대기를 시작하지 않음을 확인했다. [재개 대조][s34-resume]는 아홉 분할 지점에서 두 대기 시작 시각과 ANY/ALL 상태를 포함한 평가 전체가 연속 재생과 같음을 확인했다. 논리 분기와 합류에 대한 이 한 사례의 근거이며 작업 동시성이나 전체 기능 수용 검증은 아니다.

## 재생과 합성 보고서의 경계

1. [S16 재생][replay-clock]은 고정된 Graph 하나, 시계열·원본·이벤트 키 각 하나, UTC로 환산해 엄격히 증가하는 1~256개 평가 시각 및 합성 원본 행 최대 1,024개를 받는다. 공개 시각과 가용 시각을 모두 통과한 증거 중 지정 범위의 개정을 선택한다. 공개 시각 또는 실제값이 없는 행은 관측값이 되지 않는다. 프레임에 표시된 제공 참조는 신선도·세션·워터마크 검사 후 실제 채택된 참조와 다를 수 있다.
2. [효과 검사][effect-guard]는 공용 평가기를 재사용하더라도 Refresh 요청, 새 의도, 보류·발행·Refresh 시도·액션 활성화 상태, 하위 실행 상태, 중단 상태가 생기면 실패시킨다. [S17 체크포인트][resume]는 호출자가 준 상태를 신뢰해 실행하지 않는다. 같은 고정 증거와 가상 시각으로 앞 구간을 재평가해 바이트를 비교한 뒤, 그 결과로 뒤 구간을 이어간다. 영속 저장, 빠른 복구, 서명 검증이나 운영 장애 복원에 대한 증거가 아니다.
3. [S25 보고서][s25], [S26 JSON][s26], [S27 재현 확인][s27]은 입력으로 이미 받은 합성 청산만 집계한다. 미확정 주차의 범위와 완전성 표시는 남기되, 그 주차에 제공된 부분 청산 행은 거래 로그와 공개 입력 식별에 포함하지 않는다. 미확정 주차가 하나라도 있으면 전체 기간 자산곡선·낙폭·손익비를 보류한다. S16/S17 조건 프레임을 주문, 체결 또는 S25의 청산 원장으로 변환하는 경로는 없다. 체크섬과 입력 식별자는 승인·서명·원본 공급자 증명이 아니다.

## P4.7에서 남은 검증

| 게이트 | 종료 판단에 필요한 증거 |
|---|---|
| 승인 카탈로그 전체 대조 | [Workflow 명세의 P0~P2 우선순위][priorities]는 프로젝트 Phase 0~2와 별개다. 이 목록을 [기능 요구사항(FR)][fr]과 대조해 노드·트리거·어댑터별로 매핑한다. 각각의 지원 여부, 필요한 시점 자료와 검증 경로, 거부 이유를 기록한다. 위 19종 표나 12종 입장 검사만으로 통과 처리하지 않는다. |
| 재생 동작과 시뮬레이터 일치 | 종류별 시험에 포함되지 않은 조합과 개별 경계 정책을 가상 시계·UNKNOWN·미선택·만료/리셋·연속/분할 재개로 검증한다. 현재 차단 경로는 유지하며, 범위를 별도로 승인할 때만 필요한 증거·상태 격리·실행 모형을 정의한다. 전략 결과에서 합성 주문·체결·비용·부분체결로 이어지는 검증이나 실제 데이터에서의 누수·권한 검증은 여기서 확인하지 않았다. |
| 실행 작업과 결과 전달 | 권한이 있는 백테스트 요청의 실행 단위, 진행률·취소·재시작, 멱등성, Worker 자원 격리, 입력·데이터셋·모델·코드 버전의 보존을 증명한다. API 및 UI에서 거부 이유, 거래/데이터 공백, 결과와 재현 식별을 같은 범위로 보여주는 검증이 필요하다. |

P4.7과 Phase 4는 완료로 판단하지 않는다. 이 대조표는 운영 BACKTEST 작업/API/UI, 실제 데이터·계좌·주문, AWS 배포 또는 LIVE 권한을 열지 않는다.

[plan]: PHASE_PLAN.md#L128-L144
[catalog]: ../function/trading-workflow.md#L187-L203
[priorities]: ../function/trading-workflow.md#L383-L425
[fr]: ../function/specification.md#L132-L166
[schema]: ../../packages/contracts/workflow/v2.schema.json#L1408-L1430
[graph]: ../../apps/backend/src/autoaxe/domain/workflow_core.py#L369-L510
[replay-allowlist]: ../../apps/backend/src/autoaxe/domain/workflow_replay.py#L23-L42
[prepare]: ../../apps/backend/src/autoaxe/domain/workflow_replay.py#L122-L150
[replay-clock]: ../../apps/backend/src/autoaxe/domain/workflow_replay.py#L77-L150
[effect-guard]: ../../apps/backend/src/autoaxe/domain/workflow_replay.py#L153-L191
[resume]: ../../apps/backend/src/autoaxe/domain/workflow_replay.py#L271-L306
[s01-pit]: ../../apps/backend/tests/test_phase4_pit_fixture.py#L74-L126
[s16-level]: ../../apps/backend/tests/test_phase4_workflow_replay.py#L51-L93
[s16-cross]: ../../apps/backend/tests/test_phase4_workflow_replay.py#L96-L126
[s16-pct]: ../../apps/backend/tests/test_phase4_workflow_replay.py#L181-L198
[s16-reject]: ../../apps/backend/tests/test_phase4_workflow_replay.py#L251-L291
[s17-logic]: ../../apps/backend/tests/test_phase4_workflow_replay_checkpoint.py#L42-L61
[s17-sequence]: ../../apps/backend/tests/test_phase4_workflow_replay_checkpoint.py#L104-L153
[schema-ci]: ../../.github/workflows/phase0.yml#L24-L27
[s28-partition]: ../../apps/backend/tests/test_phase4_replay_node_capability.py#L170-L178
[s28-blocked]: ../../apps/backend/tests/test_phase4_replay_node_capability.py#L188-L218
[s28-allowed]: ../../apps/backend/tests/test_phase4_replay_node_capability.py#L221-L277
[s29-latch-wait]: ../../apps/backend/tests/test_phase4_replay_latch_wait.py#L138-L194
[s29-prefix]: ../../apps/backend/tests/test_phase4_replay_latch_wait.py#L197-L220
[s29-resume]: ../../apps/backend/tests/test_phase4_replay_latch_wait.py#L223-L261
[s30-timeout]: ../../apps/backend/tests/test_phase4_replay_timeout_boundary.py#L121-L169
[s30-resume]: ../../apps/backend/tests/test_phase4_replay_timeout_boundary.py#L172-L216
[s31-cooldown]: ../../apps/backend/tests/test_phase4_replay_cooldown_boundary.py#L133-L181
[s31-correction]: ../../apps/backend/tests/test_phase4_replay_cooldown_boundary.py#L184-L214
[s31-resume]: ../../apps/backend/tests/test_phase4_replay_cooldown_boundary.py#L217-L255
[s32-switch]: ../../apps/backend/tests/test_phase4_replay_switch_priority.py#L155-L224
[s32-prefix]: ../../apps/backend/tests/test_phase4_replay_switch_priority.py#L227-L256
[s32-resume]: ../../apps/backend/tests/test_phase4_replay_switch_priority.py#L259-L292
[s33-branch-join]: ../../apps/backend/tests/test_phase4_replay_branch_join.py#L179-L227
[s33-prefix]: ../../apps/backend/tests/test_phase4_replay_branch_join.py#L230-L259
[s33-resume]: ../../apps/backend/tests/test_phase4_replay_branch_join.py#L262-L296
[s34-fork-join]: ../../apps/backend/tests/test_phase4_replay_fork_join_modes.py#L146-L216
[s34-prefix]: ../../apps/backend/tests/test_phase4_replay_fork_join_modes.py#L219-L239
[s34-resume]: ../../apps/backend/tests/test_phase4_replay_fork_join_modes.py#L242-L276
[core-fork-join]: ../../apps/backend/tests/test_workflow_fork_join_db.py#L261-L295
[s25]: ../../.ai-context/phases/phase-04/2026-12-21-25.md
[s26]: ../../.ai-context/phases/phase-04/2026-12-21-26.md
[s27]: ../../.ai-context/phases/phase-04/2026-12-21-27.md
