# Phase 7F — 중앙 보안 보고와 주기 수집

2026-10-16. [Phase 7E](PHASE7E_SOC_REPORTS.md)의 SecurityReport·SOC Port·수신 검증과
[Phase 7D](PHASE7D_HOST_FIFO.md)의 Host 조회를 재사용한다. 실제 SOC·모델·Tool·네트워크를
사용하지 않는 로컬 Mock 기능이다. Phase 6A **설치 BLOCKED / 전체 INCONCLUSIVE**를 유지한다.

## 구성과 책임

| 파일 | 역할 |
| --- | --- |
| `contracts/reporting.py` | Source Identity·Envelope·Ack/Nack·수집 정책·조회 snapshot·Audit 계약 |
| `orchestration/reporting.py` | CentralReportCollector와 PeriodicReportScheduler |
| `runtime/report_transport.py` | Clock/Transport/Endpoint Port, UTC Clock, In-memory Transport |
| `storage/reporting.py` | 기존 SecurityReportReceiver에 결합한 제한된 메모리 보고/Audit 저장 |
| `orchestration/security_reports.py` | 기존 poll과 같은 `receive_observation()` 검증 경로·Receipt Sink Port·메모리 publication rollback |
| `tests/unit/test_central_reporting.py` | 가상 Clock/소형 Mock 기반 주기·전송·복구·보안 경계 테스트 |

기존 JsonResultStore는 BaselineResult, JsonExperimentStore는 ExperimentOutcome/IncubationReport
저장용이다. 이를 보고서로 오용하거나 기존 파일 저장 API를 바꾸지 않는다. 기존 Contract·SecurityReport·
SOCBinding·수신 ID ledger와 Host 상태 조회를 재사용하고 메모리 Audit 계약만 추가했다.
SOC의 Audit 체인 검증이나 별도 보안 판정 엔진을 구현하지 않는다.

## 조립과 실행

```python
from adaptive_agent_harness.orchestration.reporting import (
    CentralReportCollector,
    PeriodicReportScheduler,
)
from adaptive_agent_harness.runtime.report_transport import InMemoryReportTransport

# host는 기존 승인된 Mock handle을 등록/dispatch한 HostHarnessManager다.
# clock.now()는 aware UTC를 반환한다. 테스트는 명시적인 가상 Clock을 주입한다.
collector = CentralReportCollector(host, clock)
transport = InMemoryReportTransport(collector, clock)
scheduler = PeriodicReportScheduler(collector, transport)
scheduler.register(source_identity, mock_soc_source)
# source_identity는 Host 요청의 Agent/Source/Harness/Run/Request에 결합한다.
# 첫 요청은 등록 시각 + 60초다. 호출자가 Clock을 전진시키고 tick을 호출한다.
scheduler.tick()
schedule = scheduler.snapshot(source_identity.source_id)
report_state = collector.snapshot(source_identity.source_id)
counts = collector.aggregate()
```

중앙 수집은 caller-driven 동기 `tick()`이다. import/생성 시 worker·타이머·프로세스·네트워크를
시작하지 않는다. 실제 Clock은 기본 UTCReportClock이며 가상 Clock으로 대기 없이 검증한다.
일정 해석에 Clock 역전이나 naive 시각을 허용하지 않는다. 주기적으로 tick을 호출하는 실제 서비스
루프/daemon은 이번 구현 범위가 아니다. 각 tick은 Source별 최대 한 번 시도하며 놓친 주기만큼
Agent를 연속 호출하지 않는다. Registry·다중 Source를 조정하지만 Agent 실행 Scheduler를 대체하지 않는다.

## 주기와 상태

- 기본 주기 60초, grace 5초. 주기는 1~86400초, grace는 0~3600초다. Source/Run별 독립 정책이다.
  실제 Agent 탐지 주기·설정에는 접근하지 않는다.
- 요청 시각·최근 시도·마지막 성공 수신·다음 정규 요청·재시도 예정 시각을 분리한다.
  마지막 성공 수신은 **새 보고서 최초 수신 시각**이며 Ack 재수신 시각이 아니다.
- `change_period()`는 다음 정규 요청을 현재 시각+새 주기로 바꾼다. 진행 중 Envelope·재시도 예산을
  초기화하지 않고 STALE/DELIVERY_UNKNOWN을 해제하지 않는다. 긴 재시도가 정규 주기를 넘겨도
  같은 Clock 시각에 새 주기를 즉시 연속 실행하지 않는다.
- 미수신 초기 상태는 UNKNOWN. 활성 Host의 마지막 수신(없으면 활성 관찰 시작)+주기+grace를
  넘으면 STALE이다. 고정 보고서 최대 나이(기본 300초)도 적용한다. 미수신/STALE 에피소드는 한 번씩
  기록하며 실제 손실 메시지 수를 추정하지 않는다. 새 보고서가 와야 STALE을 해제한다.
- 위험도 UNKNOWN과 신선도 UNKNOWN/STALE은 다른 축이다. 최신 보관 값(`reported_*`)과 현재
  표시 가능한 값(`current_*`)을 분리한다. 오래된 정상/낮은 위험을 현재 상태로 표시하지 않는다.
- Scheduler 상태는 WAITING → ACTIVE 또는 RETRYING → ACTIVE/FAILED/DELIVERY_UNKNOWN이다.
  Host 대기는 PAUSED, 종료는 STOPPED, 종료 미확인은 HOST_UNKNOWN으로 별도 표시한다.
  재전송 결과 불명은 Host 상태 변화나 주기 변경으로 없애지 않는다.

## Local Transport와 중복 처리

`ReportSourceIdentity`는 UUID와 기존 SOCBinding의 Source/Harness/Run 지문을 결합한다.
같은 Binding의 중복 등록/Source ID 교체를 거부한다. 같은 Harness의 다른 Run은 독립 등록 가능하다.
등록 기본 한도 64/최대 256이다. 이 단계는 SIMULATED Source만 허용하고
`authenticated_network=false`를 고정한다. 지문·SHA-256은 인증서/서명이나 실제 네트워크 인증이 아니다.

Envelope는 Source·UUID·Sequence·UTC 전송 시각·payload SHA-256·직렬화 SOCObservation을 갖는다.
기존 보고 64KiB와 Observation overhead 1024 bytes 한도를 유지한다. Receiver는 원래 SecurityReport
schema/Evidence/Binding/시간/권한 검증을 그대로 사용한다. 원본 Tool 인자·Agent 대화·로그·Credential은
SecurityReport에 수용하지 않는다. outbox에 넣기 전에도 공통 계약을 재검증한다.

- Sequence는 Source/Run별 1부터 시작하고 Ack 후에만 증가한다. Gap/역전의 다른 내용·Envelope ID
  재사용·Source 교체를 Nack한다. 거부된 Sequence는 소모하지 않는다.
- 같은 Envelope ID·Sequence·전체 digest 재전송은 DELIVERY_DUPLICATE Ack다. 처음 수신한
  report ID/시각을 유지하고 보고서를 다시 저장하지 않는다. 이미 보관한 동일 ID의 다른 내용/시각은 거부한다.
- 새 Sequence로 동일 보고서를 보내면 REPORT_DUPLICATE Ack이며 최신성은 갱신하지 않는다.
  정해진 Mock 내용을 중앙에서 새 관측인 것처럼 바꾸거나 새 보고 ID를 만들지 않는다.
- 신규 전송의 오래된/미래 Envelope와 오래된/미래 보고서는 거부한다. 이미 수신한 Envelope의
  idempotent Ack는 과거 수신 확인일 뿐 새로운 신선도/실행 증거가 아니다.
- Ack는 Source/Envelope/Sequence/payload hash/report ID/최초 수신 시각을 결합한다.
  Scheduler는 로컬 Collector 원장과도 대조하므로 저장 없이 만든 위조 Ack로 성공 처리하지 않는다.
- Transport는 시도 1회만 담당한다. Scheduler 재시도 기본 1회/최대 3회, 간격 기본 5초/범위 1~60초다.
  재전송은 같은 Envelope를 사용한다. 검증 거부는 즉시 해당 시도를 실패시키며 자동 권한 확대는 없다.
- Ack 유실·Timeout/전송 예외로 최종 전달 여부가 불명확하면 DELIVERY_UNKNOWN, pending ID 보존,
  다음 자동 요청 없음이다. 수동 원장 조정/재개 API는 후속이다. Source 조회 실패만 확정된 경우에는
  제한된 재시도 후 FAILED로 두고 다음 정규 주기에 새 조회를 할 수 있다. 저장 한도는 자동 정리하지 않는다.

In-memory Transport의 DROP_BEFORE/DROP_ACK는 최대 16개 명시 Fixture fault다. TIMEOUT은
가상 전달 실패이며 실제 socket/프로세스 timeout 측정이 아니다. Port를 IPC/HTTP 등으로 교체하는 실제
인증·ACL·서명·역압·hard timeout·재시작 replay 처리는 후속 인수다. 신뢰된 동기 Mock이 무한히
block하면 이를 강제 종료하는 Sandbox/worker 격리를 제공하지 않는다.

## 저장과 Audit

기존 Receiver를 감싼 MemorySecurityReportStore는 보고서 기본 128/최대 4096,
Audit 기본 2048/최대 16384개, 전달 원장 기본 1024/최대 8192개로 제한한다.
원본 내용 대신 schema가 제한한 공개 보고 metadata와 ID/hash/Source/UTC/고정된 사유 코드만 저장한다.
보고서 수신·중복·거절, 요청/실패, Host/SOC 상태 관측·주기 변경·누락, 보고된 위험도/Health 전후 값을 기록한다.
Collector 수신과 Scheduler 전달 실패는 `stage`로 구분한다. 관찰하지 않은 변화 필드는 UNKNOWN이다.

보고서+Audit의 메모리 publication 중 예외가 나면 새 보고/최신 참조/부분 Audit를 되돌리고 Ack하지 않는다.
용량을 사전 검사하고 한도 도달 시 CAPACITY Nack/일정 중지로 표시한다. 다른 Audit 저장 불가는
AUDIT_UNAVAILABLE로 구분하여 용량 부족으로 추측하지 않는다. Audit 한도가 꽉 차면 추가
거부 기록조차 저장할 수 없으므로 Nack/일정 오류로 알린다. 이전 데이터를 조용히 삭제하지 않는다.
이는 단일 프로세스 메모리 예외 복구이며 프로세스 crash·영속 원자성·exactly-once 전달을 보장하지 않는다.
Audit의 `audit_integrity=NOT_VERIFIED`는 고정이다. 단순 Sequence/내용 hash는 Audit 체인 검증이 아니다.

## Host와 보안 경계

Host RUNNING일 때만 조회/수신한다. 수신 중 취소/종료도 기존 SOC Adapter가 다시 확인한다.
QUEUED/RESERVED/STARTING은 Source를 조회하지 않고 활성 관찰 전 누락을 만들지 않는다.
Host 종료/취소/실패 후 수신은 차단한다. Host UNKNOWN은 실행 성공/종료로 바꾸지 않는다.
SOC STOPPING/EXITED/FAILED는 별도 관측이며 Host 종료가 미확인이면 execution_state UNKNOWN이다.
최신 실패/종료 Health는 전달하되 이전 위험도를 현재 판정으로 재사용하지 않는다.

수신·재전송·실패·STALE·위험도 집계는 Host start/stop/finish/cancel이나 자원 예약을 변경하지 않는다.
다른 Source의 보고 실패도 SOC 탐지나 다른 Harness 수집을 중단시키지 않는다. 위험/Health 집계는
Source/Run별 enum 개수이며 새 위험 판정/대응 명령을 생성하지 않는다. Restricted Response UNKNOWN,
WRITE_DENIED·기존 승인·정책/Artifact 보호와 Phase 6A 상태는 유지한다.

## 검증과 다음 단계

가상 Clock·Mock 테스트에서 주기/변경/누락·중복·Sequence·변조·Ack 유실/재전송 한도·위조 Ack,
정책/Evidence·Host/SOC 상태·자원 보존·다중 Source 격리·메모리 publication 복구/용량·Audit를 검증한다.
신규 테스트에서는 socket/subprocess 호출을 금지한다. 실제 SOC·모델·Tool·외부 API·Docker·설치는 실행하지 않는다.
최종 pytest/Ruff/diff 결과와 변경 목록은 로컬 `artifacts/phase7f-central-reporting-20261016/`에 별도 보존한다.
전체 오프라인 회귀는 **994 passed / 34 skipped**, 신규 중앙 보고 테스트는 **63 passed**다. Ruff lint·format과 diff 검사를 통과했다. skip은 실제 실행 성공으로 간주하지 않는다.

다음은 분석→Hardware/Porting→FIFO→Mock 평가→주기 보고 수신의 전체 Mock 인수 연결이다.
영속 보관/명시적 archival·불명 전달의 수동 조정, 실제 인증 transport·SOC provider·서버 worker와
Phase 6A Native/Container 기능 동등성은 별도의 구현·승인·실행 증거가 필요하다.

## Phase 7G 후속 통합

기존 수신 API·승인·메모리 저장 경계를 유지하고 [Phase 7G](PHASE7G_MOCK_E2E.md)에서 분석→Hardware/Porting→FIFO→Mock SOC→주기 보고→명시 종료를 연결했다. 실제 인증 통신·SOC/서버 실행 인수와 Phase 6A 상태는 변경하지 않는다.

Phase 7I 후속: 선택적 [SQLite Mock 복원](PHASE7I_PERSISTENT_RECOVERY.md)을 추가했다. 기존 메모리 API는 유지한다. 활성 실행은 UNKNOWN/예약 유지, Pending은 DELIVERY_UNKNOWN/수동 원장 조정이며 자동 재실행이나 실제 SOC/프로세스 생존 확인은 제공하지 않는다. 위 수치는 각 단계 당시의 검증 기록이다.
