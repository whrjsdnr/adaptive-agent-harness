# Phase 7J — 단일 Host의 다중 Mock Harness 중앙 관리

2026-10-16. Phase 7D FIFO, 7F Collector, 7G/7H MockWorkflow, 7I SQLite/복원 경계를
재사용한다. Python API만 제공하며 HTTP·GUI·분산 서버·실제 SOC/Agent·모델·Docker·외부
통신을 실행하지 않는다. Phase 6A **설치 BLOCKED / 전체 INCONCLUSIVE**는 유지한다.

## Registry와 API

`contracts/management.py`는 HarnessRegistration, HarnessRegistryState,
ManagedHarnessSnapshot, ManagedHostSnapshot을 정의한다. `orchestration/management.py`의
CentralHarnessManager는 기존 PersistentMockWorkflow를 확장하는 얇은 중앙 관리 Facade다.
새 Scheduler·Collector·자원 장부·보안 판정 엔진은 없다.

한 Manager/DB는 명시적인 **Host ID 하나**에만 연결한다. Host ID는 호출자의 식별 선언이며
실제 하드웨어 탐지/인증의 증거가 아니다. Registry 기본 한도 32/최대 64, 기존 workflow
보존 기본 32/최대 64, Host FIFO·보고·SQLite 한도는 유지한다. 등록 합계 예산이 Host보다
큰 것은 가능하지만 각 등록 예산은 구성 CPU/RAM 상한 안이어야 한다. 등록은 예약이 아니다.

| Python API | 동작 |
| --- | --- |
| `register_harness(harness_id, agent_id, resource_budget)` (keyword) | Host에 식별·명시 CPU/RAM 예산 등록, 같은 ID 중복 거절 |
| `list_harnesses(host_id=None)` | 등록 순서의 Harness별 상세 조회 |
| `harness_status(harness_id)` | 현재/과거 Workflow ID, 실행 상태, 예약, 최신 보관 보고서·최초 수신 시각, 현재 위험·Health·신선도 |
| `host_status(host_id)` | 동일 시점의 Harness 목록, 공유 예약/가용 pool, FIFO ID, 상태·위험·Health·신선도 counts |
| `unknown_harnesses(axis='EXECUTION')` | 실행 UNKNOWN; SECURITY는 현재 위험 UNKNOWN; ANY는 두 조건의 합집합 |
| `recent_audit(limit=100, harness_id=None, host_id=None)` | 최신 순서의 구조화된 Audit, 기본 100/최대 512, Harness/Host 범위 검증 |

다른 Host ID는 빈 정상 결과로 바꾸지 않고 UNKNOWN_MANAGED_HOST로 거절한다. 존재하지
않는 Harness·유효하지 않은 query 한도/axis도 명시적으로 거절한다. Python 호출자는 신뢰된
로컬 제어부이며 사용자 인증·네트워크 권한 서비스가 아니다. 공개 API로 원본 로그·Credential·
Agent 내부 대화·Tool 인자를 전달하지 않는다. 상세 보고는 기존 privacy-minimal SecurityReport다.

등록만 한 Harness는 실행 UNKNOWN, 위험/Health/신선도 UNKNOWN, 마지막 보고 없음이다.
정적 등록이나 Mock 결과로 실제 실행 가능성·안전성·승인을 VERIFIED로 바꾸지 않는다.

## 실행·예약·보고의 분리

등록 후에도 기존의 **정확한 MockWorkflowRequest/Review**가 필요하다. Agent ID·Harness ID·
등록 예산을 확인한 뒤 기존 submit의 Source/Evidence/Target/연결 검토로 전달한다. 제출만으로
실행하지 않으며 기존 dispatch_next/reserve_next/start_reserved를 호출해야 한다. 동일 Harness의
QUEUED/RESERVED/STARTING/RUNNING 요청은 한 번에 하나만 허용한다. UNKNOWN runtime도
기존 queue의 active/예약을 유지하므로 새 Run으로 우회할 수 없다. 종료 확인 후 새 Run ID와
새 전체 요청 검토로 순차 재실행할 수 있다. Registry를 재등록하거나 기존 Run을 덮어쓰지 않는다.

MockHarnessWorkflow에 `max_concurrent` 선택 인자를 추가했으며 기본값은 계속 1이다.
CentralHarnessManager도 기본 1, 기존 Host 상한은 32다. 여러 Mock Harness가 실행되어도
**동일한 Host FIFO와 CPU/RAM 예약 장부**를 사용한다. 선두가 자원 부족/UNKNOWN이면
후순위 작은 요청도 우회하지 않는다. CPU/RAM 사용량 측정이나 OS quota 강제가 아니다.
대기/예약 취소, 실행 실패, 확정 종료는 기존 경로로 처리하고 종료 미확인은 예약을 보존한다.

최신 보관 SecurityReport는 Harness의 모든 Run 중 마지막 **새 보고 최초 수신 시각**을
기준으로 선택한다. 같은 시각은 나중에 제출한 Run을 우선한다. 중복 보고·재전송은 수신 시각을
갱신하지 않는다. 이전 Run의 보고서는 이력으로 보관하고 `latest_report_is_current_run=false`로
구분한다. 현재 위험·Health·STALE/UNKNOWN은 **현재 Run의 기존 Collector 판정**만 사용한다.
예전 낮은 위험 보고서를 새 Run의 정상 상태로 재사용하지 않는다.

Host 집계는 Harness당 한 번씩 enum별 counts를 계산한다. 과거 Run/Source 수나 중복 보고
수로 위험을 중복 계수하지 않는다. UNKNOWN과 STALE·missed_episodes를 별도로 노출하며
누락을 공격 이벤트로 해석하지 않는다. Host 전체의 새로운 위협 판정/등급을 만들지 않는다.
집계·보고 수신·ACK 조정은 보안 대응·실행 승인·예약 반환을 수행하지 않는다. Restricted Response
UNKNOWN, WRITE_DENIED와 기존 Source/Evidence 검증을 유지한다.

## SQLite와 복원

기존 PersistentHarnessState에 선택적 `management`를 추가했다. Registry·등록 Audit·기존
Host/FIFO/보고/전달 상태는 동일 snapshot·SQLite 트랜잭션에 기록한다. Registry에는 식별·
예산만 보관하고 실행/보고 상태를 별도 복제하지 않는다. 저장 계약은 등록 지문·Host/Agent 매핑·
예산·활성 Run 중복을 재검증한다. 실패 시 기존 7I rollback/fail-closed 동작을 따른다.

HARNESS_REGISTERED는 기존 ReportAuditEvent의 새 고정 code이며 Host/Harness/Agent ID와
등록 지문을 저장한다. 임의 사유문/로그를 추가하지 않는다. 기존 Audit의 새 optional 필드는
null이면 직렬화에서 제외하고 management도 없으면 제외한다. **기존 7I JSON·Audit hash를
읽을 수 있도록 유지**하며 과거 DB·승인 기록을 수정하지 않는다. Registry가 없는 DB를 중앙
Manager로 자동 승격하거나 중앙 DB를 일반 Workflow로 실행하지 않는다. 이 경우 명시적으로
거절한다. additive snapshot 확장이며 SQL DDL/user_version=1과 기존 마이그레이션 차단 정책은
변경하지 않는다. 새 중앙 필드가 있는 JSON을 구형 reader가 읽는다는 의미는 아니다.

`CentralHarnessManager.resume(store)`는 등록·중복 방지·FIFO·예약·최신 이력을 복원한다.
기존 active Run은 UNKNOWN, 현재 위험/Health도 UNKNOWN이며 자동 재실행하지 않는다.
Pending은 DELIVERY_UNKNOWN, ACK 조정과 실제 종료 확인은 별개다. 종료가 명시적으로 확인된
Mock Run에만 기존 confirm_termination을 사용한다. 실제 서버에서는 신뢰된 종료 observer가 필요하다.

다중 Harness 테스트에서 발견한 7I 복원 경로도 보완했다. 재시작 이후 거절된 요청의 메모리
rollback이 UNKNOWN Run에 정상 Mock stop 핸들을 재생성하지 않도록, UNKNOWN 상태의
복원에는 항상 종료 미확인 핸들을 사용한다. 조회/중복 등록 거절 뒤에도 예약은 유지된다.

DB private 경로·single writer/session·symlink/hardlink/교체 방지·손상/스키마 차단·Audit 및
checkpoint hash 검증은 7I를 재사용한다. 로컬 체인 검사를 SOC Audit 인증으로 승계하지 않으며
`NOT_VERIFIED`를 유지한다. 복수 DB/독립 Manager 사이의 전역 예약·분산 조정은 제공하지 않는다.

## 사용 예

```python
with SQLiteHarnessStateStore(private_directory / "central.sqlite") as store:
    manager = CentralHarnessManager(
        store,
        host_id=declared_host_id,
        capacity=capacity,
        availability=mock_pool,
        start=aware_utc_start,
        max_concurrent=2,
    )
    # 각각 기존 Agent의 정적 분석/연결 검토를 통과한 inert Mock 요청이다.
    for request, exact_review in approved_mock_requests:
        manager.register_harness(
            harness_id=request.plan.context.harness_id,
            agent_id=request.plan.context.agent_id,
            resource_budget=request.limits,
        )
        manager.submit(request, exact_review)
    manager.dispatch_next()
    manager.dispatch_next()
    view = manager.host_status(declared_host_id)

with SQLiteHarnessStateStore(private_directory / "central.sqlite") as store:
    recovered = CentralHarnessManager.resume(store)
    unknown = recovered.unknown_harnesses()  # 활성 Run은 UNKNOWN/예약 유지
```

private_directory는 호출자가 별도로 준비한 0700 디렉터리다. Registry/조회도 기존 영속 Facade
트랜잭션을 거치며 하위 Host·Clock·Collector 변경 API를 직접 호출해 기록을 우회할 수 없다.
조회에서 새 STALE/상태 변화 Audit가 생기면 함께 저장한다. 저장/무결성 오류는 성공한 중앙
snapshot으로 반환하지 않는다. 동기 로컬 API이며 daemon이나 실행 worker를 만들지 않는다.

## 검증과 남은 인수

새 단위/통합 테스트는 등록·중복/한도·Host/Agent/예산 바인딩, 2개 실행+FIFO 대기,
CPU/RAM/UNKNOWN 부족, 작은 후순위 우회 차단, 취소/실패/종료 미확인, 보고별 위험·중복·
STALE·이전 Run 이력, SQLite 원자성/복원/Audit 변조, 기존 JSON/API와 7I rollback 보안을 검증한다.
socket/process 생성은 테스트에서 차단하고 가상 Clock과 고정 Mock Observation만 사용한다.

실제 다중 프로세스/컨테이너 동시 실행·CPU/RAM/간섭 측정·OS 종료/장시간 복구, 인증된 SOC
보고와 서버 권한/네트워크 전송·다중 Host 조정은 미검증이다. SIGKILL·전원/디스크 장애·백업/
migration 인수도 후속이다. 이번 Mock 통과를 실제 SOC 설치·모델 추론·기능 동등성으로 확장하지 않는다.
테스트 기록·전후 hash·변경 목록은 `artifacts/phase7j-central-management-20261016/`에 보관한다.
Git commit/push는 수행하지 않는다.

이번 검증 결과는 신규 중앙 관리 테스트 **43 passed**와 기존 7I 보안 회귀 추가 **1 passed**,
전체 오프라인 **1194 passed / 34 skipped / 0 failed**다. 변경 전 기준은 **1150 passed /
34 skipped**였다. Ruff lint·format과 tracked/이번 작업 파일의 whitespace 검사를 통과했다.
skipped는 비활성 Docker/Build/Installation/Observer 테스트로 실제 실행 증거가 아니다.

별도 `multi-harness-demo/multi-harness-demo.json`에서 3개 등록 → 2개 실행/1개 FIFO 대기 →
high/low/UNKNOWN 각 1개 → 보고 2개 STALE → 재시작 후 활성 2개 UNKNOWN → 종료 미확인
취소에도 4코어 예약 유지 → 명시적 종료/다음 FIFO 실행 → 최종 예약 0을 확인했다.
입력은 이전 7H의 inert 정적 Fixture 계획이며 Native/최적화 실측을 재사용한 결과가 아니다.
이전 7I 결과 DB의 **별도 사본**을 현재 모델로 읽고 일반 PersistentMockWorkflow로 복원해
기존 JSON/Audit 체인의 호환성도 확인했다. 원본 DB·기존 실행 기록은 수정하지 않았다.

Phase 7L 후속: [읽기 전용 로컬 CLI](PHASE7L_LOCAL_CLI.md)는 inspect_read_only로 기존 중앙 조회 API를 사용한다. 기록 시각의 메모리 projection이며 resume/checkpoint·실행·종료·권한 변경은 없다. Manager가 DB를 소유 중이면 BUSY로 거절한다. 과거 실행 상태와 현재 생존 UNKNOWN을 구분하며 기존 writer API/JSON/SQL 스키마는 유지한다.
