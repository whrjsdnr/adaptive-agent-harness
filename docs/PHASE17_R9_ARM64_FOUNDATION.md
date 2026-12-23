# Phase17-R9 ARM64 Execution Foundation

기존 PortingManager와 ARM64 readiness에 오프라인 Base 후보 검증과 실행 기반 준비를
연결한다. 새 Runner나 승인 시스템을 구현하지 않는다. R8 Lock·ZIP6개·원본1298파일과
R6C Wheel9개/Audit·Receipt·SQLite 증거를 읽기 전용으로 재사용한다.

## Base 후보와 신뢰 경계

Phase12의 고정 Receipt에 결합된 Python ARM64 취득 검토 및 정적 계획을 재사용한다.
공식 ROS Jazzy ARM64 후보도 과거 메타데이터로 보존한다. 저장된 Digest/크기/플랫폼과
Config+Layer 합계를 검증하지만 원본 registry Manifest 바이트가 없으면 그 Digest를
새로 검증했다고 표시하지 않는다. 과거 승인 상태·만료는 새 실행 권한이 아니다.
새 요청은 하지 않는다. Tag는 관측 당시 정보이며 현재 최신성이나 가용성을 보증하지 않는다.

## 명시적 QEMU와 Mount

서명 APT 메타데이터의 host-amd64 qemu-user-static DEB를 후보로 유지한다.
설치 스크립트나 전역 binfmt 등록 대신 검증한 바이너리만 격리 추출하는 방식을 제안한다.
실물 DEB·실행 파일 SHA·정적 링크·host ELF는 확보 전 UNKNOWN이다.
명시적 QEMU 한 번으로 foreign subprocess 전체가 자동 실행된다고 가정하지 않는다.
기존 Harness의 subprocess.Popen 경로에는 각 ARM64 실행 명령의 emulator prefix와
종료/자손 회수 계약 검증이 필요하다. 원본 Agent를 수정하지 않는다.

RootFS 읽기 전용, UID/GID65532, /work noexec, 순수 패키지 읽기 전용 noexec를 유지한다.
네이티브 확장과 bundled library는 원본 상대 경로를 유지한 정확한 ELF 파일 overlay만
읽기 전용 exec Mount 후보로 둔다. 파일0444/상위0555이며 ELF mmap에 필요한 Mount
실행 권한과 파일 실행 비트는 구분한다. QEMU 실행 파일은 별도 읽기 전용0555다.
호스트 source/inode/소유권/Traverse/실제 mountinfo·임시 크기·저장량은 실물 배치 전
미확정이며 실행 가능한 Mount 명령을 생성하지 않는다.

## 콘텐츠·실행 승인

Pydantic networks.py11건의 원본 파일/Scanner/패턴 SHA와 ARM64+Python3.12 목적을
기존 콘텐츠 검토 계약에 보존한다. 실제 Base/Loader/Mount가 결정되기 전 승인 null을
유지한다. pandas 원본 Wheel 차단과396개 파생본의 정적 허용을 구분한다.
OpenCV5개/Pillow8개 정적 RPATH 승인은 동적 로딩 권한이 아니다.

필수 실물/Loader/GLIBC·GLIBCXX/외부 SONAME/패키지 승인과 명령·Timeout·Watchdog·
횟수·시간·만료·Session이 결합되기 전 통합 준비는
BLOCKED_MISSING_EXECUTION_BINDINGS_NOT_REQUESTED다. approvals/commands는 빈 목록이다.
준비 자료 SHA를 실제 실행 승인 SHA로 보고하지 않는다. Registry 인증/redirect 요청과
Blob 총량은 별도 예산이 필요하며 Docker pull 한 번을 HTTPS 한 번으로 세지 않는다.

검증: test_arm64_foundation 및 기존 ARM64/Resolver/콘텐츠/패키징 회귀,
ruff check ., ruff format --check ., git diff --check.
Phase6A BLOCKED / INCONCLUSIVE와 기존 모든 HALTED/COMPLETE 기록을 유지한다.
