# Phase 8A — 실제 Agent 실행 기반

2026-10-16. 구현·오프라인 검증과 실제 Docker 검증을 분리한다.
**아래 준비 기록 이후 승인된 소형 Agent Docker 6개 시나리오가 통과했다.**
실행 증거는 `artifacts/phase8a-real-runtime-foundation-20261016/approved-execution-once/execution-outcome-report.json`이다. 이는 당시 구현·소형 Fixture의 Container 검증이며 임의 Agent/SOC/서버 또는 변경된 Phase 8B 경로의 검증이 아니다. 아래 승인 대기 문구·계획은 그 실행 전의 이력이다.
Phase 6A SOC 설치 **BLOCKED / 전체 INCONCLUSIVE**는 유지한다.

## 기존 경로 재사용

AgentAnalyzer → HarnessSpecificationGenerator → ContainerHarnessBuilder →
기존 BaselineRunner/DockerCLI → 실제 Container 프로세스 → BenchmarkResult/JsonResultStore를
사용한다. PortingManager.prepare_harness도 같은 Generator/Builder를 사용하는 기존 진입점이다.
별도 분석기·Scheduler·벤치마크 엔진을 만들지 않는다.

`ManagedBaselineHandle`은 기존 HostHarnessManager의 start/stop Handle 계약을 구현한다.
호출자가 기존 FIFO에 submit/dispatch하며, 예약 STARTING 상태를 확인한 후에만 시작한다.
한 개의 승인된 Run을 host worker thread로 조정하며 Agent는 host Python에서 실행하지 않는다.
MockWorkflow·중앙 Mock SQLite 복원·읽기 전용 CLI는 실제 Handle을 자동 생성/실행하지 않는다.

```python
runtime = ManagedDockerCLI(permit, binary=reviewed_docker_binary)
handle = ManagedBaselineHandle(
    package=package,
    approval=permit,
    plan=plan,
    agent=agent,
    host=host,
    target=target,
    runtime=runtime,
    store=store,
    manager=manager,
)
manager.submit(handle.request, handle)
manager.dispatch_next()  # 별도의 정확한 실행 승인 후에만 호출
handle.health()  # inspect 기반 RUNNING / TERMINATED / UNKNOWN
handle.reconcile(manager)  # 저장된 결과와 종료/정리 확인 후 예약 반환
manager.cancel(handle.request.request_id)  # 기존 확인된 종료 API
```

## 승인·격리

기존 ExecutionApproval의 Source/Bundle/Specification/Manifest/Profile/UNKNOWN 검토 gate를
유지한다. ManagedExecutionApproval은 Run ID, BaselinePlan 의미 hash, 실행 구현 전체 Python
hash, Docker 실행 파일 hash, 고정 Base Image ID, UTC 만료, 공유 User Namespace 수용 여부를
추가한다. JSON 객체 생성만으로 인증된 승인이 되지 않는다. 신뢰된 호스트 호출자가 정확한
검토 파일에 대한 운영자 승인을 확인해야 한다. 외부 인증 서비스·서명 검증을 구현한 것은 아니다.

기본 허용 범위는 의존성 설치 NONE, 환경변수·Mount·support/data 변경 없음, digest-pinned
local image, CPU ≤1, RAM ≤512MiB, PID ≤16, Run/Build 각 ≤60초·반복 1회다.
확인되지 않은 이미지를 다운로드하거나 패키지를 설치하는 fallback은 없다.
로컬 이미지 inspect에서 ID/RepoDigest/OS/Arch와 Volumes/OnBuild 부재를 재검증한다.
기존 build는 `--pull=false --network none`을 사용한다. 생성 Dockerfile은 COPY·메타데이터
조립만 수행하며 이 제한 경로에서 설치/RUN 코드를 사용하지 않는다.

Runtime 컨테이너는 network none, UID/GID 10001(검토 Fixture), Root RO, cap-drop ALL,
no-new-privileges, CPU/RAM/동일 swap/PID 상한, log-driver none, host mount/device/socket 없음이다.
각 시작 전 inspect 정책을 확인하며 restart/port/PID/IPC 정책도 검사한다. 출력은 제한된
stdout/stderr뿐이며 Agent의 영속 파일 출력/쓰기 가능한 mount는 이번 기반에서 지원하지 않는다.
Agent 컨테이너 자원 상한과 **호스트 Docker daemon의 이미지 조립 자원**은 구분한다.
COPY 전용 이미지 조립에 별도 hard CPU/RAM quota가 적용됐다고 주장하지 않는다.
Docker socket은 신뢰된 호스트 Runtime만 사용한다. Agent에는 노출하지 않는다.

현재 로컬 Docker는 별도 User Namespace가 없었던 환경이다. 이를 허용하지 않는 정책에서는
실행을 차단한다. 허용 선언은 namespace 분리의 실증이 아니며 커널/daemon에 대한 완전 격리를
보장하지 않는다. Docker 불가·도구/구현 hash 변경·만료·정책 불일치 시 host 실행으로 우회하지 않는다.

## 상태·결과·복구 경계

- 예약 후 전용 private 0700 출력 디렉터리에 Run별 `.intent`를 exclusive 생성/fsync한다.
  실패·중단 후에도 소비된 intent를 자동 삭제/재사용하지 않는다. 같은 저장 루트의 동일 Run 중복을
  차단하며, 별도 저장 루트를 사용하는 전역/다중 프로세스 승인 원장은 이번 범위가 아니다.
- 실제 started 관측 전에는 start 성공으로 처리하지 않는다. 짧은 Agent의 PID를 놓치면 UNKNOWN이다.
- 취소는 기존 Host.stop/cancel을 사용한다. 빌드 중 취소도 나중에 시작할 worker가 남아 있으면
  예약을 반환하지 않는다. 종료/정리 미확인·저장 실패는 UNKNOWN과 예약을 유지한다.
- 정상 reconcile은 terminal inspect+정리+저장 확인을 요구한다. timeout 후 exit 0인 경우도
  COMPLETED로 승격하지 않고 CANCELLED로 기록하며 실제 exit code 0은 Receipt에 보존한다.
- 기존 BaselineResult JSON과 별도 `*.receipt.json`을 atomic/no-overwrite 저장한다.
  Receipt는 승인 hash·결과 hash·Run/Harness ID 및 예약/시작/저장 관측 Audit를 연결한다.
  로컬 checksum·고정 단계 기록이며 인증된 Audit 체인이나 외부 anchor는 아니다.
- private 결과 경로는 소유권/0700·symlink/교체 검증과 dir_fd 기반 exclusive 게시를 사용한다.
  기존 일반 JsonResultStore API와 저장 파일 이름은 유지한다.
- 실제 Host 프로세스 강제 종료 후 컨테이너 수명 재조정·실제 Runtime의 SQLite 복원/수동 회수는
  아직 구현/검증하지 않았다. Phase 7I의 Mock 복원 증거를 이 경로로 승계하지 않는다.

## 측정 의미

기존 wall_clock은 Docker StartedAt/FinishedAt 차이다. CPU%/RAM 표본·표본 peak, exit,
timeout/OOM·실패와 stdout 평가를 유지한다. Host PID는 시작 직후 Docker daemon 관점의
State.Pid다. 클라이언트 WSL의 /proc와 같은 PID 공간이라고 가정하거나 이 PID로 host kill을
실행하지 않는다. process_error_indicator의 비교 가능한 Run별 평균은 프로세스 오류율이며
기능 품질 판정과 구분한다.
추가 local Unix Engine stats는 1MiB/3초 제한으로 CPU total_usage와 (있을 때만) memory
max_usage를 수집한다. `cpu_seconds_observed`는 마지막 누적 **관측 하한**이며 최종 CPU 총량이
아니다. `memory_peak_bytes_observed`도 관측 시점의 커널 누적 peak이며 cgroup v2에서 빠지면
UNKNOWN이다. 최종 수명 peak(`memory_peak`)는 여전히 UNKNOWN이며 표본 peak로 대체하지 않는다.
처리량은 작업 개수 계약이 없어 계산하지 않는다. 이번 Fixture의 지연은 wall_clock이며,
기능 평가는 사전에 고정한 stdout/policy assertions다. 실제 사용자 Agent 품질 검증은 아니다.

## 실제 실행 승인 자료 준비

`examples/prepare_real_runtime_review.py`는 소스 정적 분석·패키지 생성·로컬 Docker metadata
조회만 수행한다. 실행 승인 객체의 **후보**와 정확한 명령/입력/출력/제한을 저장하며 컨테이너
생성·실행·이미지 빌드·pull은 하지 않는다. 기존 기록이 있으면 덮어쓰지 않는다.

```bash
.venv/bin/python examples/prepare_real_runtime_review.py \
  --output artifacts/<new-review-directory> \
  --image python@sha256:<reviewed-local-image-digest>
```

첫 검토 Fixture는 저장소의 `tests/fixtures/managed_agent/app.py`다. 정상/오류/timeout/OOM/
강제종료/격리 6개 모드를 각각 1회 계획한다. Python은 로컬 이미지 metadata상 **3.12.15**다.
SOC 목표 3.12.14 호환성 증거가 아니며 SOC 코드/모델/Wheel은 사용하지 않는다.
검토 파일의 CPU 1·RAM 128MiB·PID 16, timeout 2/15초, Build 30초, 스트림별 4KiB,
동시성 1·재시도 0 조건을 확인하고 **새 명시 승인 후에만** 다음 선택 테스트를 사용한다.

```bash
.venv/bin/python -m pytest -x -q tests/integration/test_real_managed_runtime.py \
  --run-real-runtime --real-runtime-review /absolute/path/execution-review.json \
  --real-runtime-review-sha256 <approved-sha256>
```

리뷰 파일과 구현·소스·패키지·테스트 hash를 다시 확인한다. 저장된 Run/출력 경로를 재사용하며
다른 패키지를 자동 생성하거나 새 승인으로 바꾸지 않는다. 첫 실패 시 `-x`로 중단하고 기록을
보존한다. 기본 pytest는 이 6개를 skip한다. 옵션·문서·단위 테스트 성공은 실행 승인이 아니다.

## 오프라인 검증 및 남은 항목

단위 테스트는 실제 subprocess/network를 차단한 상태에서 approval/hash/expiry/resource gate,
reservation/start/stop, ambiguous cleanup, 저장 실패, duplicate intent, receipt 변조,
directory 교체/symlink, bounded local stats parser·UNKNOWN을 검증한다.
실제 Docker/PID/CPU/RAM/OOM/kill·namespace·네트워크/RO 확인은 승인 후 위 Fixture로 검증해야 한다.
실행하지 않은 항목을 PASS로 보고하지 않는다. 전체 pytest·Ruff/diff 결과 및 전후 보존 증거는
`artifacts/phase8a-real-runtime-foundation-20261016/`에 저장한다. Git Commit/Push는 하지 않는다.

## 이번 변경 파일과 승인 대상

기존 205개 파일의 사본/hash를 먼저 보존했다. 13개 수정·9개 추가이며 삭제는 없다.
기존 192개 파일은 바이트 동일하다. 기존 사용자/Phase 6A~7L 변경을 Git HEAD로 되돌리지 않는다.

- 구현 수정: contracts/runtime.py, contracts/persistence.py, orchestration/baseline.py,
  orchestration/environments.py, runtime/docker.py, benchmark/baseline.py, storage/baseline.py.
- 구현 추가: contracts/managed_execution.py, orchestration/real_execution.py, runtime/managed.py.
  위 Python 경로는 src/adaptive_agent_harness/ 아래다.
- 테스트/예제 추가: tests/unit/test_managed_execution.py, tests/unit/test_managed_telemetry.py,
  tests/integration/test_real_managed_runtime.py, tests/fixtures/managed_agent/app.py,
  examples/prepare_real_runtime_review.py.
- 설정 수정: pyproject.toml, tests/conftest.py.
- 문서 수정/추가: AGENTS.md, README.md, docs/ARCHITECTURE.md,
  docs/LOCAL_FEATURE_FIRST.md, 이 문서.

최종 실행 승인은 다음 **새 자료**만 대상으로 요청한다. 앞선 준비 중간 리뷰는 실행하지 않았고
수정된 구현에 대한 승인으로 재사용하지 않는다.

- 승인 요청: `artifacts/phase8a-real-runtime-foundation-20261016/execution-approval-request.final.json`
- SHA-256: `89c0266cabe0e03a1f489582e498c2050fcc51777f1a1b5848bd76878d60c7a1`
- 내부 리뷰: `approval-candidate/execution-review.json`
- 내부 리뷰 SHA-256: `ff774113cb9922b19d3af77af50a925c5e56c5f9d4b2213be375409426f6ba22`

승인 요청에는 정확한 pytest argv, 고정 이미지, 6개 Run/패키지/출력 경로·명령·도구/hash를
포함한다. host timeout은 900초에 SIGINT, 30초 후에도 끝나지 않으면 강제 종료한다.
예기치 않은 첫 검증 실패는 -x로 중단한다. Docker 자체가 응답하지 않으면 정리가 UNKNOWN으로
남을 수 있으므로 성공/반환/자동 재시도를 가정하지 않는다. Docker build cache의 전역 삭제나
daemon 설정 변경도 수행하지 않는다. 실제 실행 전 이 파일/hash와 구현/입력을 다시 확인해야 한다.

## 최종 오프라인 결과

| 검사 | 이번 단계 결과 |
| --- | --- |
| 변경 전 기존 Runtime/FIFO 선택 검사 | 77 passed |
| 최종 승인/Runtime/저장/FIFO 선택 검사 | 117 passed |
| 신규 승인·Handle·관측 경계 | 33 passed, 전체 실행에도 포함 |
| 최종 전체 오프라인 pytest | **1269 passed / 40 skipped / 실패·경고 0, 218.00초** |
| Ruff check / format --check | PASS / PASS (187개 파일) |
| git diff --check / 새 파일 포함 범위 검사 | PASS |
| 실제 패키지 생성 | 소형 Fixture용 정적 패키지 6개; 이미지 빌드/실행 증거 아님 |
| 실행 명령 렌더링 | 6개 build/create argv 일치, 실제 Docker 명령 실행 아님 |
| 실제 Phase 8A Docker / Agent 실행 | **0회, 새 승인 대기** |
| 기존 설치 차단 승인 기록 2개 | SHA-256 불변 |

최종 전체 로그/XML은 `verified-offline.log` / `verified-offline.xml`이다. 40 skipped는 기존
실행형 그룹 34개와 새 real_runtime 6개이며 성공으로 세지 않는다. 앞선 전체 1250/40은
legacy Mock의 동적 measure 메서드로 인한 스레드 경고 1건이 있어 최종 증거로 사용하지 않는다.
이를 concrete adapter 메서드 확인으로 수정했다. 추가 검토 중간 전체 150/16은 수동 SIGINT로
중단했으며, 이후 1268/40 전체 통과 및 빌드 중 취소 회귀를 더한 최종 1269/40을 구분해 보존한다.

실제 PID/CPU/RAM·OOM/kill·격리·소형 Agent 기능 검증은 승인 후의 Docker 실행이 필요하다.
최종 CPU 총량·수명 RAM peak, 실제 Runtime의 crash/restart 조정·장시간/다중 실행·운영
인증/서버 인수는 미검증이다. 과거 Phase 4 Docker나 Phase 6A Hook 결과를 승계하지 않는다.
SOC·모델·Wheel 설치/변경, 외부 다운로드, Git Stage/Commit/Push는 수행하지 않았다.
