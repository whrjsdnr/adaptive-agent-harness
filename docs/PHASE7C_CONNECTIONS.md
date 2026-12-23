# Phase 7C — Porting 연결 계약과 Mock 통합

## 구현 범위

Phase 7A RequirementAnalysis → Phase 7B HardwareHarnessPlan/PortingConnectionPlan →
ConnectionSpecificationPlan → MockConnectionValidation 흐름을 기존 PortingManager에 연결한다.
새 범용 Connector 엔진이나 보안 판정 엔진을 만들지 않는다. 기존 DataSchema 및
data.local.validate_record를 재사용하며 실제 파일 Pipeline/Adapter는 기존 구현을 유지한다.
이 단계는 외부 연결·Agent 실행·설치·모델 로딩 없이 인터페이스를 검증하는 로컬 기능이다.

## 계약과 매핑

`contracts/connections.py`의 ConnectionContract에는 다음을 저장한다.

| 필드 | 의미 |
| --- | --- |
| connection_id | 기존 연결 계획·requirement·명시 binding 지문에 결합된 결정적 UUID |
| requirement_id / evidence_id | Phase 7A 요구사항 UUID 및 Evidence 행의 의미 SHA-256 |
| connection_type | DATA_SOURCE / DATA_SINK / API / TOOL / SERVICE / MODEL_ARTIFACT / FILESYSTEM / NETWORK |
| source_reference | 명시한 resource://·mock://·artifact:// 불투명 식별자. 없으면 UNKNOWN |
| target_reference | target://TargetProfile-ID. 실제 endpoint·권한·연결 성공이 아님 |
| required_capabilities | 명시한 인터페이스 기능. 정적 코드 흔적으로 추정/부여하지 않음 |
| authentication_requirement | 필요 여부·NONE/REFERENCE 방식·선택적 env:// 또는 secret:// 참조. 값은 저장/조회/발급하지 않음 |
| data_schema_reference | 사용자가 제공한 기존 DataSchema의 의미 SHA-256. 없으면 UNKNOWN |
| verification_status | UNKNOWN 또는 PLANNED. 실제 VERIFIED/연결 완료 상태는 없음 |
| approval_requirement | EXPLICIT_REAL_CONNECTION_APPROVAL_REQUIRED 고정 |

참조는 제한된 scheme와 최대 128자의 단일 식별자만 받는다. 실제 URL·절대/상대 파일 경로·
경로 순회·계층형 secret 경로·임의 명령은 이 계약으로 전달하지 않는다. 후속 실제 Adapter는
별도 승인된 registry에서 식별자를 해석해야 하며 이 단계에는 resolver가 없다.
원본 Tool 인자, API endpoint, 환경변수 값, 모델 본문은 새 계약에 복제하지 않는다.
기존 Credential 패턴 검사를 적용하지만 정적 패턴으로 모든 비밀을 탐지할 수 있다고 보장하지
않는다. 사용자는 실제 비밀 대신 참조만 제공해야 하며 Mock 결과에는 응답 본문도 저장하지 않는다.

DATA_INPUT/DATA_PIPELINE은 DATA_SOURCE, DATA_OUTPUT/LOG_OUTPUT은 DATA_SINK로 연결한다.
EXTERNAL_API/SERVICE·TOOL·MODEL_ARTIFACT·FILESYSTEM·NETWORK는 대응 유형으로 매핑한다.
ENVIRONMENT 항목을 인증 필요성으로 자동 해석하지 않는다. 기존 7B 계획에 보존하고
unmapped_requirements/UNKNOWN으로 보고한다. Source의 필요성·동적 실행 여부도 확인하지 않는다.

ConnectionBinding은 requirement/evidence 참조, source 식별자, capability, 인증, DataSchema,
선택적 모델 Artifact hash에 대한 **명시 선언**이다. 승인 계약이 아니다. 기본값은 UNKNOWN이며
필요한 필드가 없거나 원래 요구 항목이 UNKNOWN이면 PLANNED로 승격하지 않는다.
capability는 연결 유형에 맞는 READ/WRITE/REQUEST/INVOKE/HEALTH/METADATA/CONNECT만
허용한다. WRITE/CONNECT 선언도 파일/네트워크 권한을 부여하지 않는다.
모델은 기대 hash와 Mock metadata를 비교할 뿐 실제 Artifact를 열거나 hash하지 않는다.

## Porting Manager API

- `plan_connection_contracts(agent, target, harness_plan, bindings=())`: 기존 plan_connections를 재사용해 상세 명세 생성.
- `validate_connection_plan(agent, target, harness_plan, connection_plan)`: 현재 입력으로 계획을 재계산해 지문 검증.
- `validate_mock_connections(..., fixtures=(), policy=None)`: 전체 지문 검증 이후에만 고정 Mock Adapter 사용.
- `compare_connection_environments(...)`: 두 Agent/Target/Harness/연결 문맥을 검증한 뒤 Target 근거 경로별 차이 보고.

기존 plan_connections, prepare_data, prepare_harness, 실제 후보 materialize와 기존 JSON은
유지한다. 새로운 계약은 별도 모델이며 구버전 extra-forbid reader와 호환된다고 주장하지 않는다.

```python
from adaptive_agent_harness.contracts import known
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.connections import (
    AuthenticationRequirement,
    ConnectionBinding,
    MockConnectionFixture,
    MockConnectionStep,
)
from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.contracts.hardware_planning import RequirementReference
from adaptive_agent_harness.porting.manager import PortingManager

manager = PortingManager()
draft = manager.plan_connection_contracts(agent, target, harness_plan)
row = next(
    c
    for c in draft.connections
    if c.connection_type == "DATA_SOURCE" and c.requirement_status != "UNKNOWN"
)
binding = ConnectionBinding(
    requirement=RequirementReference(
        requirement_id=row.requirement_id, evidence_id=row.evidence_id
    ),
    source_reference=known("mock://input", "explicit fixture declaration"),
    required_capabilities=known(("READ",), "explicit interface declaration"),
    authentication_requirement=AuthenticationRequirement(
        required=known(False, "fixture"), method=known("NONE", "fixture")
    ),
    data_schema=DataSchema(fields={"value": DataField(type="integer")}),
)
plan = manager.plan_connection_contracts(agent, target, harness_plan, bindings=(binding,))
connection = next(c for c in plan.connections if c.requirement_id == row.requirement_id)
fixture = MockConnectionFixture(
    connection_id=connection.connection_id,
    connection_sha256=content_hash(connection.model_dump(mode="json")),
    supported_capabilities=("READ",),
    steps=(MockConnectionStep(records=({"value": 7},)),),
)
result = manager.validate_mock_connections(agent, target, harness_plan, plan, fixtures=(fixture,))
# 해당 인터페이스 MOCK_PASS와 나머지 UNKNOWN을 구분한다. 실제 연결 승인이 아니다.
```

Agent/Profile·Source·분석/Evidence·Target·Harness·7B 계획과 새 명세를 연결한다.
binding의 잘못된 requirement/evidence, 중복 ID, schema/reference 변경, 다른 Target이나 오래된
계획은 Adapter 호출 전에 거절한다. Fixture도 정확한 connection hash와 연결한다.
계획 소비는 저장된 snapshot을 비교하며 현재 디스크/실제 호스트를 재관측하지 않는다.
변경된 파일은 재분석해야 하고 실제 실행 어댑터가 입력을 다시 검증해야 한다.

환경 비교는 Target의 OS/Architecture/ABI, Runtime, 자원·디스크·GPU, 배포 capability와
simulated limit 차이를 정적으로 보고한다. 실제 endpoint/연결 가용성은 UNKNOWN이다.
Target 전체 지문은 이름/ID 등 변화도 반영한다. 사실 경로 차이가 없어도 승인이나 연결을
다른 Target에 자동 승계하지 않으며 revalidation_required=true를 유지한다.

## Mock 검증과 예산

MockConnectionAdapter는 메모리의 고정 Fixture만 해석한다. 실행 가능한 사용자 Adapter·Shell·
callback을 받지 않는다. 실제 API/Tool/파일/서비스/네트워크/모델 호출은 없다.
Mock 데이터·응답은 DataSchema로 필수 필드·타입을 검증한다. API status, Tool exit code,
서비스/목적지/파일/네트워크 가용성, 모델 metadata hash를 유형에 맞게 확인한다.
인증이 필요한 경우 Fixture의 모의 인증 결과를 검사하며 실제 secret은 조회하지 않는다.

결과는 MOCK_PASS / FAIL / TIMEOUT / UNKNOWN / BLOCKED로 나누고 모든 증거는 SIMULATED다.
알 수 없는 인증·필수 명세·Fixture·가용성은 UNKNOWN, capability/인증 거절이나 예산 소진은
BLOCKED다. UNSUPPORTED Target은 Mock Adapter도 호출하지 않는다. 실패 사유는 고정 코드로
보존하고 raw 응답·인증 참조는 결과에 복제하지 않는다. 응답 digest는 업무 데이터의
created_at/schema_version 필드를 생략하지 않는다.

기본 재시도는 없고 max_attempts=1이다. 명시적으로 최대 3회까지 모의 전송 실패/Timeout
등만 재시도하며 schema·인증·정책 실패는 재시도하지 않는다. Fixture도 최대 3 step이다.
시간은 실제 대기·실측 지연이 아닌 simulated_seconds다. sleep·thread·프로세스는 만들지 않는다.
부동소수점 합산 오차로 예산 판정을 바꾸지 않도록 십진수로 계수한다.

기본/상한은 연결 수 128/256, 전체 시도 128/1024, 시도당 timeout 1/30초, 전체 모의 시간
30/120초다. Fixture는 각각 JSON 64KiB·step당 64 records로 제한한다. 이는 입력/반복 한도이며
OS RAM quota나 실제 외부 호출 Timeout 강제 검증이 아니다. 결과는 시도 순서·오류·모의 시간과
응답 digest를 기록한다. UNKNOWN이 하나라도 있으면 전체를 MOCK_PASS로 표시하지 않는다.
Mock 성공도 real_connections_verified=false, execution_authorized=false를 유지한다.

## 검증과 다음 단계

`tests/unit/test_porting_connections.py`에서 유형별 성공·실패, UNKNOWN, 지문/스키마 변조,
인증·capability·권한 경계, Timeout·재시도·전체 예산·입력 크기, 환경 차이, 원본 불변·기존
API/JSON 회귀를 검증한다. 실행 기록과 이번 변경 목록은
`artifacts/phase7c-porting-connections-20261016/`에 보존한다.

실제 SOC 설치/실행·추론, 외부 API/네트워크, Docker, Credential 발급, 다운로드는 수행하지
않는다. 기존 SOC/ML·Wheel/모델·승인/실패/실험·미커밋 변경은 보존하고 Git commit/push는
하지 않는다. Phase 6A는 **설치 BLOCKED / 전체 INCONCLUSIVE**를 유지한다.
다음 로컬 단계는 Host Manager의 최소 FIFO·자원 예약/취소와 전체 Mock 흐름 연결이다.
실제 Connector·보안 제공자 연동과 운영 검증은 별도 승인/경계/증거가 필요하다.

후속 [Phase 7D](PHASE7D_HOST_FIFO.md)에서 Host Manager의 최소 메모리 FIFO·예약/취소를 구현했다.
이전 Mock 연결 결과를 실제 실행 승인으로 전환하지 않는다. 전체 워크플로/서버 인수는 후속이다.
