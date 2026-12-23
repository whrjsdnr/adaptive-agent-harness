# Phase 9F-D-R7 — Personal output symlink validation

판정: IMPLEMENTED / OFFLINE_VERIFIED. 실제 설치·CLI 실행·Docker 실행은 0회다.
Phase 6A BLOCKED / INCONCLUSIVE는 유지한다.

## 확인된 실패

R6의 uv venv와 uv pip install은 종료 코드 0이었다. `verify_payload` 다음
`snapshot(parent, interpreter, venv_root=target)`에서 venv 밖 uv 캐시 링크가
기존 venv 전용 allowlist에 없어서 `PERSONAL_UNEXPECTED_SYMLINK`가 발생했다.
정렬 순서상 첫 거부 대상은 다음이다.

`uv-cache/wheels-v6/url/1234960f41610d66/adaptive-agent-harness/0.1.0.dev0-py3-none-any`

문자열 대상은 `../../../../archive-v0/bxtci2oSrtSb96ap`이며 같은 출력의
`uv-cache/archive-v0/bxtci2oSrtSb96ap` 디렉터리로 해석된다. 나머지 의존성
6개도 동일 구조다. 링크 UID 1000, 링크 모드 0777, 대상 디렉터리 UID 1000,
모드 0755를 관측했다. 승인 Python 링크 3개 및 lib64 -> lib도 확인했다.
전체 경로·해석·소유권은 새 link-analysis.json에 기록했다.

이 구조는 설치 후 생겼고 uv 명령이 성공했다. 개별 파일 생성 syscall 추적은
없으므로 생성 주체의 암호학적 증명이라고 주장하지 않는다. 대신 대상 파일
목록과 모든 바이트를 승인된 Wheel 원본(METADATA/RECORD 포함)과 대조한다.
보존 환경 읽기 전용 검사에서 payload 354항목과 전체 출력 682항목을 확인했다.
이 결과는 미실행 CLI 검증 또는 설치 성공으로 승격하지 않는다.

## 제한된 Personal 정책

- 정확한 승인 interpreter 및 `python3`, `python3.12`의 `python` 한 단계 별칭.
- `lib64`의 literal `lib` 대상은 실제 디렉터리여야 한다.
- uv cache 링크는 고정 경로 구조, 승인 distribution/version/tag, 직접 archive
  디렉터리, 정확한 Wheel 전체 파일 집합/해시가 모두 일치해야 한다.
- 출력 경계 밖 대상, 추가 링크 체인, broken/cyclic link, 추가/변조 파일,
  다른 소유자, 임의 링크는 거부한다. 전체 경로 형태만으로 허용하지 않는다.
- pinned uv의 빈 mode 0666 `.lock` 파일은 private 출력 부모 아래 지정된
  venv/cache 위치, 단일 hardlink, 현재 소유자 조건에서만 허용한다.
- 일반 파일은 기존 dirfd/O_NOFOLLOW reader로 읽고 각 항목의 inode/device,
  mode/owner/size/mtime/ctime/nlink를 검사 전후 및 마지막에 다시 확인한다.
- 동일 UID 악성 프로세스에 대한 완전한 격리는 제공하지 않는다. venv는
  Sandbox가 아니며 OS 네트워크 격리나 cgroup 자원 제한을 주장하지 않는다.

실패 Receipt에는 상대 링크 경로·검사 단계·Runtime 참조·실패 결과만 추가한다.
기존 Receipt는 수정하지 않는다. 관리형 설치 및 Agent Runtime 정책은 불변이다.

## 검증 및 후속 실행

관련 오프라인 pytest 134건 통과. 캐시 구조 Mock E2E, 정상 interpreter 별칭,
외부/credential/broken/cycle/chain 링크, payload 변조, 대상 교체, 소유권,
빈 lock 조건 및 실패 evidence를 검증했다. 기존 설치기/CLI/Runtime 회귀 포함.

새 검토 자료:
`artifacts/phase9f-d-r7-symlink-20261019/execution-approval-request.json`

새 설치 경로는 위 디렉터리의 `personal-target/venv`이며 아직 존재하지 않는다.
별도 사용자 승인 전 approval.json을 생성하거나 설치하지 않는다. 이전 R6의
부분 환경·실행 마커·실패 Receipt·승인은 유지한다. 새 정책의 실제 uv/CLI
전체 실행 검증은 미완료이며 승인 후 최대 1회, 첫 실패 중단 조건을 따른다.
