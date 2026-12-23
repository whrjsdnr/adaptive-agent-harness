# Phase 9B-R1 — 계정 확인 및 최소 Live 검증 준비

2026-10-19: 공식 문서 재확인 및 로컬 사전검사만 수행했다. 실제 API/Tool/Docker/SOC 실행은
없다. 이 세션에는 인증된 Google AI Studio 접근 수단이 없고, 로컬 GEMINI_API_KEY도 설정되지
않았다. 존재 여부 boolean만 기록했으며 키 원문·키 해시는 출력/저장하지 않았다.

## 공개 사실과 계정 증거

| 항목 | 확인 범위 | 판정 |
| --- | --- | --- |
| gemini-3.5-flash-lite 무료 입력·출력 | 공식 가격표 | 문서상 확인 |
| Function Calling / Structured Output | 공식 모델 명세 | 문서상 확인 |
| 프로젝트 Free Tier·billing 연결 | 로그인된 계정 정보 없음 | UNKNOWN |
| 키 유효성·API 제한·프로젝트 연결 | 인증 요청 없음 | UNKNOWN |
| 해당 계정의 모델 접근 | 인증된 모델 목록/호출 없음 | UNKNOWN |
| RPM/TPM/RPD·잔여량 | AI Studio 계정 상태 없음 | UNKNOWN |
| 실제 요청 비용 | 계정 tier 미확인 | UNKNOWN |
| 데이터 처리 동의·실행 승인 | 새 자료에 대한 승인 없음 | 미확인/미수신 |

근거: [가격](https://ai.google.dev/gemini-api/docs/pricing),
[모델](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite),
[Rate limits](https://ai.google.dev/gemini-api/docs/rate-limits),
[API Key](https://ai.google.dev/gemini-api/docs/api-key).
무료 모델의 존재나 키 환경변수 설정만으로 프로젝트 과금 안전성을 판정하지 않는다.

무료 서비스의 입력·출력은 제품 개선과 사람 검토에 사용될 수 있다.
[약관](https://ai.google.dev/gemini-api/terms)의 적용 지역별 조건을 확인해야 한다.
[오용 감시](https://ai.google.dev/gemini-api/docs/usage-policies)의 55일 보관은 해당 목적의
정책이며 무료 서비스 전체 데이터의 삭제 보장은 아니다. 비민감 Fixture만 계획한다.

## 사용자에게 필요한 비민감 확인 정보

Google AI Studio에서 같은 프로젝트를 선택하고 다음 상태만 확인한다. Key 원문, 계정 이름,
프로젝트 ID, 결제 수단, 인증 쿠키는 채팅이나 검토 파일에 넣지 않는다.

1. 확인 시각, 현재 tier, billing 연결 여부. 무료 여부가 불명확하면 UNKNOWN으로 유지.
2. 선택 모델 표시/접근 가능 여부. 계정 화면 정보와 실제 API 성공은 별도로 구분.
3. 현재 모델의 RPM/입력 TPM/RPD 및 사용량·잔여량. 화면에 없으면 UNKNOWN.
4. API Key가 같은 프로젝트에 속하고 Gemini 접근이 허용되는지. 키 유효성은 호출 전 미검증.
5. 비민감 세 Fixture에 적용되는 데이터 정책 확인 및 전송 동의.

키는 추후 실행 환경의 GEMINI_API_KEY로만 제공한다. 이번 작업은 .env, 브라우저 프로필,
gcloud Credential 파일을 탐색하지 않았으며 billing 활성화나 키 생성도 하지 않았다.
공개 문서 조회는 로그인된 계정 상태 조회를 대체하지 않는다.

## 새 요청 계획

기존 `validation_review` 생성기를 재사용하되 이전 BLOCKED JSON을 실행 승인으로 읽거나
수정하지 않았다. 새 산출물은 `artifacts/phase9b-r1-account-readiness-20261019/`에 생성한다.

- 모델: gemini-3.5-flash-lite
- 한국어 응답: streamGenerateContent?alt=sse, 최대 1회
- Structured JSON: generateContent, 최대 1회
- Function Calling 제안: generateContent, 최대 1회
- 각 출력 256토큰·30초, 전체 3회·120초·응답 196,608 bytes
- 재시도·redirect·유료 모델 전환·실제 Tool 실행·후속 Function Response 요청 없음
- UTF-8 본문과 바이트 SHA-256, 구현 해시, 계정 관측 해시, 전용 출력 경로 고정

조건 불충족으로 새 자료 역시 BLOCKED_NOT_EXECUTABLE이다. 실행 명령·APPROVED 권한을
발급하지 않았다. 계정 증거를 확보하면 새 경로에서 실행 구현·단일 시도 장부·만료와 요청별
IntegrationApproval을 고정한 실행 검토를 완성해야 한다. 이 문서나 이전 승인으로 실행하지 않는다.

## 예정된 검증과 보존

승인 후에는 HTTP 상태, Finish Reason, 응답 schema, 총/출력/thinking token, Function Call ID와
빈 인수를 확인한다. 결과 누락·UNKNOWN usage·429·Timeout·불일치 시 후속 요청을 중단한다.
키·민감 본문은 보존하지 않고 메타데이터·해시·Audit만 기록한다. 현재는 실행이 없어 해당 값들이
null/NOT_EXECUTED다. 토큰 사용량을 실측 0으로 대신 기록하지 않는다.

기존 Provider·Approval·Session·CLI 회귀와 Ruff/diff를 재검사한다. 제품 코드는 변경하지 않는다.
실제 API 성공, 계정 무료 확인, PERSONAL_E2E 검증을 주장하지 않는다.
Phase 6A는 BLOCKED / INCONCLUSIVE다.
