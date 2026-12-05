# Binance Futures 금·은·구리 실시간 Linux DB E2E — 2026-12-05

## 실제 공급자 검증

- 2026-12-05 19:02 KST. `https://fapi.binance.com/fapi/v1/exchangeInfo` HTTP 200, XAUUSDT/XAGUSDT/COPPERUSDT 모두 TRADING, TRADIFI_PERPETUAL, COMMODITY/TradFi, USDT quote/margin. 계약 상태는 상시 거래시간을 보장하지 않는다.
- 세 종목의 `fapi/v1/aggTrades?symbol=...&limit=3` 모두 HTTP 200. `wss://fstream.binance.com/market/stream?streams=xauusdt@aggTrade/xagusdt@aggTrade/copperusdt@aggTrade` 실제 combined stream에서 25초 동안 표본 금 5, 은 5, 구리 4개 확보. 전체 14개 정상 정규화 및 미래 체결 시각 검사 통과.
- 실제 REST `aggTrades`의 fromId 복구 응답과 WS 표본의 a,p,q,T,f,l,m 모두 일치. 표본 최신값 XAUUSDT 3794.93, XAGUSDT 46.27, COPPERUSDT 5.667 USDT. 현물/COMEX 만기 계약과 다른 영구선물이다.

## 코드 변경

- 금속 범위의 REST aggregate ID 복구를 `recover_metal`로 분리. 계약 고정, 정확한 연속 ID, 최대 10페이지/10,000개, 범위 밖 또는 불완전 응답 시 중단. raw trade ID와 혼용하지 않는다.
- Spot과 동일하게 전송 장애에 한해 최대 3회 재연결. 공급자 HTTP 오류와 미복구 gap은 재연결하지 않고 기존 circuit/blocked 상태 경로에 전달한다. 기존 oil 전용 worker는 변경하지 않았다. 공통 stream 경로의 회귀를 확인했다.
- `binance-metals` Compose 종료 유예 30초, restart=no 유지. Linux SIGTERM, DB 세션 재사용 및 체크포인트는 Spot에서 검증한 공통 기능 사용.

## Linux 실제 연속 E2E

명시적 `AUTOAXE_TEST_METALS_LINUX_IMAGE=autoaxe-metals-linux:verified`로 실행. 실제 Debian 기반 backend 이미지, UID 10001, read-only rootfs, init, cap-drop ALL, CPU 1/768MiB, 일회용 PG17 및 운영 CLI `--scope metals --execute-approved`. 실제 WS/REST 통신과 DB 사용; replay 없음. 첫 정상 종료 후 8초 대기하고 재기동. 시험 종료 후 컨테이너/DB 제거.

| 계약 | 첫 종료 행 수 | 최종 행 수 | 최종 ID 범위 | 실제 중단분 REST 복구 |
|---|---:|---:|---|---:|
| XAUUSDT | 27 | 42 | 118875396–118875437 | 7 (118875423–118875429) |
| XAGUSDT | 15 | 19 | 36040389–36040407 | 3 (36040404–36040406) |
| COPPERUSDT | 3 | 6 | 3578929–3578934 | 0 (누락 발생하지 않음) |
| 합계 | 45 | 67 | 독립 3개 체크포인트 | 10 |

두 정상 종료 exit 0, health disconnected, 각 마지막 ID와 영속 체크포인트 일치, 최종 누락/중복/미래 체결 시각 0. 각 종목의 마지막 DB 레코드를 실제 REST로 재조회하여 가격/수량/원본 시각 대조 성공. 인증 market API 3종 HTTP 200 및 마지막 ID 일치, 비인증 401. 원유 데이터 저장 없음. 테스트 source grant는 격리 DB에만 적용했으며 실제 거래 없음.

## 검사와 제한

- 신규 복구 범위/계약 분리/403·429 합성 오류 단위시험 5개와 실사이트 Linux E2E 1개, 총 6 passed. Provider/DB/Spot/Metal 회귀 53 passed, 3 live opt-in skipped. Ruff, mypy(166 files), Compose profile config 통과.
- 구리의 재기동 중 실제 gap은 발생하지 않았으므로 구리 REST/WS 실제 대조 및 정확한 복구 함수 실측·단위시험과 구분한다. 실제 네트워크 강제 장애, 24시간 이상 운전·고부하, 거래시간 전환, 실제 EC2/RDS 및 전용 egress 검증은 미완료. 공급자 403/429는 단위시험 주입 응답이다.
- EC2 운영 시 호스트 chrony/NTP, `fstream.binance.com`과 `fapi.binance.com` 443 egress, private DB/TLS/runtime role, health/TTL, 계약별 체크포인트 감시. 저빈도 체결을 임의로 복제하거나 시장 휴장을 실시간 데이터로 오인하지 않는다. 단일 combined stream의 한 계약에서 미복구 gap이 발생하면 전체 세션이 중단되는 현재 정책 유지.

**판정:** 금·은·구리 실제 WS→PG17→인증 API, Linux 종료·재기동 기술 통합 완료. 실제 운영 배포는 별도 검증 필요.
