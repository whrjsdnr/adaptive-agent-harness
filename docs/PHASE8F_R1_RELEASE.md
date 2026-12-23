# Phase 8F-R1 — 패키징·Namespace·Git 배포 준비

## 구현 범위

새 Engine 없이 기존 `deployment_audit`, `read_regular`, 안전한 출력 생성과 정책을
재사용한다. Stage/Commit/Push, Wheel 다운로드·빌드·설치, Docker 컨테이너는 실행하지
않는다. 공식 PyPI JSON 조회와 로컬 Docker 메타데이터 조회는 Wheel/컨테이너 실행 증거가 아니다.
Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.

## 빌드 의존성

기존 Hatchling 하한을 만족하는 1.27.0을 후보로 선택했다. 최신 버전 추측은 하지 않았다.
공식 JSON의 이름·버전·URL·크기·SHA-256·Requires-Python/Dist를 기록한다.
Python 3.12.14에서는 다음 5개가 활성 빌드 closure다.

- hatchling 1.27.0
- packaging 26.3 (프로젝트 uv.lock과 일치)
- pathspec 0.12.1
- pluggy 1.6.0 (프로젝트 uv.lock과 일치)
- trove-classifiers 2026.9.21.13 (공식 JSON에서 확인한 정확한 릴리스)

`tomli`는 Python <3.11 Marker로 제외되며 pluggy dev/testing Extra는 선택하지 않는다.
pyproject build-system과 `requirements-build.lock`을 같은 버전으로 고정했다.
후자는 Wheel SHA-256을 포함한다. **원본 Wheel METADATA 미검증 후보**이며 실제 설치·
빌드 성공을 의미하지 않는다. JSON과 원본이 다르면 중단·재평가하고 자동 수정하지 않는다.
`uv.lock`은 런타임/개발 lock이며 build-system Wheel hash lock의 대체물이 아니다.

Pydantic/packaging은 공통 Core 필수, pytest/Ruff는 기존 dev group에 유지한다.
Hatchling closure를 runtime dependency로 추가하지 않는다. Agent별 ML/SDK·모델은 별도
환경 입력이며 제품 Wheel에 포함하지 않는다. 추가 optional extra는 근거 없이 만들지 않는다.

## 다운로드 승인 A

`examples/acquire_reviewed_backend.py`는 별도 정확한 SHA 승인 후에만 호출한다.
5개 files.pythonhosted.org HTTPS URL, 1회/파일, redirect/retry 없음, 총 512KiB·60초,
CPU 시간 20초·주소 공간 512MiB·FD 64 제한을 요구한다. 파일 크기·SHA·원본 METADATA/
Wheel Tag를 확인한 결과만 새 디렉터리에 저장한다. 설치/추출/코드 import를 하지 않는다.
실패 시 후속 파일을 요청하지 않는다. 메모리에만 남은 불완전 파일은 저장하지 않으며,
앞서 완료된 파일과 실패 Receipt는 보존한다. 강제 시간 초과로 Receipt가 없으면 UNKNOWN이다.
주소 공간 제한을 RSS/cgroup 제한으로 표시하지 않는다. 별도 PID namespace는 없는
단일 신뢰된 호스트 다운로드 프로세스이며 하부 Agent 실행 Sandbox가 아니다.

## Git 배포 목록

기존 204개 후보를 별도 분류하며 이후 추가 파일과 혼합해 이전 목록을 덮어쓰지 않는다.
필수 소스/테스트/문서/설정/잠금/Fixture와 생성 Artifact/승인·실패 기록/민감 파일을 구분한다.
`.env`, 개인 환경, DB, Wheel, 모델, 원시 데이터, 실험 결과를 Git 후보에서 제외한다.
Credential 패턴 탐지는 값 자체를 보고서에 출력하지 않는다. 문서·negative security test의
패턴도 자동 예외 처리하지 않으며 내용 검토 항목으로 남긴다.

후보 manifest는 전체 소스 SHA와 분류/파일별 SHA를 포함한다. 향후 승인된 Stage 시 원본
지문을 다시 검사하고 정확한 파일 목록만 사용한다. 기존 WIP의 소유권 검토가 선행되어야
하며 `git add .`, `git add -A`를 제안하지 않는다. 실제 Stage/Commit은 이번 범위가 아니다.

## Namespace 승인 B

기존 `personal_namespace_probe.py`를 사용한다. UID/GID map, Host/Container의
user/pid/net/mount/ipc inode, cgroup CPU/RAM/PID, Seccomp/NoNewPrivs/Capability,
network interface, read-only root errno를 비교한다. `assess_namespace_probe`는
관측값을 판정할 뿐 Runtime 권한을 발급하지 않는다. 공유 namespace는 UNSUPPORTED,
누락은 UNKNOWN으로 기록한다. 예상된 공유 namespace 결과도 Agent 실행 허용은 아니다.

별도 Container 1개·실행 1회·CPU 1·RAM 128MiB·PID 16·총 60초, 고정된 로컬 이미지,
network none·UID/GID 10001·read-only root·cap-drop ALL·no-new-privileges를 계획한다.
컨테이너 이름 충돌 시 중단, 검사한 정확한 Image/소유 label/Container ID의 종료가 확인된
경우만 삭제한다. 상태 불명 시 자동 kill/rm하지 않는다. Docker daemon이나 rootless/
userns-remap 설정을 변경하지 않는다. 기본 separate-user-namespace 정책은 그대로다.

## 깨끗한 설치 승인 C

현재 C는 BLOCKED다. A의 5개 Wheel 검증 후 별도 오프라인 소스 Wheel 빌드 검토가
필요하다. 생성 제품 Wheel 해시·파일 목록·METADATA·entry_points가 확정되기 전에는
실제 설치 승인을 발급할 수 없다. Backend와 제품 runtime을 각각 새 venv에 분리하고,
기존 site-packages를 참조하지 않는 `--offline --no-index --no-build --require-hashes`
설치를 기존 Secure Offline Installer 경계로 계획한다. 원본·입력은 read-only,
출력 staging만 쓰기 가능해야 하며 이 Sandbox가 확정되기 전에도 BLOCKED다.

설치 후에는 `aah --help`, 초기화, doctor, 분석, 결과 조회와 sys.path/설치 파일 SHA를
확인한다. 실제 Agent/모델 실행이나 운영 Harness 교체는 이 승인에 포함하지 않는다.
Bootstrap의 예상 BLOCKED doctor를 설치 실패나 실제 Runtime 성공으로 혼동하지 않는다.

## 검증과 한계

관련 pytest·기존 Phase 8E CLI·Ruff·lock/diff를 검증한다. 이 단계의 기준은
오프라인 패키징/경로/해시/Namespace 판정 계약이다. 다운로드·빌드·설치·실제 Namespace
격리는 별도 실행 증거 전까지 NOT_TESTED이며 전체 제품 VERIFIED를 선언하지 않는다.
