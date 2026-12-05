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

실제 REST/WS 연결·메시지 수신, 실제 데이터 기반 DB replay와 실제 REST gap 복구 성공. 실시간 WS → DB 연속 E2E는 시각 검증에서 실패해 완료되지 않았다. 시스템 시간 동기화와 재실측, 전용 운영 egress/DB/상시 기동 검증 필요. NTP 설정은 변경하지 않았다.
