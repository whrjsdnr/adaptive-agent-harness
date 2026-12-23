# Phase 9F-F — Personal Conversational Harness Integration

## 범위

기존 Interactive CLI, OpenAI Responses Adapter, NaturalPreparationParser,
PreparationAssistant, CoreTools, Analyzer, CompatibilityEngine, Generator,
PortingManager, ContainerHarnessBuilder, Approval Gate, SQLite Session을 재사용한다.
새 Runtime·Scheduler·Harness Engine은 없다. 설치된 제품 Wheel은 변경하지 않는다.

R8-R5 인사, R9-R3 Structured Output, R9-R5 Function Calling 성공은 각각의 고정
합성 요청에 한정된다. 변경된 대화형 경로의 실제 E2E 성공으로 승계하지 않는다.
이번 단계는 Mock 및 로컬 정적 Core 검증이며 실제 API/Agent/Docker 실행은 없다.

## 사용자 흐름

기존 개발 환경에서:

```bash
uv run --no-sync aah chat --project /absolute/my-agent --output /absolute/private-chat
```

1. 프로젝트·출력·SQLite 세션 범위를 확인한다. Agent는 import/실행하지 않는다.
2. 자연어 분석/하드웨어 요청은 Function Calling → 이름/Arguments 검사 → TOOL 승인 →
   정적 Core → 결과 계약/해시 검증으로 연결된다.
3. Harness 요청 또는 `/preparation`으로 Guided Preparation을 시작한다.
   `/interpret CPU 2코어, RAM 2GiB로 맞춰줘.`는 별도 CONNECT 승인 대상이다.
4. 자연어 해석에는 비민감 요청, CPU/RAM 총용량, 분석 파일 수/의존성 수만 전달한다.
   소스·파일명·경로·코드·Requirement 원문은 보내지 않는다.
5. `/proposals` → `/accept`의 정확한 TOOL 승인 후에만 Draft를 갱신한다.
   수정은 `/edit`, `/answer`, `/back`을 사용한다. 이미지 digest·entrypoint·Python·권한은
   사람이 확인하며 UNKNOWN을 추측하지 않는다.
6. `/review` → `/confirm`은 Preparation 확인이며 저장·실행 권한이 아니다.
7. `/preview`는 기존 분석 → Compatibility → Generator → Porting → Builder를 로컬에서
   재개하고 Diff·SHA·출력 경로·자원·네트워크·UNKNOWN을 보여준다. 각 Tool 승인을 유지하며
   LLM 호출과 Artifact 저장은 하지 않는다.
8. `/save`는 미리보기 지문을 재검증하고 별도 PACKAGE 승인을 요구한다. 기존 출력은
   덮어쓰지 않는다. 자연어 저장 요청도 기존 Tool Calling/PACKAGE 승인 경계를 거친다.

## 산출물

Dockerfile, compose.yaml, harness.yaml, dependency-manifest.json,
compatibility-report.json, connection-plan.json, runtime-specification.json,
approval-review.json, test-plan.json은 기존 Builder의 렌더링 결과다.
실행 검토는 REQUESTED이며 이미지 빌드·Agent 실행·최적화 권한을 주지 않는다.
Porting은 연결·의존성 선언 및 환경 계획 범위다. 의존성 설치/해결은 미검증이다.

## 승인·재개·무결성

후속 모델 요청마다 새로운 CONNECT 승인과 예산 예약이 필요하다.
Tool 결과는 Evidence 해시와 이름을 검사하고 allowlist 요약만 전송한다.
LLM은 승인·파일 경로·정책을 발급할 수 없다. 범용 Shell Tool은 없다.
Host 총 CPU/RAM·OS·아키텍처·GPU 상태를 로컬에서 재조회하여 변경 시 차단한다.
순간 가용 RAM 변동과 실행 성능 보장을 혼동하지 않는다.

SQLite는 구조화 설정·계획/결과 해시·승인 참조·Audit를 보존하며 원문 대화와 키는 저장하지 않는다.
재개 시 소스·설정·정책 지문을 재검증한다. Preparation은 다시 확인하고,
미리보기 권한은 메모리에만 있으므로 재개 후 새 미리보기와 저장 승인이 필요하다.
정책 구현 변경으로 과거 세션과 맞지 않으면 새 세션을 사용한다.
실패한 저장의 durable intent는 자동 재실행되지 않는다.

## 다음 실제 Personal E2E

기존 고정 요청 승인은 재사용할 수 없다. 현재 구현·정책·Agent 소스·출력·세션 경로·
확정 Preparation과 비민감 전송 범위를 고정해야 한다. 동적인 후속 요청은 각 실제 요청
본문을 표시하고 별도 CONNECT 승인을 받아야 한다. Personal 비용 부담은 해당 요청
범위로 제한하며 Managed/Production 정책은 유지한다. API·Tool·저장 승인을 구분하고
요청/토큰/시간 예산을 명시한다. 이미지 빌드·Agent 실행은 별도 승인 및 격리 확인 대상이다.
Phase 6A BLOCKED / INCONCLUSIVE 유지.
