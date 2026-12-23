# Phase 9F-E-R4 — OpenAI Responses Provider

## 구현과 검증 경계

작업 트리의 `RESTProvider`에 `openai`를 추가한다. 기존 Gemini/OpenRouter/Groq/Ollama와
14개 Core Tool, Privacy/CONNECT/TOOL 승인, Preparation, SQLite Audit를 재사용한다.
별도 Harness Engine이나 Shell Tool은 없다. 설치된 R8 Wheel/venv는 변경하지 않는다.
새 기능은 소스 진입점에만 있으며 배포하려면 새 Manifest·빌드·설치 승인이 필요하다.
Phase 6A는 BLOCKED / INCONCLUSIVE다.

## API 계약

고정 `POST https://api.openai.com/v1/responses`, `gpt-5.4-mini`, `OPENAI_API_KEY`.
사용자가 다른 URL을 설정하거나 모델이 URL/모델을 선택하는 경로는 없다.
Responses `input`, `function_call`/`function_call_output`의 `call_id`, `text.format`을
사용한다. 응답 item ID와 function call ID를 혼동하지 않는다. 응답 ID는 메모리 계약에
포함되며 기존 Audit에는 결과 해시와 토큰 수를 기록한다. 실제 ID/원문 대화는 저장하지 않는다.

`store=false`, `reasoning.effort=none`, `service_tier=default`, `max_output_tokens`를
명시하고 temperature/Chat Completions 파라미터는 보내지 않는다. hosted tool은 없다.
현재 응답 모델은 요청 alias 또는 공식 snapshot `gpt-5.4-mini-2026-03-17`만 받는다.
후속 alias 변경은 재검토 대상이며 자동 fallback하지 않는다.

SSE는 bounded HTTP Transport를 재사용한다. `response.completed` 전에는 수신 바이트
진행 상황만 제공한다. 부분 텍스트나 부분 Function JSON을 실행하지 않는다.
완료 응답에서 status/model/ID/usage/content를 검증한다. refusal, incomplete, failed,
중복 call ID, 미지원 출력, 초과 usage, 스트림 종료 누락은 실패다.
미측정 usage는 null이며 자연어 Preparation은 UNKNOWN usage에서 다음 단계로 진행하지 않는다.
429의 숫자 Retry-After만 보존하고 자동 재시도하지 않는다. 프록시·Redirect는 차단한다.

## 유료 사용과 비용

공식 모델 문서를 2026-10-19 확인했다. 표준 입력 $0.75/백만 토큰,
출력 $4.50/백만 토큰, context 400,000, Function Calling/Structured Output/Streaming 지원.
이는 무료 모델이 아니다. 계정 접근·실제 과금·데이터 전송 동의는 확인하지 않았다.

`PaidModelReview`는 정확한 모델, 가격 근거 SHA-256, 검토/만료(최대24시간), 단가,
요청별 USD 한도에 결합된다. 이것만으로 실행 승인이 생기지 않는다.
`network_enabled`와 정확한 요청 CONNECT 승인이 별도로 필요하다.
가격 검토 누락/만료/예산 부족은 Credential 사용 및 전송 전에 차단한다.
세션/일일 요청·토큰 한도는 기존 SQLite ledger가 유지하며 실패 호출도 예산을 소비한다.
직접 RESTProvider 사용 시 프로세스 내 최대 요청 수도 제한한다. ledger 없는 직접 사용은
프로세스 재시작을 넘는 전역 일일 과금 상한을 보장하지 않는다.

로컬 토크나이저 없이 입력 토큰 수를 추측하지 않는다. 비용 검토에서는 전체 context를
입력 상한으로 사용하고 출력 한도를 추가하는 보수적 상한을 계산한다.
출력256일 때 `400000 × 0.75 / 1000000 + 256 × 4.50 / 1000000 = $0.301152/요청`,
3회 `$0.903456`이다. 이는 표준 토큰 요금 기준 상한이며 예상 실제 요금은 UNKNOWN이다.
캐시 할인은 계산에 넣지 않는다. 세금·계정별 요금·향후 가격 변경을 보장하지 않으며
Live 검토는 이 조건과 명시적 유료 예산 승인 전까지 BLOCKED_NOT_EXECUTABLE다.
`store=false`는 서비스 측 보관이 전혀 없다는 보장이 아니다. 데이터 처리 조건을 별도 검토한다.

## 소스 CLI 사용

기존 개발 환경에서 설치나 API 호출 없이 help를 확인할 수 있다.

```bash
.venv/bin/python -c 'from adaptive_agent_harness.cli import main; main()' chat --help
```

새 검토 설정 예시는 `artifacts/phase9f-e-r4-openai-20261019/configuration.offline.json`이다.
이 파일은 network가 꺼져 있고 PaidModelReview가 없어서 호출 권한이 없다.

```bash
.venv/bin/python -c 'from adaptive_agent_harness.cli import main; main()' chat \
  --project ./my-agent --output ./private-chat \
  --configuration artifacts/phase9f-e-r4-openai-20261019/configuration.offline.json
```

기존 `/preparation`, `/interpret`, `/proposals`, `/accept`, `/review`, `/confirm`을 사용한다.
LLM 후보 확인 전 Draft는 변경되지 않는다. API 없이 `/answer`로 진행할 수 있다.
출력/세션 생성과 Artifact 저장도 기존 사용자 검토를 거친다.
정책·구성 지문이 달라진 기존 세션은 자동 재개하지 않으며 새 세션으로 검토한다.

## 오프라인 검증

공식 wire 형태의 Mock 응답으로 한국어/JSON/Function ID/usage/SSE를 검증한다.
추가 E2E는 Responses Mock → 자연어 후보 → 명시적 확인 → 기존 Preparation →
7개 Core Tool 순차 호출 → Harness/Docker Artifact 검토·승인 저장을 연결한다.
실제 Tool은 오프라인 정적 Core이며 Agent/Docker/LLM API를 실행하지 않는다.
기존 Provider/Preparation/SQLite/승인·Privacy 회귀도 실행한다.
결과와 명령은 새 artifact의 completion-report.json에 기록한다.

## 공식 근거

- https://developers.openai.com/api/docs/models/gpt-5.4-mini
- https://developers.openai.com/api/docs/guides/function-calling
- https://developers.openai.com/api/docs/guides/structured-outputs
- https://developers.openai.com/api/docs/guides/streaming-responses

실제 API_VERIFIED / CONVERSATIONAL_VERIFIED / PERSONAL_E2E_VERIFIED는 부여하지 않는다.


## Provider 설정 조회 정합성

`chat`과 `provider status`는 `llm.configuration.load_configuration`을 공유한다.
우선순위는 명시적 `--configuration FILE` 전체 설정 → 환경변수
`AAH_LLM_PROVIDER`/`AAH_LLM_MODEL` → 기본값이다. 명시적 파일이 있으면 환경변수로
먼저 검증하거나 병합하지 않는다. 파일 오류 시 기본값으로 fallback하지 않는다.
기본 Provider는 openrouter, 모델은 openrouter/free이며 openai 선택 시 기본 모델은
 gpt-5.4-mini다. Provider/모델 선택만으로 네트워크 또는 유료 사용 권한은 생기지 않는다.

```bash
scripts/run-aah.sh provider status
scripts/run-aah.sh provider status --configuration reviewed-configuration.json
```

`run-aah.sh`는 기존대로 저장소 `.env`를 source하고 OPENAI_API_KEY 존재를 검사한다.
따라서 launcher 환경과 `.env`를 로드하지 않은 Codex subprocess 환경은 다를 수 있다.
이 스크립트는 신뢰하는 로컬 `.env`에만 사용한다. 이번 수정은 스크립트를 변경하지 않는다.
CLI 자체의 로컬 status는 키를 읽지 않으며 `credential_read=false`,
`network_requests=0`을 유지한다. 이 값은 바깥 launcher의 키 존재 검사까지 포함하지 않는다.
명시적 원격 계정 조회는 기존 OpenRouter 전용 계약으로만 허용한다. OpenAI 선택 시
OpenRouter 계정 조회로 잘못 연결하지 않고 차단한다.
설정 loader/CLI 변경으로 이전 정책·구현 해시는 달라지므로 이전 Live 검토를 재사용하지 않는다.


## R8-R1 Personal Development Trial

`contracts.personal_llm_trial.PersonalLLMTrial`과 `llm.personal_trial`은 기존 RESTProvider,
Privacy Gate, IntegrationApproval, private output 저장 경계를 재사용하는 단일 요청 gate다.
일반 Provider/Managed/Production 계약은 수정하지 않는다. 계정 잔여 크레딧 또는 최종
청구 상한의 UNKNOWN을 Personal 합성 요청에 한해 차단 조건에서 제외한다.
이를 무료·청구 상한 보장으로 표시하지 않는다. 사용자는 실제 비용 부담과 합성 문장 전송을
새 계획 digest에 대해 승인해야 한다. 이전 R7/R8 승인·실패 기록은 수정하거나 재사용하지 않는다.

정책은 고정 operation, 모델, Endpoint, 원래 한국어 인사 문장 SHA-256, 본문 283바이트,
입력 토큰 보수적 상한400000(context 기준; 실측 입력은 아님), 출력128토큰, Timeout30초,
응답64KiB, 최대1회, Tool 없음에 한정된다. 가격 검토의 만료·표준 토큰 예상 예산 검사는
기존 Adapter에서 유지한다. 예상 표준 토큰 상한 $0.300576은 실제 청구액 절대 상한이 아니다.

명시적 CONNECT 승인 ID·만료·plan digest가 일치하고 구현/정책/본문 해시가 일치해야 한다.
그 이후에만 기존 Provider 요청 scope로 내부 연결한다. Trial 승인을 일반 Provider 요청이나
Agent Runtime 승인으로 재사용할 수 없다. 사용자 명령으로 새 승인 파일을 발급하는 단계는
현재 수행하지 않는다. REQUESTED template는 실행 권한이 아니다.

실행 시 신뢰된 로컬 `.env`를 해당 프로세스 환경에만 로드한다. 키를 파일/로그로 복사하지 않는다.
`python -m adaptive_agent_harness.llm.personal_trial --plan PLAN --approval APPROVAL
--approval-sha256 SHA`는 검토된 파일과 새 승인 후 사용할 진입점이다.
기존 private output helper로 신규 live-results 디렉터리를 독점 생성한다. 디렉터리 자체와
attempt.json이 재시작/중복 실행을 차단하며 실패 후 삭제하지 않는다. 원본/기존 환경은 변경하지 않는다.

Receipt에는 실제 사용량에서 계산한 표준 토큰 추정 비용을 기록한다. usage 미확인은 null이고
실패로 보존한다. 원문 응답/키/헤더는 저장하지 않으며 한국어 여부만 검증한다. 기존 Transport가
HTTP status를 노출하지 않으므로 http_status는 UNKNOWN이다. provider_attempts는 Provider 진입
횟수이며 실제 송신 완료 횟수와 동일하다고 주장하지 않는다. Mock Transport는 SIMULATED로 기록한다.
영속 기록 실패 시 성공으로 보고하지 않으며 생성된 디렉터리/마커를 보존한다.
이 경로는 venv나 프로세스 격리를 추가하지 않으며 동일 UID 악성 프로세스 방어를 보장하지 않는다.

검증/새 승인 자료는 `artifacts/phase9f-e-r8-r1-personal-trial-20261019/`를 참고한다.
실제 API 호출은 0회이며 새 검토 자료의 별도 사용자 승인 전 호출하지 않는다.
