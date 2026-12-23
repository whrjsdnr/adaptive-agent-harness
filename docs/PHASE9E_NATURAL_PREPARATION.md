# Phase 9E — Natural Language Preparation

판정: 제한된 Python/CPU Preparation 경로 IMPLEMENTED / OFFLINE_VERIFIED.
전체 실제 대화 검증은 PARTIAL이며 API/CONVERSATIONAL/PERSONAL_E2E_VERIFIED가 아니다.
Phase 6A BLOCKED / INCONCLUSIVE 유지. 기존 Gemini 및 14개 Tool을 유지한다.

## 계약과 호출 경로

`NaturalPreparationProposal/Response/Review` → `NaturalPreparationParser` →
기존 `InteractiveOrchestrator.structured_preparation` → 기존 Provider/Privacy/CONNECT Gate.
LLM은 allowlist 필드의 문자열 후보만 반환한다. JSON Schema와 Pydantic 양쪽 검증 후
소스·Hardware·Draft·정책 지문과 요청 해시를 연결해 기존 SQLite Session에 저장한다.
원문 요청/응답·소스·키는 저장하지 않고 구조화 후보와 사용량·해시·Audit만 저장한다.
후보는 LLM_PROPOSED/PENDING이며 Draft는 바뀌지 않는다.

별도 TOOL 확인 → `PreparationAssistant.apply_answers`가 기존 PreparationAnswer 검증으로
모든 값을 검증 → 단일 SQLite 갱신. 중간 필드 실패 시 부분 적용하지 않는다.
확인된 값은 USER_CONFIRMED/DECLARED이며 실행 Evidence가 아니다.
필수 UNKNOWN은 기존 NEEDS_INPUT에 남고 `/review`의 기존 Compatibility/Generator/Porting
검사를 통과해야 한다. `/confirm`도 Artifact 쓰기나 Runtime 실행 승인이 아니다.

CPU/RAM은 한 쌍으로 명시해야 한다. CPU 숫자, MB/GB(10진)·MiB/GiB(2진) 단위를
구분하며 기존 Host 총용량 상한 검사를 재사용한다. 총용량은 순간 가용 자원 보장이 아니다.
`2기가`처럼 단위가 모호한 구조화 응답은 거절한다. LLM의 해석 자체가 정확하다는
보장은 없으므로 원래 의도와 후보를 사람이 비교해야 한다. 누락값을 추측하지 않는다.
외부 GPU/데이터/네트워크/Tool/Credential 연결 및 모듈 진입점의 기존 제한은 유지한다.

## CLI

기존 설치 환경에서 `uv run --no-sync aah chat --project /absolute/agent --output /absolute/private-chat`.
출력 디렉터리의 기존 보안 조건과 최초 Session 생성 승인이 필요하다.

- `/preparation`: 정적 분석/질문 시작. `/answer TEXT`는 API 없는 명시적 답변이다.
- 일반 문장 또는 `/interpret CPU 두 코어, RAM 2GiB`: 검토된 Provider 설정이 있으면
  파일 전송 없이 비민감 요청과 CPU/RAM 요약을 미리 보여주고 CONNECT 승인을 요청한다.
- `/proposals`: 설정 후보·정규화 값·지문을 확인한다.
- `/accept`: 정확한 후보 해시에 대한 별도 사용자 확인으로만 Draft에 적용한다.
- `/edit`, `/dismiss`: 후보를 폐기한다. 기존 확인값은 유지한다.
- `/questions`, `/review`, `/confirm`, `/back`, `/cancel`, `/resume`, `/prepare FILE`은 유지한다.

Provider/Schema가 미설정이면 `NATURAL_PREPARATION_PROVIDER_BLOCKED`와 `/answer`를 안내한다.
429/Timeout/잘못된 JSON은 자동 재시도하지 않는다. 실패해도 확인값은 유지되며
사용량 UNKNOWN이면 다음 호출을 차단한다. 세션 재개는 확인값과 후보를 복원하지만
네트워크·파일 저장·실행 승인으로 사용하지 않는다. Draft/소스/Hardware/정책 변경은
pending 후보 확인을 차단한다. 정책 코드 변경 후에는 새 세션이 필요하다.

## Harness와 Docker Artifact

기존 7단계 Tool 순서 및 14개 Registry를 그대로 사용한다. Preparation 승인 후 기존
CoreTools/ContainerBuilder로 Dockerfile, compose.yaml, harness.yaml, 의존성/호환성/
실행 검토를 미리 확인한다. Diff·SHA-256·경로·자원·네트워크·UNKNOWN을 표시한다.
정확한 PACKAGE 승인을 받은 뒤에만 별도 출력 경로에 저장한다. 새 엔진이나 Shell Tool은 없다.
Mock E2E는 정적 Artifact 생성/저장까지 검증하며 이미지 빌드나 Agent 실행은 하지 않는다.

## OpenRouter 공식 조건과 한계 (2026-10-19 조회)

- [고정 후보 qwen/qwen3-coder:free](https://openrouter.ai/qwen/qwen3-coder:free)는
  입력/출력 무료로 표시되고 coding/function calling 용도로 소개된다.
- [Free 제한](https://openrouter.ai/docs/api/reference/limits): 20 RPM, 기본 50 RPD;
  크레딧 구매 이력 등에 따라 한도가 달라질 수 있다. 계정 잔여량은 UNKNOWN이다.
- [Structured Output](https://openrouter.ai/docs/guides/features/structured-outputs)는
  지원 모델/Endpoint만 가능하다. 이 무료 Endpoint의 계정별 지원은 미확인이다.
- [Tool Calling](https://openrouter.ai/docs/guides/features/tool-calling),
  [Streaming](https://openrouter.ai/docs/api/reference/streaming),
  [Bearer 인증](https://openrouter.ai/docs/api/reference/authentication) 계약을 재사용한다.
- [데이터 처리](https://openrouter.ai/docs/guides/privacy/data-collection)는 OpenRouter와
  upstream 정책을 구분한다. `data_collection: deny` 라우팅과 사용자 전송 검토는
  데이터 무보관 보장이 아니다. 키는 환경변수 OPENROUTER_API_KEY만 사용한다.

실행 직전 모델/가격/기능/계정 상태를 재확인해야 한다. 동적 `openrouter/free`나 다른
유료 모델로 fallback하지 않는다. 기존 Allowlist·하루/세션 예산·Timeout·응답 제한을 유지한다.
민감정보 탐지·redaction은 완전한 개인정보 식별기가 아니므로 승인 전 정확한 전송 필드를 검토한다.

## 검증과 다음 승인

`tests/unit/test_natural_preparation.py`는 Mock Provider/CLI, 다중 후보 확인,
기존 Harness Workflow, SQLite 재개, stale 지문, 변조 승인, 중복 확인, GPU·경로·권한,
모호한 단위·자원 초과·JSON·Prompt Injection·Timeout·429·UNKNOWN usage를 검증한다.
관련 Phase 9A~9D Provider/CLI 회귀와 Ruff 및 diff 검사를 함께 수행한다.
결과 로그/해시는 `artifacts/phase9e-natural-20261019/completion-report.json`에 기록한다.

`openrouter-live-review.blocked.json`은 한국어/CPU·RAM JSON/Tool 제안 각 1회,
출력 256토큰·30초·재시도 0의 **비실행 검토 자료**다. 계정 무료 조건·잔여 quota·
고정 Endpoint 기능·개인정보 전송 승인·새 CONNECT 승인이 없으므로 실행할 수 없다.
실제 API/Tool/Docker/Agent 호출 수는 0이다. Personal 실제 실행은 별도 이미지·입력·
격리·자원·실행 승인이 필요하다.

현재 작업 환경에는 `.venv/bin/aah` 설치 스크립트가 없다. 설치된 배포본의 위 명령과
현재 소스 진입점 검증을 구분한다. 패키지 설치 없이 확인한 실제 명령은 다음과 같다.

```bash
.venv/bin/python -c 'from adaptive_agent_harness.cli import main; raise SystemExit(main())' chat --help
```

동일 진입점에 `chat --project ... --output ...`를 전달할 수 있다. API는 기본 차단된다.
최종 관련 회귀: Phase 9 Provider/Preparation 146 passed + Personal CLI 41 passed,
총 187 passed / 0 failed / 0 skipped. 신규 자연어 테스트 21개 포함.
전체 테스트는 변경 모듈 우선 전략으로 실행하지 않았다. Ruff 269개 파일 형식 검사 통과.
