# Phase 10A-R1 — Laya Reasoning Support

DecisionAdvisor는 기존 공개 API 명칭이다. 실제 역할은 LLM의 추론을 돕는 비권위적 숫자 신호 제공으로 제한한다. OpenAI는 점수와 다른 판단을 제안할 수 있으며, 어떤 제안도 기존 Core 제약·실측 Evaluator·사용자 확인·실행 승인을 대체하지 못한다. 기본 DISABLED 및 EVALUATED 차단을 유지한다.

## 실제 연결

1. 기존 OpenAI Planner/Guided Preparation이 문제와 설정 후보를 제안한다. LLM 제안은 사용자 확인 및 기존 Preparation 검증 전에는 적용하지 않는다.
2. 기존 Core가 구성된 후보와 자원·Compatibility 제약을 검사한다. `candidate_context`는 여러 검토된 후보의 비교를 지원하고, 기존 빈 Arguments Tool인 `compare_compatibility`는 현재 사람이 확인한 Preparation 후보를 검사한다. LLM이 임의 후보·권한을 Tool Arguments로 주입할 수 있도록 바꾸지 않았다.
3. Disabled/Mock Adapter가 기존 계약에 따른 숫자 신호를 반환한다. Model/Input hash·후보 집합·범위 검증을 유지한다.
4. 기존 `Session.record_advice`가 typed 기록과 Audit를 원자적으로 저장한다. `advisor.reasoning.reasoning_support`가 검증된 기록에서 외부 전송용 최소 구조를 만든다.
5. `CoreTools.public_summary`가 Source/Target/configuration/policy를 다시 검사하고 ReasoningSupport를 Tool 결과에 포함한다. projection Privacy 검사와 기존 RESTProvider payload Privacy 검사를 모두 통과해야 한다.
6. Orchestrator의 기존 다음 요청 루프가 전체 요청 본문을 새 CONNECT 검토에 제시한다. 승인이 없으면 모델 후속 호출은 0회다. 기존 Token/Cost Budget·요청 예약·단일 승인 사용·Timeout을 변경하지 않는다.
7. Responses Adapter는 해당 JSON을 기존 `function_call_output`으로 전달한다. 시스템 메시지로 승격하지 않는다. LLM 설계 제안은 기존 `generate_harness_plan`/Compatibility/Porting/Builder와 별도 사용자·PACKAGE/Runtime 승인을 거친다.

이번 단계에서는 위 모든 모델 응답을 Mock HTTPTransport로 검증한다. 실제 API 호출이나 Laya 실행을 하지 않는다. 새로운 Tool·범용 Shell·후속 자동 재시도를 추가하지 않는다.

## 출력 계약

`contracts/reasoning_support.py`의 `ReasoningSupport`는 다음을 포함한다.

| 항목 | 의미 |
|---|---|
| comparison_set, Candidate ID | 정확한 비교 집합. 누락·중복·알 수 없는 후보를 거부 |
| raw_score, score_type | 보고된 숫자 그대로. 보정·정답 확률·성능 개선율 변환 없음 |
| model ID/revision/weights hash | 공유 모델 지문. 현재 설정과 일치해야 함 |
| input_evidence_sha256, record_sha256 | 원래 Core 입력과 로컬 저장 기록의 의미 해시 |
| evaluation_conditions, core_constraints | 허용된 숫자형 하드웨어·자원·기존 Core 판정·증거 해시 |
| objective, problem_summary | 허용된 유형만 사용. 사용자 원문·Agent 코드·로그 없음 |
| evaluated_at | 기존 평가의 UTC 시각 |
| calibration_status | UNCALIBRATED, 보정된 정답 확률이라는 주장 금지 |
| uncertainty_status, unknowns | UNKNOWN 유지, 성능 개선은 미검증 |
| interpretation_limits, execution_authority | 고정된 해석 한계, 실행 권한은 항상 false |

기존 `CandidateScore.score` API와 직렬화를 바꾸지 않는다. 현재 projection은 그 숫자를 변환 없이 LEGACY_NORMALIZED_ORDINAL로 전달한다. 별도 `ReasoningScore`는 0..1 BINARY_SIGNAL 및 수준 수(2..16)가 명시된 원시 ordinal expected index도 표현한다. native Laya 원시 응답을 얻는 실제 Worker는 아직 구현/승인되지 않았다. Mock 숫자를 실제 Laya 점수라고 표시하지 않는다.

높은 점수의 부적합 후보를 포함하더라도 해당 Core 판정은 명시적으로 함께 제공된다. LLM이 이를 거슬러 설명하더라도 자동 적용 경로는 없고 기존 최종 제약 검사를 통과할 수 없다. 기존 `eligible_candidate_ids`, `core_order`, Baseline 정책 및 Evaluator 반환값은 바꾸지 않는다. 참고 신호는 후보 선택 결과가 아니다.

## 보안·복원

출력은 Pydantic extra=forbid·유한 숫자·고정 Literal·UUID·SHA를 사용한다. Adapter가 지시문·설명·권한 필드를 추가하면 성공 응답으로 처리하지 않는다. 오류/누락 점수는 ADVISOR_UNAVAILABLE와 빈 scores로 전달하며 확률이나 값을 보충하지 않는다. 자유 형식 모델 지시문은 projection에 포함될 수 없다.

ReasoningSupport는 비신뢰 외부 도구 데이터라는 시스템 해석 규칙만 호스트 코드에서 추가한다. 실제 데이터는 Tool 메시지에만 들어간다. CONNECT 승인은 해당 최종 payload에 결합되므로 기존 최초 호출 승인을 재사용할 수 없다. TOOL·PACKAGE·CONNECT 승인은 계속 분리한다. 사용자 거부·Privacy 거부·예산 초과 시 호출/실행하지 않는다.

SQLite에는 기존 안전한 AdvisorRecord와 Audit만 저장한다. 원문 LLM 대화나 Key를 새로 저장하지 않는다. 프로세스 재시작 후 기존 소스·하드웨어·설정·정책과 Audit를 검증하며 참고 기록 복원이 전송 권한을 복원하지 않는다. 새 코드/정책 hash 때문에 과거 실행 승인은 새 호출에 사용할 수 없고, 과거 증거는 수정하지 않는다. SQL Schema migration이나 승인 자동 변환은 없다.

## 검증·남은 조건

`test_reasoning_support.py`는 실제 Responses 요청 변환/응답 파서와 합성 Transport를 이용해 신호 전달, 모델의 다른 판단, Disabled 기존 경로, 별도 CONNECT/TOOL 거부, SQLite 재시작, Privacy 차단을 검증한다. 점수 누락·범위 오류·Model hash 변경·악성 지시문 및 native ordinal 비변환도 검사한다. 기존 Phase 10A의 Baseline·Compatibility/Evaluator·Approval 회귀를 유지한다.

실제 모델 도입은 Phase 10B에서 고정 upstream commit, 전체 모델/Tokenizer/Encoder SHA, CPU Runtime Wheel lock·라이선스, 강제 메모리/시간 제한·종료 관측을 갖춘 Worker와 별도 다운로드/설치/추론 승인이 필요하다. WSL2 실제 RAM Peak·초기화 비용·LLM 도움 효과·Calibration은 UNKNOWN이다. 이 단계에서 새 Live 실행 승인 자료를 발급하지 않는다. Phase 6A BLOCKED/INCONCLUSIVE를 유지한다.
