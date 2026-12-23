# Phase 10B — Laya CPU Worker Readiness

독립 Worker의 코드·계약·Mock 검증 범위다. 실제 모델 다운로드·설치·추론 및 Docker Worker 실행은 하지 않는다. 공개 API를 유지하며 설치된 frozen CLI 환경은 변경하지 않는다. Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## 구조와 재사용

```text
명시적인 WorkerRequest + 새로운 정확한 TOOL 승인
  → 소스/manifest 계약/경로/예산 검증
  → 기존 SQLite 단일 소유자 ledger에 RESERVED 원자적 저장
  → private staging에 검증된 모델·엔진 스냅샷
  → 기존 HostHarnessManager의 단일 슬롯 자원 예약
  → DockerBuildSandbox + DockerCLI의 독립 CPU 프로세스
  → 실제 cgroup/권한/Namespace probe → 입력 재검증 → lazy Laya load
  → 제한된 숫자 출력 검증 → 프로세스 종료 및 staging 정리 확인
  → WorkerReceipt + 기존 SQLite Audit
  → 기존 DecisionAdvisor / ReasoningSupport
  → Privacy 검토 + 새로운 CONNECT 승인 → OpenAI 참고 판단
```

새 Scheduler·Harness Engine·Evaluator를 만들지 않는다. `LayaWorkerExecutor`는 기존 Host Manager의 start/stop/mark_unknown과 `sample_admission_pool`을 사용한다. 공유 Manager는 max_concurrent=1이어야 하며, 기존 FIFO 대기·예약과 경합하면 우회하지 않는다. 운영자는 동일한 공유 Manager 및 고정 Worker ledger를 사용해야 한다. 독립 Manager/ledger를 임의 생성한 여러 프로그램까지 호스트 전역 단일 실행을 보장하는 분산 조정 기능은 없다.

실제 Worker backend는 기존 Docker Sandbox를 재사용한다. venv 또는 제한 없는 subprocess를 Sandbox로 간주하는 경로는 제공하지 않는다. Docker/이미지/별도 User Namespace를 검증하지 못하면 실행 불가다. 서버급 격리 시스템이나 Native fallback을 새로 만들지 않았다.

## 계약과 호출 가능한 API

`contracts/laya_worker.py`는 ModelFile, WorkerPlan, WorkerRequest, WorkerOutput/Score, WorkerReceipt, WorkerState/Audit를 정의한다. Request에는 모델 root·전체 파일 크기/SHA, Model ID/revision/hash, 이미지 ID·Docker 실행 파일 hash·Python 버전, 전체 AAH Python 구현 hash, 요청·출력·ledger 경로 및 예산이 결합된다. 모델 manifest는 총 2GiB 이하이며 weights/config/tokenizer/encoder 필수 파일을 포함해야 하고 예상 밖 파일·중복·실행 스크립트·경로 이탈을 거부한다.

실제 Python 진입점은 `LayaWorkerExecutor.run(request, approval)`이다. 기존 IntegrationApproval의 TOOL scope는 `request.digest`에 정확히 결합되며 operation은 LAYA_CPU_REASONING_ONCE다. inspect_hardware TOOL이나 CONNECT 승인을 재사용할 수 없다. 승인 검증 전 모델 접근·ledger 생성·Docker 호출을 하지 않는다. 이전 승인 파일로 실행하는 CLI 명령을 추가하지 않았다.

`LayaAdapter()` 기본 생성은 계속 unavailable이다. 실제 연동은 검토된 configuration/request/approval와 Executor를 명시적으로 주입해야 한다. Configuration의 모델·정책·시간·RAM 한도와 Worker 계획이 맞아야 한다. 부모 Deadline이 지원되는 POSIX main thread에서만 실행하며 지원 여부는 예약 전에 검사한다. 현재 Service의 Timeout 상한은 30초이므로 일반 ReasoningSupport 연결에서는 Worker 계획도 30초 이하로 고정한다. 독립 WorkerRequest의 더 긴 계획을 기본 CLI에 자동 적용하지 않는다.

성공 시 기존 score 필드와 함께 raw_score 및 BINARY_SIGNAL을 기록한다. 원래 숫자를 정규화·보정하지 않는다. Model/Input hash, Receipt SHA, Worker status, 실행 시간을 ReasoningSupport에 연결하며 Calibration은 UNCALIBRATED, Uncertainty는 UNKNOWN이다. 비활성/기존 Mock 직렬화에는 optional 필드가 나타나지 않는다. 점수는 후보 채택·Compatibility 승격·사용자 확인·Baseline 교체 권한이 아니다.

## 프로세스·네트워크·자원 제한

| 항목 | 구현 경계 / 검증 수준 |
|---|---|
| Lazy Loading | 부모는 torch/laya를 import하지 않음. 승인된 child의 입력/격리 검증 이후에만 import/load. 실제 모델 실행 미검증 |
| 동시성 | 기존 Host Manager 슬롯 1, Executor Lock, 단일 소유자 SQLite ledger. 모델은 요청마다 하나 로드 후 프로세스 종료 |
| CPU | Docker quota 1 core, OMP/MKL/OpenBLAS 및 torch intra/inter-op thread 1. affinity 수를 idle CPU로 간주하지 않음 |
| RAM | cgroup memory.max와 swap=0을 probe. 후보 RSS 상한 2GiB, 계약 최대 3GiB. RLIMIT_AS는 별도 virtual address 상한이며 RSS 측정으로 주장하지 않음 |
| PID | 16, 실제 pids.max 확인. 모델이 생성하는 native thread도 포함 |
| 시간 | 기존 bounded deadline과 Docker attach Timeout 재사용. 초기화 포함 요청 시간·cleanup 시간을 구분. 자동 재시도 없음 |
| 입력/출력 | Context 기본 16KiB, 전체 envelope 최대 128KiB, stdout 기본 32KiB, 최대 후보 4개, sequence token budget 명시 |
| 격리 | network=none, 별도 user namespace 실제 비교, 비특권 UID10001, read-only root와 입력, cap-drop ALL, no-new-privileges, seccomp probe |
| 쓰기 | 16MiB 전용 /output tmpfs. 기존 Python·Conda·SOC·홈·Docker socket을 mount하지 않음 |
| Credential | Worker용 Docker CLI도 최소 env만 전달. Image env allowlist 검사, HF_TOKEN/API Key/Proxy를 전달하지 않음. .pth 초기화 없이 -I -B -S 실행 |

기본 Sandbox 정책은 바꾸지 않았다. DockerCLI에 선택적인 명시 env를 추가하고, DockerBuildSandbox에 CLI factory와 Worker 전용 owned_cleanup 옵션을 추가했다. 기존 호출자의 기본 동작은 유지한다. Worker는 생성 명령이 반환한 정확한 container ID만 inspect/start/remove한다. 부분 생성으로 ID를 모르고 동일 이름이 남아 있으면 강제 삭제하지 않고 CLEANUP_UNKNOWN으로 보존한다.

모델은 부모에서 1MiB 단위 streaming SHA/복사로 private staging에 고정한다. owner·mode·link 수·lstat/fstat·O_NOFOLLOW/dirfd·전후 inode/mtime/ctime을 확인하고 child에서 크기·SHA를 재검증한다. 원본은 변경하지 않는다. 같은 UID 공격자나 root/Docker daemon 자체가 악성인 환경의 완전한 격리를 보장하지 않는다.

## 종료·실패·SQLite

실행 전 RESERVED ledger가 영속화된다. 저장 실패 시 Worker를 시작하지 않는다. 재시작 시 held_request가 남으면 종료 여부 UNKNOWN을 유지하고 자동 재실행하지 않는다. 동일 request ID·approval ID를 재사용하지 않는다. 기존 SQLite에 LAYA_WORKER_V1 discriminator만 추가했으며 SQL Schema와 과거 payload를 변경하지 않는다.

OOMKilled, child MemoryError exit71, Timeout, 의존성 미설치 exit72, 그 외 비정상 종료, Schema/해시 불일치를 구분한다. Exit137만으로 OOM을 추정하지 않는다. 원문 stdout/stderr·모델 응답·Credential을 Receipt에 기록하지 않는다. `process_attempted`와 확인된 `process_started`를 분리하며 불명 값은 null이다.

정리 확인 후에만 기존 Host Manager를 통해 예약을 반환한다. 프로세스/정리 확인 실패 시 staging·예약·ledger를 보존하고 다음 요청을 차단한다. 결과 Receipt와 RESULT Audit를 저장한다. Receipt 파일/최종 SQLite 저장 실패 시 예약 ledger가 미완료로 남아 재실행을 막는다. SQLite가 권위 있는 완료 기록이며 파일 하나만으로 성공이나 새 실행 권한을 판정하지 않는다. 자동 복구·재설치·재시도는 없다.

## 공식 자료 재검토 (2026-10-20)

[공식 저장소](https://github.com/NandhaKishorM/laya) 및 [라이선스](https://raw.githubusercontent.com/NandhaKishorM/laya/main/LICENSE)는 Apache-2.0이다. 상업 이용의 고지 의무 및 encoder/tokenizer/runtime의 개별 라이선스 inventory는 별도 검토 대상이다.

[pyproject](https://raw.githubusercontent.com/NandhaKishorM/laya/main/pyproject.toml)는 버전 0.4.12, Python >=3.10과 torch>=2.0.0, transformers>=4.48.0, safetensors>=0.4.0, huggingface_hub>=0.20.0, numpy>=1.20.0을 선언한다. 이는 정확한 CPU Wheel lock이 아니다. 이번 단계에서 설치·추가 의존성 해결·uv.lock 변경은 하지 않았다. upstream 코드 전체 commit pin은 UNKNOWN이다.

[공식 checkpoint manifest](https://raw.githubusercontent.com/NandhaKishorM/laya/main/verify/checkpoints.json)는 bundle revision `1c5edc17a7acd8701df6fc341c0d179f1c62c982`에 다음 weights를 게시한다. 모두 publisher metadata이며 로컬 실물 hash 검증이 아니다.

| 모델 | bytes | SHA-256 |
|---|---:|---|
| English | 842609210 | `891102d372688fc2a094dac56a384bc537b87c63f21f9f3dac0be2b7cbc8d86c` |
| multilingual | 643835514 | `9d628fd971b700382ac6f65920a86f149777b2e748e0c955fb3b19695aa8f204` |
| typed | 842609220 | `4fa56de72383a9d3efa9cfa78955733c81b9fc8067a587ca4beb82c78107a24e` |

선택 검토 후보는 bundle의 multilingual/model.safetensors다. [고정 revision tree](https://huggingface.co/convaiinnovations/laya/tree/1c5edc17a7acd8701df6fc341c0d179f1c62c982/multilingual)는 약 678MB 디렉터리를 표시하지만 전체 보조 파일의 정확한 크기·SHA와 전체 Runtime 다운로드 용량은 UNKNOWN이다. 단독 repository의 다른 revision과 혼용하지 않는다.

[Agent 소스](https://raw.githubusercontent.com/NandhaKishorM/laya/main/laya/agent.py)는 CPU device/eager 로딩 및 predict alias를 제공한다. 입력은 state와 typed questions, 출력은 answers다. 현재 Worker는 고정 noul 질문의 숫자만 추출한다. local 경로가 없을 때 Hub 다운로드, tokenizer 설정 교체, encoder/tokenizer 구성 및 Python/native import 경로가 존재한다. 환경변수 offline 설정만으로 네트워크 격리를 증명하지 않는다. 읽기 전용 tokenizer가 수정 없이 로드되는지도 실제 도입 전 검증해야 한다.

[CPU setup 자료](https://raw.githubusercontent.com/NandhaKishorM/laya/main/LOCAL_SETUP.md)는 CPU 실행 예시이며 WSL2 실제 Peak RAM 증거가 아니다. Safetensors 형식만으로 전체 공급망 안전성이 입증되지 않으며, 이미지·실행 코드·보조 파일·Runtime Wheel 검토가 필요하다.

## WSL2 실측 계획

이번 읽기 전용 sample은 MemTotal 8,192,147,456 bytes(약 7.63GiB), MemAvailable 3,959,500,800 bytes(약 3.69GiB), 둘의 차이 약 3.94GiB다. Python은 host 3.12.14, affinity CPU는 12개다. stage 복사 전에도 manifest 총량과 1GiB 디스크 여유를 확인한다. 값은 시점 관측이며 CPU idle/예약 가능성·Worker image Python을 증명하지 않는다. `hardware-sample.json`에 원본 숫자와 기존 admission sampler의 UNKNOWN을 보존한다.

초기 검토 후보는 CPU1/RAM2GiB/PID16/30초/여유 RAM1GiB다. 최종 상한은 실제 실행 직전 기존 admission pool·예약·가용량을 다시 확인하여 승인에 고정한다. UNKNOWN 또는 여유 부족이면 차단한다. 2GiB에서 로딩된다고 보장하지 않는다. RLIMIT_AS는 PyTorch virtual allocation을 고려해 별도로 검토하며 RSS 한도와 혼동하지 않는다. OOM 후 자동 예산 상향·재실행은 없다.

| 측정 | 승인된 실제 실험에서의 방법과 판정 |
|---|---|
| 초기화 | container 시작→enforcement/input 검증→torch/laya import→모델 준비 시각을 구분. 현재 initialization_ms는 infer 함수 내 import/load 구간 |
| 모델 로딩 Peak | cgroup/RSS host sampler를 로딩 구간에 한정. child 최종 ru_maxrss는 누적 Peak이며 로딩 전용 Peak로 부르지 않음 |
| 추론 Peak | 동일 입력/후보/sequence budget에서 별도 시계열 관측. 누적 Peak가 초기화보다 크지 않아도 추론 메모리가 0이라고 기록하지 않음 |
| CPU/지연 | child user+system CPU seconds, inference_ms, parent 전체 elapsed_ms 각각 기록 |
| 종료 후 회수 | 정확한 container ID의 종료/제거, cgroup 해제, host MemAvailable 전후 시계열. host cache/다른 프로세스 변동 때문에 차이만으로 완전 회수를 단정하지 않음 |
| Timeout/OOM | 별도 승인된 작은 격리 Fixture로 강제 실패. 관측된 kernel OOM과 MemoryError를 구분; 종료 미확인 시 예약 유지 |

실제 모델·Worker·Docker 실행은 0회이며 위 메모리/성능/namespace 실측은 NOT_TESTED다. 같은 입력의 cold load와 warm inference를 구분한다. 현재 one-shot 모델은 요청 종료 시 unload하므로 resident cache 성능으로 주장하지 않는다.

## 검증과 후속 승인

Mock은 정상 숫자, Timeout/OOM/의존성 부재/해시·입력·출력 오류, 프로세스 비정상 종료, 정리 실패·예약 유지, 중복 실행, SQLite 실패/Audit 재개, Credential env 제거, 기존 승인 차단을 검증한다. 실제 모델 대신 수 바이트 Fixture를 staging하고 child inference 함수는 가짜 torch/laya로만 검사한다. Worker subprocess 자체는 실행하지 않는다.

후속 실행에는 검토된 upstream commit, 전체 모델 manifest, CPU dependency Wheel lock/SBOM, 새 Worker 지원 image ID와 Python·Docker hash, 실제 Namespace/cgroup 지원, 출력·ledger 경로, 정확한 입력·구현·명령·예산·만료를 결합한 새 TOOL 검토가 필요하다. 실제 모델 다운로드·의존성 설치·이미지 준비·격리 probe와 모델 추론은 각각 승인 범위를 분리한다. 이번 readiness review는 BLOCKED_NOT_EXECUTABLE이며 과거 Phase 10A/Live 승인을 재사용하지 않는다. OpenAI 후속 전송은 별도 Privacy/CONNECT 승인이다.

## Initial / Adaptation Harness Scoring — 3-Candidate 정책

`HarnessScoringAdvisor`는 기존 `candidate_context`의 Compatibility/자원 검사와 `DecisionAdvisorService`를 감싼다. Generator/Optimizer를 대체하거나 후보를 자동 적용하지 않는다. `initial_context`/`score_initial_harness` 및 `adaptation_context`/`score_adaptation_candidates`를 제공하며 hardware_profile 인자는 기존 `TargetProfile`이다. 사용자 선언 Target과 측정 Host를 혼동하지 않는다.

`HarnessCandidateProposals`는 INITIAL/ADAPTATION 공통 계약이다. 기본 요청 수는 3이며 후보마다 UUID, ResourceLimits, enum 설계 목적, HARNESS_RESOURCE_LIMITS 변경 범위를 받는다. 중복 ID·동일 자원 설정·추가 지시문·4개 이상을 거부한다. 부족한 후보를 만들거나 재요청하지 않는다. 내부 기존 API의 UUID→ResourceLimits 입력도 유지한다.

전체 후보에 기존 Core 검사를 먼저 적용한다. FIT이면서 resource_policy=PASS인 후보만 동일한 비교 집합으로 Laya에 전달한다. 1~2개만 적합하면 해당 수만 평가한다. 부적합/UNKNOWN 후보는 점수 요청에서 제외하고 Core 증거로 남긴다. 모두 제외되면 `ScoringBlocked`(status=BLOCKED, new_connect_required=True)로 중단한다. 높은 점수로 부적합 후보를 복원하거나 자동 추가 CONNECT를 수행하지 않는다. 기존 일반 Advisor API의 직렬화/동작은 유지한다.

`HarnessScoringBinding`은 목적, Hardware/전체 Agent Profile hash, 제안 집합 hash, 실제 비교 집합 hash, 제외 후보의 Core 증거, Model/policy, 정적 Python/의존성 수와 GPU 요구를 결합한다. Agent 역할은 확인되지 않으면 UNKNOWN이다. 원본 코드·경로·환경변수·로그는 넣지 않는다. ADAPTATION에는 동일 Agent/source/hardware에 연결된 기존 `BenchmarkResult`의 실측 증거가 필요하다. warmup·중복 Baseline·SIMULATED/변경된 지문을 거부한다. elapsed/wall_clock, cpu_seconds, memory_peak/peak_memory_bytes, error_rate의 정확한 단위와 MEASURED/UNKNOWN을 보존한다. 나머지 원본 지표는 변경하지 않으며 현재 점수 입력 allowlist에는 포함하지 않는다. 전체 Baseline hash와 전송용 숫자 요약 hash를 구분한다.

후보 집합·Agent·하드웨어·Baseline·목적·Model·정책이 바뀌면 context digest가 바뀐다. `restore(record, current_context)`는 정확히 같은 입력만 복원한다. `evaluate`는 동일 인스턴스 중복 평가를 차단하고 기존 Session을 주입하면 SQLite/Audit record와 재개 후 중복 검사도 재사용한다. 실제 Worker의 durable request/approval 마커·미종료 예약 차단은 별도로 유지한다. 저장 실패는 성공으로 반환하지 않는다.

출력은 기존 AdvisorRecord/ReasoningSupport에 선택적 scoring binding, 검증된 숫자 Benchmark 요약, relative_preference 순서를 연결한다. Raw Score/Score Type/모델/입력 hash/Calibration/Uncertainty는 유지한다. 상대적 선호는 해당 비교 집합 안에서만 유효하며 후보 선택·성공 확률·개선율이 아니다. 누락/중복/NaN/Inf/범위/해시 오류는 ADVISOR_UNAVAILABLE로 남기고 Core 결과·Baseline은 그대로 둔다.

### OpenAI와 Worker 연결

`InteractiveOrchestrator.propose_harness_candidates(purpose, baseline_metrics=..., objective=...)`는 기존 Structured 요청의 Privacy/CONNECT/Budget 경로를 재사용한다. 고정 JSON Schema(`proposal_schema`)로 기본 3개를 요청하고 사용자 검토 전 Preparation을 변경하지 않는다. 응답 후 소스·환경 지문을 재검사하고 Core로 필터링한 뒤 별도 TOOL 검토 후 점수만 계산한다. Worker가 필요한 경우 이 일반 점수 검토는 정확한 WorkerRequest 실행 승인을 대신하지 못한다.

CoreTools에는 Initial/Adaptation 명시 API가 있으며 기존 compare_compatibility의 활성 Advisor 경로도 초기 Scoring을 사용한다. 기본 DISABLED CLI 동작은 유지한다. 3후보를 제안받는 경로는 위 Orchestrator API로 명시적으로 호출하며, 기존 CLI 요청에 승인 없는 추가 모델 요청을 자동 삽입하지 않는다. 후속 OpenAI 비교·설명에는 `reasoning_support`의 최소 데이터와 새 Privacy/CONNECT 승인이 필요하다. 기존 Responses Mock E2E는 LLM이 점수와 다르게 판단하고 승인이 거부되면 후속 요청하지 않는 경계를 검증한다.

Scoring 목적·비교 집합은 동일 WorkerRequest context에 결합된다. 새로운 Worker·Scheduler·선택 엔진을 만들지 않았다. INITIAL/ADAPTATION의 Mock backend는 기존 Executor/Receipt/Audit·BINARY_SIGNAL 경로를 그대로 검증한다. 실제 모델이 없거나 Timeout/OOM/검증 실패면 unavailable이며 자동 재시도/예산 증액/후보 채택은 없다.

## Phase 10C 비교 실험 준비

고정 Agent/source, Target/Hardware, 후보 제안 3개와 Core 필터 결과, Baseline 및 동일 입력·목표·반복 정책을 먼저 봉인한다. INITIAL과 ADAPTATION 데이터셋을 분리한다. 각 집합에서 (1) 기존 규칙 기반 AAH, (2) OpenAI+AAH, (3) OpenAI+Laya+AAH를 비교한다. 모델·후보 집합이 바뀐 점수를 서로 직접 비교하지 않는다. 초기안은 승인 전 제안이며 수정안은 별도 승인·Benchmark·Evaluator를 통과해야 한다.

평가표에는 후보 적합성/추천 정확도, Compatibility 위반률, 잘못된 최적화 추천률, Baseline 유지율, 초기화·단일 판단 지연, CPU seconds, 로딩/추론 Peak RSS, 프로세스 종료 후 회수, API 비용, Timeout/OOM/복구율을 포함한다. 미측정 값은 null/UNKNOWN이다. 동일 판단 근거와 최소 개선 기준을 사전 고정하고 유의한 개선이 없으면 기본 DISABLED를 유지한다. 실제 모델/의존성/이미지 준비와 격리 검증 및 각 외부 요청·실행·후보 테스트는 별도 승인 대상이다.
