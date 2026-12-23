# Phase 9F-E — Installed CLI and OpenRouter readiness

판정: OFFLINE_VERIFIED / Live BLOCKED_NOT_EXECUTABLE. API_VERIFIED가 아니다.
R8 PERSONAL_INSTALL_VERIFIED는 설치/Import/Help 범위로 유지한다.
Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.

## 설치된 기능과 소스 차이

R8 venv의 adaptive-agent-harness 0.1.0.dev0 Python 모듈 130개는 검증된
제품 Wheel의 바이트와 모두 일치한다. Interactive Chat, OpenRouter Adapter,
NaturalPreparationParser, Tool Calling, Guided Preparation, Harness Planning,
Docker Preview, SQLite Session Recovery의 구현 파일은 현재 소스와도 일치한다.
이는 기능 포함 증거이며 실제 API 동작의 증거가 아니다.

전체 제품에는 변경된 기존 모듈 8개와 소스 전용 신규 모듈 7개가 있다.
차이는 secure/offline build, installation, readiness 및 Personal installer 계층이다.
정확한 파일별 해시는 `installed-comparison.json`에 있다. 이번 대화형 기능을
추가하기 위한 재빌드는 필요하지 않지만 최신 설치/빌드 수정 전체를 배포하려면
새 Manifest·Wheel 빌드·승인 검증이 필요하다. 기존 venv는 수정하지 않는다.

설치된 Console Script:
`artifacts/phase9f-d-r7-symlink-20261019/personal-target/venv/bin/aah`

R8에서 `--help`, `chat --help`, `doctor --help`를 검증했다. 이번에는 재실행하지 않았다.
향후 `aah chat --project /absolute/agent --output /absolute/private-output`는 기존
세션 생성 승인과 Provider 설정/전송 검토가 필요하다. 명령 실행만으로 API를 승인하지 않는다.

## 공식 조건 확인 (2026-10-19 문서 조회)

- [고정 모델 페이지](https://openrouter.ai/qwen/qwen3-coder:free)는
  `qwen/qwen3-coder:free`의 입력/출력 토큰 가격 0, context 1,048,576과
  function calling 용도를 표시한다. 현재 계정에서 사용 가능한 Endpoint는 UNKNOWN이다.
- [가격표](https://openrouter.ai/pricing)는 무료 20 RPM/50 RPD, 누적 $10 구매 시
  1,000 RPD를 안내한다. 구매는 수행하지 않는다. 실패도 한도에 포함된다.
- [한도 문서](https://openrouter.ai/docs/api_reference/limits)의
  `GET /api/v1/key`는 is_free_tier, limit_remaining 및 free_model_daily_requests
  (used/limit/remaining)를 제공한다. 일일 quota와 달러 예산은 서로 다른 값이며,
  null/누락을 무료 여유량으로 해석하지 않는다. is_free_tier만으로 모델 접근을 확정하지 않는다.
- [Structured Output](https://openrouter.ai/docs/guides/features/structured-outputs)은
  Endpoint별 지원이다. 공개 페이지에서 이 무료 Endpoint의 JSON Schema 지원은 확인되지
  않아 UNKNOWN이다. Streaming 프로토콜과 모델별 성공 검증도 구분한다.
- [데이터 정책](https://openrouter.ai/docs/guides/privacy/data-collection)은 prompt 보관
  opt-in과 요청 메타데이터 보관을 구분한다. upstream 정책도 별도 확인이 필요하다.
  Free 가격표의 data-policy routing 미지원과 `data_collection=deny` 조건의 실제 호환성은
  미확인이다. 실패 시 해당 필터를 자동 제거하지 않는다.

공식 웹 문서만 조회했다. 모델 카탈로그 API·키 조회 API·추론 API 호출은 0회다.
모델 페이지 노출은 현재 계정 접근·잔여 quota·실제 요청 비용의 증거가 아니다.
다른 모델/동적 openrouter/free로 전환하지 않는다.

## Adapter와 계정 확인 경계

기존 Adapter의 POST chat/completions, Bearer 환경변수 인증, tool call ID,
strict json_schema, SSE/usage/error 처리 경로를 유지했다. 공식 계약과 대조한 범위에서
수정이 필요한 불일치는 확인하지 않았다. require_parameters=true,
allow_fallbacks=false, prompt/completion max_price=0, data_collection=deny 유지.
JSON·tool 응답은 검증 전 신뢰하지 않는다. 키 원문과 계정 식별정보는 저장하지 않는다.

`account-readiness-review.json`은 GET /api/v1/key 1회/30초/64KiB의 별도 검토다.
인증 키는 환경변수 참조만 있고 값은 없다. 응답 원문 대신 허용 필드만 보존하며,
별도 승인 및 제한된 전송 실행 경로 검토 전에는 실행하지 않는다.
키 존재 여부는 로컬 bool만 기록했다. 실제 계정 상태·모델 접근·비용은 UNKNOWN이다.

## Mock 통합

기존 자연어 E2E를 parameterize해 사용자 요청
“내 Agent를 분석하고 CPU 2코어, RAM 2GiB에 맞는 Harness를 설계해줘.”를 추가했다.
Mock 구조화 후보 → Draft 무변경/PENDING → 별도 확인 → 필수 질문 → Preparation 검증 →
Compatibility/Generator/Porting → Docker Artifact 검토 및 별도 저장 승인 흐름이다.
이미지/진입점 등 나머지 필수 값은 명시적 Fixture 답변이며 자연어에서 추정하지 않는다.
기존 SQLite 재개·지문 변경·예산·Prompt Injection·승인 우회 테스트를 함께 실행했다.

134 passed. 신규 parameter case 1개. 초기 수집 오류(pytest 예약 이름 request)는
user_text로 수정 후 재검증했으며 초기 실패 로그도 보존했다.
소스 테스트 결과를 설치된 venv에서 실행한 결과로 표시하지 않는다.

## 새 Live 검토

`artifacts/phase9f-e-openrouter-20261019/openrouter-live-review.blocked.json`

기존 승인을 재사용하지 않고 현재 RESTProvider.review로 요청을 새로 생성했다.
한국어/CPU·RAM JSON/읽기 전용 Tool 제안 각 1회, 256 output tokens/30초,
총 3회/768 output tokens/90초이며 정확한 UTF-8 본문·해시·구현 해시를 포함한다.
실제 Tool 실행·파일 전송·자동 재시도·유료 fallback은 없다. 입력 토큰 수는 UNKNOWN,
요청/응답 byte와 기존 세션 토큰 예산은 검토 자료에 고정한다.

계정 quota·무료 Endpoint 기능·Privacy 조건·새 CONNECT 승인이 없으므로
BLOCKED_NOT_EXECUTABLE다. command=null이며 실행 승인으로 사용할 수 없다.
조건 확인 후 설정/본문/비용·모델 근거를 다시 결합한 새 정확한 실행 승인이 필요하다.
