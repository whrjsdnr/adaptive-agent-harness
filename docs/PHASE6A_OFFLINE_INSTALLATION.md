# Phase 6A — Secure Offline Installation Executor

## 범위와 승인

`PortingManager.prepare_secure_offline_installation()`과
`execute_offline_installation()`은 기존 `OfflineInstallationPlan`을 감싸는
`SecureOfflineInstallationPlan`과 별도의 `OfflineInstallationApproval`을 사용한다.
과거 read-only 계획의 직렬화/hash 및 `execute_authorized=false`는 유지한다.
과거 계획의 실행 Adapter 부재 등 계획 시점 blocker는 실행 envelope에서 다시 판단한다.
과거 계획을 READY로 수정하거나 과거 Setuptools 진단 승인을 재사용하지 않는다.

실행 승인은 전체 envelope hash, 실행 구현/Driver/계약 hash, 명시적인 승인자와 만료에
결합한다. 이 계약이 운영자 인증 시스템이나 별도 보안 Agent를 구현하지는 않는다.
소스·모델·Runtime·도구·Wheel·원본 METADATA·Marker/Extra와 의존성 그래프를 다시 검증한다.
시작 원장을 no-overwrite/fsync로 먼저 저장하며 동일 환경 ID를 재실행하지 않는다.
중단되어 결과가 없는 원장은 UNKNOWN이며 자동 재실행하지 않는다.

## 설치 Backend와 디스크·권한

기존 `DockerBuildSandbox`의 고정 이미지/CLI 검증, 실제 HostConfig 검사,
제한된 attach와 강제 제거/부재 확인을 재사용한다. 새 Adapter는 이미지 build/pull을 하지 않는다.
별도 복사한 manifest 고정 Python 3.12.14, 공유 라이브러리/loader, uv,
Wheel, requirements 및 Driver만 RO mount한다. Agent 원본과 모델은 설치 컨테이너에
노출하지 않는다. 원본은 호스트에서 읽기 전용 hash 검사만 한다.

비특권 UID/GID 10001, network none, ipc none, RO root, cap-drop ALL,
no-new-privileges, CPU/RAM/swap/PID/CPU-time/file-size/wall-time 제한을 적용한다.
CLI는 고정된 local Unix socket으로만 호스트에서 실행하며 컨테이너에는 socket을 주지 않는다.
Guest는 cgroup과 실제 쓰기 거절, namespace, 입력 hash, Python/sys.path 및 실제 로딩 경로를
확인한 후에만 uv를 실행한다. 고정 locale `LC_ALL=C`는 이미지의 locale 파일을 Runtime
라이브러리 증거에 섞지 않도록 한다. uv/Rayon 동시성은 1로 제한한다.

출력만 UID 10001 소유 `noexec,nosuid,nodev` tmpfs다. 호스트 private 부모를 chmod/chown하거나
world-writable로 만들지 않는다. statvfs 용량, Docker tmpfs 설정을 검사하며 별도 Fixture는
여러 작은 파일로 ENOSPC를 확인한다. RLIMIT_FSIZE를 디스크 quota 증거로 혼동하지 않는다.
출력은 승인한 disk budget 및 RAM의 절반 이하로 제한한다. 실제 설치 RAM/ABI 요구량은
별도 측정 전 UNKNOWN이다. tmpfs는 disk 사용량과 메모리 사용량을 연결하므로 대규모 환경은
그에 맞는 명시적 자원 예산이 필요하다.

현재 호스트의 User Namespace는 SHARED다. 이를 선택적으로 허용한 정확한 계획에만
제한된 Fixture를 실행하며, 별도 User Namespace 필수 정책에서는 차단한다.
이는 완전한 운영 환경 보안 또는 모든 syscall 관찰을 의미하지 않는다.

## 시작 코드와 설치 결과

고정 argv는 uv venv 및 uv pip의 `--offline --no-index --no-build --no-deps
--require-hashes`와 정확한 lock을 사용한다. 원래 site-packages와 사용자 환경을 상속하지 않는다.

uv가 만드는 `_virtualenv.pth`는 **실행 허용하지 않는다**. 정확한 단일 행
`import _virtualenv` hash(`69ac3d8f27e679c81b94ab30b3b56e9cd138219b1ba94a1fa3606d5a76a1433d`)와
고정 uv 도구/승인 envelope에 묶인 정책으로, `_virtualenv.py`와 함께 site-packages 밖으로
격리하고 두 파일의 hash를 기록한다. Hook이 남아 있거나 다른 `.pth`면 차단한다.
패키지 `.pth`, sitecustomize/usercustomize, 미검토 console entry point 및 `.data` 배치는
이 실행기의 지원 범위가 아니다. 과거 Setuptools 제한 시작 PASS는 이 제한을 해제하지 않는다.
Agent/SDK용 새 Credential 또는 `.pth` 예외를 발급하지 않는다.

설치 전후 inventory에서 Wheel payload의 hash와 설치된 파일을 비교하고,
uv scaffold 및 `INSTALLER`/`REQUESTED`/`RECORD`/cache metadata/빈 `.lock`을 구분한다.
RECORD의 경로·hash·크기를 별도로 검사하고 예상하지 못한 코드/파일/링크를 거절한다.
Python 실행 symlink와 정확한 `lib64 -> lib` scaffold 외 링크를 허용하지 않는다.
모든 `.pth`를 차단한 후에만 stdlib 전용 `-I -B` 시작으로 venv/sys.path를 확인한다.
Fixture 모듈은 import하면 실패하는 내용이며 실제로 import하지 않는다.

성공 상태는 **VALIDATED_EPHEMERAL**이다. 설치 Manifest/Receipt만 원자적으로 저장하고,
컨테이너 및 private staging을 정리한다. 설치된 venv·Runtime 또는 active pointer는
영속 환경으로 발행하지 않는다. 영속 export/activation은 별도 후속 설계/승인이 필요하다.
검증되지 않은 영속 환경을 READY로 보고하지 않는다.

uv stdout/stderr는 원문을 저장하지 않고 byte count/SHA-256/exit code만 기록한다.
Credential 패턴의 기존 exact Wheel/member/rule/environment/expiry 검사를 재사용한다.
오류는 고정 코드만 공개한다. 정리나 입력 무결성을 확인하지 못하면 UNKNOWN으로 남기고
증거/원장을 보존한다. 실패 시 다른 환경이나 이전 결과를 지우지 않는다.

## 검증과 현재 상태

일반 단위 테스트는 Docker/network/subprocess 없이 실행한다. 설치 전용 실제 Fixture는:

```bash
.venv/bin/python -m pytest tests/integration/test_offline_installation_sandbox.py \
  --run-installation-fixture
.venv/bin/python -m pytest
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
git diff --check
```

별도 Docker 옵션 없이 통합 테스트 skip은 성공 증거가 아니다. 이번 실제 Fixture에서는
정상 uv 설치/25개 파일 inventory, ENOSPC, 잘못된 RECORD의 uv exit 1 및 rollback,
wall-time 초과/컨테이너 제거를 검증했다. PID/Network/Mount/IPC/UTS 분리와 공유 User
Namespace를 구분한다. RAM/CPU/PID는 적용된 한도를 검증하며 실험에서 OOM을 유발하지 않았다.
OOM 실패 경로 및 cleanup UNKNOWN은 단위 테스트 증거다.

증거/이전 실패 로그는 ignored
`artifacts/phase6a-secure-offline-executor-20261015/`에 보존한다.
실제 SOC/SDK 39개 설치, SOC 실행, 모델 추론, 다운로드, 이미지 build, commit/push는 하지 않았다.
SOC 설치는 Credential 미승인, Setuptools 설치/startup scope, 지원되지 않는 Wheel layout,
자원 예산 및 영속 export 문제를 해결한 뒤 새 정확한 계획을 승인받아야 한다.
별도 승인 자료도 BLOCKED/NOT_APPROVED 초안이며 실행 권한이 아니다.
**Phase 6A는 INCONCLUSIVE**다.

후속 [SOC 설치 차단 조건 검토](PHASE6A_INSTALLATION_BLOCKERS.md)는 39개 원본 Wheel과
정확한 예외 후보, dependency-closed 배치 및 용량 추정을 추가한다. 설치 자원은 선택적인
`installer_resource_limits`로 Agent 실행 Target과 분리할 수 있다. 기존 계획/승인 기록은
바꾸지 않는다. 이 확장은 `.pth`/Credential 기본 거부를 완화하거나 새 배치/layout 실행을
허용하지 않는다. 실제 SOC 설치는 여전히 BLOCKED다.

후속 [실행 준비 검증](PHASE6A_EXECUTION_READINESS.md)은 정확한 선택적 배치/layout 계약,
배치별 Manifest, `.data` mapping과 미실행 console launcher 검증을 추가한다. 위의 단일
호출/layout 제한 설명은 초기 Adapter 상태다. package `.pth`와 Credential 기본 거부,
MANIFEST_ONLY/NO_ACTIVATION 정책은 유지한다. 실제 SOC 설치는 여전히 BLOCKED다.
