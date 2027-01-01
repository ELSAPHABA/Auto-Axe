# Phase 4 P4.7: 승인 기능 우선순위 검증 대조표

기준선: S34가 게시된 `8740b30fd2809e676147280c65daaaa6b41cc7b8`. 대상은 [Workflow 명세 §9 기능 우선순위][workflow-priority]의 14개 행(P0 5개, P1 5개, P2 4개)이다. 여기서 P0~P2는 기능 구현 우선순위이지 프로젝트 Phase 0~2가 아니다. [§10 수용 테스트][workflow-acceptance]와 [개발 계획 P4.7][phase-plan]을 함께 읽는다. S36은 P0-02에 한 거래일 기준의 합성 재생 근거를 보강했다.

[Graph v2 노드 대조표][node-capability]의 19종, 조건 재생 허용 12종·차단 7종은 별개 인벤토리다. 허용 12종에 각각 한 가지 이상의 합성 동작 증거가 있어도 이 우선순위 14개가 완료된 것은 아니다. 차단 종류나 미확인 입력을 묵시적으로 빼거나 다른 원본으로 대체하지 않는다. 이 세션은 문서·대조 검사만 추가하며, 기능 구현·재생 허용 범위·실행 모드를 변경하지 않는다.

- `PARTIAL`: 이 행의 일부에 해당하는 추적 가능한 제한된 증거가 있다. 행 전체 또는 P4.7을 통과했다는 뜻이 아니다.
- `OPEN`: 이 행의 대상 기능에 직접 해당하는 검증 근거를 확인하지 못했다. 관련 하위 보호 장치나 계획은 행 자체의 증거로 세지 않는다.
- 제한된 증거 유형을 구분한다. 순수 합성 데이터·평가·보고서 시험, 인증된 in-process HTTP와 격리 PostgreSQL, 인증 Chromium·로컬 HTTPS·격리 PostgreSQL은 서로 대체할 수 없다. 이전 검증의 테스트와 기록을 연결했으며 S35에서 이전 시험을 전부 재실행하거나 실제 운영을 검증한 것은 아니다.

## 승인 기능 우선순위 14개 대조

| 표 ID | 우선순위 | 승인 기능(§9 원문) | 상태 | 근거/확인된 범위 | 남은 검증 | 다음 증거 |
|---|---|---|---|---|---|---|
| P0-01 | P0 | 모의 실행 / Dry-run | PARTIAL | [Phase 3 합성 의도][dry-intent]는 승인된 조건과 Refresh 완료 뒤 내부 의도 한 건을 만들고 `external_order_allowed=false`를 확인했다. [Phase 4 조건 재생 보호][effect-guard]는 조건 평가 상태만 갱신하며, 의도·Refresh·중단·하위 실행 효과는 거부한다. | 조건 재생에서 격리 모의 주문·가상 체결·보고서로 이어지는 경로와 모드 분리 미검증. | 하나의 고정 전략을 합성 조건·의도·모의 체결까지 연결하고, 같은 입력을 반복해 결과·원장을 비교한다. 비인가 모드와 외부 요청은 실패 대조군으로 둔다. |
| P0-02 | P0 | 상태형 순차 평가, Timeout, Reset | PARTIAL | [S17 순차 및 재개][sequence], [S30 활성·Timeout 경계][timeout], [S36 합성 1거래일 리셋][s36-reset]에 제한된 증거가 있다. S36은 조기 종가에 래치를 지우고, 다음 개장의 장전 원본을 채택하지 않았다. 소진한 합성 의도 예산의 보존은 [별도 순수 달력 시험][calendar-reset]의 근거다. | 순차+Timeout+리셋 결합, 그 밖의 리셋 기간·거래소 달력·DST, 운영 Clock 및 영속 작업 재개 미검증. | 한 거래일 합성 근거에 이어, 순차의 중간 상태나 Timeout을 남긴 채 다음 주기로 넘어가는 별도 전체/분할 재생 대조를 추가한다. 5일·20일·사용자 설정 주기와 거래소 경계는 따로 검증한다. |
| P0-03 | P0 | 일회 실행 / Cooldown / 중복 주문 방지 | PARTIAL | [기본 1회 내부 의도][once], [동일 Refresh 완료의 1개 의도 저장][one-ledger], [S31 Cooldown 경계][cooldown]을 각각 확인했다. | 체결과 별개인 실행 요청의 충돌·ACK 불명에도 주문을 재전송하지 않는 운영/모의 통합 검증 없음. Cooldown 통과는 주문 보장 아님. | 모의 제출 접수 직전/직후 재실행을 강제해 동일 계산·식별자·의도만 남는지, 접수 불명 시 신규 제출이 차단되는지 분리 검증한다. |
| P0-04 | P0 | 전체 중단, 데이터 품질 게이트, 계좌 리스크 한도 | PARTIAL | [독립 Stop과 stale/UNKNOWN 차단][dry-intent], [합성 의도 건수·금액·원본 권한 제한][risk], [S295 거래정지 품질 대조][halted]가 각각 있다. 한 실행과 제한된 증거에 한한다. | 계좌 전체 보유·예약·손실 한도, 서로 다른 전략과 Stop/접수 경쟁, 실제 공급자 품질·계좌 판단 미검증. | 모의 계좌 원장에 미체결 예약을 두고, 같은 위험 잔량을 쓰는 두 요청과 Stop의 두 완료 순서를 검증한다. 하나라도 미확인이면 새 의도/모의 접수를 막는다. |
| P0-05 | P0 | 주문/체결 대사 및 감사 로그 | PARTIAL | [격리 DB의 내부 의도 원장][one-ledger]과 [평가·Stop 경합의 영속 감사 한 건][stop-audit]만 확인했다. 둘 다 거래 접수·체결 대사가 아니다. | 주문 시도·접수·부분체결·취소·불명 상태의 식별과 재시작 대사 미검증. P4의 이미 주어진 청산은 대사 증거가 아니다. | [Phase 5 모의 원장·대사 범위][phase5]를 별도로 승인받은 뒤 모의 체결 원본과 ACK 유실/중복을 주입하고 재조회 뒤 원장 정합성과 차단을 입증한다. |
| P1-01 | P1 | 역사 데이터 백테스트 및 이벤트 재생 | PARTIAL | [합성 공개·가용시각 재생][replay], [앞 구간 재평가·이어가기][sequence], [합성 비용 회계][cost], [공개 결과 및 유효 입력 재생성][repro]이 각각 있다. | 권한이 확인된 역사 데이터, OHLC 경로 모호성·가격/체결 모형, 재생 결과에서 합성 거래 생성, 영속 작업과 거래 생성부터 보고서까지의 전체 재현성은 미검증. | 승인된 고정 시점 자료와 OHLC 경계/결측 대조군을 갖춘 시뮬레이터를 준비하고 비용·거래 세션·부분체결 모형을 버전별로 비교한다. |
| P1-02 | P1 | 실시간 Workflow 경로 시각화 및 디버깅 | PARTIAL | [Phase 3 인증 브라우저의 보통 실행 delta/상세/이력][native-delta]과 [재연결·이력 증거 범위][p3-monitor]가 있다. 운영 스트림이나 P4.7 백테스트 UI는 아니다. | 백테스트 전용 결과·경로·근거 시각·실패/차단 이유를 작업별로 같은 정보로 표시하는 계약 미검증. | 가상 시간과 중복/누락 이벤트를 가진 모의 작업을 사용해 REST 상세와 UI의 현재/과거 평가, 표시된 입력 참조와 차단 이유를 대조한다. |
| P1-03 | P1 | 저장·복제·버전 관리·템플릿·JSON 가져오기/내보내기 | PARTIAL | [S128 인증 템플릿의 새 로컬 초안][template], [S209 순서·고정 참조를 보존한 JSON 왕복/저장][roundtrip], [S235 직접 복제 후 새 v1만 저장][clone]을 확인했다. | 백테스트가 정확한 저장 버전·매개변수·어댑터 스키마를 고정하고 삭제된 버전/권한 변경에서 대체 없이 실패하는 경로 미검증. | 버전 A 작업을 준비한 뒤 편집·복제로 B를 만들고, 작업의 고정 보기가 A에만 남거나 불가 시 명시 거부되는지 확인한다. |
| P1-04 | P1 | 분할 매수/매도, 익절·손절, 트레일링, OCO | PARTIAL | [S19 이미 주어진 합성 매수 한 건과 여러 매도의 비용 회계][split]만 확인했다. 분할 매도나 체결을 생성하는 모형이 아니다. | 분할 매수, 청산 선택 및 익절·손절·추적·OCO의 경쟁/채택, 미체결·취소·잔량 보존 미검증. | 실접수 없이 합성 잔량·가격·체결 순서를 고정하고 부분체결/경합에서 청산 양쪽이 동시에 수량을 초과하지 않는지 대조한다. |
| P1-05 | P1 | 거래시간·경제 이벤트 거래 금지 구간 | PARTIAL | [조기 폐장 시각의 평가 차단][early-close]과 [합성 발표 공개 주변 시점][pit]은 별개 검증이다. 경제 이벤트 전후의 주문 금지 자체는 아님. | 버전이 고정된 경제 일정의 변경/결측 및 금지 구간 내 의도 차단, 거래소/종목별 시간 정책의 통합 미검증. | 한 승인 합성 일정에 금지 시작·끝, 수정·결측 및 휴장 사례를 넣고, 금지 구간 논리와 주문 가능 표지가 모두 실패 안전한지 확인한다. |
| P2-01 | P2 | 다중 종목 Watchlist 및 변수/서브워크플로 | PARTIAL | [S281 동일 하위 Workflow의 직접·간접 고정 버전과 호출 상태 분리][child-pins]는 한 합성 시계열·일반 DRY_RUN 사례다. P4 조건 재생의 하위 호출은 여전히 차단된다. | 여러 종목 간 변수와 상태 격리, 버전·변수 불일치, Backtest Watchlist 및 하위 Workflow 허용 정책 미검증. | 별도 범위 승인 뒤 두 합성 종목과 두 고정 하위 버전을 사용해 상태가 새지 않고, 미지원 변수/하위 유형을 미리 거부하는지 확인한다. |
| P2-02 | P2 | 전략 충돌 방지 및 계좌 수준 조정 | OPEN | 해당 범위의 검증 근거 없음. | [Phase 5 계좌 조정 계획][phase5]의 우선순위·상충 의도·체결 기반 예약/해제가 미입증이다. Workflow Refresh 또는 inbox 작업 중복 방지는 계좌 주문 조정이 아니다. | 승인된 모의 원장 범위에서 같은 계좌·종목의 상충 의도, 동률·한도·Stop·미확인 체결을 순서별로 공급해 보류와 예약량을 확인한다. |
| P2-03 | P2 | 알림·승인 노드, 배포 승인 및 권한 관리 | PARTIAL | [캡처 중 권한 버전 변경 시 이전 권한 후보 차단][grant-rotate] 및 [다른 소유자의 실행 스트림 거부][owner-scope]를 확인했다. 데이터/소유자 권한 검증이지 승인 노드나 배포 승인이 아니다. | 알림 전달/재시도/권한, 승인 기록과 버전 고정, 권한 철회와 모의 실행 취소의 결합 검증 없음. | 실제 배포 없이 승인·철회·버전 변경·중복 알림을 합성으로 재현하고, 이전 승인으로 새 작업이 진행되지 않는지 확인한다. |
| P2-04 | P2 | 전략 성과 리포트 | PARTIAL | [S25 확정 합성 청산·낙폭·손익비와 미확정 주차 처리][report], [S26 정규 JSON][artifact], [S27 공개 입력 및 보고서 재현 검증][repro]가 있다. | 실제 보유·피드·체결 품질·비활성/노출 시간 및 작업/API/UI/자료 권한 계약 미검증. 공개 해시는 서명·원본 인증이 아님. | 같은 합성 작업의 정상/누락 결과에서 거래 로그·공백·성과 지표·입력 버전을 UI/API가 동일하게 보여주고, 미정과 0을 구분하는지 증명한다. |

[FR-532][fr-532] 중 S36은 고정 달력에서 한 거래일 리셋만 검증했다. [경계 시험][s36-reset]의 두 그래프는 각각 래치 1회 또는 2회 달성을 요구하고 16개 가상 시각을 재생한다. 2026-11-27 조기 종가(18:00 UTC) 직전까지 달성된 래치는 원시 FALSE에도 유지되며 별도 만료는 없다. 정확한 종가에 `reset_epoch`가 0에서 1로 바뀌고 메모리·워터마크가 비워진다. 주말과 장전에는 추가로 리셋되지 않는다. 월요일 정규장 개장(14:30 UTC)에는 1µs 전 원본의 제공 참조가 프레임에 남지만 해당 주기 입력으로 채택되지 않아 래치 적중은 0이고 워터마크도 없다. 개장 1초 뒤 공개되고 2초 뒤 가용해진 장중 참이 첫 적중 1을 만들며, 같은 관측의 반복은 추가 적중이 아니다. 한 번 달성 그래프만 TRUE이고, 두 번 달성 그래프는 아직 FALSE다. [대조 시험][s36-prefix]은 지연 행의 삭제나 값 변경이 가용 전 결과·체크포인트에 영향을 주지 않고, 가용 후 낮은 대조 값이 채택되어도 적중은 0임을 확인했다. 체크포인트의 가용 증거 목록에는 이미 알려진 종가·장전 원본도 남지만, 이는 평가 입력 채택이나 워터마크 등록을 뜻하지 않는다. [재개 시험][s36-resume]은 그래프당 15개 분할(총 30개)에서 연속 재생과 동일한 상태를 확인했다. 운영 시계나 다른 리셋 기간 검증은 아니다.

## P4.7 종료 전에 필요한 근거

1. 실제로 실행 가능한 백테스트 시뮬레이터는 아직 이 대조표에서 검증되지 않았다. 검증을 시작할 때는 승인된 자료·시점/가용성·데이터셋/모델/코드 버전, 세션·비용·슬리피지·부분체결 모형을 고정한다. 합성 조건 결과에서 거래 생성과 장부·보고서까지 같은 규칙으로 이어져야 한다. 자료가 없거나 지원되지 않는 경우는 명시적으로 차단하고, 운영 자료인 것처럼 합성 대체하지 않는다.
2. 영속 작업의 제출·진행률·취소·재시작, Worker 자원·모드 격리, 실패·취소 시 부분 결과의 가시성과 중복 방지를 각각 검증해야 한다. 순수 체크포인트나 Workflow의 다른 작업이 있다고 해서 BACKTEST 작업 수명주기가 검증된 것은 아니다.
3. BACKTEST REST/API 및 UI는 같은 권한, 입력 버전, 미지원 사유, 거래 원장·데이터 공백·재현 식별자를 일관되게 표시하고 보존해야 한다. 격리 UI에서 정상·결측·비인가·취소/재개를 검증한다. [기능과 FR][requirements]를 행별로 다시 연결하고 당시 고정한 SHA·입력·환경·대조군을 함께 기록한다.

P4.7의 종료를 선언하지 않는다. [Phase 3 승인 합성 범위][phase3-close]를 운영으로 확대하지 않으며, Phase 2 R15 OPEN·Direct 기본·Pool NO-GO와 Windows-native Proactor 종료 오류의 운용 직전 이관은 그대로다. 실제 공급자·운영 계좌·브로커·AWS 배포는 수행하지 않으며 LIVE는 OFF다.

## 2027-01-01 · S73 시작 시점의 Phase 4 점검

기준은 S72 커밋 `f1f81a129645c7bfb1f745ad7f60d184ddc16a35`이다. 위 14행은 S35~36 당시의 검증 기록으로 보존한다. 아래는 이후 추가된 근거와 여전히 남은 수용 조건이다. 13행은 `PARTIAL`이고 계좌별 주문 조정(P2-02)은 `OPEN`이다. 이는 완료율이 아니다. 19개 그래프 노드 유형의 재생 허용 범위(12개 허용, 7개 차단)도 바꾸지 않는다.

- **P4.1 트리거:** [S37 봉 안의 가격 경로](../../.ai-context/phases/phase-04/2026-12-21-37.md)와 [S41 인접 봉 최초 접촉](../../.ai-context/phases/phase-04/2026-12-22-41.md)은 합성 자료로 선후가 확정되는 경우와 불명인 경우를 구분했다. 이는 모든 기술·거시 트리거의 검증이 아니다. 뉴스의 지정 원본·사용 권한·당시 가용 시각·분류 신뢰도도 검증되지 않았다.
- **P4.2 실행 제어:** [S36 한 거래일 리셋](../../.ai-context/phases/phase-04/2026-12-21-36.md), [S42 경제 일정 제한](../../.ai-context/phases/phase-04/2026-12-22-42.md), [S43 거래시간과의 결합](../../.ai-context/phases/phase-04/2026-12-22-43.md)을 합성 시계에서 검증했다. 장기 리셋·Timeout의 결합과 분할 주문·손절·OCO의 경합 및 잔량 보존은 별도다. 검토된 고정 달력은 실시간 거래소 상태를 보증하지 않는다.
- **P4.3 시점 보존 자료:** [S51 주간 특성·라벨 분리](../../.ai-context/phases/phase-04/2026-12-22-51.md), [S52 로컬 스냅샷 저장](../../.ai-context/phases/phase-04/2026-12-22-52.md), [S53 3·5·10년 범위 점검](../../.ai-context/phases/phase-04/2026-12-22-53.md)으로 저장된 합성 자료와 결측을 구분한다. 검증된 형식은 로컬 JSONL이며, 실제 역사 자료나 Parquet/PyArrow/DuckDB 구현이 확보된 것은 아니다.
- **P4.4 통계·모델:** [S44 상관](../../.ai-context/phases/phase-04/2026-12-22-44.md)부터 [S48 상호정보량](../../.ai-context/phases/phase-04/2026-12-22-48.md)까지는 관측 표본의 기술 통계다. [S50 로지스틱 목적함수](../../.ai-context/phases/phase-04/2026-12-22-50.md)는 주어진 계수의 평가일 뿐 학습이 아니다. [S58 고정 k=3 비교 모델](../../.ai-context/phases/phase-04/2026-12-22-58.md)은 합성 표본에서 검증했다. 고정 배포 환경에서 재현 가능한 로지스틱 학습, 후보 모델 비교 및 실자료 예측력은 남았다.
- **P4.5 시간순 검증·재생:** [S61 여러 구간의 같은 표본 점수](../../.ai-context/phases/phase-04/2026-12-22-61.md)는 두 모델이 모두 예측하고 결과를 알게 된 주만 합산했다. 이는 체결 원장이 아니다. [S73 세션 기록](../../.ai-context/phases/phase-04/2027-01-01-73.md)은 고정된 합성 조건 하나에서 서로 다른 세 시점(판단·가상 매수·가상 매도), 명시적 비용과 가격 누락, 전체/분할 재생의 결과를 다룬다. 이 범위를 일반 시뮬레이터·부분체결·전략 수익성으로 확대하지 않는다.
- **P4.6 금요일 연구 화면:** [S65 승인 보고서 조회](../../.ai-context/phases/phase-04/2026-12-22-65.md)는 격리 PostgreSQL 17과 HTTPS 브라우저로 확인했고, [S66 금요일 확정·월요일 대조](../../.ai-context/phases/phase-04/2026-12-22-66.md)는 세 목표를 독립적으로 판정했다. 둘 다 합성 연구 범위이며 실제 주간 학습·금요일 실행 전 추론·승인·신뢰도 판정이 연결된 운영 경로는 아니다.
- **P4.7 작업·보고서:** [S67 전용 재생 작업](../../.ai-context/phases/phase-04/2027-01-01-67.md)과 [S68 실행기](../../.ai-context/phases/phase-04/2027-01-01-68.md)는 중단 후 재개·취소·경합을 격리 DB에서 검증했다. [S69 완료 집계](../../.ai-context/phases/phase-04/2027-01-01-69.md) → [S71 명시 승인](../../.ai-context/phases/phase-04/2027-01-01-71.md) → [S72 소유자 읽기 전용 API·화면](../../.ai-context/phases/phase-04/2027-01-01-72.md)은 조건별 건수와 공백을 표시한다. S72의 실제 PostgreSQL 17·HTTPS 경로와 React 검사는 통과했으나 Windows Chromium 실제 화면은 운용 전 최종 검증 대상으로 남았다. 가상 체결 원장의 영속 작업·보고서·권한별 화면 통합, 모든 P0~P2 수용 조건을 충족했다는 뜻은 아니다.

실제 공급자·계좌·주문, Phase 5 및 LIVE는 이 점검에 포함되지 않는다. 다음 작업은 번호만 올리지 말고 남은 항목과 검증 방법을 연결한다. 각 세션의 자료·기준 시각·명령·실패 및 재시험은 링크한 원본 기록을 따른다.

## 2027-01-01 · Session 88 현재 근거 갱신

S87 기준 [현재 Phase 4 일곱 영역과 14개 우선순위의 상세 대조](PHASE_04_CURRENT_EVIDENCE.md)를 따로 기록했다. 위 S35–36 표 및 S73 당시 점검은 기존 증거로 보존한다. S74–87 보강 후에도 13 PARTIAL/P2-02 OPEN 및 Graph 19종(12 허용/7 차단)은 변경되지 않았다. P4.7 영속 condition-only 작업과 S75/76 가상 원장의 통합 미완료; 다음 S89–91의 구체적 수용 증거는 현재 대조 문서에서 확인한다.

[workflow-priority]: ../function/trading-workflow.md#L383-L402
[workflow-acceptance]: ../function/trading-workflow.md#L404-L425
[phase-plan]: PHASE_PLAN.md#L128-L144
[phase5]: PHASE_PLAN.md#L146-L160
[requirements]: ../function/specification.md#L129-L166
[node-capability]: PHASE_04_REPLAY_CAPABILITY.md
[phase3-close]: ../../.ai-context/phases/phase-03/2026-12-20-298.md#L3-L18
[dry-intent]: ../../apps/backend/tests/test_workflow_core.py#L305-L327
[effect-guard]: ../../apps/backend/src/autoaxe/domain/workflow_replay.py#L153-L191
[sequence]: ../../apps/backend/tests/test_phase4_workflow_replay_checkpoint.py#L104-L153
[timeout]: ../../apps/backend/tests/test_phase4_replay_timeout_boundary.py#L121-L169
[calendar-reset]: ../../apps/backend/tests/test_workflow_calendar.py#L51-L81
[fr-532]: ../function/specification.md#L164
[s36-reset]: ../../apps/backend/tests/test_phase4_replay_business_day_reset.py#L136-L198
[s36-prefix]: ../../apps/backend/tests/test_phase4_replay_business_day_reset.py#L201-L230
[s36-resume]: ../../apps/backend/tests/test_phase4_replay_business_day_reset.py#L243-L271
[once]: ../../apps/backend/tests/test_workflow_calendar.py#L114-L123
[one-ledger]: ../../apps/backend/tests/test_workflow_db.py#L224-L251
[cooldown]: ../../apps/backend/tests/test_phase4_replay_cooldown_boundary.py#L133-L181
[risk]: ../../apps/backend/tests/test_workflow_committed_actions.py#L309-L368
[halted]: ../../.ai-context/phases/phase-03/2026-12-20-295.md#L8-L14
[stop-audit]: ../../apps/backend/tests/test_workflow_stop_evaluate_race_db.py#L279-L331
[replay]: ../../apps/backend/tests/test_phase4_workflow_replay.py#L51-L126
[cost]: ../../apps/backend/tests/test_phase4_round_trip_cost.py#L47-L76
[repro]: ../../apps/backend/tests/test_phase4_synthetic_realized_repro.py#L80-L208
[native-delta]: ../../apps/backend/tests/test_workflow_native_delta_browser.py#L224-L268
[p3-monitor]: PHASE_03_EXIT_CHECKLIST.md#L15-L19
[template]: ../../.ai-context/phases/phase-03/2026-12-17-128.md#L36-L39
[roundtrip]: ../../.ai-context/phases/phase-03/2026-12-18-209.md#L9-L25
[clone]: ../../.ai-context/phases/phase-03/2026-12-19-235.md#L20-L28
[split]: ../../.ai-context/phases/phase-04/2026-12-21-19.md#L8-L16
[early-close]: ../../apps/backend/tests/test_phase4_workflow_replay.py#L167-L178
[pit]: ../../apps/backend/tests/test_phase4_pit_fixture.py#L74-L126
[child-pins]: ../../.ai-context/phases/phase-03/2026-12-19-281.md#L9-L30
[grant-rotate]: ../../apps/backend/tests/test_workflow_capture_authority_db.py#L205-L272
[owner-scope]: ../../apps/backend/tests/test_workflow_db.py#L212-L225
[report]: ../../apps/backend/tests/test_phase4_synthetic_realized_report.py#L74-L188
[artifact]: ../../.ai-context/phases/phase-04/2026-12-21-26.md#L7-L16
