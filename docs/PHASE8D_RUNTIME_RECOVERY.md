# Phase 8D — 실제 Runtime 복구 경계

## 구현과 검증 수준

기존 `IntegratedHarnessPlatform`, `HostHarnessManager`, `DockerReconnection`,
SQLite checkpoint/단일 writer lock, 중앙 조회와 CLI를 확장한다. 별도 Scheduler나
실행 엔진을 만들지 않는다. 이번 작업은 오프라인 실패 주입으로 검증한다.
실제 Docker/Manager SIGKILL은 실행하지 않는다. Phase 8A~8C의 실행 성공을
새 복구 코드의 CONTAINER_VERIFIED 또는 PRODUCTION_VERIFIED로 승계하지 않는다.
Phase 6A는 설치 BLOCKED / 전체 INCONCLUSIVE다.

## 발견한 Crash Window와 처리

| 구간 | 기존 상태 | 현재 보수적 처리 |
| --- | --- | --- |
| submit/예약 전 | QUEUED, 실행 없음 | 실행 의도와 고정 identity 저장; 별도 실행 승인 필요 |
| 예약 후 시작 전 | RESERVED 또는 STARTING | 예약 보존, 복구 미확정이면 새 dispatch 차단 |
| Docker create와 ID checkpoint 사이 | Container ID 누락 | 사전 저장한 이름으로 제한 검색 후 모든 소유 레이블·Image·Daemon·정책 대조. created 상태는 UNKNOWN이며 자동 start 금지 |
| start와 START_CONFIRMED 사이 | 실제 실행 가능, 저장 상태 불확실 | 현재 Running/Status/PID/시작 시각·전체 identity 검증 후 별도 조정 승인으로 재연결 |
| Manager 중단 중 자연 종료 | 예약 유지, 기능 결과 미수신 | 종료 코드·OOM·시작/종료 시각·identity 관측을 먼저 commit, 그 다음 Host.finish로 단일 반환. 성능/기능 Receipt를 합성하지 않음 |
| 종료 관측 commit과 반환 사이 | 종료 증거+예약 함께 저장 | 재확인 후 반환; 이미 반환됐으면 중복 finish 없음 |
| 반환 commit 실패 | 메모리는 변경됐을 수 있음 | 세션 fail-closed, 마지막 durable 예약을 새 Manager에서 복원. 외부 효과와 SQLite의 원자성을 주장하지 않음 |
| Container 삭제 후 | ps 부재만 관측 | 부재만으로 종료 불가. 저장된 동일 Container 종료 관측과 정확한 ManagedExecutionReceipt가 모두 일치할 때만 이전 종료 근거 사용 |
| 중복 Manager | writer 경쟁 | 기존 lifetime flock/session owner로 차단 |

기존 `DockerReconnection.stop()`은 observe=None을 종료 성공으로 취급할 수 있었다.
이 분기를 차단했다. 확인된 exited 상태만 정리하며, rm은 재사용될 수 있는 이름 대신
정확한 Container ID에 수행하고 `--force`를 사용하지 않는다. Docker 조회 오류/timeout,
불완전한 종료 상태는 UNKNOWN 또는 실패이며 예약 반환 근거가 아니다.

## 계약과 저장

- `RuntimeIdentity`: run/harness/agent/host, 고정 이름, source/package/environment,
  approval ID/hash, runtime policy hash, reservation/context hash. Container ID·Image ID·Daemon ID는
  기존 StoredIntegratedRun 필드를 재사용한다. started_at/last observed/종료 시각은 RuntimeObservation에 둔다.
- `ExecutionRecoveryState`: identity, 순서·시간·선행 단계가 검증되는 append-only journal,
  마지막 RuntimeObservation. 동일 stage/evidence는 idempotent다.
- `RuntimeObservation`: REATTACHABLE / TERMINATED_CONFIRMED / UNKNOWN / CONFLICT /
  UNAUTHORIZED. 종료 확정은 ID·Image·시작/종료 시각·Exit Code·OOM·증거 hash를 요구한다.
- `OrphanObservation`: ORPHAN_SUSPECTED, ID/Image/소유 레이블 hash. 원문 Env/로그는 저장하지 않는다.
- `RECONCILE_RUNTIME`: 기존 IntegrationApproval의 별도 action. 정확한 execution subject,
  만료, 승인 상태를 검증하며 승인 계약 자체도 SQLite에 보존한다. 실행 권한을 재발급하지 않는다.

REAL_PLATFORM_V1에 선택적인 recovery/reconciliation_approvals/orphans 필드만 추가한다.
기존 SQLite user_version=1, 트랜잭션·Audit/commit chain·경로/소유권/링크 검사를 재사용한다.
SQL migration이나 운영 DB 쓰기를 하지 않았다. 과거 JSON은 새 필드 없이 읽을 수 있다.
과거 실행에 새 레이블·실행 의도를 소급 부여하지 않는다. 새 recovery API는 legacy identity
부재를 UNKNOWN으로 반환한다. 새로운 필드를 기록한 DB는 구버전 코드로 읽을 수 없으므로
코드 다운그레이드 호환을 주장하지 않는다. DB 전체 백업/rollback과 오프라인 migration은 별도 작업이다.

저널·관측·예약·보고 일정은 동일 snapshot transaction에 들어간다. 저장소는 기존 저널 prefix와
identity의 변경/삭제를 거절한다. 실행의 외부 효과와 DB commit 사이 실패를 자동 재실행하지 않는다.
해시 체인은 같은 UID가 전체 DB/체인을 재작성하는 공격에 대한 인증이 아니다.

## API와 권한

- `recover_runtime(run_id, dry_run=True)`: 명시적 Docker 읽기 전용 조회, DB/Host 변경 없음.
- `recover_runtime(..., dry_run=False, approval=...)`: 새 RECONCILE_RUNTIME 승인 후 관측,
  evidence commit, 기존 예약 재사용/확인된 종료 반환. start/build/exec/stop/remove 호출 없음.
- `cleanup_recovered_runtime(..., approval=TERMINATE_AGENT)`: 이미 반환된 종료 실행의
  정확한 종료 증거를 다시 비교하고 정리. 삭제 부재를 성공으로 만들지 않는다.
- 기존 `reconcile_runtime` 종료 경로는 현재 TERMINATE 승인 없이는 변경하지 않는다.
- `inspect_orphans(..., dry_run=True)`: 알려진 daemon binding으로 소유 컨테이너 목록 조회.
  최대 256개, inventory 시간 예산 30초(개별 진행 중 조회 timeout이 추가될 수 있음).
  승인된 기록 시 orphan은 sticky하게 유지하고 신규 dispatch를 막는다. 후속 조회에서
  사라졌다는 이유로 자동 해제하지 않는다. 자동 연결/삭제/종료 API는 없다.

Reattach handle의 start는 항상 거절한다. 기존 예약이 있어야 Host.reconnect가 가능하다.
종료/조회 승인과 실행 승인은 별개다. 알 수 없는 User Namespace는 기본 정책 true에서
차단하며 공유 Namespace는 별도 명시 trial 정책만 사용한다.

Orphan 수동 처리 절차: ID·Image·소유권 지문·현재 상태를 별도로 검토하고, 정확한 대상의
종료/정리 권한을 새로 승인한다. 원장에 없는 프로세스를 임의 Run에 편입하지 않는다.
**Orphan 격리 해제를 위한 변경 API는 이번 구현에 없으며**, 관리자 DB 직접 편집을 권장하지 않는다.
새 실행을 허용하려면 이 후속 승인·조정 절차가 필요하다.

## 중앙 조회와 보고

기존 `IntegratedManagementView.runtime_status/recovery_status`를 사용한다.
보고 Sequence·Ack/Nack·일정·중복 원장은 기존 codec으로 복원한다. Runtime 재연결은
SOC 보고를 만들거나 UNKNOWN 위험/Health를 정상으로 올리지 않는다.

```bash
aah runtime list --db /absolute/private/state.sqlite --json
aah runtime inspect RUN_UUID --db /absolute/private/state.sqlite --json
aah runtime reconcile --dry-run --db /absolute/private/state.sqlite --json
aah runtime orphan list --db /absolute/private/state.sqlite --json
aah runtime recovery status --db /absolute/private/state.sqlite --json
```

이 CLI는 **저장된 checkpoint만** 읽는다. 실제 Docker query도 하지 않으므로 현재 liveness는
UNKNOWN이고 orphan inventory가 비어도 발견되지 않은 orphan의 부재를 주장하지 않는다.
`reconcile --dry-run`은 저장 상태의 조정 필요 목록이며 live reconciliation 결과가 아니다.
DB 자동 생성/복구/migration을 하지 않는다. 활성 writer와 충돌하면 BUSY로 반환한다.
실제 read-only 관측이 필요한 신뢰된 호스트 호출자는 위 Python API를 명시적으로 사용한다.

## 오프라인 검증과 실제 장애 시험

`tests/unit/test_runtime_recovery.py`: 사전 identity/레이블, stage 순서·append-only 원장,
읽기 전용 관측/CLI, 별도 승인·만료·scope, 중복 재연결/반환, SQLite 실패 전후 예약,
ID 미기록 탐색, 레이블 변조, daemon timeout/부재, 불완전한 종료 정보, orphan sticky,
정확한 ID/no-force 정리, legacy JSON을 검증한다. 기존 Host·SQLite 손상/링크·Audit·보고
복원 테스트도 회귀 대상이다. 주입된 관측은 실제 Docker 증거가 아니다.

새 `examples/prepare_recovery_review.py`는 승인 자료/패키지만 생성한다.
`examples/run_recovery_review.py`는 정확한 검토 SHA 승인 후에만 사용한다.
첫 요청 범위는 **컨테이너 1개, Agent 시작 1회, 소유 Manager child SIGKILL 1회**로
A(재연결)와 C(Manager 부재 중 자연 종료)를 검증한다. Agent는 30초 후 자연 종료하는
의존성 없는 소형 Python 프로세스다. CPU 1, RAM 128MiB, PID 16, network none,
UID/GID 10001, read-only root, cap drop, no-new-privileges, 전체 timeout 120초다.
입력/도구/구현 해시·고정 이미지·정확한 호출·출력 경로는 별도 JSON에 기록한다.
COPY-only 빌드 worker의 CPU/RAM 강제는 미검증이다. 네트워크/다운로드/설치는 금지한다.

실패 시 자동 재시도/조건 완화 없이 결과를 보존한다. 소유 child Manager만 종료하며,
신원/종료를 확인할 수 없는 Container는 맹목적으로 삭제하지 않는다. 유한 Fixture는 자연
종료하지만 정리 미확인은 UNKNOWN으로 남겨 별도 조정 승인을 요구한다.
B(ID commit 전), D(충돌), E(daemon unavailable), F(DB failure), G(orphan)의 실제 Docker
장애 실험은 아직 승인 요청 범위에 포함하지 않는다. 오프라인 시나리오와 구분한다.

## 남은 한계

- 실제 crash/reconnection은 NOT_TESTED. 소형 Fixture 검증 후에도 임의 Agent/서버 운영 보장이 아니다.
- Manager 손실 후 완전한 Benchmark/출력 품질/CPU 총량/수명 RAM peak를 재구성하지 않는다.
- 별도 User Namespace, 인증된 원격 통신, 같은 UID/daemon 침해 방어, 분산 Manager는 미검증/범위 밖이다.
- 구현 변경으로 과거 실행 구현 해시가 달라지면 기존 observer는 재연결을 차단한다.
  실행 중 코드 업그레이드/이전 버전 Runtime 허용 정책을 자동 예외 처리하지 않는다.
- Orphan manual clearance, CLI live dry-run, B/D/E/F/G 실제 장애 승인 runner는 후속 준비 항목이다.

## Phase 8D-R1 — 출력 초기화 복구

최초 승인 시험은 `runtime-results` 미생성으로 `JsonResultStore.resolve(strict=True)`에서
실패했다. 컨테이너 시작·Manager SIGKILL은 0회였으며 기존 실패 기록은 보존한다.

결과 저장소는 계속 **이미 존재하는 디렉터리만** 받는다. 생성 책임은 승인된 시험
진입점에 둔다. 검토 생성기는 private Output Root의 device/inode/UID, 정확한 실행·결과
경로와 생성 순서를 기록한다. `CREATION_REQUIRED_NOT_RUNTIME_READY`는 실행 성공이나
경로 생성 성공을 의미하지 않는다. 실제 실행 시 승인을 재검증하고 `execution-once`,
그 직접 자식 `runtime-results`만 각각 배타적으로 생성한다. 부모 자동 생성·chmod·덮어쓰기·
재시도는 없다. 실패한 시도와 생성된 디렉터리는 보존한다.

`storage.baseline`의 출력 초기화 함수는 경로 구성 요소를 dirfd/O_NOFOLLOW로 열고,
소유권·private 0700·부모 쓰기 권한을 확인한다. mkdir는 고정된 dirfd에서 수행하며,
생성 후 inode·정규 경로·권한을 다시 검증한다. 파일·디렉터리·symlink·hardlink 충돌은
거절한다. 디렉터리에는 파일의 nlink=1 규칙을 적용하지 않는다. 동일 UID의 악성 프로세스나
호스트 관리자에 대한 완전한 격리를 주장하지 않는다. 해당 공격자가 디렉터리를 이동한
경우에도 dirfd는 다른 경로로 생성 작업을 재지정하지 않으며 관측된 치환은 실패 처리한다.

순서: 승인/계획 → Output Root → 배타적 디렉터리 생성·검증 → private JsonResultStore →
SQLite/schema/Audit load → initialization.json → Platform 등록·제출·실행.
SQLite 초기화나 Audit 검증 실패 시 Runtime 제출에 도달하지 않는다.

오프라인 회귀: `tests/unit/test_recovery_output_initialization.py`. 정상 생성, 기존 API,
충돌/링크/경로 이탈/권한/소유권, 동시 생성, mkdir 시점의 부모 교체,
SQLite 생성·Audit 실패를 검증한다. 새 Docker 시험은 변경된 구현을 포함한 새 승인 필요.
Phase 6A는 설치 BLOCKED / INCONCLUSIVE를 유지한다.
