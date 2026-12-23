# 모듈별 책임과 인터페이스

Phase 16 [실제 Agent 경계](PHASE16_REAL_AGENT.md)는 같은 등록/분석/Builder/Porting/
SQLite/조회 경로를 재사용한다. 개발 캐시는 분석·등록에서 함께 제외하고 Lock을 원본
지문에 결합한다. 별도 Agent 생성기나 실행 권한을 추가하지 않는다.

Phase 15 [사용자 입력 흐름](PHASE15_USER_ONBOARDING.md)은 `onboarding_cli`와 기존
TUI가 공통 `orchestration.user_incubation`을 호출한다. 새 Core/Builder/저장소를
만들지 않고 기존 PortingManager.onboard_agent와 USER_INCUBATION_V1 SQLite
payload를 사용한다. 조회·정적 생성·실제 실행 권한은 분리한다.

Phase 14 [시뮬레이션 부화 연결](PHASE14_SIMULATION_INCUBATION.md)은
`contracts.simulation_incubation` → 기존 Core/Generator/Map inspector/Porting →
`orchestration.simulation_incubation`과 기존 SQLite/strict evaluator/TUI를 연결한다.
Simulation 지문은 기존 DataPipeline 지문과 분리해 비교 signature에 포함하고,
조회·계획은 Docker/Agent 실행 권한을 만들지 않는다. Managed 실행 정책은 유지한다.

Phase 8B의 `IntegratedHarnessPlatform`은 기존 Host FIFO·ManagedBaselineHandle·Collector·SQLite를 합성한다. `HostBaselineRunner`를 기존 CandidateExecutor에 주입하므로 Porting 또는 Incubation이 예약을 우회하지 않는다. `REAL_PLATFORM_V1` payload와 기존 SIMULATED JSON을 구분하고, 승인 intent와 Receipt를 자원 반환 전에 기록한다. 상세 호출 방향·복구·승인/검증 한계는 [통합 명세](PHASE8B_INTEGRATION.md)를 따른다.

Phase 8A의 [실제 실행 기반](PHASE8A_REAL_EXECUTION.md)은 기존 BaselineRunner의 선택적 lifecycle/고정 Run ID와 DockerCLI의 상속 정책 Adapter를 HostHarnessManager Handle로 연결한다. 기존 Mock 중앙 관리·영속 복원·CLI를 실제 실행 엔진으로 바꾸지 않는다. 승인/명세/구현/이미지 지문, private intent/결과, 종료·정리 확인 후 예약 반환을 요구한다. 실제 Docker Fixture는 별도 승인 대기이며 SOC 설치/동등성 증거는 아니다.

Phase 7L의 [로컬 CLI](PHASE7L_LOCAL_CLI.md)는 기존 SQLite 저장소의 선택적 RO 모드와 CentralHarnessManager.inspect_read_only를 사용한다. 기존 공개 중앙 조회를 기록된 Clock의 메모리 projection으로 호출하고 checkpoint/복구/실행은 하지 않는다. DELETE journal writer와의 수명 잠금 충돌은 BUSY로 거절하며 라이브 동시 조회를 주장하지 않는다.

Phase 7K의 [아키텍처·보안 경계 검토](PHASE7K_ARCHITECTURE_REVIEW.md)는 기존 책임/계약을 유지하며 미확인 전달 보존과 Mock 후보의 Run별 CPU 예산 검사를 보완했다. Storage 의존 방향·영속 검증 비용·실제 서버 인수 항목은 기술 부채/미검증으로 분리한다. Phase 6A 설치 BLOCKED/전체 INCONCLUSIVE는 유지한다.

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

현재 개발 순서와 검증 단계는 [로컬 기능 우선 전략](LOCAL_FEATURE_FIRST.md)을 따른다. 기존 계약·Incubation/Porting 책임·승인·원본 보존 경계는 유지한다. WSL2/RAM 약 8GB에서는 단위·계약·Mock 통합을 우선하고 실제 SOC 설치·추론·동등성·서버 동시 실행/성능은 별도 인수한다. 최소 FIFO는 Phase 7D, SecurityReport·로컬 Mock 수신은 Phase 7E에서 구현했다. Phase 7F에서 caller-driven 주기 수집·In-memory Transport·중앙 Mock 수신/Audit를 추가했다. Phase 7I의 SQLite 로컬 Mock 보관과 실제 SOC/중앙 서비스·인증 통신 인수를 구분한다. 설치 BLOCKED / Phase 6A INCONCLUSIVE는 유지한다.

## 1. 설계 수준과 선택

공통 계약·분석·Harness 패키징과 Phase 4 실행, Phase 5A~5B 데이터 파이프라인·비교·병목 가설·실험 계획을 구현했다. Simulator는 요구사항·Capability·선택적 Adapter·Mock에 한정한다. Phase 5C~5D는 exact 승인된 구조화 Patch·실제 후보 실행·평가·제한 반복과 명시적 Porting Manager를 구현했다. 사용자 Agent·목표 장비·Scheduler·보안 실제 연동·Porting Lite 전체 기능·Agent 코드 변경 승인은 후속 범위다. 과거 IncubationSession 기록 계약과 신규 실행 계약을 별도로 유지한다.

제어부는 Python 3.12 단일 프로세스로 시작한다. Pydantic v2 데이터 계약, 주입 가능한 실행·저장·외부 서비스 어댑터, 로컬 산출물 저장을 사용한다. Docker 실행 백엔드와 도메인 로직을 분리하고, 플랫폼 자체의 웹 서버나 상시 서비스는 우선 만들지 않는다. 후속 CLI는 orchestration을 호출하는 얇은 경계로 설계한다.

## 2. 실행 흐름과 의존성

```mermaid
flowchart TD
    I[기존 Agent + 목표 하드웨어 + 실험 계획] --> A[Analyzer]
    A --> H[기준 Harness 생성]
    H --> S[외부 보안 계약 게이트]
    S --> Q[최소 Scheduler]
    Q --> R[Docker Runtime]
    R --> B[Benchmark + 실행 기록]
    B --> O[측정 근거로 후보 제안]
    O --> H
    O --> D[채택 / 기각 / 보류 / 예산 종료]
    D --> P[Hardware Porting Lite]
    O -. Harness 대안 소진 시 .-> C[코드 변경 제안]
    C --> G[명시적 승인 + 테스트 + 롤백 검증]
    G --> H
    R --> T[로컬 증거 저장]
    B --> T
    D --> T
    P --> T
```

모든 모듈은 `contracts`를 참조할 수 있다. Analyzer·Optimizer·Benchmark의 판단 로직은 Docker나 저장 파일을 직접 다루지 않는다. `orchestration`이 순서를 조정하고 `storage`·`runtime`·`security` 어댑터를 주입한다. `scheduler`는 작업과 자원 예약만 관리하며 후보 생성·채택 판단을 하지 않는다. 보안 판정과 Agent 코드 변경 승인은 서로 별개다.

## 3. 모듈 책임과 제안 인터페이스

아래 표는 전체 MVP 인터페이스 제안이다. contracts·analyzer·harness와 아래 13~16절의 Phase 4/5 API가 구현되었다. 나머지 함수는 후속 설계 표기다. 파일 쓰기는 Builder·LocalFilePipeline·JsonResultStore·JsonExperimentStore 어댑터에서 수행하며 명세 생성과 benchmark 판단은 외부 I/O를 하지 않는다.

| 모듈 | 책임 | 제안 인터페이스 | 경계 |
| --- | --- | --- | --- |
| `contracts` | 버전 있는 입력·출력·상태·오류 모델 | 아래 계약의 Pydantic 모델과 enum | 외부 I/O·최적화 규칙 없음 |
| `analyzer` | 정적 분석, 로컬 호스트 관측, 목표 호환성 | `AgentAnalyzer.analyze(path, agent_id=None, operational_requirements=None) -> AgentProfile`; `TargetProfiler(probe=None).profile_host() -> HostProfile`; `CompatibilityEngine.assess(agent, target) -> CompatibilityReport` | Agent import·실행·자동 설치 없음 |
| `harness` | 명세 생성·파일 렌더링·출력·무결성 검사 | `HarnessSpecificationGenerator.generate(agent, target, host, compatibility, request, operational_requirements=None) -> ContainerHarnessSpecification`; `ContainerHarnessBuilder.build(spec, agent, target, host, output_root, package_name=None) -> ContainerPackage`; `verify(directory) -> ContainerPackageManifest` | Docker·Agent 실행·원본 수정 없음; Porting Manager가 새 후보 spec/package를 구성 |
| `runtime` | Docker 사전 점검, 빌드·실행·정리 | `preflight() -> RuntimeCapability`; `build(HarnessBundle) -> ImageArtifact`; `execute(RunRequest) -> RunResult`; `cancel(run_id) -> CancelResult` | 추정 결과를 실측으로 반환하지 않음 |
| `benchmark` | 평가 계획, 결과 집계·비교 가능성·채택 기준 평가 | `evaluate(RunResult, BenchmarkPlan) -> BenchmarkResult`; `compare(baseline, candidate, BenchmarkPlan) -> ComparisonResult` | 컨테이너 직접 실행·유형별 처방 없음 |
| `optimizer` | 실행 증거로 제한된 후보 제안, 예산·중복 관리 | `HypothesisGenerator.generate`; `CandidatePlanner.plan`; `ExperimentEvaluator.compare` | 유형별 처방·임의 코드 실행 없음; 정확히 승인된 후보만 평가 |
| `scheduler` | 단일 호스트 FIFO·예약·동시성·상태·취소 | `submit(JobSpec) -> JobRef`; `status(job_id) -> JobStatus`; `cancel(job_id) -> CancelResult` | 분산·선점·학습 정책 없음 |
| `security` | 별도 보안 하부 Agent 요청·응답 어댑터 | `review(SecurityReviewRequest) -> SecurityReviewResult` | 판정 엔진 개발 제외 |
| `porting` | 목표 호환성 평가와 이식 패키지 생성 | `assess(AgentProfile, HarnessBundle, TargetProfile) -> CompatibilityReport`; `package(PortingRequest) -> PortingPackage` | 에뮬레이션·VM·장비 배포 없음 |
| `approvals` | 코드 패치 승인·사본 적용·테스트·원복 증거 연결 | `request(CodeChangeProposal) -> ApprovalRef`; `apply_approved(ApprovalRecord) -> PatchTrial`; `rollback(PatchTrial) -> RollbackResult` | 원본 직접 변경·포괄 승인 없음 |
| `storage` | ID·해시·JSON 기록·산출물·이력 저장 | `append(Record) -> RecordRef`; `load(RecordRef) -> Record`; `put_artifact(ArtifactInput) -> ArtifactRef` | 채택 판단·Agent 분석 없음 |
| `orchestration` | 사전 조건, 기준선, 후보 반복, 게이트와 종료 | `incubate(IncubationRequest) -> IncubationReport` | 판단 로직은 해당 모듈에 위임 |

시간 제한·네트워크 호출은 어댑터에서 처리한다. 실행은 취소 가능한 작업으로 다루고, 구현 시 동기/비동기 호출 형태를 한 방식으로 통일한다. 로컬 파일 저장과 단일 조정자에서 시작하여 분산 메시지 버스는 도입하지 않는다.

Phase 7E의 read-only SOC Port는 `porting/soc_runtime.py`, 보고 계약은 `contracts/security_report.py`,
Host 연동/메모리 수신은 `orchestration/security_reports.py`에 있다. 위 `security.review`는 향후 설계이며
실행 판정 구현은 아니다. Mock 보고 수신은 기존 승인/정책을 대체하지 않는다. [SOC 보고 명세](PHASE7E_SOC_REPORTS.md)를 따른다.

## 4. 공통 데이터 계약

모든 계약에는 `schema_version`을 둔다. 실행·후보·이벤트는 UUID 식별자, UTC 시각, 상위 요청 ID를 포함한다. 측정값은 값·단위·출처·수집 시각을 묶고 미측정은 `null`로 둔다. 경계 입력은 알 수 없는 필드를 거부한다. 확장이 필요한 Agent 메타데이터는 명시적 `metadata` 필드로 제공한다.

| 계약 | 최소 필드와 의미 |
| --- | --- |
| `AgentManifest` | `agent_id`, 원본 경로·revision·SHA-256, `argv`, `working_dir`, 의존성 파일, 입력·출력, 요구 권한, 기능 테스트 `argv` |
| `AgentProfile` | 원본 참조, 런타임·의존성·진입점·장치 요구, 항목별 근거·신뢰 수준·unknown |
| `TargetProfile` / `HostProfile` | 목표와 실제 호스트를 분리. PlatformInfo·ResourceCapacity·RuntimeInfo·DeploymentCapabilities 독립 구성; 목표의 RESOURCE_SIMULATION·simulated_limits는 실측 용량과 별도 |
| `HarnessSpecification` | 구현된 최소 계약: Agent·원본 해시·목표·버전·부모 Harness·실행 방식·argv·이미지 관측·자원 제한·환경 비밀 참조. v1.0 계약 유지; Phase 3의 ContainerHarnessSpecification v1.1이 상속 확장 |
| `HarnessBundle` | `harness_id`, spec·원본 해시, Dockerfile·manifest·컨텍스트 파일 목록, 산출물 참조·해시 |
| `RuntimeCapability` | 실제 실행 호스트, Docker CLI·데몬·권한·아키텍처 지원 상태, 차단 원인 |
| `ImageArtifact` | 이미지 digest, Harness 참조, 빌드 실행 ID·로그·결과 |
| `RunRequest` | 이미지·Harness·입력·목표와 호스트 참조, 제한·seed·벤치마크·보안 검토 참조 |
| `RunResult` | `run_id`, 실제 호스트·이미지 digest, 시각, 종료 상태·exit code·timeout·OOM, 로그·원시 지표·오류·정리 결과 |
| `BenchmarkPlan` | 데이터·평가 해시, 워밍업·반복·seed, 지표·단위·집계법·목표 방향, 최소 개선·품질 한도·변동 판정 규칙 |
| `BenchmarkResult` | 실행별 Agent/Harness/Host/Target·실험 조건·지표·기능 검증 계약. Phase 4/5 실행별 생성과 Phase 5A~5B 반복 통계·비교와 Phase 5C~5D 제한 반복을 제공하며 운영 자동 배포 없음 |
| `AdaptationCandidate` | HARNESS/DATA_PIPELINE/AGENT_CONFIGURATION/AGENT_CODE, 기준 Agent 버전·부모/결과 Harness·변경 필드/해시·이유·근거 실행·예상 효과·실제 검증·결정·코드 변경 증거. Phase 5C~5D exact Patch/승인으로 제한 후보 생성·실행·평가 |
| `ComparisonResult` | 기준·후보 참조, 비교 가능성·개선·품질 판정, `accepted/rejected/inconclusive`, 근거 |
| `SearchBudget` | 최대 후보 수·총 시간·예약 자원·개선 없음 횟수, 소비 기록과 종료 이유 |
| `IncubationReport` | 입력·기준·모든 후보·최종 결정 참조, 예산·종료 원인·미검증 항목 |
| `CompatibilityReport` | 구현된 Agent·목표 참조, 전체/항목별 FIT/ADAPT_REQUIRED/UNSUPPORTED/UNKNOWN·근거·미확인 항목. 정적 요구사항 적합성만 판정 |
| `PortingPackage` | 목표와 호환성 보고서, 포함 파일·각 SHA-256, 원본·Harness·이미지 참조, 생성 시각·제약·장비 검증 상태 |

`schema_version`의 major가 다르면 자동 해석하지 않고 명시적 마이그레이션을 요구한다. manifest 경로는 허용된 작업 루트 내부로 정규화하며 symlink·경로 탈출도 검사한다. 비밀 값은 JSON 계약과 로그에 포함하지 않고 참조로 전달한다.

## 5. 실행·최적화 상태 전이

Incubation의 주요 상태는 다음과 같다.

```text
registered -> analyzed -> baseline_prepared -> baseline_running
baseline_running -> evidence_ready -> proposing -> candidate_running -> evaluating
evaluating -> proposing | completed | inconclusive
각 단계 -> blocked | failed | cancelled
```

기준 실행이 실패해도 `evidence_ready`로 실패 근거를 전달할 수 있다. 이때 다음 후보는 실행 복구 목적이며, 성공한 비교 기준을 얻기 전 성능 채택은 금지한다. `completed`는 사전에 정한 인수 기준을 충족한 경우다. 비교 가능한 증거가 없거나 환경이 차단되면 `inconclusive/blocked`로 반환한다.

후보 상태는 `proposed -> gated -> built -> running -> evaluated -> accepted/rejected/inconclusive`다. 코드 후보는 `proposed` 다음에 정확한 승인·원본 보존·테스트 계획 확인을 추가한다. 실패·취소·승인 부재는 `accepted`로 전이할 수 없다. 결정과 근거는 별도 변경 불가 이벤트로 기록한다.

최적화 단계는 변경 가능 필드를 명시하되, 실제 근거에서 가설을 선택한다. 후보 중복은 부모 Harness·정규화 diff·평가 계획 해시로 감지한다. 동일 Agent 유형이라도 관측이 다르면 후보가 달라질 수 있어야 한다. 기존 Harness가 목표를 충족하면 변경 없이 종료할 수 있다.

## 6. 최소 Scheduler 설계와 Phase 7D 구현

Phase 7D는 기존 HostHarnessManager와 ResourceLimits를 확장해 단일 호스트 메모리 FIFO를 구현했다. HarnessQueueRequest는 요청/Run/Harness ID와 명시 CPU/RAM을 갖고, 기본 동시성은 1이다. 선두 자원 부족/UNKNOWN이면 우회하지 않고 기다리며 구성 상한 초과는 등록 전에 거절한다. 대기열과 보존 이력에도 한도를 둔다.

예약·상태는 한 잠금에서 갱신하고 외부 start/stop은 잠금 밖에서 실행한다. 직접 실행과 큐 실행이 같은 장부를 사용한다. 실제 가용 managed pool과 물리 HostProfile/구성 capacity는 별개다. 종료 확인 후에만 예약을 반환하며, UNKNOWN/종료 미확인은 예약을 유지한다. 무조건 finally 반환을 하지 않는다. 취소/종료 경합과 중복 해제를 방지한다.

상태는 QUEUED → RESERVED → STARTING → RUNNING → COMPLETED/FAILED 및 확인된 CANCELLED다. 종료 미확인은 STARTING/RUNNING + UNCONFIRMED로 남는다. 기존 runtime 조회의 UNKNOWN·STOPPED·FINISHED는 유지한다. 실제 실행/종료는 승인 완료 handle·신뢰된 observer 경계이며, 큐가 승인·권한을 만들지 않는다.

Phase 7I에서 선택적 SQLite Mock 상태/예약/전달 복원을 추가했다. 전체 MVP 설계의 GPU 슬롯·exclusive_benchmark·watchdog, 실제 프로세스/잔여 컨테이너 복구는 후속이다. Phase 7D는 자동 복구/재실행·분산 조정·실제 서버 성능을 구현/검증하지 않는다. JSON은 조회 snapshot이며 live handle을 복원하지 않는다. [API·보안 경계·Mock 검증](PHASE7D_HOST_FIFO.md)을 따른다.

## 7. 보안 하부 Agent 계약

| 계약 | 필수 정보 |
| --- | --- |
| `SecurityReviewRequest` | 요청 ID·버전, 검토 단계, Agent·Harness·이미지 해시, 명령, 권한·마운트·네트워크·장치, 후보 diff, 요청 시각 |
| `SecurityReviewResult` | 같은 요청 ID·버전, `allow/deny/needs_review/unavailable`, 사유·발견 항목, 정책 버전, 검토 대상 해시, 응답·만료 시각 |

연동 방식은 HTTP 또는 로컬 어댑터 중 외부 팀 계약 확정 후 선택한다. 인증·timeout·응답 검증은 어댑터 책임이다. Harness 변경·이미지 변경·만료·요청 불일치가 있으면 기존 allow를 재사용하지 않는다. 빌드 전에는 생성 파일·권한을, 실행 전에는 이미지 digest와 실제 실행 설정을 검토할 수 있도록 단계를 구분한다.

외부 서비스 미제공·timeout·깨진 응답은 `unavailable`이며 기본 실행 게이트는 보류한다. 계약 테스트의 가짜 응답은 연동 계약만 검증하며 보안 검증 성공이 아니다. 별도로 명시된 제한적 로컬 시험 모드를 사용하면 보고서에 보안 미검증을 표시한다. 보안 엔진의 내부 규칙·탐지 기술·운영은 이 프로젝트 범위 밖이다.

## 8. Agent 코드 변경·롤백 경계

`CodeChangeProposal`은 Harness 대안과 실제 근거, 원본 해시, 정확한 패치·파일 범위, 변경 위험, 변경 전후 테스트, 롤백 절차를 포함한다. `ApprovalRecord`는 승인자·범위·시각·유효 기간과 원본·패치 해시를 묶는다. 승인을 요청하는 것과 승인되는 것은 다르다.

적용은 격리된 원본 사본에서만 한다. 승인 직전·적용 직전 해시를 확인한다. 테스트는 승인 범위의 기능·품질 조건을 검사하며, 변경 후 실행과 원복 후 재실행 증거를 남긴다. 성공 후보도 롤백 복원 가능성을 검증한 뒤 별도 사본으로 보존한다. 실패·취소는 원복하며 원본 저장 경로는 수정하지 않는다.

원복 결과에는 원본과 일치하는 파일 해시, 기능 테스트 결과, 잔여 패치·프로세스·산출물 점검을 포함한다. 승인 기록·전후 테스트·원복 증거 중 하나라도 없으면 코드 후보를 채택하지 않는다.

## 9. 산출물·오류·재현성

후속 전체 MVP 산출물 레이아웃 제안은 다음과 같다. Phase 4는 지정한 별도 디렉터리에 실행 UUID별 JSON을 저장한다.

```text
artifacts/<incubation_id>/
  inputs/             # 비밀 없는 manifest·목표 프로파일·원본 해시
  harnesses/<id>/     # 생성 Dockerfile·spec·컨텍스트 목록
  runs/<id>/          # 결과 JSON·stdout·stderr·원시 측정
  candidates/<id>/    # 근거·diff·비교·결정
  approvals/<id>/     # 패치 승인·테스트·롤백 참조
  porting/<id>/       # 준비 패키지·체크섬·검증 제한
  events/             # 순서 있는 변경 불가 이벤트
  report.json         # 전체 참조와 최종 상태
```

저장소는 경로 탈출을 막고 임시 파일 작성 후 rename으로 원자적 저장한다. 이미 사용한 ID는 덮어쓰지 않는다. 긴 로그·대용량 데이터는 파일 참조와 해시로 연결하고, 비밀을 마스킹한다. 데이터 보존 기간은 운영 도입 시 별도로 정한다.

공통 오류 계약은 `code`, 메시지, 단계, 요청·실행 ID, 재시도 가능 여부, 세부 원인·로그 참조를 가진다. 초기 코드 집합은 `INVALID_INPUT`, `ENVIRONMENT_UNAVAILABLE`, `BUILD_FAILED`, `RUN_FAILED`, `TIMEOUT`, `OOM`, `SECURITY_DENIED`, `SECURITY_UNAVAILABLE`, `APPROVAL_REQUIRED`, `APPROVAL_STALE`, `RESOURCE_UNSATISFIABLE`, `INCOMPARABLE_RESULTS`, `ROLLBACK_FAILED`로 제안한다. 오류 재시도 횟수는 예산에 포함하며 무한 반복하지 않는다.

## 10. Hardware Porting Lite 경계

정적 호환성 분석은 실행 성공과 별개의 증거다. 같은 아키텍처·의존성에서 실행한 결과도 다른 목표 장비의 성능 보장이 아니다. 패키지 생성 성공과 목표 실행 검증 여부를 별도 필드로 기록한다.

패키지에는 목표 프로파일, 호환성 보고서, 생성 Dockerfile·실행 manifest·의존성 자료, 파일 해시, 필요한 드라이버·장치·네트워크 요구, 준비·검증·롤백 안내를 넣는다. 불일치·unknown이 있으면 준비 자료로만 출력하고 실행 가능 표시를 하지 않는다. 비밀·원본 소스의 재배포는 기본 제외하며, 기존 Agent는 해시와 제공 위치로 참조한다. 이미지 교차 빌드·에뮬레이션·VM·실장비 배포는 호출하지 않는다.

## 11. 현재 구현 API와 범위

`contracts/base.py`는 Contract·Fact·EvidenceKind를, `profiles.py`는 Agent·Host·Target·OperationalRequirements·CompatibilityReport와 독립된 플랫폼·런타임·배포 구성요소를, `incubation.py`는 HarnessSpecification·BenchmarkResult·AdaptationCandidate·IncubationSession을 제공한다. 이후 인터페이스에서는 제안 단계의 HardwareProfile·HarnessSpec·Candidate 대신 위 이름을 사용한다. Phase 3는 ContainerHarnessSpecification과 ContainerPackageManifest v1.1을 추가했다. AgentManifest·BenchmarkPlan·PortingPackage 등의 나머지 계약은 아직 제안이며 HarnessBundle 역할은 현재 ContainerPackage가 담당한다.

| API | 동작과 한계 |
| --- | --- |
| `AgentAnalyzer.analyze(project, agent_id=None, operational_requirements=None)` | 정적 TOML·requirements include·AST 읽기. Agent import·subprocess·네트워크 없음. UTF-8, 파일 수/크기 한도, symlink·경로 탈출·개인 설정 제외. 오류는 AnalysisError의 code·path로 반환 |
| `TargetProfiler(probe=None).profile_host()` | LocalHostProbe 또는 주입한 HostProbe 사용. OS·아키텍처·ABI·논리 코어·총 RAM·PCI 그래픽 장치·Python·Docker CLI/로컬 접근 관측. CUDA·VM·미실행 컨테이너 지원은 UNKNOWN |
| `TargetProfile.simulate_resources(host, limits, name)` | 실제 HostProfile을 보존한 별도 TargetProfile 생성. 제한은 표현만 하며 적용·에뮬레이션 없음 |
| `CompatibilityEngine.assess(agent, target)` | OS·아키텍처·Python·물리 CPU/RAM·가상 제한·GPU·CUDA·실행 방식·Docker 전제조건 비교. 의존성 설치는 UNKNOWN. 유형별 최적화 정책 없음 |

모든 관측의 UNKNOWN은 null과 이유로 유지한다. 런타임과 배포 기능의 지원 여부에 추정·시뮬레이션 증거를 사용하지 않는다. Docker daemon query는 Unix 소켓에 한정하며 원격 DOCKER_HOST의 결과를 로컬 호스트 능력으로 수집하지 않는다. 정상 데몬 응답은 접근의 증거이며 컨테이너 실행 테스트의 증거는 아니다.

Agent 정적 분석은 설정 선언을 탐지할 뿐 실제 진입점 동작·환경변수 필수성·의존성 설치 가능성을 확인하지 않는다. 선택 의존성·동적 메타데이터·복잡한 pip 옵션·AST 이름의 런타임 재바인딩은 정밀 해석하지 않는다. `AgentSource.content_sha256`은 분석한 파일 목록과 각 해시의 결정적 지문이며 전체 Agent 백업을 대체하지 않는다.

IncubationSession의 iterations는 1부터 연속 번호이며 각 반복은 네 단계의 순서 있는 prefix 또는 완료된 네 단계다. 단계별 payload와 Agent/호스트/목표/원본/파생 버전 참조를 검증한다. 후보의 예상 효과는 ESTIMATED, 실제 검증은 별도 BenchmarkResult다. 품질이 저하되거나 실측이 없는 결과는 ACCEPTED로 기록할 수 없다. 코드 변경 증거는 참조 스키마만 구현했으며 승인·패치 적용·테스트 실행·롤백 실행은 구현하지 않았다.

CompatibilityReport의 FIT는 명시된 정적 요구사항에 대한 판정이며 Agent 실행 성공·보안 허가·성능 보장이 아니다. 다른 알려진 불일치가 있으면 UNSUPPORTED, 그렇지 않고 미확인 항목이 있으면 UNKNOWN, 그다음 조정 가능한 조건이 있으면 ADAPT_REQUIRED다. 실제 호스트 프로파일을 입력 목표에 자동 병합하지 않는다.

## 12. Phase 3 계약·생성·파일 어댑터

`contracts/harness.py`의 ContainerHarnessSpecification은 기존 HarnessSpecification을 상속하며 schema_version 1.1을 사용한다. v1.0 계약·기존 분석 API는 유지한다. 새 JSON은 새 클래스로 읽고, Baseline Runner는 이 명세와 ContainerPackageManifest의 버전을 확인해야 한다. 이 변경은 Harness 모듈의 확장이며 기존 모듈 구조를 바꾸지 않는다.

| 구성요소 | 책임 |
| --- | --- |
| ContainerHarnessRequest / BaseImage | 명시적 argv·이미지 참조와 지원 선언·작업 디렉터리·자원·환경 참조·소스 해시·설치 전략·운영 정책 |
| NetworkPolicy / SecuritySettings / BindMount | 요청 정책과 적용 가능한 설정 구분; non-root·capability·read-only 호환성·호스트 allowlist |
| HarnessSpecificationGenerator | 파일 I/O 없이 조건 병합·호환성 재검사·UNKNOWN/버전/의미 지문 생성. 필수 명령 누락과 UNSUPPORTED 차단 |
| ContainerHarnessBuilder | JSON/YAML·Dockerfile 렌더링, 별도 파일 어댑터로 소스 읽기·해시·비밀 검사·출력 경계·exclusive 쓰기·검증 |
| ContainerPackageManifest / PackageFile | 입력 ID·분석/복사 소스 지문·파일 해시/크기/권한·명세 해시·타깃/호스트/이미지 플랫폼·미검증 상태 |
| BuildxPlan | 단일/다중 linux/amd64·linux/arm64와 OCI 출력 인자 표현. 명령 실행·이미지 push·에뮬레이터 설정 없음 |

입력 지문은 Agent/Target/Host 의미 데이터와 연결되며 Builder가 명세 생성 후 입력 변경을 차단한다. source_bundle_sha256은 실제로 복사한 파일의 내용·권한 범위를 나타내며 analyzed_files 지문과 구분한다. 원본은 읽기만 하고 복사본의 권한에서 setuid 등 특권 비트를 제거한다.

생성 식별자는 입력 의미 데이터의 해시를 UUID5로 변환하며 created_at은 식별 해시에서 제외한다. 파일 바이트는 원래의 입력 시각도 포함하므로, 완전히 같은 저장된 입력 스냅샷을 재사용할 때 재현된다. 출력 경로 자체는 산출물 내용에 들어가지 않는다. Registry의 mutable tag·의존성 해제·실제 이미지 빌드의 재현성은 별도 문제다.

출력 파일과 manifest는 고정 이름을 사용하고, 소스는 검증된 상대 경로를 `agent/` 아래로 복사한다. 출력 루트는 기존 POSIX 디렉터리이며 child 디렉터리는 새로 생성한다. 경로 검사와 O_NOFOLLOW·O_EXCL·dir_fd로 symlink·기존 파일 쓰기를 차단한다. bind는 패키징 호스트에서 소켓·symlink·존재를 확인하고 실제 실행 호스트에서 다시 확인해야 한다.

패키지 환경변수는 이름과 secret:// 또는 env:// locator만 표현한다. Phase 4 호출자가 참조별 값을 메모리로 공급한다. 셸·inline Python 입력은 지원하지 않으며 installer build hook은 패키지 실행 승인 시 검토해야 한다.

Compose의 deny 설정과 allowlist 선언을 분리하며 선택적 egress 강제 도구는 구현하지 않는다. rootfs read_only는 호환성 확인에 따라 적용한다. 패키지는 실행 증거를 포함하지 않으므로 pending-validation profile과 false 플래그를 유지한다. Phase 4는 원본 패키지를 수정하지 않고 실행 증거를 따로 저장한다. Manifest 체크섬은 서명이 아니며 승인된 해시와 대조해야 한다.

## 13. Phase 4 구현 인터페이스

- `contracts/runtime.py`: ExecutionApproval, BaselinePlan, RuntimeRecord, BaselineResult. 기존 BenchmarkResult v1.0과 Phase 3 명세 v1.1은 변경하지 않는다.
- `orchestration.baseline.integrate`: manifest·승인 해시·입력 지문·실행 조건·환경 바인딩을 확인한다.
- `BaselineRunner(runtime: Runtime, store: ResultStore).run(...)`: 승인된 사본, 빌드·실행·정리·반복·실패 보존을 조정한다. runtime과 storage는 Protocol로 주입한다.
- `runtime.docker.DockerCLI`: 로컬 Unix Docker Engine을 제어하는 신뢰된 호스트 어댑터. subprocess 목록 인자·cwd·timeout·프로세스 그룹 종료·양쪽 pipe 크기 제한을 적용한다.
- `benchmark.baseline.evaluate`: I/O 없이 RuntimeRecord를 기존 BenchmarkResult로 변환하고 명시적 기대 stdout을 평가한다.
- `storage.baseline.JsonResultStore.save`: 실행 UUID별 결과·계획·승인을 원자적·비덮어쓰기 JSON으로 저장한다.

Package의 false 실행 플래그는 정적 산출물의 상태이며 실제 실행 기록과 별개다. Phase 4 결과는 원본·Harness 버전·소스 bundle·manifest·명세·이미지·실행·승인 ID를 연결한다. 자세한 API·측정 정의·검증 범위와 한계는 [실행 안내](PHASE4_BASELINE.md)를 따른다.

## 14. Phase 5A~5B 데이터와 실측 판단 경계

- contracts/data: 선언·승인·스키마·버전·검증·Metric·Replay 연결. 기존 ResourceLimits·Fact·Metric·ValidationStatus를 재사용한다.
- analyzer/data: AgentProfile 해시를 확인한 AST 관찰·사용자 계약 보완. Agent 실행/데이터 임의 접근 없음.
- data/local: DataSourceAdapter 경계와 실제 로컬 파일 구현. 승인·hash 검증, 고정 descriptor·bounded streaming/buffer, private staging/atomic publication, 불변 artifact·복원/Replay.
- harness/builder: 선택적 prepared_data를 기존 manifest에 포함하며 실제 bytes/schema/count를 재검사한다. optional data_requirement로 pipeline 구성 hash를 Harness 식별에 연결한다. 기본 기존 공개 인자와 무데이터 JSON을 유지한다.
- orchestration/baseline: 기존 승인·검증·실행·저장을 재사용하고 데이터 검증/버전을 연결한다. 자동 후보 적용이나 Agent 코드 수정 없음.
- benchmark/comparison, bottleneck: filesystem/Docker 호출 없는 비교·통계·품질 gate·관측 가설. Agent 유형별 최적화 처방 없음.
- contracts/optimization: 기존 AdaptationCandidate/AgentVersion/ExpectedEffect/CandidateDecision과 연결한 계획·예산·범위·결과 계약. 실행 권한/변경 적용은 false다.

공통 semantic hash는 contracts/base에 두고 기존 harness._utils.content_hash import를 유지한다. Contract metadata의 created_at만 제외하며 데이터 schema의 비즈니스 필드 이름 created_at은 hash에서 제거하지 않는다. BaselineResult·ExperimentConditions에 새 optional 정보만 추가하고 None/빈 값은 기존 JSON에서 생략한다. 자세한 측정 정의와 Linux/패키지 한도는 [Phase 5 안내](PHASE5_FOUNDATION.md)를 따른다.

## 15. Simulator Integration 책임 분리

SimulatorRequirement/Capability/Response는 순수 계약이며 선택적 capability별 지원/미지원/UNKNOWN과 증거 종류를 보존한다. Incubation Engine은 요구사항·실행 결과를 분석/평가하고 Porting Manager에 계약을 전달한다. Porting Manager의 simulator Adapter 경계가 선택·연결·환경 설정/검증·센서/상태 파이프라인·명령 변환·연결 상태/timeout/error를 맡는다. Incubation Engine에서 simulator I/O를 호출하지 않는다.

현재 porting/simulator.SimulatorAdapter는 공통 invoke와 optional 동작 wrappers만 제공한다. 실제 backend가 없으면 성공을 꾸미지 않는다. Mock은 테스트에만 있으며 응답은 SIMULATED다. 실제 Porting Manager의 연결 관리자, PX4/Gazebo/ROS 2/AirSim backend, 하드웨어 에뮬레이션은 구현하지 않는다. 시뮬레이터 상태·센서 dataset과 실제 장비 실측을 혼동하지 않는다.

## 16. Phase 5C~5D Incubation / Porting 경계

Phase 6A 독립 환경은 `contracts/environment` → `porting/dependencies, provisioning` → 고정된 `runtime/provisioning` 또는 기존 DockerCLI 경로로 준비한다. PortingManager가 정적 요구와 정확한 명세·범위·예산 승인을 연결하며 이전 가상환경의 site-packages를 사용하지 않는다. HostHarnessManager는 승인 완료 handle의 자원 예약·상태·종료 확인 경계를 제공하고 Phase 7D에서 메모리 FIFO·취소를 추가했다. venv sandbox·cross-process scheduler가 아니다. 단계별 gate와 복구 제안은 실제 증거를 요구하고 자동 Agent 실행/재시도·운영 배포 권한을 부여하지 않는다. 현재 구현·실증·미완료 경계는 [독립 환경 보고서](PHASE6A_ENVIRONMENTS.md)를 따른다.

`PortingManager.reconcile_environment`는 동일 resolver의 제한된 backtracking으로 lock 순서를 보존하면서 실제 Requires-Dist/Requires-Python/extra/marker 제약을 확인하고 근거 graph를 반환한다. 캐시 메타데이터는 UNBOUND_CACHE이며 archive와 바인딩 전까지 UNKNOWN이다. 선택적 Wheel `metadata_sha256`은 기존 환경 지문을 유지하도록 None일 때 생략하며 Builder가 설치 전에 실제 metadata를 대조한다. 현재 다운로드 경로는 검토 자료 설계만 제공하고 실행 어댑터는 구현하지 않는다. Native 설치·Docker build·SOC 실행 승인은 분리한다. [당시 의존성 검토](PHASE6A_DEPENDENCIES.md)와 [현재 실행 준비](PHASE6A_EXECUTION_READINESS.md)를 따른다.

`PortingManager.search_environment_compatibility`는 같은 resolver를 사용해 검토된 유한 runtime/OS/architecture·optional Backend·분리 경계를 탐색한다. metadata 없는 버전을 배제하고 전체 검색 예산을 제한한다. STATIC_COMPATIBLE/NEEDS_EVIDENCE/CONFLICT/BLOCKED는 정적 판정이며 실행 검증이 아니다. 다른 Python/OS의 정적 분기는 설치용 resolution을 만들지 않아 기존 Builder 지원 범위나 승인을 확장하지 않는다. 분리 후보는 실제 호출 경로·IPC 계약·기능 보존 근거를 요구한다. [탐색 계약과 SOC 결과](PHASE6A_COMPATIBILITY.md)를 따른다.

`PortingManager.resolve_hardware_environment`는 `contracts/distributions`의 검토된 Wheel 후보와 기존 AgentProfile/TargetProfile을 받아 같은 dependency search를 재사용한다. 같은 패키지 버전의 CPU/CUDA Wheel도 archive SHA와 개별 METADATA 근거를 구분하고, marker/extra·상위 버전 제약을 유지한 채 그래프를 다시 계산한다. `RuntimeInfo.python_abi`와 `ResourceCapacity.storage_available_bytes`는 선택 필드로, 기존 JSON에서 생략된 경우 그대로 생략하여 과거 기록·승인 해시를 보존한다. GPU 불명과 CUDA 불가는 구분하고, GPU 패키지를 근거 없이 제거하지 않는다. 공식 URL은 출처 기록이며 네트워크 실행 권한이 아니다. STATIC_FIT도 설치·기능 동등성을 뜻하지 않는다. [하드웨어 의존성 보고서](PHASE6A_HARDWARE_DEPENDENCIES.md)를 따른다.

Phase 6A 준비 API `PortingManager.prepare_harness(agent, host, target, request, output_root=..., prepared_data=None)`는 기존 호환성 평가·명세 생성·Builder를 묶는다. `porting.soc`는 실제 SOC 소스를 정적으로 준비하는 전용 진입점이며 실행·승인·최적화는 수행하지 않는다. 현재 제한과 준비 산출물은 [Real SOC 보고서](PHASE6A_REAL_SOC.md)에 기록한다.

선택적 `support_files` 해시와 Builder의 같은 이름의 bytes 인자는 검토한 Harness 평가 파일을 Agent payload와 분리한다. readonly `harness/` 파일과 명세 hash를 검증하고 Porting Manager가 후보에도 같은 파일을 보존한다. 선택적 PROJECT `resolved_requirements`는 정확한 package versions를 고정하며 기본 미지정 동작/JSON은 유지한다. BaselinePlan의 선택적 evaluator_sha256은 별도 의미적 평가기 버전을 비교 조건에 연결한다. 이 준비 정보는 실행 권한을 부여하지 않으며 인라인 Python·Shell 금지는 유지한다.

Phase 6A의 `contracts.equivalence`와 `benchmark.equivalence`는 정확한 SOC 커밋·source/input/artifact/config/evaluator/dependency 지문과 새 Native/Container Run ID를 비교한다. 고정 수치 오차(`atol=1e-6`, `rtol=1e-5`)와 정확한 정책·상태 의미 지문을 분리한다. 10개 확인 항목의 NOT_TESTED/UNSUPPORTED/실패는 최적화 적격 판정을 막는다. 이는 비교 함수의 계약이며 기존 범용 IncubationEngine에 SOC 전용 정책을 삽입하지 않는다. 실제 SOC 증거 생성·후속 실행 연결은 승인 후 검증해야 하며 이전 SOC 검증 보고서는 새 관측으로 받지 않는다. Porting의 `soc_artifacts`는 pin된 공식 Catalog의 10개 파일만 해시 검증·읽기 전용 복사하며 모델을 로딩하지 않는다.

IncubationEngine.run/adapt는 Baseline→Diagnose→Hypothesis→Plan→Execute→Measure→Evaluate→Select를 제한 예산으로 조정한다. CandidateExecutor는 기존 BaselineRunner/runtime/storage를 재사용하며 PortingService에 새 package를 요청한다. PortingManager가 기존 LocalFilePipeline 연결·버전 준비·CompatibilityEngine·Harness packaging과 optional SimulatorAdapter/Mock 검증을 담당한다.

과거 계획 전용 계약은 false 권한 그대로 유지하고 contracts/adaptation의 exact 승인·Patch·결과·보고서를 추가한다. source/network/privilege/mount 정책과 원래 package는 변경하지 않는다. 성공 후보는 새 immutable package와 ACCEPTED AdaptationCandidate/품질 증거로 연결하며 자동 운영 배포하지 않는다. pipeline version 불일치는 INVALID, 측정/품질 부족은 INCONCLUSIVE다. 실제 API·예산·rollback reference·한계는 [Phase 5C~5D 안내](PHASE5_INCUBATION.md)를 따른다.

## Phase 6A Source Wheel 정적 준비 경계

PortingManager는 SourceWheelBuilder의 고정 소스/Backend/도구 해시 기반 계획과 산출물 검증, InstallationReadiness를 제공한다. 당시 계획 전용 범위의 후속으로 아래 Secure Build 실행 어댑터를 추가했다. wheel_policy 계약은 정확한 배포 URL 승인과 .pth 정적 분석·범위가 제한된 예외·별도 startup observer 증거를 구분하며 기본 거부를 유지한다. 실제 설치/빌드 승인, 격리/자원 강제 및 미완료 사항은 [상세 경계](PHASE6A_WHEEL_READINESS.md)에 기록한다. 도메인 계층에 subprocess나 downloader를 추가하지 않았다.

후속 Secure Build 경계: 기존 정적 계약을 보존하고 `contracts/secure_build`와 PortingManager의 준비/실행 facade, `runtime/build_sandbox`를 추가했다. 정확한 envelope 승인과 단일 사용 ledger, hash 재검증, 실제 cgroup/RO/network/권한 probe 이후에만 고정 native Backend를 실행한다. host 설치·기존 venv 재사용·Agent import는 없다. 초기 Fixture·실패·수정 이력은 [구현·신뢰 경계](PHASE6A_SECURE_BUILD.md)에 보존한다. 이후 source Wheel 4개를 포함한 총 39개 무결성과 제한된 Setuptools Hook PASS 기록은 [현재 로컬 상태](LOCAL_FEATURE_FIRST.md)를 따른다. 전체 SOC 설치·자연 시작·추론·기능 동등성은 미검증이며 이번 검토에서 실행하지 않았다.

## Phase 8D Runtime 복구

기존 실제 실행 플랫폼에 source/approval/policy-bound Runtime Identity, append-only 실행 저널,
명시적 읽기 전용 Docker 관측·승인 기반 재연결/종료 조정과 중앙 CLI 조회를 연결한다.
SQLite와 외부 Docker 효과는 원자적이지 않으며, UNKNOWN 예약과 orphan 경계를 보존한다.
[복구 명세](PHASE8D_RUNTIME_RECOVERY.md)의 구현/오프라인/실제 Container 검증 수준을 구분한다.

## Phase 8E 공통 운영 모드

[Dual-mode 명세](PHASE8E_DUAL_MODE.md)를 따른다. Personal/Server는 같은 Platform/Host/Porting/Incubation/SQLite를 사용한다. 정적 준비·오프라인 검증과 실제 개인/서버 E2E 인수는 별개다. Portable 의존성 lock 및 서버 인증은 미검증/후속 범위다.

## Phase 9A 대화형 인터페이스

LLM Provider → InteractiveOrchestrator → 승인된 CoreTools → 기존 Analyzer/Generator/Builder/Porting 경로다. 모델 Tool에는 Shell·Runtime 실행을 노출하지 않는다. 실제 실행은 사용자 전용 검토 명령에서 기존 Host/Runtime으로 넘긴다. SQLite는 별도 LLM_SESSION_V1/LLM_BUDGET_V1 payload로 동일 트랜잭션·Audit 저장소를 재사용한다. [구현 경계](PHASE9A_INTERACTIVE_CLI.md)를 참고한다.

## Phase 10A DecisionAdvisor

[DecisionAdvisor 명세](PHASE10A_DECISION_ADVISOR.md)에 따라 기존 Compatibility/Evaluator 옆에 선택적인 Disabled/Mock 참고 평가를 연결한다. 기본 비활성, EVALUATED 거부, 기존 후보 순서·채택·승인 불변이다. 결과는 기존 Session/SQLite Audit로 저장하며 실제 Laya Runtime과 CPU worker는 별도 승인·구현 대상이다.


## Phase 10A-R1 ReasoningSupport

[ReasoningSupport 명세](PHASE10A_R1_REASONING_SUPPORT.md)에 따라 Laya는 숫자형 추론 참고 신호만 제공한다. OpenAI는 새 Privacy/CONNECT 검토 후 신호를 참고하거나 다른 판단을 제안할 수 있으며, 최종 Compatibility/Evaluator·Baseline·사용자 승인 경계는 유지한다. Disabled 공개 API/기존 경로·Mock Responses 후속 승인·SQLite 재개·Prompt Injection 차단을 검증한다. 실제 모델 다운로드/추론·CPU Worker는 Phase 10B 별도 승인 대상이고 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.


## Phase 10B CPU Worker Readiness

[CPU Worker 명세](PHASE10B_LAYA_CPU_WORKER.md)에 따라 기존 Docker Sandbox·Host Manager·SQLite Audit를 재사용하는 단일 CPU 모델 Worker의 계약·실행 어댑터·Mock 검증을 추가한다. 기본 Laya Adapter는 비활성/미승인 상태를 유지하고 WorkerRequest의 정확한 별도 TOOL 승인을 요구한다. 모델/구현 해시·입력/출력·CPU/RAM/PID·네트워크·Namespace·종료 확인과 예약 보존을 검증한다. 실제 Worker·모델 다운로드/추론·메모리 실측은 별도 승인 전까지 NOT_TESTED/BLOCKED이며, 기존 Core/Evaluator/Approval/Runtime 정책과 Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

Phase 10B 추가 Scoring은 INITIAL/ADAPTATION에 공통 3후보 계약을 사용한다. 기존 Compatibility가 FIT/PASS로 검증한 집합만 평가하고, 전부 부적합하면 BLOCKED와 새 CONNECT 필요를 반환한다. 후보 집합·실측 Baseline·Model/정책 지문을 결합하며 점수로 설정/채택/승인을 변경하지 않는다. [세부 계약과 Phase 10C 계획](PHASE10B_LAYA_CPU_WORKER.md)을 따른다.

## Phase 10C — Scoring Benchmark Readiness

[Phase 10C 명세](PHASE10C_LAYA_BENCHMARK.md)에 따라 CPU4/RAM4GiB INITIAL 및 합성 병목 ADAPTATION Fixture, 동일 후보 집합의 A/B/C 비교 계약을 검증한다. 합성 관측은 SIMULATED로 보존하고 실제 Worker는 거부한다. Worker 수 설정 인터페이스가 없는 M3는 UNKNOWN으로 제외한다. 모델·전체 CPU 의존성·격리·성능 실측이 없으면 BLOCKED_NOT_EXECUTABLE이며 실제 다운로드/설치/추론/API는 별도 승인 대상이다. Core/Evaluator/승인/Phase 6A 경계를 유지한다.

## Phase 10C-R1 — Model / Runtime Readiness

[공급망·Runtime 준비 명세](PHASE10C_R1_MODEL_RUNTIME_READINESS.md)에 따라 모델 파일 전체 bytes/Git digest와 CPU Wheel 후보를 고정하고 기존 Wheel의 RECORD를 스트리밍 감사한다. 메타데이터 후보·로컬 파일·native 실행 검증을 구분한다. 전체 SHA-256/원본 Wheel closure/2GiB Peak RSS/실제 namespace·cgroup 근거가 없으면 BLOCKED_NOT_EXECUTABLE이며, readiness 보고서는 실행 승인이 아니다. 기존 Worker/Scoring/Core/Approval 정책을 유지한다.

## Personal Laya CPU Worker (10C-R2-R1)

[전용 uv 프로젝트/로컬 Worker](PHASE10C_R2_R1_PERSONAL_LAYA.md)는 기존 Worker/Host/SQLite/추론 함수를 재사용하는 선택적 Personal backend다. 기존 관리형 Worker의 Docker·Namespace 검증은 그대로 유지한다. Personal 요청은 독립 operation과 정확한 TOOL 승인, 환경/Lock/모델 지문에 결합하며 venv를 Sandbox로 표시하지 않는다. 실제 설치/모델 확보/첫 추론과 OpenAI 후속 CONNECT는 별도 승인이다.
