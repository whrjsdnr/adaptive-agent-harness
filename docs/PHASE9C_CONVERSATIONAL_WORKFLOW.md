# Phase 9C — Conversational Harness Development

## 범위와 검증

기존 CoreTools 14개, InteractiveOrchestrator, AgentPreparation, Analyzer, Hardware Profiler,
Compatibility Engine, Harness Generator, PortingManager, ContainerHarnessBuilder, Approval,
SQLite Session을 재사용한다. Provider는 테스트에서만 scripted Mock이다. 실제 Core의 정적
분석·패키지 생성·SQLite는 실행하지만 Agent/API/Docker는 실행하지 않는다.
Mock 결과는 실제 API 또는 Agent 실행 증거가 아니다. Phase 6A BLOCKED / INCONCLUSIVE 유지.

## 자연어 흐름

`aah chat --project /absolute/my-agent --output /absolute/private-chat` 또는 TTY의 `aah`를 사용한다.
기존 CLI 설치 환경에서 `uv run --no-sync`를 앞에 붙일 수 있다. 설치를 수행하지 않는다.
자연어 요청의 Tool Calling 순서는 다음과 같다.

1. inspect_hardware
2. analyze_agent
3. inspect_requirements
4. compare_compatibility
5. generate_harness_plan
6. plan_container: 텍스트 Diff, 파일별 SHA-256과 크기, 경로, 자원, argv, 네트워크, UNKNOWN 검토
7. generate_docker_artifacts: 별도 PACKAGE 승인 후 새 디렉터리에만 저장

설계/미리보기/저장은 선행 단계의 성공 결과가 있어야 한다. 독립 읽기 전용 조회는 순서를
강요하지 않는다. `/tool NAME`은 기존 수동 승인 API를 유지한다. 각 Tool의 입력은 빈 객체만
허용하며 모델이 경로·권한·명령을 선택하지 못한다. 반환 ToolResult의 스키마, Tool 이름,
Evidence 해시를 재검증한다. BLOCKED는 후속 실행으로 진행하지 않는다.

자연어 한 번으로 여러 Tool을 제안할 수 있지만 각 호출과 파일 저장은 별도 승인이다.
명시적 CONNECT 승인 없이 실제 Provider에 요청하지 않는다. 모델 응답은 권한이 아니다.
기본 Tool 호출 한도와 세션 시간·토큰·요청 예산을 그대로 사용한다. Tool deadline 30초,
오류 시 중단, 무한 재시도 없음. Linux signal deadline 미지원 환경은 차단한다.

## 준비값 확인 UX

`/preparation`은 파일을 쓰지 않고 현재 소스 파일 해시, 정적 진입점 후보, 선언 의존성과
필수 사용자 확인 목록을 보여준다. 정적 후보는 실제 실행 명령 또는 설치 결과가 아니다.
소스 파일 목록은 자동으로 채우므로 사용자가 파일마다 해시를 작성할 필요가 없다.

이미지 digest, argv, CPU/RAM 예산, 네트워크, Credential 요구, 설치 모드, read-only root
호환성은 사용자가 확인해야 한다. 임의 기본값으로 실행 준비 완료를 주장하지 않는다.
미확인 값이 있으면 Harness 생성은 BLOCKED로 멈춘다.

`/prepare /absolute/preparation.json`은 기존 AgentPreparation JSON을 검증하고, 확인된
설정·소스·정책·Target 지문을 보여준 후 별도 로컬 승인을 받는다. 기존 JSON 계약을 바꾸지
않으며 자유 형식 LLM JSON을 자동 채택하지 않는다. source_files는 생략 가능하다.
승인 후 Session binding을 바꾸되 이전 요청 예산과 Audit를 보존하고 설계 순서를 다시 시작한다.
재개 시 동일 `--preparation`과 프로젝트/설정/출력 지문이 필요하다. 이전 승인은 재사용하지 않는다.

이미지/자원 등 필수 필드의 대화형 문답 입력기는 아직 없으며 이 값은 기존 JSON으로 확인한다.
외부 연결, Credential, 설치가 필요한 Agent는 기존 Porting/설치 검토가 추가로 필요하다.

## 산출물과 보안

Builder의 Dockerfile, compose.yaml, harness.yaml, manifest.json과 하위 `harness/`의
의존성/호환성/연결/Runtime 명세, approval-review.json, test-plan.json을 사용한다.
임의 Dockerfile 텍스트를 실행하지 않는다. Preview는 메모리에서만 생성한다. 소스 복사본은
Diff에 원문 대신 해시로 표시하고, 생성 텍스트만 로컬 검토한다. LLM에는 전체 원문 대신
허용된 최소 요약만 반환한다.

실행 직전 소스와 요구사항, 현재 계획 객체의 Host/Target/준비값 및 구현 정책 지문을 재확인한다.
실시간 자원 가용량이나 실제 격리 성공을 여기서 보장하지 않는다. 이미지 빌드·Agent 실행·
User Namespace·실측 성능은 별도 검증 대상으로 유지한다. 승인 후 출력 경로 충돌·소스 변경·
정책 변경·Evidence 변조·만료 승인에는 저장하지 않는다. 기존 write_package 경로 검증을 재사용한다.

SQLite에는 승인·Tool intent/result 해시와 Artifact 참조만 저장한다. 모델/도구 실패 시
기존 파일은 보존하고 새 승인 없이 재실행하지 않는다. BLOCKED 결과를 성공한 단계로 복원하지
않으며, 설정 변경 OPEN 이후의 성공 단계만 순서 근거로 사용한다.

## 후속 실제 검증

`artifacts/phase9c-conversational-20261019/next-live-review.blocked.json`은 실행 권한이 없는
BLOCKED 검토 자료다. OpenRouter 계정·고정 모델·무료 quota·JSON/개인정보 조건은 Phase 9B-R2의
미확인 항목을 유지한다. 실제 사용자 프로젝트·이미지·Runtime·입력·예산이 확정되면 새로운
API 및 Personal E2E 승인을 각각 생성해야 한다. 기존 Gemini/OpenRouter/Phase 8 승인은 재사용하지 않는다.
