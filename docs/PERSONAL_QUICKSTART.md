# Personal Quickstart

현재 우선 대상은 WSL2, RAM 16GB, GPU 없는 개인 PC다. 이는 사용자 제공 환경이며
WSL/Docker 가용량은 실행 전에 다시 확인한다. 중앙 서버 연결은 필요하지 않다.
Analyzer·Generator·Porting·Incubation·Host Manager·SQLite의 기존 공통 Core를 사용한다.

## 설치 상태와 시작

현재 HEAD만 Clone하면 미커밋 Phase 8E 이후 기능을 재현하지 못한다. 배포 후보 검토와
별도 Git 승인이 필요하다. 제품 Wheel은 Phase 9F-C-R2에서 빌드·검증됐지만,
깨끗한 CLI 설치는 아직 미검증이다.
아래 설치 명령은 배포 소스 확정 및 설치/다운로드 승인 후 사용할 목표 흐름이다.
이번 전략 변경에서 설치하거나 실행한 명령이 아니다.

```bash
git clone <승인된-배포-저장소-URL>
cd adaptive-agent-harness
uv sync --locked
```

기존 개발환경에서는 설치를 반복하지 않는다. Python 3.12와 프로젝트 의존성이 이미
준비된 경우 `.venv/bin/python -B -m adaptive_agent_harness --help`로 소스 CLI를 확인할
수 있다. 이는 제품 Wheel 설치 검증을 대신하지 않는다. Python/uv가 없거나 버전이
맞지 않으면 중단하고 해당 설치부터 별도 검토한다. 자동 다운로드는 하지 않는다.

## 로컬 분석·생성

CLI가 설치된 환경에서 다음 공개 명령을 사용한다. `init`는 새로운 `.aah`에 상태를
쓰며 기존 경로 충돌은 거부한다. 오류 시 기존 디렉터리를 지우거나 권한을 바꾸지 말고
내용을 확인한 뒤 새로운 `--root`를 선택한다. 같은 root를 이후 명령에도 전달한다.

```bash
uv run --no-sync aah init --mode personal --cpu 1 --ram-mib 128 --max-concurrent 1
uv run --no-sync aah doctor --project .
uv run --no-sync aah agent analyze ./my-agent
uv run --no-sync aah harness generate --agent ./my-agent --target local --input preparation.json
uv run --no-sync aah results
```

doctor 기본 동작은 읽기 전용이며 설치·컨테이너 실행을 하지 않는다. Docker 가용성
조회가 필요하면 `--probe-docker`, uv 버전 조회에는 `--probe-tools`를 명시한다.
기본 격리가 미검증이면 doctor의 BLOCKED가 예상되며 이를 정상 실행으로 해석하지 않는다.

`preparation.json`은 `contracts.operating.AgentPreparation` 계약이다. `request`에는
확인한 고정 이미지, 실행 argv, source_files의 정확한 SHA-256, 자원·보안·설치 방식이
필요하다. 데이터 요구는 `requirements`에 명시한다. 상세 계약은
[Phase 8E 입력 명세](PHASE8E_DUAL_MODE.md#명령과-입력)를 따른다.
이미지·진입점·의존성을 추측해 채우지 않는다. 생성은 파일·Registry를 기록하지만
Agent를 실행하거나 Docker 이미지를 빌드하지 않는다.

## 실제 부화와 결과

BaselinePlan의 Workload·품질 기준, 이미지/도구 해시를 먼저 확정한다. 기존 `incubate`
명령의 `--baseline-plan`, `--docker-sha256`, `--image-id`로 실행 검토 자료를 만든다.
계획이 BLOCKED이면 실행하지 않는다. 다음 명령은 정확한 검토 파일 SHA가 별도로
승인되고 정책·만료·입력·횟수·자원·출력 경로가 모두 일치할 때만 사용한다.

```bash
uv run --no-sync aah incubate --review <승인된-review.json> --approved-sha256 <승인-SHA256> --execute-approved
uv run --no-sync aah incubation results
uv run --no-sync aah optimization list --root .aah
```

기존 `incubation candidates`는 저장된 실측 Run ID와 등록 정보·정책을 받아 Planner로
새 후보 검토 자료를 만든다. 후보 실행에는 새 승인이 필요하다. 동일 입력/Workload/소스,
측정 조건·출력 품질을 확인하고 근거가 부족하면 HOLD/Baseline 유지다. 종료가 확인되기
전에는 예약을 반환하지 않는다. 과거 Phase 8C/8D Receipt는 새 E2E 실행 증거가 아니다.

## 최소 설치·실행 준비 순서

1. 검증된 Backend 5개를 로컬에서 재해시해 재사용한다. Hatchling 1.27.0,
   packaging 26.3, pathspec 0.12.1, pluggy 1.6.0, trove-classifiers 2026.9.21.13이며
   합계 271,711 bytes다. 로컬 경로는
   `artifacts/phase8f-r1-release-20261019/backend-acquisition-once/receipt.json`에 있다.
   Git 배포에 Wheel이나 개인 절대 경로를 포함하지 않는다. 새 사용자 머신의 확보는 별도 승인이다.
2. 새 소스 스냅샷·pyproject·build lock·도구/Runtime 해시를 고정한다. `.gitkeep`는
   Wheel에서 제외하고 실제 생성된 파일 목록·METADATA·Entry Point를 검사한다.
3. 별도 승인으로 제품 Wheel **1개**를 오프라인 빌드하고, 독립 staging venv에 CLI를
   설치·검증한다. Backend와 제품 runtime 의존성을 구분한다. 기존 SOC/ML 또는 사용자
   site-packages는 참조하지 않는다. 필요한 runtime Wheel 누락 시 추가 승인을 준비한다.
4. 초기 제안 예산은 순차 1작업, CPU 1, RAM 512MiB, PID 16, 180초, 디스크 1GiB다.
   이는 승인이나 실측 필요량이 아니다. Runtime 복사·설치 크기를 산정해 정확한 검토
   자료에서 확정한다. 부족하면 중단하며 자동 증액하지 않는다.
5. 새 승인에서 경량 Agent Baseline→후보→SQLite 조회를 검증한다. 입력과 실행 횟수를
   먼저 고정하고 실패 시 재시도 없이 기록·정리한다. 개인 E2E 성공 전까지
   PERSONAL_E2E_VERIFIED를 부여하지 않는다.

## 격리와 서버 검증의 구분

기본 `require_separate_user_namespace=true`를 유지한다. 이를 증명하지 못하면 기본
Runtime 실행은 BLOCKED다. 서버급 User Namespace 심층 검증은
DEFERRED_SERVER_VALIDATION이지만, 개인 실행의 최소 격리 검사는 연기하지 않는다.
기존에 지원하는 제한적 Trial만 정확한 범위의 새 승인을 통해 검토할 수 있다.
공유 namespace 예제 설정을 복사하는 것만으로 승인되지 않으며 새 예외를 만들지 않는다.
소형 Fixture도 이번 작업에서는 실행하지 않는다.

대형 SOC 설치·추론, 서버 부하·장시간 다중 Harness, 심층 격리, 전체 대규모 회귀는
서버 검증 단계다. 서버 코드·계약·테스트는 유지한다. 로컬은 변경 모듈과 연결된
승인·해시·경로·예약·복구 경계 테스트, Ruff, diff 검사를 우선한다.
Phase 6A SOC 설치 BLOCKED / INCONCLUSIVE는 유지한다.

## 선택적 대화형 CLI

`uv run --no-sync aah chat --project /absolute/my-agent --output /absolute/private-chat`로 로컬 Tool과 승인 UI를 사용할 수 있다. 기본 API 호출은 차단된다. 설정·Preparation·재개·Provider별 제약은 [Phase 9A 안내](PHASE9A_INTERACTIVE_CLI.md)를 따른다. 실제 API와 Docker 실행 검증은 별도 승인 단계다.

OpenRouter 기본 후보와 오프라인 설정 예시는 [Phase 9B-R2](PHASE9B_R2_OPENROUTER.md)를 참고한다. `openrouter/free`는 탐색 라우터이며 고정 모델 실행 승인이 아니다.

JSON 없는 로컬 준비는 [Phase 9D](PHASE9D_GUIDED_PREPARATION.md)의 `/preparation`, `/questions`, `/answer`, `/review`, `/confirm`, `/back`, `/cancel`, `/resume`을 사용한다. 이미지·권한을 자동 추측하지 않으며 외부 Binding이 필요한 Agent는 차단될 수 있다.

[Phase 9E](PHASE9E_NATURAL_PREPARATION.md)의 `/interpret`, `/proposals`, `/accept`, `/edit`, `/dismiss`로 자연어 설정 후보를 검토할 수 있다. LLM 후보만으로 Draft를 바꾸지 않으며 API 설정·무료 조건·CONNECT 승인이 없으면 `/answer`로 돌아간다. 실제 API와 Personal E2E는 미검증이다.

## Personal 설치와 관리형 보안 경계

[Phase 9F-D-R4 설치 안내](PHASE9F_D_R4_PERSONAL_INSTALL.md)를 따른다. 일반 Personal 설치는
사용자가 검토한 정확한 Wheel을 새 venv에 설치하는 작업이며 Namespace Sandbox가 아니다.
관리형 Credential/Namespace 정책과 외부 Agent 실행 승인은 별개로 유지한다. 현재는
계획·검토·Mock만 구현/검증됐으며, 실제 설치는 새 승인 후 진행한다. 공개 dist Wheel이나
Release URL은 확인되지 않았다. 현재 HEAD Clone만으로 최신 aah를 설치할 수 있다고 주장하지 않는다.

## 명시적 승인 후 Personal 실행 (Phase 9F-D-R5)

[Personal 실행기](PHASE9F_D_R5_PERSONAL_EXECUTOR.md)가 추가됐다. 고정 계획·별도 승인 파일·
승인 SHA를 받는 소스 진입점은 `examples/execute_personal_cli_install.py`다. 이번 개발에서는
Mock만 검증했으며 실제 설치는 수행하지 않았다. 새 검토 SHA 승인 전 명령을 실행하지 않는다.
일반 venv 설치와 관리형 Sandbox/외부 Agent 권한은 계속 분리한다.

## Phase 9F-F: 대화형 계획 → 미리보기 → 저장

최신 작업 트리에서는 [Phase 9F-F 안내](PHASE9F_F_CONVERSATIONAL.md)의
자연어 후보 → 사용자 확인 → 기존 Core 계획 → `/preview` → `/save` 흐름을 사용할 수 있다.
`/preview`는 API 없이 로컬 Tool 승인을 거쳐 Diff·SHA를 보여주고,
`/save`는 별도 PACKAGE 승인 후 새 경로에만 저장한다.
실제 OpenAI 후속 요청은 매번 CONNECT 승인이 필요하다.
기존 합성 Live 성공과 이번 Mock E2E를 통합 Live 성공으로 해석하지 않는다.
이번 변경은 소스 CLI 기준이며 기존 설치 환경·제품 Wheel을 업데이트하지 않았다.

## Phase 10C-R2-R1 — Personal Laya uv

[Personal Laya 경로](PHASE10C_R2_R1_PERSONAL_LAYA.md)는 전용 `environments/laya/uv.lock`과 루트 `.venv-laya`, 승인된 단일 CPU subprocess를 사용한다. Docker/수동 Wheel 완비/관리형 설치는 Personal 선행 조건이 아니다. 기존 AAH `.venv`/루트 Lock, 관리형 Worker와 외부 Agent Runtime 정책은 유지한다. uv 해결·Mock 성공과 실제 설치/import/모델 추론을 구분하며 설치·모델 확보·첫 추론은 각각 별도 승인 대상이다. 설치 명령과 현재 차단 조건은 [전용 uv 프로젝트](../environments/laya/README.md)를 따른다.

기본 `PERSONAL_LOCAL` 모드는 sudo/cgroup 위임 없이 실행하며, 가용 메모리 사전 검사와 프로세스 트리 RSS+Swap 관측·임계치 초과 종료를 제공한다. 이는 커널 강제나 보안 Sandbox가 아니다. `PERSONAL_ENFORCED`는 기존 cgroup v2 경로를 선택적으로 유지하고 위임 없이는 차단한다. 두 모드 간 자동 fallback은 없으며, 모드·자원·구현 해시에 맞는 새 TOOL 승인이 필요하다. 관리자 cgroup Fixture 승인을 실제 Laya 추론 승인으로 사용할 수 없다. 실제 모델 추론은 아직 미검증이다.
