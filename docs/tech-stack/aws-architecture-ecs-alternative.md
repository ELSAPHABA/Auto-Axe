# 이전 AWS 설계안: ECS/Fargate 비교 기록

> 현재 배포안이 아닙니다. 2026-12-20 사용자가 EC2 한 대 + Docker Compose와 보고서용 Lambda를 기본으로 선택했습니다. [현재 설계서](aws-architecture.md)를 먼저 읽으세요. 아래는 당시 Fargate와 EC2, tmpfs/EFS 및 브라우저 위협에 대한 판단을 보존한 것이며 배포 지시가 아닙니다.

상태: 검토용 설계안. 기준: Auto-Axe main d8490248e81931aaec795437115814b6718a7cba, 2026-12-20 KST. 이 문서는 AWS 리소스 생성, 운영·외부 수집 승인, Phase 4 착수 또는 LIVE 승인이 아니다. 현재 기준선인 Linux/홈서버/VM + Docker Compose를 대체하지 않는다. AWS 리전·계정·도메인·예산은 승인 전 미확정이다. 2026-12-20 사용자 결정: 웹/API는 Fargate 후보를 유지하고, Chromium은 전용 EC2의 Docker Compose로 분리하는 설계를 채택한다. 설계 결정이며 생성·기동 승인이 아니다.

근거: [일반 아키텍처](architecture.md), [인프라 운영 설계](infrastructure.md), [공통 기술 계약](contracts.md), [보안](security.md), [Phase 계획](../development/PHASE_PLAN.md), [Phase 3 종료 기준](../development/PHASE_03_EXIT_CHECKLIST.md), [현재 운영 Compose 정의](../../infra/compose/phase2-operational.yaml). 기존 API/BFF 모듈러 모놀리스, PostgreSQL 원장과 논리 DB/역할, 애플리케이션의 사용자 승인, 스크래퍼/주문 실행기의 격리는 그대로 적용한다.

## 1. 선택안

- 초기 AWS 후보: 1개 리전, 2개 AZ에 사설 VPC. 컨테이너는 ECR에 이미지 digest로 고정하고, 요구사항을 충족하는 역할만 ECS/Fargate에 배치한다. 인터넷에 공개되는 웹/API/DB는 없다. 소유자는 승인된 VPN/사설망에서만 접속하고, 앱의 OIDC·소유자 확인·CSRF도 그대로 적용한다.
- Chromium은 전용 private Linux EC2에서 Docker Engine/Compose로만 실행하는 계획이다. ECS EC2 태스크나 Fargate로 옮기지 않는다. 인스턴스와 스크래퍼 모두 기본 미프로비저닝·미기동이다.
- 상태가 있는 저장소는 private RDS for PostgreSQL 17을 기본 후보로 한다. 검증 환경은 Single-AZ로 시작할 수 있으나 HA로 표시하지 않는다. 운영 후보 Multi-AZ의 비용·장애 전환·복구 증거는 별도 결정한다. ECS 태스크 로컬 스토리지는 원장·백업이 아니다.
- Terraform은 환경별 네트워크·데이터·신뢰 기반을, CDK v2/CloudFormation은 그 위의 런타임을 관리한다. 동일한 AWS 객체를 두 도구에서 소유하지 않는다.
- Phase 3 AWS 검증은 fixture/BACKTEST 및 승인 범위의 합성 DRY_RUN만 허용한다. 외부 MCP와 브로커 읽기, 모의 브로커 및 LIVE 주문 경로는 기본 없음. Phase 2 Direct 기본, Pool NO-GO 및 Phase 3 지정 원본 정책을 유지한다. 장애 시 호환 원본 선택은 별도 계획이며, 이 설계로 구현·활성화되지 않는다.

## 2. 네트워크와 배포 구성

```mermaid
flowchart LR
    Owner["소유자 브라우저"] --> VPN["승인된 VPN / 사설 DNS"]
    VPN --> ALB["Internal ALB / HTTPS"]
    subgraph VPC["VPC / 2개 AZ"]
        ALB --> Edge["ECS Fargate 후보 / Caddy + Web"]
        Edge --> API["ECS Fargate 후보 / API + BFF"]
        Edge --> IdP["ECS Fargate 후보 / Keycloak 인증 경로"]
        API --> DB["Private RDS PostgreSQL 17"]
        IdP --> DB
        Worker["ECS Fargate 후보 / 역할별 Workflow·Worker·Relay"] --> DB
        Migration["ECS 단발 / 승인된 migration"] --> DB
        AWS["Private endpoints / ECR·S3·Logs·Secrets"]
        Edge -. 기동 .-> AWS
        Worker -. 기동 .-> AWS
        subgraph Optional["별도 승인 전 미생성·미기동"]
            Browser["전용 private EC2 / Compose Chromium worker만"]
            Broker["Private typed scrape broker"]
            Gate["승인된 목적지만 허용하는 egress"]
            Browser -. "mTLS 작업 pull / 결과" .-> Broker
            Browser -. "승인된 소스 요청" .-> Gate
        end
    end
```

| 층 | 배치와 허용 경로 |
|---|---|
| 접속 | Route 53 private DNS와 VPN 경로를 선행 설계. Internal ALB는 HTTPS만 수신, 승인된 VPN 대역/경로만 허용. 소유권 검증 가능한 도메인의 ACM 인증서 또는 승인된 사설 인증서·단말 신뢰를 선택한다. DNS/도메인과 VPN 인증/MFA는 별도 승인. VPN은 앱 인증을 대체하지 않는다. |
| 앱 | ALB 타깃은 awsvpc의 IP 유형. Caddy가 Web 정적 파일과 허용된 API 및 Keycloak 로그인 경로만 전달한다. BFF/Keycloak origin과 관리 경로(예: /admin, /internal, metrics, broker)는 ALB 경로에서 제외한다. X-Forwarded-User나 X-Client-Certificate를 인증 증거로 인정하지 않는다. 연결 전달 헤더는 신뢰한 프록시에서만 인정하고 OIDC issuer, 콜백, 쿠키의 호스트/HTTPS를 일치시킨다. ALB→타깃 TLS가 타깃 신원 또는 mTLS를 보장한다고 가정하지 않으며, 정해진 인증 경계는 서비스가 직접 검증한다. |
| 태스크 | public IP 금지. 기능별 ENI/SG와 execution role/task role; 같은 태스크의 컨테이너는 네트워크·역할 경계를 공유하므로 신뢰 수준이 다른 구성 요소를 사이드카로 함께 두지 않는다. 앱·DB·수집 격리 서브넷과 SG를 분리하고, DB 5432는 지정 역할 SG에만 허용한다. 운영 관리 경로는 별도 사설 승인 경로만 열며 ECS Exec 기본 OFF. |
| 프라이빗 AWS 경로 | 인터넷 없이 ECR pull 시 ecr.api/ecr.dkr 인터페이스 엔드포인트와 레이어용 S3 gateway endpoint, 사용하는 경우 CloudWatch Logs 및 Secrets Manager 인터페이스 엔드포인트. Private DNS, 엔드포인트 정책·SG, S3 route table 연결, 두 AZ 기동을 검증한다. 프록시/비밀 조회 등 실제 의존성 기준으로 추가 엔드포인트를 정한다. |
| 외부 수집 | 기본 구성은 외부 송신 없음. 개별 수집 승인 이후에만 별도 격리·통제 egress 설계와 네트워크/원본/권한 테스트를 추가한다. NAT/SG나 프록시 설정만으로 도메인·리다이렉트·목적지 정책이 적용됐다고 보지 않는다. broker의 사설 mTLS/typed result, 작업자에게 Market DB·계좌 자격 증명 미제공, source/grant/TTL 검사를 보존한다. |

공식 참고: [ECS와 ALB](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/alb.html), [ECR private endpoints](https://docs.aws.amazon.com/AmazonECR/latest/userguide/vpc-endpoints.html), [ECS IAM 역할](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-iam-role-overview.html), [ECS Exec 제약](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-exec.html).

## 3. 컨테이너 배치와 비호환 시 처리

| 역할 | AWS 후보 | 반드시 유지할 동작 |
|---|---|---|
| Web/Caddy, API/BFF | 별도 ECS Service / Fargate | Caddy와 Web은 동일 신뢰 역할일 때만 공유 가능. BFF는 App DB 세션과 owner grant 적용. 최소 인스턴스로 fixture 측정 후 앱 복제 및 AZ 분산. |
| Keycloak | 별도 private ECS Service 후보 | 별도 DB/role, 고정 issuer, HTTPS/OIDC, 관리 인터페이스 비공개. 단일 태스크 HA 주장은 하지 않으며 복제·세션 동작 별도 검증. |
| Scheduler, Workflow, Relay, Worker | 같은 backend 이미지의 역할별 실행 명령/태스크 | 역할별 최소 DB 권한만 부여. 역할마다 기존 durable job, lease/fencing, 재시도/중복 제거 유지. desiredCount=1은 배포·복구 시 단일 실행 보장이 아니다. 수평 확장은 기존 순서/동시성 검증 이후. |
| Migration/관리 검증 | 사설 서브넷의 one-shot task | 장기 서비스와 권한 분리. 환경·digest 확인, DB lock/단일 writer, 앱 배포 전 완료 여부 확인. 일반 태스크에 migration 자격을 배포하지 않는다. |
| 수집·스크래퍼 | 합성 입구만 후보. Chromium은 전용 private EC2의 **Docker Compose 직접 실행**으로 분리 | worker만 배치하며 기존 비루트·읽기 전용 root·제한된 tmpfs·capability drop·no-new-privileges·정확한 custom seccomp와 PID/메모리 제한을 보존한다. 사설 typed broker와 허가된 egress 외 연결 금지. 별도 승인·격리 검증 전에는 인스턴스와 worker 모두 미생성·미기동. |
| MCP·NHPLUG·Executor | 기본 미배포 | 필요할 때 별도 SG/role/승인. 합성 내부 주문 의도는 실제 거래가 아니다. LIVE 태스크 정의·IAM·브로커 비밀·주문 네트워크를 이번 범위에 두지 않는다. |

[Fargate 태스크 파라미터 차이](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-tasks-services.html)는 Chromium에만 해당하지 않는다. 기존 Compose의 공통 backend에도 tmpfs, no-new-privileges, pids 제한 등 운영 통제가 있다. 역할별 호환 표와 테스트에서 필수 통제의 동등성(비루트, 읽기 전용 root, 임시 쓰기 영역/보존, 권한 상승 차단, PID/자원, 비밀 및 egress)을 입증하지 못하면 해당 역할은 Fargate에 배치하지 않는다. 암호화된 ephemeral volume을 메모리 tmpfs와 동등하다고 가정하지 않는다. 운영 통제 완화 대신 승인된 기존 Compose 또는 별도 격리 호스트를 유지한다.

### 3.1 Chromium 전용 EC2 경계

- Linux EC2에 고정된 이미지 digest와 보안 프로필을 사용해 worker 전용 Compose 정의를 구동한다. [기존 scrape-broker Compose](../../infra/compose/scrape-broker.yaml) 전체를 그대로 실행하는 뜻이 아니다. DB 권한을 가진 broker나 일반 앱·주문 서비스를 호스트에 함께 두지 않는다. [ECS on EC2](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_definition_parameters_ec2.html)는 tmpfs와 no-new-privileges를 지원하지만, 공식 task 옵션에 custom seccomp 지정은 없다. 그래서 EC2를 ECS 클러스터에 등록하지 않고 기존 Docker 보안 규칙을 직접 재현한다. [기존 격리 명세](../../infra/compose/security/README.md)를 보존한다.
- public IP·외부 ingress·공개 SSH·worker 포트 게시·Docker socket/host network 모두 없음. worker가 private broker에 mTLS로 연결해 허용된 작업을 가져오고 검증 가능한 결과를 보낸다. broker는 edge ALB에 노출하지 않는다. worker에 DB/계좌 자격·EC2 인스턴스 역할 접근을 주지 않는다. 호스트 관리 및 ECR·패치 경로는 컨테이너 경로와 분리하고, IPv4/IPv6 metadata·관리망·다른 태스크·직접 인터넷에 도달하지 못함을 실증한다. [EC2 메타데이터 옵션](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-instance-metadata-options.html)만으로 컨테이너 차단을 입증했다고 보지 않는다.
- 합성 fixture에서 보호 설정·mTLS·목적지 거부를 확인하고, worker 재기동·EC2 재부팅/교체 뒤에도 동일한지 재검증한다. 실패한 worker의 lease/fence 및 늦은 결과 거부, 검증된 이전 digest로의 롤백을 확인한다. 평상시에는 실제 자료 수집을 켜지 않으며, 기존 별도 one-shot 브라우저 작업은 이번 배치에 포함하지 않는다. 단일 전용 호스트는 HA가 아니다.

### 3.2 설계 결정 기록: 외부 페이지를 여는 브라우저를 왜 분리했는가

#### 문제와 보호 대상

스크래퍼의 목적은 데이터를 읽는 것이지만, Chromium으로 페이지를 여는 경우 브라우저는 공급자가 보낸 HTML·JavaScript·이미지·폰트 등을 해석한다. 사람이 버튼을 누르지 않아도 비신뢰 입력이 브라우저로 들어온다. 브라우저에 취약점이 있다면 페이지를 처리하는 프로세스가 장악될 수 있다. 그렇다고 그 시점에 서버 전체나 DB까지 장악된 것은 아니다. [Chromium의 사이트 격리 설계](https://www.chromium.org/Home/chromium-security/site-isolation/)도 페이지 처리 프로세스가 침해될 가능성을 가정하고, 샌드박스와 별도 프로세스 등 여러 층으로 피해를 줄인다.

브라우저에 문제가 생기더라도 Auto-Axe의 내부 API·DB·계좌 자격 증명, 저장 결과와 실행 판단까지 피해가 퍼지지 않는 것이 목표다. 이는 Auto-Axe에서 실제 침해가 관측됐다는 뜻이 아니라, 설계에서 가정한 위협이다. 또한 격리는 수집 결과가 참이라는 보증이 아니므로, 오래된 결과나 권한 없는 결과를 수집 서버가 별도로 거부해야 한다.

#### 위험별로 둔 보호 장치

| 고려한 위험 | 설계에서 둔 장치 | 남은 검증 |
|---|---|---|
| 페이지 처리 프로세스 침해 후 파일·OS 기능 접근 | Chromium 자체 샌드박스를 끄지 않는다. 컨테이너는 비루트, 읽기 전용 root, 필요한 범위의 메모리 임시 공간(tmpfs), custom seccomp(사용 가능한 시스템 호출 제한), 권한 상승 금지로 구성한다. | 기동 성공만으로 보안 설정이 적용됐다고 보지 않는다. 실제 런타임에서 동일하게 적용되는지 합성 fixture로 확인한다. |
| 워커 침해가 API·DB·브로커 계좌로 확산 | 웹/API와 다른 전용 private EC2에 브라우저 워커만 배치한다. DB·계좌 자격 증명이나 호스트 관리 권한은 주지 않는다. 워커는 제한된 작업용 클라이언트 인증으로 사설 브로커와 mTLS 통신하고, 네트워크는 허용 경로만 사용한다. | 브로커 통신의 정상/거부 대조군, DB·관리망·인스턴스 메타데이터·직접 외부 통신 거부를 확인한다. 호스트를 교체한 뒤에도 같은 결과여야 한다. |
| 오래되거나 승인되지 않은 결과가 원장 또는 실행에 영향 | 워커는 원장에 쓰지 않는다. 브로커가 형식·작업 식별자·현재 승인 범위·lease를 확인하고, 기존 권한과 원본·신선도 검증을 통과한 결과만 저장 경로로 보낸다. | 만료되거나 이미 교체된 작업의 늦은 응답은 반영되지 않아야 한다. 동일 결과의 재전달로 중복 원장 변경이나 주문이 생기면 안 된다. |
| 불필요한 원본·브라우저 파일 보존 | 브라우저 프로필·캐시·임시 파일은 워커 안에서 작업 종료 후 버리는 대상으로 둔다. 합의된 범위에서 검증된 결과만 PostgreSQL에 저장한다. | 워커에 지속 볼륨이 기본 연결되지 않는지, 재시작 뒤 저장될 필요 없는 파일이 남지 않는지, 로그에 비밀이나 원문이 남지 않는지 확인한다. |

#### 비교한 대안과 선택 이유

| 대안 | 얻는 것 | 판단 |
|---|---|---|
| 가능하면 HTTP/API로 구조화된 데이터만 수집 | 브라우저를 띄우지 않아 실행 경로·자원·운영 부담이 작다. | 공식·허용 API가 요구 데이터를 주는 경우 우선. 다만 데이터 유효성·권한·네트워크 제한은 계속 필요하다. |
| 모든 구성 요소를 ECS/Fargate에 배치 | 호스트 운영 부담이 줄고 배포 방식이 일관된다. | Fargate의 문제는 로그인 세션이나 브라우저 실행 자체가 아니다. 기존 Compose가 요구하는 Docker 보안 옵션과 tmpfs가 그대로 지원되지 않아, 현재 Chromium 격리를 그대로 이식할 수 없다. [Fargate 태스크 차이](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-tasks-services.html) |
| ECS on EC2로 모두 또는 Chromium만 이동 | tmpfs 및 no-new-privileges 등 일부 설정을 쓸 수 있고 ECS를 유지한다. | AWS 문서의 ECS 태스크 보안 옵션에 임의의 커스텀 seccomp 프로필 지정이 없다. EC2 호스트를 제어할 수 있다는 사실만으로, ECS 태스크가 Compose의 모든 설정을 동일하게 적용하는 것은 아니다. [EC2 태스크 파라미터](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_definition_parameters_ec2.html) |
| 웹/API는 Fargate 후보, 브라우저는 전용 EC2 + Compose | 호스트 제어가 필요한 브라우저만 분리하면서 기존 격리 설정을 재현할 후보를 확보한다. | 채택한 설계. 단, EC2 운영·패치·비용과 단일 호스트 장애를 별도로 감수한다. 기존 설정의 재현을 검증하지 못하면 브라우저를 켜지 않으며, 보안 옵션을 빼고 Fargate로 되돌리는 대체 경로도 두지 않는다. |
| EFS로 스크래핑 데이터 분리 | 승인된 소비자가 파일을 공동 이용해야 한다면 액세스 포인트·IAM·네트워크로 파일 접근 범위를 구분할 수 있다. | EFS는 영속 파일 저장소다. 브라우저의 권한이나 통신을 제한하지 않고, 임시 메모리 파일시스템도 대체하지 않는다. 브라우저에 쓰기 가능한 영속 볼륨을 주면 불필요한 파일이 남을 수 있어 기본 배치에 넣지 않는다. 승인된 파일 공유 요구가 생기면 검증된 결과의 소비자에 한해 별도 검토한다. [AWS EFS 접근 제어](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/efs-best-practices.html) |

#### 확인된 범위와 출시 조건

저장소의 로컬/CI Chromium 샌드박스 회귀 테스트와 AWS 문서상 기능 제약을 설계 근거로 사용했다. [CI #426](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/50510969829)의 격리 Chromium 통과는 기존 테스트 환경의 증거다. 전용 EC2에서 Compose를 실제 배포하거나 네트워크 차단·실수집을 검증한 결과가 아니다. AWS에서 사용하려면 ① 동일한 Chromium 보안 프로필 적용, ② 허용 경로 정상 및 금지 경로 거부, ③ 브로커 인증과 만료 결과 거부, ④ 재부팅·교체·롤백에서 조건 유지, ⑤ 별도 운영 및 원본 수집 승인 순으로 확인한다. 하나라도 미충족이면 미기동이다.

#### 면접에서 45초 안에 설명하기

> 스크래퍼는 읽기 기능이지만 브라우저를 쓰면 외부 페이지의 코드와 여러 파일 형식을 처리합니다. 그래서 브라우저가 침해되더라도 DB나 내부 서비스에 피해가 번지지 않게 설계했습니다. 처음에는 Fargate로 통일하는 안을 봤지만, 기존 Chromium의 커스텀 seccomp와 메모리 임시 공간을 그대로 적용할 수 없었습니다. EFS는 파일 저장소라 이 문제를 해결하지 못하고, ECS on EC2도 같은 태스크 보안 설정을 모두 제공하진 않습니다. 그래서 웹과 API는 Fargate 후보로 두고, 브라우저만 전용 EC2에서 기존 Docker Compose 보안 설정을 재현하도록 분리했습니다. 저장소의 샌드박스 회귀는 확인했고, AWS에서 같은 격리가 성립하는지는 배포 전에 검증할 항목으로 남겨뒀습니다.

추가 질문이 나오면, “왜 전체를 EC2로 옮기지 않았나요?”에는 “호스트 제어가 필요한 구성 요소만 EC2의 패치·운영 비용을 감수하도록 분리했습니다”, “어떻게 검증하나요?”에는 “브라우저가 켜지는지만 보지 않고 정상 브로커 연결과 금지 경로 차단을 재부팅 전후에 함께 확인합니다”라고 답할 수 있다. 검증 전에는 ‘AWS에서 운영했다’거나 ‘침해를 재현했다’고 설명하지 않는다.

### 3.3 쉽게 읽는 실행 방식 비교: Fargate, ECS on EC2, EC2 + Compose

#### 왜 같은 컨테이너인데 선택할 수 있는 설정이 다른가요?

컨테이너 **이미지**는 앱과 실행에 필요한 파일을 담은 꾸러미다. 반면 **실행 설정**은 그 꾸러미를 여는 쪽이 정한다. 예를 들어 이미지에 Chromium이 들어 있어도, 실행할 때 '/tmp는 어떤 저장 공간으로 연결할지', '브라우저가 어떤 시스템 기능을 쓸 수 있게 할지'는 이미지를 실행하는 쪽에서 정한다. 같은 이미지를 사용해도 실행할 때 적용되는 보호 규칙은 다를 수 있다.

ECS는 컨테이너를 어디에 몇 개 띄울지 정하고, 문제가 생긴 태스크를 교체하는 관리자다. Fargate는 그 컨테이너가 실행될 서버를 AWS가 제공하고 관리하는 방식이다. EC2는 우리가 운영체제와 Docker의 설정까지 관리하는 가상 서버다. EC2를 ECS에 등록할 수도 있지만, 그 경우 컨테이너를 띄우는 쪽은 여전히 ECS다.

| 실행 방식 | 서버는 누가 관리하나? | 컨테이너는 누가, 어떻게 띄우나? | Auto-Axe에서의 의미 |
|---|---|---|---|
| ECS + Fargate | AWS가 서버·호스트 운영체제를 관리 | ECS에 태스크 정의를 제출. Fargate에서 지원하는 옵션을 사용 | 웹·API의 후보. 임시 디스크는 있지만 Compose의 커스텀 seccomp와 tmpfs를 그대로 지정할 수 없다. |
| ECS on EC2 | 우리가 EC2의 OS·패치·용량을 관리 | ECS가 우리가 제공한 EC2에 태스크를 배치. 태스크 설정은 ECS가 지원하는 범위 안에서 지정 | tmpfs와 no-new-privileges를 지정할 수 있다. 다만 AWS 문서의 태스크 옵션에는 임의의 커스텀 seccomp 지정이 없다. EC2인 것만으로 기존 Compose와 같아지지 않는다. |
| 전용 EC2 + Docker Compose | 우리가 EC2의 OS·패치·용량을 관리 | ECS를 거치지 않고, 그 서버의 Docker에 Compose 실행 설정을 직접 전달 | 기존 Chromium 규칙을 직접 지정할 수 있는 후보. 지정하는 것과 실제 동일하게 작동하는 것은 다르므로 별도 검증이 필요하다. 대신 호스트 패치, 재시작·복구, 모니터링도 직접 맡는다. |

비유하면 Fargate는 건물 관리까지 포함된 공간을 빌리고, 정해진 시설 옵션을 고르는 방식이다. 전용 EC2 + Compose는 빈 공간을 빌려 작업 설비를 직접 설치하는 쪽에 가깝다. ECS on EC2는 공간은 직접 관리하지만, 컨테이너 배치는 ECS의 규격을 따르는 중간 방식이다. **어느 방식이 더 안전하다는 순위가 아니라, 필요한 보호 규칙을 어디에서 지정하고 누가 책임지느냐의 차이다.** CDK와 Terraform으로 설정을 자동화해도 실행 환경에서 지원하지 않는 옵션이 새로 생기지는 않는다. [AWS Fargate 태스크 차이](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-tasks-services.html) · [AWS EC2 태스크 설정](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_definition_parameters_ec2.html)

#### Fargate는 임시 저장소를 지원하나요?

지원한다. 혼동하기 쉬운 부분은 **‘임시’는 얼마나 오래 남는지**, **‘디스크/메모리 기반’은 어디에 어떻게 쓰는지**를 뜻한다는 점이다.

| 구분 | 쉽게 말하면 | 작업이 끝나면 | Auto-Axe에서는 |
|---|---|---|---|
| Fargate의 임시 디스크(ephemeral storage) | 태스크에 딸린 디스크 기반 작업 공간. 필요한 폴더만 컨테이너에 쓰기 가능하게 연결할 수 있다. | 종료·교체된 태스크의 파일을 영속 데이터처럼 이어 쓰지 않는다. | 앱이 임시 파일을 써야 할 때 후보. 기존 Chromium의 메모리 기반 /tmp와 같은 설정은 아니다. |
| tmpfs | 특정 폴더를 메모리 기반 작업 공간으로 연결하는 Linux 옵션. 용량 제한을 별도로 설정할 수 있다. | 마운트가 사라지면 그 안의 파일도 유지되지 않는다. | 현재 Chromium에서 대부분의 파일시스템을 읽기 전용으로 유지하면서 /tmp에만 임시로 쓰게 하는 설정의 일부다. |
| EFS | 네트워크로 연결하는 영속 공유 폴더 | 앱이나 태스크가 종료되어도 파일이 남을 수 있다. | 승인된 파일을 여러 서비스가 오래 공유해야 하는 경우에만 검토한다. 브라우저의 임시 폴더나 실행 격리를 대체하지 않는다. |

예를 들어 Chromium이 페이지의 임시 파일을 /tmp에 쓴다면, Fargate에서도 설계에 따라 그 폴더에 쓰기 가능한 **임시 디스크**를 붙일 수 있다. 하지만 그렇게 하면 **메모리 기반 /tmp**를 지정한 기존 설정과 달라진다. 파일이 오래 남지 않는다는 조건은 비슷해도, 용량 제한과 메모리·디스크 사용 방식까지 같지는 않다. ‘임시’라는 말은 삭제를 암호학적으로 검증했다는 뜻도 아니다. [AWS Fargate 임시 저장소](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-task-storage.html)

그리고 **seccomp는 저장 공간과 무관하다.** 브라우저가 운영체제에 요청할 수 있는 기능(시스템 호출)의 범위를 제한하는 규칙이다. 임시 디스크나 EFS로 파일을 옮겨도 이 규칙은 생기지 않는다. 반대로 tmpfs만 있다고 호스트·DB 접근이 차단되는 것도 아니다. 브라우저 샌드박스, 컨테이너 권한, 저장 공간, 네트워크 제한은 각각 다른 역할을 한다.

결론: 웹·API는 Fargate 후보로 남기고, 기존 보호 규칙을 그대로 재현해야 하는 Chromium 워커만 전용 EC2 + Compose로 분리한다. 이 결정은 “Fargate에 임시 저장소가 없다”거나 “Chromium을 실행할 수 없다”는 판단이 아니다. 새 호스트에서 보호 규칙과 금지 경로 차단이 실제로 검증되기 전에는 브라우저를 활성화하지 않는다.

## 4. 데이터, 장기 연결 및 복구

- RDS PostgreSQL 17은 public access OFF, KMS 암호화, 신뢰 CA + TLS 호스트 검증, 역할별 별도 DB 연결. market/app/identity 및 Mode DB는 명세의 논리·권한 경계를 그대로 지킨다. 초기에는 Direct 연결만. Secrets Manager의 ECS 시작 시 주입 값은 실행 중 자동 갱신되지 않으므로, 파일 전달 계약과 최소 접근 권한을 유지하고 정책에 따라 기존 세션을 차단·종료한 뒤 태스크를 교체한다. [ECS 비밀 전달](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/specifying-sensitive-data.html). RDS Proxy/Valkey를 correctness 경로에 추가하지 않고, Fargate 복제 수 × 역할별 최대 직접 연결 + migration/복구 여유를 RDS 예산으로 삼는다.
- 같은 DB 트랜잭션의 저장·Outbox와 DB 간 at-least-once Inbox를 유지한다. ACK 재시도, 동일 멱등 키, commit 전후 fencing 및 순서를 보존한다. SQS/EventBridge를 도입하더라도 별도 승인된 비권위 wake-up 후보일 뿐 거래·일정·원장·합성 Refresh의 판단 근거가 아니다.
- ALB idle timeout보다 실제 바이트를 보내는 SSE heartbeat가 충분히 짧아야 한다. HTTP/2 PING에 기대지 않는다. Target draining, ECS stopTimeout, 앱의 수신 차단·정리 순서를 롤링 검증한다. 재접속 시 현재 owner 세션·권한과 정확한 run/스냅샷 버전을 다시 확인하며, native Last-Event-ID 임의 복구나 sticky session 의존을 추가하지 않는다. private 응답을 공유 캐시하지 않는다. [ALB 시간 설정](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/edit-load-balancer-attributes.html), [ECS 드레이닝](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/load-balancer-connection-draining.html).
- RDS 자동 백업, 보존 정책, 삭제 보호 및 승격 전 복구 리허설을 설계한다. [PITR](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_PIT.html)은 기존 DB 덮어쓰기가 아니라 별도의 격리 인스턴스로 복원한다. DB 역할, 시장/실행 원장, Outbox/Inbox, 고정 참조, fence 및 중복 재생을 확인한 뒤 기존 writer를 차단하고 endpoint를 전환한다. 목표 RPO 5분/RTO 2시간은 실측 전 설계 목표일 뿐이다.
- 승인된 연구 아티팩트만 private S3로 보내고 S3를 원장이나 무단 원본 보관소로 사용하지 않는다. 공급자 원본의 클라우드 이전·별도 리전 백업은 기존 개인용 조회·저장 승인과 별개로 데이터 권리·리전·보존을 확인한다. CloudWatch Logs/지표와 기존 OTel/Prometheus 신호를 연결하되 비밀·계좌·토큰·개인 식별자 redaction, 보존 기간, 경보를 먼저 정한다.

## 5. IaC 소유권과 배포 절차

| 소유자 | 관리 영역 | 변경 계약 |
|---|---|---|
| Terraform bootstrap | IaC state용 독립 S3/KMS/최소 IAM | public block, 버전·암호화, 환경별 state key 및 권한, 지원되는 Terraform 버전에서 S3 lockfile. 실행용 app data와 분리, state/plan을 비밀 자료로 관리. |
| Terraform foundation | VPC/AZ/subnets/routes, VPN·private DNS·인증서 기반, SG와 모든 SG rule, endpoints, PG17 RDS/backup, KMS, Secrets Manager 이름·정책, S3, ECR registry, CI OIDC 신뢰, 배포 permission boundary | DB 교체·삭제 방지. 비밀 본문은 IaC 변수/출력/로그에 쓰지 않는다. 키 정책과 런타임 역할이 변경될 때 상호 승인. 승인 시 전용 EC2·격리 SG·호스트 전용 역할을 기본 OFF의 별도 모듈에서 관리한다. 부팅 스크립트·state에 비밀 값을 쓰지 않는다. |
| AWS CDK v2 / CloudFormation | ECS cluster, services/tasks, ALB/listeners/target groups, CloudWatch log groups·alarms, task execution/task IAM roles, 서비스 스케일, migration 정의 | Terraform이 제공한 SG·서브넷·인증서·키·저장소·secret ARN을 참조만 한다. SG import를 immutable로 하고 CDK 자동 ingress나 grant가 Terraform의 정책을 덮지 않도록 synth diff 검사. 개발·스테이징 분리. CDK는 Fargate 런타임만 관리하며 Chromium EC2를 ECS에 등록하지 않는다. EC2의 worker 전용 Compose 이미지/프로필 릴리스와 롤백 기록은 ECS task revision과 분리한다. |
| 운영자 | 배포 승인, Secret 값 주입 및 회전, 백업 복원 승인, 비용·네트워크·브로커 승인 | CDKToolkit 스택은 계정·리전별 별도 bootstrap이고 앱 ECR/state bucket과 동일 객체가 아니다. 범용 관리자 실행 정책을 기본으로 부여하지 않는다. |

인터페이스: Terraform이 /auto-axe/<env>/foundation/v1 아래에 비밀 값 없는 버전 계약(account/region/env/version, VPC/AZ↔subnet, SG, DB endpoint/port/CA 식별자, ECR/KMS/S3/인증서/secret ARN)을 게시한다. CDK는 raw Terraform state에 접근하지 않는다. 계정·리전·환경·버전·필드 타입 불일치 시 중단한다. 승인된 배포 과정에서만 데이터를 읽고 synth에 정규화된 입력을 주며, 외부 PR은 합성 계약을 사용한다. 식별자 스키마 변경은 양쪽을 같은 계약 테스트로 검증한다.

1. PR: fixture 테스트 및 IaC 정적 검사/합성, public IP/인터넷 ingress/비밀 값/과도한 IAM/LIVE 리소스 부재를 검사. 합성 입력으로 실행하고 AWS 권한 없음.
2. 승인: 보호된 GitHub Environment와 브랜치 규칙으로 OIDC aud/sub를 제한한다. Terraform plan/apply, ECR push, CDK deploy 역할 분리, 장기 키 금지, 제한된 PassRole. 승인된 plan과 동일 버전만 적용한다.
3. 배포: 기반 변경 검토 → immutable digest/SBOM/스캔 및 승인 → 필요 시 백업 후 사설 one-shot migration → CDK 런타임 변경 → 사설 smoke 및 SSE/데이터 복구 확인. 확장-이전-제거 migration 전략으로 이전 앱 버전과 호환성을 유지한다.
4. 롤백: ECS rolling/circuit breaker 및 기존 healthy task revision으로 복귀하되, 첫 배포에는 이전 성공 revision이 없고 ECS가 DB migration을 되돌려주지 않는다. 호환되지 않는 데이터 변경은 쓰기를 격리하고 별도 복원 절차를 밟는다. 오래된 writer와 새 writer의 외부 제출 권한을 동시에 열지 않는다.

공식 참고: [Terraform S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3), [CDK Bootstrap](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping-env.html), [GitHub Actions OIDC/AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws), [ECS 배포 회로 차단기](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/deployment-circuit-breaker.html).

## 6. 단계별 검증과 완료 기준

| 단계 | 필요한 증거 | 실패 시 |
|---|---|---|
| A. 설계·비용 승인 | 리전(서울 후보 포함)별 PG17/확장·Fargate/엔드포인트 가용성, VPN 경로·도메인·인증, 상시 태스크 및 비용 견적. Fargate vCPU·메모리/시간, RDS와 스토리지/백업, ALB, 엔드포인트×AZ, VPN/NAT/전송, Logs/ECR/S3, 옵션 EC2/EBS·호스트 패치 비용까지 분리 산출. | 미확정이면 apply 금지. [AWS Pricing Calculator](https://calculator.aws/)는 추정 도구이고 예산 경보는 하드 상한이 아니다. |
| B. IaC 검증 | Terraform validate/plan, CDK synth/diff, 역할·SG·출력의 소유권 불중복, 두 AZ 태스크 기동/이미지 pull, SG·Secret 접근 음성 테스트, 외부 네트워크 차단. | 위반 역할만 중지; SG나 auth를 넓혀 통과시키지 않는다. |
| C. 앱·런타임 | 소유자 TLS/OIDC→API→PG17 경로, 권한 없는 접근 거부, SSE 드레인·재연결과 기존 버전·내역 일치, 한 writer/lock과 동시 배포의 fence, 비밀 회전 및 역할별 운영 통제 검사. 기존 R1/R2 합성 검증을 새 환경에서 독립 재검증한다. | 기존 Compose 유지. 로컬 green을 AWS green으로 대체하지 않는다. |
| D. 장애·복구 | 비권위 fixture로 태스크 강제 종료, RDS DNS/재접속 및 PITR 별도 복원, 원장/이력 일치와 duplicate/no-order, 운영 관측·경보·롤백 및 RPO/RTO 실측. OS/호스트별 clock/skew·Windows 종료 오류는 별도 검증. | 안전 중지 및 재조정. 운영·승격 결정과 LIVE는 별도다. |

## 7. 인계 및 트러블슈팅

| 조사 항목 | 확인한 사실 | 기록한 결정 |
|---|---|---|
| Compose → Fargate 이식 | AWS 파라미터와 저장소 Compose 통제가 1:1 대응하지 않는다. | 역할별 승인/동등성 매트릭스를 구현 작업의 첫 산출물로 삼고 브라우저는 미기동. |
| EC2 기반 ECS와 직접 Compose 차이 | ECS EC2 태스크 설정만으로 기존 custom seccomp의 동등성을 입증할 수 없다. | 사용자가 웹/API 후보 Fargate 유지 및 Chromium 전용 EC2 + Compose 분리를 승인했다. AWS 실행 승인과 구분한다. |
| CDK와 Terraform 동시 사용 | 각 도구의 자동 정책·참조가 겹치면 drift 및 삭제 위험이 생긴다. | Terraform은 SG rule까지 소유. CDK는 immutable import와 버전 계약만 사용. |
| 한 작업만 실행 및 롤백 | ECS desired count는 단일 작성 보장이 아니며 앱 rollback은 DB 복원이 아니다. | DB lease/fence와 명시적 PITR/단일 writer 승인 분리. |
| 현재 개발 CI 및 Phase 상태 | 이 문서는 AWS 런타임을 검증하지 않는 별도 설계 산출물이다. | 설계 브랜치에 저장하며 main 코드/CI·Phase 상태·운영 배포를 변경하지 않는다. |

작성 검토: Dot 내장 Astra 6.2 Max 네 역할(오케스트레이션, 컨테이너·네트워크, IaC, 독립 검토). 실제 Terraform plan/apply, CDK synth/deploy, AWS API/비용 조회, Fargate 구동이나 외부 자료 수집은 수행하지 않았다. 구현은 별도 승인 후 제안 경로 infra/aws/terraform/{bootstrap,foundation} 및 infra/aws/cdk로 분리하고, 샘플 contract와 역할별 테스트부터 추가한다. 이 경로와 스택은 아직 존재하지 않는다.
