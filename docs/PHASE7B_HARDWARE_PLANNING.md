# Phase 7B — Evidence 기반 Hardware-aware Harness 계획

## 구현 범위와 사용법

Phase 7A의 source-bound RequirementAnalysis와 기존 CompatibilityEngine,
HarnessSpecificationGenerator, CandidatePlanner, PortingManager를 확장한다. 새 분석기나
최적화 엔진을 만들지 않는다. 아래 API는 순수 정적 검토이며 Agent import/실행, 파일 쓰기,
모델 로딩, Docker, 네트워크, 설치 또는 서비스 연결을 수행하지 않는다.

```python
from adaptive_agent_harness.analyzer import AgentAnalyzer, CompatibilityEngine
from adaptive_agent_harness.harness import HarnessSpecificationGenerator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.porting.manager import PortingManager

agent = AgentAnalyzer().analyze(existing_agent_path, include_requirement_analysis=True)
# target은 호출자가 제공한 TargetProfile: 실제 Host 관측과 사용자 선언을 구분한다.
compatibility = CompatibilityEngine().assess_evidence(agent, target)
harness = HarnessSpecificationGenerator().plan_hardware(agent, target, compatibility=compatibility)
adaptation = CandidatePlanner().plan_static_adaptation(agent, target, harness)
connections = PortingManager().plan_connections(agent, target, harness)
# 결과는 model_dump_json()으로 저장/복원 가능. 저장·실행은 별도 어댑터/승인 책임이다.
```

기존 `assess()`, `generate()`, 실행용 `CandidatePlanner.plan()`의 입력·출력은 유지한다.
AgentProfile/TargetProfile/CompatibilityReport의 기존 JSON 키도 바꾸지 않는다.
새 계획은 ContainerHarnessSpecification이나 ExecutableCandidatePlan이 아니며 실행 승인으로
전환되지 않는다. 실제 HypothesisGenerator는 계속 실측 Baseline을 요구한다.

## Compatibility와 근거 연결

`contracts/hardware_planning.py`의 EvidenceCompatibilityReport는 기존 CompatibilityReport와
개별 CompatibilityCheck를 감싼다. 기존 OS/Architecture/CPU/RAM/GPU/CUDA/Python/배포
판정을 재사용하고 관찰 유형별 미확인 조건을 추가한다.

| 판정 | 의미 |
| --- | --- |
| FIT | 해당 명시 요구와 Target 사실이 정적으로 일치. 실제 실행·성능·승인 성공이 아님 |
| ADAPT_REQUIRED | 일치하는 Python 환경 준비 또는 자원 제한 재검토 등 Harness 측 조정 필요 |
| UNSUPPORTED | 물리 자원 부족, 플랫폼 불일치, 명시 GPU 요구 미지원 등 확인된 불일치 |
| UNKNOWN | 필요성·capability·연결·설치/ABI·실행 의미를 확인하지 못함 |

집계 순서는 기존과 같은 **UNSUPPORTED → UNKNOWN → ADAPT_REQUIRED → FIT**다.
자원 부문이 FIT이어도 연결/런타임 필수 여부는 UNKNOWN일 수 있다. 현재 정적 관찰에는
실행 필요성 미확인 조건이 있으므로 확장 보고서 전체는 UNKNOWN 또는 UNSUPPORTED로
남는다. FIT 부문만 골라 전체 실행 준비 완료로 해석하지 않는다. 기존 assess()의 명시적
요구 비교 FIT은 그대로 유지한다.

각 check는 Phase 7A requirement_id와 Evidence 행의 의미 SHA-256인 evidence_id,
명시 운영 요구 field, TargetProfile 경로·snapshot·hash, 사유, unknowns, validation_conditions를
포함한다. 운영 요구는 Phase 7A 구문 근거와 분리된 operational_evidence로 연결한다.
그 requirement_id는 profile 지문·운영 field로 만든 결정적 UUID이고 evidence_id는 해당
Fact hash다. OS/Architecture처럼 7A 구문 행이 없는 요구도 운영 선언 근거로 추적한다.
없는 구문 근거를 만들어 붙이지 않는다. Target에 네트워크/서비스 권한 모델이 없으면
그 지원 여부를 임의로 만들지 않고 연결 조건을 UNKNOWN으로 둔다.

Agent 전체 의미 지문, 분석 보고서 지문, Target 전체 의미 지문을 보존한다. 개별 check와
Target/운영 Fact도 무결성 hash를 갖는다. Generator의 validate_hardware_plan 및 후속
Planner/Porting 소비자는 저장 계획을 현재 입력으로 재계산해 비교한다. 공개 hash를 다시
계산한 위조도 의미가 다르면 거절한다. hash는 인증 서명이나 승인이 아니다.

정적 계획은 저장된 snapshot만 검증한다. 현재 디스크·Target 환경을 재관측한 증거는 아니다.
config는 legacy Source 지문이 같아도 별도 분석 지문 변화로 이전 계획을 무효화한다.
향후 실행/패키징 어댑터가 실제 입력을 다시 hash/검증해야 한다.

## Hardware 후보와 적응 검토

HardwareHarnessPlan은 9개 허용 필드에 대한 HarnessPlanningOption을 제공한다.
각 옵션은 변경 대상, constraint, 근거 check ID, 판정/이유, 미측정 예상 영향, 위험,
검증 조건, approval_required=true를 기록한다. 임의 Shell/Python/보안 Patch는 받지 않는다.

| 후보 | 생성 근거와 제한 |
| --- | --- |
| CPU/RAM | 명시된 최소 요구를 확인된 물리 용량 및 simulated limit 안에서 제시. 필요량·물리 용량 미확인 시 null, 불가능하면 해당 자원 후보 없음 |
| GPU/CUDA | 명시 OperationalRequirements만 사용. torch import/query·config key는 필수 여부로 승격하지 않음. 장치 접근은 부여하지 않음 |
| Python | 명시 specifier를 만족하고 available=true인 Target Runtime 버전만 나열. 여러 버전은 임의 성능 순위를 정하지 않으며, 맞는 버전이 없으면 provisioning 검토 |
| 의존성 | 7A 의존성 근거와 연결. 실제 배포본 metadata·Wheel hash·ABI가 없으면 UNKNOWN. 기존 PortingManager.resolve_hardware_environment와 Dependency Resolver를 사용하도록 검증 조건 명시; 버전 교체/다운로드 없음 |
| 실행 방식 | 명시 execution_mode 유지. 실제 Host/Sandbox/승인은 별도 검증. VM 실행은 기존 Harness 범위 밖 |
| 연결·보안 | Porting binding 조건, 네트워크 none·비특권·mount/device/권한 자동 확대 금지 |

resource_limits=null은 무제한 실행을 뜻하지 않고 후보가 없다는 뜻이다. 선언된 최소 자원도
실측 최적값이나 충분한 실행 RAM을 보장하지 않는다. 물리적으로 UNSUPPORTED인 전체
대상에는 자원 실행 후보를 제시하지 않는다. simulated limit이 물리 자원을 생성하지 않는다.
요구/부족 정보가 없는 항목을 0·1 core·임의 RAM·최신 Python으로 채우지 않는다.

CandidatePlanner의 StaticAdaptationPlan은 같은 후보와 근거를 검토 단계로 연결한다.
Harness/Porting 우선, UNKNOWN은 NEEDS_INVESTIGATION, 불일치는 UNSUPPORTED로 남긴다.
변경 적용, 실험 실행, 승인 발급, 최적화 채택, Agent 소스 수정 제안은 하지 않는다.
실측 성능 개선값은 null이고 measured_optimization=false다.

## Porting 연결 경계

PortingConnectionPlan은 DATA_INPUT/OUTPUT/PIPELINE, EXTERNAL_API/SERVICE, TOOL,
MODEL_ARTIFACT, LOG_OUTPUT, FILESYSTEM, NETWORK, ENVIRONMENT의 개별 근거를 참조한다.
관찰이 있으면 NEEDS_BINDING, 확인되지 않으면 UNKNOWN이며 required는 계속 UNKNOWN이다.
데이터 schema/hash/읽기 전용 경로·공급 주기/순서, endpoint/secret 참조, Tool 정책·승인,
모델/Backend ABI, 파일 경로/권한, 로그 privacy/retention 등 필요한 검증을 제시한다.
원문 URL·명령 인자·설정 값·환경변수 값은 새 계획에 복제하지 않는다.
실제 Adapter 연결·네트워크·파일 접근은 하지 않으며 connections_implemented=false다.

## 검증과 보존

`tests/unit/test_hardware_planning.py`는 실제 실행하지 않는 Python Fixture와 선언된
Target으로 CPU/GPU/UNKNOWN, 데이터/Tool/API/model 근거, 자원 부족·simulation,
Runtime 대안, hash 변조/환경·설정 변경, 권한 확대 거절, legacy JSON/API, 원본 불변을
검증한다. 기존 Analyzer/Harness/Optimizer/Porting·승인/실행 경계도 오프라인 회귀한다.
명령·최종 결과·이번 변경 목록은 `artifacts/phase7b-hardware-planning-20261016/`에 기록한다.

실제 SOC 설치, Agent import/실행, 추론, Docker, 외부 다운로드는 이 단계의 검증 대상이
아니다. Phase 6A는 **설치 BLOCKED / 전체 INCONCLUSIVE**를 유지한다. 기존 Wheel·모델·
승인/실패/실험 자료 및 미커밋 변경은 보존한다. 기존 exact 구현 hash 승인을 새 코드에
재사용하지 않는다. Git commit/push는 수행하지 않는다.

다음 로컬 개발은 사용자가 명시한 데이터/Tool/서비스 binding 계약과 승인·검증 결과를
연결하는 Mock 인수 흐름이다. 실제 연결·배포나 실측 최적화는 별도 승인과 실행 증거가 필요하다.

후속 Phase 7C에서 이 계획에 [상세 연결 계약과 Mock 검증](PHASE7C_CONNECTIONS.md)을 추가했다.
기존 7B API와 정적/실제 실행 경계는 유지한다. Mock 성공은 실제 연결 완료가 아니다.
