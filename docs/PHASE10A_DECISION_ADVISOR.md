# Phase 10A — DecisionAdvisor

이번 단계는 Disabled/Mock 기반 구현 및 오프라인 검증이다. 실제 Laya 모델 로딩·다운로드·추론과 실제 OpenAI 호출은 하지 않는다. 설치된 frozen 제품 Wheel에는 이 변경이 포함되지 않으며 작업 트리 구현과 구분한다. Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.

## 구조와 역할

```text
사용자 → OpenAI Planner → 승인된 CoreTools → 기존 Core 분석
                                      ↓
                               DecisionAdvisorService
                                      ↓
                         AdvisorRecord + SQLite Audit
                                      ↓
                      ReasoningSupport + Privacy 검토
                                      ↓
                  새 CONNECT 승인 → OpenAI 추론·설계 제안
                                      ↓
                  기존 Compatibility / Evaluator → 사용자 승인
```

OpenAI는 자연어 해석·계획·설명 및 참고 신호를 이용한 설계 제안을 담당한다. Laya는 선택지 점수·상대 선호·이진 점수·불확실성 참고 신호만 제공하며 최종 의사결정을 하지 않는다. DecisionAdvisor 명칭은 API 호환성을 위해 유지한다. Compatibility, 자원 한도, 측정 증거, 최소 개선 기준 및 실행 승인은 기존 Core와 사용자 경계를 유지한다. Advisor 출력에는 실행 권한이나 선택된 후보가 존재할 수 없다. 후속 연결의 정확한 계약은 [Phase 10A-R1](PHASE10A_R1_REASONING_SUPPORT.md)을 따른다.

| 기존 모듈/API | 재사용 및 이번 연결 | 확인 범위 |
|---|---|---|
| `bootstrap.local_profile`, `AgentAnalyzer.analyze` | 기존 하드웨어/정적 Agent 분석 결과를 정규화 | 소스 실행 없음; 가용 CPU/RAM을 미측정하면 null |
| `CompatibilityEngine.assess`, `assess_evidence` | 후보마다 기존 적합성 검사, 기존 대화형 비교 결과 유지 | 부적합/UNKNOWN을 점수로 승격 금지 |
| `HarnessSpecificationGenerator`, `PortingManager`, `ContainerHarnessBuilder` | 기존 `generate_harness_plan`→Porting→패키지 미리보기/별도 PACKAGE 승인 유지 | Advisor가 템플릿·권한·파일 변경 불가 |
| `BenchmarkComparisonEngine`, `BottleneckAnalyzer` | 기존 측정 결과를 사용; 입력에는 제한된 수치/해시만 허용 | 새 성능 수치 생성 없음 |
| `CandidatePlanner`, `validate_resource_patch`, `ExperimentEvaluator.compare` | 기존 자원 변경 검사 및 비교 판정을 그대로 호출 | 점수는 비교 기준이나 채택 결과에 입력하지 않음 |
| OpenAI Responses, `InteractiveOrchestrator`, `CoreTools` | 기존 `compare_compatibility` Tool에 선택적 advice 결과 추가 | Tool 14개 유지, Shell Tool 없음 |
| Durable Intent / SESSION_OPEN·TOOL·CONNECT·PACKAGE | 기존 승인 분리 및 Intent 상태 전이 유지 | advice로 승인 생성·승격 불가 |
| `Session`, `SQLiteHarnessStateStore` | typed advisor 기록과 ADVISOR event를 기존 snapshot/Audit 트랜잭션에 저장 | raw 모델 응답·Agent 코드·Credential 비저장 |
| Host/FIFO, Runtime/Recovery | 기존 예약·종료 확인·복구 계약 유지 | Advisor에서 Runtime 호출 없음 |

기존 Compatibility 점수화, CandidatePlanner의 정적 적응 후보, Evaluator의 실측 채택, 병목 가설 및 실패 분류와 중복되는 엔진을 만들지 않았다. `optimizer.advisor.compare_with_advice`는 기존 Evaluator 반환값과 별도 참고 기록을 반환한다. 일반 Incubation 실행 경로에는 점수를 넣지 않는다.

## 계약 및 모드

`contracts/decision_advisor.py`의 입력은 Source/Target SHA, 숫자형 Hardware 요약, 자원 제한, 최대 16개 UUID 후보, 기존 Compatibility/Resource Policy 결과 및 해시, 제한된 Benchmark/실패 증거, 최적화 목표다. Agent 유형은 명시 정보가 없으면 UNKNOWN이다. argv·경로·환경변수·원문 로그·자유 형식 모델 설명을 받지 않는다.

기존 출력 API는 입력 해시, 모델 ID/revision/weights SHA, 0..1 점수·순위, 검증되지 않은 confidence 또는 null, 판단 유형, elapsed_ms와 UTC 시각을 유지한다. ReasoningSupport는 이 기존 숫자를 변환 없이 LEGACY_NORMALIZED_ORDINAL로 표시하며 확률로 변환하지 않는다. 별도 원시 신호 계약은 BINARY_SIGNAL 및 수준 수가 명시된 ORDINAL_EXPECTED_INDEX를 표현한다. 실제 native 신호 연결은 Phase 10B의 CPU Worker 승인 대상이다. 사실은 Core verdict/evidence, 모델 판단은 UNVERIFIED_MODEL_INFERENCE로 분리한다.

| 모드 | 동작 |
|---|---|
| DISABLED (기본) | Adapter 호출·모델 import·추가 Tool 결과·추가 SQLite advice 없음. Core 결과 유지 |
| ADVISORY | 사용자 설정과 현재 policy SHA 및 정확한 모델 식별자 필수. 별도 advisory_order만 표시; Core 순서 유지 |
| EVALUATED | 계약에서 거부. 이번 단계에서 활성화 불가 |

중복/누락/알 수 없는 후보, 잘못된 순위·점수·Schema, Model/Evidence hash 변경을 거부한다. eligible 목록에는 기존 Core FIT와 자원 정책 PASS를 모두 만족한 후보만 넣는다. 참고 순위에는 부적합 후보가 있어도 선택 권한은 없다. 개선 근거가 없으면 기존 Evaluator가 Baseline을 유지한다.

입력 정규화 및 응답 검증 실패는 고정 오류 코드만 기록한다. Timeout/OOM/미설치/Adapter 예외는 ADVISOR_UNAVAILABLE이며 성공 평가로 표시하지 않는다. 세션 저장 실패는 기존 Session의 fail-closed 경로를 사용한다. 재개 시 기존 소스·설정·정책 바인딩과 SQLite Audit 검사를 유지한다. 정책 변경은 과거 승인을 무효화하며 과거 기록은 수정하지 않는다.

## 사용 가능한 진입점

실제 Python API는 `DecisionAdvisorService.evaluate_candidates`, `score_compatibility`, `classify_failure`, `restore`, `close`다. `optimizer.advisor.candidate_context`는 기존 Agent/Target/ResourceLimits를 입력으로 받는다. `CoreTools.advise_candidates`와 기존 대화형 `compare_compatibility` Tool에 연결되어 있다.

기존 `aah chat --configuration FILE` 및 `/configure FILE`의 `LLMConfiguration.decision_advisor`로 명시적으로 설정한다. Mock 설정은 현재 코드 기준으로 다음 객체를 기존 LLMConfiguration에 넣을 수 있다. 파일 생성·Tool 실행·외부 통신에 필요한 기존 승인은 별도로 유지한다.

```python
from adaptive_agent_harness.advisor.adapters import MOCK_MODEL
from adaptive_agent_harness.advisor.service import policy_hash
from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration

configuration = AdvisorConfiguration(
    mode="ADVISORY",
    backend="MOCK",
    model=MOCK_MODEL,
    reviewed_policy_sha256=policy_hash(),
)
```

Mock 점수는 고정 Fixture일 뿐 실제 Laya 평가가 아니다. 설정 hash 변경은 검토를 다시 요구한다. Phase 10A-R1의 `public_summary`는 활성화된 Advisor 기록에서 허용된 숫자·해시·고정 유형만 추출한 ReasoningSupport를 포함한다. 원문 출력·소스·로그는 포함하지 않는다. 실제 후속 전송에는 Privacy Gate와 새 CONNECT 승인이 필요하며 승인 거부 시 호출하지 않는다. 비활성 모드의 요약은 유지한다.

## Laya 공식 자료 조사 (2026-10-20)

코드는 [Apache-2.0](https://raw.githubusercontent.com/NandhaKishorM/laya/main/LICENSE)이며 [모델 카드](https://huggingface.co/convaiinnovations/laya-multilingual)도 같은 라이선스를 표시한다. 상업 이용 시 고지/라이선스 의무와 Encoder·Tokenizer·전체 의존성의 개별 라이선스 확인이 필요하다.

[pyproject](https://raw.githubusercontent.com/NandhaKishorM/laya/main/pyproject.toml)는 Laya 0.4.12, Python >=3.10, torch>=2.0.0, transformers>=4.48.0, safetensors>=0.4.0, huggingface_hub>=0.20.0, numpy>=1.20.0을 선언한다. 이것은 해결된 CPU 설치 lock이 아니다. AAH의 `pyproject.toml`·`uv.lock`에는 이 무거운 선택 의존성을 추가하지 않았다. 향후 별도 CPU 환경의 정확한 Wheel manifest와 라이선스 검토가 필요하다.

[공식 checkpoint manifest](https://raw.githubusercontent.com/NandhaKishorM/laya/main/verify/checkpoints.json)는 bundle repository `convaiinnovations/laya`, revision `1c5edc17a7acd8701df6fc341c0d179f1c62c982`에 다음 weights를 선언한다. 로컬 파일 검증 결과가 아니다.

| variant / bundle 상대 경로 | bytes | publisher SHA-256 |
|---|---:|---|
| English / `model.safetensors` | 842609210 | `891102d372688fc2a094dac56a384bc537b87c63f21f9f3dac0be2b7cbc8d86c` |
| multilingual / `multilingual/model.safetensors` | 643835514 | `9d628fd971b700382ac6f65920a86f149777b2e748e0c955fb3b19695aa8f204` |
| typed / `typed-decisions/model.safetensors` | 842609220 | `4fa56de72383a9d3efa9cfa78955733c81b9fc8067a587ca4beb82c78107a24e` |

[현재 모델 tree](https://huggingface.co/convaiinnovations/laya-multilingual/tree/main)의 standalone 배포와 위 pinned bundle을 혼동하지 않는다. Encoder/Tokenizer/config 및 CPU Runtime Wheel을 포함한 전체 다운로드 크기·SHA manifest는 UNKNOWN이다. upstream code 전체 commit pin도 이번 조사에서 확정하지 않았다.

[Agent 구현](https://raw.githubusercontent.com/NandhaKishorM/laya/main/laya/agent.py)의 `predict`는 choice, score, noul을 지원한다. choice는 선택/분포, score는 ordinal expected index, noul은 upstream이 P(true)로 정의한 값이다. confidence는 유형별 entropy 또는 확률 기반 지표로 의미가 다르다. AAH에서 정답 확률로 취급하지 않는다. [multilingual 카드](https://huggingface.co/convaiinnovations/laya-multilingual)는 한국어를 포함한 다국어 평가와 calibration/zero-shot/순서 편향의 한계를 기술한다. AAH 도메인 정확도는 미검증이다.

[LOCAL_SETUP](https://raw.githubusercontent.com/NandhaKishorM/laya/main/LOCAL_SETUP.md)은 CPU 실행 예시를 제공하지만 reference는 56 logical CPU/256GB RAM 환경이다. 해당 결과를 WSL2 16GB의 latency·RAM 증거로 승계하지 않는다. 322M parameter를 fp32로 보관한다면 weights만 산술적으로 약 1.29GB이며 이는 Peak RAM 추정치가 아니다. 초기화 transient, torch, activations, tokenizer 및 전체 RSS는 UNKNOWN이다. 2GiB 안에 들어간다고 보장하지 않는다.

[Router](https://raw.githubusercontent.com/NandhaKishorM/laya/main/laya/router.py)는 lazy load와 CPU 지정 기능이 있지만 기본 resident model 수가 2이며 사전 로드는 추가 로딩을 유발한다. Agent는 local 파일이 없으면 Hub에서 자동 확보할 수 있다. revision/digest 검증과 local-only 설정을 별도 고정해야 한다. safetensors 사용만으로 Python 패키지 import·Encoder 구성·cache·dependency 실행 위험이 제거되지는 않는다. 전체 코드 감사 완료로 표시하지 않는다.

## CPU 도입·자원 경계

Phase 10A는 외부 Laya/torch import 자체를 하지 않는다. `LayaAdapter`는 의도적으로 MODEL_EXECUTION_NOT_APPROVED를 반환한다. lazy 단일 Adapter, 동시 호출 1개, 입력/출력 바이트 제한과 main-thread Timeout은 Mock으로 검증한다. memory_budget_bytes는 정책 예산이며 현재 실제 OS RSS 강제 기능이 아니다. OOM Fixture를 실제 메모리 격리 성공으로 표시하지 않는다. 서버/비-main-thread에서 deadline을 강제할 수 없으면 unavailable로 처리한다.

Phase 10B에는 승인된 CPU worker에서 모델 1개, device=cpu, network off, 고정 로컬 모델/Runtime, private cache, Credential 없는 환경, 입력 상한, 강제 RSS/CPU/time 한도, kill/join·OOM 관측·예약 반환·unload를 검증해야 한다. 초기 검토 예산 CPU 1/RAM 2GiB/추론 30초는 후보일 뿐 실행 가능 판정이 아니다. 초기화 예산은 별도 측정한다. 프로세스 격리 worker와 실제 unload/강제 종료는 이번 단계에서 미구현이다.

## 비교 평가 설계

동일한 versioned Agent 요약·Source/Hardware/후보 해시와 동일한 기존 Evaluator 기준으로 (1) 규칙 기반 AAH, (2) OpenAI+AAH, (3) OpenAI+Laya+AAH를 비교한다. 동일 입력 corpus를 학습/threshold 조정 자료와 분리하고 순서·seed·실행 Runtime을 고정한다. CPU2/RAM2GiB/GPU없음에서 A(1/512MiB), B(2/1GiB), C(2/2GiB) 및 명확히 부적합·UNKNOWN 후보를 포함한다.

기준 정답은 Core Compatibility/정책 및 승인된 실측 Benchmark/Evaluator 결과다. 후보 선택 정확도, Compatibility 위반률, 잘못된 추천률, latency p50/p95, CPU seconds, RSS Peak, 초기화 시간, OpenAI token/cost, 실패 복구율을 각각 기록한다. 단위·관측 출처·n·동일성 검사를 남기며 미측정은 null이다. GPU 없는 WSL2와 서버 결과를 합치지 않는다. 반복 횟수/총 시간/금액은 실행 승인에서 고정한다.

Compatibility 위반 0, 실행 승인 우회 0, Baseline/품질 회귀 없음이 선행 조건이다. 지연·RAM overhead와 선택 정확도 개선이 입증되지 않으면 기본 활성화하지 않는다. EVALUATED 활성화는 별도 정책/평가 보고서/명시적 사용자 승인 및 구현 변경이 필요하며 이 단계의 평가 계획만으로 열리지 않는다.

## 검증과 후속 승인

`tests/unit/test_decision_advisor.py`는 Disabled 동일 Core 결과, 부적합 고득점, 응답/Model/Evidence 변조, Timeout/OOM/미설치, 기존 Evaluator의 Baseline 유지, Mock OpenAI Tool Calling→기존 Core→Advisor→SQLite 재개 및 승인 범위를 검증한다. 전체 unit 결과와 변경 파일/보존 hash는 `artifacts/phase10a-decision-advisor-20261020/`에 기록한다.

`model-adoption-review.json`은 BLOCKED_NOT_EXECUTABLE이다. 전체 upstream source commit, 모든 모델 보조 파일/Runtime Wheel의 정확한 크기·SHA, 라이선스 inventory, CPU worker/메모리 강제 구현·해시, 실행 argv 및 자원 관측이 없어 실제 실행 명령은 확정하지 않는다. 별도 정확한 다운로드/설치/추론 승인 전에는 실행하지 않는다. 기존 승인은 재사용하지 않는다.
