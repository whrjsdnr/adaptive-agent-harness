# Phase 8E — Personal / Server 공통 플랫폼

현재 개발 순서와 설치 제한은 [Personal Quickstart](PERSONAL_QUICKSTART.md)를 따른다. 아래 Phase 8E 구현 기록은 보존하며, 서버 검증은 DEFERRED_SERVER_VALIDATION으로 분리한다.

## 범위와 현재 판정

Personal과 Server는 `IntegratedHarnessPlatform`, Host FIFO, HostBaselineRunner,
IncubationEngine, PortingManager, SQLiteHarnessStateStore를 공유한다. 별도 엔진은 없다.
새 경로의 실제 Docker·설치·Agent 실행은 수행하지 않았다. Phase 8D-R1의 단일 실제 복구
성공은 이전 구현의 좁은 증거이며 새 bootstrap부터 부화까지의 증거로 승계하지 않는다.
Phase 6A는 설치 BLOCKED / INCONCLUSIVE다.

## 설치와 시작

Python 3.12 Linux/WSL2에서 저장소의 기존 pyproject/uv.lock을 사용한다.
다음 `uv sync --locked`은 사용자가 별도로 승인한 다운로드/설치 환경에서 수행한다.
이번 개발에서 clone, sync, wheel 설치를 실행한 것은 아니다.

```bash
uv sync --locked
uv run --no-sync aah init --mode personal
uv run --no-sync aah doctor
uv run --no-sync aah agent analyze ./my-agent
uv run --no-sync aah harness generate --agent ./my-agent --target local --input preparation.json
uv run --no-sync aah harness list --root .aah
uv run --no-sync aah results
```

init는 기존 부모 아래 `.aah`를 0700으로 배타 생성하고 artifacts/results/SQLite/profile을
준비한다. 부모 자동 생성·기존 경로 덮어쓰기·chmod는 하지 않는다. 중간 실패는 경로를
보존해 재초기화를 차단한다. Python/OS/공간/경로를 검사한다. 자원 설정은 예약 예산이며
그만큼의 물리적 유휴 자원이 확보됐다는 뜻이 아니다. 실행 시 가용량을 다시 검사한다.

`--root /absolute/path`로 별도 위치를 사용한다. 프로필은 모드·Core 설정·Backend·보고·복구
정책을 포함하며 Credential을 담지 않는다. 기본 별도 User Namespace 요구는 true다.
기존 Runtime이 이를 증명하지 못하므로 기본 실행 계획은 BLOCKED다. 무격리 Native로
자동 전환하지 않는다. `init --configuration core.json`은 명시적인 Core 설정 입력이며
실행 승인이 아니다. 기존 한정 공유 namespace Trial 설정은 별도로 검토해야 한다.
프로필이 바뀌면 review 지문이 달라진다. 모드 전환/DB 이전/실행 중 이동 명령은 없다.

Server 예:

```bash
uv run --no-sync aah init --mode server --root /private/existing-parent/server-state \
  --cpu 4 --ram-mib 4096 --max-concurrent 2
uv run --no-sync aah host resources --root /private/existing-parent/server-state
uv run --no-sync aah security reports --root /private/existing-parent/server-state
uv run --no-sync aah audit list --root /private/existing-parent/server-state
uv run --no-sync aah runtime status --root /private/existing-parent/server-state
```

OS 로컬 사용자 경계만 제공한다. 원격 인증·다중 서버·역할별 인증 서비스는 구현하지 않는다.
로컬 승인 주체는 OS UID 참조, 실행 주체는 기존 Container security UID/GID로 구분한다.
이 구분을 서버의 운영 인증 완료로 해석하지 않는다.

## 명령과 입력

기존 `aah platform ...`, `--db` 조회 API를 유지한다. `runtime status`는 기존 runtime list의
별칭이다. root가 제공되면 프로필/DB 정합성을 검사하고 같은 읽기 전용 조회를 사용한다.

- `init`: 로컬 상태 생성; Agent 실행 없음.
- `doctor`: 기본 로컬 파일/Host Probe만 사용. `--probe-docker`를 명시하면 기존 local Unix
  daemon 읽기 전용 probe를 사용한다. 원격 daemon, 설치, 다운로드, 컨테이너 생성은 없음.
- `agent analyze SOURCE`: 기존 Analyzer의 bounded 정적 요구사항/Evidence 분석.
- `harness generate --agent SOURCE --target local --input preparation.json`: 기존 Porting
  onboarding과 Builder로 패키지 생성, Registry 저장. 실행은 없음.
- `incubate --agent SOURCE --input preparation.json`: 같은 정적 준비. `--baseline-plan PLAN
  --docker-sha256 SHA --image-id ID` 추가 시 고정 실행 검토 파일 생성.
- `incubate --review FILE --approved-sha256 SHA --execute-approved`: exact review, profile,
  구현/Interpreter/정책/명령/소스/패키지 검증 후 기존 Host Runner 실행. 명시 승인 필수.
- `incubation candidates --registration FILE --run-id UUID ... --latency-threshold SECONDS
  --docker-sha256 SHA --image-id ID`: 실제 저장 Receipt 기반 기존 Planner와 Porting을 사용해
  새 후보 review 생성. 후보는 새 SHA 승인 전 실행하지 않는다.
- `results` / `incubation results`: 기존 SQLite Benchmark 읽기 전용 조회.
- 후보 판단은 기존 `optimization list --root PATH`와 Audit 조회를 사용한다.

preparation.json은 `contracts.operating.AgentPreparation`의 JSON이다. 기존
ContainerHarnessRequest와 OperationalRequirements를 그대로 포함한다. 정확한 image digest,
entrypoint argv, source_files 해시, 설치 방식, 자원/보안 설정을 요구한다. UNKNOWN entrypoint,
임의 최신 이미지·의존성을 추측하지 않는다. 입력이 부족하면 명확히 차단한다.
기능 품질 평가용 BaselinePlan도 호출자가 명시해야 한다. 처리량/성능 수치를 만들어 넣지 않는다.

## 실제 Core 연결

`orchestration.bootstrap`:
- initialize/load_profile: 기존 SQLite/Platform 생성·조회, 기본 안전 설정.
- local_profile/doctor: 기존 TargetProfiler와 sample_admission_pool 재사용. 총 RAM/논리 CPU와
  현재 MemAvailable/cgroup/affinity 상한을 구분한다. GPU 탐지는 CUDA 사용 가능 증거가 아니다.
- generate: Analyzer → Hardware Plan → Connection Plan → Builder → Manifest → Registry.
- prepare_environment: 기존 PortingManager.prepare_offline_installation 호출. Sandbox/Runtime/
  라이브러리/Wheel manifest가 없으면 계획 불가. 실제 설치는 기존 별도 승인 Executor 책임.
- revalidate_portable: source/dependency/Runtime 요구사항 대조 및 기존 Hardware Planner 재평가.

`orchestration.personal_incubation` (이름과 달리 두 모드 공통):
- prepare_review / execute_review: 요청 상태와 승인 상태 분리; 새 private 결과 경로 한 번만 생성.
- observed_candidates / prepare_candidate_review: 기존 Receipt/비교 가능성 검증 → 병목 분석/
  Hypothesis/Planner → 기존 Porting materialize → 고유 후보/Run별 승인 자료.
- 실행은 HostBaselineRunner 및 platform.incubation_engine의 기존 평가/예산/중복/종료 경계를
  사용한다. 승인된 후보도 자동 운영 교체하지 않는다. UNKNOWN은 승격하지 않는다.
- 결과/예약/Audit는 기존 DB에 저장한다. SQLite 실패나 종료 미확인은 기존 복구 절차를
  사용하며 자동 재시도·자원 반환을 하지 않는다. 후보 review는 Baseline DB 해시도 고정한다.

## Portable Manifest

source/specification/dependency manifest/connection 지문, Python/OS/architecture/resource/security
요구사항을 포함한다. Credential/소스 절대경로/Host ID/실행 승인을 포함하지 않는다.
다른 Target에서 source·dependency·Runtime 요구사항을 재검증하고 Hardware Plan을 다시 만든다.
Data/Tool/모델 연결은 재설정해야 한다. **의존성 선언 해시는 잠금 파일 검증이 아니다.**
현재 Portable 경로의 dependency lock 상태는 UNKNOWN이며 목적지 실행은 BLOCKED를 유지한다.
호환성 검토 및 재빌드 계획까지만 제공하고 자동 설치·이동을 제공하지 않는다.

## 검증 전략와 미완료 범위

신규 `test_dual_mode.py`와 기존 CLI·Host·SQLite·Incubation 회귀를 수행한다.
소형 정적 fixture는 실행하면 예외가 발생하는 소스이며 분석/패키징 중 실행되지 않는다.
Mock 경계 검증을 실제 Agent 실행으로 보고하지 않는다.

- NOT_TESTED: clone 후 설치, 새 CLI 경로 실제 Docker Baseline/후보/Recovery, 서버 운영.
- BLOCKED: 기본 별도 User Namespace 요구를 현재 Adapter가 증명하지 못함.
- BLOCKED: 목적지 의존성 lock/ABI/Artifact 재검증 완료 전 Portable 실행.
- ENVIRONMENT_DEPENDENT: Docker/cgroup/RAM/disk/정확한 Python·Wheel 확보.
- REQUIRES_APPROVAL: 설치/다운로드/이미지 빌드/Agent·후보 실행/Tool/네트워크/종료.
- NOT_IMPLEMENTED: 원격 인증 서비스, 분산 운영, 운영 중 모드 전환, 자동 Portable 재설치.

현재 기능 구현·오프라인 검증과 PERSONAL_E2E_VERIFIED/SERVER_VERIFIED를 구분한다.
