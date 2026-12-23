# Phase 20-A — Terminal Chat workflow

`aah` 또는 `python -m adaptive_agent_harness`의 대화형 기본 화면은 Chat Conversation이다.
모든 UI는 터미널에 표시한다. `c`로 자연어 입력, `m`으로 기존 9개 메뉴, Esc 취소,
Tab 패널 전환, PgUp/PgDn 스크롤, `/` 메뉴 검색, `p` 발표 모드, `q` 종료를 사용한다.
`--plain`, `--json`, CLI 하위 명령과 기존 `aah chat`는 유지한다.

## 연결 범위

`llm/project_chat.py`는 기존 CoreTools의 14개 Registry와 기존 TaskHistory/SQLite 위에
놓인 결정적 프런트엔드 adapter다. Provider·API·임의 Shell·모델 생성 명령을 사용하지 않는다.
분석, 요구사항, 의존성, 호스트 검사, 호환성, Harness 계획, 실행 준비, Benchmark/최적화
계획, 기존 결과/실패 조회를 자연어에서 등록된 무인자 도구로 변환한다.
파일 생성 도구를 자연어만으로 자동 선택하지 않는다. 기존 메뉴의 생성/검토 경로를 사용한다.

프로젝트 선택 후 Agent 소스는 로컬 경로 선택으로 결합한다. 제공된 드론 디렉터리는
후보로 표시하고 사용자가 선택한다. 자연어에 포함된 경로가 Tool 인자로 전달되지 않는다.
다른 소스에 결합하려면 새 프로젝트가 필요하다. 기존 소스가 바뀌면 재검토 전 호출을 차단한다.

프로젝트별 `project-chat.sqlite`은 기존 SQLiteHarnessStateStore/Audit를 재사용한다.
대화, 소스 SHA, 프로젝트 참조, 검토 SHA를 저장하고 기존 프로젝트의 Hardware/World/Harness와
증거 참조를 읽는다. 모델·World·Hardware가 미등록이면 UNKNOWN이다. Task 증거는 기존
`tui-result-<id>.json`의 SHA를 검증해 읽는다. 저장 RUNNING의 현재 생존은 UNKNOWN이고 자동 재개하지 않는다.
대화는 최근 64개, TaskHistory는 기존 256개 상한을 유지한다. 이전 증거 파일을 자동 삭제하지 않는다.

## 승인

정적 도구 묶음도 기존 Registry의 INVOKE_TOOL 검토를 사용한다. 소스·프로젝트·정책 해시,
도구 순서/선행 조건·출력·정적 비교 자원·30초 도구 Timeout·5분 만료를 표시한다.
터미널에서 표시된 정적 작업을 `YES`로 확인한 뒤 각 정확한 도구 검토에 기존
IntegrationApproval을 적용한다. 모델/대화의 “승인한다” 문장은 승인이 아니다.
확인 도중 검토·프로젝트·정책이 바뀌거나 만료되면 차단한다.

기존 Live 검토의 `approve <SHA>` 계약은 유지하되 기본 TUI가 `YES` 확인을 정확한 표시 SHA로
전달한다. 사용자는 SHA를 타이핑하지 않는다. Backend의 Revision·만료·Artifact·자원·Mount·세션
검증을 생략하지 않는다. 발표 모드와 숨겨진 콘텐츠가 있는 검토는 승인할 수 없다.
`--plain`과 기존 CLI의 승인 계약은 그대로다. Live 실행 권한은 별도 정확한 SHA 승인이다.

## 상태와 한계

Backend BLOCKED는 자식·부모 Task에도 BLOCKED로 저장하고 후속 작업을 PREDECESSOR_BLOCKED로
기록한다. 완료되지 않은 준비를 Harness 생성·Runtime·Benchmark 성공으로 표시하지 않는다.
분모가 발견 중이면 INDETERMINATE다. CPU/RAM/FPS/Latency의 새 Live 표본이 없으면 UNKNOWN이다.

현재 CoreTools의 Hardware 비교는 로컬 RESOURCE_SIMULATION이다. 이를 선택한 드론 실장치
적합성으로 승격하지 않는다. 완전한 AgentPreparation/image/Lock이 없으면 Harness가 차단된다.
Gazebo 맵 전용 자연어 도구는 Registry에 없으므로 UNKNOWN/BLOCKED로 안내하며 기존 메뉴 및
정적 World 검사 결과를 확인한다. 실행·파일 생성·모든 드론 자동 적응을 완성했다고 판정하지 않는다.

실제 드론 소스 통합 fixture와 실제 PTY 캡처는
`artifacts/phase20a-chat-first-20261102/`에 저장한다. 테스트 드라이버의 정적 승인 fixture는
사람의 Live 승인 증거가 아니다. 원본 Agent·모델·맵은 수정하지 않는다.

X86_CORE_ACCEPTED는 기존 인수 Revision의 증거로 보존한다. ARM64 DEFERRED,
Phase6A BLOCKED / INCONCLUSIVE, OPTIMIZATION_VERIFIED HOLD를 유지한다.
