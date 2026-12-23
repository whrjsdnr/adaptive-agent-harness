# Phase 8F-R4 — Personal 제품 빌드 준비

이번 단계는 오프라인 정책 분석·새 소스 Manifest·실행 계획 준비다. 실제 Docker 조회/
실행, Backend 실행, Wheel 빌드, 설치, 다운로드는 하지 않는다. R2/R3 자료는 보존한다.

## 작업별 위협 모델

| 작업 | 신뢰 근거와 위협 | 필수 경계 |
| --- | --- | --- |
| 검토된 제품 소스 Wheel 빌드 | 소유자가 검토한 정확한 소스·설정·Backend 해시. 악성/변조 Backend, 빌드 hook, 공급망, 출력 변조 위험은 남음 | 별도 build-only 승인, 네트워크 차단, 원본 읽기 전용, 비특권, 자원·시간·출력 제한, RECORD와 소스/진입점 대조 |
| 외부 Agent 소스 빌드 | 외부 입력은 신뢰하지 않음. 설정/hook/Backend를 통한 임의 코드 실행·유출·자원 고갈 가능 | 기존 엄격한 Sandbox·승인·경로·Backend allowlist. 제품 빌드 신뢰를 상속하지 않음 |
| 실제 Agent 실행 | Tool/데이터/서비스 접근, 지속 프로세스·자원·외부 효과 위험 | 기존 실행 승인·Runtime/환경/입력 해시·권한, Host FIFO 예약, 종료 확인, Receipt·Audit·복구 |

제품이라는 이름·경로 또는 PERSONAL 설정만으로 신뢰를 부여하지 않는다. 기존
SourceBuildRequest/SecureSourceBuildPlan은 승인 해시를 묶지만 제품 소유자의 신뢰 선언과
별도 가벼운 격리 예외를 표현하지 않는다. 따라서 현재 실행 경로에는 예외를 적용하지 않는다.

더 가벼운 제품 빌드 정책은 **설계 후보**로만 분리한다. 향후 검토할 제품별 계약은 승인자,
제품 ID, 소스/설정/Backend/구현/이미지 해시, 허용 PEP517 함수, 단일 실행·만료·출력 경로,
예산과 제품 외 전용 금지 조건을 포함해야 한다. 공유 namespace를 허용한다면 남는 Host
커널 경계 위험을 명시적으로 승인하고, 외부 Agent와 실제 실행에는 적용 불가능함을
테스트해야 한다. 현재 계약이 지원하지 않는 예외를 JSON flag로 만들어 실행하지 않는다.
일반 정책 기본값과 Hatchling의 separate-user-namespace 실행 검사는 그대로다.

## Python 패치 버전

pyproject는 >=3.12,<3.13이며 3.12.14와 3.12.15 모두 선언을 만족한다. 5개 Backend
Wheel의 Requires-Python도 양쪽을 배제하지 않고 Tag는 py3-none-any다. trove-classifiers는
Requires-Python을 선언하지 않았으므로 제약 부재와 실제 검증을 구분한다. 제품의
패키징 설정에는 네이티브 extension/hook 선언이 없으며 최신 src payload는 .py다.

이 근거는 **3.12.15를 새 제품 빌드 대상으로 선택할 정적 근거**다. CPython 두 릴리스의
모든 변경을 검증한 것이 아니며, 출력 byte 동일성·런타임 동작·의존성 ABI를 보장하지
않는다. 제품 런타임 의존성(예: pydantic-core)의 플랫폼/ABI는 별도 설치 검증 대상이다.
실제 Wheel은 아직 없으므로 예상 py3-none-any와 실제 WHEEL/파일명 Tag를 구분한다.

새 계획에서 target.python_version과 sandbox.python_version을 모두 3.12.15로 명시한다.
기존 3.12.14 계획·SOC 요구·실행 Runtime 해시 검증은 변경하지 않는다. Interpreter와
Docker 도구·이미지 ID·Driver·전체 실행 구현은 새 승인에 정확히 결합하고, 실제 컨테이너
버전 확인은 Backend 호출 이전에 한다. 호스트의 3.12.14는 계획 도구이며 컨테이너의
빌드 Interpreter가 아니다. 패치 버전을 자동 치환하거나 일치 검사를 제거하지 않는다.

## 최신 입력과 실행 조건

R3 Adapter를 포함한 새 소스 스냅샷을 만든다. 모든 src .py와 pyproject/README/lock/
gitignore를 상대 경로·SHA·소유권·mode와 함께 기록하고 Symlink/Hardlink·그룹/전체 쓰기
가능 파일을 거부한다. Artifact·Fixture·환경·.git·캐시는 포함하지 않는다. 원본 R2 121개
Manifest는 변경하지 않는다. 예상 payload와 aah=adaptive_agent_harness.cli:main을 고정한다.

기존 검증된 5개 Wheel만 재사용한다. 네트워크 none, UID/GID10001, read-only root/input,
cap-drop ALL, no-new-privileges, CPU1/RAM512MiB/PID16/Timeout180초/최대1회를 계획한다.
기존 Sandbox의 출력 tmpfs·로그 한도와 단일 실행/정리/실패 기록을 유지한다.

기존 고정 이미지의 Python3.12.15는 과거 증거이며 이번 단계에서 재조회하지 않는다.
별도 User Namespace는 미검증이므로 현재 검토 자료는 BLOCKED_NOT_EXECUTABLE이다.
최소 해결 조건은 승인된 경량 격리 증거 확보, 또는 별도로 검토·구현·테스트·승인된 제품
전용 정책이다. 서버급 심층 검증을 선행시킬 필요는 없지만 개인 빌드의 필수 격리와 승인은
생략할 수 없다. 제품 빌드 성공 후에만 별도 CLI 설치 검토를 생성한다.

Phase 6A는 BLOCKED / INCONCLUSIVE다. PERSONAL_E2E_VERIFIED와 SERVER_VERIFIED는
부여하지 않는다.
