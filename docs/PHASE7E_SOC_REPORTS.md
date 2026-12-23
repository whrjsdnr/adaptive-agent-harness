# Phase 7E — SOC Runtime Adapter와 SecurityReport

2026-10-16. 로컬 기능 구현·Mock 검증 범위다. 실제 SOC 설치·실행·추론·외부 통신은
수행하지 않는다. Phase 6A의 **설치 BLOCKED / 전체 INCONCLUSIVE**는 유지한다.
[로컬 전략](LOCAL_FEATURE_FIRST.md), [Host FIFO](PHASE7D_HOST_FIFO.md)를 따른다.

## 책임과 확인한 SOC 인터페이스

SOC 저장소는 수정하지 않고 기준 커밋 `e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b`의
Git blob을 정적으로 읽었다. 조사 시 현재 SOC HEAD는 `df96d37d951e0fdf3ba047768aa024dbf353052a`로
달랐으며 미커밋 변경도 있었다. 최신 작업 트리를 기준 버전에 합치거나 그 검증을 승계하지 않는다.
파일별 SHA-256은 로컬 `artifacts/phase7e-soc-reports-20261016/soc-interface-source-evidence.json`에
있다. 소스 읽기는 SOC import/실행이나 현재 소스의 기능 검증이 아니다.

| 기준 소스 | 확인한 계약 | 이번 경계 |
| --- | --- | --- |
| `investigation/runtime/service.py`, `models.py` | SOCRuntime의 `start(incident_id)`, `artifacts(incident_id)`, WorkflowResult의 상태·terminal·failure | `start`는 조사 워크플로 시작이며 프로세스/Health/보고 API가 아니다. Adapter가 호출하지 않는다 |
| `assessment/models.py`, `state/enums.py` | ThreatAssessment의 ID·severity·Evidence ID, `info/low/medium/high/critical` | upstream 판정의 ID/위험도만 전달; Harness가 위험을 계산하지 않는다 |
| `security_ai/models.py` | SecurityAIResult의 result/incident/model ID·prediction·optional confidence·JSON scores/explanation | Quality/Edge/DNS 슬롯은 해당 envelope의 ID·payload hash만 수신. 원본 prediction/scores/설명은 전달하지 않는다 |
| `tools/models.py`, `tools/enums.py` | READ 권한 `system_read/network_read/file_read`; ToolResult는 성공 결과이며 실행 승인이 아니다 | 정규화된 결과 참조만 수신. 인자·출력·실제 Tool 실행은 없음 |
| `policy/models.py`, `approval/models.py` | `allow/require_approval/deny`, Action-bound ApprovalRequest | READ 판정만 연결. 승인 객체나 원본 입력을 복사하거나 실행 권한으로 바꾸지 않는다 |
| `security_ai/external/runtime_store.py`, `review/models.py` | SecurityAudit의 event ID·체인 참조, ApplicationAudit | upstream ID/hash 참조이며 Audit 체인 검증은 `NOT_VERIFIED` |

별도 SOC Health endpoint·주기적 보고 프로토콜·인증 transport는 **UNKNOWN/미구현**이다.
`SOCObservationSource.observe()`는 향후 그 transport를 주입할 Port이며 SOC의 기존 메서드라고
주장하지 않는다. 이번 실제 구현 provider는 `MockSOCAdapter`뿐이다. SOC 소스와 SDK를 import하지 않는다.
보안 판정 엔진이나 실행 Adapter를 중복 구현하지 않는다. 기존 문서의 SecurityReviewRequest/Result는
향후 설계 경계이며 이번 SecurityReport를 실행 보안 승인으로 대체하지 않는다.

## 공통 계약

`contracts/security_report.py`는 기존 frozen/extra-forbid Pydantic `Contract`를 재사용한다.
기존 계약·Enum·JSON은 바꾸지 않는다.

- `SOCBinding`: Agent/Harness/Run/Queue Request UUID, Agent Source SHA-256, SOC revision,
  SIMULATED/MEASURED/UNVERIFIED 출처. 신뢰된 호스트 조립부가 등록하는 identity이며 인증 증명은 아니다.
- `SecurityReport`: report ID·version `security-report:v1`, schema `1.0`, 생성 UTC/보고 기간,
  UNKNOWN 포함 위험도·AgentHealth·이벤트·구조화 AssessmentSummary·Evidence·READ Policy와 Audit 참조.
  `advisory_only=true`, `execution_authorized=false` 고정이다.
- `ReportEvidenceReference`: 원본 내용을 제외한 record UUID·SHA-256·Agent/Run·kind·출처.
  동일 Agent/Run/출처와 참조 종류를 검증한다. Assessment/모델은 원본 record ID와도 연결한다.
- `ReadOnlyInvestigationResult`: READ 권한·결과 ID·Evidence 참조만 포함한다. WRITE 권한은 거부한다.
- `SOCModelResultReference`: Quality/Edge/DNS 각 1슬롯. 미수신 결과는 UNKNOWN이며 숫자 0이나
  추론 성공을 생성하지 않는다. REPORTED는 SecurityAIResult ID·incident ID·payload hash와 같은
  Evidence 참조가 필요하다. hash는 내용을 식별할 뿐 모델 출력의 타당성/실행 성공을 입증하지 않는다.
- `SOCObservation`: 보고서와 별도로 RUNNING/STOPPING/EXITED/FAILED/UNKNOWN을 수신한다.
  Agent의 종료 보고는 호스트 프로세스 종료 확인이 아니다. 종료/실패와 모순되는 Health는 거부한다.

Risk는 upstream Assessment와 같아야 한다. Evidence가 없는 이벤트/확정 Assessment/READ 성공/Policy
판정은 거부한다. 이벤트가 없다는 이유로 위험을 낮추지 않는다. Restricted Response는
UNKNOWN/NOT_REPORTED만 받고 READY로 승격하지 않는다. WRITE_DENIED도 기존 판정 참조가 있어야
하며, READ `allow`는 WRITE나 실행 승인에 적용되지 않는다.

## 개인정보·크기·시간·중복

원본 로그, 파일 경로, IP/계정, API Key, Tool 인자, Provider Context, Agent 내부 대화 및 자유 문장
필드를 받지 않는다. `assessment_summary`는 검토된 공개 구조(ID/status/risk/참조)이며 raw LLM 요약이 아니다.
임의 extra 필드는 거부하고 raw 입력/예외를 로그에 쓰지 않는다. 실제 upstream 내용을 읽어 비식별화하는
provider는 후속이며, 향후 transport도 ValidationError의 원본 `.errors()` payload를 공개하면 안 된다.

전체 보고서는 UTF-8 JSON **64KiB** 이하, 이벤트 64·Evidence 128·조사 32·모델 슬롯 3개다.
receiver는 JSON 파싱 전에도 byte cap을 적용한다. 기간 시작 ≤ 종료 ≤ 생성, timezone-aware UTC를 검증한다.
Adapter의 기본 최신성 한도는 300초(명시 설정 1~86400초)이며 미래/기간 역전/이전 생성 시각을 거부한다.
Host의 현재 상태와 SOC의 수신 상태를 혼동하지 않고, 관찰 부재·stale·보고 실패 Health는 UNKNOWN이다.

`SecurityReportReceiver`는 단일 프로세스 메모리 수신함이다. 기본 128건(설정 상한 4096), 초과 시
자동 삭제 대신 명시적 archival 필요 오류다. 동일 report ID·동일 전체 digest는 DUPLICATE,
내용/시각이 달라지면 REPORT_ID_CONFLICT다. digest에는 metadata 시각도 포함한다.
다른 Binding으로 조회·수신하면 거부한다. 중복 경쟁은 lock으로 직렬화한다.
영속 보관·프로세스 재시작 후 replay 차단·HTTP/전송 인증·주기적 worker는 구현하지 않았다.

## Host FIFO 연동과 사용 순서

1. 기존 승인된 handle을 Host Manager에 등록·명시 dispatch한다. 보고 Adapter는 실행을 시작하지 않는다.
2. 신뢰된 조립부에서 해당 요청의 Agent/Source/Harness/Run에 맞는 `SOCBinding`을 등록한다.
3. `MockSOCAdapter(SOCObservation(...))`를 주입해 `SOCRuntimeAdapter(host, binding, source)`를 만든다.
   Mock은 SIMULATED만 허용한다. 실제 provider와 인증/출처 검증은 별도 구현·승인 대상이다.
4. `status()`는 atomic Host 조회와 마지막 수신 상태, `health_check()`는 최신 활성 SOC의 수신 Health를
   돌려준다. 상태 조회만으로 실제 Health 검사가 수행되지는 않는다.
5. `poll()`은 Host RUNNING 및 취소/stop 부재를 확인하고 read-only provider를 한 번 조회한다.
   identity/시간/계약 재검증 후 Host를 다시 확인하여 수신 중 취소/종료가 있으면 차단한다.
6. 두 번째 atomic Host observation을 수신 허용 판정 시점으로 삼는다. 그 이후 취소는 이미 허용된
   과거 보고서를 소급 폐기하지 않는다. 승인 시점과 보관 시점은 별도이며 장기 I/O를 lock 안에서 실행하지 않는다.
7. Host STOPPING/FAILED/CANCELLED/COMPLETED/종료 미확인 UNKNOWN에서는 새 보고를 수신하지 않는다.
   SOC STOPPING/EXITED/FAILED는 상태로 기록하고 이후 poll을 차단하되 예약은 보존한다.
   SOC UNKNOWN/보고 실패는 성공 보고로 바꾸지 않는다. 기존 저장 보고서는 identity가 일치하면 조회할 수 있다.

`SOCRuntimeStatus.execution_state`는 Host가 RUNNING이어도 SOC의 종료/실패/UNKNOWN과
일치하지 않으면 UNKNOWN이다. Host의 마지막 상태와 SOC의 관측 상태를 별도 보존하며
미확인 실행을 COMPLETED/FAILED로 확정하거나 자동 재시도하지 않는다.

`HostHarnessManager.observe_request()`는 queue/runtime/stop-in-progress를 한 lock 아래 반환하는
읽기 전용 추가 API다. 기존 start/stop/finish·예약·상태 전이를 변경하지 않는다. Adapter/receiver는
finish/cancel/stop을 호출하지 않으며 SOC 종료 보고로 예약을 반환하지 않는다. 기존 신뢰된 Runtime
관찰자의 명시적인 종료 확인만 기존 API를 통해 자원을 반환한다. 보고서 수신과 자원 권한은 분리된다.
현재 연결은 FIFO 등록 요청에 한하며 legacy 직접 start의 자동 보고 연결은 제공하지 않는다.

## 검증과 한계

`tests/unit/test_soc_security_reports.py`는 정상/경고/위험/UNKNOWN, Health·모델 부재·READ 조사,
정책/Audit 참조, JSON/UTC/크기/중복/변조/다른 Run, 보고 실패, stale, 취소 중 수신·stop 경합,
실패/종료 미확인 예약 보존, 기존 FIFO의 다음 요청 처리 경계를 Mock으로 검증한다.
실행 결과는 로컬 `artifacts/phase7e-soc-reports-20261016/`에 별도 보존한다.
이번 전체 오프라인 회귀는 **931 passed / 34 skipped**(신규 보고 테스트 62개 포함), Ruff lint·format 및 diff 검사는 통과했다. skip은 통과 증거가 아니다. Docker/실제 SOC는 실행하지 않았다.

실제 SOC/모델/Tool·외부 네트워크·Docker를 실행하지 않았다. 실제 공급자 인증·timeout·전송 검증,
Audit 체인 검증, 자연 시작/설치·Native/Container 동등성·서버 동시 실행/성능은 미검증이다.
다음 로컬 작업은 분석→Hardware/Porting→FIFO→Mock 평가→보고 수신의 전체 흐름을 합치는 것이다.
실제 SOC 연결은 기존 Phase 6A 설치·기능 동등성 gate와 별도 승인 후 진행한다.

## Phase 7F 후속 구현

기존 계약·poll API를 유지하고 `receive_observation()`/Receipt Sink와 메모리 publication rollback을 추가했다. 주기 수집·로컬 Transport·중앙 수신/Audit는 [Phase 7F](PHASE7F_CENTRAL_REPORTING.md)를 따른다. 실제 SOC·인증 통신·영속 보관·worker와 Phase 6A 실행은 여전히 미검증이다. 위 931/34는 Phase 7E 당시 결과로 보존한다.
