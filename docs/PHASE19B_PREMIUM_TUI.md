# Phase 19-B — AAH Control Center

모든 UI는 터미널 내부에 표시한다. 웹 서버·브라우저·별도 GUI를 사용하지 않는다.
기존 ProjectConsole의 9개 메뉴·입력 폼·Backend dispatcher·정확 SHA 승인 흐름에
전체화면 표시 adapter를 추가했다. 기존 프레임워크는 외부 패키지 없는 Python 표준
라이브러리였으므로 POSIX termios/ANSI truecolor 방식으로 확장했다. 패키지 설치는 없다.

```text
aah
python -m adaptive_agent_harness
aah tui --state /absolute/project/state.sqlite
aah tui --state /absolute/project/state.sqlite --presentation
aah tui --plain
```

기존 CLI/JSON과 `aah chat`은 유지한다. 비대화형 환경은 기존 CLI 또는
`aah tui --state PATH --json`을 사용한다. `--plain`은 기존 줄 단위 터미널 폼이다.
Presentation 모드는 전체화면에서 지원하며 `--plain --presentation` 조합은 거부한다.

## 디자인·레이아웃

| 역할 | 색상 |
|---|---|
| Background | #0B1220 |
| Panel | #172438 |
| Border | #28364B |
| Primary | #52E0BD |
| Text | #F1F5F9 |
| Secondary | #9FB1C8 |
| Warning | #F0B45A |
| Error | #F07878 |

Header는 AAH Control Center·프로젝트·checkpoint 상태를 표시한다. 넓은 터미널은
왼쪽 9개 Sidebar, 중앙 작업/검토, 오른쪽 Activity/Task Tree로 구성한다. 112셀보다
좁으면 단일 컬럼과 하단 Activity로 전환한다. Footer에는 키보드 조작을 표시한다.
물리적 마지막 열에 쓰지 않아 terminal auto-wrap/화면 스크롤을 방지한다.

한글/CJK와 결합 문자의 셀 너비를 고려한다. 긴 값은 상세 영역에서 줄바꿈하고 스크롤한다.
Sidebar는 짧은 이름을 사용하고 중앙에는 전체 제목을 표시한다. 과도한 ASCII 테두리 대신
배경 패널·여백·한 줄 구분선을 사용한다. 같은 화면은 다시 전송하지 않아 idle repaint를 줄인다.

초기 Overview는 Project/Agent/Harness/Runtime, target resource 선언, 최근 checkpoint를
요약한다. Projects, Agent & Harness, Hardware, Adaptation, Runtime, Benchmark, Activity,
Evidence, Security 화면은 실제 프로젝트 저장 상태를 사용한다. 정적 패키지는 STATIC,
실시간 자료가 없는 Runtime/Gazebo/ROS/CPU/RAM/FPS/Latency는 UNKNOWN이다. 측정된 Benchmark
checkpoint를 열기 전에는 P50/P95/Throughput도 UNKNOWN이다. 최적화 HOLD는 유지한다.
PPT 자동 자산 생성은 Coming Soon이다. 기존 증거 참조를 새 캡처나 실행 성공으로 표시하지 않는다.

## 키보드

| 키 | 메뉴/화면 동작 |
|---|---|
| ↑↓ | Sidebar/메뉴 이동; 선택된 Content/Activity 패널 스크롤 |
| Enter | 선택; 입력 완료. 승인 화면에서 빈 입력은 거부 |
| Esc | 도움말 닫기, 이전 메뉴, 폼 취소, 검색 해제 |
| Tab / Shift-Tab | Sidebar → Content → Activity 포커스 전환 |
| / | 현재 메뉴 검색; 한국어와 화면의 영어 메뉴 이름 지원 |
| ? | 도움말 |
| q | 메뉴에서 종료 |
| 1–9 / 0 | 항목 선택 후 Enter / 이전 메뉴 |
| PgUp / PgDn | 긴 상세/검토 스크롤, 메뉴 페이지 이동 |
| p | 메뉴에서 Presentation 모드 전환 |
| r | 프로젝트 checkpoint 명시적 재조회 |

입력 폼의 q·/·p는 일반 문자다. 좌우/Home/End/Backspace/Delete/Ctrl-U로 편집한다.
bracketed paste의 개행은 입력 완료로 처리하지 않으며 메뉴에서는 붙여넣기가 작업을 실행하지 않는다.
검색 결과가 없으면 명시적으로 표시한다. Ctrl-C는 입력/작업 중단이며 자원 반환 성공으로
추정하지 않는다. EOF·종료·SIGTERM 경로에서 터미널 설정·커서·alternate screen을 복원한다.

## Task·승인·발표

기존 TaskHistory/SQLite를 읽어 부모·자식·저장된 상태·진행량·오류를 표시한다. 분모가 불확정이면
Indeterminate이며 퍼센트나 가짜 spinner를 만들지 않는다. 완료 조건은 Activity 상세 화면에서
확인한다. 저장된 RUNNING은 현재 생존 증거가 아니며 자동 resume/실행/예산 초기화는 없다.

승인 입력은 전체 폭 모달로 표시한다. 80셀 터미널에서도 정확한 64자리 검토 SHA를 한 줄로
확인할 수 있다. 목적·범위·명령·자원·시간·다운로드/설치·보호 조건을 스크롤해 확인하고
`approve <정확한 SHA>`를 입력해야 기존 승인 API가 호출된다. 기본 Enter는 거부이며 검토
변경·만료·다른 Harness 차단과 유효 세션·Revision·권한 경계는 그대로다.

Presentation 모드는 경로·이메일·토큰·민감 값과 폼 입력을 마스킹한다. 정확한 검토 내용을
볼 수 없는 Presentation/숨겨진 콘텐츠 상태에서는 승인을 거부한다. 승인하려면 일반 모드에서
검토를 다시 열어야 한다. 녹화/캡처는 처음부터 `--presentation`으로 시작한다. 이 모드는 새 Live
성공을 만들어내지 않으며 기존 로그/Receipt를 수정하지 않는다.

## 터미널 검증

`scripts.validate_premium_terminal`은 실제 POSIX PTY에서 고정된 TUI 명령만 실행하고 셀 캡처와
ANSI transcript, SHA, PID, 종료 코드, termios/커서/alternate-screen 복원을 보존한다.

```text
python -m scripts.validate_premium_terminal --output NEW_DIRECTORY --state EXISTING_STATE
python -m scripts.validate_premium_terminal --only-actions --output ANOTHER_NEW_DIRECTORY --state EXISTING_STATE
```

192×54, 136×38, 120×35, 80×24 셀을 검증한다. 앞의 두 PTY는 각각 1920×1080/1366×768 픽셀
메타데이터도 제공하지만 실제 WSLg 창의 폰트·픽셀 크기 증거는 아니다. 이 환경에는 별도 WSLg
터미널 에뮬레이터/픽셀 캡처 도구가 없어 물리 창 픽셀 검증은 UNKNOWN으로 남긴다. 실제 terminal
셀 렌더링·키보드·리사이즈는 검증하며 웹/이미지로 대체하지 않는다.

Approval capture probe는 **승인 거부 전용 inert UI Fixture**다. 실제 실행 검토나 승인이 아니며
Backend dispatch가 없다. 실제 Docker·Gazebo·QEMU·Agent Live는 새 정확 SHA와 유효 세션이 필요하다.
Backend·Controller·Scheduler·Generator·Resolver·Porting Manager는 이번 단계에서 변경하지 않는다.
기존 X86_CORE_ACCEPTED 증거, Phase6A BLOCKED/INCONCLUSIVE, 최적화 HOLD를 보존하고 ARM64는 DEFERRED다.
