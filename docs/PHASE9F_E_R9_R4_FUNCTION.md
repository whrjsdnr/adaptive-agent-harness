# Phase 9F-E-R9-R4 — Function Calling 단독 검토

## 범위와 구현

기존 CapabilityTrialPlan에 cases=(function,) / max_requests=1 범위를 추가했다.
structured 단독 및 structured → function 기존 범위는 유지한다.
빈 범위, 역순, 중복 및 요청 수·해시 수 불일치는 거절한다.
실행기는 기존 RESTProvider, CONNECT Approval, Privacy 및 비용 검토를 재사용한다.
Provider·Tool Registry·Preparation·Managed 정책은 변경하지 않았다.

기존 합성 요청과 inspect_hardware 빈 Arguments Schema를 유지한다.
parallel_tool_calls=false이며 tool_choice는 기존처럼 생략한다.
일반 텍스트만 반환되면 실패하며 자동 보정·강제 호출·재시도를 하지 않는다.
공식 계약: https://developers.openai.com/api/docs/guides/function-calling
Function Call 제안과 실제 Tool 실행은 별개이며, 이 실행기는 Tool을 dispatch하지 않는다.

## 승인 검토

artifacts/phase9f-e-r9-r4-function-20261019/execution-approval-request.json

POST https://api.openai.com/v1/responses, gpt-5.4-mini,
출력 최대 256토큰, Timeout 30초, 요청 1회, 응답 64KiB, 요청 4096바이트 제한.
새 CONNECT 승인 ID·만료·구현 해시·요청 해시·출력 경로에 결합한다.
현재 템플릿은 REQUESTED이며 실행 권한이 없다.
비용 부담 및 합성 문장 전송에 대한 새 명시 승인이 필요하다.
기존 가격 증거 기반 보수적 토큰 비용 추정 상한은 $0.301152,
계획 예산은 $0.31이다. 이는 실제 청구액 보장이 아니다.
가격은 이번 단계에서 새로 조회하지 않았으며 실행 전 재검증한다.

실행 시점에만 trusted .env를 읽고 키를 출력·저장하지 않는다.
live-results가 이미 존재하면 중복 실행을 차단한다.
첫 실패 후 마커와 Receipt를 보존하며 재시도하지 않는다.
응답 원문과 전체 Call ID는 저장하지 않고 ID 유효성·이름·빈 Arguments 검증만 기록한다.
Responses completed는 기존 decoder가 검증하고 HTTP 상태는 HTTPTransport 관측으로 기록한다.
Draft 인스턴스 생성·변경 경로와 후속 API 호출은 없다.

## 검증과 한계

관련 pytest 178 passed (단독 Function 경계 8건 추가).
Ruff lint/format 및 git diff --check 통과.
실제 API·Tool·Docker·Agent 실행 0회. Credential 접근 없음.
R9-R3 Structured 성공 Receipt와 기존 승인·마커는 변경하지 않았다.
Function Calling Live 및 실제 토큰·청구액은 미검증이다.
Phase 6A BLOCKED / INCONCLUSIVE 유지.
