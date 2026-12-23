# Phase 7D — 단일 호스트 최소 FIFO Scheduler

## 구현 범위와 경계

기존 `orchestration/environments.py`의 HostHarnessManager를 확장했다. 별도 Scheduler 엔진이나
실행 백엔드를 만들지 않는다. 기존 ResourceLimits와 HostProfile을 재사용하고
`contracts/scheduling.py`에 요청·상태·가용 pool·예약 조회 계약을 추가했다.
기존 start/stop/finish/list와 새 큐가 하나의 잠금·예약 장부·시작/종료 구현을 공유한다.

호출자는 **이미 승인된 runtime handle**을 주입해야 한다. Scheduler는 승인을 발급하거나
Phase 7A~7C 정적/Mock 계획을 실행 권한으로 바꾸지 않는다. argv·Shell·Credential·Docker
설정을 요청에 받지 않는다. 실제 종료는 기존 Manager.stop()을 통하고 실제 종료/Exit Code
통지는 신뢰된 runtime observer가 finish()에 전달한다. 단위 테스트의 ack/Exit Code는
Mock이며 실제 프로세스·컨테이너 종료를 확인했다는 증거가 아니다.

이 구현은 호출자가 진행시키는 동기식 메모리 내 Scheduler다. submit/cancel/finish가 다음
작업을 자동 실행하지 않는다. reserve_next/start_reserved 또는 dispatch_next를 명시적으로
호출한다. 백그라운드 worker·분산 조정·선점·우선순위·GPU 슬롯·독점 Benchmark·운영 배포는 없다.

## 요청과 FIFO

HarnessQueueRequest는 request_id, harness_id, run_id, 명시 CPU/RAM limits를 갖는다.
Agent를 새로 생성하거나 Harness 코드를 바꾸지 않는다. 요청 ID·Run ID 중복은 종료 후에도
거절한다. 같은 Harness의 서로 다른 Run은 허용한다. 실제 handle 승인과 각 Run의 결합은
신뢰된 호출자/실행 어댑터의 책임이다.

FIFO는 단일 잠금에서 부여한 sequence 기준이다. 선두가 자원 부족이면 후순위의 작은 요청도
우회하지 않는다. RESERVED/STARTING 선행 요청이 있는 동안 다음 요청을 예약하지 않아
시작 순서도 보존한다. 기본 동시성은 1, 최대 32다. 실행 가능한 용량을 넘는 요청은
RESOURCE_UNSATISFIABLE로 등록 전에 거절하며 일시적 pool 부족/UNKNOWN은 QUEUED로 둔다.

대기 한도는 기본 64/최대 256이며 QUEUED·RESERVED·STARTING을 포함한다. 완료 이력도
기본 1,024/최대 10,000 요청까지만 보존하고 한도에 이르면 신규 등록을 거절한다. 기존 기록을
조용히 삭제해 중복 방지를 해제하지 않는다. 취소한 대기 요청은 FIFO에서 제거한다.
queue()는 대기 중 QUEUED 목록, requests()는 보존된 전체 상태, status(id)는 개별 상태다.

## 자원 모델

다음 정보는 서로 대체하지 않는다.

- capacity: 운영자가 이 Manager에 배정한 명시 CPU/RAM 상한. 기존 ResourceLimits다.
- host_profile: 선택적인 물리 총량/관측 snapshot. 가용 RAM 또는 실행 권한이 아니다.
- HostResourceAvailability: 명시적 근거가 있는 **관리 pool 전체의 할당 가능 한도**. 해당 pool의 기존 예약을 포함한다.
- reservations: 이 Manager가 예약한 한도. 실제 CPU/RAM 사용량이나 OS 강제 quota가 아니다.

가용 pool은 생 RAM-free 표본을 그대로 전달하는 필드가 아니다. 실제 제공자는 기존 예약을
포함한 관리 pool로 변환해야 이중 차감을 피할 수 있다. 이 단계는 실시간 자원 probe나
staleness/OS quota 강제를 구현하지 않는다. 선언·SIMULATED·실측은 Fact.evidence로 구분하며
Mock 값을 실제 자원 관측으로 보고하지 않는다. 외부 프로세스가 소모하는 자원은 자동 감지하지 않는다.

큐는 가용 CPU/RAM 둘 중 하나라도 UNKNOWN이면 예약하지 않는다. 0은 명시적 가용량 0이고
UNKNOWN의 null과 다르다. HostProfile을 제공했는데 물리 용량이 UNKNOWN이면 역시 보류한다.
알려진 물리 총량을 초과하는 capacity/pool 입력은 거절한다. pool이 capacity보다 크면 capacity로
제한한다. 예약 CPU는 십진수로 계수하고 RAM/동시성도 같은 잠금에서 확인해 초과 예약을 막는다.

예약 후 시작 직전에도 pool을 재검증한다. UNKNOWN/압박으로 바뀌면 RESERVED를 유지하고
시작하지 않는다. 호출자가 가용 정보를 갱신하거나 취소할 수 있다. 실행 중 pool이 축소되어도
기존 예약을 버리거나 강제 종료하지 않는다. 신규 예약만 막는다.

기존 **큐 미사용** start(capacity 기반 승인 handle) 호출 방식은 유지한다. 그러나 availability나
HostProfile을 제공하거나 큐를 한 번 사용하면 직접 start에도 가용량 gate를 적용한다.
대기/예약/시작 중 요청이 있을 때 직접 start로 FIFO를 우회할 수도 없다. UNKNOWN을
capacity로 대체해 새 큐를 실행하지 않는다.

## 상태와 반환

정상 전이는 QUEUED → RESERVED → STARTING → RUNNING → COMPLETED/FAILED다.
QUEUED/RESERVED는 CANCELLED로, STARTING은 확인된 실패/취소로, RUNNING은 확인된
취소로 종료할 수 있다. 이외 전이는 계약에서 거절한다. UTC transition 이력을 보존하며
대기 중 자원 보류는 가상의 실행 이벤트나 새 전이를 만들지 않는다.

COMPLETED는 신뢰된 observer의 정수 Exit Code 0을 요구한다. 시작 실패는 START_FAILED로
남기며 정리 stop이 True로 확인된 후에만 FAILED로 종료/반환한다. 시작 오류 뒤 외부 효과가
불확실하면 legacy runtime은 UNKNOWN, 큐는 STARTING + termination=UNCONFIRMED로 남고
예약을 유지한다. 임의 성공·자동 재실행·자동 자원 반환은 하지 않는다.

예약/종료 갱신은 잠금 안에서 처리하고 handle.start/stop 호출은 잠금 밖에서 수행한다.
따라서 STARTING/종료 요청 중에도 조회·취소 요청이 가능하다. 시작 호출보다 먼저 온 종료
통지는 보류하고 시작 호출이 돌아온 뒤 처리하여 조기 반환·종료 상태 덮어쓰기를 막는다.
시작/종료 중 interrupt도 실패/미확인 상태를 기록한 뒤 전파한다.

종료 callback과 취소가 경합하면 먼저 확정된 종결 상태를 보존한다. 예약은 Run ID로 제거하고
반복 종료는 기존 API 오류로 거절해 중복 반환을 막는다. 다른 Run의 예약은 건드리지 않는다.
HostReservationSnapshot은 예약 합계·상한을 검증하고 별도 복사본을 반환한다.

## 취소와 복구

- QUEUED: 큐에서 제거하고 CANCELLED. handle 호출 없음.
- RESERVED: 예약 반환 후 CANCELLED. handle 호출 없음.
- STARTING: cancel_requested만 기록. 이미 시작하기로 한 호출이 돌아온 뒤 기존 stop()으로 종료 요청.
- RUNNING: cancel_requested 기록 후 stop(). 동시·중복 취소/stop은 외부 종료 호출을 중복하지 않음.
- terminal: cancel()은 기존 상태를 그대로 반환. 완료를 취소로 바꾸지 않음.

stop이 정확한 True가 아니거나 예외가 나면 종료 미확인이다. 큐 RUNNING/STARTING과
UNCONFIRMED·오류·예약을 유지한다. 중복 cancel()로 자동 재시도하지 않는다. 이후 승인된
호출자가 기존 stop(run_id)을 명시적으로 호출하거나 runtime observer가 finish()로 실제 종료를
확인할 수 있다. 시작 실패였던 실행은 나중에 Exit Code 0이 와도 시작 성공으로 재분류하지 않는다.

handle 자체의 Timeout/종료 강제는 기존 runtime 책임이다. handle.start가 영원히 반환하지
않으면 취소는 대기하며 예약을 반환하지 않는다. 이 단계에는 강제 kill이나 별도 watchdog이 없다.

## Mock 사용 예

```python
from uuid import uuid4

from adaptive_agent_harness.contracts import ResourceLimits, known
from adaptive_agent_harness.contracts.base import EvidenceKind
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HostResourceAvailability,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessManager

pool = HostResourceAvailability(
    cpu_cores=known(2.0, "mock pool", EvidenceKind.SIMULATED),
    ram_bytes=known(1024, "mock pool", EvidenceKind.SIMULATED),
)
manager = HostHarnessManager(ResourceLimits(cpu_cores=2.0, ram_bytes=1024), availability=pool)
request = HarnessQueueRequest(
    harness_id=uuid4(), run_id=uuid4(), limits=ResourceLimits(cpu_cores=1.0, ram_bytes=512)
)
manager.submit(request, approved_mock_handle)  # handle 생성/승인은 호출자 책임
state = manager.dispatch_next()
# Mock 종료 통지. 실제 적용에서는 신뢰된 runtime observer만 전달한다.
manager.finish(request.run_id, exit_code=0)
assert manager.status(request.request_id).state == "COMPLETED"
```

## 검증·미완료·다음 단계

`tests/unit/test_host_fifo.py`는 A/B/C FIFO, 선두 대기, 중복 ID/한도, 자원/UNKNOWN,
취소·부분 시작 실패·명시 복구, 조기 종료 통지, 동시 dispatch·취소/종료 경합·다른 Run 예약
보존, JSON/FSM·기존 API를 Mock으로 검증한다. 전체 오프라인 회귀와 Ruff lint/format,
diff 검사를 수행하고 `artifacts/phase7d-host-fifo-20261016/`에 결과와 변경 목록을 기록한다.

큐/예약은 프로세스 메모리에 있으며 JSON은 조회용 snapshot이다. 재시작 후 live handle 복원,
영속 예약·다중 프로세스/Manager 조정·실제 OS 자원/종료·서버 부하는 미검증/미구현이다.
동일 호스트에 독립 Manager를 여러 개 두면 서로의 예약을 알 수 없으므로 전역 조정자처럼
사용하지 않는다. 재시작 시 자동 재실행·성공 판정·안전한 자원 회수를 주장하지 않는다.

SOC 설치/실행·ML 추론·외부 호출·Docker·패키지 설치/다운로드는 수행하지 않는다.
기존 미커밋 변경, SOC/ML 원본·Wheel/모델·승인/실패/실험 기록은 보존한다. Git commit/push는
하지 않으며 Phase 6A **설치 BLOCKED / 전체 INCONCLUSIVE**를 유지한다.
당시 다음 단계였던 SOC Mock Adapter·보안 보고 계약은 Phase 7E에서 구현했다. 다음 로컬 작업은
분석→Porting→큐→Mock 평가→보고 수신의 전체 흐름 연결이다. 실제 실행 권한과 서버 인수는 별도 승인/증거가 필요하다.

Phase 7E에서 읽기 전용 `observe_request()`와 SOC Mock 보고 수신 연결을 추가했다. 기존 상태/예약 권한은 그대로이며 보고 수신은 종료 확인이 아니다. [SOC 보고 명세](PHASE7E_SOC_REPORTS.md)를 따른다.

Phase 7I 후속: 선택적 [SQLite Mock 복원](PHASE7I_PERSISTENT_RECOVERY.md)을 추가했다. 기존 메모리 API는 유지한다. 활성 실행은 UNKNOWN/예약 유지, Pending은 DELIVERY_UNKNOWN/수동 원장 조정이며 자동 재실행이나 실제 SOC/프로세스 생존 확인은 제공하지 않는다. 위 수치는 각 단계 당시의 검증 기록이다.

## Phase 17 opt-in priority

The default remains FIFO. A newly configured HostHarnessManager may explicitly
set allow_priority=True, permitting bounded priority 0..9, higher first and FIFO
among ties. It never preempts a RESERVED/STARTING/RUNNING request. The existing
HostCheckpoint records the opt-in policy and validates the ordered queue on
restore. Legacy zero-priority requests and default-policy checkpoints retain
unchanged serialization. See [Phase 17](PHASE17_EDGE_ADAPTATION.md).
