# Phase 7I — SQLite 상태 저장과 보수적 재시작 복원

2026-10-16. 기존 HostHarnessManager·FIFO·SecurityReportReceiver·CentralReportCollector·
PeriodicReportScheduler·MockHarnessWorkflow를 재사용한다. 새 실행/보고 엔진이나 실제 SOC
어댑터를 만들지 않는다. 실제 Agent·Docker·모델·네트워크·설치·다운로드는 사용하지 않는다.
Phase 6A의 **설치 BLOCKED / 전체 INCONCLUSIVE**와 이전 승인/실패 기록을 유지한다.

## 구성과 기존 API

| 파일 | 역할 |
| --- | --- |
| `contracts/persistence.py` | 기존 계약을 조합한 버전 1 Host/보고/일정/Mock 상태와 조정 결과 |
| `storage/harness_state.py` | 표준 sqlite3, 단일 소유자, 원자적 checkpoint·Audit 체인·경로/손상 검사 |
| `orchestration/state_codec.py` | 기존 엔진의 내부 상태를 한 곳에서 직렬화/복원하는 어댑터 |
| `orchestration/recovery.py` | 선택적인 PersistentMockWorkflow 트랜잭션 경계와 명시적 복원/조정 |

기존 메모리 API와 JSON은 그대로다. 영속 동작은 PersistentMockWorkflow를 선택한 경우에만
적용한다. 해당 세션에서는 submit/dispatch_next/reserve_next/start_reserved/cancel/complete,
set_observation/tick/snapshot/receive/change_period/update_availability/advance를 **Facade로**
호출한다. 내부 Host·Collector·Store·Transport·Clock의 변경 API를 직접 호출하면 거절한다.
Host 조회, Scheduler snapshot, 보고서/Audit 조회처럼 변경 없는 검사는 가능하다. Collector
snapshot은 상태 변화·누락 Audit를 생성하므로 Facade.snapshot을 사용한다.

이 구성은 기존 Mock 고정 handle/provider만 조립한다. 임의 runtime handle·함수·명령·보안
판정·실행 승인을 DB에서 복원하거나 새로 부여하지 않는다. 실제 Host 실행용 영속 어댑터,
프로세스 생존/종료 probe와 인증된 운영자 API는 후속이다.

## 저장 모델과 원자성

단일 private DB의 snapshot 행에 Harness/Agent/Run ID, FIFO 순서·전이 이력·예약,
runtime 상태, 요구/Evidence/Target/Harness 지문과 정확한 Mock 요청 검토,
보고서·Source/Sequence·Hash·최초 수신 시각·최신 참조·Ack 원장, Source별 마지막 Ack/Nack,
일정·재시도 예산·Pending Envelope·전송 Fault Fixture·가상 Clock을 함께 저장한다.
저장되는 보고 payload는 기존 제한된 SecurityReport/SOCObservation 계약이며 Agent 원문
대화·Tool 인자·원본 로그·Credential을 저장하는 필드를 추가하지 않는다. 기존 Credential
검사와 고정 SIMULATED 계약을 다시 검증한다. 경로/Mock 입력을 포함하는 private 운영 상태이므로
DB를 공개 Artifact나 인증된 다중 사용자 저장소로 취급하지 않는다.

`BEGIN IMMEDIATE`/`COMMIT`, DELETE journal, `synchronous=FULL`을 사용한다. snapshot,
신규 ReportAuditEvent와 checkpoint 체인은 같은 트랜잭션이다. SQL 실패 시 Rollback하며
중간 snapshot·Audit 일부만 공개하지 않는다. 중복 요청/보고 원장은 기존 ID·전체 digest
검증을 유지한다. read-only 조회에서도 Audit가 생겼다면 함께 commit한다.

외부 효과와 SQLite를 하나의 트랜잭션이라고 주장하지 않는다. 기존 Host의 handle 호출
직전 STARTING/종료 요청을, 전송 전 outbox를, 신규 수신 ACK 반환 전 보고서+수신 원장을
추가 checkpoint로 기록한다. 이 기록에 실패하면 후속 호출/ACK를 허용하지 않는다.
각 Facade 동작의 최종 변경도 저장한다. 실패 시 마지막 durable checkpoint를 복원하며,
중간 barrier가 이미 commit됐다면 활성 실행을 UNKNOWN으로 전환한다. 저장 장애가 난
세션은 추가 변경을 거절하고 DB 재검증/새 인스턴스를 요구한다. 자동 재시도는 없다.

## 재시작 정책

- `resume(store)`는 소스 import, Agent 시작, provider 조회, 전송 또는 FIFO dispatch를 하지 않는다.
- QUEUED는 순서와 ID를 유지한다. 명시적 dispatch 시 기존 source/Evidence/Target/검토와
  실제 Mock pool gate를 다시 검사한다. 저장된 가용량은 과거 선언/SIMULATED 값이며 새 호스트 실측이 아니다.
- RESERVED는 시작 전 barrier가 없으므로 예약/미시작 상태를 유지한다. 명시적 시작/취소만 가능하다.
- STARTING/RUNNING/UNKNOWN runtime은 **UNKNOWN**, 예약과 기존 queue 전이는 보존한다.
  live handle을 복원하지 않으며 placeholder.stop은 종료 확인을 반환하지 않는다.
- 마지막 보고서·최초 수신 시각·중복 방지 원장은 보관하지만 SOC 캐시의 현재 RUNNING/Health를
  승계하지 않는다. 현재 위험/Health는 UNKNOWN이다. 기존 STALE latch도 지우지 않는다.
- 모든 Pending은 DELIVERY_UNKNOWN으로 바꾸고 retry/다음 요청을 중지한다. Host UNKNOWN과
  보고 전달 UNKNOWN은 별개이며 어느 쪽도 예약 반환의 증거가 아니다.
- `confirm_termination(id, expected_request_sha256=..., exit_code=...)`는 **명시적인 Mock 종료
  관찰 선언**이다. 정확한 요청 digest·UNKNOWN runtime·정수 Exit Code를 검사하고 기존
  Host.finish를 호출한다. 중복 반환은 거절한다. 미확인 STARTING은 성공한 시작으로 만들지 않고
  취소 요청 후 종료가 확인된 CANCELLED로 닫는다. 실제 서버에서는 신뢰된 종료 observer가 별도로 필요하다.

## 전달 조정

`reconcile_delivery(id, expected_envelope_sha256=...)`는 정확한 Pending/DELIVERY_UNKNOWN에만
사용한다. 자동 호출하지 않는다. 같은 Source·Sequence·전체 Envelope digest의 수신 Receipt가
있으면 ACK_RECORDED로 기록하고 최초 수신 시각을 유지하며 sender sequence를 한 번만 전진한다.
보고서를 새로 저장하거나 신선도를 갱신하지 않는다. Host가 UNKNOWN이면 그대로 두고 새로운
보고/실행을 예약하지 않는다. 이력 없는 Pending은 DELIVERY_UNKNOWN, 다른 digest는 CONFLICT다.
원장 부재를 전송되지 않았다는 증거로 간주하지 않는다. 수동 조정도 Audit와 SQLite에 기록한다.
ACK가 없다는 이유로 pending을 삭제하거나 다른 sequence로 건너뛰는 API는 제공하지 않는다.

## DB 보안·버전·한도

- Linux 소유 UID의 사전 생성된 0700 parent, 0600 regular DB, link count 1을 요구한다.
  절대 경로·no traversal, 모든 parent의 O_NOFOLLOW/디렉터리 descriptor, DB와 parent inode
  재검증, journal/wal/shm symlink·hardlink·권한 검사로 우회를 거절한다. 기존 권한을 조용히 바꾸지 않는다.
- lifetime flock으로 다른 지원 writer/Manager를 거절하고 RLock으로 스레드를 직렬화한다.
  별도 DB를 쓴 여러 Manager의 전역 예약 조정은 제공하지 않는다. 네트워크 파일시스템은 미검증이다.
- application_id와 user_version=1을 검사한다. 모르는 스키마는 차단하며 자동 migration·DB
  초기화·기존 파일 교체는 하지 않는다. 향후 migration은 오프라인 백업/검증 절차를 별도 승인해야 한다.
- SQLite quick_check, snapshot SHA-256, 순서/예약/Source/Receipt 계약, append-only Audit 체인과
  checkpoint 체인을 검사한다. 현재 snapshot의 Audit와 SQL 원장도 대조한다. 손상/변조는 복원 차단이다.
- 이는 로컬 무결성 검사다. 원본 SOC Audit의 `NOT_VERIFIED`는 유지한다. DB 전체와 모든
  hash를 재작성하거나 과거의 정상 DB 전체를 되돌리는 같은 UID/관리자 공격을 인증/탐지한다고
  주장하지 않는다. 외부 서명·체인 anchor·암호화·백업은 후속이다. 같은 UID의 악성 프로세스를
  파일 권한/검사만으로 완전히 격리하거나 모든 TOCTOU를 제거한다고 주장하지 않는다.
- checkpoint JSON 16MiB, DB 256MiB/65536 pages, checkpoint 10000개, 기존 보고/Audit/Source/
  전달/큐 한도를 유지한다. 한도에 이르면 실패하며 조용히 이력을 지우지 않는다. 임시 journal의
  추가 디스크 공간은 필요하며 물리 disk quota/ENOSPC 실제 호스트 인수는 별도다.

## 사용 예

```python
from adaptive_agent_harness.orchestration.recovery import PersistentMockWorkflow
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

# private_directory는 신뢰된 호출자가 별도로 만든 0700 경로다.
with SQLiteHarnessStateStore(private_directory / "harness.sqlite") as store:
    workflow = PersistentMockWorkflow(
        store, capacity=capacity, availability=mock_pool, start=aware_utc_start
    )
    key = workflow.submit(exact_mock_request, exact_mock_review)
    workflow.dispatch_next()  # inert handle만 사용
    workflow.advance(60)
    workflow.set_observation(key, fixed_simulated_observation)
    workflow.tick()

with SQLiteHarnessStateStore(private_directory / "harness.sqlite") as store:
    recovered = PersistentMockWorkflow.resume(store)
    view = recovered.snapshot(key)  # UNKNOWN + 예약 유지
    # 호출자가 종료를 명시적으로 확인하기 전까지 재실행/자원 반환 없음.
```

## 검증 범위와 후속 인수

`tests/unit/test_harness_state_store.py`와 `tests/integration/test_persistent_recovery.py`에서
SQLite 직렬화/SQL rollback/버전·손상/단일 writer/경로·symlink·hardlink·교체, FIFO/예약/중복,
가상 Clock, 보고/ACK 유실/장기 Pending/수동 조정, barrier 중단과 새 Manager, Audit/commit
변조, source 변경, 직접 변경 우회와 기존 API 회귀를 검증한다. 프로세스·socket 생성을 차단한다.
강제 종료는 지정 지점의 BaseException으로 **시뮬레이션**하며 실제 OS SIGKILL·전원 장애,
실제 Agent/컨테이너 생존 확인·네트워크 전달은 검증하지 않는다.

테스트 명령/결과, 작업 전 파일 hash와 task-only diff, Mock 복원 예시는
`artifacts/phase7i-persistent-recovery-20261016/`에 기록한다. 이전 artifact를 덮어쓰지 않는다.
서버에서는 실제 종료 observer·권한/인증, 다중 실행/디스크 장애·백업/migration, power loss와
동시 프로세스 조정, 실제 transport의 ACK/재전송/인증, SOC 독립 설치·기능 동등성 인수가 필요하다.
Git commit/push는 하지 않는다.

이번 검증은 신규 **62 passed**, 전체 오프라인 **1150 passed / 34 skipped / 0 failed**다.
변경 전 기준은 **1088 passed / 34 skipped**였다. Ruff check, Ruff format --check(168개 파일),
git diff --check 및 이번 작업 25개 파일의 개별 whitespace 검사를 통과했다. skipped는
기본 비활성 Docker/Build/Installation/Observer 테스트이며 실행 성공으로 세지 않는다.
별도 `mock-restart-demo/recovery-demo.json`은 RUNNING → 재시작 UNKNOWN → 수동
ACK_RECORDED(예약 2코어 유지) → 명시적 Mock 종료 → COMPLETED/예약 0을 기록한다.
이 예제의 정적 입력은 이전 7H의 inert Fixture 계획을 재사용했으며 Native/최적화 실측을
새로 수행한 결과가 아니다. 이전 7H 기록과 기존 승인 자료 2개의 SHA-256은 유지됐다.

Phase 7J 후속: [단일 Host 중앙 관리](PHASE7J_CENTRAL_MANAGEMENT.md)에서 선택적 Registry·다중 Mock 조회/집계를 연결했다. max_concurrent 기본 1은 유지하며 기존 FIFO/SQLite를 사용한다. 재시작 후 오류 rollback에서도 UNKNOWN Run의 종료 미확인 핸들을 유지하도록 보완했다. 실제 실행·종료 증거와 승인 경계는 그대로다.

Phase 7L 후속: [로컬 CLI](PHASE7L_LOCAL_CLI.md)는 같은 저장소의 선택적 read_only 모드로 기존 checkpoint를 검증/조회한다. reader는 생성·save·writer session·복구를 금지하고 writer 소유 중 BUSY를 반환한다. 일반 영속 Facade의 조회/checkpoint 동작과 resume 정책은 변경하지 않는다.
