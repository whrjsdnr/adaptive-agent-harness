# Phase 19 — 프로젝트 중심 통합 TUI

대화형 터미널에서 `aah` 또는 `python -m adaptive_agent_harness`를 실행한다.
기존 경량 터미널 UI에 숫자 메뉴·입력 폼을 연결했으며 별도 TUI 패키지나 LLM/API는
필요하지 않다. 기존 고급 콘솔은 `aah chat`, 모든 기존 CLI 하위 명령은 그대로 유지한다.

[Phase 19-B](PHASE19B_PREMIUM_TUI.md)부터 기본 화면은 터미널 전용 Control Center다.
Sidebar·반응형 패널·키보드 탐색·Presentation 모드를 제공하며 기존 줄 단위 화면은
`aah tui --plain`으로 유지한다. Backend와 아래 워크플로·승인 경계는 그대로다.

`aah tui --state /absolute/project/state.sqlite`로 프로젝트를 바로 열 수 있다.
비대화형 환경에서는 기존 CLI/JSON을 사용한다. `aah tui --json`은 기능 목록,
`aah tui --state PATH --json`은 프로젝트·작업 checkpoint를 읽기 전용으로 조회한다.
인자 없는 pipe 실행은 메뉴나 입력 대기를 시작하지 않는다.

## 시작 순서

1. 프로젝트 생성: AAH 저장소 경로와 프로젝트명을 입력한다. 기존 onboarding Backend가
   `artifacts/tui-<name>-<id>/state.sqlite`을 생성한다. 기존 프로젝트는 목록 또는 경로로 선택한다.
2. Agent 등록: 소스 경로를 지정한다. 기존 `src/main.py`, `main.py`, `app.py`,
   `__main__.py`에서 진입점 후보를 제안하며 사용자가 확인·수정한다. Python 실행 인자와
   정확한 Runtime 이미지 선언을 입력한다. 후보 탐지는 실행·이미지 존재 검증이 아니다.
   이미지가 미정이면 Agent 메뉴의 소스·Requirement 분석만 먼저 수행할 수 있다.
3. Hardware 등록: 실제 제공된 Architecture·CPU·RAM·OS를 입력한다. 호스트 사양을
   드론 사양으로 자동 사용하지 않는다. Storage/GPU/NPU/ROS/DDS/전력 등은 추가 입력으로
   기록하며 생략된 필드는 UNKNOWN이다.
4. 추가 입력: Agent 등록 폼의 resource file에 모델·설정 파일을 명시한다. 여러 파일은
   `;`로 구분한다. input/output transport·Schema·Topic·FPS·해상도는 Agent/Sensor 메뉴에서
   선언한다. World 선택은 검증할 Runtime capability checkpoint와 함께 수행한다.
5. Harness의 오프라인 자동 준비는 등록·요구사항·6차원 Compatibility·Harness 생성·
   Dependency/Porting 계획을 기존 dispatcher로 순서대로 호출한다. 필수 불일치는 기존
   Backend가 차단한다. UNKNOWN은 실행 적합성 PASS가 아니며 생성 패키지도 정적 결과다.
6. 실행·시뮬레이션 메뉴에서 검토를 준비하고 명시 승인 후에만 실행한다. Benchmark 메뉴는
   기존 ABBA 조회·검토 준비·승인 파일 기반 실행, 최적화 결과 조회를 연결한다.

## 기존 Backend 연결

| 메뉴 | Backend / 범위 |
|---|---|
| 프로젝트 | user_incubation create/load + 기존 SQLite |
| Agent | onboarding dispatcher / AgentAnalyzer / Requirement 분석 |
| Hardware | HardwareRegistration / Sensor 계약 |
| Harness·적응 | Compatibility / Generator / Resolver / CandidatePlanner / PortingManager |
| 실행 | 기존 simulation prepare/run 및 platform run/cancel / Scheduler·Controller |
| Benchmark·최적화 | 기존 simulation benchmark prepare/run / paired checkpoint / optimization 조회 |
| 현황·로그 | task checkpoint / CLI status, runtime, audit 읽기 전용 조회 |
| 결과·증거 | project history / 파일 SHA / 실행 ID와 외부 증거 참조 |
| 설정·보안 | 기존 personal init / doctor (외부 probe 없음) / 승인 정책 |

## 승인과 Lifecycle

TUI는 승인 SHA를 자동 입력하거나 과거 승인을 승계하지 않는다. Platform 실행은 검토
파일 전체(민감 정보 제외)·정확한 파일 SHA·명령·자원·Mount·Network·Timeout·보호 조건을
표시한다. `approve <정확한 SHA>`를 입력해야 기존 trusted CLI의 승인 API로 전달한다.
Enter·다른 문자열은 거부다. 만료·다른 Harness·확인 중 파일 변경은 차단한다.

Standalone·Benchmark·Stop은 해당 Backend가 요구하는 별도 유효 승인 파일도 필요하다.
새로운 임의 bundle/스크립트 실행은 지원하지 않는다. 실패·HALTED·소진 예산은 원래
Backend가 유지한다. TUI 취소/종료를 자원 반환·Cleanup 성공 증거로 기록하지 않는다.
중단된 작업은 자동 재실행하지 않고 새 명시적 작업으로 복구한다.

프로젝트의 ARM64 실행은 DEFERRED다. x86 핵심 인수는 기존 승인 Revision의 증거로 보존하며
새 TUI의 Runtime 성공으로 승계하지 않는다. Phase6A BLOCKED/INCONCLUSIVE와 최적화 HOLD를 유지한다.

## 작업 진행률·저장·복원

기존 `SQLiteHarnessStateStore`에 `TUI_TASKS_V1` discriminator를 추가했다. 프로젝트별
`tui-tasks.sqlite`에 부모/자식 ID·상태·UTC 시각·완료 조건·실제 완료 단위·오류·증거 경로와
SHA를 저장하고 기존 checkpoint/Audit 해시 체인을 사용한다. 기존 프로젝트 DB 스키마나
과거 checkpoint는 변환하지 않는다. 초기 조회로 새 DB를 만들지 않는다.

분모를 발견 중인 작업은 INDETERMINATE다. 자식 추가 시 현재 leaf 수로 다시 계산한다.
자식이 미완료이면 부모 완료를 거부한다. 실패는 완료 단위로 계산하지 않는다. 재시작 후
저장된 RUNNING은 recorded_status일 뿐 현재 생존은 UNKNOWN이고 자동 resume하지 않는다.
작업 시작/완료 저장 사이에 crash가 발생하면 Backend의 실제 Receipt/Audit를 별도로 확인해야 한다.
TUI의 작업 완료는 Backend 호출/증거 기록 완료이며 Agent E2E VERIFIED를 의미하지 않는다.

## 모니터링·발표 증거

Platform 실행의 기존 poll 루프에서 0.5초 이상 간격으로 실제 Scheduler 상태·예약 보유
여부를 표시한다. 새 Runtime 계측기를 만들지 않으며 제공되지 않은 CPU/RAM/FPS/Latency와
Cleanup은 UNKNOWN이다. 실행 이력 조회는 저장된 checkpoint다. writer BUSY를 현재 실행
상태로 추정하거나 DB를 resume해서 조회하지 않는다. 동기 실행 중에는 별도 명령 입력을
받지 않으며 새 Stop 요청은 기존 Stop 경로와 정확한 종료 승인을 사용한다.

작업별 결과 JSON은 Task ID와 SHA에 연결된다. 외부 이미지·로그·그래프는 원본 Run ID·경로·
SHA를 참조로 기록하며 테스트·라이브 성공 증거로 자동 승격하지 않는다. 증거 조회 시 파일 SHA를
재검증한다. Gazebo 화면·새 Agent 입출력·새 Benchmark 그래프는 실제 승인 Live 없이는
생성/검증했다고 표시하지 않는다. 터미널 제어 문자와 비밀값은 출력에서 필터링한다.

## 검증 범위

기본 회귀는 기존 CLI·정적 Agent 등록·Hardware 입력·Harness 생성·Compatibility 차단·
부모/자식 진행률·실패 복원·SQLite·승인 거부/변조/만료·비대화형 환경을 검증한다.
PTY 메뉴 검증과 별도 프로세스 readonly SQLite 복원은 별도 산출물로 보존한다.
실제 Docker/Gazebo/QEMU/Agent와 실장치 Live는 신규 정확한 검토 SHA 승인 전에는 실행하지 않는다.

## Phase 22 사용자 Workspace 연결

대화형 `aah`는 현재 폴더와 editable Source의 프로젝트 저장소에서 기존 프로젝트를
찾는다. 프로젝트 메뉴에서 선택하면 사용자 설정 디렉터리에 새 선택 참조를 추가하고,
다음 새 터미널에서도 같은 프로젝트를 읽는다. 원본 SQLite를 사용자 폴더로 복사하거나
조회 때문에 복구하지 않는다. 저장된 참조가 없거나 읽을 수 없으면 선택 화면을 제공한다.
비대화형 CLI 및 명시적인 `--state` 사용은 유지한다.

결과·증거의 연결된 증거 메뉴는 정확한 SHA로 연결한 기존 Campaign DB·Harness 사양·
Agent Binding·실패 Runtime 결과를 읽기 전용으로 검증한다. Campaign의 오프라인 채택은
Live 성공이 아니다. 저장된 정적 사양은 `Saved specification · REVIEW_REQUIRED`로 표시하며,
현재 프로젝트에 활성 Harness가 있다는 의미가 아니다. 과거 작업 이력은 보존하고 최신
부모 작업부터 자식 순서를 유지해 표시한다. 현재 프로세스 관측이 없으면 liveness는 UNKNOWN이다.

World 선택은 기존 maps Backend를 사용한다. 맵이나 활성 Harness가 없으면 실제 차단 원인을
표시하며 내부 SQLite 경로를 입력하도록 요구하기 전에 중단한다. Gazebo·Loader·추론의
실행 가능성은 별도 검토 대상이다. 실제 사용자 진입점의 PTY 검증은
`artifacts/phase22-user-tui-audit/`에 보존한다.

Phase 23의 Harness 메뉴에는 기존 Evaluator가 채택한 후보 선택을 연결했다. 연결된 원본
Campaign DB의 SHA·Audit·Agent Source와 기존 Pareto 판정을 재검증한 후보만 제공한다.
선택 결과는 기존 Task/Evidence 저장소에 기록하며 활성 Harness나 실행 권한으로 등록하지
않는다. 후보들을 합성하거나 새 최적 후보를 임의 선정하지 않는다. Baseline/Adapted 쌍과
변경 내용은 조회할 수 있지만, 오프라인 Fixture 결과의 자원 예산은 실제 모델 예산이 아니다.

Phase 23-R1의 기존 Gazebo 진단은 실패한 원본 변환의 변경·공급자 기록을 진단용 단순화
맵과 분리해 보존한다. Plugin 빌드 후보에는 실제 CMake/C++ 파일 해시와 선언된 패키지를
기록하지만 컴파일·ABI 성공·Scene 동등성은 부여하지 않는다. 준비 증거는 기존 프로젝트의
연결된 증거 메뉴와 Task Tree에서 조회하며 실제 Simulation은 기존 승인 경계를 따른다.

R1 후속 복구에서 진단용 PBR 제외를 특정 모델명이 아닌 안전한 로컬 `model://` 자산
조건에 결합했다. 외부 URL·경로 이탈 참조가 있는 재질을 제거해 오류를 숨기지 않는다.
이 진단 후보는 원본과 동등하지 않으며, 변경된 후보를 과거 Scene/Runtime 승인으로 실행할
수 없다. 원본 World·기본 용량 한도는 유지하고 구현 변경 후 실행 검토를 새 SHA로 결합한다.
