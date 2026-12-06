# Binance QQQUSDT 운영 수집기 검증 — 2026-12-06

## 범위 및 공식 계약

- [2026-04-06 상장 공지](https://www.binance.com/en/support/announcement/detail/4cde981dc32d4268b7645e9d16e8d63a): Invesco QQQ Trust Series 1 연동 USDⓈ-M 영구선물, 24/7 거래.
- [공식 ETF 연동 계약 설명](https://www.binance.com/en/academy/articles/etf-contracts-you-can-trade-on-binance-futures): ETF 자체의 주가나 NDX/CME NQ, MEXC NAS100 계약과 동일하지 않다.
- 기존 운영 경로: `GET https://fapi.binance.com/fapi/v1/exchangeInfo`, `GET https://fapi.binance.com/fapi/v2/ticker/price?symbol=QQQUSDT`, 두 unsigned GET, 300초 영속 예약. `TRADIFI_PERPETUAL`, `TRADING`, QQQ/USDT, marginAsset USDT, PRICE_FILTER 검증. `NASDAQ100_BINANCE_QQQ_PERP_USDT`, `USDT/QQQ` 유지.
- 기존 REST를 검증·통합하는 범위이며 신규 WS worker는 추가하지 않았다. 다음 WS 경로는 별도 진단으로만 시험했다. 기존 승인 및 공통 Binance Futures circuit, no automatic order 정책 유지.

## 실제 공급원 응답

2026-12-06 일요일 14:12 KST Windows host, 기존 REST `fetch_snapshot` 정상 반환. 가격 651.97 USDT/QQQ, tick 0.01, source event 2026-12-06T05:12:32.795Z, receipt 05:12:40.356251Z (관측 age 7.561251s). `quality=unknown`, `session_verified=false`, `live_verified=false` 유지. 이는 underlying ETF의 거래시간이나 실시간 주가 검증이 아니다.

후속 bounded 35초 진단: `wss://fstream.binance.com/market/stream?streams=qqqusdt@aggTrade`로 실제 combined aggregate trade JSON 14건. 최초 3건:

| aggTrade ID | T (UTC epoch ms) | E (UTC epoch ms) | p | q |
|---:|---:|---:|---:|---:|
| 16464519 | 1796533960519 | 1796533960669 | 651.98000 | 0.10 |
| 16464520 | 1796533962441 | 1796533962591 | 651.98000 | 0.09 |
| 16464521 | 1796533963483 | 1796533963633 | 651.98000 | 0.39 |

실제 WS 데이터 수신 확인이며, REST와 동일 체결의 대조 또는 완전한 WS ledger/DB/재연결 검증이 아니다. 운영 series에 WS 데이터를 혼합하지 않는다.

## 테스트와 실행

`test_binance_qqq_live_disposable.py`: 기본 CI는 실제 disposable PostgreSQL 17 및 합성 wire 응답; 별도 `AUTOAXE_TEST_QQQ_LIVE=1`은 실제 REST adapter 사용. `AUTOAXE_TEST_QQQ_LINUX_IMAGE`는 운영 CLI를 실제 Linux container에서 두 주기 실행하며 즉시 재기동 예약 유지, SIGTERM exit 0, 실제 300초 간격, DB/인증 API와 원본 timestamp 일치 확인. DB 시간 및 예약을 조작하지 않는다. 실패 테스트의 합성 429와 실제 수신을 구분한다.

```powershell
docker build --target backend -t autoaxe-qqq-linux:verified -f apps/backend/Dockerfile .
$env:AUTOAXE_TEST_QQQ_LINUX_IMAGE='autoaxe-qqq-linux:verified'
& apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_binance_qqq_live_disposable.py -k linux -q -s
```

최초 Linux 저장: 652.13, 원본 2026-12-06T05:14:55.606Z. 재기동 직후 예약과 rows 유지 확인. 최종 다음 주기 결과 및 CI는 해당 PR 검증 기록 참조. 선정 백엔드 회귀 46 passed (실제 PG + 합성 응답 포함); 프런트엔드 선정 회귀 14 passed. Dashboard 주요 시세에 QQQ REST 전용 카드, 원본 시각·단위·상세 시계열 링크 유지.

실제 운영 EC2/RDS egress 및 장기 운영 활성화는 미수행. 공개 시장데이터 API 접근은 별도의 저장·재배포·상업적 이용 권한을 자동 승인하지 않는다. 운영 source grant와 거래 권한은 변경하지 않았다.
