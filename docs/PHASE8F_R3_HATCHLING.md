# Phase 8F-R3 — Hatchling Secure Build Adapter

기존 SourceWheelBuilder → SecureSourceBuildExecutor → DockerBuildSandbox를 확장했다.
실제 Docker·Backend 코드·제품 빌드·설치는 실행하지 않았다. Fixture는 수작업 archive와
주입된 Runtime 결과이며 실제 격리 성공 증거가 아니다.

## 입력과 실행 계약

SourceBuildRequest.backend_identifier는 uv_build 또는 hatchling.build만 허용한다.
기존 uv_build 기본값과 빈 dependencies는 legacy JSON에서 생략한다. uv_build의 단일
Backend·무전이 의존성 검사는 유지한다. Hatchling은 1.27.0 및 packaging 26.3,
pathspec 0.12.1, pluggy 1.6.0, trove-classifiers 2026.9.21.13의 정확한 5개 closure를
요구한다. 각 Wheel SHA/크기/Metadata SHA는 승인된 전체 계획 해시에 결합된다.

Hatchling 입력은 원본 METADATA, Python/Tag, 활성 Marker, Extra 미선택, RECORD의
전체 파일 집합·SHA-256·크기를 검사한다. 중복·충돌·심볼릭 링크·경로 이탈·.pth·.data를
거부한다. 검증 후에만 기존 안전 staging 함수로 파일을 복사하고 읽기 전용으로 만든다.
Wheel을 스크립트로 실행하거나 pip 설치하지 않는다. 컨테이너의 -I -B -S Python에서
명시한 /backend만 추가하여 hatchling.build.build_wheel('/output')을 호출한다.
원본 프로젝트의 모듈은 import하지 않는다. Backend 자체는 신뢰되지 않은 실행 코드로
취급하므로 Sandbox 사전검사 성공과 정확한 새 실행 승인이 필요하다.

R2의 121개 파일은 변경 전에 별도 product-source 스냅샷으로 복사·해시 검증했다.
이 고정 제품 입력에는 이번 R3 Adapter 수정이 포함되지 않는다. 새 Adapter를 포함한
제품을 배포하려면 새로운 소스 Manifest와 승인이 필요하다. 원본 소유권·쓰기 권한과
dirfd 기반 Symlink/Hardlink 검사, 전체 목록/해시를 재확인한다.

## 정책과 결과 검증

기존 네트워크 none, UID/GID10001, read-only root와 입력, Capability 제거,
no-new-privileges, CPU/RAM/PID/Timeout, 전용 tmpfs 출력·정리 경로를 재사용한다.
Hatchling 경로는 목표 Python 버전을 Sandbox와 대조하고, Host와 Container의 user
namespace가 같으면 Backend를 실행하지 않는다. Runtime Receipt에도 해당 성공 항목이
명시돼야 한다. 공유 namespace Trial 예외는 새로 만들지 않았으며 기존 uv_build 경로의
역사적 격리 범위를 별도 User Namespace 검증으로 승격하지 않는다.

출력은 기존 Wheel 검사기의 이름/버전/Tag/METADATA/entry_points 검사와 원본 src 파일의
정확한 목록·해시 비교에 더해 전체 RECORD 검증을 요구한다. 예상 외 코드·Fixture·Artifact,
추가 진입점이나 aah 매핑 변경을 거부한다. 성공 시 기존 SecureBuildResult Receipt에
WheelArtifact(크기/SHA/Metadata SHA)와 artifact_path를 기록한다. 첫 실패·Timeout·OOM·
격리 실패 시 재시도 없이 실패 기록 및 기존 정리 경로를 사용한다. 정리 불명은 UNKNOWN이다.

## 실제 실행 준비 상태

CPU 1, RAM 512MiB, PID16, Timeout180초, 빌드 최대1회로 계획한다.
기존 고정 이미지의 역사적 Python 증거는 3.12.15이며 목표는 3.12.14다. 별도 User
Namespace도 미검증이므로 현재 제품 검토 자료는 BLOCKED_NOT_EXECUTABLE이다.
새 이미지 다운로드·빌드나 Runtime 교체를 자동 수행하지 않는다. 확보한 Backend를
재다운로드하지 않는다. CLI 설치 승인은 제품 Wheel의 실제 검증 이후 별도로 생성한다.

서버급 심층 검증은 DEFERRED_SERVER_VALIDATION이지만 개인 실행의 최소 격리는
필수다. Phase 6A BLOCKED / INCONCLUSIVE를 유지한다.
