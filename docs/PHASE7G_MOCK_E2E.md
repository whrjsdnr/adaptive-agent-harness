# Phase 7G — 부화장 전체 Mock E2E 통합

2026-10-16. 정적 분석과 메모리 Mock 실행을 연결한 로컬 인수 범위다.
실제 Agent/SOC import·실행, Docker, 네트워크, 모델 추론, 설치를 수행하지 않는다.
Phase 6A는 **설치 BLOCKED / 전체 INCONCLUSIVE**를 유지한다.

## 기존 모듈 조합과 단계별 입출력

`orchestration/mock_workflow.py`의 `MockHarnessWorkflow`가 아래 기존 API를 호출한다.
분석기·스케줄러·보안 판정·수신 엔진을 새로 만들거나 기존 공개 API를 변경하지 않는다.

| 단계 | 기존 구현 | 입력 → 출력 / 연결 근거 |
| --- | --- | --- |
| 분석·요구/Evidence | AgentAnalyzer, CompatibilityEngine | 기존 프로젝트·명시 운영 요구 → source-bound AgentProfile/RequirementAnalysis |
| Hardware 후보 | HarnessSpecificationGenerator.plan_hardware | AgentProfile·TargetProfile·EvidenceCompatibilityReport → HardwareHarnessPlan |
| 연결 계획 | PortingManager.plan_connection_contracts | 같은 프로파일·Hardware 계획·명시 ConnectionBinding → ConnectionSpecificationPlan |
| Mock 연결 검증 | PortingManager.validate_mock_connections | 고정 MockConnectionFixture → MockConnectionValidation; 전체 UNKNOWN 보존 |
| FIFO 등록 | HostHarnessManager.submit | 명시 Mock 검토·예산 → Queue Request/Run ID, QUEUED |
| 예약·시작 | HostHarnessManager.dispatch_next | FIFO 선두·명시 가용 pool → 예약 및 내부 무동작 Mock handle 시작 |
| SOC 보고 | MockSOCAdapter | 호출자가 제공한 고정 SIMULATED SOCObservation → 기존 SecurityReport 계약 검증 |
| 주기 수신 | PeriodicReportScheduler, InMemoryReportTransport, CentralReportCollector | 가상 Clock·Envelope/Sequence/hash → Ack/Nack·최신 보고·Risk/Health/STALE |
| 종료·반환 | HostHarnessManager.finish/cancel | 명시 Mock 종료/Exit Code 또는 stop 확인 → terminal 상태·예약 반환 |

`plan()`은 소스 읽기만 한다. Source/Evidence/Target 및 계획을 검증하고 `bind()`로 명시 연결을
보완한다. 원본 코드를 import하거나 실행 명령을 추출해 실행하지 않는다. `submit()` 역시
등록까지만 수행하고 `dispatch_next()`를 별도로 호출해야 시작한다. 완료/취소도 다음 요청을
자동 시작하지 않는다. 보고 수신은 Host의 종료·예약 반환 API를 호출하지 않는다.

## Integration Contract와 지문

`contracts/mock_workflow.py`는 기존 Pydantic Contract와 Phase 7A~7F 모델을 조합한다.

- `MockWorkflowContext`: Workflow/Agent/Harness/Target/Run/Request UUID와 Source·AgentProfile·Target·RequirementReport·Harness·ConnectionPlan SHA-256.
- `harness_specification_kind=HARDWARE_HARNESS_PLAN`: Harness hash는 생성기의 **정적 후보 계획**을 뜻한다. 실행용 ContainerHarnessSpecification·Docker 패키지가 생성됐다는 의미가 아니다.
- `MockWorkflowPlan`: 위 문맥과 원래 프로파일·Hardware/연결 계획·설정 파일 선택을 함께 보존한다.
- `MockWorkflowRequest`: 계획·CPU/RAM 한도·정확한 Fixture·시작/종료 실패 설정·보고 정책·SOC revision 참조를 결합한다. SOC revision은 Mock 식별자이며 그 Agent 버전의 실행 증거가 아니다.
- `MockWorkflowReview`: 전체 요청 hash와 선택한 연결 ID에 결합된 **INERT_MOCK_ONLY 검토 선언**이다. 인증된 보안 승인/실제 실행 승인 계약이 아니며 실제 Executor에 전달하지 않는다. 권한 플래그·임의 실행 handle·argv·실행 callback을 받지 않는다.
- `MockWorkflowSnapshot`: 연결 검증·FIFO 상태·보고 일정/수신 상태·SecurityReport ID·순서 있는 단계 기록을 결합한다. `execution_evidence=SIMULATED`, `verification_status=UNKNOWN`, 실제 실행 승인 false, Audit 무결성 NOT_VERIFIED를 고정한다.

계획의 의미 지문은 기존 `content_hash()` 규칙을 사용한다. 실행 검토의 `request.digest`는 Fixture 업무 데이터의 created_at/schema_version도 생략하지 않는 전체 요청 JSON hash다. 보고서/Envelope의 전달 digest는 기존의
전체 JSON hash를 사용한다. hash는 인증·서명이 아니다. Mock 검토 선언도 사용자를 인증하지 않는다.
등록과 시작·관측 입력·각 수집 tick에서 기존 Generator/Porting 검증을 재사용해 계획을 재계산한다.
Agent 소스와 설정을 정적으로 다시 읽어 전체 AgentProfile을 비교하므로 legacy Source hash에
포함되지 않은 설정 변경도 이전 Evidence를 무효화한다. 해시만 다시 계산한 다른 의미의 계획은 거부한다.
Target은 제공된 고정 프로파일을 비교하며 실제 호스트를 재측정하지 않는다.

종료/취소는 원래 Run의 보존된 문맥으로 처리한다. 소스 변경 때문에 안전한 정리까지 막지 않는다.
이는 무동작 handle만 사용하는 Mock 조합이며, 실제 실행에서의 파일 교체/TOCTOU 안전성이나
프로세스 실행 승인·원본 보호를 대체하지 않는다. 실제 실행 Adapter는 별도 게이트가 필요하다.

## UNKNOWN과 연결 검토

정적 Hardware 전체 UNKNOWN을 FIT으로 바꾸지 않는다. 관찰된 연결은 모두 명시 binding과
검토 ID 선택 및 고정 Fixture가 있어야 하고 각각 MOCK_PASS를 요구한다. 미선택·미승인·실패·
Timeout·스키마/인증 미확인 연결은 등록 전에 차단한다. CPU/RAM 최소 요구와 Target 상한도
모두 알려져야 하며 그 범위 내의 명시 예산만 허용한다. 물리적으로 UNSUPPORTED면 차단한다.

원래 요구 자체가 UNKNOWN인 연결은 Fixture로 보완하지 않고 검증 결과에 그대로 남긴다.
명시적으로 선택된 **관찰된 연결만** Mock 시험하며, 남은 UNKNOWN이 불필요하다는 뜻은 아니다.
전체 연결 결과가 UNKNOWN인 채 무동작 Mock 흐름이 COMPLETED가 될 수 있다. 이는 실제 Agent의
연결 준비·실행 가능성·기능 동등성·성능 검증 완료가 아니다. 실제 실행 권한은 계속 false다.

## 호출 방식과 가상 시간

흐름을 실행하는 재현 가능한 예제는
`tests/integration/test_mock_workflow.py::test_full_e2e_static_plan_fifo_reports_stale_completion_and_json`
및 `test_all_eight_mock_connection_types_in_one_workflow`다. Fixture의 첫 문장은 실행 시 실패하도록
만들어져 있으며 static AST 분석만 한다. 모든 새 E2E 테스트는 process/socket 생성을 차단한다.

호출 순서는 다음과 같다.

1. `MockHarnessWorkflow.plan(project, target, operational_requirements=..., configuration_files=...)`
2. `MockHarnessWorkflow.bind(plan, bindings)` 및 정확한 MockConnectionFixture 작성
3. `MockWorkflowRequest(...)`와 그 전체 JSON `request.digest`에 결합된 MockWorkflowReview 작성
4. `MockHarnessWorkflow(capacity=..., availability=..., start=aware_utc)` 생성
5. `submit(request, review)` → `dispatch_next()` → `snapshot(workflow_id)`
6. `clock.advance(60)`, `set_observation(workflow_id, simulated_observation)`, `tick()`
7. 필요한 가상 주기를 진행하며 `snapshot()`으로 FRESH/STALE/UNKNOWN과 예약을 따로 조회
8. `complete(workflow_id, exit_code=0)` 또는 `cancel(workflow_id)`로 명시 정리
9. 다음 `tick()`에서 종료된 Host를 관측해 보고 일정 STOPPED를 확인 (다음 Harness 자동 시작 없음)

`execution_status`는 Host/FIFO 관측이고, SOC 관측과 결합한 상태는 `reporting.execution_state`다. Host RUNNING과 SOC UNKNOWN/종료 불일치를 합쳐 성공으로 표시하지 않는다. 종료 직후 저장된 보고 일정 상태는 다음 명시 tick에서 STOPPED로 갱신한다.

실제 sleep·worker·백그라운드 수집은 없다. 가상 Clock은 aware UTC에서 시작하고 호출당
0~86400 정수 초만 전진한다. 기본 수집 60초·grace 5초는 기존 보고 계약 그대로다.
Mock 시작 관측 시점에 누락 기준을 설정한다. 호출이 없었다면 가상의 진행/보고서를 생성하지 않는다.
위험/Health는 입력된 SOCObservation에서만 받고 새 보안 판정·대응 명령은 만들지 않는다.
Quality/Edge/DNS 미수신 슬롯은 UNKNOWN, Restricted Response UNKNOWN과 WRITE 정책은 유지한다.

## 실패·정리·Audit

| 실패 | 처리 / 실행·자원 경계 |
| --- | --- |
| Evidence/Target/Source 변조·미검토 연결·Mock 실패 | 등록 또는 다음 단계 전에 거부; 실제 실행 권한 생성 없음 |
| CPU/RAM 미확인·Target 자원 부족 | UNKNOWN/UNSUPPORTED 보존; 예산 미확인이면 등록 차단 |
| Host 가용 pool 부족/UNKNOWN | QUEUED 유지, 후순위 우회·가상 시작 이벤트 없음 |
| QUEUED/RESERVED 취소 | 기존 API로 한 번만 해제, 자동 다음 실행 없음 |
| Mock 시작 실패 | 기존 Host 정리/stop 확인 후 FAILED; 미확인 종료는 UNKNOWN/예약 유지 |
| 보고 누락 | 기본 65초 초과 시 STALE; 현재 위험/Health UNKNOWN, 예약 유지 |
| 중복·변조·Sequence 역전 | 기존 중앙 검증/Idempotency·Nack 사용; 원래 수신 시각 보존 |
| Ack 유실 | 같은 Envelope만 제한 재전송; 최종 불명은 DELIVERY_UNKNOWN/예약 유지 |
| SOC 종료·실패 보고 | Host 종료 확인으로 간주하지 않음; 별도 실행 상태 UNKNOWN |
| Host stop 미확인 | 자원 유지; complete()로 불확실성을 덮어쓸 수 없음 |
| 보고 Audit 저장 실패 | Ack/부분 보고 publication 거부·되돌림; Host 자원 유지 |
| 초기 보고 등록/Audit 실패 | 이미 등록된 QUEUED 요청 취소; 시작 불가 |

단계 trace는 해당 API가 실제 반환한 정적/Mock 결과 hash와 가상 시각만 기록한다. 실제 실행
타임라인/OS 측정값이 아니다. 기본 Workflow 32개(상한 64), 단계 기록 256개(설정 범위 8~256)이며
종료/취소와 보고 일정 정지 기록을 위한 두 자리를 남기고 추가 진행을 막는다. 이전 이력을 자동 삭제하지 않는다.
보고서/전달/Audit의 기존 메모리 한도와 재시도 상한도 유지한다.

기존 MemorySecurityReportStore의 공개 보고 metadata·ID/hash·enum Audit를 재사용한다.
원본 로그·인증정보·Tool 인자·대화는 받지 않는다. Workflow snapshot에도 Agent 소스 본문이나
Mock 응답 본문을 복제하지 않는다. 새 정적 계획의 Source 경로는 호출자 입력이므로 공개 로그에
전체 요청/ValidationError payload를 출력해서는 안 된다. 메모리 예외 복구는 프로세스 crash
내구성·체인 무결성·인증 통신·exactly-once 외부 효과의 증거가 아니다.

## 검증과 실제 서버 인수

관련 테스트, 전체 오프라인 pytest, Ruff lint/format 및 diff 검사를 실행한다. 최종 명령·결과·
Mock snapshot/Audit·이번 작업 전후 파일 지문은 로컬
`artifacts/phase7g-full-mock-e2e-20261016/`에 보존한다. skip은 실행 성공 증거가 아니다.
최종 신규 E2E는 **48 passed**, 전체 오프라인 회귀는 **1042 passed / 34 skipped**다.
Ruff lint·format, tracked diff 및 이번 신규/수정 파일의 whitespace 검사를 통과했다.

실제 SOC 39개 Wheel 설치·Python 3.12.14 Native/Container 동등성·Quality/Edge/DNS 추론,
실제 서버 자원 quota/동시 실행/장시간 안정성, 인증된 provider/transport·영속 보관·Audit 체인은
후속 별도 승인·실행 증거가 필요하다. Mock 최적화 성능이나 실제 배포 후보를 새로 주장하지 않는다.
다음 로컬 단계는 불명 전달의 명시적 수동 조정/기록 복원과 영속 저장 경계 검토다.
기존 SOC/ML, Wheel/모델·승인/실험/실패 기록, 미커밋 작업을 보존하며 commit/push하지 않는다.

## Phase 7H 후속 연결

[Phase 7H](PHASE7H_MOCK_OPTIMIZATION.md)는 기존 IncubationEngine의 Fixture 전용 적응 루프와 submit_optimized()를 연결한다. 선택된 추적용 Mock HarnessSpecification은 새 optional 필드와 별도 kind/hash로 표현하며 기존 7G 입력 JSON에는 필드를 추가 출력하지 않는다. 실제 후보 채택·실행 승인·배포는 계속 분리한다.

Phase 7I 후속: 선택적 [SQLite Mock 복원](PHASE7I_PERSISTENT_RECOVERY.md)을 추가했다. 기존 메모리 API는 유지한다. 활성 실행은 UNKNOWN/예약 유지, Pending은 DELIVERY_UNKNOWN/수동 원장 조정이며 자동 재실행이나 실제 SOC/프로세스 생존 확인은 제공하지 않는다. 위 수치는 각 단계 당시의 검증 기록이다.

Phase 7J 후속: [단일 Host 중앙 관리](PHASE7J_CENTRAL_MANAGEMENT.md)에서 선택적 Registry·다중 Mock 조회/집계를 연결했다. max_concurrent 기본 1은 유지하며 기존 FIFO/SQLite를 사용한다. 재시작 후 오류 rollback에서도 UNKNOWN Run의 종료 미확인 핸들을 유지하도록 보완했다. 실제 실행·종료 증거와 승인 경계는 그대로다.
