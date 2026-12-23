# Phase17-R12 ARM64 System Libraries and Explicit QEMU Children

R11의20개 Python 패키지·9개 Native Wheel·6개 순수 ZIP·pandas396개 파생 파일과
678개 DT_NEEDED 카탈로그는 재분석/재생성하지 않는다. 원본 증거 해시를 재확인해 연결한다.
누락 SONAME8개와 호스트 amd64 패키지명 힌트7개는 실제 Debian ARM64 공급 증거와 다르다.
정확한 신규 DEB 수량·용량은 전이 의존성 해결 전까지 null이다.

`arm64_system`은 기존 deb822 파서, 서명 검증기와 APT 관계 엔진을 재사용한다. 기존
ROS Noble amd64 기본 정책은 유지하며 Debian trixie arm64 서명 검증은 명시적 별도
platform_scope다. Origin/Codename/Architecture·서명자·키링 SHA·압축 및 해제 Packages
SHA/크기를 검증한다. Debian 복수 서명은 검토된 서명자를 포함해야 하며 불량 서명은
거부한다. XZ 메모리/해제 크기도 제한한다. Valid-Until 없는 서명은 freshness UNKNOWN이다.

실제 Base에 포함된 trixie 공식 키링·copyright·APT 설정·dpkg 상태를 작은 정적 데이터로
읽는다. RootFS를 추출하거나 keyring postinst를 실행하지 않는다. 호스트 gpg --show-keys는
새 임시 homedir에서만 수행하며 설치/전역 키링 가져오기/네트워크를 하지 않는다. Base의
고정 Blob·가상 RootFS의 멤버 SHA가 신뢰 사슬이다. 새 InRelease/Packages 취득 전에는
ARM64 Version·Filename·SHA·크기·Depends를 만들지 않는다.

정확한 pin에 대한 system_dependency_plan은 Depends/Pre-Depends, Base 만족, 전이
의존성과 양방향 Conflicts/Breaks를 구분한다. 임의 최신 버전 선택, Base 업그레이드,
불명확한 대안/virtual/Multi-Arch 선택을 하지 않는다. 이는 APT 설치 solver의 대체가 아니며
미확보 DEB의 실제 ELF·심볼·파일 충돌은 UNKNOWN이다. 기존 DebianPackageLock의 amd64
기본 경계를 넓히지 않고 별도 ARM64 계약을 사용한다.

PortingManager.bind_arm64_child_execution은 기존 원본 Agent argv에서 Python 경로만
고정 ARM Python으로 바꾸고 나머지 인자를 유지한다. QemuPythonBinding에 결합된 명령은
`qemu-aarch64-static -L / /usr/local/bin/python3.12 ...`다. RootFS는 ARM64 Container
루트이며 -L /를 호스트 디렉터리 격리나 chroot 대용으로 취급하지 않는다. 기존 Container
실행기가 linux/arm64·정확한 Config Image ID·네이티브 호스트 QEMU entrypoint를 결합한다.
Controller의 AAH_ARM64_REVIEW_PATH/SHA256/AUTHORIZATION opt-in은 외부의 정확한
4종 grant·Payload 재사용·콘텐츠 승인을 요구한다. x86 자동 승인 경로로 들어가지 않으며
기존 ARM64 Config에 한정된 별도 SessionPolicy로 동일한30분/phase별3회 한도를 사용한다.
이는 미래 신규 승인용 구현이며 이번 작업의 세션이나 예산을 활성화하지 않는다.

기존 MeasuredChild.from_agent_plan은 명시적 QEMU prefix와 파일 SHA·ELF machine62/183·
권한·UID/GID를 검증하고 전용 프로세스 그룹으로 실행한다. Scheduler와 Standalone guest는
이 경로를 공통 사용한다. SIGTERM/Timeout/wait4/자손 정리는 기존 경계를 유지한다. QEMU
CPU 수치는 에뮬레이터 비용을 포함하며 실제 ARM 장치 성능이 아니다. 임의의 외국 execve가
자동 지원된다고 가정하지 않고 전역 binfmt_misc는 변경하지 않는다.

ARM64 guest의 Native 검사는 게스트 내 ELF 헤더와 ctypes.CDLL을 사용한다. ARM readelf나
ldd shell을 prefix 없이 자식 실행하지 않는다. 기존 x86 경로는 readelf/ldd를 유지한다.
ARM64·Python3.12.15·읽기 전용 RootFS/QEMU Mount·/work noexec를 실제 mountinfo로
확인한다. Package Tree는 기존 /opt/vision-runtime 읽기 전용 경로를 재사용하고, 정확한
Native 파일들의 읽기 전용/실행 가능 경로를 새 승인에 고정한다. 기존 x86 콘텐츠 승인을
승계하지 않으며 Pydantic11건의 새 대상 경로도 새 검토에 결합한다.
시스템 라이브러리는 고정 /opt/aah/system-libs의 읽기 전용·실행 가능 Mount와 정확한
LD_LIBRARY_PATH에 결합한다. 새 DEB의 실제 SONAME/ELF/파일 배치가 미확정이면 이 Mount도
미확정이다. 빈 경로나 호스트 라이브러리 탐색 경로를 추가하지 않는다.

구현된 command builder와 Mock 파일 검증은 QEMU_CHILD_EXECUTION의 실제 성공 증거가
아니다. 실제 RootFS import, 갱신된 support 패키지, Native/System 라이브러리 Mount,
콘텐츠/RPATH 승인 및 자원 watchdog이 결합되지 않으면 BLOCKED_NOT_REQUESTED다.
과거 support ZIP을 수정하거나 x86 runtime_files를 ARM 계획에 승계하지 않는다. 새 구현의
support Archive는 별도 staging/해시 검증 후 새로운 정확 SHA 승인 대상이다.

이번 단계는 네트워크·DEB 다운로드·Docker·QEMU·Agent 실행을 하지 않는다. 메타데이터
취득 계획은 InRelease와 서명된 by-hash Packages.xz에 한정하며 아직 실행 권한이 없다.
원본·이전 Audit/Ledger/Receipt·Git 변경 및 Phase6A BLOCKED/INCONCLUSIVE를 보존한다.
