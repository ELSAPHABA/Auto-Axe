# Binance Spot BTCUSDT WebSocket 검수 — 2026-12-05

## 실제 네트워크

- `data-api.binance.vision/api/v3/time`, `exchangeInfo?symbol=BTCUSDT`, `trades?symbol=BTCUSDT&limit=5` 모두 HTTP 200. BTCUSDT TRADING, 원시 trade ID 확인.
- `wss://data-stream.binance.vision/stream?streams=btcusdt@trade` 두 독립 연결 각각 5개 실제 메시지 수신. 별도 DB 시험에서 연속 12개 실제 WS 메시지 추가 수신.
- 실제 첫 정규화는 `future source event`로 실패. WS 거래소 체결 시각이 호스트의 실제 수신 시각보다 약 1.37초 앞섰고 REST 서버 시각도 비슷한 차이. Windows Time 서비스 중지 상태, Docker와 Windows 시각은 거의 같음. 시스템 시각이나 원본 이벤트 시각을 수정하지 않았다. 원인으로 호스트 시계 오차가 유력하나 독립 시간 기준 확인은 별도 필요.

## 코드 변경

- 공개 최근 체결 REST `/api/v3/trades?symbol=BTCUSDT&limit=1000`을 기존 승인 transport로 연결. raw ID가 누락 구간과 정확히 일치하는 경우에만 복구. aggTrades ID를 대체 사용하지 않으며 키가 필요한 historicalTrades를 호출하지 않는다.
- 실제 WS close/전송 오류의 제한적 재접속 최대 3회(초기 연결 제외). 누락 구간 미복구, HTTP 오류는 추가 접속 없이 중단하고 기존 circuit 정책 적용. 401/403/429를 우회하지 않으며 운영 Compose의 restart=no 유지.
- BTC 현물 체결 시계열 `BITCOIN_BINANCE_SPOT`만 대상. `BTCUSDT_BINANCE_SPOT_1M_CLOSE`는 별도 참조 입력 시계열이며 이번 자동 스트림 통합 범위가 아니다. Futures·금 연계 Spot 토큰도 대상 아님.

## DB 통합 증거

명시적 `AUTOAXE_TEST_SPOT_LIVE=1`의 `test_binance_spot_live_disposable.py`를 일회용 PG17에서 실행. 실제로 수신한 12개 연속 WS 프레임을 메모리에 유지하고, 수신 당시 시각 검사를 통과하지 못한 프레임은 별도 재생 시점에 실제 시각을 사용해 시험했다. 이는 실시간 연속 적재 성공이 아니다.

- 두 재생 연결 사이 의도적으로 2개 ID를 누락하고 실제 공개 REST에서 해당 2건을 가져와 복구. 두 번째 연결에서 이전 ID를 다시 입력해 중복 방지 확인.
- 12개 관측값의 가격·원본 체결 시각·ID와 실제 메시지가 일치. DB 체크포인트 6977707834, 종료 시 disconnected. 인증 시장 API 200/12개, 비인증 401. 임시 권한만 사용, 주문 없음.
- DB 시험과 공개 REST 정확한 복구 범위 시험 2 passed. 실제 최대 시각 차이 1.368962초. 재생의 received_at은 재생 시각이며 원래 수신 시각을 바꾼 실시간 적재가 아니다. 시험 DB 제거.

## 판정

최초 검수에서는 실제 REST/WS 연결·DB replay·REST gap 복구 성공, 실시간 연속 적재는 시각 검증 실패였다. 아래 후속 Linux 실측으로 연속 적재까지 확인했다.

## 시간 동기화 후 Linux 연속 E2E (2026-12-05)

- 사용자 Windows 시간 동기화 후 실제 WS 두 연결에서 10건 수신. 거래소 체결 시각은 수신 시각보다 약 26~35ms 이전이었다. Windows Time 서비스 상태는 여전히 중지로 조회되어 지속 동기화는 별도 확인 대상이다. 애플리케이션은 원본 시각을 변경하지 않는다.
- Debian 기반 실제 backend Docker 이미지 빌드, non-root UID 10001, read-only rootfs, cap-drop ALL, init, CPU 1/메모리 768MiB/pids 128, 일회용 PG17. 실제 운영 CLI와 실시간 WS 수신으로 직접 저장하며 replay나 합성 데이터로 대체하지 않았다.
- 첫 Linux E2E 실패, 진단 보강 후 다음 시도는 적재 성공했으나 10초 종료 시간 내 정리 실패(exit 137). 명시적 async stream close, 이벤트 루프 yield, SIGTERM 취소 처리 및 30초 Compose stop grace를 적용했다. 다음 재기동 시험에서는 recent-only gap 복구가 실패했다.
- 공식 `api.binance.com/api/v3/historicalTrades?symbol=BTCUSDT&fromId=6978077905&limit=3` 실측 HTTP 200, 이전 WS ID와 원본 시각 일치. market-data-only 호스트의 동일 경로는 HTTP 404. 현재 공식 문서의 old trade lookup은 API 키를 요구하지 않는다. recent 결과가 범위를 포함하지 않을 때(또는 1,000개 초과) 공식 history로 최대 10페이지/10,000개 raw ID 복구. HTTP 오류나 전송 장애 후 호스트를 전환하지 않으며 401/403/429 정책 유지. `aggTrades` 대체 없음.
- 최종 실제 Linux 재시작 시험: 첫 정상 종료 44개(6978122147~6978122190), 재기동 후 정상 종료 누적 95개(6978122147~6978122241). 누락·중복 0, 미래 체결 시각 0, 영속 체크포인트 마지막 ID 일치, 종료 health disconnected, 인증 API 200/비인증 401. 실제 history endpoint는 별도 실측 및 mock 분기 테스트로 검증했으며 최종 재기동에서 history 분기 호출 횟수는 계측하지 않았다.
- 원격 DB 운영 시 불필요한 체결별 DB 연결 생성을 피하기 위해 리더 세션 재사용, 트랜잭션 경계 및 advisory lock 유지. 외부 주문 실행 없음. 실제 Linux opt-in 1 passed; 회귀 48 passed, 2 live opt-in skipped, Ruff/mypy 통과, Compose 검증 성공. 일회용 컨테이너와 DB 제거.

## EC2 배포 조건

- 호스트 chrony/NTP로 UTC 시계 동기화: Amazon Time Sync Service `169.254.169.123`(지원되는 경우 IPv6 `fd00:ec2::123`). `chronyc tracking`, `chronyc sources -v`, `timedatectl status` 확인. 컨테이너에 SYS_TIME 권한을 부여하지 않는다. [AWS 공식 안내](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configure-ec2-ntp.html).
- 운영 egress에서 `data-stream.binance.vision`, `data-api.binance.vision`, `api.binance.com` HTTPS/WSS 443을 허용하고 실제 지역 접근 정책을 확인한다. DB는 private network와 제한된 runtime role, 원격 PostgreSQL TLS(verify-full) 권장. 실제 EC2/RDS를 이번 시험에 사용하지 않았다.
- `binance-spot` 프로필의 restart=no 유지: 복구 불가능한 ID gap/공급자 차단 시 검수 없이 무한 재기동하지 않는다. 30초 stop grace, 저장 체크포인트, health/TTL(10초)을 감시하고 운영자가 오류를 확인한 후 재가동한다. 장시간 운전/24시간 연결 교체/고부하/EC2 전용 egress와 실제 RDS 검증은 배포 전 별도 필요하다.

**최종 판정:** Linux 컨테이너의 실시간 WS→PG17→인증 API 및 종료/재시작 기술 통합 완료. 실제 EC2 운영 배포·장시간 부하 검증은 미완료.
