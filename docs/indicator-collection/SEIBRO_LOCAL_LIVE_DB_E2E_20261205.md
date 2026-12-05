# SEIBro 실사이트 → 격리 DB → 1회 스케줄러 검증 (2026-12-05)

## 범위

- 개발 Windows PC의 Docker Desktop, 실제 `https://seibro.or.kr` 공개 WebSquare UI.
- 내부 Docker 네트워크 `autoaxe-seibro-restricted-egress`와 SEIBro:443 전용 HTTPS CONNECT 릴레이를 통해서만 수집 브라우저가 접근.
- 별도 **일회용 PostgreSQL 17** (`autoaxe-seibro-local`)에만 저장. 기존 운영 DB 및 실제 거래 시스템에 접근하지 않음.
- 미국 결제 통계 5개 기간(1년, 6개월, 3개월, 1개월, 1주) × 매수/매도/순매수 3개 기준 = 15개 조회.
- 연구·교육용 사설 검증 grant만 격리 DB에 적용: `allow_fetch=true`, `allow_storage=true`, `allow_trading=false`, `allow_redistribution=false`. 운영 DB의 source/adapter grant는 변경하지 않음.

## 결과

| 검증 단계 | 실제 결과 |
|---|---|
| 내부 브라우저 Docker 네트워크 | Docker `Internal=true`, 일반 인터넷 경로 없음 |
| 고정 호스트 CONNECT 프록시 | `seibro.or.kr:443`만 승인 |
| SEIBro 공개 페이지 HTTPS | HTTP 200; HTML WebSquare 로더 1048바이트 |
| 격리 PostgreSQL 마이그레이션 | `db_bootstrap` 성공 |
| 브라우저 15-scope 실제 수집 | **15/15 완료** |
| 백엔드 `promote_daily` | `validated ... 15` |
| `ops.seibro_daily_batches` | 1 |
| `ops.seibro_captures` | 15 |
| `ops.seibro_validated_promotions` | 15 |
| `indicators.seibro_top50_snapshots` | 15 (`quality=adapter_validated`) |
| `indicators.seibro_top50_rows` | 750 |
| 동일 날짜 두 번째 예약 | `reserve_daily() -> None` |
| 스케줄러 1회 실행 | `run_daily_loop` 한 번의 tick에서 `not_due`; 공급자 재호출 없음 |

- 배치 식별자: `80014bae-39a8-46c2-a8ec-25f2d3625e08`.
- 데이터 750행은 실제 공급자 화면에서 수집했으며 합성 fixture가 아님. 원본 본문·행별 결제금액·인증 정보는 검증 파일에 기록하지 않음.
- 첫 실행은 로컬 Docker Compose CLI에 없는 `--no-build` 옵션으로 **공급자 요청 전에 종료**. 격리 DB에서 캡처·배치가 0개임을 확인한 뒤 그 예약만 정리하고 실행 명령을 수정함. 정상 실행의 실제 공급자 요청을 재시도하는 용도로 예약을 삭제하지 않음.
- Windows 호스트의 `127.0.0.1:15432` 포트 전달은 연결되지 않았지만 Docker 내부 DB 접속은 정상. DB 백엔드를 동일한 격리 Docker 네트워크에서 실행하여 검증함.
- 브라우저 회귀 테스트: **41 passed**; Ruff, mypy 통과. Playwright 종료 시 pending task 경고는 여전히 존재.

## 운영 판정

**실사이트 수집 + 별도 DB 영속 저장 + 스케줄러 1회 주기/중복 방지 로직은 검증 완료.**

이 검증은 운영 자동 실행의 **상시 배포**가 아니다. 실제 운영 DB 자격증명/네트워크, 운영 서비스 배포 및 주기적으로 살아 있는 스케줄러는 설정·확인하지 않았다. 격리 검증 DB의 일회성 source/adapter grant를 운영 DB에 그대로 복제해서는 안 된다. 운영 단계에서도 비영리/비배포 사용 범위, 요청 예산, 사설 접근 및 읽기/거래 권한 분리를 유지해야 한다.
