# Phase 8B — 실제 실행 플랫폼 통합

진행 중인 구현·인수 기록이다. 구현과 STATIC/MOCK/LOCAL_PROCESS/CONTAINER/SERVER 검증을
분리한다. Phase 6A 설치 **BLOCKED / 전체 INCONCLUSIVE**를 유지한다. 과거 실행 승인을
수정된 구현에 재사용하지 않는다. 새로운 실제 실행 인수는 정확한 검토 자료의 별도 승인이 필요하다.

## 기준 상태와 확인된 연결 공백

- HEAD / 로컬에 보관된 origin/main: ee2af0376fea257efcde3e99c5fb2c854d737424.
  fetch/pull하지 않았으므로 원격 서버의 현재 상태를 검증한 것은 아니다.
- 기존 미커밋 소스·설정·문서·테스트 214개를 사본/hash로 보존했다. 이번 작업 전에 전체
  오프라인 pytest를 다시 실행해 1269 passed / 40 skipped, 253.19초를 확인했다.
- Phase 8A 소형 Agent Docker 6건 통과는 실제 Container 증거다. 새 임의 Agent·SOC·서버
  검증이 아니며 당시 Python image metadata는 3.12.15다. 기존 Wheel/모델/승인/실패 자료는 보존한다.
- 기존 CentralHarnessManager와 SQLite/CLI는 명시적으로 SIMULATED checkpoint만 취급한다.
  이 모델의 SIMULATED 값을 실제 실행으로 바꾸는 방식은 사용하지 않는다.
- 기존 CandidateExecutor는 BaselineRunner를 주입받으므로 Host 기반 runner adapter를 주입해
  기존 계획/비교/반복 엔진을 유지할 수 있다. PortingManager에 실행 권한을 추가하지 않는다.
- 기존 보고 Collector/Schema/Sequence/Ack/Outbox/Host 연결을 재사용하되, 로컬 실측 출처와
  Mock 출처를 분리해야 한다. 해시를 인증된 네트워크 통신으로 해석하지 않는다.

## 통합 작업 순서와 재개

1. IntegrationContext·별도 작업 승인·환경/실행/결과 문맥 계약과 지문 검증.
2. 기존 SQLite 저장·Host/보고 checkpoint 코덱의 재사용과 실제 실행 payload 구분.
3. Agent onboarding → 기존 Analyzer/Hardware/Porting/Builder의 공통 준비 진입점.
4. Host FIFO를 통한 실제 실행·영속 intent/barrier·확인된 종료·UNKNOWN 복원과 명시 재조정.
5. 기존 CandidateExecutor/IncubationEngine에 Host 기반 실행 경로를 주입.
6. 실제 Runtime 문맥의 중앙 조회·로컬 보고 수신/주기·CLI 읽기/실행 명령 분리.
7. 로컬 파일/메모리 연결·역압·시간/재시도·Provenance와 Tool capability 경계.
8. 오프라인 실패/복구 회귀, 문서/설정 정합성, 새 Docker 통합 인수 승인 자료.

진행 상태는 `artifacts/phase8b-integration-20261016/progress.json`에 기록한다.
20개 모듈의 기존 API·구현/검증 수준은 `module-inventory.baseline.json`, 전체 공개 API는
`public-api-inventory.json`, 문서 지문은 `document-inventory.json`에 보관한다.
중단 후 이 기록·Git 상태·현재 입력 지문을 확인하고 마지막 완료된 단계부터 재개한다.
이 목록을 완료 표시나 실행 승인으로 사용하지 않는다.

## 구현한 호출 경로

- `PortingManager.onboard_agent`: 경로/link/파일 수 검증 → 기존 AgentAnalyzer(요구사항 포함)
  → HardwareHarnessPlan/ConnectionSpecificationPlan → 기존 prepare_harness/Builder →
  OnboardedAgent. 분석 과정에서 Agent를 import/실행하지 않는다. 소스·Target·요구사항·환경·연결·패키지
  지문을 묶고 원본과 출력 경로가 겹치지 않도록 한다.
- `IntegratedHarnessPlatform`: 기존 HostHarnessManager/FIFO, ManagedBaselineHandle,
  CentralReportCollector/PeriodicReportScheduler와 SQLiteHarnessStateStore를 합성한다.
  PortingManager에는 실행 권한을 부여하지 않는다. 중앙 Manager의 명시적 `execution_platform`와
  `inspect_execution_read_only` 진입점을 추가하며 기존 Mock API/JSON은 유지한다.
- `HostBaselineRunner`는 기존 BaselineRunner.run 호출 계약을 받아 모든 반복을 Host FIFO로 보낸다.
  전체 반복의 정확한 티켓을 먼저 확인한다. 워밍업/회차를 승인된 BaselinePlan에 기록하며 원본 측정값은
  수정하지 않는다. UUID·실행/계획/패키지의 의미 해시가 일치해야 한다. 공통 content_hash가 원래 제외하던
  직렬화 메타데이터 created_at 차이는 새 승인 범위나 다른 만료·ID를 허용하지 않는다.
- 기존 CandidateExecutor/IncubationEngine/가설 생성/Planner/Evaluator/예산/중복 방지를 재사용한다.
  검토 후 다시 생성해 Manifest가 바뀌는 문제를 막기 위해 PortingManager가 사전 생성한 immutable 후보
  패키지만 ReviewedCandidatePorting으로 제공한다. 기존 validate_patch와 공통 데이터 변경 검증을
  다시 적용한다. CandidateAuthorization은 별도 Docker/실행/종료 티켓을 대체하지 않는다.
- 실험 JSON은 기존 JsonExperimentStore의 원자적·배타적 저장을 쓰고 SQLite에는 해시/ID/Run 참조를
  추가한다. Baseline과 후보 결과는 Host Receipt 원문·해시와 대조한다. DB 참조 저장 실패 시 JSON을
  삭제하거나 게시 성공으로 처리하지 않는다. 불명 외부 효과는 전체 적응 세션을 중단시켜 수동 조정을 요구한다.

## 권한·환경·배포 경계

`IntegrationApproval`은 기본 REQUESTED다. BUILD_IMAGE, EXECUTE_AGENT, TERMINATE_AGENT는
각각 정확한 request subject와 만료에 묶인다. 일반 facade는 REQUESTED를 승인으로 바꾸지 않는다.
신뢰된 로컬 CLI의 명시적 명령과 정확한 파일 SHA가 외부 운영자 승인을 기록한다. 이는 디지털 서명이나
원격 사용자 인증 구현이 아니다. 로컬 UID·DB/private directory 소유권을 신뢰하는 인터페이스다.
Agent 코드 변경·환경 설치·네트워크·Tool 호출·운영 교체 권한은 여기서 파생하지 않는다.

현재 실제 Runtime 경로는 고정된 로컬 Linux image의 제한된 Container trial이다. Dockerfile은 기존
Builder의 canonical renderer와 일치해야 하며 NONE 또는 별도로 승인된 PREINSTALLED만 허용한다.
원본 코드/개발 venv/site-packages를 컨테이너에 mount하지 않는다. 의존성 설치가 필요하면
ENVIRONMENT_NOT_READY로 차단한다. 기존 Secure Offline Installer의 ephemeral 검증 결과를
영속 환경 READY로 바꾸지 않는다. SOC 39개 Wheel 설치·.pth 자연 시작·ABI·3모델은 계속 미검증이다.

읽기 전용 prepared data와 해시가 고정된 support files는 새 scope의 별도 옵션으로만 허용한다.
Host bind mount, 임의 환경값, 네트워크, 권한 상승은 현재 통합 실행 경로에서 차단한다. 원격 API/DB/SDK,
인증 Credential, Agent→Host Tool IPC는 지원 완료가 아니며 추가 Adapter/승인이 필요하다.
로컬 metadata Tool은 신뢰된 Host의 명시적 읽기 전용 작업이며 SOC Tool 우회 경로가 아니다.

- `examples/platform.local-wsl.json`: 소형 명시적 예산과 공유 User Namespace trial 선택.
  이 파일만으로 실행 승인되지 않는다.
- `examples/platform.linux-server.json`: 별도 User Namespace가 기본 필수다. 현재 Adapter가 이를
  증명하지 못하므로 실행을 차단한다. 서버/운영 인증/다중 서버 검증을 완료로 표시하지 않는다.
- Host admission은 Linux affinity/cgroup allocation ceiling와 MemAvailable/cgroup remaining을
  별도로 샘플링한다. CPU idle 보장이나 오래 유효한 예약 보장이 아니다. UNKNOWN은 신규 실행을 막는다.
- Agent CPU/RAM/PID는 Docker runtime 정책으로 검사한다. COPY-only 로컬 이미지 빌드 worker의
  CPU/RAM cgroup 상한, Docker daemon 전체 디스크 quota는 증명하지 않았다. 이미지 빌드 승인 자료에
  이 차이를 명시하며, Agent 제한을 build worker 제한으로 주장하지 않는다.

## 영속 실행·복구

새 real payload는 `REAL_PLATFORM_V1`이다. 기존 SIMULATED DB를 자동 변환하지 않는다. SQLite의
기존 private path/동시 소유자 제한/트랜잭션/스키마/체인 검증을 그대로 사용하며 코덱만 공유한다.
승인 소비·예약을 process start 전에 저장하고, Worker는 daemon/image/container ID와 문맥 label을
기록한다. 실행 Receipt를 먼저 영속화한 뒤 Host가 종료·정리를 확인하여 예약을 반환한다.
보고 수신은 이 반환 경로를 호출하지 않는다. 한 Runtime 인스턴스를 미완료 Run들이 공유하는 실수를 차단한다.

재시작은 큐·예약·승인 소비·보고 sequence/outbox를 복원하되 활성 Runtime은 UNKNOWN이다.
자동 dispatch/재실행/ACK 성공 승격은 없다. `reconcile_runtime`은 정확한 Docker 도구·현재 구현·daemon ID·
container ID·image·문맥 label·격리 정책을 확인해 기존 process에만 연결한다. 별도 현재 종료 승인은
종료/정리와 취소 판정을 허용하며 감사에 남긴다. Receipt가 없는 종료를 기능 성공으로 추정하지 않는다.
실제 프로세스 crash/reconnection은 새 Docker 승인 후 별도 인수가 필요하다. Receipt 복원만으로 현재
daemon의 종료/부재가 증명되었다고 판단하지 않아 예약을 유지한다.

DB와 Docker 효과는 원자적 단일 트랜잭션이 아니다. 중단 창은 UNKNOWN/소비된 intent로 남긴다.
DB 실패 후 세션은 fail-closed이며 자동 추가 실행하지 않는다. 읽기 전용 조회는 DB 생성/복구/Migration/
소스 읽기/daemon 접근을 하지 않는다. writer 소유 중에는 기존대로 BUSY다. 로컬 체인은 외부에
인증된 Audit 또는 같은 UID/DB 소유자 침해 방어를 의미하지 않는다.

## 연결·보고

기존 LocalFilePipeline의 CSV/JSON/JSONL, schema/원본 hash/버퍼/변환/Replay를 유지한다.
PortingManager.open_memory_channel은 정확한 연결 계획을 재검증한 뒤 별도 READ_DATA/WRITE_DATA
승인으로 bounded local channel을 연다. 레코드/바이트 상한, 역압, timeout, 종료/drain, source/sequence/
payload hash, 큐 지연/처리량과 health를 제공한다. 원자적 JSONL sink는 별도 경로/용량 승인과 배타적
게시를 요구한다. 소비 완료와 durable sink 게시 성공은 서로 다른 사실이다.

`invoke_local_metadata`는 연결 지문과 승인된 capability를 확인하고 built-in 파일 metadata 또는 등록된
로컬 service 상태만 조회한다. timeout은 로컬 정규 파일 읽기 사이의 협력적 deadline이며 커널의 막힌 I/O를
강제 종료한다고 주장하지 않는다. 사용자 Python callback/Shell/외부 API를 Tool로 실행하지 않는다.

기존 SecurityReport/주기/Sequence/Envelope/hash/Ack/Nack/STALE/중복/재전송을 재사용한다.
LOCAL_UNAUTHENTICATED 출처는 해당 실제 Runtime binding과 구분하며 인증된 네트워크가 아니다.
보고 provider는 신뢰된 읽기 전용 Host adapter로 명시적으로 주입한다. 일반 Agent가 SOC 보고를
만들지 않으면 UNKNOWN이다. Runtime health나 Mock 보고서를 실제 SOC 보고로 변환하지 않는다.
`service_once`/`tick_reports`는 호출자 구동이며 자동 Agent 시작을 포함하지 않는다.
SimulationSession은 기존 선택적 SimulatorAdapter에 session/time/topic/schema/provenance를 연결하는
계약이다. 실제 시뮬레이터 설치·연결은 NOT_TESTED다.

## CLI와 Python API

읽기 전용 명령은 기존 DB만 열며 실제 실행 이력과 현재 liveness UNKNOWN을 구분한다.
추가 `benchmark list`/`optimization list`도 Receipt 참조·측정 scope/결정만 출력하며 raw 로그·소스·Credential은
출력하지 않는다. Mock DB에는 real payload용 조회를 강제로 적용하지 않는다.

```bash
./aah status --db /absolute/private/central.sqlite --json
./aah harness list --db /absolute/private/central.sqlite
./aah harness inspect HARNESS_UUID --db /absolute/private/central.sqlite --json
./aah host resources --db /absolute/private/central.sqlite
./aah security stale --db /absolute/private/central.sqlite
./aah benchmark list --db /absolute/private/central.sqlite --json
./aah optimization list --db /absolute/private/central.sqlite --json
./aah audit list --db /absolute/private/central.sqlite --limit 50
```

명시적 변경 명령은 `platform`을 첫 하위 명령으로 사용한다. 부모 디렉터리는 사전 준비된 0700의 private
디렉터리여야 하며 출력 디렉터리도 실행 전에 소유자가 별도로 준비해야 한다. init은 새 real DB만 만든다.
다음은 구문 예시이며 실행 승인 또는 실행 결과가 아니다.

```bash
./aah platform init --db /absolute/private/central.sqlite --configuration examples/platform.local-wsl.json
./aah platform onboard --db /absolute/private/central.sqlite --input onboarding.json --output registration.json
./aah platform register --db /absolute/private/central.sqlite --registration registration.json
./aah platform submit --db /absolute/private/central.sqlite --request execution.json --approved-sha256 REVIEW_SHA256
./aah platform run --db /absolute/private/central.sqlite --request execution.json --approved-sha256 REVIEW_SHA256 --execute-approved
./aah platform dispatch --db /absolute/private/central.sqlite --request execution.json --approved-sha256 REVIEW_SHA256 --execute-approved
./aah platform cancel --db /absolute/private/central.sqlite --run-id RUN_UUID --approval termination.json --approved-sha256 APPROVAL_SHA256
./aah platform reconcile --db /absolute/private/central.sqlite --run-id RUN_UUID
```

onboard가 이미 등록했다면 register를 다시 실행하지 않는다. submit은 시작하지 않고 run은 새 요청을
등록·시작한다. 기존 QUEUED 요청에는 dispatch를 사용한다. 다른 FIFO 선행 요청을 자동으로 시작하지 않는다.
reconcile CLI는 Receipt만 검사하며 실제 reconnect/명시적 cleanup은 Python의 `reconcile_runtime` API다.
CLI를 실행한 로컬 UID를 신뢰하며 원격 인증/권한 서버를 제공하지 않는다.

Python 진입점은 `PortingManager.onboard_agent`, `IntegratedHarnessPlatform.register/submit/dispatch_next`,
`baseline_results`, `incubation_engine(...).run/adapt`, `register_report_source/tick_reports/service_once`,
`management_view`, `reconcile_runtime`이다. 정확한 원본·결과·승인 파일은 별도 private 산출물로 관리한다.

## 테스트·인수 순서와 현재 한계

기준: 이번 작업 전 전체 오프라인 1269 passed /40 skipped. 추가 검증은 기존 엔진의 연결·실패 경계를
검사하는 오프라인 주입 테스트다. 이 주입 결과는 실제 Agent 성능/실측 성공의 증거가 아니다.
다중 큐 테스트에서 Runtime factory의 같은 인스턴스 재사용과 Receipt hardlink 검증 누락을 발견하여
차단하고 회귀를 추가했다. 새 중앙 view의 가상 clock 역전 문제와 의미적으로 같은 승인 metadata 시각
차이로 티켓이 거부되던 문제도 수정했다. 최종 테스트 결과는 별도 완료 기록과 로그를 따른다.

1. 오프라인 계약/회귀, lint/format/diff 검사.
2. `examples/prepare_integrated_runtime_review.py`로 기존 소형 Agent·로컬 pin image·구현/Driver hash·
   명령·자원·출력 경로를 고정한 **새 요청** 생성. 준비는 이미지 build/start/pull하지 않는다.
3. 별도 사용자 승인 후 `tests/integration/test_integrated_runtime.py`로 워밍업 1회와 새 Baseline 3회, 비정상 종료·Timeout·OOM·Host 취소·격리 5건을
   Host FIFO/SQLite 경로에서 총 9회 각 1회 순차 실행. 첫 실행은 명시적 CLI를 검증한다. 첫 실패에서 중단, 재시도 없음.
4. 새 실측을 기존 Bottleneck/Hypothesis/Planner에 제공하고 실제 근거가 있는 후보 패키지·정확한 새
   실행 요청을 검토한다. 후보 2개를 근거 없이 사전 고정하거나 기존 결과로 개선을 주장하지 않는다.
5. 실제 후보/정책/성능/변동성·Runtime crash/reconnect·SOC·서버 인수는 별도 실측과 승인으로 검증.

2026-10-19 승인된 9건은 실제 Container 실행을 완료했다. normal 워밍업+3회, 비정상 종료,
Timeout, OOM, Host 취소, 격리의 각 Receipt/종료/예약 반환/정리를 확인했다. 근거는
`artifacts/phase8b-integration-20261016/runtime-review-final/execution-evidence-20261019/verification-report.json`이다.
해당 승인 범위는 VERIFIED, 플랫폼 전체는 PARTIAL이며 새 Phase 8C 후보 실행 승인이 아니다.
일반 의존성 Agent의 영속 환경 publish, 외부 인증 Tool/API/DB, SOC 실제 보고/추론, 실제 Runtime 재연결,
별도 User Namespace, 수명 전체 CPU/RAM peak, 다중 서버는 미완료 또는 미검증이다. 전체 운영 가능/VERIFIED로
보고하지 않는다. Phase 6A 설치 BLOCKED / 전체 INCONCLUSIVE를 유지한다.

새 Host-backed 후보 경로는 기존 Evaluator의 선택적 `require_resource_evidence=True`를 사용한다.
Latency/기능 기준이 통과해도 최종 CPU 총량과 수명 RAM peak의 충분한 반복 측정이 없으면
`FINAL_CPU_OR_LIFETIME_MEMORY_EVIDENCE_UNKNOWN`으로 INCONCLUSIVE다. 기존 저수준 API의 기본
정책/기록 읽기는 유지한다. 현재 Docker 관측 하한·표본 최대는 이 최종 지표를 대체하지 않으므로,
실제 후보 채택에는 추가 telemetry 인수가 남는다. Mock/정적 결과로 이 조건을 면제하지 않는다.

Host admission의 cgroup2 전체 hierarchy root에는 cpu.max/memory.max가 정상적으로 없을 수 있다.
mountinfo에서 전체 root 노출과 cpu/memory controller를 확인한 경우에만 이 부재를 구분한다.
child 파일 누락·권한 오류·숨겨진 ancestor는 계속 UNKNOWN이다. 새 회귀 4건과 현재 WSL 샘플을
확인했으며 호스트 설정이나 제한값은 변경하지 않았다. 초기 준비 중 상대 docker 경로의 파일 해시 조회
실패도 보존하고 실행 파일을 PATH에서 절대경로로 고정했다. 이 실패에서 컨테이너는 실행하지 않았다.

서버 인수 전에는 독립 환경 publish/Native ABI, cgroup 최종 telemetry, 별도 User Namespace,
실제 Runtime crash/reconnection, 인증된 보고 전송, 디스크 quota/장시간/동시 부하를 별도로 검증한다.
Source Wheel 4개·외부 Wheel 35개·모델 10개를 확인해도 SOC 실제 실행이나 해당 인수가 완료되는 것은 아니다.

기존 수동 ACK 조정은 Scheduler 소유의 공통 로직으로 옮겨 Mock/real facade가 함께 사용한다.
`reconcile_report_delivery`는 정확히 저장된 ACK만 확인하고, 없으면 DELIVERY_UNKNOWN을 유지한다.
재시작 후 `resume_reports`는 source fingerprint·읽기 전용 provider·확인된 RUNNING을 요구한다.
조정만으로 보고 재전송이나 Agent 재실행을 예약하지 않는다. Registry Audit·보고 시계·sender/receiver
sequence도 실제 payload에서 검증한다. 서비스 등록값은 declared_available로만 보존하고 실제 Health로
승격하지 않는다. 보고 Source가 없으면 가상의 heartbeat/Audit 또는 반복 DB commit을 만들지 않는다.

현재 작업의 변경 소유권/목록과 원본 사본은
`artifacts/phase8b-integration-20261016/change-ownership-and-preservation.json` 및 `before/`,
작업 전용 diff는 `this-stage-only.patch`에 기록한다. 이전 미커밋 변경 전체를 Git diff와 혼동하지 않는다.
최종 코드 검토 자료는 `runtime-review-final/execution-approval-request.json`과 `REVIEW.md`다.
이전 준비 실패/중간 요청은 덮어쓰지 않으며 최종 요청만 별도 승인 대상으로 한다.
