# Adaptive Agent Harness — Edge Agent Incubation & Porting Platform

**이미 있는 드론·로봇 Agent를 분석해 Container Harness를 만들고, 승인된 범위에서 실행·측정한 근거로
설정을 적응시키며, 목표 엣지 하드웨어로의 포팅을 준비하는 로컬 플랫폼.**

Agent·모델·맵을 새로 만들거나 드론을 제어하지 않는다. Agent 코드 대신 의존성·환경 변수·실행 명령·
자원 제한·컨테이너 구성을 먼저 바꾸며, 실제 실행은 정확한 검토 SHA에 대한 명시적 승인이 있어야만 한다.

> **현재 상태 (Phase 22 기준, 2026-11).** 오프라인 적응 캠페인(33사이클)과 Harness 생성·정적 검증은
> 완료됐다. 실제 드론 Vision Agent의 **Payload 구성·Native Loader·모델 로드·Gazebo E2E는 미완료**다.
> 실제 목표 장치(드론/엣지 보드)에서 실행한 결과는 없다.

## 아키텍처

```text
   사용자 Agent 소스 + Hardware Profile
                  │
                  ▼
 ┌─────────────────────────────────┐     ┌──────────────────────────┐
 │ Analyzer  (정적 분석·요구사항)  │────▶│ Compatibility (6차원)    │
 └─────────────────────────────────┘     │ UNKNOWN은 PASS로 승격 금지│
                  │                      └──────────────────────────┘
                  ▼
 ┌─────────────────────────────────┐     ┌──────────────────────────┐
 │ Harness Generator / Builder     │────▶│ Porting Manager          │
 │ (명세·Lock·Container Package)   │     │ (Binding·Resolver·ABI·   │
 └─────────────────────────────────┘     │  Sensor Adapter·Payload) │
                  │                      └──────────────────────────┘
                  ▼
 ┌─────────────────────────────────┐     ┌──────────────────────────┐
 │ Approvals (정확 SHA·세션 예산)  │────▶│ Host Manager (단일 Host  │
 └─────────────────────────────────┘     │ FIFO·자원 예약·취소)     │
                                         └──────────────────────────┘
                                                      │
                                                      ▼
 ┌─────────────────────────────────┐     ┌──────────────────────────┐
 │ Optimizer                       │◀────│ Runtime (Docker CLI·     │
 │ CandidatePlanner → Evaluator    │     │ Watchdog·Collector)      │
 │ (필수조건 → UNKNOWN 제외 → Pareto)│    └──────────────────────────┘
 └─────────────────────────────────┘
                  │
                  ▼
 SQLite 상태·Append-only Audit·독립 복원  ──▶  CLI / Chat-first TUI (`aah`)
```

- **도메인 계층**은 Docker·파일·외부 서비스를 직접 호출하지 않고 Adapter를 주입받는다.
- **승인 경계**: 정적 준비·Mock·조회는 실행 권한이 아니다. 실행은 검토 문서의 SHA-256, 입력·명령·자원,
  세션 예산(횟수·시간·동시성)에 결합된 승인 후에만 일어난다. 실패도 예산에 누적된다.
- **보안 하부 Agent**는 보고 계약·수신 경계만 다루며 자체 판정 엔진은 없다.

세부 설계는 [ARCHITECTURE](docs/ARCHITECTURE.md), 요구사항은 [PROJECT_SPEC](docs/PROJECT_SPEC.md)를 본다.

## 실행 환경

| 항목 | 값 |
|---|---|
| 개발·검증 Host | Windows WSL2 (Linux 6.18, x86_64), RAM 16 GB, GPU 없음 |
| Python | 3.12 (`requires-python = ">=3.12,<3.13"`) |
| 런타임 의존성 | `pydantic>=2.13.5,<3`, `packaging>=24.2,<27` |
| 개발 의존성 | `pytest 9.1`, `ruff 0.16` (`uv.lock`으로 고정) |
| 선택 | Docker (실제 실행 경로), Gazebo/ROS 2 (Camera 경로) — 기본 테스트에는 불필요 |
| ARM64 | 정적 분석·Artifact 검증만. ARM64 Runtime·에뮬레이션 실행은 **DEFERRED** |

## 설치·실행

```bash
git clone https://github.com/whrjsdnr/adaptive-agent-harness.git
cd adaptive-agent-harness
uv sync --locked --python 3.12          # .venv 생성 (pytest·ruff 포함)

# CLI
.venv/bin/python -m adaptive_agent_harness --help
./aah --help                            # 저장소 로컬 launcher (.venv 사용)

# 로컬 상태 초기화 → 분석 → Harness 생성 → 결과 조회
./aah init --mode personal --cpu 1 --ram-mib 128 --max-concurrent 1
./aah doctor --project .
./aah agent analyze ./my-agent
./aah harness generate --agent ./my-agent --target local --input preparation.json
./aah results

# Chat-first 터미널 UI
./aah tui                               # --presentation: 경로·민감값 마스킹, --plain: 단순 폼
```

`doctor`·조회 명령은 읽기 전용이며 설치·컨테이너 실행을 하지 않는다. 실제 Docker 실행 테스트는
기본 루프에서 skip되며 `--run-docker` 등 명시적 옵션과 승인된 검토 자료가 있어야 실행된다.

테스트·Lint:

```bash
.venv/bin/python -m pytest -q          # 저장소 루트에서 실행 (scripts/·examples/ import 필요)
.venv/bin/ruff check src scripts tests examples
.venv/bin/ruff format --check src scripts tests examples
```

## 폴더 구조

```text
src/adaptive_agent_harness/
├── analyzer/        Agent 정적 분석, 요구사항, Compatibility
├── harness/         Harness 명세 Generator·Builder
├── porting/         Porting Manager, Resolver, ABI·Native 카탈로그, Payload 구성, Sensor Adapter
├── optimizer/       CandidatePlanner, ExperimentEvaluator (Pareto)
├── orchestration/   Baseline·Incubation·적응 캠페인 흐름
├── runtime/         Docker CLI, Watchdog, Collector, 세션 Authority
├── benchmark/       Baseline·ABBA 비교, Bootstrap, 병목 가설
├── contracts/       Pydantic v2 경계 계약
├── storage/         SQLite 상태 저장·Audit
├── advisor/, llm/   결정 보조·오프라인 LLM Provider 경계
└── cli.py, *_console.py, terminal_*.py   CLI·TUI
tests/               unit · integration · acceptance · fixtures (287개 테스트 파일)
scripts/             검토 자료 준비·승인 실행·복원 스크립트
examples/            Hardware Profile·Platform 설정·검토 준비 예제
environments/laya/   별도 uv 프로젝트 (CPU Worker 실험용, 루트 환경과 분리)
docs/                Phase별 명세, 결과 문서(docs/results/), Phase 이력
```

## 결과

증거 범위를 섞지 않는다. **Mock·Fixture** 결과는 합성 입력·모델값이고, **실제 실행**은 개발 PC에서
Docker/Gazebo를 실제로 돌린 결과이며, **실제 장치** 결과는 현재 없다.

### Mock·Fixture·오프라인 (실제 Agent 실행 0회)

| 항목 | 결과 | 근거 |
|---|---|---|
| 오프라인 적응 캠페인 (Phase 21) | 3종 Agent × 11유형 = **33사이클**, 후보 **51개**, **ADOPT_OFFLINE 30 / HOLD 3** (HOLD는 모두 CPU 유형) | [결과 문서](docs/results/PHASE21_OFFLINE_ADAPTATION_RESULTS.md), [원시 CSV](docs/results/phase21-candidate-comparison.csv) |
| 캠페인 지표 | 지연·처리량은 선언된 수식의 **모델값**. 실측 CPU·RSS·P50/P95·FPS 열은 84행 모두 빈 값 | 위 CSV |
| 독립 복원 | 별도 프로세스가 SQLite 3개에서 33사이클을 재평가 없이 복원, 증거 56개 해시 일치 | 결과 문서 |
| Phase 22 선정 고정 | 드론 Agent 10개 Baseline/Adapted 쌍 재검증·고정, HOLD 3개 유지, 공동 Harness 병합 없음 | [Phase 22](docs/PHASE22_REAL_HARNESS_VALIDATION.md) |
| Phase 18 통합 인수 | Hardware Profile·Compatibility·Harness 생성: 오프라인 PASS | [Phase 18](docs/PHASE18_FINAL_ACCEPTANCE.md) |

### 실제 실행 (개발 PC WSL2, 실제 장치 아님)

| 항목 | 결과 | 근거 |
|---|---|---|
| 소형 Python Fixture Agent Docker 실행 (Phase 8A/8B) | 승인된 6개 / 9개 시나리오 통과 | [8A](docs/PHASE8A_REAL_EXECUTION.md), [8B](docs/PHASE8B_INTEGRATION.md) |
| 기존 MOG2 Vision Agent Standalone (Phase 16-K) | 합성 AVI 120프레임 처리, 출력·SQLite 복원·Cleanup 확인 | [16-K](docs/PHASE16K_VISION_STANDALONE.md) |
| 기존 MOG2 Agent Gazebo Camera E2E | Gazebo→Bridge→Adapter→MOG2 과거 실행 증거를 Phase 18에서 재검증 (고정 과거 범위 PASS) | [16-L](docs/PHASE16L_CAMERA_E2E.md), [18](docs/PHASE18_FINAL_ACCEPTANCE.md) |
| 22회 ABBA Benchmark | 실제 표본 22회, ABBA·Bootstrap 재계산 일치 (과거 구성 범위) | [18](docs/PHASE18_FINAL_ACCEPTANCE.md) |
| 드론 Vision Agent Payload 구성 (Phase 22) | **HALTED** — 853 / 22,052 파일 게시 후 Host I/O 압박 일시정지 예산 소진. OOM 0 | [Phase 22](docs/PHASE22_REAL_HARNESS_VALIDATION.md) |

### 실제 장치

| 항목 | 상태 |
|---|---|
| 실제 드론·엣지 보드에서의 실행·성능 | **미검증** (목표 장치 사양 입력 전, 적합성 UNKNOWN) |
| ARM64 Runtime / QEMU 실행 | **DEFERRED** (Debian ARM64 DEB·Wheel 정적 검증까지만) |

### 테스트 (2026-12-23 실행)

명령: `.venv/bin/python -m pytest -q` (WSL2, Python 3.12.14, pytest 9.1.1, 저장소 루트)

| 결과 | 건수 |
|---|---:|
| passed | **5,857** |
| failed | **14** |
| errors | **13** |
| skipped | 81 (Docker·실제 Runtime·설치 Fixture 등 명시 opt-in 마커. 통과 증거 아님) |
| 소요 | 3,419초 (약 57분) |

실패·오류 27건은 실패 테스트만 다시 실행해도 동일하게 재현됐으며, 아직 수정하지 않았다.

| 유형 | 건수 | 위치 | 관측된 원인 |
|---|---:|---|---|
| Mock LLM Provider 요청 한도 | 7 | `test_openai_responses`, `test_personal_conversational`, `test_reasoning_support` | `ProviderError: PROVIDER_REQUEST_LIMIT` |
| 요청 횟수 기대값 불일치 | 6 | `test_arm64_artifacts`(5), `test_personal_live_readiness`(1) | 기대한 요청 수(2~9)와 달리 1회만 기록 |
| 테스트 Fixture 사전 조건 | 13 (errors) | `test_arm64_materialization_review`, `test_arm64_process_recovery`, `test_rootfs_preflight_observation` | `ValueError: ROOTFS_NEW_REVIEW_DIRECTORY` |
| 호출 시그니처 불일치 | 1 | `test_vision_runtime_packaging` | 테스트의 lambda 인자 수와 `vision_camera.py` 호출 불일치 |

Lint: `ruff check src scripts tests examples` 통과, `ruff format --check` 739개 파일 통과.

## 한계

- **실제 드론 Vision Agent의 Payload 구성·Mount·Native Loader·모델 로드·추론·Gazebo E2E는 미완료**다.
  Phase 22의 Payload 구성 1회는 HALTED됐고, 드론 Gazebo Plugin(`AArch64` ELF)은 x86_64에서 실행할 수 없다.
- 오프라인 30개 채택은 각각 독립 Fixture 실험이다. 하나의 Harness로 합쳐 실제 실행한 적이 없고,
  실측 성능 향상을 입증하지 않는다. 최적화 판정은 HOLD다.
- 실제 목표 장치 검증이 없다. Host 측정값을 장치 성능으로 해석하지 않는다.
- 보안 하부 Agent(SOC) 실제 설치는 BLOCKED, 해당 평가는 INCONCLUSIVE다(Phase 6A).
- Scheduler는 단일 Host FIFO·자원 예약·취소까지만 다룬다. 분산·클러스터 관리는 범위 밖이다.
- 일부 테스트와 스크립트는 로컬 전용 데이터(`artifacts/`, 별도 팀 인계 자료)가 있어야 의미 있는 검증을
  하며, 저장소에는 해당 데이터가 포함되지 않는다.

## 문서

| 문서 | 내용 |
|---|---|
| [PROJECT_SPEC](docs/PROJECT_SPEC.md) · [ARCHITECTURE](docs/ARCHITECTURE.md) | 요구사항·설계 |
| [DEVELOPMENT_PLAN](docs/DEVELOPMENT_PLAN.md) · [ACCEPTANCE_CRITERIA](docs/ACCEPTANCE_CRITERIA.md) | 개발 계획·완료 기준 |
| [PERSONAL_QUICKSTART](docs/PERSONAL_QUICKSTART.md) | 개인 PC 사용 흐름 |
| [PHASE_HISTORY](docs/PHASE_HISTORY.md) | Phase 5~19 이전 README 서술 보존본 |
| [AGENTS.md](AGENTS.md) | 개발 규칙·Phase별 경계 |
