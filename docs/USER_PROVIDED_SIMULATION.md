# 사용자 제공 맵과 하드웨어 유사 시뮬레이션

EAHIP/AAH는 기존 Agent와 **사용자가 제공한 맵**을 연결해 Harness를 검토·적응·포팅한다. 맵 편집, 3D 모델 생성, 객체 배치, 화재·군중 시나리오 제작, 탐지 알고리즘 생성은 제공하지 않는다. 실제 드론 제어 권한도 추가하지 않는다.

## 사용자 프로젝트

사용자는 자신의 프로젝트 `maps/`에 `.sdf` 또는 `.world` 파일과 필요한 로컬 리소스를 넣는다. `maps/models/<이름>/model.config`와 해당 SDF를 제공하면 `model://<이름>`을 검사할 수 있다. 현재 model.config는 SDF 파일 하나를 명시해야 한다. 다중 버전 선택은 지원하지 않으며 오류로 보고한다.

`maps_directory(project, create=True)`와 TUI `/maps-init`은 빈 폴더만 준비한다. 월드 파일은 만들지 않는다. 조회는 폴더를 생성하지 않고 원본 파일을 변경하지 않는다. TUI 폴더 생성은 정확한 PACKAGE 검토 승인을 요구한다. 프로젝트 파일이 달라졌으면 기존 준비 지문을 재분석해야 한다.

## Adapter 계약

기존 `SimulatorAdapter`와 Porting Manager를 유지한다. `inspect_world`는 사용자 맵을 정적으로 검사하고, `prepare_world`는 기존 CompatibilityEngine과 HarnessSpecificationGenerator를 호출해 기존 ContainerHarnessSpecification·BaselinePlan을 재사용한다. Core에 Gazebo 전용 로직을 추가하지 않는다. ROS 2/PX4 Adapter도 이 공통 준비 경계를 상속한다.

`UserWorldInspection`은 선택 경로, SDF 버전, 리소스별 크기·SHA-256, 안전한 링크의 대상, 센서, Topic 선언, 플러그인 이름과 UNKNOWN을 기록한다. `UserWorldHarnessPlan`은 여기에 기존 Harness·Hardware Profile·Benchmark 설정·입력 Topic Binding과 계획 해시를 결합한다.

새 `LOAD_WORLD` 포트는 기본적으로 미지원이다. 공개 `invoke(LOAD_WORLD)`만으로 실행할 수 없다. `load_user_world`는 정확한 계획 해시에 결합한 유효한 EXECUTE 승인을 확인하고, 리소스 해시를 재검사한 뒤, 명시적으로 구현된 Adapter에만 전달한다. 계획 자체는 실행 권한이 아니다. 실제 구현은 기존 DEV_TEST Ledger·Managed 실행 승인·이미지·네트워크·정리 정책을 계속 적용해야 한다. 현재 기본 Adapter와 PX4 읽기 전용 Mock Adapter는 Gazebo를 실행하지 않는다.

맵의 읽기 전용 리소스 루트와 해시 목록은 Adapter에 전달한다. 컨테이너에 넣는 방식(COPY 기반 패키징 또는 별도 승인된 읽기 전용 Mount)은 실행 검토 대상이다. 기존 Managed Runtime의 Bind Mount 제한을 해제하지 않는다. 맵을 바꾼 뒤 이전 승인으로 실행할 수 없다.

## 검사 범위와 실패 처리

- UTF-8 XML, SDF 루트·버전, 단일 world/model 구조를 검사한다. DTD·Entity·NUL은 거부한다.
- 선택 파일, 로컬 include, model.config, model SDF, 명시된 URI·PBR 텍스처를 재귀 검사한다.
- 외부 HTTP/Fuel/file/package URI와 절대 리소스 경로를 거부한다. 자동 다운로드하지 않는다.
- 맵 루트 안의 안전한 파일 Symlink는 대상으로 해석하고 기록한다. 경로 이탈·순환 링크·하드링크를 차단한다. 검색 시 디렉터리 Symlink는 내려가지 않는다.
- XML 4MiB, 개별 Asset 64MiB, 리소스 256개/총 256MiB, include 깊이 64, XML 노드 10,000개로 제한한다.
- 입력 변경은 `WORLD_INPUT_CHANGED`, 누락·링크 순환은 `WORLD_RESOURCE_MISSING_OR_LINK_CYCLE`, 경로 이탈은 `WORLD_PATH_ESCAPE`/`WORLD_SYMLINK_ESCAPE` 등 구체적인 코드로 보고한다.

이는 libsdformat 전체 Schema 검증이나 Gazebo 로딩 성공의 증거가 아니다. 선택된 이미지의 SDF 지원 버전·플러그인 목록·Runtime Manifest 해시는 외부에서 명시적으로 제공해야 한다. 지원되지 않는 버전·플러그인은 차단한다. 런타임 선언도 실제 ABI 검증과 구분한다. DAE/OBJ/MTL/glTF의 내부 전이 참조는 현재 UNKNOWN이며 해당 맵의 포팅 계획을 차단한다.

센서의 Gazebo Topic과 Agent 입력 ROS Topic·메시지 타입은 명시적으로 연결한다. Gazebo→ROS 단방향 Binding만 제공하며 타입 호환성이 미확정이거나 센서 Topic이 없으면 계획을 차단한다. ROS Bridge 실행·DDS Discovery·메시지 수신 성공은 별도 Live 증거가 필요하다. PX4 텔레메트리는 기존 읽기 전용 Adapter와 메시지 정의 검증을 유지한다.

## 하드웨어 유사 조건

CPU/RAM은 기존 Generator의 자원·호환성 검사를 거친다. CPU affinity, PID, 네트워크 모드, Timeout은 기존 Harness/Benchmark 계약에서 표시한다. `resource_enforcement=NOT_OBSERVED`는 설정만 준비됐음을 의미한다. 실제 적용은 승인된 Runtime의 기존 policy 검증·RuntimeRecord·Receipt로 확인한다.

Docker 경로의 CPU/RAM/PID/Swap/Read-only RootFS 정책은 기존 구현을 유지한다. 이번 변경은 네트워크 대역폭·지연·손실을 구현하지 않는다. 이러한 항목은 UNSUPPORTED이며, OS/Architecture 선언은 하드웨어 에뮬레이션이 아니다. GPU/NPU, 드라이버, 실제 센서, 전력·열 특성은 UNKNOWN이다. ARM64 이미지 빌드 성공도 ARM64 장치 실행이나 성능 검증과 구분한다.

결과·Benchmark·Receipt·Audit·SQLite 저장은 기존 ROS 2/PX4 실행 경로를 재사용한다. 정적 맵 검사 성공만으로 실제 관측값이나 Live Receipt를 만들지 않는다. 사용자 Harness 변경과 최적화 채택은 기존 승인·Benchmark·Evaluator 계약을 따른다.

## TUI

- `/maps-init`: PACKAGE 검토 후 빈 maps/ 준비
- `/maps`: 현재 프로젝트의 SDF/world 후보 경로 조회
- `/world RELATIVE_PATH`: 선택 맵·센서·정적 호환성과 UNKNOWN 조회
- `/simulation-plan FILE`: 준비된 UserWorldHarnessPlan을 읽고 맵 해시를 재검사해 Hardware Profile·요청 제한·Topic Binding·포팅 상태 표시
- `/ros2-status DB_PATH`, `/px4-status DB_PATH`: 기존 실행·Benchmark·Receipt 상태 조회

이 명령은 OpenAI API·PX4·Gazebo·DDS 실행 권한을 부여하지 않는다. 실제 실행·통신·Benchmark는 새 유효한 DEV_TEST 범위와 별도 Live 증거가 필요하다.

Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.
