# Phase 4 개발 트러블슈팅

## TS-04-01

[Session 04](../../.ai-context/phases/phase-04/2026-12-20-04.md). Windows 시스템 Python 3.13에서 pytest `tmp_path` 설정 단계의 `os.scandir`가 기존 사용자별 pytest 임시 폴더에 `PermissionError: [WinError 5]`를 반환했다. 새 테스트 10개는 본문 실행 전 오류였고, 임시 폴더를 쓰지 않은 기존 테스트 17개는 통과했다. 실패 지점은 확인했지만 기존 디렉터리의 ACL/소유자가 왜 그 상태였는지는 조사하지 않았다.

기존 디렉터리의 삭제·ACL 변경 또는 테스트 제외 대신, 이번 실행만 사용할 새 `--basetemp`를 선택했다. 새 디렉터리에서 전체 집중 테스트 28개 통과. 함께 보고된 Ruff B904는 오류 원인을 명시적으로 연결해 수정했다. 플러그인을 비활성화한 로컬 테스트 설정의 경고 1개는 남아 있고, 잠금 환경의 전체 테스트는 별도 CI에서 확인한다.

## TS-04-02

[Session 04](../../.ai-context/phases/phase-04/2026-12-20-04.md). 제한된 Windows 셸에서는 Docker Desktop 설정/로컬 named pipe 조회에서 액세스가 거부됐다. 동일 목록 명령을 승인된 읽기 전용 범위로 실행하니 이미지·컨테이너 조회가 정상 완료됐다. 설치 재설정, daemon 변경, ACL 변경 또는 강제 prune은 하지 않았다. 삭제 가능한 Auto-Axe 전용 미참조 이미지는 없었다.
