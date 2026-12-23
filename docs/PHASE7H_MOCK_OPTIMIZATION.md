# Phase 7H — 적응·최적화 루프의 전체 Mock 통합

2026-10-16. Phase 7G의 정적 분석/Porting/FIFO/보고 흐름에 기존 IncubationEngine의
명시적 Fixture 전용 진입점 `adapt_mock()`를 연결했다. 실제 Agent/SOC 실행, 모델 추론,
Docker, 외부 통신, 설치·다운로드·운영 배포를 수행하지 않는다.
Phase 6A의 **설치 BLOCKED / 전체 INCONCLUSIVE**를 유지한다.

## 기존 엔진 재사용

| 단계 | 구현 | 근거와 결과 |
| --- | --- | --- |
| 요구/Evidence·Hardware 계획 | 기존 MockHarnessWorkflow.plan/bind | AgentProfile·RequirementAnalysis·HardwareHarnessPlan·ConnectionSpecificationPlan |
| 기준 결과 | IncubationEngine의 고정 Fixture 변환 | 기존 BenchmarkResult/Metric/FunctionalValidation, 출처 SIMULATED 또는 값 null/UNVERIFIED |
| 병목·가설 | BottleneckAnalyzer.analyze_simulated, HypothesisGenerator.generate_simulated | 기존 분석/변경 연산 공유, 인과관계·실제 최적화는 미검증 |
| 후보 계획 | CandidatePlanner.plan_mock | 기존 ConfigurationPatch·AdaptationCandidate 및 공통 Target 자원/이전 값 검증 |
| 비교·자원/품질 검토 | ExperimentEvaluator.compare_simulated, BenchmarkComparisonEngine.compare_simulated | 기존 통계·최소 반복·변동·효과 임계값·기능 품질 정책 공유 |
| 반복·선택 | 기존 IncubationEngine.adapt_mock | 현재 선택 버전을 바탕으로 재진단, 중복 제거·예산·목표/개선 없음 종료 |
| 기록 | 기존 JsonExperimentStore.save | 새 MockOptimizationResult를 동일한 private/atomic/no-overwrite 저장 경로로 보관 |
| 후속 Mock E2E | MockHarnessWorkflow.submit_optimized | 선택 결과 재계산 검증 → 별도 요청 검토 → 기존 Porting 검증/FIFO/SOC/중앙 수신/종료 |

별도의 최적화 엔진·Scheduler·보안 판정 엔진을 만들지 않는다. 실제 실행용 run/adapt,
CandidateExecutor·승인 계약·기본 비교 API는 유지한다. 기본 분석·가설 생성·비교는 계속
MEASURED를 요구한다. SIMULATED를 MEASURED로 바꿔 입력하는 우회는 사용하지 않는다.

## 계약과 실제 채택의 분리

`contracts/mock_optimization.py`가 기존 모델을 조합한다.

- `MockBenchmarkSample`: 모의 wall seconds·CPU seconds/percent·peak RAM bytes·오류율·기능/품질·warmup. 빠진 수치는 null이며 0을 생성하지 않는다. 명령·stdout·Provider Context·Credential 필드는 없다.
- `MockTrialFixture`: 정확한 resource patch와 고정 sample, 모의 안전성 PASS/DENY/UNKNOWN. 실행 callback·Agent·외부 Adapter를 받지 않는다.
- `MockOptimizationRequest`: 원래 7G 계획, 명시 baseline 예산/Fixture, 입력·평가·환경 hash, 기존 ComparisonPolicy/AdaptationBudget 및 반복 상한을 결합한다. 전체 JSON digest가 입력을 고정한다.
- `MockCandidatePlan`: Candidate ID, Hypothesis/변경 사유·예상 효과, 정확한 patch/diff, parent/specification/requirement/Target/Hardware hash, 위험을 연결한다.
- `MockCandidateOutcome`: 모의 결과·안전성·비교·선택 사유와 MOCK_ACCEPTED/MOCK_REJECTED/INCONCLUSIVE/INVALID를 기록한다.
- `MockOptimizationResult`: 보존한 baseline·시도·선택한 명세/후속 계획·예산 사용량·종료 사유를 기록한다. 실제 자동 배포 false, 실제 실행 승인 false, verification UNKNOWN이다.

기존 AdaptationCandidate는 Mock 결과에서도 **UNVALIDATED**다. 실제 ACCEPTED를 만드는
실측/품질 validator는 변경하지 않는다. SimulatedComparison은 기존 ExperimentComparison의
실제 결정도 INCONCLUSIVE로 유지하고 바깥의 MOCK_ACCEPTED를 별도로 기록한다.
모의 개선 비율·품질·성공률의 Fact.evidence는 SIMULATED다. 이 객체로 실제 실행 승인이나
검증된 운영 패키지를 만들지 않는다. Mock 안전성 PASS도 실제 보안 승인으로 승계하지 않는다.

HostProfile은 모의 식별자와 **미확인 물리 facts**를 사용한다. 가짜 호스트 측정값을 MEASURED로
채우지 않는다. Target은 기존 정적 선언/근거 snapshot을 사용한다. Hardware 전체 UNKNOWN,
실제 설치·ABI·권한·데이터 가용성의 UNKNOWN은 그대로 남는다.

## 후보와 선택 정책

Agent 유형별 처방은 없다. 기존 CPU_PRESSURE 가설은 명시 Fixture CPU metric에서만 나온다.
높은 CPU가 유일한 병목이라는 판단은 하지 않으며 기존 uncertainty/추가 측정 요구를 보존한다.
기존 HypothesisGenerator의 제한 연산을 공유하며, Mock 계획의 허용 범위는 CPU/RAM 자원
patch로 제한한다. Agent argv/환경·코드, 네트워크·Capability·데이터/Tool 권한은 바꾸지 않는다.
실제 OOM/Timeout을 CPU 또는 메모리 수치에서 추측하지 않는다. 현 Mock metric 입력 경로의
자동 후보는 CPU pressure에 의한 자원 연산을 검증하며 실제 OOM 기반 RAM 조정 등은 기존
실측 경로와 별도 검증 범위다.

CPU/RAM 선언 최소량과 Target 물리/모의 ceiling을 확인하고, stale patch·초과량·미확인을
차단한다. 생성 불가능한 제안은 planning_rejections에 남기고 Benchmark를 실행한 것으로
계수하지 않는다. CPU의 정수/소수 표기는 같은 수치로 매칭하되 RAM bytes는 정수 그대로
검증한다. 검토 요청 전체 digest는 원래 입력 표현까지 포함한다.

비교는 원래 Agent/Source, 입력·평가·환경, Target/Host, 측정 방법의 지문 일치를 요구한다.
기본 조건은 3회 이상, median 5% 이상 개선, CV 상한 0.1 및 관찰 변동보다 큰 효과다.
Warmup은 통계/품질 비교에서 제외하고 Run/모의 시간 예산에는 포함한다.

후보의 모의 안전성이 PASS여야 고정 Benchmark를 소비한다. DENY는 거절, UNKNOWN은 보류하며
이 경우 후보 실행 결과를 만들지 않는다. 누락 Fixture·미확인 실행 비용도 빈 성공으로 대체하지 않는다.
기능·품질 실패는 거절하고 기존 FunctionalValidation에 맞춰 품질 실패를 FAIL로 정규화한다.
필수 CPU/RAM/오류 측정이 빠지면 INCONCLUSIVE다. CPU 시간/최대 RAM의 증가 허용치는 기본 0이며
명시 Mock 정책으로만 조정한다. 할당 한도 초과·오류율 악화는 거절한다. 지연 감소만으로 채택하지 않는다.

항상 원래 baseline과 비교하고, 기존 최선보다 나빠진 후보는 baseline보다 빨라도 거절한다.
선택 실패·안전성 불명·유효 후보 부재·예산 소진에서는 마지막 선택 버전 또는 baseline을 유지한다.
Agent 소스 수정·실제 배포·승인을 자동 요청/실행하지 않는다.

## 반복·시간·기록

한 회차에 후보 하나를 순차 검토한다. 기본/상한은 후보 5/20개, 반복 5/20회, 전체 Run 20/100회,
모의 시간 3600/86400초다. 개선 없음 3회, 목표 지연 도달, 제안 소진도 종료 조건이다.
sample은 배치당 최대 16개, trial Fixture 최대 64개다. 같은 유효 자원 구성은 후보/버전 UUID와
무관하게 한 번만 다룬다. 무제한 큐·동시 실행·새 자율 실행 worker는 없다.

`elapsed_simulated_seconds`는 고정 sample의 wall_seconds 합산이며 실제 실행시간/호스트 비용이
아니다. UNKNOWN 비용을 무료로 취급하지 않는다. baseline 비용 미확인이면 elapsed도 null이다.
후속 FIFO/보고는 기존 가상 Clock을 명시적으로 진행하고 실제 sleep을 하지 않는다.

저장에는 기존 Experiment Store의 디렉터리 검증·원자적 publication·기존 파일 보호를 재사용한다.
동일 요청의 동일 session ID를 다시 저장하면 FileExistsError이며 기존 결과는 유지된다.
저장 실패는 성공 결과를 반환하지 않고 후속 FIFO에도 자동 등록하지 않는다.

UUID는 요청·구성·반복 식별자로부터 결정한다. schema metadata의 생성 UTC는 달라질 수 있으므로
byte 단위 JSON 동일성이 아닌 기존 의미 hash로 결과를 재현 검증한다. 등록 시에는 원래 소스를
정적으로 재검증하고 전체 Mock 계산을 다시 수행해 변조된 수치·선택·사유·예산을 거절한다.
이는 인증 서명이나 외부 효과 exactly-once 보장이 아니다. private JSON의 Source 경로를
공개 로그에 출력하거나 ValidationError 원본 payload를 공개해서는 안 된다.

## Porting/FIFO/보안 보고 연결

선택 시 실제 source/requirement/Target/정적 Hardware 계획을 유지하고 새 Mock Harness·Workflow·
Run·Request ID를 만든다. 기존 HarnessSpecification은 `argv=("INERT_MOCK_ONLY",)`인 **추적용**
명세다. Dockerfile/이미지/실행 패키지는 생성하지 않는다. 새 context는
`harness_specification_kind=INERT_MOCK_HARNESS_SPECIFICATION`과 그 hash를 갖고,
`hardware_plan_sha256`으로 원래 Generator 계획을 별도 추적한다.

PortingManager에서 연결 계획을 같은 선언으로 다시 계산·검증한다. CPU/RAM만 바뀌므로 연결
내용의 hash 자체는 같을 수 있다. 새 context/실행 요청의 hash가 선택 명세·자원·연결 계획을
묶는다. 연결 UNKNOWN이나 실제 승인 필요 조건은 해제하지 않는다.

기존 7G JSON에는 새 optional 필드를 출력하지 않아 구형 입력과 API를 유지한다. 새 선택
형식까지 구형 extra-forbid reader가 읽을 수 있다는 의미는 아니다. 기존 Run을 수정하지 않는다.

사용 순서는 다음과 같다.

1. 기존 `MockHarnessWorkflow.plan/bind`로 계획·명시 연결·고정 연결 Fixture를 준비한다.
2. `MockOptimizationRequest`를 구성하고 `IncubationEngine.adapt_mock(request, store=...)`를 호출한다.
3. result의 후보/사유/계획을 검토한다. 이 시점에는 FIFO 등록이나 예약이 없다.
4. result.final_plan과 result.final_specification.resource_limits로 새 MockWorkflowRequest를 작성한다.
5. 해당 **전체 요청 JSON digest**에 결합된 별도 MockWorkflowReview를 제공한다.
6. `workflow.submit_optimized(result, queue_request, review)`로 선택 결과/새 계획/예산을 다시 검증한다.
7. 기존 `dispatch_next` → 가상 Clock/Mock SOCObservation → `tick` → 명시 `complete/cancel` → `tick`을 진행한다.

후보 선택은 새 실행 검토를 대신하지 않는다. 이전 요청의 검토, 선택되지 않은 계획, 다른
자원 한도·Source·Target·Evidence·변조된 결과는 등록 전에 거절한다. 실제 Host 가용량과
Target 선언도 별개다. Target 내 후보가 Mock Host pool을 초과하면 기존 FIFO 등록을 차단한다.
종료 미확인은 기존 UNKNOWN/예약 유지 규칙을 따르고 SecurityReport는 자원을 반환하지 않는다.
Restricted Response UNKNOWN·WRITE_DENIED·모델 미수신 UNKNOWN과 실제 SOC 승인 경계를 유지한다.

## 검증 범위와 예제

`tests/integration/test_mock_optimization.py`에서 정상 루프, baseline 보존, 악화/안전성 UNKNOWN,
CPU/RAM/오류/품질, 반복·Run·모의 시간·목표·중복, warmup/변동, 실제 MEASURED 게이트 유지,
결과 변조·소스 변경·새 요청 검토·JSON 재현/덮어쓰기·저장 실패·전체 보고 연결을 검증한다.
socket/process 생성은 테스트에서 차단한다. 기존 7G·적응/경험 비교 테스트도 유지한다.

예제는 3회씩 고정 Fixture다. baseline 지연 10초, CPU 2코어 할당에서 4코어 후보의 모의 지연
8초를 MOCK_ACCEPTED로 선택하고, 다음 8코어 후보의 12초를 거절한다. CPU/RAM 소비·오류·품질
Fixture는 유지된다. 총 9개 모의 Run/90 모의 초이며 **실제 20% 개선의 증거가 아니다**.
선택된 4코어 명세로 Porting/FIFO/Mock 보안 보고/중앙 수신을 연결하고 종료 확인 후 예약을 반환한다.

실행 명령·검증 결과·JSON 예제와 작업 전후 해시는 로컬
`artifacts/phase7h-mock-adaptation-20261016/`에 보존한다. 이전 기록을 덮어쓰지 않는다.
신규 통합 테스트는 **46 passed**, 전체 오프라인 회귀는 **1088 passed / 34 skipped**다.
Ruff lint·format 및 tracked/이번 작업 파일의 whitespace 검사를 통과했다. skipped는 실제
Docker/SOC 실행 성공의 증거가 아니다.
Git commit/push는 수행하지 않는다.

실제 Agent 성능·품질/보안 동등성, SOC 39개 Wheel 독립 설치, Native/Container 검증, 실제 CPU/RAM
quota·간섭·장시간 안정성, 인증 SOC provider/transport 및 운영 후보 인수는 후속 서버 검증이다.
추가 Harness/데이터/Agent 설정 연산은 해당 근거·Adapter·승인 계약을 갖춘 뒤 범위를 확장한다.

Phase 7I 후속: 선택적 [SQLite Mock 복원](PHASE7I_PERSISTENT_RECOVERY.md)을 추가했다. 기존 메모리 API는 유지한다. 활성 실행은 UNKNOWN/예약 유지, Pending은 DELIVERY_UNKNOWN/수동 원장 조정이며 자동 재실행이나 실제 SOC/프로세스 생존 확인은 제공하지 않는다. 위 수치는 각 단계 당시의 검증 기록이다.
