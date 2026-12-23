# Phase 8F-R0 — Personal 배포 준비

## 범위

Personal/Server 공통 Core를 유지한다. 정적 소스 export, 잠금·진입점 검사,
읽기 전용 Doctor/Preflight와 기존 생성·실측 계획 경로를 연결한다.
설치·Wheel build·컨테이너·Agent 실행은 이번 검증에 포함하지 않는다.
Phase 6A 설치 BLOCKED / INCONCLUSIVE를 유지한다.

## Clone 재현성

현재 HEAD와 작업 트리를 따로 export하여 파일별 SHA-256과 배포 후보를 기록한다.
HEAD에는 aah console entrypoint와 Phase 7/8 모듈이 없다. 최신 기능을 Clone할 수 있다는
주장은 아직 불가능하다. `examples/prepare_personal_deployment.py`는 Git에 쓰지 않고
기존 private 부모 아래 새 head/worktree 스냅샷을 생성한다. 모든 기존 WIP를 자동 Commit할
권한은 없다. 배포 후보 목록은 검토용이며 Stage 명령이 아니다.

`deployment_audit`는 pyproject/uv.lock의 직접·개발 의존성 선언, Python 범위,
잠금 버전·전이 패키지 존재, src layout, console entrypoint 및 필수 모듈, AST 문법,
개발자 절대 경로 리터럴을 검사한다. 링크 입력은 fd 기반으로 거부한다.
완전한 resolver나 Wheel 빌드/설치 검증은 아니다. Hatchling build dependency는 범위만
선언되어 있으므로 별도 고정·확보가 필요하다. 기존 uv.lock은 임의 갱신하지 않는다.
선택 기능에 필요한 Agent Wheel/모델/승인 자료는 플랫폼 Wheel에 포함하지 않는다.
이전 실험 helper가 artifacts에 의존하는 것은 배포 CLI의 의존성과 구분한다.

## 개인 시작 안내

아래 첫 설치는 정확한 소스·다운로드·Backend·설치 범위 승인 이후 사용한다.
현재 작업에서 실행한 것은 lock 확인이며 sync/설치는 하지 않았다.

```bash
uv sync --locked
uv run --no-sync aah init --mode personal
uv run --no-sync aah doctor --project .
uv run --no-sync aah agent analyze ./my-agent
uv run --no-sync aah harness generate --agent ./my-agent --target local --input preparation.json
uv run --no-sync aah preflight --project . --root .aah --json
uv run --no-sync aah results
```

preparation.json은 기존 AgentPreparation 계약이다. 진입점/고정 이미지/소스 목록/정확한
해시/자원/네트워크 필요성은 사용자가 제공한다. 생성 결과는 기존 registration JSON에
AgentProfile·Requirement Report·Host/Target·Compatibility·Spec·Package·Connection과
Runtime Environment manifest를 저장한다. 의존성 없는 Fixture의 성공을 임의 Agent의
호환성으로 승격하지 않는다.

기본 Doctor/Preflight는 외부 명령을 호출하지 않는다. `--probe-tools`는 uv --version과
Preflight의 로컬 Git 조회를 명시적으로 허용하며 네트워크/설치는 하지 않는다.
Doctor의 `--probe-docker`는 로컬 Unix Docker 조회만 수행한다. 원격 Docker 주소나
context를 실행 Backend로 자동 선택하지 않는다. 조회 결과의 rootless/userns 설정은
컨테이너 격리 성공 증거가 아니다.

Server 시작은 같은 명령의 `--mode server --root /private/existing-parent/server-state`
및 명시적 CPU/RAM/concurrency를 사용한다. HTTP/원격 인증은 제공하지 않으며 기존
로컬 OS 사용자/SQLite 단일 writer 경계를 유지한다. Windows는 WSL2 Linux 내부만
후보이며 Windows Native 실행을 지원한다고 주장하지 않는다.

## 오류별 조치

| 오류 | 사용자 조치 |
| --- | --- |
| uv/Python 미확인 | 별도 승인된 uv 및 Python 3.12 선택; 자동 설치 없음 |
| lock 불일치 | 선언 변경을 검토하고 별도 lock 생성/의존성 확보 승인; frozen으로 우회하지 않음 |
| entrypoint/모듈 부재 | 전체 소스 배포 후보 검토; HEAD의 이전 범위와 구분 |
| Docker 부재/권한 | 관리자에게 설치/접근 정책 확인; 임의 sudo/group 변경 없음 |
| namespace 미검증 | 새 Namespace Fixture 승인 후 실제 mapping 비교; 기본 정책 유지 |
| RAM/디스크 부족 | 가용량을 재측정하고 새 자원 예산 검토; 제한 자동 확대 없음 |
| root 충돌/손상/부분 초기화 | 기존 경로 보존 후 조사하거나 다른 새 private 경로 선택; reset/chmod 없음 |
| SQLite/Audit/예약 불명 | 기존 Recovery 승인 경로로 조정; 부재만으로 반환하지 않음 |

## Capability와 Preflight

RuntimeCapability는 SUPPORTED/UNSUPPORTED/UNKNOWN/NOT_TESTED를 구분한다.
설정된 rootless/remap은 SUPPORTED일 수 있으나 별도 namespace는 이번 경로에서
NOT_TESTED다. Kernel userns 허용과 실제 UID mapping 검증도 구분한다.
현재 Runtime adapter는 별도 User Namespace를 attestation하지 못하므로 strict 기본
실행은 BLOCKED다. 기존 공유 namespace Trial은 정책/해시/만료/횟수를 고정한 별도
승인 대상으로만 검토한다. rootless 설치나 daemon 설정 변경은 하지 않는다.

`aah preflight --review FILE --approved-sha256 SHA`는 review/구현/profile/Agent/Spec,
기존 policy binding(자원·만료·Target·Identity), 명령, Output Root, SQLite/Audit/예약,
소스 배포와 도구 정보를 검사한다. SHA 입력만으로 권한이 발급되지 않는다.
현재 기본 live capability가 미검증이므로 BLOCKED이며, READY/APPROVED를 출력하지 않는다.
기존 execute_review/Host/Runtime는 실행 시 자체 검증을 다시 수행한다.
Preflight는 DB 변경·Manager resume·예약 반환·컨테이너 조회를 하지 않는다.
후보의 별도 측정 비교·승인 경계는 기존 Candidate Planner/실행 검토를 사용한다.

## Fixture와 후속 승인

`tests/fixtures/personal_namespace_probe.py`는 별도 승인된 컨테이너에서만 실행할
관측 프로그램이다. UID/GID map, namespace, cgroup CPU/RAM/PID, status의
NoNewPrivs/Capabilities/Seccomp, network interface와 root write errno를 기록한다.
호스트 관측과 비교해야 하며 rootless 설치 여부만으로 PASS하지 않는다.
이번에는 Fixture를 실행하지 않았다. 네트워크 연결도 시도하지 않는다.

다음 E2E 계획에는 스냅샷 manifest, Python/uv, 설치 명령, Fixture 입력/구현/이미지,
자원/횟수/시간/출력/SQLite/정리 범위를 기록한다. namespace, 깨끗한 설치,
빌드 Backend 고정 및 후보 실측 근거가 없으면 BLOCKED를 유지한다.
기존 승인이나 과거 Receipt를 새로운 실행 승인으로 재사용하지 않는다.
