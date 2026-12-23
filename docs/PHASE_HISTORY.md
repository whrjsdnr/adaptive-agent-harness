# Phase 이력 (구 README)

> 2026-12-23 README 개편 전 README 본문을 그대로 보존한 문서다. 각 Phase의 상세 경계는 링크된 명세를 따른다.


기존 드론·로봇 Agent와 하드웨어 요구사항을 입력받아 Harness 생성·탑재·
시뮬레이션 검증·환경 적응·포팅 준비를 지원한다. Agent·모델·맵을 생성하거나
드론을 제어하는 제품으로 확장하지 않는다.

[Phase 19 통합 TUI](PHASE19_UNIFIED_TUI.md): 대화형 터미널에서 `aah` 또는
`python -m adaptive_agent_harness`로 프로젝트 생성·Agent/Hardware 입력·Harness 준비·
승인 검토·결과 조회를 숫자 메뉴로 진행한다. 기존 CLI와 `aah chat`은 유지한다.
비대화형 조회는 `aah tui --state PATH --json`을 사용한다. 정적 준비와 실제 Live를
구분하며 Live는 정확한 SHA·유효 세션이 필요하고 ARM64 실행은 DEFERRED다.

[Phase 19-B Control Center](PHASE19B_PREMIUM_TUI.md)는 모든 화면을 터미널 안에
표시한다. 반응형 Sidebar·Activity/Task Tree·키보드 탐색·전체 폭 승인 화면을 제공한다.
`aah tui --presentation`은 민감 경로·값을 마스킹하며, `--plain`으로 기존 폼을 사용할 수 있다.

현재 주력 흐름은 [Edge Agent 통합](PHASE16_REAL_AGENT.md)이다.
Research Agent 실험은 범용 Python Agent 이력으로 보존하며 신규 개발·빌드·
Live를 중단했다. Phase 13~15 Fixture/default-world 성공은 실제 사용자 Agent·
사용자 맵·실제 엣지 장치 성공과 구분한다.

Phase 15 [사용자 Agent 등록·Harness·포팅 흐름](PHASE15_USER_ONBOARDING.md)은
`aah onboarding`과 `aah chat --incubation-state`를 연결한다. Agent·하드웨어를
명령 인자로 등록하고 기존 Generator/Porting/SQLite를 재사용한다. 정적 준비와
사용자 Agent·맵·장치 Live 증거를 구분하며 Benchmark는 선택 사항이다.

Phase 14 [Agent 부화·시뮬레이션 연결](PHASE14_SIMULATION_INCUBATION.md)은 기존
Core/Maps/Harness/Porting/비교기/SQLite/TUI를 연결한다. `aah simulation prepare`
는 정적 검토와 새 실행 범위를 준비하며, `aah chat --simulation-state PATH`는
8개 읽기 전용 명령으로 조회한다. 사용자 Agent·맵, Fixture/default, 이전 Runtime
성공과 새 Live·Benchmark·적응을 구분하며 새 실행은 별도 유효한 승인이 필요하다.

Phase 8C는 [실측 최적화 준비 명세](PHASE8C_INCUBATION.md)를 따른다. 기존 Host/FIFO/Runner/Incubation/Evaluator를 재사용하며 새 고정 작업 Baseline 승인 후 실측 근거로 후보를 계획한다. Baseline과 후보는 별도 정확한 SHA 승인 대상이며, 현재 새 실행은 0회다. CPU 최종량·수명 RAM peak가 UNKNOWN이면 strict 평가 HOLD를 유지한다. Phase 6A BLOCKED/INCONCLUSIVE와 기존 기록을 보존한다.

Phase 8B [통합 실행 경로](PHASE8B_INTEGRATION.md)는 기존 Analyzer/Porting/Builder → Host FIFO → 실제 Runtime → Receipt/Benchmark → 기존 후보 평가 → SQLite/중앙 조회를 연결한다. 승인된 소형 Agent Docker 9건은 검증됐으며 임의 Agent·실제 최적화·서버 인수와 구분한다. `aah platform`의 명시적 변경·실행 명령은 기존 읽기 전용 CLI와 분리하며, 정적 생성·Mock·보고 수신이 실행 권한이나 운영 채택으로 이어지지 않는다. Phase 6A는 BLOCKED/INCONCLUSIVE다.

Phase 8A [실제 Agent 실행 기반](PHASE8A_REAL_EXECUTION.md)은 기존 패키지·Baseline Runner와 Host FIFO의 실제 Runtime Handle 연결을 추가한다. 당시 승인된 소형 Python Fixture Docker 6개 시나리오가 통과했다. 이 증거는 Phase 8A 범위이며, 변경된 Phase 8B 경로는 새 승인과 실제 검증이 필요하다. SOC 설치 BLOCKED / Phase 6A INCONCLUSIVE는 유지한다.

Phase 7L의 [로컬 관리 CLI](PHASE7L_LOCAL_CLI.md)는 `./aah status --db /absolute/private/central.sqlite` 등 7개 읽기 전용 명령과 `--json`을 제공한다. 기존 중앙 조회·SQLite 검증을 재사용하고 DB 생성/복원/변경은 하지 않는다. writer 소유 중에는 즉시 BUSY이며 기록 시각의 Mock 상태와 현재 생존 UNKNOWN을 구분한다. 실제 SOC·서버 인수 및 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7J는 기존 Host FIFO·Collector·SQLite를 재사용해 단일 Host의 Harness Registry·중앙 Python 조회·Harness별 위험/신선도 집계를 추가했다. [중앙 관리 명세](PHASE7J_CENTRAL_MANAGEMENT.md)의 Mock/공유 예약·종료 미확인 보존 경계를 따른다. 실제 서버·SOC·분산 통신 검증이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7I는 기존 Host/FIFO·보고·MockWorkflow에 선택적 SQLite 저장·재시작 복원·명시적 전달 조정을 추가했다. [영속 상태·복원 명세](PHASE7I_PERSISTENT_RECOVERY.md)의 단일 소유자/Mock 범위를 따른다. 활성 Run은 UNKNOWN과 예약을 보존하고 자동 재실행하지 않는다. Audit 체인 검사는 로컬 저장 무결성에 한하며 실제 SOC Audit 인증을 의미하지 않는다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7H는 기존 IncubationEngine·가설/후보 계획·비교 정책을 명시적 SIMULATED 경로로 재사용하고, 선택 결과를 Phase 7G Porting/FIFO/보안 보고까지 연결했다. [Phase 7H 명세](PHASE7H_MOCK_OPTIMIZATION.md)의 예산·원본 보호·새 요청 검토를 따른다. MOCK_ACCEPTED는 실제 ACCEPTED/실행 승인이 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7G는 기존 분석·Hardware/Porting 계획·FIFO·Mock SOC·중앙 주기 수신을 하나의 호출자 구동 Mock 워크플로로 연결했다. [Phase 7G 명세](PHASE7G_MOCK_E2E.md)의 단계별 지문·고정 Fixture·가상 Clock·실패/정리 경계를 따른다. Mock 완료도 실제 실행 승인이나 VERIFIED가 아니며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7F는 기존 SOC 보고 검증을 재사용해 가상 Clock 기반 주기 수집·로컬 Envelope/Ack/Nack·중복/누락·제한된 재전송·메모리 Audit와 Host 조회를 연결했다. [Phase 7F 명세](PHASE7F_CENTRAL_REPORTING.md)의 Mock/단일 프로세스 범위다. 보고 실패·STALE·불명 전달은 Agent 실행이나 자원 반환을 유발하지 않으며 실제 인증 통신·영속 보관은 미검증이다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7E는 SOC Runtime Adapter Port·SecurityReport 계약·제한된 메모리 수신함과 Host FIFO 조회 연결을 구현했다. Mock/SIMULATED와 실제 관측을 구분하며 보고서가 실행 승인·보안 판정·자원 반환을 수행하지 않는다. [Phase 7E 명세](PHASE7E_SOC_REPORTS.md)의 읽기 전용/Mock 범위를 따른다. 실제 SOC 연결은 미검증이며 Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE를 유지한다.

Phase 7D는 기존 HostHarnessManager에 단일 호스트 FIFO·공유 자원 예약·취소·상태 전이를 추가했다. 가용량 UNKNOWN과 종료 미확인 예약을 보존하고, 승인된 handle 경계와 기존 API를 유지한다. [Phase 7D 명세](PHASE7D_HOST_FIFO.md)의 메모리/Mock 범위를 따른다. 실제 SOC/서버 실행 검증이 아니며 Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7C는 기존 Porting 연결 계획에 8종 Connection Contract·명시 binding·지문 검증·환경 차이 비교와 메모리 기반 Mock 검증을 추가했다. 인증/스키마/필수 여부의 UNKNOWN을 보존하며 Mock 성공은 실제 연결·권한·승인이 아니다. [Phase 7C 명세](PHASE7C_CONNECTIONS.md)를 따른다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE와 기존 API·기록을 유지한다.

Phase 7B는 기존 Compatibility·Harness·Candidate Planner·Porting Manager를 확장하여 Evidence/Target 지문에 결합된 정적 Hardware 후보·적응 검토·연결 계획을 제공한다. UNKNOWN·자원 부족을 보존하고 실행/권한/성능 개선을 자동 승인하지 않는다. [Phase 7B 명세](PHASE7B_HARDWARE_PLANNING.md)와 실행 검증의 구분을 따른다. Phase 6A BLOCKED/INCONCLUSIVE는 유지한다.

Phase 7A는 선택적인 `AgentAnalyzer.analyze(..., include_requirement_analysis=True)`와 source-bound 공통 요구사항 보고서, Harness/Porting/Planner 조회·검토 연결을 구현했다. 정적 구문·추정·명시 선언·UNKNOWN을 구분하며 실행/필수 자원·연결 권한으로 승격하지 않는다. 기본 API/legacy JSON·소스 지문은 유지한다. [Phase 7A 명세](PHASE7A_REQUIREMENTS.md)를 따른다. Phase 6A 설치 BLOCKED/INCONCLUSIVE와 기존 기록은 유지한다.

기존 AI Agent와 목표 하드웨어 프로파일을 분석하여 적합한 Container Harness를 생성하고, 실제 실행과 벤치마크를 반복해 Agent별 최적화 구성을 탐색하는 적응형 부화장 플랫폼이다.

**현재 개발 전략: Personal 실사용 우선.** WSL2/RAM 16GB/GPU 없음에서 기존 공통 Core로 분석·Harness 생성·승인된 경량 부화·최적화·SQLite 조회를 연결한다. [Personal Quickstart](PERSONAL_QUICKSTART.md), [개발 계획](DEVELOPMENT_PLAN.md), [완료 기준](ACCEPTANCE_CRITERIA.md)을 따른다. 서버 대규모 설치·장시간 부하·심층 격리 검증은 DEFERRED_SERVER_VALIDATION이며 기본 보안 조건은 유지한다.

## 현재 구현과 검증 범위

| 영역 | 구현 상태 | 검증 범위와 한계 |
| --- | --- | --- |
| 분석·Harness·실험 | 정적 Agent/데이터 분석, Host/Target 구분, Harness 생성, 로컬 Pipeline/Replay, Baseline·후보 계획/실행/비교·제한 반복 구현 | Phase 7H 적응 루프 Mock 통합 및 과거 reference Docker 실측; 실제 SOC 성능 개선 증거는 아님 |
| Porting·SOC 준비 | 의존성/배포본/환경 계획, SOC 정적 분석·모델 무결성·동등성 계약, Secure Build/Offline Installer·35+4 배치 구현 | Wheel 39개 무결성 확인, 그래프 SATISFIABLE; 설치 정책 통과는 35개 배포본. 실제 SOC 설치/ABI/import/추론/동등성은 미검증 |
| Host Manager | 단일 호스트 FIFO·시작/종료/조회·취소, CPU/RAM·동시성 예약, 종료 확인 후 반환 | 주입된 Mock handle 단위 검증. 영속/다중 프로세스 조정·실제 서버 자원/동시 실행 실측은 후속 |
| 보안 보고·Mock 전체 흐름 | Phase 7E SOC Port/계약·Phase 7F 주기 수신/Audit와 Phase 7G 전체 Mock 흐름 | 분석→Hardware/Porting→FIFO→보고→종료의 가상 Clock/Mock 통합 검증. 실제 SOC·인증 transport·영속 보관은 후속 |

**Phase 6A: 설치 BLOCKED / 전체 INCONCLUSIVE.** 기존 실행 준비 회귀 기록은 일반 pytest **716 passed / 34 skipped**, 별도 소형 Docker 설치 Fixture **5 passed**다. 이는 이전 실행 기록이며 이번 문서 변경의 새 실측 결과가 아니다. [설치 실행 준비](PHASE6A_EXECUTION_READINESS.md)와 [결과 기록](../artifacts/phase6a-execution-readiness-20261016/completion-report.json) (로컬 전용, 저장소 미포함)을 참고한다. Credential 후보는 미승인, pydantic은 UNKNOWN, Setuptools의 과거 명시적 Hook PASS는 최종 자연 시작 검증이 아니다. 현 호스트의 약 7.63GiB RAM은 기존 8GiB 설치 계획을 수용하지 못한다. 영속 staging의 quota/권한/정리/export도 미검증이다.

## 목표와 범위

로컬에서는 기능 구현과 실패 경계를 빠르게 검증한다. SOC 39개 Wheel 설치, Python 3.12.14 Native/Container 동등성, Quality·Edge·DNS 실제 추론, 다중 Harness 동시 실행·CPU/RAM·장시간 안정성·하드웨어별 성능은 향후 서버에서 별도 승인과 증거로 검증한다. 미검증 결과를 VERIFIED로 표시하지 않는다. 서버 이전은 보안 정책 완화나 기존 BLOCKED/INCONCLUSIVE 해제 근거가 아니다.

[독립 환경](PHASE6A_ENVIRONMENTS.md), [의존성](PHASE6A_DEPENDENCIES.md), [호환성 탐색](PHASE6A_COMPATIBILITY.md), [하드웨어별 배포본](PHASE6A_HARDWARE_DEPENDENCIES.md), [SOC 이력](PHASE6A_REAL_SOC.md)은 단계별 과거 근거를 보존한다. 과거 57개 전체 환경 조사와 현재 39개 CPU 중심 정적 후보를 구분하며, 확보된 파일을 다시 누락 상태로 해석하지 않는다. 새 계획은 설치·실행 권한을 부여하지 않는다.

사용자가 제공한 Agent → Agent·하드웨어 분석 → 기준 Harness → 실제 실행·벤치마크 → 근거 있는 후보 생성 → 재실행·비교 → 검증된 구성 보존의 흐름을 구현한다.

Harness를 먼저 개선하고, Agent 코드 변경은 명시적 승인·테스트·롤백을 갖춘 최후 수단으로 취급한다. Agent 유형별 고정 처방은 사용하지 않는다. Scheduler는 단일 호스트 최소 기능, 보안 하부 Agent는 연동 인터페이스, Hardware Porting Lite는 호환성 분석과 패키지 생성까지 다룬다. 에뮬레이션·VM 실행·실제 드론 배포는 후속 범위다.

## 문서

| 문서 | 내용 |
| --- | --- |
| [AGENTS.md](../AGENTS.md) | 개발 규칙과 변경 원칙 |
| [PROJECT_SPEC.md](PROJECT_SPEC.md) | 기능 요구사항, 범위, 데이터·실행 조건 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 모듈 책임, 계약, 의존성과 실행 흐름 |
| [LOCAL_FEATURE_FIRST.md](LOCAL_FEATURE_FIRST.md) | 현재 로컬 우선순위, 구현/검증 상태와 서버 인수 분리 |
| [DEVELOPMENT_PLAN.md](DEVELOPMENT_PLAN.md) | 로컬 구현 순서·종료 조건과 과거 10영업일 참고 계획 |
| [ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md) | 현재 단계 및 후속 MVP의 완료 기준 |
| [PHASE5_FOUNDATION.md](PHASE5_FOUNDATION.md) | 로컬 데이터 API·보안·측정·비교·Simulator 경계 |
| [PHASE5_INCUBATION.md](PHASE5_INCUBATION.md) | 후보 승인·Patch·실제 실행·평가·반복·Porting 경계 |
| [PHASE6A_REAL_SOC.md](PHASE6A_REAL_SOC.md) | 실제 SOC 요구사항·검토용 패키지·환경 차단·미완료 조건 |

## 기본 구조

```text
.
├── AGENTS.md
├── README.md
├── pyproject.toml
├── uv.lock
├── .python-version
├── .gitignore
├── .dockerignore
├── docs/
│   ├── PROJECT_SPEC.md
│   ├── ARCHITECTURE.md
│   ├── DEVELOPMENT_PLAN.md
│   └── ACCEPTANCE_CRITERIA.md
├── src/adaptive_agent_harness/
│   ├── __init__.py
│   ├── contracts/     # base.py, profiles.py, incubation.py, harness.py, __init__.py
│   ├── analyzer/      # agent.py, host.py, compatibility.py, __init__.py
│   ├── harness/       # generator.py, builder.py, _utils.py, __init__.py
│   ├── runtime/
│   ├── benchmark/
│   ├── optimizer/
│   ├── scheduler/
│   ├── security/
│   ├── porting/
│   ├── approvals/
│   ├── storage/
│   └── orchestration/
├── tests/            # conftest.py, 계약·분석·명세 생성·패키징 단위 테스트
├── examples/{agent_manifests,hardware_profiles}/
├── docker/templates/
└── artifacts/
```

나머지 예약 디렉터리와 기존 `.gitkeep`은 유지한다. `artifacts/`는 Git에서 제외하는 실행 산출물 위치다. `tests/fixtures/reference_agent`는 실행 파이프라인 검증용이며 사용자 Agent 인수를 대체하지 않는다. 플랫폼이 Agent를 생성하는 기능은 없다.

## 과거에 확인한 환경과 기술 선택

2026-10-14에 프로젝트 전용 환경에서 확인했다. 초기 환경 관찰은 [이전 검증 기록](ACCEPTANCE_CRITERIA.md)에 보존했다.

| 항목 | 확인 결과 | 판단 |
| --- | --- | --- |
| 호스트 | Linux x86_64 | 사용자 목표 하드웨어와 별도 |
| Python | `.venv/bin/python`, 3.12.14 | 다른 프로젝트 가상환경 사용 없음 |
| Pydantic | 2.14.1 | JSON·경계 검증 테스트 통과 |
| packaging | 26.3 | PEP 508 의존성·Python 버전 제약 파싱 |
| pytest | 9.1.1 | Docker 포함 전체 328개 통과; 실패·skip 없음 |
| Ruff | 0.16.10 | lint·format 검사 통과 |
| uv | 0.12.8 | 의존성 설치·잠금 관리 |
| Docker | CLI/Engine 29.1.3, Compose 2.40.3, cgroup v2 | docker 그룹 적용 후 hello-world 및 reference fixture 통합 테스트 8개 통과 |
| Git | `main`, `origin/main` | GitHub 연결 완료 |

`pyproject.toml`은 허용 버전 범위, `uv.lock`은 해결된 버전을 관리한다. 호환성 검증은 위 설치 버전에 해당하며 전체 허용 범위를 검증한 것은 아니다. 빌드 백엔드는 Hatchling이다.

공식 참고 자료: [Pydantic 설치](https://pydantic.dev/docs/validation/latest/get-started/install/), [pytest 시작하기](https://docs.pytest.org/en/stable/getting-started.html), [Ruff 설정](https://docs.astral.sh/ruff/settings/), [uv Python 관리](https://docs.astral.sh/uv/guides/install-python/), [Docker Engine 설치](https://docs.docker.com/engine/install/). Docker 설치 방식과 GPU 런타임 지원은 실제 실행 호스트에서 결정한다.

## 개발 환경 준비와 실행 방법

프로젝트 디렉터리에서 다음 명령을 사용한다. 첫 설치에는 네트워크 또는 충분한 캐시가 필요하다. 다른 가상환경을 활성화한 경우 `VIRTUAL_ENV`를 제거하고 프로젝트 `.venv`를 사용한다.

```bash
# 현재 프로젝트 디렉터리에서 실행
env -u VIRTUAL_ENV UV_CACHE_DIR=.cache/uv uv sync --locked --python 3.12
.venv/bin/python --version
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest -q
```

`uv sync --locked`는 잠금 파일을 변경하지 않고 프로젝트 `.venv`를 구성한다. 캐시가 충분하면 `--offline`을 추가할 수 있다. 단위 테스트는 외부 명령과 소켓 연결을 차단한다. 아래 실제 Docker 명령은 기본 개발 루프 밖의 명시적 선택이며 다운로드/build가 필요한 경우 별도 승인 범위를 확인한다. 실제 통합 테스트는 `.venv/bin/pytest --run-docker -q tests/integration`으로 명시적으로 허용하며 Docker 접근 실패는 오류로 보고한다. 플랫폼 실행 CLI는 아직 없다.

전체 Docker 회귀는 `.venv/bin/pytest --run-docker -q`로 실행한다. 기존 세션에 docker 그룹이 반영되지 않았다면 이미 등록된 그룹을 `sg docker -c '.venv/bin/pytest --run-docker -q'`로 적용할 수 있다. 소켓 권한이나 시스템 설정을 변경하지 않는다. 긴 작업 경로에서는 Unix socket 테스트의 임시 경로에 짧은 `/tmp` 경로를 사용한다.

## Python API 사용

```python
from adaptive_agent_harness.analyzer import AgentAnalyzer, CompatibilityEngine, TargetProfiler
from adaptive_agent_harness.contracts import ResourceLimits, TargetProfile

agent = AgentAnalyzer().analyze("/path/to/existing-agent")
host = TargetProfiler().profile_host()
target = TargetProfile.simulate_resources(
    host, ResourceLimits(cpu_cores=2, ram_bytes=2 * 1024**3), "limited host"
)
report = CompatibilityEngine().assess(agent, target)
print(report.model_dump_json(indent=2))
```

`simulate_resources`는 제한을 표현할 뿐 적용하거나 하드웨어를 에뮬레이션하지 않는다. 물리 목표는 별도의 `TargetProfile` JSON으로 입력한다. 누락 정보는 `UNKNOWN`이며 현재 호스트 정보로 자동 대체하지 않는다. Agent의 확인된 요구사항은 `analyze(..., operational_requirements=...)`로 제공할 수 있다.

동일 Agent의 재분석은 저장한 `agent_id`를 `analyze(..., agent_id=...)`로 전달하여 정체성을 유지하고 소스 지문의 변화를 별도 버전으로 추적한다.

Agent Analyzer는 pyproject의 정적 메타데이터·PEP 508 의존성·requirements include와 Python AST의 진입점·환경변수 접근·CLI 옵션 선언을 읽는다. 동적 메타데이터·선택 의존성·pip 옵션·동적 변수명·실제 환경변수 필수 여부는 미확인이다. 분석 중 `.env`·개인 설정·가상환경을 제외하고 symlink·경로 탈출을 거절한다. 지문은 **분석 파일 범위**이며 전체 저장소 백업이 아니다.

호스트 RAM은 OS가 보고하는 총 용량, CPU는 논리 코어 수다. PCI display controller는 GPU 존재의 관측 근거일 뿐 CUDA·드라이버·컴퓨팅 성능을 보증하지 않는다. Docker 접근 검사는 로컬 Unix 소켓에 한정하고, 성공하더라도 컨테이너 실행 지원은 미검증으로 남긴다.

Compatibility Engine의 `FIT`는 알려진 정적 요구사항의 일치를 뜻한다. 의존성 설치·ABI·실제 Agent 실행·성능은 별도 검증이 필요하다. 판정 우선순위는 `UNSUPPORTED > UNKNOWN > ADAPT_REQUIRED > FIT`이며 각 항목의 근거와 미확인 이유를 반환한다. 의존성이 있으면 설치 가능성은 `UNKNOWN`이다.

Incubation 계약은 실측·추정, 예상 효과·검증 결과, Harness·Data Pipeline·Agent 설정/코드 변경과 반복 단계를 기록한다. Phase 5A~5B는 별도 비교·병목 가설·계획 API를 제공하며 품질 저하·미검증 결과의 채택을 거부한다. Phase 5C~5D는 별도 승인 계약으로 제한 후보 생성·실행·실측 평가·반복을 제공한다. 승인 UI·Agent 코드 patch/rollback·운영 자동 배포는 없다. [후보 실행 안내](PHASE5_INCUBATION.md)를 따른다.

## Phase 3: 명세와 Container Package 생성

기존 HarnessSpecification v1.0을 유지하고, 상속한 ContainerHarnessSpecification v1.1을 사용한다. 새 버전에는 이미지·목표 플랫폼·작업 디렉터리·자원 제한·파일/네트워크 정책·소스 allowlist·미확인 항목·입력 지문을 포함한다. v1.1 JSON은 v1.1 클래스로 읽어야 한다. Agent 유형별 템플릿이나 기본 이미지 선택 정책은 없다.

다음 예시의 `agent`, `target`, `host`, `report`는 앞에서 분석하거나 사용자가 제공한 프로파일이다. 실제 명령과 이미지 정보를 명시적으로 입력한다.

```python
from adaptive_agent_harness.contracts import BaseImage, ContainerHarnessRequest, known
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator

request = ContainerHarnessRequest(
    image=BaseImage(reference="python:3.12-slim"),  # 선택한 참조일 뿐 이미지 확인 결과가 아님
    argv=("python", "/opt/agent/app.py"),  # 실제 Agent의 진입점으로 교체
    working_directory=known("/opt/agent", "operator choice"),
    source_files=agent.source.file_hashes,  # 실제로 복사할 파일을 명시적으로 선택
    environment_references={"API_KEY": "secret://vault/agent-key"},
)
spec = HarnessSpecificationGenerator().generate(agent, target, host, report, request)
builder = ContainerHarnessBuilder()
package = builder.build(spec, agent, target, host, output_root="artifacts")
builder.verify(package.directory)
```

`UNSUPPORTED`는 차단한다. 누락된 명령은 `MISSING_REQUIREMENTS`와 UNKNOWN 사유로 거절한다. 작업 디렉터리·CPU/RAM·이미지 플랫폼·의존성 전략 등의 누락은 추정하지 않고 `REVIEW_REQUIRED`로 기록한다. 같은 입력 스냅샷을 재사용하면 동일 명세와 파일 바이트를 생성한다. 식별자는 생성 시각을 제외한 의미 데이터로 결정하며 생성 기록의 시각 자체는 산출물에 유지한다. 기존 출력 디렉터리는 빈 디렉터리라도 재사용하지 않는다.

| 설정 | 생성 동작 |
| --- | --- |
| CPU/RAM | 명시적 할당 또는 Target의 시뮬레이션 제한 사용; 부분 할당은 Target 제한을 항목별 유지. 물리 용량 전체를 기본 할당하지 않음 |
| 사용자·격리 | UID/GID 65532, 비특권, cap_drop ALL, no-new-privileges, PID 256. Agent 요구사항의 측정 결과가 아닌 보안 정책 |
| Root filesystem | 호환성 확인/명시적 선언이 True일 때만 read_only 적용. UNKNOWN은 보류 |
| 네트워크 | 기본 none. UNRESTRICTED는 명시적 선택. ALLOWLIST는 선언만 가능하여 실제 설정은 none 유지 |
| 호스트 파일 | 명시적 allowlist 내 bind만 허용, 기본 read-only. 패키징 시 존재·symlink·소켓 검사; 실행 호스트에서 재검사 필요 |
| 비밀·소스 | secret:// 또는 env:// 참조와 빈 환경 템플릿만 작성. 허용 파일의 SHA-256 확인·비밀 의심 패턴 차단. 원본 코드·권한은 변경하지 않음 |
| 아키텍처 | 목표 CPU, 요청 컨테이너 플랫폼, 기반 이미지 지원 선언, 실제 패키징 호스트를 구분. Linux amd64/arm64 메타데이터와 미실행 BuildxPlan 제공 |

패키지는 Dockerfile, compose.yaml, harness.yaml, .env.example, README.md, .dockerignore, manifest.json과 `agent/`의 선택 소스를 포함한다. `.yaml`은 JSON 문법으로 작성한 YAML 1.2 문서이며 추가 YAML 라이브러리는 필요하지 않다. 명세 생성기는 파일 I/O가 없고, Builder가 POSIX 디렉터리 descriptor와 exclusive 생성으로 출력 루트 내부에만 쓴다. 출력 루트는 이미 존재해야 한다. 소스 크기 제한은 기본 파일당 16 MiB·전체 64 MiB이며 Builder 인자로 조정할 수 있다.

Manifest는 명세·소스 번들·각 파일의 해시와 권한을 기록한다. 자기 자신의 해시는 포함하지 않으므로 체크섬은 신뢰된 Manifest와 비교해야 하며 서명·보안 승인 역할을 하지 않는다. 검증기는 추가/누락 파일·내용·권한·입력 연결의 변경을 검사한다. Installer는 명시적 전략일 때만 고정 exec-form RUN으로 작성한다. 설치 시 build hook·다운로드와 런타임 네트워크 차단은 별개이며, 이번 단계에서 실행하지 않았다.

로컬 예시는 `artifacts/phase3-arm64-example/`에 생성했다. 기존 단위 테스트의 fixture를 입력으로 사용했고, 실행하면 의도적으로 예외가 발생하는 테스트용 코드다. 실제 AI Agent 배포 예제가 아니다. 실제 패키징 호스트는 x86_64이고 ARM64 목표는 선언이며, 기반 이미지 아키텍처·런타임은 UNKNOWN이다. 상태는 REVIEW_REQUIRED, image_built·execution_verified는 false다. 이 산출물은 Git에서 제외한다.

모든 생성 Compose 서비스는 `pending-validation` profile을 사용한다. STATIC_READY는 정적 입력의 완전성만 뜻하며 실행·보안 승인·성능 보장이 아니다. Phase 4 Runner는 Compose를 실행하지 않고 검증된 패키지를 Docker CLI로 빌드한다. ARM64 실장비·GPU 드라이버/CUDA/TensorRT·실제 사용자 Agent 기능 동등성은 미검증이다.

참고: [Compose 설정](https://docs.docker.com/reference/compose-file/services/), [Dockerfile](https://docs.docker.com/reference/dockerfile/), [멀티플랫폼 빌드](https://docs.docker.com/build/building/multi-platform/).

Phase 8D는 기존 실제 Runtime 경로의 식별·실행 저널·승인 기반 재연결/종료 조정과
`aah runtime` 읽기 전용 조회를 확장한다. [Runtime 복구 명세](PHASE8D_RUNTIME_RECOVERY.md)를 참고한다.
오프라인 검증과 실제 Docker 장애 복구 검증을 구분하며, 새 장애 실험은 별도 승인 전 실행하지 않는다.

## Phase 8E Personal / Server 공통 진입점

[Dual-mode 명세](PHASE8E_DUAL_MODE.md)의 bootstrap·doctor·정적 onboarding·공통 Host 부화 경로를 제공한다. 새 실제 E2E는 별도 승인 전 미검증이며 기본 User Namespace 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

Phase 8F-R0의 [Personal 배포 준비](PHASE8F_R0_READINESS.md)는 HEAD/작업 트리
재현성, `doctor --project .`, 읽기 전용 `aah preflight`와 새 실행 승인 전 조건을 정리한다.
기본 별도 User Namespace 정책은 유지하며 현재 새 Personal E2E는 BLOCKED다.

## 자연어 기반 Personal CLI (Phase 9A)

[Phase 9D 준비 도우미](PHASE9D_GUIDED_PREPARATION.md): JSON 없이 `/preparation` → 답변 → `/review` → `/confirm`으로 제한된 Python/CPU Harness를 준비할 수 있습니다. 실제 실행 승인은 별도입니다.

[Phase 9C 대화형 설계 흐름](PHASE9C_CONVERSATIONAL_WORKFLOW.md): `/preparation`으로 정적 제안과 UNKNOWN을 확인하고 `/prepare FILE`로 사람 확인 설정을 연결합니다. Diff 검토·파일 저장·실행 승인은 분리됩니다.

기본 탐색 후보는 OpenRouter이며 API는 기본 차단됩니다. 고정 무료 모델·계정·JSON 지원 확인과 별도 승인이 필요합니다. [Phase 9B-R2](PHASE9B_R2_OPENROUTER.md)를 참고하세요. Gemini Adapter는 유지합니다.

`uv run --no-sync aah chat --help`로 시작한다. [대화형 CLI 안내](PHASE9A_INTERACTIVE_CLI.md)는 네 Provider Adapter, 사용자 승인, 기존 Core Tool과 별도 SQLite 세션을 설명한다. 실제 API·Docker E2E는 미검증이다. 기존 명령과 보안 기본값을 유지하며 네트워크는 기본 차단한다.

[Phase 9E 자연어 설정](PHASE9E_NATURAL_PREPARATION.md)은 `/interpret` → 후보 미리보기 → `/accept`로 기존 Preparation을 갱신합니다. API가 차단되면 `/answer`를 사용합니다. Mock 검증과 실제 API 검증은 구분하며, Artifact 저장·Docker 실행 승인은 별도입니다.

[Phase 9F-A 패키징 준비](PHASE9F_A_CLI_PACKAGING.md)는 최신 제품 Manifest와 빌드·설치 검토를 분리합니다. 소스 CLI/Mock 검증은 설치된 `aah` Console Script 검증이 아니며, 새 제품 신뢰 기준과 실제 Wheel 확보 전에는 빌드·설치 검토가 BLOCKED입니다.

## Personal CLI 설치 경계 (Phase 9F-D-R4)

[설치 명세](PHASE9F_D_R4_PERSONAL_INSTALL.md)에 따라 PERSONAL_CLI_INSTALL의 일반 venv 계획·사용자 검토·Mock 검증을
MANAGED_SECURE_INSTALL 및 EXTERNAL_AGENT_RUNTIME과 분리한다. venv는 보안 Sandbox가 아니며
Personal 설치 성공은 Agent 실행 권한·관리형 Credential 예외·Namespace 검증을 부여하지 않는다.
PERSONAL_INSTALL_IMPLEMENTED / PERSONAL_INSTALL_OFFLINE_VERIFIED는 계획·승인 인터페이스·Mock 범위다.
실제 설치·Console Script 검증 전에는 PERSONAL_INSTALL_VERIFIED로 표시하지 않는다.
현재 HEAD·미커밋 작업 트리·검증된 frozen Wheel을 구분하며 공개 배포/설치 검증은 후속 승인 대상이다.

[OpenAI Responses 연동](PHASE9F_E_R4_OPENAI.md)은 작업 트리에서 `openai` /
`gpt-5.4-mini`를 지원한다. 유료 가격·예산 검토와 요청별 승인이 필요하며 기본 네트워크는
차단된다. 기존 설치본은 변경하지 않았으며 작업 트리의 실제 OpenAI 및 Laya 검증 결과는 아래 통합 명세에 기록한다.

작업 트리의 [Phase 10D Personal 대화형 통합](PHASE10D_PERSONAL_INTEGRATION.md)은
`/harness` → Core 필터 → 별도 승인 Laya Scoring → 별도 CONNECT 추천 → 후보 확인 →
Preview/PACKAGE 저장을 연결한다. 사용자가 별도로 승인한 유한한 DEV_TEST 범위에서
실제 OpenAI → Laya → OpenAI 추천 → 테스트 Artifact 저장·별도 프로세스 복원을 검증했다.
운영 기본값은 개별 승인 정책을 유지하며 실제 사용자 Harness나 Docker 실행 승인은 아니다.
기존 설치 Wheel과 가상환경은 변경하지 않는다.

Phase 17의 오프라인 Hardware/Requirement/Compatibility/Harness/Porting 통합은
[Edge 적응 준비](PHASE17_EDGE_ADAPTATION.md)를 따른다.
`python -m adaptive_agent_harness adaptation prepare --state <state.sqlite>`는
기존 등록·생성·Resolver·SQLite를 재사용하며 실행 권한을 부여하지 않는다.
실제 Benchmark·ARM64 Runtime·장치 성능은 별도 승인·증거가 필요하다.
