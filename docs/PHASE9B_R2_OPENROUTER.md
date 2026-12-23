# Phase 9B-R2 — OpenRouter 무료 모델 연결 준비

2026-10-19: 구현/오프라인 검증과 실제 API 검증을 분리한다. Gemini Adapter와 이전 BLOCKED
자료는 보존한다. 기본 CLI 후보는 OpenRouter이며 네트워크 기본값은 false다.
Phase 6A는 BLOCKED / INCONCLUSIVE다.

## 공식 조건과 모델 선택

[가격·한도](https://openrouter.ai/pricing): 무료 모델은 20 RPM, 기본 50 RPD.
$10 이상 크레딧 구매 이력이 있는 계정은 1,000 RPD로 안내된다. 구매를 제안하거나 수행하지
않는다. 실패 요청도 일일 한도에 포함되며 음수 잔액은 무료 모델 접근을 차단할 수 있다.
[한도 확인](https://openrouter.ai/docs/api_reference/limits)의 계정별 잔여 quota와 과금 상태는
이번 작업에서 조회하지 않았으므로 UNKNOWN이다. 로컬 UTC 예산은 공급자의 계정 quota를
대체하지 않는다. 가격·한도는 실행 직전에 다시 확인해야 한다.

[openrouter/free](https://openrouter.ai/openrouter/free)는 기능을 고려해 무료 모델을 선택하는
라우터다. 고정 모델 실행 증거가 될 수 없어 탐색 후보로만 표시하며 실행 allowlist에는
등록할 수 없다. [무료 모델 목록](https://openrouter.ai/collections/free-models)은 변동한다.
[고정 후보 qwen/qwen3-coder:free](https://openrouter.ai/qwen/qwen3-coder:free)는 공식 페이지에서
prompt/completion 가격 0과 코딩·function calling 용도를 확인했다. Python 코드 분석 품질은
미실측이며 해당 계정의 접근 가능성, 요청 단위 가격, 선택 엔드포인트의 JSON Schema 지원은
UNKNOWN이다. 다른 유료 Qwen 모델의 기능 설명을 이 모델에 적용하지 않는다.

[Structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs)는 지원 모델에
한정된다. 따라서 이번 후보는 BLOCKED_NOT_EXECUTABLE이며 실제 무료 allowlist를 발급하지 않았다.

## Adapter와 비용 경계

기존 POST `https://openrouter.ai/api/v1/chat/completions`를 재사용한다.
`OPENROUTER_API_KEY`는 환경변수에서 Authorization Bearer 헤더로만 읽는다.
키·오류 본문·전체 소스는 검토 자료/SQLite에 넣지 않는다. Redirect/Proxy와 자동 재시도는 없다.

[Provider routing](https://openrouter.ai/docs/guides/routing/provider-selection)에 맞춰
`require_parameters=true`를 추가했다. 기본 false는 미지원 인자를 무시할 수 있다.
`allow_fallbacks=false`, prompt/completion `max_price=0`를 유지하고 `data_collection=deny`를
요청한다. 무료 엔드포인트가 이 필터를 충족하지 못하면 차단하며 자동 완화하지 않는다.
가격표의 Free 플랜 표와 개인정보 라우팅 설명 사이의 적용 범위는 실제 계정에서 미확인이다.
이 요청 필드를 전송한다고 개인정보 보장이 검증되는 것은 아니다.

`FreeModelReview`는 정확한 고정 `:free` 모델, 근거 SHA-256, 검토/만료 시각(최대 24시간),
prompt/completion/request 가격 0, 도구·JSON 지원, 계정 무료 접근과 잔여 요청 선언을 결합한다.
이는 운영자가 검토한 선언이며 공급자 서명이나 과금 보증이 아니다. 공개 가격표만으로 자동
발급하지 않는다. 비어 있는 allowlist, 라우터/유료 모델, 모델 불일치, 만료, 미래 검토는 요청
전에 차단한다. 설정 전체 해시는 별도의 CONNECT 승인에 묶인다. `/model`은 기존 근거를 지운다.
재시작/다른 클라이언트의 사용량은 이 선언만으로 추적할 수 없다. 기존 SQLite 일일/세션 예산과
요청별 승인을 함께 적용하며, 새 세션에서도 quota를 재확인해야 한다.

[Tool calling](https://openrouter.ai/docs/guides/features/tool-calling)의 function schema와
call ID/tool_call_id를 사용한다. 모델이 제안한 도구는 자동 실행하지 않는다.
[Streaming](https://openrouter.ai/docs/api_reference/streaming)은 SSE comment, delta,
usage-only chunk, finish_reason, [DONE]을 처리한다. 종료 reason 없는 DONE·빈 응답·오류·잘린
출력·누락 call ID·잘못된 usage·관찰된 비영 비용은 성공으로 처리하지 않는다. total_tokens를
보존하며 cost 부재를 0으로 간주하지 않는다. 모델 응답 자체는 UNTRUSTED_MODEL_OUTPUT다.
429는 정수 Retry-After만 보존하며 자동 재시도하지 않는다. X-RateLimit 원문 헤더와 오류 본문은
저장하지 않으며 실제 계정 잔여량으로 추론하지 않는다.

## 개인정보

[데이터 수집 정책](https://openrouter.ai/docs/guides/privacy/data-collection)은 OpenRouter의
prompt logging opt-in과 메타데이터 보관, 공급자별 수집 정책을 구분한다. 무료라는 이유로
무보관·학습 제외를 보장하지 않는다. 이번 계획은 짧은 비민감 문장과 빈 인자의 가상 읽기 전용
도구 선언만 전송하도록 설계했다. 실제 프로젝트 파일·Credential·Tool 결과 전송은 없다.

## 사용과 다음 승인

기존 설치 환경에서:

```bash
uv run --no-sync aah chat --project /absolute/my-agent --output /absolute/private-chat \
  --configuration examples/llm.openrouter.offline.json
```

이는 오프라인 기본 후보 설정이다. API 호출을 활성화하지 않는다. Gemini/Ollama/Groq는 기존
명시적 설정으로 계속 사용 가능하다. 과거 세션은 원래 설정과 정책 지문을 유지해야 하며,
정책 변경 후 자동 승인 승계는 하지 않는다.

`artifacts/phase9b-r2-openrouter-20261019/openrouter-live-review.blocked.json`에 세 요청의
정확한 UTF-8 본문/해시와 Endpoint를 고정했다. 한국어 streaming, JSON, function proposal
각 최대 1회, 출력 256토큰, timeout 30초, 총 요청 3회/출력 상한 768토큰이다.
입력 토큰의 정확한 수는 UNKNOWN이며 요청 byte 한도와 세션 예산을 별도로 둔다.
Hook/실제 Harness Tool은 실행하지 않는다. 첫 오류에서 중단하며 재시도·유료 fallback은 없다.

실행하려면 계정 무료 조건·잔여 quota, 고정 모델의 JSON 지원과 개인정보 필터 적용 가능성을
확인하고 새 자료/해시에 대한 승인을 받아야 한다. BLOCKED 자료는 실행 승인 객체가 아니다.
API 호출과 Docker 실행은 0회이며 API_VERIFIED/PERSONAL_E2E_VERIFIED로 판정하지 않는다.
