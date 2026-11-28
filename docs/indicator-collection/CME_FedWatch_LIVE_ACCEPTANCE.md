# CME FedWatch — 실제 수집 검수 재개 조건

## 현재 판정 (Session 38, 2026-11-28)

수집 후보 구현 및 합성 검수 완료, 실제 공급자 검수 **BLOCKED**. Phase 2 전체 상태는 VALIDATION_PENDING이다. Session 37의 v3 후보는 동일 iframe에서 명시적으로 검수된 문서 경로 전환과 한 번의 폼 제출을 지원하지만 실제 CME의 HTTP 상태/리디렉션, query 계약, Postback 및 전체 확률 테이블과의 호환성을 증명하지 않는다. 승인 없이 가짜 운영 grant, live manifest 또는 egress 검수 플래그를 생성하지 않는다.

Session 38의 최신 전체 Linux Docker scraper 회귀 검사 167개 모두 통과 (94 warnings, network none). 기존 브라우저 이미지에 최신 소스/테스트를 read-only mount한 검증이며 실제 CME 연결 또는 새 이미지 빌드가 아니다.

## 무료·비영리 이용권 문의

- [CME Data Terms of Use](https://www.cmegroup.com/trading/market-data-explanation-disclaimer.html) (2023-09-07 표기, 2026-11-28 재확인): 개인 비영리 열람과 소프트웨어 개발·자동 추출을 구분하며 사전 서면 승인 조건과 AI 이용 제한을 명시한다.
- [공식 연락처](https://www.cmegroup.com/tools-information/contacts-list.html): Global Account Management (gam@cmegroup.com), 시장 데이터 라이선스/정책 담당. [공식 라이선싱 FAQ](https://www.cmegroup.com/market-data/faq-market-data-licensing-and-billing-platform.html)도 동일 팀을 안내한다.
- [FedWatch 사용자 가이드](https://www.cmegroup.com/tools-information/quikstrike/cme-fedwatch-tool-user-guide.html): Probabilities는 모든 예정 회의의 목표금리별 확률과 해당 선물가격을 표시한다. 가이드의 설명은 실제 DOM, 데이터 권한, 수집 성공 증거가 아니다.

사용자가 검토하여 직접 문의할 수 있는 초안 (발송하지 않음):

**To:** gam@cmegroup.com

**Subject:** Request for written permission — personal non-commercial FedWatch software validation

Dear CME Group Global Account Management,

I am developing a private, non-commercial market-monitoring application for personal research and learning. I would like to request written permission to validate and, if permitted, periodically read the publicly displayed Target Rate - Probabilities view of CME FedWatch using a normal browser-based collector.

The proposed scope is a single-user private dashboard, at most one scheduled collection every 15 minutes, with local storage of the displayed FOMC target-rate probability distributions and calculation of the probability of a rate increase. There would be no redistribution, public display, sale, automated trading, access-control bypass or paid service. The software is developed with AI-assisted coding tools; please clarify whether any AI-assisted development or validation involving the data is permitted, and under what conditions.

Could you confirm whether a no-cost authorization is available for this limited scope, including a one-time technical validation and subsequent periodic retrieval and local retention? Please specify the permitted access method, frequency, retention, attribution requirements, and any restrictions or fees. If the proposed browser-based access is not permitted, please advise whether there is an authorized free alternative.

I will keep live automated collection disabled unless and until the applicable authorization is granted.

Thank you.

## 승인 후 실제 수집 검수 순서

1. 서면 답변에서 개발/검수, 자동 수집, AI-assisted 이용, 저장 및 단일 사용자 표시 범위를 확인한다. 유료 조건만 가능하면 사용자 free-only 요구에 따라 CME 활성화를 보류하고 대체 소스 변경은 별도 결정한다. 승인 원문/개인정보/키는 Git에 저장하지 않는다.
2. 허용된 일반 브라우저 흐름에서 실제 parent/iframe 문서 경로, HTTP method/status 및 redirect 여부, 세션 전환과 Postback 완료 여부를 검수한다. 세션 토큰·쿠키·전체 요청/응답 본문을 로그 또는 Git에 넣지 않는다. 승인되지 않은 흐름을 우회하거나 실제 값이 들어간 화면을 AI 도구에 전달하지 않는다.
3. 승인된 범위에서 실제 전체 Probabilities 표의 제목, current range, 회의 날짜, 금리 범위, 선물가격 열, 데이터 행의 완전성 및 source timestamp 표시 여부를 독립 검수한다. v3의 합성 가정과 다른 부분만 수정하고, 수집 실패를 과거/합성 값으로 대체하지 않는다.
4. 검수 증거와 현재 permission_version/만료일에 연결된 source/adapter grant 및 해시 고정 DOM manifest를 운영자가 준비한다. 실제 제한 egress와 broker mTLS, 운영 설정을 확인한다. 기존 [운영 안내](../user-guide/PHASE2_OPERATIONS.md)의 preflight를 수행한다. `browser-check`는 공급자 실측이 아니다.
5. 승인된 1회 실제 수집을 격리 환경에서 검증한다. 정확한 후보 해시와 독립 검수 후 PostgreSQL 저장, 확률 합계/날짜/금리 범위/스칼라 일치, source/receipt/review 시간 구분, 중복 승격 거부, owner API/Frontend 표시 및 권한 폐기 차단을 확인한다. 실제 데이터 및 승인 범위 밖의 재배포는 금지한다.
6. 권한 및 수집 주기가 확인된 뒤 운영 profile을 검증하고 장시간 안정성 시험과 원격 CI를 별도로 완료한다. 단계별 증거 없이 COMPLETED로 전환하지 않는다.

현 시점에는 1단계가 미충족이다. 같은 합성 테스트를 통과시키거나 새 manifest 버전을 추가하는 것만으로 이 조건을 해결할 수 없다.
