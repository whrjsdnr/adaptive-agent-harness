# Phase 10C-R2-R1 — Personal uv Laya

## 현재 실행 모드 — Personal Unprivileged Runtime Correction

기본 `PersonalLayaPlan`은 `mode=PERSONAL_LOCAL`, `memory_enforcement=RSS_WATCHDOG`다. `.venv-laya`의 CPU subprocess만 사용하며 sudo, systemd, cgroup 위임은 필요하지 않다. 모델은 기존 자식 entry에서만 Lazy Loading한다. Torch/BLAS 스레드 1개, Worker 1개, 초기화 20초·추론 10초·전체 30초·정리 5초·재시도 0회를 유지한다. 실행 전 현재 MemAvailable이 2GiB 예산 + 1GiB headroom보다 작거나 관측이 불가능하면 모델 로딩 전에 차단한다. Host 예약도 기존 Manager 경로를 유지한다.

자식은 부모의 준비 신호 전까지 대기한다. 부모는 같은 UID의 `/proc` 정보에서 PID 시작 시각·부모·프로세스 그룹을 추적하고, 발견된 Worker·자손의 RSS와 Swap 합을 50ms 간격으로 읽는다. 합이 2GiB 임계치를 넘거나 호스트 MemAvailable이 1GiB 아래로 떨어지면 종료한다. 관측 오류도 실행을 차단하며 임계치 초과는 `MEMORY_LIMIT_EXCEEDED`, Timeout은 `TIMEOUT`, 자식의 MemoryError 보고는 `OOM`과 `MEMORY_ERROR_REPORTED`로 구분한다. SIGKILL만으로 실제 커널 OOM을 확정하지 않는다. RSS·Swap의 관측 peak, 호스트 Swap 전후·변화, 종료 원인을 Receipt의 `local_memory_observation`과 기존 SQLite Audit 해시에 기록한다. 호스트 Swap 변화가 Worker 때문에 발생했다고 단정하지 않는다.

이는 샘플링 기반 조기 종료이며 `kernel_enforced=false`다. 샘플 사이의 급증·전역 OOM을 완전히 막지 못하며, 합산 RSS는 공유 페이지를 중복 계수할 수 있다. CPU 스레드 설정도 커널 CPU quota는 아니다. 발견된 자손은 PID 시작 시각과 pidfd를 확인해 종료하고, 부모는 wait로 회수한다. 종료/관측이 불명확하면 예약과 SQLite 상태를 보존한다. 실행 중인 추적 자손의 부재를 확인하지만 비자식 zombie의 최종 reap은 OS에 달려 있다. 샘플 사이에 fork·setsid·재부모화를 완료하는 악성 프로세스나 동일 UID의 공격에 대한 완전한 추적·격리는 보장하지 않는다. 전용 venv는 보안 Sandbox가 아니며, 네트워크는 기존 offline 라이브러리 플래그만 사용한다.

선택적 고급 경로는 `mode=PERSONAL_ENFORCED`, `memory_enforcement=CGROUP_V2`다. 기존 cgroup 생성·2GiB memory.max·swap 0·OOM group·편입·정리 검사를 유지하며, 위임 부재/설정 실패에서 LOCAL로 자동 전환하지 않는다. `cgroup_parent`는 이 경로에서만 전달한다. `MANAGED`는 기존 별도 `WorkerPlan`/`LayaWorkerExecutor`/Docker Sandbox 경로이며 Personal 모드 문자열로 선택할 수 없다. 외부 Agent Runtime·Namespace·Managed 정책은 변경하지 않는다.

새 모드·관측 주기·자원·모델·입력·환경·구현은 정확한 TOOL 승인 해시에 결합된다. LOCAL로 전환하면 기존 cgroup 승인도 일치하지 않으며, 역사적 승인 파일을 수정하거나 자동 변환하지 않는다. CONNECT/PACKAGE 승인으로 추론할 수 없고 Laya 점수가 후보 채택·Harness 변경·OpenAI 후속 호출 권한을 부여하지 않는다. 현재 구현/Mock/경량 Python Fixture 검증과 실제 Laya 로딩·추론을 구분한다. 실제 모델은 새 요청·새 TOOL 승인 후에만 사용한다. 아래 이전 단계 내용은 당시의 설치·공급망·정책 이력이다.

## Personal / Managed 분리

Personal Laya는 AAH의 로컬 CPU Scoring 보조 프로세스다. 전용 `environments/laya/pyproject.toml`과 `uv.lock`, 저장소 루트 `.venv-laya`를 사용한다. Docker 이미지, 수동 Wheel 35개 완비, 관리형 설치 예외, 실제 cgroup/User Namespace 검증을 Personal 선행 조건으로 요구하지 않는다. 과거 공급망·실패·승인 자료는 그대로 보존한다. 기존 `WorkerPlan`/`WorkerRequest`와 Docker Sandbox, 외부 Agent Runtime·Secure Build 정책은 유지한다.

현재 이미 존재하는 `.venv-laya`에는 Torch CPU 등 배포 메타데이터 10개가 있다. 이번 작업은 기존 환경을 바꾸지 않는다. Laya 설치/import/추론 성공으로 승격하지 않는다. uv는 전용 프로젝트의 전이 의존성을 해결하여 실제 배포 패키지 40개와 virtual project 1개의 Lock을 생성했다. 루트 AAH Lock과 다른 독립 환경이며 전체 ABI 실행 호환성이 증명된 것은 아니다.

## 재사용 구현

- `PersonalLayaPlan`은 모델 5개 원본 SHA, 고정 revision, 환경 전체 지문, Python 실행 파일, uv Lock, AAH 구현 해시와 자원/시간 계획을 결합한다. `PersonalLayaRequest`는 기존 WorkerRequest의 context·input digest·output·ledger 및 실제 ADAPTATION 증거 검사를 재사용한다.
- `PersonalLayaWorkerExecutor`는 기존 Worker executor의 정확한 TOOL 승인, 단일 Host 슬롯, RAM 예약/가용량 확인, SQLite RESERVED/RESULT, 모델/engine의 읽기 전용 staging, 실패 Receipt, 중복 실행 방지·정리/예약 보존을 재사용한다. 관리형 기본 경로는 여전히 Docker probe/Namespace 검증을 요구한다. 서로 다른 request 계약/operation으로 승인을 바꿔 쓰지 못한다.
- `LocalLayaProcessBackend`는 고정된 `.venv-laya/bin/python -I -B -S <staged personal_entry.py>` argv만 실행하도록 구현했다. 임의 Shell/Agent 실행을 제공하지 않는다. 실행 전 Python/환경/Lock을 재검증하고 최소 env만 전달한다. stdout 32KiB, 작업 30초와 별도 종료 확인 최대 5초, 자식 CPU 시간 30초, SIGKILL/그룹 정리·wait 확인, 자동 재시도 0회를 사용한다. 정리 불명이면 기존 Worker ledger와 예약을 보존한다.
- 자식은 `.pth`를 실행하지 않고 해당 venv site-packages만 추가한다. Python 3.12에서 `-S`의 sys.prefix 동작을 고려해 호출한 bin/python 경로로 환경 위치를 구한다. 모델 해시/JSON의 remote-code 지시를 검사한 후 기존 `worker_entry.infer`를 재사용한다. 관리형 호출의 기본 `/model` 경로는 유지한다.
- 기존 LayaAdapter → DecisionAdvisorService → HarnessScoringAdvisor/ReasoningSupport로 연결한다. Receipt는 `execution_scope=PERSONAL_CPU_PROCESS`로 명시하며, 기존 관리형 JSON에는 이 필드를 생략해 호환성을 유지한다. 점수는 참고 신호이고 승인을 발급하거나 Core FIT/PASS·Evaluator·Baseline을 바꾸지 않는다.

## 자원·보안 한계

**Phase 10C-R2-R4-R1 변경:** 아래 관측 전용 정책은 R1 당시의 기록이다. 이 cgroup 강제 계약은 현재 선택적 `PERSONAL_ENFORCED`에만 적용한다. `cgroup_parent`를 요청·TOOL 승인 해시에 결합하고, 사용자에게 위임된 전용 cgroup v2 부모 아래에 신규 그룹을 독점 생성한다. 기존 관측 전용 요청과 승인은 실행에 재사용하지 않는다. 값이 미지정이거나 위임·설정·편입 검증이 실패하면 모델 로딩 전에 차단한다. Managed Runtime 정책은 변경하지 않는다.

동시 실행 1개, Torch/BLAS CPU 스레드 1개, Lazy Loading을 유지한다. 각 요청이 프로세스를 종료하므로 모델 인스턴스도 남겨 두지 않는다. 계획 RAM은 2GiB, Host 예약 headroom은 1GiB다. Personal 경로에서는 cgroup RAM/PID 상한을 강제한다고 주장하지 않는다. 사전 Peak RSS 증명을 요구하는 대신 최초 승인된 로딩/추론에서 기존 WorkerOutput의 peak RSS·초기화/추론 시간·CPU 시간을 관측한다. 이 RSS는 프로세스 누적 peak이며 단계별 peak는 아직 UNKNOWN이다. 예산을 넘으면 다음 실행의 새 자원 계획/승인을 검토하며 점수를 성능 개선률로 해석하지 않는다.

새 메모리 경로는 `memory.max=2147483648`, `memory.swap.max=0`, `memory.oom.group=1`을 설정하고 읽어 검증한다. 자식은 전용 pipe에서 대기하며 부모가 `cgroup.procs` 편입·한도를 확인한 후에만 패키지/모델 import를 진행한다. 자손은 cgroup을 상속한다. 시작·종료의 `memory.current`, `memory.peak`, `memory.events`를 Receipt와 기존 SQLite Audit의 Receipt 해시에 기록하며 OOM은 `oom_kill` 증가로 판정한다. RSS 관측이나 RLIMIT_AS로 자동 대체하지 않는다. cgroup 메모리 계수는 프로세스 RSS와 같지 않으며 커널의 제한 처리 과정에서 일시 초과가 가능하므로 정확한 RSS 절대 상한으로 표시하지 않는다. [커널 cgroup v2 명세](https://docs.kernel.org/admin-guide/cgroup-v2.html)를 따른다.

Timeout·실패·정상 종료 모두 프로세스 그룹과 `cgroup.kill`로 자손을 종료한다. `cgroup.events`의 `populated=0`과 생성한 디렉터리 inode를 확인하고 최대 5초 내 정리를 시도한다. 종료/정리 불명은 기존 Host 예약과 SQLite의 UNKNOWN 상태를 보존한다. 호스트 controller 활성화, 권한 변경, 기존 cgroup 이동·재사용은 수행하지 않는다. 부모는 모델을 로딩하지 않는다. 자식의 작은 Python/stdlib 대기 bootstrap은 편입 전 실행되므로 전체 프로세스 수명에 대한 원자적 생성 격리는 아니다. 같은 UID의 악성 프로세스가 제한을 변경하는 공격까지 차단하는 Sandbox로 주장하지 않는다.

현재 WSL2의 `/init.scope`는 root 소유이며 하위 memory controller가 활성화되지 않아 사용자 위임이 확인되지 않았다. 파일시스템 Fixture와 Mock 성공은 실제 커널 OOM 강제 증거가 아니다. 위임된 경로 확보 후 별도로 검토된 소형 메모리 Fixture로 편입·OOM·자손 정리를 확인하고, 변경된 구현·정책·요청 해시와 새 TOOL 승인을 받은 뒤에만 모델 로딩을 재검토한다. 초기화 20초·추론 10초·전체 작업 30초는 늘리지 않는다.

venv는 보안 Sandbox가 아니다. HF_HUB_OFFLINE/TRANSFORMERS_OFFLINE, CPU 설정은 라이브러리 설정이며 OS 네트워크 차단이나 파일 접근 격리를 보장하지 않는다. Credential env는 전달하지 않으나 동일 UID 악성 코드의 파일 접근을 완전히 막지는 않는다. 별도 `trust_remote_code=True`를 요청하지 않으며, 설치된 Laya/Transformers의 로딩 코드는 최초 모델 실행 전 검토해야 한다. 모델 원본을 실행 코드로 취급하지 않는다.

## 승인과 다음 단계

1. 새 설치 검토 자료의 uv Lock·Python·uv·출력 환경 지문과 정확한 `uv sync --locked` 범위를 승인한다. 설치 후 버전/의존성/import 검증을 수행하되 모델은 로드하지 않는다.
2. 모델은 repository `convaiinnovations/laya`, revision `1c5edc17a7acd8701df6fc341c0d179f1c62c982`, multilingual 5개에 한정해 별도 다운로드 승인 후 확보한다. SHA가 게시되지 않은 JSON 3개는 원본 Git blob을 대조하고 SHA-256을 계산한다. 현재 모델은 미확보다.
3. 실제 환경/설치 코드/모델이 검증되면 새 Personal request와 정확한 TOOL 승인을 준비한다. 실제 첫 로딩·추론은 별도 승인 대상이다. Docker/관리형 Agent 실행 권한으로 확대하지 않는다.
4. OpenAI에 점수를 보내는 요청은 여전히 Privacy Gate와 별도 CONNECT 승인 대상이다. 사용자 확인, INITIAL 3후보/FIT-PASS 필터, ADAPTATION 실측/Evaluator/Baseline 유지 정책은 변하지 않는다.

설정·Lock·Mock 검증 성공은 실제 Laya 설치/import/추론 검증이 아니다. 관련 회귀/새 검토 자료·해시는 `artifacts/phase10c-r2-r1-personal-uv-20261020`에 기록한다. Phase 6A **BLOCKED / INCONCLUSIVE**를 유지한다.

빈 uv 루트 `.lock`은 비실행 advisory coordination 파일이므로 owner/regular-file/link-count/empty 검증 후 환경 코드 지문에서만 제외한다. 기존 파일 권한은 변경하지 않는다. 내용이 있거나 Symlink/외부 소유자이면 차단한다. 그 외 환경 파일의 지문/권한 검사는 그대로 적용한다.

이번 구현은 작업 트리 기준이다. 기존 설치된 AAH CLI와 제품 Wheel은 변경하지 않았으며, Laya의 대화형 CLI 자동 활성화나 실제 추론 연결이 검증됐다고 표시하지 않는다. 실제 사용은 설치/모델 확보 후 명시적인 Personal request/Adapter 연결을 검증한다.

## R7 오프라인 Timeout 진단

R6의 단일 승인 실행은 TIMEOUT으로 종료됐다. 모델 준비·추론 완료는 UNKNOWN이며 기존 Receipt·Audit·마커를 보존한다. [R7 진단 명세](PHASE10C_R2_R4_R7_TIMEOUT_DIAGNOSTICS.md)는 Personal Worker 단계별 관측과 안전한 실패 Sidecar를 추가한다. 20초/10초/30초 Timeout과 2GiB 관측 임계치·3GiB 시작 여유는 변경하지 않는다. 새 구현·정책 해시에 대한 별도 TOOL 승인 전에는 재실행하지 않는다.

## R8 공식 입력 계약

[설치된 Laya 입력·출력 검토](PHASE10C_R2_R4_R8_LAYA_INPUT_CONTRACT.md)에 따라 Harness Scoring은 FIT/PASS 후보를 하나의 `choice` 비교 집합으로 전달한다. 일반 NOUL 경로와 R7 Timeout 진단은 유지한다. 모델 선택·분포·Confidence는 참고 신호이며, 기존 Harness·Benchmark 연결이 확인되지 않은 ADAPTATION은 차단한다. 실제 추론과 후속 CONNECT는 별도 승인 대상이다.

## R9 초기화 전용 준비

[초기화 전용 계약](PHASE10C_R2_R4_R9_INITIALIZATION_READINESS.md)은 모델 identity만 입력받고 추론을 호출하지 않는다. 기존 Personal Worker·Watchdog·SQLite·R7 단계 진단을 재사용하며 초기화20초/Host30초·RSS+Swap2GiB 정책을 유지한다. 별도의 새 TOOL 검토 SHA 승인 전에는 실제 모델을 로딩하지 않는다. R6 Timeout 원인은 UNKNOWN으로 남긴다.
