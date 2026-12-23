# Phase 9B — Gemini 무료 API 검증 준비

## 판정과 근거

2026-10-19 공식 문서 검토 및 오프라인 Fixture 검증이다. 실제 API 호출·Docker·Agent 실행은
0회이며 API_VERIFIED가 아니다. Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.

[가격표](https://ai.google.dev/gemini-api/docs/pricing)는 `gemini-3.5-flash-lite`의 Free Tier
입력·출력을 무료로 안내한다. 이 모델을 최소 요청 후보로 고정했다. 영구 무료 목록이나 자동
fallback으로 구현하지 않았다. 계정이 실제 Free Tier인지, 활성 billing 연결이 있는지,
잔여 quota와 이번 요청 비용은 UNKNOWN이다. 따라서 검토 자료는 BLOCKED_NOT_EXECUTABLE이다.

[모델 문서](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite)는 텍스트 출력,
Function Calling, Structured Output, Thinking을 지원하며 입력 1,048,576 / 출력 65,536
토큰 한도를 안내한다. 이는 모델 문서의 한도이고 계정 quota나 이번 실험 예산이 아니다.
실험에서는 maxOutputTokens=256만 요청한다. 사용 계정에서 실제 모델 접근 가능성은 미검증이다.

[Rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)는 프로젝트별 RPM·입력 TPM·RPD를
적용하고 RPD는 태평양 시간 자정에 초기화한다고 설명한다. 실제 한도는 AI Studio에서 확인한다.
AAH의 UTC 일일 장부는 로컬 추가 제한이며 공급자 quota의 복제본이 아니다. 무료 quota 초과는
rate-limit 오류로 처리하며, 프로그램은 billing 활성화·모델 변경·재시도를 수행하지 않는다.
고정된 보편적 무료 RPM 숫자를 코드에 넣지 않았다.

## 데이터 처리와 인증

[약관](https://ai.google.dev/gemini-api/terms)의 Unpaid Services는 입력·응답을 제품 개선에
사용할 수 있고 사람 검토가 가능하다. 민감·기밀·개인정보를 보내지 않는다. EEA/스위스/영국에는
별도 조건이 있으므로 사용자 적용 지역도 확인해야 한다. [Abuse monitoring](https://ai.google.dev/gemini-api/docs/usage-policies)의
55일 보관은 오용 감시 목적의 정책이다. 이를 무료 서비스의 모든 데이터가 55일 후 삭제된다는
보장으로 확대하지 않는다. 외부 전송 동의는 아직 없다.

[API Key 문서](https://ai.google.dev/gemini-api/docs/api-key)에 따라 GEMINI_API_KEY 환경변수 값을
x-goog-api-key 헤더에만 넣는다. 이번 준비에서는 실제 인증·키 유효성 검증을 수행하지 않았다. 검토 자료에는
변수 이름만 있고 키 값은 없다. URL query 인증은 사용하지 않는다. 과거 URL 문자열의 key
파라미터도 redaction한다. 원본 오류 본문·헤더·키를 로그/SQLite에 저장하지 않는다.

## Adapter 정합성 수정

기존 REST generateContent / streamGenerateContent?alt=sse 경로를 유지한다.
[GenerateContent REST 참조](https://ai.google.dev/api/generate-content)를 기준으로 다음을 보완했다.

- 비어 있는 systemInstruction 생략; JSON Schema Tool 선언은 parametersJsonSchema 사용.
- Function Call ID를 Function Response에 연결하고 불일치 거부. thoughtSignature는 휘발성 유지.
- 차단·빈 응답·API 오류·미완료 응답을 성공으로 처리하지 않음.
- thinking 텍스트는 사용자 답변에서 제외. totalTokenCount / thoughtsTokenCount 별도 보존.
- Gemini 총량 부재 시 사용량 UNKNOWN, 이후 API 호출 차단. 총량 기준 예산 초과 검사.
- 요청의 의미 지문과 실제 UTF-8 전송 바이트 SHA-256을 별도로 고정.
- SSE data: 공백 유무 처리, Gemini에서 OpenAI의 [DONE]으로 미완료 응답을 성공 처리하지 않음.

[Structured output](https://ai.google.dev/gemini-api/docs/structured-output)과
[Function Calling](https://ai.google.dev/gemini-api/docs/function-calling) 가이드의 최신 예제는
Interactions API도 사용한다. 기존 Adapter를 해당 API로 임의 전환하지 않았다. 현재
generateContent 참조에 남아 있는 responseMimeType/responseJsonSchema를 사용한다.
가이드상의 모델 지원과 실제 wire 성공은 구분하며 실제 API 확인이 필요하다.

429 / 숫자 Retry-After / Timeout은 고정 오류 코드로 기록하고 첫 실패에서 멈춘다.
[Troubleshooting](https://ai.google.dev/gemini-api/docs/troubleshooting)의 재시도 권고와 달리
이번 사용자 승인 범위는 자동 재시도 0회다. SDK를 설치하지 않고 기존 stdlib REST를 재사용한다.
HTTP-date Retry-After는 여전히 UNKNOWN이다.

## 최소 검증 계획

| 순서 | 요청 | 방식 | 최대 횟수 | 출력 토큰 | Timeout |
| --- | --- | --- | --- | --- | --- |
| 1 | 한국어 인사 | streamGenerateContent SSE | 1 | 256 | 30초 |
| 2 | status=ok JSON 객체 | generateContent + JSON Schema | 1 | 256 | 30초 |
| 3 | inspect_hardware 빈 인수 호출 제안 | generateContent + Tool 선언 | 1 | 256 | 30초 |

총 3회·120초·응답 196,608 bytes 이하. 원본 파일·로그·환경변수·하드웨어 실제 값은 전송하지 않는다.
3번은 호출 제안의 이름/인수만 확인하고 실제 Tool을 실행하거나 Function Response 후속 요청을
보내지 않는다. 호출이 나오지 않으면 실패이며 강제 재요청하지 않는다. 실제 Tool 실행은 기존
INVOKE_TOOL 승인 대상이다. 텍스트 스트림은 완료 후 redaction/검증하여 표시한다.

`llm.gemini_review.validation_review(output_root)`는 네트워크·인증·디렉터리 생성 없이 이
세 요청을 준비한다. 새 검토 자료에는 UTF-8 본문·바이트/의미 해시·구현 해시·출력 경로를 넣었다.
기존 redaction은 유출 방지를 위해 환경변수의 키 값을 비교할 수 있지만 이를 출력·저장하지 않는다.
계정 증거와 데이터 처리 동의가 확보되면 설정·만료·요청별 IntegrationApproval을 새로 생성해야
한다. 현재 자료에는 실행 명령/자동 실행 기능이 없으며, 파일 이름을 승인한다고 차단이 해제되지 않는다.

## 검증 범위

응답 Fixture는 공식 스키마를 본떠 작성한 합성 입력이다. 실제 서비스에서 확보한 응답이 아니다.
Function ID/signature, JSON Schema, SSE, 총토큰 예산, 키/URL redaction, HTTP 오류, 429,
Timeout, 만료 승인, 기존 네 Provider·CLI·SQLite 회귀를 오프라인으로 검사한다.
실제 계정 인증·잔여 quota·모델 접근·요금·네트워크 응답은 BLOCKED/UNKNOWN이다.

산출물: `artifacts/phase9b-gemini-20261019/`의 검토 JSON·요청 본문·테스트 로그·보존 보고서.
기존 Phase 9A 승인 자료는 수정하지 않는다.
