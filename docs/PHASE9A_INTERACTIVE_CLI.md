# Phase 9A — LLM-powered Interactive Harness CLI

## 구현 경계

Personal/Server 공통 `InteractiveOrchestrator`가 기존 Analyzer, Host Profiler,
CompatibilityEngine, HarnessSpecificationGenerator, ContainerHarnessBuilder,
PortingManager, 실측 Candidate Planner 및 SQLiteHarnessStateStore를 호출한다.
새 Scheduler/Incubation Engine은 없다. 대화는 권한이나 실제 실행 Evidence가 아니다.

실제 Provider 호출·Docker·Agent 실행·설치는 이번 단계에서 수행하지 않았다.
Protocol Adapter와 오프라인 Fixture 검증을 실제 API/개인 E2E 성공으로 승격하지 않는다.
Phase 6A는 BLOCKED / INCONCLUSIVE다. 서버 부하는 DEFERRED_SERVER_VALIDATION이다.

Gemini 공식 조건·Function ID·총토큰 집계 보완과 제한된 3회 요청 검토는
[Phase 9B](PHASE9B_GEMINI_READINESS.md)를 따른다. 실제 API 검증은 별도 승인 전까지 BLOCKED다.

## 시작

기존 설치된 환경에서:

```bash
uv run --no-sync aah chat --help
uv run --no-sync aah chat --project /absolute/my-agent --output /absolute/private-chat
# TTY에서 인자 없는 aah도 같은 UI를 연다. 기본 출력은 ~/.aah-interactive.
uv run --no-sync aah
```

실제 터미널만 대화형으로 사용한다. 기존 비대화형 status/init/doctor/harness/incubate 명령은
유지한다. `--output`은 Agent 소스 밖의 소유자 전용 디렉터리다. 없으면 정확한 경로의
0700 단일 디렉터리 생성을 승인받는다. 상위 경로 생성·기존 권한 변경·덮어쓰기는 없다.
세션 시작 시 소스의 정적 읽기와 별도 SQLite 파일 생성 범위를 검토한다.

Provider 미설정/네트워크 비활성 상태에서도 `/tool inspect_hardware`, `/tool analyze_agent`
같은 로컬 Tool은 정확한 사용자 승인 후 사용 가능하다. 자연어 처리는 실제 설정한
LLM이 필요하며, 실패 시 가짜 응답이나 Mock 결과로 대체하지 않는다.

```text
/help
/tools
/tool inspect_hardware
/tool analyze_agent
/tool compare_compatibility
/model <model-id>
/configure /absolute/llm-configuration.json
/project /absolute/another-agent
/quit
```

모델 변경은 네트워크·무료 사용 확인·모델 Capability 선언을 해제한다. `/configure`로
새 설정을 별도 검토한다. 프로젝트 변경은 기존 AgentPreparation을 버리고 소스/정책을
다시 결합한다. 요청 장부·토큰 예산·Audit는 초기화하지 않는다.

## Provider 설정과 외부 전송

추가 SDK/터미널 패키지 없이 Python 표준 라이브러리를 사용한다. 설정 예제는
`examples/llm.offline.json`이다. model은 사용자가 공식 모델/요금 문서를 확인해 선택한다.
예제의 네트워크/무료 사용/Tool Capability는 기본 false다.

```bash
export AAH_LLM_PROVIDER=gemini
export AAH_LLM_MODEL=<reviewed-model-id>
# GEMINI_API_KEY / OPENROUTER_API_KEY / GROQ_API_KEY는 환경변수에서만 읽는다.
uv run --no-sync aah chat --project /absolute/my-agent \
  --output /absolute/private-chat --configuration /absolute/llm-configuration.json
```

| Adapter | 고정 endpoint | wire 기능 | 미검증 조건 |
| --- | --- | --- | --- |
| Gemini | generativelanguage.googleapis.com/v1beta/models/...:generateContent 또는 streamGenerateContent | contents/functionCall/functionResponse, signature 보존, SSE, JSON schema | 선택 모델 지원·실제 응답·요금 |
| OpenRouter | openrouter.ai/api/v1/chat/completions | tools, JSON schema, SSE, usage | 실제 zero-price route·선택 모델 지원 |
| Groq | api.groq.com/openai/v1/chat/completions | tools, JSON schema, SSE, usage | 선택 모델 지원·계정별 quota |
| Ollama | 127.0.0.1:11434/api/chat | 로컬 tools, format schema, NDJSON, eval_count | 로컬 서비스/모델 설치·모델 Capability |

자동 모델 전환·유료 fallback·자동 Retry는 없다. OpenRouter는 zero-price routing과
fallback 금지를 요청하지만 과금 안전성을 보장하지 않는다. 무료 여부는 모델명으로
영구 보장하지 않는다. `free_usage_confirmed`는 사용자의 확인이며 실제 요금 증거가 아니다.
HTTP 429의 상태와 숫자 Retry-After를 제공한다. 자동 대기/재호출은 하지 않는다.
HTTP-date Retry-After는 UNKNOWN이다. 리다이렉트와 환경 Proxy는 사용하지 않는다.

매 API 호출 전에 endpoint, 전체 전송 JSON, 해시, Credential **이름**, 시간/크기/토큰
한도와 파일 목록(기본 빈 목록)을 표시하고 `approve <정확한 SHA-256>`를 요구한다.
네트워크 설정만으로 이 승인을 건너뛰지 않는다. 원본 프로젝트·.env·키·로그·모델 데이터는
자동 첨부하지 않는다. 외부 결과 요약은 숫자/UNKNOWN/해시/도구 상태처럼 호스트가 선택한
필드만 포함한다. 코드 조각 전송은 초기 구현에서 제공하지 않는다.
사용자 텍스트의 키 패턴·환경변수 키 값·일부 이메일/개인 경로를 제거하지만 모든 개인정보
탐지를 보장하지 않는다. 사용자는 실제 전송 범위를 반드시 검토해야 한다.

스트림은 실제 SSE/NDJSON을 수신하되 부분 JSON 실행과 분할된 비밀정보 노출을 방지하기
위해 진행 바이트만 즉시 표시하고, 텍스트는 응답 완성·필터링 후 표시한다. 토큰별 원문
출력은 지원하지 않는다. Structured Output은 JSON Schema의 작은 명시적 subset만 검증하며
미지원 schema는 거절한다. 모델별 Tool/Schema 지원이 UNKNOWN이면 요청을 차단한다.

## Tool과 Artifact 생성

모든 Tool 입력은 빈 object다. 모델이 임의 경로·명령·정책·승인·소스를 지정할 수 없다.
프로젝트/출력/Preparation/실측 DB/Receipt는 사용자가 CLI로 설정한다. `catalog()`는
입출력 Schema, 권한, 부작용, Timeout30초, 비용0, Evidence 요구를 제공한다.

- inspect_hardware, analyze_agent, inspect_requirements, inspect_dependencies
- compare_compatibility, generate_harness_plan, plan_container
- generate_docker_artifacts, inspect_runtime_capability
- inspect_incubation_results, plan_incubation, plan_optimization
- generate_incubation_review, inspect_failure

읽기 Tool도 기존 IntegrationApproval(INVOKE_TOOL)을 요구한다. 쓰기는 PACKAGE 승인이다.
소스 변경·추가 인수·unknown Tool·만료/범위 불일치 승인은 거절한다.
모델 출력은 UNTRUSTED_MODEL_OUTPUT으로 표시하고 실제 ToolResult를 대체하지 않는다.
Prompt Injection 문구의 의미를 완전히 탐지한다고 주장하지 않는다. 권한/경로/Schema 경계로
그 문구가 실행 권한을 생성하지 못하도록 한다.

Harness 생성에는 정확한 이미지·argv·자원·read-only 호환성을 담은 기존 AgentPreparation
파일이 필요하다. LLM이 부족한 선언을 사실로 채우지 않는다.

```bash
uv run --no-sync aah chat --project /absolute/my-agent \
  --output /absolute/private-chat --preparation /absolute/preparation.json
```

`/tool plan_container`는 파일을 쓰지 않고 기존 Builder의 동일 렌더링으로 Diff·해시를
검토한다. `/tool generate_docker_artifacts`는 승인된 전체 파일 집합을 새 디렉터리에 기록하고
기존 Builder.verify로 다시 확인한다. Dockerfile/compose.yaml/harness.yaml/manifest.json,
allowlist Agent 복사본과 harness/ 아래 의존성/Runtime/Compatibility/Connection/
approval-review/test-plan JSON을 제공한다. JSON은 YAML 1.2 호환 형식이다.
외부 mount/환경 Credential binding/network/설치 RUN 경로는 초기 대화형 생성에서 차단한다.
Agent 소스 원본은 변경하지 않는다. 기존 출력은 덮어쓰지 않는다.

## 실측 부화 연결

`--platform-root`는 기존 Personal 플랫폼 DB를 읽는 경계다. `inspect_incubation_results`는
기존 read_baseline 검증을 거친 Receipt만 조회한다. `plan_optimization`은 인간이 제공한
Baseline Run ID와 지연 기준으로 기존 observed_candidates/Planner를 호출한다.
실측 부족·비교 조건 불일치는 BLOCKED이며 모델이 지표를 생성하지 않는다.

`--incubation-input`은 `IncubationToolInput` JSON이다: registration_file,
baseline_plan_file, docker_sha256, image_id, max_seconds, 선택 baseline_run_ids 및
max_latency_seconds. registration은 기존 `aah harness generate` 경로의 OnboardedAgent다.
`generate_incubation_review`는 기존 prepare_review(publish=False)로 정확한 신규 검토 자료를
먼저 렌더링하고 별도 파일 생성 승인 후 저장한다. 기본 User Namespace 정책과 실행 차단을
유지한다. 후보 실행 검토는 기존 `aah incubation candidates`를 사용한다.

실제 실행은 **모델 Tool 목록에 없다**. 향후 정확한 실행 승인 후 사용자가 직접 입력하는
`/execute-review /absolute/review.json <SHA256>`만 기존 execute_review/Host FIFO/Runtime으로
넘긴다. 추가 사용자 확인, 소스·검토 해시, 기존 실행 승인·만료·정책 검증을 모두 거친다.
이 명령은 이번 작업에서 실제 실행하지 않았다. 일반 대화나 모델이 출력한 명령은 실행되지
않는다. Runtime 종료 미확인 시 예약 유지 규칙은 기존 Core 그대로다.

실패 Receipt 분류는 고정 timeout/OOM/exit 필드와 원본 해시만 사용한다. 원인은 UNKNOWN으로
유지하고 모델의 수정 제안은 설명일 뿐이다. 자동 patch·자동 재시도·임의 파일 편집은 없다.

## SQLite와 재개

기존 SQLiteHarnessStateStore의 경로/링크/소유권/Writer lock·트랜잭션·Audit 체인을 재사용한다.
별도 interactive.sqlite의 LLM_SESSION_V1, 같은 출력 root의 llm-request-budget.sqlite의
LLM_BUDGET_V1 discriminator를 추가했다. 운영 DB migration은 없다. payload kind 교체는 거절한다.

API Key·원문 대화·소스·응답 텍스트는 저장하지 않는다. 프로젝트 참조, 설정, context/source/
policy 해시, Tool 이름, intent/result 해시, 승인 참조, Artifact 참조, 요청/토큰 예산을 저장한다.
Audit는 로컬 변조 탐지이며 동일 UID의 DB 전체 재작성에 대한 인증 수단은 아니다.

```bash
uv run --no-sync aah chat --project /absolute/my-agent --output /absolute/private-chat \
  --configuration /absolute/llm-configuration.json --preparation /absolute/preparation.json --resume
```

복원 시 소스·설정·호스트 OS/아키텍처/Python·Preparation·정책 구현 해시를 재검증한다.
휘발성 가용 RAM은 저장된 성공으로 재사용하지 않으며 실제 Runtime preflight가 별도로 수행된다.
과거 대화 텍스트/승인은 복원하지 않고 작업 메타데이터와 예산만 복원한다.
REQUEST intent를 먼저 기록하므로 crash 후 사용량 불명은 UNKNOWN이고 자동 재요청하지 않는다.
같은 root의 새 세션도 일일 요청 장부를 공유한다. 다른 root/계정의 사용량까지 추적하지 않는다.
원격 공급자 계정 전체의 과금 상한이 아니다. 두 DB 사이 원자성은 주장하지 않으며 장부를 먼저
차감하여 실패 시 보수적으로 요청을 소비한다. 저장 실패 뒤 새 Tool 부작용은 차단한다.

## 검증과 제약

오프라인 테스트: 네 Provider wire fixture, 스트림/부분 Tool JSON, 구조화 응답,
429/Timeout/no-retry, 키 redaction, allowlist/Schema, 승인 변조, 파일 Diff/무승인 쓰기 방지,
세션 복원/공통 일일 예산/Audit 변조, Core 패키징/CLI/실측 계획/SQLite 회귀.
실제 HTTP·Docker를 차단하는 기존 테스트 Fixture를 유지한다.

Tool deadline은 Linux/WSL2 메인 스레드의 timer로 강제한다. 다른 스레드는 차단하며 서버에서
독립 worker process로 같은 Orchestrator를 구동해야 한다. 원격 인증 서버는 구현하지 않았다.
실제 API, Ollama 모델, 서버, 새 Docker E2E는 NOT_TESTED/REQUIRES_APPROVAL이다.

## 공식 스키마·개인정보 정책 근거

조회 날짜: 2026-10-19. 모델명/무료 quota를 코드에 고정하지 않았다.

- [Gemini generateContent/streamGenerateContent](https://ai.google.dev/api/generate-content), [Function Calling](https://ai.google.dev/gemini-api/docs/function-calling)
- [OpenRouter API](https://openrouter.ai/docs/api_reference/overview), [Streaming](https://openrouter.ai/docs/api_reference/streaming), [Structured Output](https://openrouter.ai/docs/guides/features/structured-outputs)
- [Groq API](https://console.groq.com/docs/api-reference), [Tool Use](https://console.groq.com/docs/tool-use/overview)
- [Ollama chat](https://docs.ollama.com/api/chat), [Structured Output](https://docs.ollama.com/capabilities/structured-outputs)

전송 전 공급자 데이터 정책은 별도로 확인한다:
[Gemini 약관](https://ai.google.dev/gemini-api/terms),
[OpenRouter 데이터 처리](https://openrouter.ai/docs/guides/privacy/data-collection),
[Groq 데이터 정책](https://console.groq.com/docs/your-data).
로컬 redaction은 공급자 보관/학습 정책을 대체하지 않는다.
