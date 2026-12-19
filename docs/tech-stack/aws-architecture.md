# Auto-Axe AWS 배포 아키텍처: 개인용 EC2 한 대 + Lambda

상태: 2026-12-20 사용자 결정, 설계만 승인. AWS 리소스 생성·배포·비용 청구·운영 승인은 하지 않았다. 리전, 계정, 도메인, 사설 접속 방식, 예산은 미확정이다. [일반 아키텍처](architecture.md), [인프라 설계](infrastructure.md), [공통 계약](contracts.md), [보안](security.md), [Compose 가이드](../../infra/compose/README.md)를 기준으로 한다. [이전 ECS/Fargate 설계 및 Chromium 검토](aws-architecture-ecs-alternative.md)는 이력으로 보존한다.

## 1. 바뀐 배포 방식

| 역할 | 개인용 기본안 | 이유 |
|---|---|---|
| 웹/Caddy, API/BFF, 내부 인증과 SSE | 한 대의 Linux EC2에서 Docker Compose | 현재 장시간 연결과 사용자 인증 흐름을 유지. 공개 API를 만들지 않음. |
| PostgreSQL 17, Workflow, Scheduler, Worker, Relay | 같은 EC2에 역할별 컨테이너와 암호화 EBS | DB의 논리적 분리와 기존 작업·원장 계약 유지. 지속 실행되는 엔진을 Lambda 호출로 뜯어고치지 않음. |
| 보고서 생성, 승인된 단발 내보내기 | Lambda와 비공개 S3 | 승인된 입력으로 시작해 짧게 끝나는 작업만 분리. 실패해도 핵심 서비스는 별개로 동작. |
| Chromium 워커 | 초기 구성에서 미생성·미기동 | 앱·DB와 같은 호스트에 올리지 않음. 나중에 필요하면 전용 EC2 + worker 전용 Compose 격리를 별도 승인·검증. |

기본안에는 ECS, Fargate, ALB, RDS, EFS, 상시 NAT Gateway가 없다. 네트워크·백업·S3·Lambda 비용은 별도로 산정한다. 서버 한 대는 단일 장애점이며 자동 다중 호스트 복구나 고가용성을 뜻하지 않는다. 별도 복원 호스트는 훈련·복구 시에만 쓰는 후보이며 정상 배포의 두 번째 노드가 아니다.

## 2. 구동 구조

```mermaid
flowchart LR
    U["소유자 브라우저"] --> P["승인된 사설 접속 / HTTPS"]
    P --> Edge["Caddy + Web"]
    subgraph VM["Linux EC2 한 대 / Docker Compose"]
        Edge --> API["API/BFF + 내부 인증"]
        API --> DB["PostgreSQL 17 / 암호화된 EBS"]
        W["Workflow/Scheduler/Worker/Relay"] --> DB
        API --> X["보고서 승인·스냅샷 추출"]
        X --> DB
    end
    X --> IN["비공개 S3 / 입력"]
    X --> L["Lambda / 승인된 alias 호출"]
    IN --> L
    L --> OUT["비공개 S3 / 결과"]
    OUT --> API
    DB -. "DB 인지 백업" .-> BK["비공개 S3 / 백업"]
```

- 소유자는 승인된 VPN·사설 연결을 이용한다. 호스트 관리 경로는 별개로 승인하며, 공개 SSH·DB·운영 API는 기본 노출하지 않는다. 사설 접속만으로 OIDC·소유자 권한·CSRF가 대체되지는 않는다. Caddy 경로·TLS·OIDC issuer/콜백·SSE 연결을 실제 접속 방식으로 확인한다. 인터넷 차단 환경에서는 SSM, 이미지 pull, S3, Lambda 호출 등 필요한 경로를 각각 확인한다. 단순히 NAT를 빼고 호스트 온라인·관리를 가정하지 않는다.
- DB는 Compose 내부망에만 열고 암호화된 영속 EBS를 마운트한 후 시작한다. market/app/identity 및 Mode의 DB와 역할을 분리한다. Phase 2 Direct 기본/Pool NO-GO, 기존 DB 트랜잭션·Outbox/Inbox·멱등·lease/fence, Phase 3 지정 원본 정책을 유지한다. Compose 재시작은 처리 정확성을 보장하지 않는다. 기존 개발/fixture Compose를 그대로 실행하는 것이 운영 배포는 아니다. 구현 시 승인된 단일 호스트용 Compose 구성을 별도로 검토한다.
- 일반 컨테이너에 호스트 IAM/EC2 메타데이터·백업 자격을 넘기지 않는다. VPC 보안 그룹은 EC2 수준이므로, 컨테이너 간 통신과 포트 게시·호스트 포워딩 차단은 따로 검증한다. 외부 MCP, 브라우저 수집, 브로커·주문 실행, LIVE는 미배포 또는 기본 OFF. DRY_RUN은 합성 입력 범위다.

## 3. Lambda가 보고서를 만드는 흐름

1. 소유자의 보고서 요청을 앱이 인증·인가하고 PostgreSQL에 요청 ID와 권한·스냅샷의 버전을 기록한다. 보고서에 허용된 집계·필드만 추출한다. 원시 공급자 응답, 브라우저 파일, 계좌나 자격 증명을 보내지 않는다. 첫 검증은 합성 데이터만 사용한다.
2. EC2의 제한된 내보내기 역할이 비공개 S3 입력 버킷에 데이터와 버전 고정 입력 명세를 기록한다. 요청 ID·스키마·환경·객체 버전·내용 해시·권한 유효 시점·템플릿 버전을 고정한다. 저장에 성공한 뒤 허용된 Lambda alias만 비동기로 호출한다. 이벤트에는 키와 버전·해시 같은 식별자만 넣고 공개 함수 URL과 S3 출력 트리거를 만들지 않는다.
3. Lambda가 범위·입력 버전·크기·스키마와 해시를 확인해 Markdown/CSV 또는 정적 HTML을 만든다. CSV 수식 해석과 HTML 미이스케이프를 방지하도록 검증한다. DB, 사용자 세션, 브로커, 외부 제공자에 접속하지 않으며 Chromium은 실행하지 않는다. PDF나 큰 보고서는 필요가 입증된 뒤 별도 검토한다.
4. 다른 S3 버킷의 결정된 결과 키에 산출물을 저장한다. 동일 요청·입력·템플릿 버전으로 다시 실행되면 조건부 쓰기와 기존 객체 검증으로 덮어쓰거나 두 버전을 공개하지 않는다. 충돌한 내용은 실패로 남긴다. 재시도·오래된 입력·커밋 전 중단을 구분하고, 최종 오류는 별도 실패 큐·경보로 관측한다. **호출이 접수된 것과 보고서가 완성된 것은 다르다.**
5. 앱은 완료 객체와 자신의 요청 기록을 대조하고, 다운로드 시점의 소유자·원본 권한을 다시 확인한다. 권한 철회가 이미 실행 중인 함수를 즉시 끈다고 가정하지 않는다. 보고서 지연·실패가 핵심 SSE, 실행 판단, 원장을 바꾸지 않는다.

기본은 사용자 요청으로 생성한다. 필요할 때만 승인된 보고서 요청 경로를 예약 실행하도록 별도 설계한다. Lambda를 스케줄러나 상시 워커로 쓰지 않는다. 함수 실행 시간·크기·동시성·재시도와 로그 보존을 제한한다. [Lambda 실행 시간](https://docs.aws.amazon.com/lambda/latest/dg/configuration-timeout.html) · [비동기 오류 및 재시도](https://docs.aws.amazon.com/lambda/latest/dg/invocation-async-error-handling.html) · [S3 조건부 쓰기](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)

## 4. Terraform·CDK와 권한 경계

| 소유자 | 관리 범위 |
|---|---|
| Terraform | 별도 S3 state/lock 기반, VPC·SG·사설 접속 기반, EC2 한 대와 암호화 EBS·호스트 역할, 백업/보고서 입력/출력 S3·KMS 및 정책, 함수가 쓸 고정 최소 권한 역할. |
| CDK v2 | 보고서 Lambda 코드·함수·버전/alias 및 실행 설정, 로그·동시성·실패 경보/큐. Terraform 역할과 bucket/key를 참조만 하며 중복 관리하지 않는다. |
| 운영 배포 절차 | EC2 AMI/Compose·이미지 digest·서비스별 권한, DB migration, 헬스 체크와 복구. CDK는 EC2 내부의 서비스 배치나 ECS를 만들지 않는다. |

- 고정 alias ARN·계정·리전·환경·버킷/경로·키·역할 ID를 버전 있는 비밀 없는 계약으로 공유한다. EC2는 승인된 alias의 호출만 허용되고, Lambda 역할은 승인 입력 읽기·결과 쓰기·필수 로그 및 실패 기록만 가진다. 백업과 보고서 역할은 분리한다. IaC state·사용자 데이터·이미지·이벤트·로그에 비밀을 저장하지 않는다.
- 보고서 함수에는 DB 경로·DSN을 주지 않는다. 외부 송신 금지를 검증하기 위해 배포 후보는 전용 격리 서브넷과 제한된 S3 엔드포인트 경로로 설계한다. VPC에 연결하지 않은 Lambda는 private DB에 직접 연결되지 않더라도 인터넷 송신이 자동으로 금지되는 것은 아니다. [Lambda VPC 인터넷 연결](https://docs.aws.amazon.com/lambda/latest/dg/configuration-vpc-internet.html) · [S3 gateway endpoint](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html)
- 비공개 버킷, 암호화, 보존 정책, 최소 권한을 검증한다. 보고서 데이터를 AWS에 올리는 권한과 원본 보존 허용 범위는 별도 확인한다. PR은 합성 데이터로 IaC 정적 검사만 하고, 실제 AWS plan/apply는 리전·비용·보안과 배포 승인 이후에만 실행한다. [Terraform state](https://developer.hashicorp.com/terraform/language/backend/s3) · [CDK bootstrap](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping-env.html)

## 5. 백업, 장애 대응 및 승인 기준

| 검증 | 합격 기준 |
|---|---|
| 한 대의 EC2와 서비스 | 사설 HTTPS/OIDC·소유자 확인·SSE 재연결, 금지된 DB/관리 포트 차단, EC2 재기동 뒤 EBS 마운트 및 데이터 유지. |
| 보고서 | 합성 스냅샷으로 정확한 입력 버전과 일치하는 결과, 중복/지연/권한 철회/과대 입력 거부, 승인된 사용자만 다운로드. 보고서 오류 중에도 핵심 앱 정상. |
| 장애 복구 | PostgreSQL에 적합한 암호화 오프호스트 백업을 격리 환경에 복원. 역할·원장·참조·Outbox/Inbox를 대조하고 writer를 하나만 허용한다. 실제 데이터 손실/복구 시간을 측정한다. |
| 보안과 운용 | 금지된 메타데이터·권한·외부망 경로 거부, 외부 수집과 주문 OFF 증명. Chromium 전용 호스트는 이번 범위 밖. |

EBS 스냅샷 하나로 DB가 일관되거나 시점 복구(PITR)가 된다고 보지 않는다. 백업 시 쓰기 조정 또는 검증된 DB-aware 절차가 필요하다. 장애 중단은 수용하되, 재구축·복원 절차와 권한을 미리 검증한다. 보고서 함수는 이전 게시 버전으로 독립 롤백하고 이미 완료된 파일은 덮지 않는다. [EBS 스냅샷 일관성](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-creating-snapshot.html) · [PostgreSQL 백업과 복원](https://www.postgresql.org/docs/17/backup.html)

## 6. 의사결정과 인계

- 이전에 검토한 ECS/Fargate는 호스트 운영 부담과 서비스 확장을 줄이는 데 유용하지만, 현재 개인용 범위에는 서비스 배치·권한·네트워크 정의가 과하다. 이번 선택은 한 대의 EC2 패치·장애를 운영자가 맡는 대신 현재 구조를 단순하게 유지한다. 독립 스케일·무중단 변경·자동 다중 호스트 복구가 실제 요구가 되면 다시 비교한다.
- [이전 문서의 브라우저 위협 모델·실행 환경 비교](aws-architecture-ecs-alternative.md)는 배치 결정의 배경이다. 격리는 약화하지 않고 워커를 기본 구성에서 뺐다. 면접에서는 현재 선택인 “EC2 한 대 + 보고서 Lambda, 브라우저 기본 OFF”를 먼저 말하고, 과거 ECS안은 비교했던 대안으로 구분한다.
- Dot 내장 Astra 6.2 Max 네 역할의 검토를 반영했다. 다음 구현 승인 시 얇은 단일 호스트 Compose, 합성 보고서 계약·권한 거부 시험, 복구 계획부터 시작한다. 이번에는 설계 브랜치의 문서만 바꾸었으며 main/CI/Phase 상태, AWS, 실제 수집·주문은 변경하지 않았다.
